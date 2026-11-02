"""Node level measurements: process resources (psutil), Prometheus metrics and log events."""

import re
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


class ResourceSampler:
    """Samples CPU, memory and disk I/O of every node process (including child threads)."""

    def __init__(self, pids: dict[int, int]):
        self.processes = {node: psutil.Process(pid) for node, pid in pids.items()}
        self.samples: list[ResourceSample] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        for process in self.processes.values():
            process.cpu_percent(None)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def _run(self) -> None:
        while not self._stop.wait(SAMPLE_INTERVAL):
            now = time.time()
            for node, process in self.processes.items():
                try:
                    with process.oneshot():
                        io = process.io_counters()
                        self.samples.append(
                            ResourceSample(
                                now,
                                node,
                                process.cpu_percent(None),
                                process.memory_info().rss,
                                io.read_bytes,
                                io.write_bytes,
                            )
                        )
                except (psutil.Error, AttributeError):
                    pass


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
