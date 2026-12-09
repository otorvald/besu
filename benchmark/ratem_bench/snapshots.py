"""Network snapshot creation and fast restoration for reproducible, accelerated benchmark runs (I11)."""

import hashlib
import json
import logging
import os
import shutil
from dataclasses import asdict
from pathlib import Path

from .config import Scenario, VariantConfig
from .network import METRICS_BASE_PORT, P2P_BASE_PORT, RPC_BASE_PORT, Network, Node
from .workload import Accounts, Targets, setup_contracts

LOG = logging.getLogger("benchmark.snapshots")


def snapshot_key(scenario: Scenario, gas_limit: str) -> str:
    all_items = scenario.all_workload_items()
    prefill = 0
    if any(item.type == "io_read" for item in all_items):
        prefill = max(item.size for item in all_items if item.type == "io_read") * 20
    item_keys = sorted({f"{it.type}:{it.size}" for it in all_items})
    payload = {
        "nodes": scenario.nodes,
        "chain_id": scenario.chain_id,
        "block_period_seconds": scenario.block_period_seconds,
        "request_timeout_seconds": scenario.request_timeout_seconds,
        "gas_limit": gas_limit.lower(),
        "senders": scenario.senders,
        "seed": scenario.seed,
        "gas_limit_multiplier": scenario.gas_limit_multiplier,
        "prefill": prefill,
        "items": item_keys,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:12]
    return f"snap-n{scenario.nodes}-g{gas_limit.lower()}-p{prefill}-{digest}"


def ensure_snapshot(
    scenario: Scenario,
    gas_limit: str,
    snapshots_dir: Path,
    besu_bin: Path,
    accounts: Accounts,
) -> Path:
    """Creates (once) a clean stopped network snapshot with contracts deployed and slots prefilled."""
    snapshots_dir.mkdir(parents=True, exist_ok=True)
    snap_id = snapshot_key(scenario, gas_limit)
    snap_dir = snapshots_dir / snap_id
    ready_file = snap_dir / "ready.json"
    if ready_file.exists():
        return snap_dir

    build_dir = snapshots_dir / f".building-{snap_id}"
    if build_dir.exists():
        shutil.rmtree(build_dir)

    LOG.info("Building network snapshot %s (gasLimit=%s)...", snap_id, gas_limit)
    vc = VariantConfig(args=[], gas_limit=gas_limit)
    net = Network(scenario, build_dir, besu_bin, vc, accounts.funding())
    net.generate()
    try:
        net.start()
        targets = setup_contracts(scenario, accounts, net.nodes[0].rpc_url)
    finally:
        net.stop()

    # Clean ephemeral runtime files before freezing snapshot
    nodes_meta = []
    for node in net.nodes:
        for fname in ("besu.networks", "besu.ports", "static-nodes.json", "ratem-alpha.json"):
            p = node.data_dir / fname
            if p.exists():
                p.unlink()
        log_p = node.data_dir.parent / "besu.log"
        if log_p.exists():
            log_p.unlink()
        nodes_meta.append({"index": node.index, "public_key": node.public_key})

    (build_dir / "targets.json").write_text(json.dumps(asdict(targets), indent=2))
    (build_dir / "nodes_meta.json").write_text(json.dumps(nodes_meta, indent=2))
    (build_dir / "ready.json").write_text(json.dumps({"snapshot_id": snap_id, "gas_limit": gas_limit}, indent=2))

    if snap_dir.exists():
        shutil.rmtree(snap_dir)
    build_dir.rename(snap_dir)
    os.sync()
    LOG.info("Snapshot %s ready at %s", snap_id, snap_dir)
    return snap_dir


def restore_snapshot(
    snap_dir: Path,
    run_dir: Path,
    scenario: Scenario,
    besu_bin: Path,
    variant_config: VariantConfig,
    accounts: Accounts,
) -> tuple[Network, Targets]:
    """Copies a clean snapshot into run_dir and reconstructs Network + Targets."""
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    shutil.copytree(snap_dir / "network", run_dir / "network")
    nodes_meta = json.loads((snap_dir / "nodes_meta.json").read_text())
    targets_raw = json.loads((snap_dir / "targets.json").read_text())
    targets = Targets(**targets_raw)

    nodes: list[Node] = []
    for meta in nodes_meta:
        idx = int(meta["index"])
        src_data = snap_dir / f"node{idx}" / "data"
        dst_data = run_dir / f"node{idx}" / "data"
        shutil.copytree(src_data, dst_data)
        nodes.append(
            Node(
                index=idx,
                data_dir=dst_data,
                p2p_port=P2P_BASE_PORT + (idx - 1),
                rpc_port=RPC_BASE_PORT + (idx - 1),
                metrics_port=METRICS_BASE_PORT + (idx - 1),
                public_key=meta["public_key"],
            )
        )

    # Uniform OS cache handling across all runs
    os.sync()

    net = Network(
        scenario=scenario,
        run_dir=run_dir,
        besu_bin=besu_bin,
        extra_args=variant_config,
        funded_accounts=accounts.funding(),
        nodes=nodes,
    )
    return net, targets
