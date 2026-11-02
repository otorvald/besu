#!/usr/bin/env python3
"""Runs a QBFT benchmark scenario for every variant (e.g. vanilla vs RATEM) and compares them.

Every variant (and repetition) runs on a freshly generated network with exactly the same
pre-signed load, so the only difference between the runs is the node configuration.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ratem_bench import docker_runtime  # noqa: E402
from ratem_bench.config import Scenario, parse_cpu_list  # noqa: E402
from ratem_bench.network import Network  # noqa: E402
from ratem_bench.observer import ChainObserver  # noqa: E402
from ratem_bench.report import (  # noqa: E402
    compute_summary,
    comparison_markdown,
    write_raw,
    write_summary,
)
from ratem_bench.resources import (  # noqa: E402
    ResourceSampler,
    count_round_changes,
    scrape_prometheus,
)
from ratem_bench.workload import Accounts, build_load, setup_contracts, submit_load  # noqa: E402

LOG = logging.getLogger("benchmark")
REPO_ROOT = Path(__file__).resolve().parent.parent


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


class LoadCache:
    """The load is signed once and replayed on every network, which is deterministic."""

    def __init__(self):
        self.key = None
        self.signed = None

    def get(self, scenario, accounts, targets):
        key = (targets.load_target, targets.token, tuple(sorted(targets.gas_limits.items())))
        if key != self.key:
            LOG.info("Pre-signing %d transactions", scenario.total_transactions)
            started = time.time()
            self.signed = build_load(scenario, accounts, targets)
            self.key = key
            LOG.info("Load signed in %.1fs", time.time() - started)
        return self.signed


async def measure(scenario: Scenario, network: Network, signed: list) -> RunData:
    rpc_urls = [n.rpc_url for n in network.nodes]
    run = RunData()
    observer = ChainObserver(rpc_urls, scenario.fetch_receipts)
    run.observer = observer
    start_block = int(await _block_number(rpc_urls[0])) + 1

    run.metrics_start = {n.index: scrape_prometheus(n.metrics_url) for n in network.nodes}
    sampler = ResourceSampler({n.index: n.pid for n in network.nodes})
    sampler.start()
    observer_task = asyncio.create_task(observer.run(start_block))

    run.load_start = time.time()
    LOG.info(
        "Injecting %d txs at %.0f tx/s for %ds",
        len(signed),
        scenario.rate_tps,
        scenario.duration_seconds,
    )
    run.submits = await submit_load(scenario, signed, rpc_urls)
    run.load_end = time.time()
    accepted = {r.hash.lower() for r in run.submits if r.error is None}
    LOG.info(
        "Load injected in %.1fs, %d accepted, %d rejected",
        run.load_end - run.load_start,
        len(accepted),
        len(run.submits) - len(accepted),
    )

    # drain: wait until every accepted tx is included or the timeout expires
    deadline = time.time() + scenario.drain_timeout_seconds
    while time.time() < deadline:
        pending = len(accepted - observer.tx_inclusion.keys())
        if pending == 0:
            break
        await asyncio.sleep(1)
    # let the observer catch up with the last blocks
    await asyncio.sleep(scenario.block_period_seconds + 1)
    observer.stop()
    await observer_task
    observer.finalize()

    sampler.stop()
    run.resources = sampler.samples
    run.metrics_end = {n.index: scrape_prometheus(n.metrics_url) for n in network.nodes}
    run.round_change_events = sum(
        count_round_changes(n.log_path, run.load_start) for n in network.nodes
    )
    return run


async def _block_number(url: str) -> int:
    from ratem_bench.rpc import AsyncRpc, new_session

    async with new_session(1) as session:
        return int(await AsyncRpc(url, session).call("eth_blockNumber"), 16)


def run_variant(
    scenario: Scenario,
    variant: str,
    repetition: int,
    out_dir: Path,
    besu_bin: Path,
    cache: LoadCache,
    keep_data: bool,
) -> dict:
    accounts = Accounts.derive(scenario)
    run_dir = out_dir / f"{variant}-run{repetition}"
    network = Network(
        scenario, run_dir, besu_bin, scenario.variants[variant], accounts.funding()
    )
    LOG.info("[%s #%d] Generating a %d-node QBFT network", variant, repetition, scenario.nodes)
    network.generate()
    try:
        network.start()
        LOG.info("[%s #%d] Network ready, deploying contracts", variant, repetition)
        targets = setup_contracts(scenario, accounts, network.nodes[0].rpc_url)
        signed = cache.get(scenario, accounts, targets)
        run = asyncio.run(measure(scenario, network, signed))
    finally:
        network.stop()
        if not keep_data:
            network.cleanup_databases()

    summary = compute_summary(scenario, variant, run)
    summary["repetition"] = repetition
    summary["runtime"] = scenario.runtime
    if scenario.runtime == "docker":
        summary["node_layout"] = docker_runtime.describe(network)
    write_raw(run_dir, run)
    write_summary(run_dir, summary)
    t = summary["throughput"]
    lat = summary["latency"]
    LOG.info(
        "[%s #%d] confirmed %.1f tx/s, latency p50 %.2fs p95 %.2fs, inclusion %.1f%%, "
        "round changes %d",
        variant,
        repetition,
        t["confirmed_tps"],
        lat.get("p50") or 0,
        lat.get("p95") or 0,
        t["inclusion_rate"],
        summary["consensus"]["round_change_blocks"],
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path, help="scenario JSON file")
    parser.add_argument("--variants", help="comma separated subset of the scenario variants")
    parser.add_argument("--repeat", type=int, default=1, help="repetitions per variant")
    parser.add_argument(
        "--besu", type=Path, default=REPO_ROOT / "build/install/besu/bin/besu"
    )
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "results")
    parser.add_argument("--keep-data", action="store_true", help="keep the chain databases")
    parser.add_argument("--rate", type=float, help="override the offered load, tx/s")
    parser.add_argument("--duration", type=int, help="override the load duration, seconds")
    parser.add_argument("--nodes", type=int, help="override the number of validators")
    parser.add_argument(
        "--runtime", choices=["process", "docker"], help="override how the nodes are run"
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"
    )
    scenario = Scenario.load(args.scenario)
    if args.rate:
        scenario.rate_tps = args.rate
    if args.duration:
        scenario.duration_seconds = args.duration
    if args.nodes:
        scenario.nodes = args.nodes
    if args.runtime:
        scenario.runtime = args.runtime
    if scenario.runtime == "docker":
        # validate the core layout early, and keep the harness off the node cores
        docker_runtime.allocate_cpusets(scenario)
        harness = docker_runtime.threads_of(parse_cpu_list(scenario.docker.harness_cores))
        os.sched_setaffinity(0, harness)
        LOG.info("Docker runtime, load generator pinned to CPUs %s", harness)
    variants = args.variants.split(",") if args.variants else list(scenario.variants)
    unknown = set(variants) - set(scenario.variants)
    if unknown:
        parser.error(f"Unknown variants {unknown}, available: {list(scenario.variants)}")
    if not args.besu.exists():
        parser.error(f"Besu binary not found at {args.besu}, run ./gradlew installDist first")

    out_dir = args.out / f"{scenario.name}-{time.strftime('%Y%m%d-%H%M%S')}"
    out_dir.mkdir(parents=True)
    (out_dir / "scenario.json").write_text(args.scenario.read_text())

    cache = LoadCache()
    summaries: dict[str, list[dict]] = {v: [] for v in variants}
    # interleave variants across repetitions, so slow drifts of the machine affect all of them
    for repetition in range(1, args.repeat + 1):
        for variant in variants:
            summaries[variant].append(
                run_variant(scenario, variant, repetition, out_dir, args.besu, cache, args.keep_data)
            )

    report = comparison_markdown(scenario, summaries)
    (out_dir / "comparison.md").write_text(report)
    (out_dir / "comparison.json").write_text(json.dumps(summaries, indent=2, default=str))
    print("\n" + report)
    LOG.info("Results written to %s", out_dir)


if __name__ == "__main__":
    main()
