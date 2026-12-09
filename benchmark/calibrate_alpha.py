#!/usr/bin/env python3
"""Calibrates the RATEM linear execution-time model alpha_k via Non-Negative Least Squares (NNLS).

Usage:
    python3 benchmark/calibrate_alpha.py \
        --train <run_dir_1> <run_dir_2> ... \
        --holdout <holdout_run_dir_1> ... \
        --out-dir benchmark/PAPER_RUNS/calibration \
        --name alpha_ccd1.json
"""

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.optimize import nnls

FEATURES = ["cpu_cost", "io_read_cost", "io_write_cost", "memory_cost", "tx_count"]


def load_block_samples(
    run_dirs: list[Path],
    target_mode: str = "import_p95",
    exclude_warmup: bool = True,
    min_txs: int = 10,
) -> list[dict]:
    """Aggregates per-node rows in blocks.csv into one sample per steady-state non-empty block."""
    samples: list[dict] = []
    for run_dir in run_dirs:
        blocks_csv = run_dir / "blocks.csv"
        manifest_path = run_dir / "manifest.json"
        if not blocks_csv.exists():
            raise FileNotFoundError(f"Missing blocks.csv in {run_dir}")
        scenario = run_dir.name
        warmup_s = 10.0
        duration_s = 60.0
        if manifest_path.exists():
            m = json.loads(manifest_path.read_text())
            if m.get("status") == "invalid":
                continue
            cfg = m.get("config", {})
            scenario = cfg.get("scenario", scenario)
            warmup_s = float(cfg.get("warmup_seconds", 10.0))
            duration_s = float(cfg.get("duration_seconds", 60.0))

        by_block: dict[int, list[dict]] = defaultdict(list)
        with open(blocks_csv) as f:
            for row in csv.DictReader(f):
                num = int(row["number"])
                by_block[num].append(row)

        if not by_block:
            continue
        sorted_nums = sorted(by_block)
        t0 = float(by_block[sorted_nums[0]][0]["observed_at"])

        for num in sorted_nums:
            rows = by_block[num]
            tx_count = int(rows[0]["tx_count"])
            if tx_count < min_txs:
                continue
            obs_t = float(rows[0]["observed_at"])
            if exclude_warmup and (obs_t - t0 < warmup_s or obs_t - t0 > duration_s + 2.0):
                continue
            # Resource vector (propagated from leader row)
            cpu = _first_float(rows, "cpu_cost")
            io_read = _first_float(rows, "io_read_cost")
            io_write = _first_float(rows, "io_write_cost")
            mem = _first_float(rows, "memory_cost")
            if None in (cpu, io_read, io_write, mem):
                continue

            import_times = [float(r["import_ms"]) for r in rows if r.get("import_ms") not in ("", None)]
            validate_times = [float(r["validate_ms"]) for r in rows if r.get("validate_ms") not in ("", None)]
            if not import_times:
                continue

            import_p95 = float(np.percentile(import_times, 95))
            import_max = float(max(import_times))
            val_max = float(max(validate_times)) if validate_times else import_max
            val_p95 = float(np.percentile(validate_times, 95)) if validate_times else import_p95

            target_ms = {
                "import_p95": import_p95,
                "import_max": import_max,
                "validate_p95": val_p95,
                "validate_max": val_max,
                "exec_max": max(import_max, val_max),
            }[target_mode]

            samples.append(
                {
                    "run_id": run_dir.name,
                    "scenario": scenario,
                    "block": num,
                    "tx_count": float(tx_count),
                    "cpu_cost": cpu,
                    "io_read_cost": io_read,
                    "io_write_cost": io_write,
                    "memory_cost": mem,
                    "import_p95_ms": import_p95,
                    "import_max_ms": import_max,
                    "validate_max_ms": val_max,
                    "target_ms": target_ms,
                }
            )
    return samples


def _first_float(rows: list[dict], key: str) -> float | None:
    for r in rows:
        v = r.get(key)
        if v not in ("", None):
            return float(v)
    return None


def design_matrix(samples: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    X = np.array([[s[col] for col in FEATURES] for s in samples], dtype=np.float64)
    y_ns = np.array([s["target_ms"] * 1e6 for s in samples], dtype=np.float64)
    return X, y_ns


def evaluate(X: np.ndarray, y_ns: np.ndarray, coef: np.ndarray) -> dict:
    pred_ns = X @ coef
    resid_ns = y_ns - pred_ns
    ss_res = float(np.sum(resid_ns**2))
    ss_tot = float(np.sum((y_ns - np.mean(y_ns)) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else float("nan")
    rel_err = np.abs(resid_ns) / np.maximum(y_ns, 1.0) * 100.0
    return {
        "n_blocks": int(len(y_ns)),
        "r2": round(r2, 4),
        "mae_ms": round(float(np.mean(np.abs(resid_ns)) / 1e6), 3),
        "rmse_ms": round(float(math.sqrt(np.mean(resid_ns**2)) / 1e6), 3),
        "median_rel_err_pct": round(float(np.median(rel_err)), 2),
        "p95_rel_err_pct": round(float(np.percentile(rel_err, 95)), 2),
        "pred_ms": pred_ns / 1e6,
        "actual_ms": y_ns / 1e6,
    }


def plot_fit(train_eval: dict, holdout_eval: dict | None, out_dir: Path) -> None:
    plt.rcParams.update(
        {
            "font.family": "serif",
            "font.serif": ["Times New Roman", "Liberation Serif", "DejaVu Serif"],
            "font.size": 10,
            "axes.edgecolor": "#222222",
            "axes.linewidth": 0.8,
        }
    )
    fig, ax = plt.subplots(figsize=(5.6, 4.4))
    ax.scatter(
        train_eval["actual_ms"],
        train_eval["pred_ms"],
        s=20,
        marker="o",
        facecolors="none",
        edgecolors="#555555",
        linewidths=0.8,
        label=f"Train (n={train_eval['n_blocks']}, R²={train_eval['r2']:.3f})",
    )
    max_val = max(float(np.max(train_eval["actual_ms"])), float(np.max(train_eval["pred_ms"])))
    if holdout_eval is not None and holdout_eval["n_blocks"] > 0:
        ax.scatter(
            holdout_eval["actual_ms"],
            holdout_eval["pred_ms"],
            s=28,
            marker="^",
            color="#111111",
            alpha=0.85,
            label=(
                f"Holdout io_heavy_mixed (n={holdout_eval['n_blocks']}, "
                f"med err={holdout_eval['median_rel_err_pct']:.1f}%, "
                f"p95={holdout_eval['p95_rel_err_pct']:.1f}%)"
            ),
        )
        max_val = max(
            max_val,
            float(np.max(holdout_eval["actual_ms"])),
            float(np.max(holdout_eval["pred_ms"])),
        )

    lim = max_val * 1.08
    ax.plot([0, lim], [0, lim], linestyle="--", color="#000000", linewidth=1.0, label="y = x")
    ax.set_xlim(0, lim)
    ax.set_ylim(0, lim)
    ax.set_xlabel("Actual validator block import time (ms)")
    ax.set_ylabel(r"Predicted time $\hat{T} = \sum_k \alpha_k x_k$ (ms)")
    ax.grid(True, linestyle=":", linewidth=0.5, color="#bbbbbb")
    ax.legend(frameon=True, fontsize=8.5, loc="upper left")
    fig.tight_layout()
    fig.savefig(out_dir / "fit.png", dpi=300)
    fig.savefig(out_dir / "fit.svg")
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", nargs="+", type=Path, required=True, help="Training E0.a run dirs")
    parser.add_argument("--holdout", nargs="*", type=Path, default=[], help="Holdout E0.a run dirs")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output calibration directory")
    parser.add_argument("--name", default="alpha_ccd1.json", help="Output alpha JSON filename")
    parser.add_argument(
        "--target",
        choices=["import_p95", "import_max", "validate_p95", "validate_max", "exec_max"],
        default="import_p95",
        help="Target validator timing metric per block",
    )
    args = parser.parse_args()

    train_samples = load_block_samples(args.train, target_mode=args.target)
    if len(train_samples) < 10:
        raise RuntimeError(f"Not enough training block samples ({len(train_samples)}) for NNLS fit")

    X_train, y_train = design_matrix(train_samples)
    # Column scaling improves numerical conditioning of NNLS when cpu_cost >> io_write_cost
    scales = np.maximum(np.max(X_train, axis=0), 1.0)
    coef_scaled, _ = nnls(X_train / scales, y_train)
    coef = coef_scaled / scales

    train_eval = evaluate(X_train, y_train, coef)

    holdout_eval = None
    if args.holdout:
        holdout_samples = load_block_samples(args.holdout, target_mode=args.target)
        if holdout_samples:
            X_hold, y_hold = design_matrix(holdout_samples)
            holdout_eval = evaluate(X_hold, y_hold, coef)

    args.out_dir.mkdir(parents=True, exist_ok=True)

    alpha_payload = {
        "alpha_cpu_ns_per_gas": round(float(coef[0]), 6),
        "alpha_read_ns": round(float(coef[1]), 3),
        "alpha_write_ns": round(float(coef[2]), 3),
        "alpha_mem_ns_per_word": round(float(coef[3]), 6),
        "intercept_ns_per_tx": round(float(coef[4]), 3),
        "target_metric": args.target,
        "train": {k: v for k, v in train_eval.items() if k not in ("pred_ms", "actual_ms")},
        "holdout": (
            {k: v for k, v in holdout_eval.items() if k not in ("pred_ms", "actual_ms")}
            if holdout_eval
            else None
        ),
        "train_runs": [p.name for p in args.train],
        "holdout_runs": [p.name for p in args.holdout],
    }

    alpha_path = args.out_dir / args.name
    alpha_path.write_text(json.dumps(alpha_payload, indent=2))
    plot_fit(train_eval, holdout_eval, args.out_dir)

    g2_r2_ok = train_eval["r2"] >= 0.8
    g2_hold_ok = (
        holdout_eval is not None
        and holdout_eval["median_rel_err_pct"] <= 15.0
        and holdout_eval["p95_rel_err_pct"] <= 30.0
    )

    lines = [
        f"# RATEM Calibration Report (`{args.name}`)",
        "",
        f"- Target metric: `{args.target}`",
        f"- Train runs ({len(args.train)}): {', '.join(p.name for p in args.train)}",
        f"- Holdout runs ({len(args.holdout)}): {', '.join(p.name for p in args.holdout)}",
        "",
        "## Fitted NNLS Coefficients",
        "",
        "| Parameter | Value |",
        "|---|---|",
        f"| `alpha_cpu_ns_per_gas` | {alpha_payload['alpha_cpu_ns_per_gas']} |",
        f"| `alpha_read_ns` | {alpha_payload['alpha_read_ns']} |",
        f"| `alpha_write_ns` | {alpha_payload['alpha_write_ns']} |",
        f"| `alpha_mem_ns_per_word` | {alpha_payload['alpha_mem_ns_per_word']} |",
        f"| `intercept_ns_per_tx` | {alpha_payload['intercept_ns_per_tx']} |",
        "",
        "## Fit Quality & Gate G2 Check",
        "",
        "| Split | Blocks | R² | MAE (ms) | RMSE (ms) | Median Rel Err (%) | p95 Rel Err (%) |",
        "|---|---|---|---|---|---|---|",
        f"| Train | {train_eval['n_blocks']} | {train_eval['r2']} | {train_eval['mae_ms']} | {train_eval['rmse_ms']} | {train_eval['median_rel_err_pct']} | {train_eval['p95_rel_err_pct']} |",
    ]
    if holdout_eval:
        lines.append(
            f"| Holdout (`io_heavy_mixed`) | {holdout_eval['n_blocks']} | {holdout_eval['r2']} | {holdout_eval['mae_ms']} | {holdout_eval['rmse_ms']} | {holdout_eval['median_rel_err_pct']} | {holdout_eval['p95_rel_err_pct']} |"
        )
    lines += [
        "",
        f"- G2 R² ≥ 0.8 (train): {'PASS' if g2_r2_ok else 'FAIL'}",
        f"- G2 Holdout median ≤ 15% & p95 ≤ 30%: {'PASS' if g2_hold_ok else 'FAIL'}",
        "",
        "![Calibration fit](fit.png)",
    ]
    (args.out_dir / "calibration_report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
