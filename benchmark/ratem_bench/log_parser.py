"""Parse Besu node logs for per-block selection, resource vectors, validation and import timings."""

import re
from dataclasses import dataclass
from pathlib import Path

ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")

# Leader block selection logs
RE_VANILLA_SELECT = re.compile(
    r"Block (\d+) selection completed: included=(\d+), durationMs=([\d.]+)"
)
RE_MEASURE_SELECT = re.compile(
    r"RATEM measure-only block (\d+) selection completed: included=(\d+), durationMs=([\d.]+), "
    r"resources=\{cpu=(\d+)/\d+ \([^)]+\), io_read=(\d+)/\d+ \([^)]+\), "
    r"io_write=(\d+)/\d+ \([^)]+\), memory=(\d+)/\d+ \([^)]+\)\}"
)
RE_RATEM_CAL_SELECT = re.compile(
    r"RATEM block (\d+) selection completed: included=(\d+), deferred=(\d+), durationMs=([\d.]+), "
    r"estimatedTimeMs=([\d.]+), timeBudgetMs=(\d+), "
    r"resources=\{cpu=(\d+)/\d+ \([^)]+\), io_read=(\d+)/\d+ \([^)]+\), "
    r"io_write=(\d+)/\d+ \([^)]+\), memory=(\d+)/\d+ \([^)]+\)\}"
)
RE_RATEM_SELECT = re.compile(
    r"RATEM block (\d+) selection completed: included=(\d+), deferred=(\d+), durationMs=([\d.]+), "
    r"resources=\{cpu=(\d+)/\d+ \([^)]+\), io_read=(\d+)/\d+ \([^)]+\), "
    r"io_write=(\d+)/\d+ \([^)]+\), memory=(\d+)/\d+ \([^)]+\)\}"
)
# Legacy format without durationMs (just in case)
RE_RATEM_LEGACY = re.compile(
    r"RATEM block (\d+) selection completed: included=(\d+), deferred=(\d+), "
    r"resources=\{cpu=(\d+)/\d+ \([^)]+\), io_read=(\d+)/\d+ \([^)]+\), "
    r"io_write=(\d+)/\d+ \([^)]+\), memory=(\d+)/\d+ \([^)]+\)\}"
)

# Validator PREPARE validation and COMMIT import logs
RE_QBFT_VALIDATE = re.compile(
    r"QBFT block (\d+) validation completed: hash=(0x[0-9a-fA-F]+), txs=(\d+), "
    r"gasUsed=(\d+), valid=(true|false), durationMs=([\d.]+)"
)
RE_QBFT_IMPORT = re.compile(
    r"QBFT block (\d+) import completed: hash=(0x[0-9a-fA-F]+), txs=(\d+), "
    r"gasUsed=(\d+), imported=(true|false), durationMs=([\d.]+)"
)


@dataclass
class SelectionLogEntry:
    node: int
    block_number: int
    included: int
    duration_ms: float | None = None
    deferred: int | None = None
    estimated_time_ms: float | None = None
    time_budget_ms: int | None = None
    cpu_cost: int | None = None
    io_read_cost: int | None = None
    io_write_cost: int | None = None
    memory_cost: int | None = None


@dataclass
class BlockExecLogEntry:
    node: int
    block_number: int
    block_hash: str
    txs: int
    gas_used: int
    ok: bool
    duration_ms: float


@dataclass
class NodeLogMetrics:
    # block_number -> last selection log on this node (if it proposed this block)
    selections: dict[int, SelectionLogEntry]
    # (block_number, hash_lower) -> validation duration entry (PREPARE phase)
    validations: dict[tuple[int, str], BlockExecLogEntry]
    # (block_number, hash_lower) -> import duration entry (COMMIT phase)
    imports: dict[tuple[int, str], BlockExecLogEntry]
    # fallback by block_number when hash wasn't recorded
    validations_by_num: dict[int, BlockExecLogEntry]
    imports_by_num: dict[int, BlockExecLogEntry]
    invalid_block_events: int = 0


def parse_node_log(node_index: int, log_path: Path | None) -> NodeLogMetrics:
    selections: dict[int, SelectionLogEntry] = {}
    validations: dict[tuple[int, str], BlockExecLogEntry] = {}
    imports: dict[tuple[int, str], BlockExecLogEntry] = {}
    validations_by_num: dict[int, BlockExecLogEntry] = {}
    imports_by_num: dict[int, BlockExecLogEntry] = {}
    invalid_block_events = 0

    if log_path is None or not log_path.exists():
        return NodeLogMetrics(
            selections, validations, imports, validations_by_num, imports_by_num, 0
        )

    with open(log_path, errors="replace") as f:
        for raw_line in f:
            line = ANSI_ESCAPE.sub("", raw_line)

            if "QBFT block " in line:
                m = RE_QBFT_IMPORT.search(line)
                if m:
                    num = int(m.group(1))
                    h = m.group(2).lower()
                    ok = m.group(5) == "true"
                    entry = BlockExecLogEntry(
                        node=node_index,
                        block_number=num,
                        block_hash=h,
                        txs=int(m.group(3)),
                        gas_used=int(m.group(4)),
                        ok=ok,
                        duration_ms=float(m.group(6)),
                    )
                    imports[(num, h)] = entry
                    imports_by_num[num] = entry
                    if not ok:
                        invalid_block_events += 1
                    continue

                m = RE_QBFT_VALIDATE.search(line)
                if m:
                    num = int(m.group(1))
                    h = m.group(2).lower()
                    ok = m.group(5) == "true"
                    entry = BlockExecLogEntry(
                        node=node_index,
                        block_number=num,
                        block_hash=h,
                        txs=int(m.group(3)),
                        gas_used=int(m.group(4)),
                        ok=ok,
                        duration_ms=float(m.group(6)),
                    )
                    validations[(num, h)] = entry
                    validations_by_num[num] = entry
                    if not ok:
                        invalid_block_events += 1
                    continue

            if "selection completed:" in line:
                m = RE_RATEM_CAL_SELECT.search(line)
                if m:
                    num = int(m.group(1))
                    selections[num] = SelectionLogEntry(
                        node=node_index,
                        block_number=num,
                        included=int(m.group(2)),
                        deferred=int(m.group(3)),
                        duration_ms=float(m.group(4)),
                        estimated_time_ms=float(m.group(5)),
                        time_budget_ms=int(m.group(6)),
                        cpu_cost=int(m.group(7)),
                        io_read_cost=int(m.group(8)),
                        io_write_cost=int(m.group(9)),
                        memory_cost=int(m.group(10)),
                    )
                    continue

                m = RE_RATEM_SELECT.search(line)
                if m:
                    num = int(m.group(1))
                    selections[num] = SelectionLogEntry(
                        node=node_index,
                        block_number=num,
                        included=int(m.group(2)),
                        deferred=int(m.group(3)),
                        duration_ms=float(m.group(4)),
                        cpu_cost=int(m.group(5)),
                        io_read_cost=int(m.group(6)),
                        io_write_cost=int(m.group(7)),
                        memory_cost=int(m.group(8)),
                    )
                    continue

                m = RE_MEASURE_SELECT.search(line)
                if m:
                    num = int(m.group(1))
                    selections[num] = SelectionLogEntry(
                        node=node_index,
                        block_number=num,
                        included=int(m.group(2)),
                        duration_ms=float(m.group(3)),
                        cpu_cost=int(m.group(4)),
                        io_read_cost=int(m.group(5)),
                        io_write_cost=int(m.group(6)),
                        memory_cost=int(m.group(7)),
                    )
                    continue

                m = RE_VANILLA_SELECT.search(line)
                if m:
                    num = int(m.group(1))
                    selections[num] = SelectionLogEntry(
                        node=node_index,
                        block_number=num,
                        included=int(m.group(2)),
                        duration_ms=float(m.group(3)),
                    )
                    continue

                m = RE_RATEM_LEGACY.search(line)
                if m:
                    num = int(m.group(1))
                    selections[num] = SelectionLogEntry(
                        node=node_index,
                        block_number=num,
                        included=int(m.group(2)),
                        deferred=int(m.group(3)),
                        cpu_cost=int(m.group(4)),
                        io_read_cost=int(m.group(5)),
                        io_write_cost=int(m.group(6)),
                        memory_cost=int(m.group(7)),
                    )
                    continue

    return NodeLogMetrics(
        selections=selections,
        validations=validations,
        imports=imports,
        validations_by_num=validations_by_num,
        imports_by_num=imports_by_num,
        invalid_block_events=invalid_block_events,
    )
