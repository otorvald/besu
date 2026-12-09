"""Run manifest collection and reproducibility metadata (I8)."""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any


def sha256_file(path: Path | None) -> str | None:
    if path is None or not path.exists():
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _cmd_out(args: list[str], cwd: Path | None = None) -> str:
    try:
        res = subprocess.run(
            args, cwd=cwd, capture_output=True, text=True, timeout=10, check=False
        )
        return res.stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def collect_code_info(repo_root: Path, besu_bin: Path) -> dict[str, Any]:
    fork_commit = _cmd_out(["git", "rev-parse", "HEAD"], cwd=repo_root)
    fork_branch = _cmd_out(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_root)
    fork_dirty = bool(_cmd_out(["git", "status", "--porcelain"], cwd=repo_root))
    bench_commit = _cmd_out(["git", "log", "-n", "1", "--format=%H", "--", "benchmark"], cwd=repo_root)
    besu_version = _cmd_out([str(besu_bin), "--version"]) if besu_bin.exists() else ""
    return {
        "besu_version": besu_version,
        "fork_git_commit": fork_commit,
        "fork_git_branch": fork_branch,
        "fork_git_dirty": fork_dirty,
        "benchmark_git_commit": bench_commit,
    }


def read_cpu_frequencies_mhz(cpus: list[int] | None = None) -> dict[str, Any]:
    """Reads current scaling frequencies and governor from sysfs."""
    cpu_root = Path("/sys/devices/system/cpu")
    freqs: list[float] = []
    governors: set[str] = set()
    indices = cpus if cpus is not None else [
        int(p.name[3:]) for p in cpu_root.glob("cpu[0-9]*") if p.name[3:].isdigit()
    ]
    for idx in sorted(indices):
        f_path = cpu_root / f"cpu{idx}" / "cpufreq" / "scaling_cur_freq"
        g_path = cpu_root / f"cpu{idx}" / "cpufreq" / "scaling_governor"
        if f_path.exists():
            try:
                freqs.append(int(f_path.read_text().strip()) / 1000.0)
            except ValueError:
                pass
        if g_path.exists():
            try:
                governors.add(g_path.read_text().strip())
            except OSError:
                pass
    return {
        "governors": sorted(governors),
        "freq_mean_mhz": round(sum(freqs) / len(freqs), 1) if freqs else None,
        "freq_min_mhz": round(min(freqs), 1) if freqs else None,
        "freq_max_mhz": round(max(freqs), 1) if freqs else None,
    }


def collect_environment(
    repo_root: Path,
    cgroup_layout: dict[str, Any] | None = None,
    os_cache_procedure: str = "sync_and_copy_snapshot",
    netem: dict[str, Any] | None = None,
    node_cpus: list[int] | None = None,
) -> dict[str, Any]:
    os_release = ""
    os_rel_path = Path("/etc/os-release")
    if os_rel_path.exists():
        for line in os_rel_path.read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                os_release = line.split("=", 1)[1].strip().strip('"')
                break
    disk = shutil.disk_usage(repo_root)
    return {
        "hostname": platform.node(),
        "os": os_release or platform.platform(),
        "kernel": platform.release(),
        "lscpu": _cmd_out(["lscpu"]),
        "cpu_freq": read_cpu_frequencies_mhz(node_cpus),
        "docker_version": _cmd_out(["docker", "--version"]),
        "cgroup_limits": cgroup_layout,
        "os_cache_procedure": os_cache_procedure,
        "netem": netem,
        "disk_free_gb": round(disk.free / (1024**3), 2),
    }


def build_manifest(
    *,
    run_id: str,
    experiment: str,
    scenario,
    variant: str,
    variant_config,
    repetition: int,
    queue_index: int,
    repo_root: Path,
    besu_bin: Path,
    genesis_path: Path,
    node_cli_args: dict[int, list[str]],
    workload_file: Path | None,
    workload_sha256: str | None,
    target_rate_tps: float,
    actual_rate_tps: float | None,
    started_at: float,
    finished_at: float,
    cgroup_layout: dict[str, Any] | None = None,
    os_cache_procedure: str = "sync_and_copy_snapshot",
    netem: dict[str, Any] | None = None,
    node_cpus: list[int] | None = None,
    status: str = "valid",
    invalid_reasons: list[str] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    gas_limit_hex = variant_config.gas_limit or scenario.gas_limit
    gas_limit_int = int(gas_limit_hex, 16) if isinstance(gas_limit_hex, str) and gas_limit_hex.startswith("0x") else int(gas_limit_hex)
    alpha_path = Path(variant_config.alpha_file) if variant_config.alpha_file else None
    alpha_values = None
    if alpha_path and alpha_path.exists():
        try:
            alpha_values = json.loads(alpha_path.read_text())
        except json.JSONDecodeError:
            alpha_values = None
    rate_error_pct = (
        round(100.0 * (actual_rate_tps - target_rate_tps) / target_rate_tps, 4)
        if actual_rate_tps is not None and target_rate_tps > 0
        else None
    )
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "experiment": experiment,
        "code": collect_code_info(repo_root, besu_bin),
        "config": {
            "scenario": scenario.name,
            "variant": variant,
            "repetition": repetition,
            "queue_index": queue_index,
            "nodes": scenario.nodes,
            "block_period_seconds": scenario.block_period_seconds,
            "request_timeout_seconds": scenario.request_timeout_seconds,
            "duration_seconds": scenario.duration_seconds,
            "warmup_seconds": scenario.warmup_seconds,
            "drain_timeout_seconds": scenario.drain_timeout_seconds,
            "runtime": scenario.runtime,
            "genesis_sha256": sha256_file(genesis_path),
            "gas_limit": gas_limit_hex,
            "gas_limit_int": gas_limit_int,
            "alpha_file": str(alpha_path) if alpha_path else None,
            "alpha_sha256": sha256_file(alpha_path),
            "alpha_values": alpha_values,
            "node_cli_args": {str(k): v for k, v in sorted(node_cli_args.items())},
        },
        "workload": {
            "seed": scenario.seed,
            "workload_file": str(workload_file) if workload_file else None,
            "workload_sha256": workload_sha256,
            "target_rate_tps": target_rate_tps,
            "actual_rate_tps": round(actual_rate_tps, 4) if actual_rate_tps is not None else None,
            "rate_error_pct": rate_error_pct,
            "total_transactions": scenario.total_transactions,
        },
        "environment": collect_environment(
            repo_root,
            cgroup_layout=cgroup_layout,
            os_cache_procedure=os_cache_procedure,
            netem=netem,
            node_cpus=node_cpus,
        ),
        "timing": {
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started_at)),
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(finished_at)),
            "started_at_epoch": round(started_at, 3),
            "finished_at_epoch": round(finished_at, 3),
            "wall_seconds": round(finished_at - started_at, 2),
        },
        "status": status,
        "invalid_reasons": list(invalid_reasons or []),
    }
    if extra:
        manifest["extra"] = extra
    return manifest


def write_manifest(run_dir: Path, manifest: dict[str, Any]) -> Path:
    path = run_dir / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2, default=str))
    return path
