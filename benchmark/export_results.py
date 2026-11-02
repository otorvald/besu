#!/usr/bin/env python3
"""Exports the summaries of several benchmark result directories into one CSV file (one row per
variant execution) and one Markdown report with the comparison tables.

Usage:
  python3 benchmark/export_results.py --csv out.csv --markdown out.md \\
      "benchmark/results/<run-dir>=<label>" ...
"""

import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ratem_bench.config import Scenario  # noqa: E402
from ratem_bench.report import KEY_METRICS, comparison_markdown, lookup  # noqa: E402

EXTRA_METRICS = [
    "throughput.offered_tps",
    "throughput.submitted",
    "throughput.accepted",
    "throughput.included",
    "throughput.pending_at_end",
    "latency.mean",
    "latency.p90",
    "blocks.count",
    "blocks.empty",
    "blocks.gas_per_block_mean",
    "blocks.gas_per_block_max",
    "consensus.max_round",
    "consensus.propagation_lag_p50",
    "pool.backlog_mean",
    "ratem.blocks_built",
    "ratem.selection_seconds_mean",
]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", help="result directory, optionally =label")
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--markdown", type=Path, required=True)
    parser.add_argument("--title", default="RATEM benchmark results")
    parser.add_argument("--intro", default="", help="text placed under the title")
    args = parser.parse_args()

    metrics = [key for key, *_ in KEY_METRICS] + EXTRA_METRICS
    rows = []
    sections = [f"# {args.title}", "", args.intro, ""] if args.intro else [f"# {args.title}", ""]
    for spec in args.runs:
        path, _, label = spec.partition("=")
        run_dir = Path(path)
        summaries = json.loads((run_dir / "comparison.json").read_text())
        scenario = Scenario.load(run_dir / "scenario.json")
        runtime = next(iter(summaries.values()))[0].get("runtime", "process")
        scenario.runtime = runtime
        for variant, runs in summaries.items():
            for summary in runs:
                row = {
                    "run_id": run_dir.name,
                    "label": label,
                    "scenario": scenario.name,
                    "runtime": runtime,
                    "variant": variant,
                    "extra_args": " ".join(summary.get("extra_args", [])),
                    "repetition": summary.get("repetition", 1),
                    "nodes": scenario.nodes,
                    "rate_tps": scenario.rate_tps,
                    "duration_seconds": scenario.duration_seconds,
                }
                for metric in metrics:
                    value = lookup(summary, metric)
                    row[metric] = "" if value is None else value
                rows.append(row)
        report = comparison_markdown(scenario, summaries)
        # demote the headings of the per-run report under the run section
        report = report.replace("\n## ", "\n#### ").replace("# Benchmark", "### Benchmark", 1)
        sections += [f"## {label or run_dir.name}", "", f"Run id: `{run_dir.name}`", "", report]

    args.csv.parent.mkdir(parents=True, exist_ok=True)
    with open(args.csv, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    args.markdown.write_text("\n".join(sections))
    print(f"{len(rows)} rows written to {args.csv}, report written to {args.markdown}")


if __name__ == "__main__":
    main()
