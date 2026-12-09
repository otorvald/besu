#!/usr/bin/env python3
"""End-to-end analytics pipeline for the RATEM experimental paper (I9).

Reads all runs in benchmark/PAPER_RUNS/, validates integrity, aggregates runs.csv / blocks.csv /
txs.csv, computes non-parametric statistics (median, IQR, 95% bootstrap CI of median diff,
Mann-Whitney U, Cliff's delta, Holm correction, adaptive repetition check), and generates
publication-ready grayscale 300 dpi figures (PNG + SVG) and Markdown/CSV tables.

Usage:
    python3 benchmark/analyze_paper.py benchmark/PAPER_RUNS [--skip-txs]
"""

import argparse
import csv
import json
import math
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.stats import mannwhitneyu

PRIMARY_METRICS = [
    ("late_blocks_pct", "Late blocks (%)", "lower"),
    ("round_change_blocks", "Blocks in round > 0", "lower"),
    ("confirmed_tps", "Confirmed throughput (tx/s)", "higher"),
    ("latency_p95", "Latency p95 (s)", "lower"),
    ("inclusion_rate", "Inclusion rate (%)", "higher"),
    ("import_ms_p95", "Validator import p95 (ms)", "lower"),
]

SECONDARY_METRICS = [
    ("round_change_log_events", "Round change log events"),
    ("mgas_per_second", "Gas throughput (Mgas/s)"),
    ("latency_p50", "Latency p50 (s)"),
    ("import_ms_max", "Validator import max (ms)"),
    ("validate_ms_p95", "Validator validate p95 (ms)"),
    ("selection_ms_mean", "Leader selection mean (ms)"),
    ("propagation_lag_p95", "Propagation lag p95 (s)"),
    ("propagation_lag_max", "Propagation lag max (s)"),
    ("interval_mean", "Block interval mean (s)"),
    ("interval_std", "Block interval SD (s)"),
    ("interval_p95", "Block interval p95 (s)"),
    ("interval_max", "Block interval max (s)"),
    ("txs_per_block_mean", "Txs per block mean"),
    ("txs_per_block_max", "Txs per block max"),
    ("cpu_mean_pct", "Node CPU mean (%)"),
    ("rss_max_mb", "Node RSS max (MB)"),
    ("disk_write_mb_total", "Disk writes total (MB)"),
    ("ratem_deferred", "RATEM deferred txs"),
    ("ratem_aging_boosts", "RATEM aging boosts"),
]

VARIANT_ORDER = [
    "vanilla-unbounded",
    "vanilla-gas-io",
    "vanilla-gas-tr",
    "vanilla-timebound",
    "ratem-4000",
    "ratem-8000",
    "ratem-cal",
    "measure-only",
]

VARIANT_STYLE = {
    "vanilla-unbounded": {"color": "#999999", "ls": ":", "marker": "x", "hatch": "///"},
    "vanilla-gas-io": {"color": "#666666", "ls": "--", "marker": "s", "hatch": "\\\\\\"},
    "vanilla-gas-tr": {"color": "#777777", "ls": "-.", "marker": "D", "hatch": "xxx"},
    "vanilla-timebound": {"color": "#444444", "ls": (0, (3, 1, 1, 1)), "marker": "v", "hatch": "..."},
    "ratem-4000": {"color": "#555555", "ls": "--", "marker": "^", "hatch": "+++"},
    "ratem-8000": {"color": "#333333", "ls": "-.", "marker": "o", "hatch": "---"},
    "ratem-cal": {"color": "#000000", "ls": "-", "marker": "o", "hatch": ""},
}


def setup_matplotlib() -> None:
    plt.rcParams.update(
        {
            "font.family": "serif",
            "font.serif": ["Times New Roman", "Liberation Serif", "DejaVu Serif"],
            "font.size": 9.5,
            "axes.titlesize": 10,
            "axes.labelsize": 9.5,
            "legend.fontsize": 8.5,
            "xtick.labelsize": 8.5,
            "ytick.labelsize": 8.5,
            "axes.edgecolor": "#222222",
            "axes.linewidth": 0.8,
            "savefig.dpi": 300,
        }
    )


def _lookup(d: dict, path: str, default=None):
    cur = d
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def verify_run_on_disk(run_dir: Path, manifest: dict, summary: dict) -> list[str]:
    """Re-checks all 5 I9 integrity conditions from saved manifest/summary/blocks.csv."""
    reasons = list(manifest.get("invalid_reasons") or [])
    if manifest.get("status") == "invalid" and not reasons:
        reasons.append("marked_invalid_in_manifest")

    tp = summary.get("throughput") or {}
    submitted = tp.get("submitted")
    accepted = tp.get("accepted")
    rejected = sum((tp.get("submit_errors") or {}).values())
    included = tp.get("included")

    if submitted is None or accepted is None or included is None:
        reasons.append("incomplete_summary")
        return sorted(set(reasons))

    if submitted != accepted + rejected:
        reasons.append(f"tx_count_mismatch: {submitted} != {accepted} + {rejected}")
    if included > accepted:
        reasons.append(f"included_exceeds_accepted: {included} > {accepted}")

    blocks_csv = run_dir / "blocks.csv"
    if not blocks_csv.exists():
        reasons.append("missing_blocks_csv")
    else:
        nums: set[int] = set()
        has_import = False
        with open(blocks_csv) as f:
            for row in csv.DictReader(f):
                nums.add(int(row["number"]))
                if row.get("import_ms") not in ("", None):
                    has_import = True
        if not nums:
            reasons.append("no_blocks_in_blocks_csv")
        else:
            ordered = sorted(nums)
            if len(ordered) != ordered[-1] - ordered[0] + 1:
                reasons.append("skipped_block_numbers_in_blocks_csv")
        if not has_import:
            reasons.append("missing_validator_import_timings")

    if (summary.get("window_seconds") or 0) <= 0:
        reasons.append("empty_measurement_window")

    wl = manifest.get("workload") or {}
    target = wl.get("target_rate_tps")
    actual = wl.get("actual_rate_tps")
    if target and actual and abs(actual - target) / target > 0.02:
        reasons.append(f"rate_deviation_exceeded: {actual:.2f} vs {target:.2f}")

    return sorted(set(reasons))


def extract_run_row(run_dir: Path, manifest: dict, summary: dict) -> dict[str, Any]:
    cfg = manifest.get("config") or {}
    wl = manifest.get("workload") or {}
    timing = manifest.get("timing") or {}
    env = manifest.get("environment") or {}
    llc = summary.get("llc") or {}
    llc_rates = [
        v["llc_miss_rate_pct"]
        for v in llc.values()
        if isinstance(v, dict) and isinstance(v.get("llc_miss_rate_pct"), (int, float))
    ]
    netem = env.get("netem") or {}
    return {
        "run_id": manifest.get("run_id", run_dir.name),
        "experiment": manifest.get("experiment", ""),
        "scenario": cfg.get("scenario", summary.get("scenario", "")),
        "variant": cfg.get("variant", summary.get("variant", "")),
        "repetition": cfg.get("repetition", summary.get("repetition", 1)),
        "queue_index": cfg.get("queue_index", 0),
        "nodes": cfg.get("nodes", 4),
        "runtime": cfg.get("runtime", summary.get("runtime", "")),
        "gas_limit": cfg.get("gas_limit", ""),
        "gas_limit_int": cfg.get("gas_limit_int", ""),
        "netem_delay_ms": netem.get("delay_ms", 0) or 0,
        "target_rate_tps": wl.get("target_rate_tps"),
        "actual_rate_tps": wl.get("actual_rate_tps"),
        "rate_error_pct": wl.get("rate_error_pct"),
        "wall_seconds": timing.get("wall_seconds"),
        # Primary metrics
        "late_blocks_pct": _lookup(summary, "blocks.late_blocks_pct"),
        "round_change_blocks": _lookup(summary, "consensus.round_change_blocks"),
        "round_change_log_events": _lookup(summary, "consensus.round_change_log_events"),
        "confirmed_tps": _lookup(summary, "throughput.confirmed_tps"),
        "mgas_per_second": _lookup(summary, "throughput.mgas_per_second"),
        "latency_p50": _lookup(summary, "latency.p50"),
        "latency_p95": _lookup(summary, "latency.p95"),
        "latency_p99": _lookup(summary, "latency.p99"),
        "inclusion_rate": _lookup(summary, "throughput.inclusion_rate"),
        "drain_seconds": _lookup(summary, "throughput.drain_seconds"),
        "drain_censored": _lookup(summary, "throughput.drain_censored"),
        "import_ms_p50": _lookup(summary, "execution.import_ms_p50"),
        "import_ms_p95": _lookup(summary, "execution.import_ms_p95"),
        "import_ms_max": _lookup(summary, "execution.import_ms_max"),
        "validate_ms_p95": _lookup(summary, "execution.validate_ms_p95"),
        "validate_ms_max": _lookup(summary, "execution.validate_ms_max"),
        "selection_ms_mean": _lookup(summary, "execution.selection_ms_mean"),
        "selection_ms_p95": _lookup(summary, "execution.selection_ms_p95"),
        "invalid_block_events": _lookup(summary, "execution.invalid_block_events"),
        # Secondary metrics
        "propagation_lag_p95": _lookup(summary, "consensus.propagation_lag_p95"),
        "propagation_lag_max": _lookup(summary, "consensus.propagation_lag_max"),
        "interval_mean": _lookup(summary, "blocks.interval_mean"),
        "interval_std": _lookup(summary, "blocks.interval_std"),
        "interval_p95": _lookup(summary, "blocks.interval_p95"),
        "interval_max": _lookup(summary, "blocks.interval_max"),
        "txs_per_block_mean": _lookup(summary, "blocks.txs_per_block_mean"),
        "txs_per_block_max": _lookup(summary, "blocks.txs_per_block_max"),
        "failed_txs": _lookup(summary, "blocks.failed_txs"),
        "pool_backlog_max": _lookup(summary, "pool.backlog_max"),
        "cpu_mean_pct": _lookup(summary, "resources.cpu_mean_pct"),
        "rss_max_mb": _lookup(summary, "resources.rss_max_mb"),
        "disk_write_mb_total": _lookup(summary, "resources.disk_write_mb_total"),
        "disk_read_mb_total": _lookup(summary, "resources.disk_read_mb_total"),
        "ratem_deferred": _lookup(summary, "ratem.transactions_deferred"),
        "ratem_aging_boosts": _lookup(summary, "ratem.aging_boost_applied"),
        "llc_miss_rate_pct": float(np.mean(llc_rates)) if llc_rates else None,
        "extra_json": json.dumps(manifest.get("extra") or {}, sort_keys=True),
    }


def cliffs_delta(x: np.ndarray, y: np.ndarray) -> float:
    if len(x) == 0 or len(y) == 0:
        return float("nan")
    gt = sum(int(np.sum(xi > y)) for xi in x)
    lt = sum(int(np.sum(xi < y)) for xi in x)
    return (gt - lt) / (len(x) * len(y))


def bootstrap_median_diff_ci(
    x: np.ndarray, y: np.ndarray, n_boot: int = 10_000, seed: int = 2026
) -> tuple[float, float, float]:
    """Returns (median(x) - median(y), ci_low, ci_high) via percentile bootstrap."""
    if len(x) == 0 or len(y) == 0:
        return float("nan"), float("nan"), float("nan")
    diff_obs = float(np.median(x) - np.median(y))
    if len(x) == 1 and len(y) == 1:
        return diff_obs, diff_obs, diff_obs
    rng = np.random.default_rng(seed)
    idx_x = rng.integers(0, len(x), size=(n_boot, len(x)))
    idx_y = rng.integers(0, len(y), size=(n_boot, len(y)))
    diffs = np.median(x[idx_x], axis=1) - np.median(y[idx_y], axis=1)
    lo, hi = np.percentile(diffs, [2.5, 97.5])
    return diff_obs, float(lo), float(hi)


def holm_adjust(p_values: list[float]) -> list[float]:
    m = len(p_values)
    indexed = sorted(enumerate(p_values), key=lambda t: (math.isnan(t[1]), t[1]))
    adjusted = [float("nan")] * m
    running_max = 0.0
    for rank, (orig_idx, p) in enumerate(indexed):
        if math.isnan(p):
            adjusted[orig_idx] = float("nan")
            continue
        adj = min(1.0, p * (m - rank))
        running_max = max(running_max, adj)
        adjusted[orig_idx] = running_max
    return adjusted


def describe_series(vals: np.ndarray) -> dict[str, float]:
    if len(vals) == 0:
        return {}
    q25, med, q75 = np.percentile(vals, [25, 50, 75])
    return {
        "n": int(len(vals)),
        "median": float(med),
        "q25": float(q25),
        "q75": float(q75),
        "iqr": float(q75 - q25),
        "mean": float(np.mean(vals)),
        "sd": float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0,
    }


def compare_pair(df: pd.DataFrame, var_a: str, var_b: str) -> list[dict]:
    """Compares variant A against baseline B on the 6 primary metrics with Holm correction."""
    sub_a = df[df["variant"] == var_a]
    sub_b = df[df["variant"] == var_b]
    rows = []
    raw_ps = []
    for col, label, better in PRIMARY_METRICS:
        xa = sub_a[col].dropna().to_numpy(dtype=float)
        yb = sub_b[col].dropna().to_numpy(dtype=float)
        diff, lo, hi = bootstrap_median_diff_ci(xa, yb)
        delta = cliffs_delta(xa, yb)
        if len(xa) >= 2 and len(yb) >= 2:
            try:
                _, p = mannwhitneyu(xa, yb, alternative="two-sided")
                p = float(p)
            except ValueError:
                p = 1.0
        else:
            p = float("nan")
        raw_ps.append(p)
        ci_crosses_zero = (not math.isnan(lo)) and (lo <= 0.0 <= hi)
        need_more = ci_crosses_zero and (not math.isnan(delta)) and (abs(delta) >= 0.33)
        rows.append(
            {
                "metric": col,
                "label": label,
                "better": better,
                "a": describe_series(xa),
                "b": describe_series(yb),
                "median_diff": diff,
                "ci95_low": lo,
                "ci95_high": hi,
                "p_raw": p,
                "cliffs_delta": delta,
                "need_more_reps": need_more,
            }
        )
    adj_ps = holm_adjust(raw_ps)
    for row, p_adj in zip(rows, adj_ps):
        row["p_holm"] = p_adj
    return rows


def _fmt_num(v: float | None) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "–"
    if abs(v) >= 100:
        return f"{v:,.1f}"
    if abs(v) >= 1:
        return f"{v:.2f}"
    return f"{v:.3f}"


def _fmt_med_iqr(stats: dict) -> str:
    if not stats:
        return "–"
    return f"{_fmt_num(stats['median'])} [{_fmt_num(stats['q25'])}, {_fmt_num(stats['q75'])}]"


def write_experiment_stats(exp: str, df_exp: pd.DataFrame, out_dir: Path) -> dict:
    variants = sorted(
        df_exp["variant"].unique(),
        key=lambda v: (VARIANT_ORDER.index(v) if v in VARIANT_ORDER else 999, v),
    )
    lines = [
        f"# Statistical Summary: `{exp}`",
        "",
        f"- Valid runs: {len(df_exp)}",
        "- Variants: " + ", ".join(f"`{v}` (n={len(df_exp[df_exp['variant']==v])})" for v in variants),
        "",
        "## Per-Variant Summary (Median [IQR] | Mean ± SD)",
        "",
        "| Metric | " + " | ".join(variants) + " |",
        "|---|" + "|".join(["---"] * len(variants)) + "|",
    ]
    for col, label in [(c, l) for c, l, _ in PRIMARY_METRICS] + SECONDARY_METRICS:
        cells = []
        for v in variants:
            vals = df_exp[df_exp["variant"] == v][col].dropna().to_numpy(dtype=float)
            s = describe_series(vals)
            if not s:
                cells.append("–")
            else:
                cells.append(f"{_fmt_med_iqr(s)} ({_fmt_num(s['mean'])}±{_fmt_num(s['sd'])})")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")

    pair_results = {}
    key_pairs = []
    if "ratem-cal" in variants:
        for base in ("vanilla-gas-io", "vanilla-timebound", "vanilla-unbounded", "vanilla-gas-tr"):
            if base in variants:
                key_pairs.append(("ratem-cal", base))
    elif len(variants) >= 2:
        for v in variants[1:]:
            key_pairs.append((v, variants[0]))

    for var_a, var_b in key_pairs:
        res = compare_pair(df_exp, var_a, var_b)
        pair_results[f"{var_a}_vs_{var_b}"] = res
        lines += [
            "",
            f"## Comparison: `{var_a}` vs `{var_b}`",
            "",
            "| Primary Metric | "
            f"`{var_a}` Med [IQR] | `{var_b}` Med [IQR] | Δ Med (95% CI) | p (raw) | p (Holm) | Cliff's δ | Adaptive rep? |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for r in res:
            ci_s = f"{_fmt_num(r['median_diff'])} [{_fmt_num(r['ci95_low'])}, {_fmt_num(r['ci95_high'])}]"
            p_raw = f"{r['p_raw']:.4g}" if not math.isnan(r["p_raw"]) else "–"
            p_holm = f"{r['p_holm']:.4g}" if not math.isnan(r["p_holm"]) else "–"
            cd = f"{r['cliffs_delta']:+.2f}" if not math.isnan(r["cliffs_delta"]) else "–"
            lines.append(
                f"| {r['label']} | {_fmt_med_iqr(r['a'])} | {_fmt_med_iqr(r['b'])} | "
                f"{ci_s} | {p_raw} | {p_holm} | {cd} | {'YES' if r['need_more_reps'] else 'no'} |"
            )

    (out_dir / f"stats_{exp}.md").write_text("\n".join(lines) + "\n")
    return pair_results


def plot_fig1_import_time(runs_df: pd.DataFrame, blocks_df: pd.DataFrame, fig_dir: Path) -> None:
    e1 = runs_df[runs_df["experiment"].isin(["E1", "pilot_E1"])]
    target_vars = [v for v in ("vanilla-unbounded", "vanilla-gas-io", "ratem-cal") if v in e1["variant"].values]
    if not target_vars or blocks_df.empty:
        return

    fig, (ax_ts, ax_box) = plt.subplots(1, 2, figsize=(8.2, 3.6), gridspec_kw={"width_ratios": [1.55, 1.0]})

    box_data = []
    box_labels = []
    for v in target_vars:
        sub_runs = e1[e1["variant"] == v].sort_values("import_ms_p95")
        if sub_runs.empty:
            continue
        # Representative run: median by import_ms_p95
        rep_id = sub_runs.iloc[len(sub_runs) // 2]["run_id"]
        b_rep = blocks_df[blocks_df["run_id"] == rep_id].dropna(subset=["import_ms"])
        if not b_rep.empty:
            per_blk = b_rep.groupby("number").agg(
                t=("observed_at", "min"), imp_max=("import_ms", "max")
            ).reset_index()
            t0 = per_blk["t"].min()
            style = VARIANT_STYLE.get(v, {"color": "#333333", "ls": "-"})
            ax_ts.plot(
                per_blk["t"] - t0,
                per_blk["imp_max"],
                color=style["color"],
                linestyle=style["ls"],
                linewidth=1.2,
                label=v,
            )
        b_all = blocks_df[blocks_df["run_id"].isin(sub_runs["run_id"])]["import_ms"].dropna().to_numpy()
        if len(b_all):
            box_data.append(b_all)
            box_labels.append(v.replace("-", "\n"))

    for ax in (ax_ts, ax_box):
        ax.axhline(2000, color="#222222", linestyle="--", linewidth=0.9, label="Period (2000 ms)" if ax is ax_ts else None)
        ax.axhline(4000, color="#000000", linestyle=":", linewidth=1.0, label="Timeout (4000 ms)" if ax is ax_ts else None)
        ax.grid(True, linestyle=":", linewidth=0.5, color="#cccccc")

    ax_ts.set_xlabel("Time from start of load (s)")
    ax_ts.set_ylabel("Max validator block import time (ms)")
    ax_ts.set_title("(a) Typical run time series (E1)")
    ax_ts.legend(loc="upper right", frameon=True, fontsize=7.8)

    if box_data:
        bp = ax_box.boxplot(
            box_data,
            tick_labels=box_labels,
            showfliers=False,
            patch_artist=True,
            medianprops={"color": "#000000", "linewidth": 1.4},
            whiskerprops={"color": "#333333"},
            capprops={"color": "#333333"},
        )
        grays = ["#d9d9d9", "#a6a6a6", "#636363"]
        for patch, g in zip(bp["boxes"], grays):
            patch.set_facecolor(g)
            patch.set_edgecolor("#222222")
    ax_box.set_ylabel("Validator import time (ms)")
    ax_box.set_title("(b) Distribution across runs (E1)")

    fig.tight_layout()
    fig.savefig(fig_dir / "fig1_import_time.png", dpi=300)
    fig.savefig(fig_dir / "fig1_import_time.svg")
    plt.close(fig)


def plot_fig2_phased_mix(runs_df: pd.DataFrame, blocks_df: pd.DataFrame, fig_dir: Path) -> None:
    e3b = runs_df[runs_df["experiment"].isin(["E3b", "pilot_E3b"])]
    target_vars = [
        v for v in ("vanilla-gas-io", "vanilla-gas-tr", "vanilla-timebound", "ratem-cal")
        if v in e3b["variant"].values
    ]
    if not target_vars or blocks_df.empty:
        return

    fig, (ax_int, ax_tps) = plt.subplots(2, 1, figsize=(7.4, 5.0), sharex=True)
    phase_bounds = [0, 22.5, 45.0, 67.5, 90.0]
    phase_names = ["Transfers", "I/O-write heavy", "CPU heavy", "Transfers"]

    for ax in (ax_int, ax_tps):
        for i in range(4):
            if i % 2 == 1:
                ax.axvspan(phase_bounds[i], phase_bounds[i + 1], color="#f0f0f0", zorder=0)
            if i > 0:
                ax.axvline(phase_bounds[i], color="#888888", linestyle=":", linewidth=0.8)
        ax.grid(True, linestyle=":", linewidth=0.5, color="#cccccc")

    for v in target_vars:
        sub_runs = e3b[e3b["variant"] == v].sort_values("late_blocks_pct")
        rep_id = sub_runs.iloc[len(sub_runs) // 2]["run_id"]
        b_rep = blocks_df[blocks_df["run_id"] == rep_id]
        per_blk = (
            b_rep.groupby("number")
            .agg(t=("observed_at", "min"), txs=("tx_count", "first"), rnd=("round", "first"))
            .sort_index()
        )
        if len(per_blk) < 3:
            continue
        t0 = per_blk["t"].iloc[0]
        rel_t = per_blk["t"] - t0
        intervals = per_blk["t"].diff()
        tps_inst = per_blk["txs"] / intervals.clip(lower=0.1)
        style = VARIANT_STYLE.get(v, {"color": "#333333", "ls": "-"})
        mask = rel_t <= 95.0
        ax_int.plot(rel_t[mask], intervals[mask], color=style["color"], linestyle=style["ls"], linewidth=1.2, label=v)
        # Mark round > 0 blocks
        rc = per_blk[mask & (per_blk["rnd"] > 0)]
        if not rc.empty:
            ax_int.scatter(rel_t.loc[rc.index], intervals.loc[rc.index], marker="x", color="#000000", s=24, zorder=5)
        ax_tps.plot(rel_t[mask], tps_inst[mask], color=style["color"], linestyle=style["ls"], linewidth=1.1, label=v)

    ax_int.axhline(2.0, color="#444444", linestyle="--", linewidth=0.8)
    ax_int.axhline(3.0, color="#000000", linestyle=":", linewidth=0.9)
    ax_int.set_ylabel("Block interval (s)")
    ax_int.legend(loc="upper right", frameon=True, ncol=2, fontsize=8)
    for i, name in enumerate(phase_names):
        mid = 0.5 * (phase_bounds[i] + phase_bounds[i + 1])
        ax_int.text(mid, 0.96, name, transform=ax_int.get_xaxis_transform(), ha="center", va="top", fontsize=8, color="#333333")

    ax_tps.set_xlabel("Elapsed load time (s)")
    ax_tps.set_ylabel("Block throughput (tx/s)")
    ax_tps.set_xlim(0, 92)

    fig.tight_layout()
    fig.savefig(fig_dir / "fig2_phased_mix.png", dpi=300)
    fig.savefig(fig_dir / "fig2_phased_mix.svg")
    plt.close(fig)


def plot_fig3_budget_curve(runs_df: pd.DataFrame, fig_dir: Path) -> None:
    e4 = runs_df[runs_df["experiment"] == "E4"]
    if e4.empty:
        return

    io_rows = e4[e4["variant"].str.startswith("ratem-io")].copy()
    cal_rows = e4[e4["variant"].str.startswith("ratem-cal-")].copy()
    if io_rows.empty and cal_rows.empty:
        return

    ncols = int(not io_rows.empty) + int(not cal_rows.empty)
    fig, axes = plt.subplots(1, ncols, figsize=(4.3 * ncols, 3.6))
    if ncols == 1:
        axes = [axes]
    idx = 0

    if not io_rows.empty:
        ax = axes[idx]
        idx += 1
        io_rows["budget"] = io_rows["variant"].str.extract(r"(\d+)").astype(float)
        g = io_rows.groupby("budget").agg(
            tps_med=("confirmed_tps", "median"),
            late_med=("late_blocks_pct", "median"),
        ).reset_index().sort_values("budget")
        ax.plot(g["budget"], g["tps_med"], "-o", color="#000000", linewidth=1.3, label="Throughput (tx/s)")
        ax.set_xlabel("RATEM io-write budget (slots/block)")
        ax.set_ylabel("Confirmed throughput (tx/s)")
        ax.grid(True, linestyle=":", linewidth=0.5, color="#cccccc")
        ax2 = ax.twinx()
        ax2.plot(g["budget"], g["late_med"], "--s", color="#666666", linewidth=1.1, label="Late blocks (%)")
        ax2.set_ylabel("Late blocks (%)")
        ax2.set_ylim(-2, 105)
        ax.set_title("(a) Static io-write budget sweep")

    if not cal_rows.empty:
        ax = axes[idx]
        cal_rows["budget_ms"] = cal_rows["variant"].str.extract(r"(\d+)").astype(float)
        g = cal_rows.groupby("budget_ms").agg(
            tps_med=("confirmed_tps", "median"),
            late_med=("late_blocks_pct", "median"),
        ).reset_index().sort_values("budget_ms")
        ax.plot(g["budget_ms"], g["tps_med"], "-o", color="#000000", linewidth=1.3, label="Throughput (tx/s)")
        ax.axvline(1600, color="#222222", linestyle=":", linewidth=1.1, label=r"$\theta\tau_0/\chi = 1600$ ms")
        ax.set_xlabel("RATEM-cal time budget (ms)")
        ax.set_ylabel("Confirmed throughput (tx/s)")
        ax.grid(True, linestyle=":", linewidth=0.5, color="#cccccc")
        ax2 = ax.twinx()
        ax2.plot(g["budget_ms"], g["late_med"], "--s", color="#666666", linewidth=1.1, label="Late blocks (%)")
        ax2.set_ylabel("Late blocks (%)")
        ax2.set_ylim(-2, 105)
        ax.set_title(r"(b) Calibrated time budget ($\hat{T}$)")
        ax.legend(loc="lower right", fontsize=8)

    fig.tight_layout()
    fig.savefig(fig_dir / "fig3_budget_curve.png", dpi=300)
    fig.savefig(fig_dir / "fig3_budget_curve.svg")
    plt.close(fig)


def copy_fig4_calibration(runs_root: Path, fig_dir: Path) -> None:
    cal_dir = runs_root / "calibration"
    for ext in ("png", "svg"):
        src = cal_dir / f"fit.{ext}"
        if src.exists():
            shutil.copy(src, fig_dir / f"fig4_calibration_fit.{ext}")


def _df_to_markdown(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    lines = [
        "| " + " | ".join(str(c) for c in cols) + " |",
        "| " + " | ".join("---" for _ in cols) + " |",
    ]
    for _, row in df.iterrows():
        lines.append("| " + " | ".join(str(row[c]) for c in cols) + " |")
    return "\n".join(lines) + "\n"


def build_paper_tables(runs_df: pd.DataFrame, tables_dir: Path) -> None:
    # Table 1: E1 & E2 main comparison
    t1_rows = []
    for exp in ("E1", "pilot_E1", "E2"):
        sub = runs_df[runs_df["experiment"] == exp]
        if sub.empty:
            continue
        for v in sorted(sub["variant"].unique(), key=lambda x: (VARIANT_ORDER.index(x) if x in VARIANT_ORDER else 99, x)):
            sv = sub[sub["variant"] == v]
            row = {"experiment": exp, "variant": v, "n": len(sv)}
            for col, _, _ in PRIMARY_METRICS:
                st = describe_series(sv[col].dropna().to_numpy(dtype=float))
                row[col] = _fmt_med_iqr(st)
            t1_rows.append(row)
    if t1_rows:
        df1 = pd.DataFrame(t1_rows)
        df1.to_csv(tables_dir / "table1_main_comparison.csv", index=False)
        (tables_dir / "table1_main_comparison.md").write_text(_df_to_markdown(df1))

    # Table 2: E3 cross-mixes (and E3b)
    t2_rows = []
    e3 = runs_df[runs_df["experiment"].isin(["E3", "E3b", "pilot_E3b"])]
    if not e3.empty:
        for (exp, scen, var), g in e3.groupby(["experiment", "scenario", "variant"]):
            row = {"experiment": exp, "scenario": scen, "variant": var, "n": len(g)}
            for col in ("late_blocks_pct", "round_change_blocks", "confirmed_tps", "latency_p95", "import_ms_p95"):
                row[col] = _fmt_med_iqr(describe_series(g[col].dropna().to_numpy(dtype=float)))
            t2_rows.append(row)
        df2 = pd.DataFrame(t2_rows)
        df2.to_csv(tables_dir / "table2_cross_mixes.csv", index=False)
        (tables_dir / "table2_cross_mixes.md").write_text(_df_to_markdown(df2))

    # Table 3: E5, E7, E9, E6
    t3_rows = []
    e_aux = runs_df[runs_df["experiment"].isin(["E5", "E7", "E9", "E6"])]
    if not e_aux.empty:
        for (exp, var, delay), g in e_aux.groupby(["experiment", "variant", "netem_delay_ms"]):
            row = {"experiment": exp, "variant": var, "netem_delay_ms": delay, "n": len(g)}
            for col in ("late_blocks_pct", "round_change_blocks", "confirmed_tps", "latency_p95", "import_ms_p95", "selection_ms_mean"):
                row[col] = _fmt_med_iqr(describe_series(g[col].dropna().to_numpy(dtype=float)))
            t3_rows.append(row)
        df3 = pd.DataFrame(t3_rows)
        df3.to_csv(tables_dir / "table3_overhead_net_hw.csv", index=False)
        (tables_dir / "table3_overhead_net_hw.md").write_text(_df_to_markdown(df3))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs_root", type=Path, help="Path to benchmark/PAPER_RUNS")
    parser.add_argument("--skip-txs", action="store_true", help="Skip concatenating global txs.csv")
    args = parser.parse_args()

    setup_matplotlib()
    runs_root = args.runs_root.resolve()
    analysis_dir = runs_root / "analysis"
    fig_dir = analysis_dir / "figures"
    tables_dir = analysis_dir / "tables"
    for d in (analysis_dir, fig_dir, tables_dir):
        d.mkdir(parents=True, exist_ok=True)

    run_rows: list[dict] = []
    invalid_runs: list[dict] = []
    valid_run_dirs: list[tuple[Path, dict]] = []

    for child in sorted(runs_root.iterdir()):
        if not child.is_dir() or child.name.startswith("_") or child.name in ("analysis", "calibration"):
            continue
        manifest_path = child / "manifest.json"
        summary_path = child / "summary.json"
        if not manifest_path.exists() or not summary_path.exists():
            continue
        manifest = json.loads(manifest_path.read_text())
        summary = json.loads(summary_path.read_text())
        reasons = verify_run_on_disk(child, manifest, summary)
        if reasons:
            if manifest.get("status") != "invalid" or manifest.get("invalid_reasons") != reasons:
                manifest["status"] = "invalid"
                manifest["invalid_reasons"] = reasons
                manifest_path.write_text(json.dumps(manifest, indent=2, default=str))
            invalid_runs.append(
                {
                    "run_id": manifest.get("run_id", child.name),
                    "experiment": manifest.get("experiment", ""),
                    "variant": (manifest.get("config") or {}).get("variant", ""),
                    "reasons": "; ".join(reasons),
                }
            )
            continue
        run_rows.append(extract_run_row(child, manifest, summary))
        valid_run_dirs.append((child, manifest))

    runs_df = pd.DataFrame(run_rows)
    runs_df.to_csv(analysis_dir / "runs.csv", index=False)
    (analysis_dir / "invalid_runs.json").write_text(json.dumps(invalid_runs, indent=2))

    # Concatenate blocks.csv across valid runs
    blocks_out = analysis_dir / "blocks.csv"
    blocks_frames: list[pd.DataFrame] = []
    block_header_written = False
    with open(blocks_out, "w", newline="") as out_f:
        writer = None
        for rdir, manifest in valid_run_dirs:
            bpath = rdir / "blocks.csv"
            if not bpath.exists():
                continue
            cfg = manifest.get("config") or {}
            prefix = [
                manifest.get("run_id", rdir.name),
                manifest.get("experiment", ""),
                cfg.get("scenario", ""),
                cfg.get("variant", ""),
                cfg.get("repetition", 1),
            ]
            with open(bpath) as in_f:
                reader = csv.reader(in_f)
                header = next(reader, None)
                if not header:
                    continue
                if not block_header_written:
                    writer = csv.writer(out_f)
                    writer.writerow(["run_id", "experiment", "scenario", "variant", "repetition", *header])
                    block_header_written = True
                for row in reader:
                    writer.writerow([*prefix, *row])

    if block_header_written:
        blocks_df = pd.read_csv(blocks_out, low_memory=False)
    else:
        blocks_df = pd.DataFrame()

    # Stream-concatenate txs.csv across valid runs (keeps memory small)
    if not args.skip_txs:
        txs_out = analysis_dir / "txs.csv"
        tx_header_written = False
        with open(txs_out, "w", newline="") as out_f:
            writer = None
            for rdir, manifest in valid_run_dirs:
                tpath = rdir / "txs.csv"
                if not tpath.exists():
                    continue
                cfg = manifest.get("config") or {}
                prefix = [
                    manifest.get("run_id", rdir.name),
                    manifest.get("experiment", ""),
                    cfg.get("scenario", ""),
                    cfg.get("variant", ""),
                    cfg.get("repetition", 1),
                ]
                with open(tpath) as in_f:
                    reader = csv.reader(in_f)
                    header = next(reader, None)
                    if not header:
                        continue
                    if not tx_header_written:
                        writer = csv.writer(out_f)
                        writer.writerow(["run_id", "experiment", "scenario", "variant", "repetition", *header])
                        tx_header_written = True
                    for row in reader:
                        writer.writerow([*prefix, *row])

    all_stats = {}
    if not runs_df.empty:
        for exp, df_exp in runs_df.groupby("experiment"):
            all_stats[str(exp)] = write_experiment_stats(str(exp), df_exp, analysis_dir)
        plot_fig1_import_time(runs_df, blocks_df, fig_dir)
        plot_fig2_phased_mix(runs_df, blocks_df, fig_dir)
        plot_fig3_budget_curve(runs_df, fig_dir)
        copy_fig4_calibration(runs_root, fig_dir)
        build_paper_tables(runs_df, tables_dir)

    (analysis_dir / "stats_all.json").write_text(json.dumps(all_stats, indent=2, default=str))
    print(
        f"Analyzed {len(runs_df)} valid runs ({len(invalid_runs)} invalid) -> {analysis_dir}"
    )


if __name__ == "__main__":
    main()
