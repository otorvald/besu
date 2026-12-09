#!/usr/bin/env python3
"""Stage-based resumable orchestrator for RATEM paper experiments (30-40 min batches).

Every completed run is immediately recorded in benchmark/PAPER_RUNS/PROGRESS.md,
and every completed stage writes benchmark/PAPER_RUNS/stages/<stage>.md.
Valid runs are skipped automatically on resume; invalid runs are preserved with
an `_invalid_tryN` suffix before retry.
"""

import argparse
import copy
import json
import logging
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ratem_bench.config import Scenario, VariantConfig  # noqa: E402
from ratem_bench.runner import execute_run  # noqa: E402

LOG = logging.getLogger("paper_stage")
BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
BESU_BIN = REPO_ROOT / "build/install/besu/bin/besu"
RUNS_ROOT = BENCH_DIR / "PAPER_RUNS"
SCENARIOS_DIR = BENCH_DIR / "scenarios"
PROGRESS_MD = RUNS_ROOT / "PROGRESS.md"
STAGES_DIR = RUNS_ROOT / "stages"


def _archive_if_invalid_or_incomplete(run_dir: Path) -> bool:
    """Returns True if run_dir already has a valid manifest (should skip).
    If incomplete or invalid, archives it under `<name>_invalid_tryN` and returns False."""
    if not run_dir.exists():
        return False
    manifest_p = run_dir / "manifest.json"
    if manifest_p.exists():
        try:
            m = json.loads(manifest_p.read_text())
            if m.get("status") == "valid":
                return True
        except json.JSONDecodeError:
            pass
    # Archive instead of deleting (TZ §0.4)
    attempt = 1
    while (run_dir.parent / f"{run_dir.name}_invalid_try{attempt}").exists():
        attempt += 1
    target = run_dir.parent / f"{run_dir.name}_invalid_try{attempt}"
    run_dir.rename(target)
    LOG.info("Archived previous invalid/incomplete run %s -> %s", run_dir.name, target.name)
    return False


def _append_progress_row(manifest: dict, summary: dict) -> None:
    PROGRESS_MD.parent.mkdir(parents=True, exist_ok=True)
    if not PROGRESS_MD.exists():
        PROGRESS_MD.write_text("# RATEM Paper Experiments — Журнал прогресу\n\n")
    text = PROGRESS_MD.read_text()
    marker = "## Таблиця виконаних прогонів (автоматичний лог)"
    header = (
        f"\n{marker}\n\n"
        "| Час | Run ID | Експеримент | Варіант | Статус | Wall (s) | TPS | Late (%) | RC blk | Import p95 (ms) | Примітка |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    if marker not in text:
        text = text.rstrip() + "\n" + header
    ex = summary.get("execution") or {}
    tp = summary.get("throughput") or {}
    bl = summary.get("blocks") or {}
    cs = summary.get("consensus") or {}
    ts = time.strftime("%Y-%m-%d %H:%M")
    wall = manifest.get("timing", {}).get("wall_seconds", 0.0)
    tps = tp.get("confirmed_tps")
    late = bl.get("late_blocks_pct")
    rc = cs.get("round_change_blocks")
    imp = ex.get("import_ms_p95")
    note = "; ".join(manifest.get("invalid_reasons") or []) or "ok"
    row = (
        f"| {ts} | `{manifest['run_id']}` | {manifest['experiment']} | "
        f"`{manifest['config']['variant']}` | **{manifest['status']}** | "
        f"{wall:.1f} | {f'{tps:.1f}' if tps is not None else '–'} | "
        f"{f'{late:.1f}' if late is not None else '–'} | "
        f"{rc if rc is not None else '–'} | "
        f"{f'{imp:.1f}' if imp is not None else '–'} | {note} |\n"
    )
    PROGRESS_MD.write_text(text + row)


def _write_stage_md(stage_name: str, results: list[tuple[dict, dict]], extra_notes: list[str] | None = None) -> Path:
    STAGES_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# Stage `{stage_name}` Summary",
        "",
        f"- Generated: {time.strftime('%Y-%m-%d %H:%M:%S %z')}",
        f"- Total runs in stage: {len(results)}",
        f"- Valid: {sum(1 for m, _ in results if m['status'] == 'valid')}",
        f"- Invalid: {sum(1 for m, _ in results if m['status'] != 'valid')}",
        "",
        "| Run ID | Variant | Status | Wall (s) | TPS | Late (%) | RC blk | Import p95 (ms) | Validate p95 (ms) | Sel mean (ms) | Inclusion (%) |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for m, s in results:
        tp = s.get("throughput") or {}
        bl = s.get("blocks") or {}
        cs = s.get("consensus") or {}
        ex = s.get("execution") or {}
        lines.append(
            f"| `{m['run_id']}` | `{m['config']['variant']}` | **{m['status']}** | "
            f"{m['timing']['wall_seconds']:.1f} | "
            f"{tp.get('confirmed_tps', 0.0):.1f} | "
            f"{bl.get('late_blocks_pct', 0.0):.1f} | "
            f"{cs.get('round_change_blocks', 0)} | "
            f"{(ex.get('import_ms_p95') or 0.0):.1f} | "
            f"{(ex.get('validate_ms_p95') or 0.0):.1f} | "
            f"{(ex.get('selection_ms_mean') or 0.0):.1f} | "
            f"{tp.get('inclusion_rate', 0.0):.1f} |"
        )
    if extra_notes:
        lines += ["", "## Notes", ""] + [f"- {n}" for n in extra_notes]
    out_path = STAGES_DIR / f"{stage_name}.md"
    out_path.write_text("\n".join(lines) + "\n")
    return out_path


def run_resumable(
    *,
    run_id: str,
    experiment: str,
    scenario: Scenario,
    variant: str,
    variant_config: VariantConfig,
    repetition: int,
    queue_index: int,
    require_resource_vectors: bool = False,
    collect_llc: bool = False,
    extra_manifest: dict | None = None,
) -> tuple[dict, dict]:
    run_dir = RUNS_ROOT / run_id
    if _archive_if_invalid_or_incomplete(run_dir):
        LOG.info("[%s] Already valid on disk — skipping (resume)", run_id)
        return (
            json.loads((run_dir / "manifest.json").read_text()),
            json.loads((run_dir / "summary.json").read_text()),
        )
    manifest, summary = execute_run(
        run_id=run_id,
        experiment=experiment,
        scenario=scenario,
        variant=variant,
        variant_config=variant_config,
        repetition=repetition,
        queue_index=queue_index,
        runs_root=RUNS_ROOT,
        repo_root=REPO_ROOT,
        besu_bin=BESU_BIN,
        use_snapshot=True,
        collect_llc=collect_llc,
        require_resource_vectors=require_resource_vectors,
        extra_manifest=extra_manifest,
    )
    _append_progress_row(manifest, summary)
    return manifest, summary


def run_gas_probe() -> None:
    """Measures exact eth_estimateGas of writeSlots(100) vs burnCpu(N) on a quick local node."""
    from eth_abi import encode
    from web3 import Web3
    from web3.middleware import ExtraDataToPOAMiddleware
    from ratem_bench.network import Network
    from ratem_bench.workload import Accounts, SEL_BURN_CPU, SEL_WRITE_SLOTS, setup_contracts

    s = Scenario.load(SCENARIOS_DIR / "smoke.json")
    s.nodes = 1
    s.runtime = "process"
    s.senders = 2
    accounts = Accounts.derive(s)
    probe_dir = RUNS_ROOT / "_gas_probe"
    net = Network(s, probe_dir, BESU_BIN, VariantConfig(), accounts.funding())
    net.generate()
    try:
        net.start(timeout=60.0)
        targets = setup_contracts(s, accounts, net.nodes[0].rpc_url)
        w3 = Web3(Web3.HTTPProvider(net.nodes[0].rpc_url))
        w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        sender = accounts.senders[0].address
        io_gas = w3.eth.estimate_gas(
            {"from": sender, "to": targets.load_target, "data": SEL_WRITE_SLOTS + encode(["uint256"], [100])}
        )
        print(f"writeSlots(100) gas = {io_gas}")
        for n in (3000, 3250, 3300):
            cg = w3.eth.estimate_gas(
                {"from": sender, "to": targets.load_target, "data": SEL_BURN_CPU + encode(["uint256"], [n])}
            )
            print(f"burnCpu({n}) gas = {cg} (diff={cg - io_gas:+d})")
    finally:
        net.stop()
        shutil.rmtree(probe_dir, ignore_errors=True)


def run_smoke_suite() -> tuple[bool, list[tuple[dict, dict]]]:
    """Runs smoke self-test across all 7 variant types in Docker runtime."""
    base = Scenario.load(SCENARIOS_DIR / "smoke.json")
    base.runtime = "docker"
    dummy_alpha = RUNS_ROOT / "_smoke_alpha.json"
    dummy_alpha.parent.mkdir(parents=True, exist_ok=True)
    dummy_alpha.write_text(
        json.dumps(
            {
                "alpha_cpu_ns_per_gas": 20.0,
                "alpha_read_ns": 2000.0,
                "alpha_write_ns": 100000.0,
                "alpha_mem_ns_per_word": 1.0,
                "intercept_ns_per_tx": 50000.0,
            },
            indent=2,
        )
    )

    variants = {
        "vanilla-unbounded": VariantConfig(args=[]),
        "vanilla-gas-io": VariantConfig(args=[], gas_limit="0x3938700"),
        "vanilla-timebound": VariantConfig(args=["--poa-block-txs-selection-max-time=30"]),
        "measure-only": VariantConfig(args=["--Xratem-measure-only"]),
        "ratem-4000": VariantConfig(args=["--Xratem-enabled"]),
        "ratem-8000": VariantConfig(
            args=["--Xratem-enabled", "--Xratem-max-io-write=8000", "--Xratem-max-io-read=30000"]
        ),
        "ratem-cal": VariantConfig(
            args=["--Xratem-enabled", "--Xratem-time-budget-ms=1600"],
            alpha_file=str(dummy_alpha),
        ),
    }

    results = []
    all_ok = True
    for q_idx, (vname, vc) in enumerate(variants.items(), start=1):
        s = copy.deepcopy(base)
        s.variants = {vname: vc}
        need_rv = vname in ("measure-only", "ratem-4000", "ratem-8000", "ratem-cal")
        m, sm = run_resumable(
            run_id=f"smoke-{vname}-r1",
            experiment="smoke",
            scenario=s,
            variant=vname,
            variant_config=vc,
            repetition=1,
            queue_index=q_idx,
            require_resource_vectors=need_rv,
        )
        results.append((m, sm))
        all_ok = all_ok and (m["status"] == "valid")
        ex = sm.get("execution", {})
        LOG.info(
            "[SMOKE %s] status=%s wall=%.1fs tps=%.1f import_p95=%.1fms val_p95=%.1fms sel_mean=%.1fms",
            vname,
            m["status"],
            m["timing"]["wall_seconds"],
            sm.get("throughput", {}).get("confirmed_tps", 0.0),
            ex.get("import_ms_p95") or 0.0,
            ex.get("validate_ms_p95") or 0.0,
            ex.get("selection_ms_mean") or 0.0,
        )
    _write_stage_md("smoke", results)
    return all_ok, results


def run_e11() -> tuple[bool, list[tuple[dict, dict]]]:
    """Runs E11 compatibility test: 1 node ratem-8000 + 3 vanilla nodes, 2 reps (90s load)."""
    base = Scenario.load(SCENARIOS_DIR / "io_heavy_mixed.json")
    base.runtime = "docker"
    base.rate_tps = 130.0
    base.duration_seconds = 90
    base.warmup_seconds = 15
    base.drain_timeout_seconds = 30

    vc = VariantConfig(
        args=[],
        per_node_args={
            "1": ["--Xratem-enabled", "--Xratem-max-io-write=8000", "--Xratem-max-io-read=30000"]
        },
    )

    results = []
    all_ok = True
    notes = []
    for rep in (1, 2):
        s = copy.deepcopy(base)
        s.variants = {"mixed-1ratem-3vanilla": vc}
        m, sm = run_resumable(
            run_id=f"E11-mixed-r{rep}",
            experiment="E11",
            scenario=s,
            variant="mixed-1ratem-3vanilla",
            variant_config=vc,
            repetition=rep,
            queue_index=rep,
            require_resource_vectors=True,
        )
        results.append((m, sm))
        ex = sm.get("execution", {})
        wall = m["timing"]["wall_seconds"]
        invalid_blocks = ex.get("invalid_block_events", 0)
        ok = m["status"] == "valid" and invalid_blocks == 0 and wall <= 240.0
        all_ok = all_ok and ok
        notes.append(
            f"Rep {rep}: status={m['status']}, wall={wall:.1f}s (<=240s: {wall <= 240.0}), "
            f"invalid_block_events={invalid_blocks}"
        )
        LOG.info(
            "[E11 #%d] status=%s wall=%.1fs tps=%.1f late=%.1f%% rc=%d invalid_blk=%d import_p95=%.1fms",
            rep,
            m["status"],
            wall,
            sm.get("throughput", {}).get("confirmed_tps", 0.0),
            sm.get("blocks", {}).get("late_blocks_pct", 0.0),
            sm.get("consensus", {}).get("round_change_blocks", 0),
            invalid_blocks,
            ex.get("import_ms_p95") or 0.0,
        )
    _write_stage_md("E11", results, extra_notes=notes)
    return all_ok, results


def run_e0_a() -> tuple[bool, list[tuple[dict, dict]]]:
    """Batch B1 (~15-20 min): E0.a data collection (8 runs) + NNLS alpha_k calibration."""
    mixes = [
        ("transfers_only", False),
        ("io_write_heavy", False),
        ("cpu_heavy", False),
        ("io_heavy_mixed", True),  # holdout
    ]
    vc = VariantConfig(args=["--Xratem-measure-only"])
    results = []
    train_dirs: list[Path] = []
    holdout_dirs: list[Path] = []
    all_ok = True
    q_idx = 0

    for rep in (1, 2):
        for scen_name, is_holdout in mixes:
            q_idx += 1
            s = Scenario.load(SCENARIOS_DIR / f"{scen_name}.json")
            s.runtime = "docker"
            s.rate_tps = 100.0
            s.duration_seconds = 60
            s.warmup_seconds = 10
            s.drain_timeout_seconds = 30
            s.variants = {"measure-only": vc}
            run_id = f"E0a-{scen_name}-r{rep}"
            m, sm = run_resumable(
                run_id=run_id,
                experiment="E0a",
                scenario=s,
                variant="measure-only",
                variant_config=vc,
                repetition=rep,
                queue_index=q_idx,
                require_resource_vectors=True,
                extra_manifest={"split": "holdout" if is_holdout else "train"},
            )
            results.append((m, sm))
            if m["status"] == "valid":
                if is_holdout:
                    holdout_dirs.append(RUNS_ROOT / run_id)
                else:
                    train_dirs.append(RUNS_ROOT / run_id)
            else:
                all_ok = False

    cal_dir = RUNS_ROOT / "calibration"
    notes = []
    if train_dirs:
        cmd = [
            sys.executable,
            str(BENCH_DIR / "calibrate_alpha.py"),
            "--train",
            *[str(p) for p in train_dirs],
            "--out-dir",
            str(cal_dir),
            "--name",
            "alpha_ccd1.json",
            "--target",
            "import_p95",
        ]
        if holdout_dirs:
            cmd += ["--holdout", *[str(p) for p in holdout_dirs]]
        subprocess.run(cmd, check=True)
        alpha_json = json.loads((cal_dir / "alpha_ccd1.json").read_text())
        notes.append(f"alpha_ccd1.json written: {cal_dir / 'alpha_ccd1.json'}")
        notes.append(f"Train fit: {alpha_json.get('train')}")
        notes.append(f"Holdout fit: {alpha_json.get('holdout')}")

    _write_stage_md("E0_a", results, extra_notes=notes)
    return all_ok, results


def _mgas_hex(mgas: int) -> str:
    return hex(int(mgas) * 1_000_000)


def _is_stable(sm: dict, max_late_pct: float = 1.0) -> bool:
    late = (sm.get("blocks") or {}).get("late_blocks_pct")
    rc = (sm.get("consensus") or {}).get("round_change_blocks", 0)
    return late is not None and late <= max_late_pct and rc == 0


def run_e0_b() -> tuple[bool, list[tuple[dict, dict]]]:
    """Batch B2 (~25-30 min): E0.b gas limits G_io, G_tr + vanilla-timebound sweep."""
    results: list[tuple[dict, dict]] = []
    q_idx = 0
    all_ok = True

    def run_gas_point(scen_name: str, rate: float, mgas: int, tag: str, concurrency: int = 256) -> tuple[dict, dict]:
        nonlocal q_idx, all_ok
        q_idx += 1
        s = Scenario.load(SCENARIOS_DIR / f"{scen_name}.json")
        s.runtime = "docker"
        s.rate_tps = rate
        s.duration_seconds = 60
        s.warmup_seconds = 10
        s.drain_timeout_seconds = 30
        s.send_concurrency = concurrency
        vc = VariantConfig(args=[], gas_limit=_mgas_hex(mgas))
        vname = f"vanilla-gas-{mgas}M"
        s.variants = {vname: vc}
        run_id = f"E0b-{tag}-{mgas}M"
        m, sm = run_resumable(
            run_id=run_id,
            experiment="E0b",
            scenario=s,
            variant=vname,
            variant_config=vc,
            repetition=1,
            queue_index=q_idx,
            extra_manifest={"sweep": tag, "gas_limit_mgas": mgas},
        )
        results.append((m, sm))
        if m["status"] != "valid":
            all_ok = False
        return m, sm

    # 1. G_io on io_heavy_mixed @ 300 tx/s
    io_tested: dict[int, tuple[dict, dict]] = {}
    for mgas in (60, 120, 240, 360, 480):
        io_tested[mgas] = run_gas_point("io_heavy_mixed", 300.0, mgas, "io")

    # Up to 2 adaptive refinements around the stability boundary
    for _ in range(2):
        passing = sorted(g for g, (m, sm) in io_tested.items() if m["status"] == "valid" and _is_stable(sm, 1.0))
        failing = sorted(g for g, (m, sm) in io_tested.items() if m["status"] == "valid" and not _is_stable(sm, 1.0))
        if passing and failing:
            lo = max(passing)
            hi_candidates = [g for g in failing if g > lo]
            if not hi_candidates:
                break
            hi = min(hi_candidates)
            mid = int(round(((lo + hi) / 2.0) / 10.0) * 10)
            if mid <= lo or mid >= hi or mid in io_tested:
                break
            io_tested[mid] = run_gas_point("io_heavy_mixed", 300.0, mid, "io")
        elif passing and not failing:
            nxt = max(passing) + 120
            if nxt in io_tested:
                break
            io_tested[nxt] = run_gas_point("io_heavy_mixed", 300.0, nxt, "io")
        elif failing and not passing:
            nxt = max(15, min(failing) // 2)
            if nxt in io_tested:
                break
            io_tested[nxt] = run_gas_point("io_heavy_mixed", 300.0, nxt, "io")

    io_passing = sorted(g for g, (m, sm) in io_tested.items() if m["status"] == "valid" and _is_stable(sm, 1.0))
    g_io_mgas = max(io_passing) if io_passing else min(io_tested)

    # 2. G_tr on transfers_only @ 800 tx/s (saturated plain transfers)
    tr_tested: dict[int, tuple[dict, dict]] = {}
    for mgas in (15, 30, 60, 120, 240):
        tr_tested[mgas] = run_gas_point("transfers_only", 800.0, mgas, "tr", concurrency=512)

    for _ in range(2):
        passing = sorted(g for g, (m, sm) in tr_tested.items() if m["status"] == "valid" and _is_stable(sm, 1.0))
        failing = sorted(g for g, (m, sm) in tr_tested.items() if m["status"] == "valid" and not _is_stable(sm, 1.0))
        if passing and failing:
            lo = max(passing)
            hi_candidates = [g for g in failing if g > lo]
            if not hi_candidates:
                break
            hi = min(hi_candidates)
            mid = int(round(((lo + hi) / 2.0) / 5.0) * 5)
            if mid <= lo or mid >= hi or mid in tr_tested:
                break
            tr_tested[mid] = run_gas_point("transfers_only", 800.0, mid, "tr", concurrency=512)
        else:
            break

    tr_passing = sorted(g for g, (m, sm) in tr_tested.items() if m["status"] == "valid" and _is_stable(sm, 1.0))
    g_tr_mgas = max(tr_passing) if tr_passing else 240

    # 3. vanilla-timebound sweep on io_heavy_mixed @ 300 tx/s
    tb_tested: dict[int, tuple[dict, dict]] = {}
    for pct in (10, 20, 30, 50):
        q_idx += 1
        s = Scenario.load(SCENARIOS_DIR / "io_heavy_mixed.json")
        s.runtime = "docker"
        s.rate_tps = 300.0
        s.duration_seconds = 60
        s.warmup_seconds = 10
        s.drain_timeout_seconds = 30
        vc = VariantConfig(args=[f"--poa-block-txs-selection-max-time={pct}"])
        vname = f"vanilla-timebound-{pct}pct"
        s.variants = {vname: vc}
        run_id = f"E0b-tb-{pct}pct"
        m, sm = run_resumable(
            run_id=run_id,
            experiment="E0b",
            scenario=s,
            variant=vname,
            variant_config=vc,
            repetition=1,
            queue_index=q_idx,
            extra_manifest={"sweep": "timebound", "poa_max_time_pct": pct},
        )
        results.append((m, sm))
        tb_tested[pct] = (m, sm)
        if m["status"] != "valid":
            all_ok = False

    tb_passing = sorted(p for p, (m, sm) in tb_tested.items() if m["status"] == "valid" and _is_stable(sm, 5.0))
    if tb_passing:
        best_tb_pct = max(tb_passing)
    else:
        # Pick the setting with lowest late_blocks_pct
        best_tb_pct = min(
            tb_tested.keys(),
            key=lambda p: (tb_tested[p][1].get("blocks") or {}).get("late_blocks_pct", 100.0),
        )

    cal_dir = RUNS_ROOT / "calibration"
    cal_dir.mkdir(parents=True, exist_ok=True)
    baselines_payload = {
        "G_io_mgas": g_io_mgas,
        "G_io_hex": _mgas_hex(g_io_mgas),
        "G_tr_mgas": g_tr_mgas,
        "G_tr_hex": _mgas_hex(g_tr_mgas),
        "vanilla_timebound_pct": best_tb_pct,
        "vanilla_timebound_ms": int(2000 * best_tb_pct / 100),
        "io_sweep": {
            str(g): {
                "status": m["status"],
                "tps": (sm.get("throughput") or {}).get("confirmed_tps"),
                "late_pct": (sm.get("blocks") or {}).get("late_blocks_pct"),
                "rc_blocks": (sm.get("consensus") or {}).get("round_change_blocks"),
                "import_p95_ms": (sm.get("execution") or {}).get("import_ms_p95"),
                "gas_max_mgas": ((sm.get("blocks") or {}).get("gas_per_block_max") or 0) / 1e6,
            }
            for g, (m, sm) in sorted(io_tested.items())
        },
        "tr_sweep": {
            str(g): {
                "status": m["status"],
                "tps": (sm.get("throughput") or {}).get("confirmed_tps"),
                "late_pct": (sm.get("blocks") or {}).get("late_blocks_pct"),
                "rc_blocks": (sm.get("consensus") or {}).get("round_change_blocks"),
                "import_p95_ms": (sm.get("execution") or {}).get("import_ms_p95"),
                "gas_max_mgas": ((sm.get("blocks") or {}).get("gas_per_block_max") or 0) / 1e6,
            }
            for g, (m, sm) in sorted(tr_tested.items())
        },
        "tb_sweep": {
            str(p): {
                "status": m["status"],
                "tps": (sm.get("throughput") or {}).get("confirmed_tps"),
                "late_pct": (sm.get("blocks") or {}).get("late_blocks_pct"),
                "rc_blocks": (sm.get("consensus") or {}).get("round_change_blocks"),
                "import_p95_ms": (sm.get("execution") or {}).get("import_ms_p95"),
                "sel_mean_ms": (sm.get("execution") or {}).get("selection_ms_mean"),
            }
            for p, (m, sm) in sorted(tb_tested.items())
        },
    }
    (cal_dir / "e0b_baselines.json").write_text(json.dumps(baselines_payload, indent=2))

    md_lines = [
        "# E0.b Baseline Calibration (`G_io`, `G_tr`, `vanilla-timebound`)",
        "",
        f"- **Selected `G_io`:** `{g_io_mgas} Mgas` (`{_mgas_hex(g_io_mgas)}`)",
        f"- **Selected `G_tr`:** `{g_tr_mgas} Mgas` (`{_mgas_hex(g_tr_mgas)}`)",
        f"- **Selected `vanilla-timebound`:** `--poa-block-txs-selection-max-time={best_tb_pct}` ({int(2000 * best_tb_pct / 100)} ms)",
        "",
        "## `io_heavy_mixed` @ 300 tx/s Gas Sweep",
        "| Gas Limit (Mgas) | Status | TPS | Late (%) | RC blk | Import p95 (ms) | Max Gas Used (Mgas) |",
        "|---|---|---|---|---|---|---|",
    ]
    for g, row in baselines_payload["io_sweep"].items():
        md_lines.append(
            f"| {g} | {row['status']} | {row['tps']:.1f} | {row['late_pct']:.1f} | {row['rc_blocks']} | {(row['import_p95_ms'] or 0):.1f} | {row['gas_max_mgas']:.1f} |"
        )
    md_lines += [
        "",
        "## `transfers_only` @ 800 tx/s Gas Sweep",
        "| Gas Limit (Mgas) | Status | TPS | Late (%) | RC blk | Import p95 (ms) | Max Gas Used (Mgas) |",
        "|---|---|---|---|---|---|---|",
    ]
    for g, row in baselines_payload["tr_sweep"].items():
        md_lines.append(
            f"| {g} | {row['status']} | {row['tps']:.1f} | {row['late_pct']:.1f} | {row['rc_blocks']} | {(row['import_p95_ms'] or 0):.1f} | {row['gas_max_mgas']:.1f} |"
        )
    md_lines += [
        "",
        "## `vanilla-timebound` (`io_heavy_mixed` @ 300 tx/s)",
        "| Max Time (%) | Cap (ms) | Status | TPS | Late (%) | RC blk | Import p95 (ms) | Sel mean (ms) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for p, row in baselines_payload["tb_sweep"].items():
        md_lines.append(
            f"| {p}% | {int(2000 * int(p) / 100)} | {row['status']} | {row['tps']:.1f} | {row['late_pct']:.1f} | {row['rc_blocks']} | {(row['import_p95_ms'] or 0):.1f} | {(row['sel_mean_ms'] or 0):.1f} |"
        )
    (cal_dir / "e0b_baselines.md").write_text("\n".join(md_lines) + "\n")

    notes = [
        f"G_io = {g_io_mgas} Mgas ({_mgas_hex(g_io_mgas)})",
        f"G_tr = {g_tr_mgas} Mgas ({_mgas_hex(g_tr_mgas)})",
        f"vanilla-timebound = {best_tb_pct}% ({int(2000 * best_tb_pct / 100)} ms)",
    ]
    _write_stage_md("E0_b", results, extra_notes=notes)
    return all_ok, results


def run_e0_c() -> tuple[bool, list[tuple[dict, dict]]]:
    """Batch B3 (~20 min): E0.c 4-step binary search for sustainable capacities + Gate G2 check."""
    cal_dir = RUNS_ROOT / "calibration"
    baselines = json.loads((cal_dir / "e0b_baselines.json").read_text())
    alpha_path = cal_dir / "alpha_ccd1.json"
    alpha_data = json.loads(alpha_path.read_text())

    g_io_hex = baselines["G_io_hex"]
    g_tr_hex = baselines["G_tr_hex"]

    specs = [
        (
            "io_vanilla_gas",
            "io_heavy_mixed",
            "vanilla-gas-io",
            VariantConfig(args=[], gas_limit=g_io_hex),
            120.0,
            280.0,
            256,
        ),
        (
            "io_ratem_cal",
            "io_heavy_mixed",
            "ratem-cal",
            VariantConfig(
                args=["--Xratem-enabled", "--Xratem-time-budget-ms=1600"],
                alpha_file=str(alpha_path),
            ),
            100.0,
            420.0,
            256,
        ),
        (
            "tr_vanilla_gas",
            "transfers_only",
            "vanilla-gas-tr",
            VariantConfig(args=[], gas_limit=g_tr_hex),
            600.0,
            1400.0,
            512,
        ),
    ]

    results: list[tuple[dict, dict]] = []
    capacities: dict[str, dict] = {}
    q_idx = 0
    all_ok = True

    def is_sustainable(m: dict, sm: dict, offered: float) -> bool:
        if m["status"] != "valid":
            return False
        tp = sm.get("throughput") or {}
        bl = sm.get("blocks") or {}
        cs = sm.get("consensus") or {}
        late = bl.get("late_blocks_pct")
        rc = cs.get("round_change_blocks", 0)
        incl = tp.get("inclusion_rate", 0.0)
        conf = tp.get("confirmed_tps", 0.0)
        return (
            late is not None
            and late <= 1.0
            and rc == 0
            and incl >= 98.0
            and conf >= 0.92 * offered
        )

    for key, scen_name, vname, vc, lo_init, hi_init, conc in specs:
        lo, hi = lo_init, hi_init
        best_pass: float | None = None
        trace = []
        for step in range(1, 5):
            mid = round(((lo + hi) / 2.0) / 5.0) * 5.0
            q_idx += 1
            s = Scenario.load(SCENARIOS_DIR / f"{scen_name}.json")
            s.runtime = "docker"
            s.rate_tps = mid
            s.duration_seconds = 60
            s.warmup_seconds = 10
            s.drain_timeout_seconds = 30
            s.send_concurrency = conc
            s.variants = {vname: vc}
            run_id = f"E0c-{key}-s{step}-r{int(mid)}"
            m, sm = run_resumable(
                run_id=run_id,
                experiment="E0c",
                scenario=s,
                variant=vname,
                variant_config=vc,
                repetition=1,
                queue_index=q_idx,
                require_resource_vectors=(vname == "ratem-cal"),
                extra_manifest={"capacity_search": key, "step": step, "rate": mid},
            )
            results.append((m, sm))
            sust = is_sustainable(m, sm, mid)
            tp = sm.get("throughput") or {}
            bl = sm.get("blocks") or {}
            ex = sm.get("execution") or {}
            trace.append(
                {
                    "step": step,
                    "rate": mid,
                    "status": m["status"],
                    "sustainable": sust,
                    "confirmed_tps": tp.get("confirmed_tps"),
                    "inclusion_rate": tp.get("inclusion_rate"),
                    "late_pct": bl.get("late_blocks_pct"),
                    "import_p95_ms": ex.get("import_ms_p95"),
                }
            )
            if sust:
                best_pass = mid if best_pass is None else max(best_pass, mid)
                lo = mid
            else:
                hi = mid

        cap = best_pass if best_pass is not None else lo_init
        capacities[key] = {
            "scenario": scen_name,
            "variant": vname,
            "capacity_tps": cap,
            "rate_80pct_tps": round(0.8 * cap / 5.0) * 5.0,
            "bracket_final": [lo, hi],
            "steps": trace,
        }

    # Gate G2 check
    r2_tr = (alpha_data.get("train") or {}).get("r2", 0.0)
    ho = alpha_data.get("holdout") or {}
    ho_med = ho.get("median_rel_err_pct", 100.0)
    ho_p95 = ho.get("p95_rel_err_pct", 100.0)
    g2_pass = (
        r2_tr >= 0.8
        and ho_med <= 15.0
        and ho_p95 <= 30.0
        and all(c["capacity_tps"] > 0 for c in capacities.values())
    )

    payload = {
        "baselines": {
            "G_io_mgas": baselines["G_io_mgas"],
            "G_io_hex": g_io_hex,
            "G_tr_mgas": baselines["G_tr_mgas"],
            "G_tr_hex": g_tr_hex,
            "vanilla_timebound_pct": baselines["vanilla_timebound_pct"],
            "vanilla_timebound_ms": baselines["vanilla_timebound_ms"],
        },
        "capacities": capacities,
        "gate_g2": {
            "pass": g2_pass,
            "r2_train": r2_tr,
            "holdout_median_rel_err_pct": ho_med,
            "holdout_p95_rel_err_pct": ho_p95,
        },
    }
    (cal_dir / "e0c_capacities.json").write_text(json.dumps(payload, indent=2))

    md_lines = [
        "# E0.c Sustainable Capacities & Gate G2 Check",
        "",
        f"- **Gate G2:** **{'PASS' if g2_pass else 'FAIL'}** "
        f"(Train R² = {r2_tr:.4f} ≥ 0.80, Holdout median = {ho_med:.2f}% ≤ 15%, p95 = {ho_p95:.2f}% ≤ 30%)",
        "",
        "## Summary of Calibrated Capacities",
        "| Search Key | Scenario | Variant | Capacity (tx/s) | 80% Working Rate (tx/s) |",
        "|---|---|---|---|---|",
    ]
    for k, c in capacities.items():
        md_lines.append(
            f"| `{k}` | `{c['scenario']}` | `{c['variant']}` | **{c['capacity_tps']:.0f}** | **{c['rate_80pct_tps']:.0f}** |"
        )
    for k, c in capacities.items():
        md_lines += [
            "",
            f"### Trace: `{k}` (`{c['variant']}` on `{c['scenario']}`)",
            "| Step | Rate (tx/s) | Status | Sustainable | Confirmed TPS | Inclusion (%) | Late (%) | Import p95 (ms) |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for st in c["steps"]:
            md_lines.append(
                f"| {st['step']} | {st['rate']:.0f} | {st['status']} | {'YES' if st['sustainable'] else 'no'} | "
                f"{(st['confirmed_tps'] or 0):.1f} | {(st['inclusion_rate'] or 0):.1f} | "
                f"{(st['late_pct'] or 0):.1f} | {(st['import_p95_ms'] or 0):.1f} |"
            )
    (cal_dir / "e0c_capacities.md").write_text("\n".join(md_lines) + "\n")

    notes = [
        f"Gate G2: {'PASS' if g2_pass else 'FAIL'}",
        *[
            f"{k}: capacity={c['capacity_tps']:.0f} tx/s, 80%={c['rate_80pct_tps']:.0f} tx/s"
            for k, c in capacities.items()
        ],
    ]
    _write_stage_md("E0_c", results, extra_notes=notes)
    return g2_pass, results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage",
        choices=["gas_probe", "smoke", "E11", "gate_g1", "E0_a", "E0_b", "E0_c"],
        required=True,
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"
    )

    if args.stage == "gas_probe":
        run_gas_probe()
    elif args.stage == "smoke":
        ok, _ = run_smoke_suite()
        sys.exit(0 if ok else 1)
    elif args.stage == "E11":
        ok, _ = run_e11()
        sys.exit(0 if ok else 1)
    elif args.stage == "gate_g1":
        ok_smoke, _ = run_smoke_suite()
        ok_e11, _ = run_e11()
        subprocess.run(
            [sys.executable, str(BENCH_DIR / "analyze_paper.py"), str(RUNS_ROOT)],
            check=True,
        )
        LOG.info("Gate G1 summary: smoke=%s, E11=%s", ok_smoke, ok_e11)
        sys.exit(0 if (ok_smoke and ok_e11) else 1)
    elif args.stage == "E0_a":
        ok, _ = run_e0_a()
        sys.exit(0 if ok else 1)
    elif args.stage == "E0_b":
        ok, _ = run_e0_b()
        sys.exit(0 if ok else 1)
    elif args.stage == "E0_c":
        ok, _ = run_e0_c()
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
