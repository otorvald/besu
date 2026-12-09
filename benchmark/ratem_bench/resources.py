"""Node level measurements: process / cgroup v2 resources, Prometheus metrics, perf LLC and log events."""

import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import psutil
import requests

SAMPLE_INTERVAL = 1.0
PROMETHEUS_LINE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+(\S+)")
ROUND_CHANGE_PATTERN = re.compile(r"Round has expired|BFT round summary")
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


@dataclass
class ResourceSample:
    at: float
    node: int
    cpu_percent: float
    rss_bytes: int
    read_bytes: int
    write_bytes: int
    source: str = "psutil"


def _cgroup_v2_dir(pid: int) -> Path | None:
    """Resolves the cgroup v2 filesystem directory for a given host PID (Docker container)."""
    cg_file = Path(f"/proc/{pid}/cgroup")
    if not cg_file.exists():
        return None
    try:
        for line in cg_file.read_text().splitlines():
            if line.startswith("0::"):
                rel = line[3:].lstrip("/")
                path = Path("/sys/fs/cgroup") / rel
                if (path / "cpu.stat").exists() and (path / "memory.current").exists():
                    return path
    except OSError:
        return None
    return None


def _read_cgroup_cpu_usec(cg_dir: Path) -> int | None:
    try:
        for line in (cg_dir / "cpu.stat").read_text().splitlines():
            if line.startswith("usage_usec "):
                return int(line.split()[1])
    except (OSError, ValueError):
        return None
    return None


def _read_cgroup_memory_bytes(cg_dir: Path) -> int | None:
    try:
        return int((cg_dir / "memory.current").read_text().strip())
    except (OSError, ValueError):
        return None


def _read_cgroup_io_bytes(cg_dir: Path) -> tuple[int, int]:
    rbytes, wbytes = 0, 0
    io_path = cg_dir / "io.stat"
    if not io_path.exists():
        return 0, 0
    try:
        for line in io_path.read_text().splitlines():
            for token in line.split()[1:]:
                if token.startswith("rbytes="):
                    rbytes += int(token.split("=", 1)[1])
                elif token.startswith("wbytes="):
                    wbytes += int(token.split("=", 1)[1])
    except (OSError, ValueError):
        pass
    return rbytes, wbytes


class ResourceSampler:
    """Samples CPU, memory and disk I/O of every node (using cgroup v2 for Docker when available,
    falling back to psutil)."""

    def __init__(self, pids: dict[int, int], use_cgroup: bool = False):
        self.pids = dict(pids)
        self.processes: dict[int, psutil.Process] = {}
        self.cgroups: dict[int, Path] = {}
        self._prev_cpu: dict[int, tuple[float, int]] = {}
        for node, pid in pids.items():
            if use_cgroup:
                cg = _cgroup_v2_dir(pid)
                if cg is not None:
                    self.cgroups[node] = cg
            try:
                self.processes[node] = psutil.Process(pid)
            except psutil.Error:
                pass
        self.samples: list[ResourceSample] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        now = time.monotonic()
        for node, cg in self.cgroups.items():
            usec = _read_cgroup_cpu_usec(cg)
            if usec is not None:
                self._prev_cpu[node] = (now, usec)
        for process in self.processes.values():
            try:
                process.cpu_percent(None)
            except psutil.Error:
                pass
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def _run(self) -> None:
        while not self._stop.wait(SAMPLE_INTERVAL):
            now_wall = time.time()
            now_mono = time.monotonic()
            for node in sorted(self.pids):
                cg = self.cgroups.get(node)
                if cg is not None:
                    usec = _read_cgroup_cpu_usec(cg)
                    mem = _read_cgroup_memory_bytes(cg)
                    if usec is not None and mem is not None:
                        prev_t, prev_u = self._prev_cpu.get(node, (now_mono, usec))
                        dt = max(now_mono - prev_t, 1e-6)
                        cpu_pct = 100.0 * max(0, usec - prev_u) / (dt * 1_000_000.0)
                        self._prev_cpu[node] = (now_mono, usec)
                        rbytes, wbytes = _read_cgroup_io_bytes(cg)
                        self.samples.append(
                            ResourceSample(
                                now_wall, node, cpu_pct, mem, rbytes, wbytes, source="cgroup_v2"
                            )
                        )
                        continue
                process = self.processes.get(node)
                if process is None:
                    continue
                try:
                    with process.oneshot():
                        io = process.io_counters()
                        self.samples.append(
                            ResourceSample(
                                now_wall,
                                node,
                                process.cpu_percent(None),
                                process.memory_info().rss,
                                io.read_bytes,
                                io.write_bytes,
                                source="psutil",
                            )
                        )
                except (psutil.Error, AttributeError):
                    pass


class PerfLlcSampler:
    """Optional P1 sampler: collects LLC-load-misses and LLC-loads via `perf stat -p <pid>`."""

    def __init__(self, pids: dict[int, int]):
        self.pids = dict(pids)
        self._procs: dict[int, subprocess.Popen] = {}
        self.results: dict[int, dict] = {}
        self.available: bool = False

    def start(self) -> None:
        for node, pid in self.pids.items():
            try:
                proc = subprocess.Popen(
                    ["perf", "stat", "-x,", "-e", "LLC-load-misses,LLC-loads", "-p", str(pid)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                self._procs[node] = proc
            except OSError:
                return
        self.available = bool(self._procs)

    def stop(self) -> dict[int, dict]:
        import signal

        for node, proc in self._procs.items():
            try:
                proc.send_signal(signal.SIGINT)
                _, stderr = proc.communicate(timeout=5)
                parsed: dict[str, float | str] = {}
                for line in stderr.splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 3 and parts[2] in ("LLC-load-misses", "LLC-loads"):
                        try:
                            parsed[parts[2]] = float(parts[0])
                        except ValueError:
                            parsed[parts[2]] = parts[0]
                misses = parsed.get("LLC-load-misses")
                loads = parsed.get("LLC-loads")
                if isinstance(misses, float) and isinstance(loads, float) and loads > 0:
                    parsed["llc_miss_rate_pct"] = round(100.0 * misses / loads, 4)
                if parsed:
                    self.results[node] = parsed
            except Exception:  # noqa: BLE001
                proc.kill()
        return self.results


def scrape_prometheus(url: str) -> dict[str, float]:
    """Returns the metrics of a node, keyed by name plus labels."""
    try:
        text = requests.get(url, timeout=10).text
    except requests.RequestException:
        return {}
    metrics = {}
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        match = PROMETHEUS_LINE.match(line)
        if match:
            try:
                metrics[match.group(1) + (match.group(2) or "")] = float(match.group(3))
            except ValueError:
                pass
    return metrics


def count_round_changes(log_path: Path, since: float) -> int:
    """Counts the QBFT round change events logged after the given time."""
    count = 0
    since_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since))
    with open(log_path, errors="replace") as log:
        for raw_line in log:
            line = ANSI_ESCAPE.sub("", raw_line)
            if line[:19] >= since_str and ROUND_CHANGE_PATTERN.search(line):
                count += 1
    return count
