"""Computation of the key performance indicators and reporting."""

import csv
import json
import statistics
from dataclasses import asdict
from pathlib import Path

from .config import Scenario

# (key, label, unit, better) used in the comparison table
KEY_METRICS = [
    ("throughput.confirmed_tps", "Confirmed throughput", "tx/s", "higher"),
    ("throughput.mgas_per_second", "Gas throughput", "Mgas/s", "higher"),
    ("throughput.inclusion_rate", "Inclusion rate", "%", "higher"),
    ("throughput.drain_seconds", "Backlog drain time after load", "s", "lower"),
    ("latency.p50", "Latency p50", "s", "lower"),
    ("latency.p95", "Latency p95", "s", "lower"),
    ("latency.p99", "Latency p99", "s", "lower"),
    ("latency.max", "Latency max", "s", "lower"),
    ("blocks.interval_mean", "Block interval mean", "s", "lower"),
    ("blocks.interval_std", "Block interval std dev", "s", "lower"),
    ("blocks.interval_p95", "Block interval p95", "s", "lower"),
    ("blocks.interval_max", "Block interval max", "s", "lower"),
    ("blocks.late_blocks_pct", "Late blocks (> 1.5x period)", "%", "lower"),
    ("consensus.round_change_blocks", "Blocks committed in round > 0", "", "lower"),
    ("consensus.round_change_log_events", "Round change log events", "", "lower"),
    ("consensus.propagation_lag_p95", "Head propagation lag p95", "s", "lower"),
    ("consensus.propagation_lag_max", "Head propagation lag max", "s", "lower"),
    ("blocks.txs_per_block_mean", "Txs per block mean", "", "higher"),
    ("blocks.txs_per_block_max", "Txs per block max", "", ""),
    ("blocks.failed_txs", "Failed (reverted) txs", "", "lower"),
    ("pool.backlog_max", "Max pool backlog (any node)", "txs", "lower"),
    ("resources.cpu_mean_pct", "Node CPU mean", "%", "lower"),
    ("resources.rss_max_mb", "Node RSS max", "MB", "lower"),
    ("resources.disk_write_mb_total", "Disk writes, all nodes", "MB", "lower"),
    ("resources.disk_read_mb_total", "Disk reads, all nodes", "MB", "lower"),
    ("ratem.transactions_deferred", "RATEM deferred txs", "", ""),
    ("ratem.aging_boost_applied", "RATEM aging boosts", "", ""),
]


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct / 100
    low, high = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)


def describe(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "mean": statistics.fmean(values),
        "std": statistics.pstdev(values),
        "p50": percentile(values, 50),
        "p90": percentile(values, 90),
        "p95": percentile(values, 95),
        "p99": percentile(values, 99),
        "max": max(values),
    }


def compute_summary(
    scenario: Scenario,
    variant: str,
    run,
) -> dict:
    """run is a RunData with every raw measurement of a variant execution."""
    window_start = run.load_start + scenario.warmup_seconds
    window_end = run.load_end
    window = max(window_end - window_start, 1e-9)
    blocks = sorted(run.observer.blocks.values(), key=lambda b: b.number)
    block_by_number = {b.number: b for b in blocks}

    accepted = [r for r in run.submits if r.error is None]
    latencies, latencies_by_type, included = [], {}, 0
    last_inclusion = run.load_end
    for record in accepted:
        number = run.observer.tx_inclusion.get(record.hash.lower())
        if number is None or number not in block_by_number:
            continue
        included += 1
        inclusion_time = block_by_number[number].observed_at
        last_inclusion = max(last_inclusion, inclusion_time)
        if window_start <= record.submitted_at <= window_end:
            latency = max(0.0, inclusion_time - record.submitted_at)
            latencies.append(latency)
            latencies_by_type.setdefault(record.type, []).append(latency)

    window_blocks = [b for b in blocks if window_start <= b.observed_at <= window_end]
    load_blocks = [b for b in blocks if b.observed_at >= run.load_start]
    intervals = [
        b.observed_at - a.observed_at for a, b in zip(load_blocks, load_blocks[1:])
    ]
    period = scenario.block_period_seconds
    propagation = [
        max(b.seen_by.values()) - min(b.seen_by.values())
        for b in load_blocks
        if len(b.seen_by) == scenario.nodes
    ]

    errors: dict[str, int] = {}
    for record in run.submits:
        if record.error:
            errors[record.error] = errors.get(record.error, 0) + 1

    backlog_by_time: dict[float, int] = {}
    for sample in run.observer.pool_samples:
        bucket = round(sample.at)
        backlog_by_time[bucket] = max(
            backlog_by_time.get(bucket, 0), sample.local + sample.remote
        )

    summary = {
        "scenario": scenario.name,
        "variant": variant,
        "extra_args": scenario.variants[variant],
        "window_seconds": window,
        "throughput": {
            "offered_tps": len(run.submits) / max(run.load_end - run.load_start, 1e-9),
            "submitted": len(run.submits),
            "accepted": len(accepted),
            "submit_errors": errors,
            "included": included,
            "inclusion_rate": 100.0 * included / max(len(accepted), 1),
            "pending_at_end": len(accepted) - included,
            "confirmed_tps": sum(b.tx_count for b in window_blocks) / window,
            "mgas_per_second": sum(b.gas_used for b in window_blocks) / window / 1e6,
            "drain_seconds": last_inclusion - run.load_end,
        },
        "latency": describe(latencies),
        "latency_by_type": {t: describe(v) for t, v in sorted(latencies_by_type.items())},
        "blocks": {
            "count": len(load_blocks),
            "empty": sum(1 for b in load_blocks if b.tx_count == 0),
            "interval_mean": statistics.fmean(intervals) if intervals else None,
            "interval_std": statistics.pstdev(intervals) if intervals else None,
            "interval_p95": percentile(intervals, 95),
            "interval_max": max(intervals) if intervals else None,
            "late_blocks_pct": 100.0
            * sum(1 for i in intervals if i > 1.5 * period)
            / max(len(intervals), 1),
            "txs_per_block_mean": statistics.fmean([b.tx_count for b in load_blocks])
            if load_blocks
            else None,
            "txs_per_block_max": max((b.tx_count for b in load_blocks), default=None),
            "gas_per_block_mean": statistics.fmean([b.gas_used for b in load_blocks])
            if load_blocks
            else None,
            "gas_per_block_max": max((b.gas_used for b in load_blocks), default=None),
            "failed_txs": sum(b.failed_txs for b in load_blocks),
        },
        "consensus": {
            "round_change_blocks": sum(1 for b in load_blocks if b.round > 0),
            "max_round": max((b.round for b in load_blocks), default=0),
            "round_change_log_events": run.round_change_events,
            "propagation_lag_p50": percentile(propagation, 50),
            "propagation_lag_p95": percentile(propagation, 95),
            "propagation_lag_max": max(propagation) if propagation else None,
        },
        "pool": {
            "backlog_max": max(backlog_by_time.values(), default=0),
            "backlog_mean": statistics.fmean(backlog_by_time.values()) if backlog_by_time else 0,
        },
        "resources": _resources_summary(run, window_start, window_end),
        "ratem": _ratem_summary(run),
    }
    return summary


def _resources_summary(run, window_start: float, window_end: float) -> dict:
    per_node = {}
    for node in sorted({s.node for s in run.resources}):
        samples = [s for s in run.resources if s.node == node]
        in_window = [s for s in samples if window_start <= s.at <= window_end] or samples
        per_node[node] = {
            "cpu_mean_pct": statistics.fmean(s.cpu_percent for s in in_window),
            "cpu_max_pct": max(s.cpu_percent for s in in_window),
            "rss_max_mb": max(s.rss_bytes for s in samples) / 2**20,
            "disk_read_mb": (samples[-1].read_bytes - samples[0].read_bytes) / 2**20,
            "disk_write_mb": (samples[-1].write_bytes - samples[0].write_bytes) / 2**20,
        }
    if not per_node:
        return {}
    return {
        "cpu_mean_pct": statistics.fmean(n["cpu_mean_pct"] for n in per_node.values()),
        "rss_max_mb": max(n["rss_max_mb"] for n in per_node.values()),
        "disk_read_mb_total": sum(n["disk_read_mb"] for n in per_node.values()),
        "disk_write_mb_total": sum(n["disk_write_mb"] for n in per_node.values()),
        "per_node": per_node,
    }


def _metric_delta(run, prefix: str) -> float:
    total = 0.0
    for node, end in run.metrics_end.items():
        start = run.metrics_start.get(node, {})
        for key, value in end.items():
            if key.split("{")[0] == prefix:
                total += value - start.get(key, 0.0)
    return total


def _ratem_summary(run) -> dict:
    count = _metric_delta(run, "ratem_block_selection_duration_seconds_count")
    total = _metric_delta(run, "ratem_block_selection_duration_seconds_sum")
    return {
        "transactions_deferred": _metric_delta(run, "ratem_transactions_deferred_total"),
        "aging_boost_applied": _metric_delta(run, "ratem_aging_boost_applied_total"),
        "blocks_built": count,
        "selection_seconds_mean": total / count if count else None,
    }


def write_raw(out_dir: Path, run) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "txs.csv", "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["index", "type", "hash", "node", "submitted_at", "acked_at", "error", "block", "included_at"]
        )
        for r in sorted(run.submits, key=lambda r: r.index):
            number = run.observer.tx_inclusion.get(r.hash.lower())
            block = run.observer.blocks.get(number) if number is not None else None
            writer.writerow(
                [r.index, r.type, r.hash, r.node, f"{r.submitted_at:.4f}", f"{r.acked_at:.4f}",
                 r.error or "", number if number is not None else "",
                 f"{block.observed_at:.4f}" if block else ""]
            )
    with open(out_dir / "blocks.csv", "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["number", "timestamp", "observed_at", "tx_count", "gas_used", "size", "base_fee",
             "miner", "round", "failed_txs", "propagation_lag"]
        )
        for b in sorted(run.observer.blocks.values(), key=lambda b: b.number):
            lag = max(b.seen_by.values()) - min(b.seen_by.values()) if b.seen_by else ""
            writer.writerow(
                [b.number, b.timestamp, f"{b.observed_at:.4f}", b.tx_count, b.gas_used, b.size,
                 b.base_fee, b.miner, b.round, b.failed_txs, f"{lag:.4f}" if lag != "" else ""]
            )
    with open(out_dir / "resources.csv", "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["at", "node", "cpu_percent", "rss_bytes", "read_bytes", "write_bytes"])
        for s in run.resources:
            writer.writerow([f"{s.at:.3f}", s.node, s.cpu_percent, s.rss_bytes, s.read_bytes, s.write_bytes])
    with open(out_dir / "pool.csv", "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["at", "node", "local", "remote"])
        for s in run.observer.pool_samples:
            writer.writerow([f"{s.at:.3f}", s.node, s.local, s.remote])
    (out_dir / "metrics_start.json").write_text(json.dumps(run.metrics_start))
    (out_dir / "metrics_end.json").write_text(json.dumps(run.metrics_end))


def lookup(summary: dict, dotted: str):
    value = summary
    for part in dotted.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def comparison_markdown(scenario: Scenario, summaries: dict[str, list[dict]]) -> str:
    """summaries: variant -> list of summaries (one per repetition)."""
    variants = list(summaries)
    baseline = variants[0]
    lines = [
        f"# Benchmark `{scenario.name}`",
        "",
        scenario.description,
        "",
        f"- Nodes: {scenario.nodes}, block period: {scenario.block_period_seconds}s, "
        f"request timeout: {scenario.request_timeout_seconds}s, block gas limit: {scenario.gas_limit}",
        f"- Offered load: {scenario.rate_tps} tx/s for {scenario.duration_seconds}s "
        f"(warm-up {scenario.warmup_seconds}s excluded), {scenario.senders} senders",
        "- Workload: "
        + ", ".join(
            f"{w.type}{f'({w.size})' if w.size else ''} {w.weight}% fee {w.priority_fee_gwei[0]}-{w.priority_fee_gwei[1]} gwei"
            for w in scenario.workload
        ),
        "- Repetitions: " + ", ".join(f"{v}={len(s)}" for v, s in summaries.items()),
        "- Runtime: " + _runtime_description(scenario),
        "",
        "| Metric | " + " | ".join(variants) + " | " + " | ".join(
            f"Δ {v} vs {baseline}" for v in variants[1:]
        ) + " |",
        "|---" * (1 + len(variants) + len(variants) - 1) + "|",
    ]
    for key, label, unit, better in KEY_METRICS:
        means = {}
        cells = []
        for variant in variants:
            values = [v for v in (lookup(s, key) for s in summaries[variant]) if v is not None]
            if not values:
                cells.append("–")
                continue
            mean = statistics.fmean(values)
            means[variant] = mean
            std = statistics.pstdev(values) if len(values) > 1 else None
            cells.append(_fmt(mean) + (f" ± {_fmt(std)}" if std is not None else ""))
        deltas = []
        for variant in variants[1:]:
            base, other = means.get(baseline), means.get(variant)
            if base is None or other is None or base == 0:
                deltas.append("–")
                continue
            change = 100.0 * (other - base) / abs(base)
            marker = ""
            if better and abs(change) >= 1:
                improved = change > 0 if better == "higher" else change < 0
                marker = " ✅" if improved else " ❌"
            deltas.append(f"{change:+.1f}%{marker}")
        suffix = f" ({unit})" if unit else ""
        lines.append(f"| {label}{suffix} | " + " | ".join(cells + deltas) + " |")

    lines += ["", "## Latency p95 by transaction type (s)", ""]
    types = sorted({t for runs in summaries.values() for s in runs for t in s["latency_by_type"]})
    lines.append("| Type | " + " | ".join(variants) + " |")
    lines.append("|---" * (1 + len(variants)) + "|")
    for tx_type in types:
        cells = []
        for variant in variants:
            values = [
                s["latency_by_type"].get(tx_type, {}).get("p95") for s in summaries[variant]
            ]
            values = [v for v in values if v is not None]
            cells.append(_fmt(statistics.fmean(values)) if values else "–")
        lines.append(f"| {tx_type} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def _runtime_description(scenario: Scenario) -> str:
    if scenario.runtime != "docker":
        return "processes sharing the whole machine, no resource limits"
    parts = []
    for key, r in sorted(scenario.node_resources.items()):
        disk = []
        if r.write_mbps:
            disk.append(f"write {r.write_mbps} MB/s")
        if r.read_mbps:
            disk.append(f"read {r.read_mbps} MB/s")
        if r.write_iops:
            disk.append(f"write {r.write_iops} IOPS")
        if r.read_iops:
            disk.append(f"read {r.read_iops} IOPS")
        parts.append(
            f"{'node ' + key if key != 'default' else 'each node'}: {r.cores} physical cores, "
            f"{r.memory_gb} GB RAM (heap {r.heap_gb} GB)"
            + (", disk " + ", ".join(disk) if disk else "")
        )
    return (
        f"docker, dedicated cores from {scenario.docker.node_core_pool}, load generator on "
        f"{scenario.docker.harness_cores}; " + "; ".join(parts)
    )


def _fmt(value: float) -> str:
    if abs(value) >= 100:
        return f"{value:,.0f}"
    if abs(value) >= 1:
        return f"{value:.2f}"
    return f"{value:.3f}"


def write_summary(out_dir: Path, summary: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=_json_default))


def _json_default(value):
    if hasattr(value, "__dataclass_fields__"):
        return asdict(value)
    return str(value)
