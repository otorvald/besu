"""Chain observer: blocks, transaction inclusion, head propagation across nodes and pool backlog."""

import asyncio
import time
from dataclasses import dataclass, field

import rlp

from .rpc import AsyncRpc, new_session

POLL_INTERVAL = 0.05
POOL_POLL_INTERVAL = 1.0


@dataclass
class BlockRecord:
    number: int
    timestamp: int
    observed_at: float
    tx_count: int
    gas_used: int
    gas_limit: int
    size: int
    base_fee: int
    miner: str
    round: int
    block_hash: str = ""
    failed_txs: int = 0
    # node index -> wall clock time the node reported this block as its head
    seen_by: dict[int, float] = field(default_factory=dict)


@dataclass
class PoolSample:
    at: float
    node: int
    local: int
    remote: int


class ChainObserver:
    def __init__(self, rpc_urls: list[str], fetch_receipts: bool):
        self.rpc_urls = rpc_urls
        self.fetch_receipts = fetch_receipts
        self.blocks: dict[int, BlockRecord] = {}
        self.tx_inclusion: dict[str, int] = {}
        self.pool_samples: list[PoolSample] = []
        self._first_seen: dict[int, dict[int, float]] = {}
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def run(self, start_block: int) -> None:
        async with new_session(64) as session:
            clients = [AsyncRpc(url, session) for url in self.rpc_urls]
            await asyncio.gather(
                self._fetch_blocks(clients[0], start_block),
                *(self._watch_head(i + 1, c) for i, c in enumerate(clients)),
                *(self._watch_pool(i + 1, c) for i, c in enumerate(clients)),
            )

    async def _watch_head(self, node: int, client: AsyncRpc) -> None:
        last = -1
        while not self._stop.is_set():
            try:
                head = int(await client.call("eth_blockNumber"), 16)
                now = time.time()
                for number in range(max(last + 1, head), head + 1):
                    self._first_seen.setdefault(number, {}).setdefault(node, now)
                last = max(last, head)
            except Exception:  # noqa: BLE001 - a busy node must not stop the observer
                pass
            await asyncio.sleep(POLL_INTERVAL)

    async def _watch_pool(self, node: int, client: AsyncRpc) -> None:
        while not self._stop.is_set():
            try:
                stats = await client.call("txpool_besuStatistics")
                self.pool_samples.append(
                    PoolSample(time.time(), node, stats.get("localCount", 0), stats.get("remoteCount", 0))
                )
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(POOL_POLL_INTERVAL)

    async def _fetch_blocks(self, client: AsyncRpc, start_block: int) -> None:
        next_block = start_block
        while not self._stop.is_set():
            try:
                head = int(await client.call("eth_blockNumber"), 16)
            except Exception:  # noqa: BLE001
                await asyncio.sleep(POLL_INTERVAL)
                continue
            while next_block <= head and not self._stop.is_set():
                try:
                    fetched = await self._fetch_block(client, next_block)
                except Exception:  # noqa: BLE001 - transient RPC failures under load
                    fetched = False
                if not fetched:
                    # the head can be reported slightly before the block is queryable
                    await asyncio.sleep(POLL_INTERVAL)
                    continue
                next_block += 1
            await asyncio.sleep(POLL_INTERVAL)

    async def _fetch_block(self, client: AsyncRpc, number: int) -> bool:
        block = await client.call("eth_getBlockByNumber", hex(number), False)
        if block is None:
            return False
        observed_at = self._first_seen.get(number, {}).get(1, time.time())
        record = BlockRecord(
            number=number,
            timestamp=int(block["timestamp"], 16),
            observed_at=observed_at,
            tx_count=len(block["transactions"]),
            gas_used=int(block["gasUsed"], 16),
            gas_limit=int(block["gasLimit"], 16),
            size=int(block["size"], 16),
            base_fee=int(block.get("baseFeePerGas", "0x0"), 16),
            miner=block["miner"],
            round=qbft_round(block["extraData"]),
            block_hash=block.get("hash", "").lower(),
        )
        for tx_hash in block["transactions"]:
            self.tx_inclusion[tx_hash.lower()] = number
        if self.fetch_receipts and record.tx_count:
            receipts = await client.call("eth_getBlockReceipts", hex(number))
            record.failed_txs = sum(1 for r in (receipts or []) if r["status"] != "0x1")
        self.blocks[number] = record
        return True

    def finalize(self) -> None:
        """Attaches the per-node head observations to the blocks."""
        for number, record in self.blocks.items():
            record.seen_by = dict(self._first_seen.get(number, {}))
            if record.seen_by:
                # the block is committed when the first validator imports it
                record.observed_at = min(record.seen_by.values())


def qbft_round(extra_data: str) -> int:
    """QBFT extra data is RLP([vanity, validators, vote, round, seals])."""
    try:
        decoded = rlp.decode(bytes.fromhex(extra_data.removeprefix("0x")))
        return int.from_bytes(decoded[3], "big") if len(decoded) > 3 else 0
    except Exception:  # noqa: BLE001
        return -1
