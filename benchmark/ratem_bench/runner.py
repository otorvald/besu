"""Single-run benchmark executor with snapshots, deterministic workload cache, log parsing,
integrity validation (I9) and full manifest recording (I8)."""

import asyncio
import hashlib
import json
import logging
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import docker_runtime
from .config import Scenario, VariantConfig, parse_cpu_list
from .log_parser import NodeLogMetrics, parse_node_log
from .manifest import build_manifest, write_manifest
from .network import Network
from .observer import ChainObserver
from .report import compute_summary, write_raw, write_summary
from .resources import PerfLlcSampler, ResourceSampler, count_round_changes, scrape_prometheus
from .snapshots import ensure_snapshot, restore_snapshot
from .workload import (
    Accounts,
    SignedTx,
    Targets,
    build_load,
    load_signed_load,
    save_signed_load,
    setup_contracts,
    submit_load,
)

LOG = logging.getLogger("benchmark.runner")


@dataclass
class RunData:
    load_start: float = 0.0
    load_end: float = 0.0
    submits: list = field(default_factory=list)
    observer: ChainObserver | None = None
    resources: list = field(default_factory=list)
    metrics_start: dict = field(default_factory=dict)
    metrics_end: dict = field(default_factory=dict)
    round_change_events: int = 0
    log_metrics: dict[int, NodeLogMetrics] = field(default_factory=dict)
    llc_stats: dict[int, dict] = field(default_factory=dict)


def workload_cache_path(workloads_dir: Path, scenario: Scenario, targets: Targets) -> Path:
    spec = {
        "scenario": scenario.name,
        "seed": scenario.seed,
        "senders": scenario.senders,
        "rate_tps": scenario.rate_tps,
        "duration_seconds": scenario.duration_seconds,
        "load_target": targets.load_target,
        "token": targets.token,
        "prefilled_slots": targets.prefilled_slots,
        "gas_limits": sorted(targets.gas_limits.items()),
        "workload": [asdict(w) for w in scenario.workload],
        "phases": [
            {"name": p.name, "dur": p.duration_seconds, "w": [asdict(w) for w in p.workload]}
            for p in scenario.phases
        ],
    }
    digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:12]
    return (
        workloads_dir
        / f"{scenario.name}_seed{scenario.seed}_r{int(round(scenario.rate_tps))}_d{scenario.duration_seconds}_{digest}.jsonl.gz"
    )


def get_or_build_signed_load(
    workloads_dir: Path,
    scenario: Scenario,
    accounts: Accounts,
    targets: Targets,
) -> tuple[list[SignedTx], Path, str]:
    path = workload_cache_path(workloads_dir, scenario, targets)
    if path.exists():
        signed, _, digest = load_signed_load(path)
        LOG.info("Loaded %d pre-signed txs from %s (sha256=%s)", len(signed), path.name, digest[:12])
        return signed, path, digest

    LOG.info("Pre-signing %d transactions for %s...", scenario.total_transactions, scenario.name)
    started = time.time()
    signed = build_load(scenario, accounts, targets)
    meta = {
        "scenario": scenario.name,
        "seed": scenario.seed,
        "rate_tps": scenario.rate_tps,
        "duration_seconds": scenario.duration_seconds,
        "total_transactions": len(signed),
        "load_target": targets.load_target,
        "token": targets.token,
    }
    digest = save_signed_load(path, signed, meta)
    LOG.info("Signed and cached %s in %.1fs (sha256=%s)", path.name, time.time() - started, digest[:12])
    return signed, path, digest


async def _block_number(url: str) -> int:
    from .rpc import AsyncRpc, new_session

    async with new_session(1) as session:
        return int(await AsyncRpc(url, session).call("eth_blockNumber"), 16)


async def _measure(
    scenario: Scenario,
    network: Network,
    signed: list[SignedTx],
    collect_llc: bool = False,
) -> RunData:
    rpc_urls = [n.rpc_url for n in network.nodes]
    run = RunData()
    observer = ChainObserver(rpc_urls, scenario.fetch_receipts)
    run.observer = observer
    start_block = int(await _block_number(rpc_urls[0])) + 1

    run.metrics_start = {n.index: scrape_prometheus(n.metrics_url) for n in network.nodes}
    pids = {n.index: n.pid for n in network.nodes}
    sampler = ResourceSampler(pids, use_cgroup=(scenario.runtime == "docker"))
    sampler.start()
    llc_sampler = PerfLlcSampler(pids) if collect_llc else None
    if llc_sampler:
        llc_sampler.start()
    observer_task = asyncio.create_task(observer.run(start_block))

    run.load_start = time.time()
    LOG.info(
        "Injecting %d txs at %.1f tx/s for %ds",
        len(signed),
        scenario.rate_tps,
        scenario.duration_seconds,
    )
    run.submits = await submit_load(scenario, signed, rpc_urls)
    run.load_end = time.time()
    accepted = {r.hash.lower() for r in run.submits if r.error is None}
    LOG.info(
        "Load injected in %.2fs (actual %.1f tx/s), %d accepted, %d rejected",
        run.load_end - run.load_start,
        len(run.submits) / max(run.load_end - run.load_start, 1e-9),
        len(accepted),
        len(run.submits) - len(accepted),
    )

    # Fixed-horizon drain wait (<= drain_timeout_seconds)
    deadline = run.load_end + scenario.drain_timeout_seconds
    while time.time() < deadline:
        pending = len(accepted - observer.tx_inclusion.keys())
        if pending == 0:
            break
        await asyncio.sleep(0.5)
    # Give observer a short grace period to fetch blocks created right before the horizon
    await asyncio.sleep(scenario.block_period_seconds + 1)
    observer.stop()
    await observer_task
    observer.finalize()

    sampler.stop()
    if llc_sampler:
        run.llc_stats = llc_sampler.stop()
    run.resources = sampler.samples
    run.metrics_end = {n.index: scrape_prometheus(n.metrics_url) for n in network.nodes}
    return run


def validate_run_integrity(
    scenario: Scenario,
    run: RunData,
    summary: dict[str, Any],
    require_resource_vectors: bool = False,
) -> list[str]:
    """I9 integrity checks: returns list of violation reasons (empty = valid)."""
    reasons: list[str] = []
    tp = summary["throughput"]
    submitted = tp["submitted"]
    accepted = tp["accepted"]
    rejected = sum(tp.get("submit_errors", {}).values())
    included = tp["included"]

    # 1. sent == accepted + rejected
    if submitted != accepted + rejected:
        reasons.append(f"tx_count_mismatch: submitted={submitted} != accepted={accepted} + rejected={rejected}")

    # 2. included <= accepted
    if included > accepted:
        reasons.append(f"included_exceeds_accepted: included={included} > accepted={accepted}")

    # 3. no skipped block numbers
    blocks = sorted(run.observer.blocks.keys()) if run.observer else []
    if not blocks:
        reasons.append("no_blocks_observed")
    else:
        expected_range = list(range(blocks[0], blocks[-1] + 1))
        if blocks != expected_range:
            missing = sorted(set(expected_range) - set(blocks))
            reasons.append(f"missing_block_numbers: {missing[:10]}")

    # 4. measurement window non-empty
    if summary.get("window_seconds", 0) <= 0:
        reasons.append("empty_measurement_window")
    if summary.get("blocks", {}).get("count", 0) <= 0:
        reasons.append("no_blocks_in_load_window")

    # 5. actual offered rate within +/- 2% of target
    target = scenario.rate_tps
    actual = tp.get("offered_tps", 0.0)
    if target > 0 and abs(actual - target) / target > 0.02:
        reasons.append(
            f"rate_deviation_exceeded: actual={actual:.2f} vs target={target:.2f} "
            f"({100.0 * (actual - target) / target:+.2f}%)"
        )

    # 6. validator import timings present
    exec_s = summary.get("execution", {})
    if exec_s.get("import_ms_count", 0) <= 0:
        reasons.append("missing_validator_import_timings")

    if require_resource_vectors:
        has_rv = any(
            sel.cpu_cost is not None
            for m in run.log_metrics.values()
            for sel in m.selections.values()
        )
        if not has_rv:
            reasons.append("missing_resource_vectors")

    return reasons


def execute_run(
    *,
    run_id: str,
    experiment: str,
    scenario: Scenario,
    variant: str,
    variant_config: VariantConfig,
    repetition: int,
    queue_index: int,
    runs_root: Path,
    repo_root: Path,
    besu_bin: Path,
    use_snapshot: bool = True,
    keep_data: bool = False,
    collect_llc: bool = False,
    require_resource_vectors: bool = False,
    extra_manifest: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Executes one complete benchmark run and writes manifest, summary, CSVs and raw logs.

    Returns (manifest, summary).
    """
    started_at = time.time()
    accounts = Accounts.derive(scenario)
    run_dir = runs_root / run_id
    snapshots_dir = runs_root / "_snapshots"
    workloads_dir = runs_root / "_workloads"
    gas_limit = variant_config.gas_limit or scenario.gas_limit

    if scenario.runtime == "docker":
        cpusets = docker_runtime.allocate_cpusets(scenario)
        harness = docker_runtime.threads_of(parse_cpu_list(scenario.docker.harness_cores))
        os.sched_setaffinity(0, harness)
        node_cpus = sorted(c for cs in cpusets for c in cs)
    else:
        node_cpus = None

    os_cache_proc = "sync_and_copy_snapshot" if use_snapshot else "fresh_generate"
    if use_snapshot:
        snap_dir = ensure_snapshot(scenario, gas_limit, snapshots_dir, besu_bin, accounts)
        network, targets = restore_snapshot(
            snap_dir, run_dir, scenario, besu_bin, variant_config, accounts
        )
    else:
        network = Network(scenario, run_dir, besu_bin, variant_config, accounts.funding())
        network.generate()
        targets = None

    cgroup_layout = None
    node_cli_args: dict[int, list[str]] = {}
    workload_path: Path | None = None
    workload_sha: str | None = None
    run: RunData | None = None
    error_reason: str | None = None

    try:
        network.start()
        if scenario.runtime == "docker":
            cgroup_layout = docker_runtime.describe(network)
        node_cli_args = {n.index: list(n.cli_args) for n in network.nodes}

        if targets is None:
            targets = setup_contracts(scenario, accounts, network.nodes[0].rpc_url)
        signed, workload_path, workload_sha = get_or_build_signed_load(
            workloads_dir, scenario, accounts, targets
        )
        run = asyncio.run(_measure(scenario, network, signed, collect_llc=collect_llc))
    except Exception as exc:  # noqa: BLE001
        error_reason = f"{type(exc).__name__}: {exc}"
        LOG.exception("[%s] Run failed: %s", run_id, error_reason)
    finally:
        network.stop()
        if not keep_data:
            network.cleanup_databases()

    # Parse flushed node logs and move raw logs/samples under run_dir/raw/
    raw_dir = run_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    log_metrics: dict[int, NodeLogMetrics] = {}
    round_changes = 0
    for node in network.nodes:
        if node.log_path and node.log_path.exists():
            log_metrics[node.index] = parse_node_log(node.index, node.log_path)
            if run is not None:
                round_changes += count_round_changes(node.log_path, run.load_start)
            shutil.move(str(node.log_path), str(raw_dir / f"node{node.index}.besu.log"))

    finished_at = time.time()

    if run is not None:
        run.log_metrics = log_metrics
        run.round_change_events = round_changes
        summary = compute_summary(scenario, variant, run)
        summary["run_id"] = run_id
        summary["experiment"] = experiment
        summary["repetition"] = repetition
        summary["runtime"] = scenario.runtime
        if cgroup_layout:
            summary["node_layout"] = cgroup_layout
        if run.llc_stats:
            summary["llc"] = run.llc_stats

        # Write main CSVs to run_dir and auxiliary raw samples to run_dir/raw
        write_raw(run_dir, run, nodes=scenario.nodes)
        for aux in ("resources.csv", "pool.csv", "metrics_start.json", "metrics_end.json"):
            src = run_dir / aux
            if src.exists():
                shutil.move(str(src), str(raw_dir / aux))
        write_summary(run_dir, summary)

        invalid_reasons = validate_run_integrity(
            scenario, run, summary, require_resource_vectors=require_resource_vectors
        )
        actual_rate = summary["throughput"]["offered_tps"]
    else:
        summary = {"run_id": run_id, "experiment": experiment, "variant": variant, "error": error_reason}
        write_summary(run_dir, summary)
        invalid_reasons = [f"runtime_exception: {error_reason}"]
        actual_rate = None

    if error_reason and not any("runtime_exception" in r for r in invalid_reasons):
        invalid_reasons.append(f"runtime_exception: {error_reason}")

    status = "valid" if not invalid_reasons else "invalid"
    manifest = build_manifest(
        run_id=run_id,
        experiment=experiment,
        scenario=scenario,
        variant=variant,
        variant_config=variant_config,
        repetition=repetition,
        queue_index=queue_index,
        repo_root=repo_root,
        besu_bin=besu_bin,
        genesis_path=network.genesis_path,
        node_cli_args=node_cli_args,
        workload_file=workload_path,
        workload_sha256=workload_sha,
        target_rate_tps=scenario.rate_tps,
        actual_rate_tps=actual_rate,
        started_at=started_at,
        finished_at=finished_at,
        cgroup_layout=cgroup_layout,
        os_cache_procedure=os_cache_proc,
        netem=(
            {
                "delay_ms": scenario.docker.netem_delay_ms,
                "jitter_ms": scenario.docker.netem_jitter_ms,
            }
            if scenario.docker.netem_delay_ms
            else None
        ),
        node_cpus=node_cpus,
        status=status,
        invalid_reasons=invalid_reasons,
        extra=extra_manifest,
    )
    write_manifest(run_dir, manifest)

    # Clean empty node data directories left after database cleanup (keep network/genesis.json)
    if not keep_data:
        for node in network.nodes:
            node_parent = node.data_dir.parent
            if node_parent.exists():
                shutil.rmtree(node_parent, ignore_errors=True)

    return manifest, summary
