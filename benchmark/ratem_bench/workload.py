"""Accounts, contracts deployment and generation / submission of the transaction load."""

import asyncio
import gzip
import hashlib
import json
import random
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

from eth_abi import encode
from eth_account import Account
from eth_utils import keccak, to_checksum_address
from solcx import compile_files
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware

from .config import Scenario, WorkloadItem
from .rpc import AsyncRpc, RpcError, new_session

CONTRACTS_PATH = Path(__file__).resolve().parent.parent / "contracts" / "LoadTargets.sol"
SOLC_VERSION = "0.8.20"
FUNDING_WEI = 10**27
GWEI = 10**9
PREFILL_SLOTS_PER_TX = 250
RECIPIENTS = 1000


def selector(signature: str) -> bytes:
    return keccak(text=signature)[:4]


SEL_BURN_CPU = selector("burnCpu(uint256)")
SEL_WRITE_SLOTS = selector("writeSlots(uint256)")
SEL_READ_SLOTS = selector("readSlots(uint256,uint256)")
SEL_TOKEN_TRANSFER = selector("transfer(address,uint256)")


@dataclass
class Accounts:
    deployer: Account
    senders: list

    @staticmethod
    def derive(scenario: Scenario) -> "Accounts":
        def key(i: int) -> bytes:
            return keccak(text=f"ratem-bench-{scenario.seed}-{i}")

        return Accounts(
            deployer=Account.from_key(key(0)),
            senders=[Account.from_key(key(i + 1)) for i in range(scenario.senders)],
        )

    def funding(self) -> dict[str, int]:
        return {a.address: FUNDING_WEI for a in [self.deployer, *self.senders]}


@dataclass
class Targets:
    load_target: str
    token: str
    prefilled_slots: int
    gas_limits: dict[str, int]


@dataclass
class SignedTx:
    index: int
    type: str
    sender: str
    hash: str
    raw: str
    priority_fee: int
    phase: str = ""


@dataclass
class SubmitRecord:
    index: int
    type: str
    hash: str
    node: int
    submitted_at: float
    acked_at: float
    error: str | None
    sender: str = ""
    priority_fee: int = 0
    phase: str = ""


def setup_contracts(scenario: Scenario, accounts: Accounts, rpc_url: str) -> Targets:
    """Deploys the contracts, pre-fills storage for read workloads and estimates the gas."""
    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 60}))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)

    compiled = compile_files([str(CONTRACTS_PATH)], solc_version=SOLC_VERSION)
    by_name = {name.split(":")[-1]: c for name, c in compiled.items()}
    deployer = accounts.deployer
    nonce = w3.eth.get_transaction_count(deployer.address)

    def send(tx: dict) -> dict:
        nonlocal nonce
        tx = {
            "chainId": scenario.chain_id,
            "nonce": nonce,
            "maxFeePerGas": int(scenario.max_fee_gwei * GWEI),
            "maxPriorityFeePerGas": GWEI,
            "type": 2,
            **tx,
        }
        nonce += 1
        signed = deployer.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
        if receipt.status != 1:
            raise RuntimeError(f"Setup transaction failed: {tx}")
        return receipt

    load_target = send(
        {"data": "0x" + by_name["LoadTarget"]["bin"], "gas": 3_000_000}
    ).contractAddress
    token = send({"data": "0x" + by_name["MiniToken"]["bin"], "gas": 3_000_000}).contractAddress

    all_items = scenario.all_workload_items()
    prefill = 0
    if any(item.type == "io_read" for item in all_items):
        prefill = max(item.size for item in all_items if item.type == "io_read") * 20
        for _ in range(0, prefill, PREFILL_SLOTS_PER_TX):
            send(
                {
                    "to": load_target,
                    "data": SEL_WRITE_SLOTS + encode(["uint256"], [PREFILL_SLOTS_PER_TX]),
                    "gas": 7_000_000,
                }
            )

    targets = Targets(load_target, token, prefill, {})
    probe = accounts.senders[0].address
    seen_keys: set[str] = set()
    for item in all_items:
        k = _key(item)
        if k in seen_keys:
            continue
        seen_keys.add(k)
        to, data, value = _call_for(item, targets, random.Random(0))
        estimate = w3.eth.estimate_gas({"from": probe, "to": to, "data": data, "value": value})
        gas = int(estimate * scenario.gas_limit_multiplier)
        targets.gas_limits[k] = max(gas, 21_000)
    return targets


def _key(item: WorkloadItem) -> str:
    return f"{item.type}:{item.size}"


def _recipient(rng: random.Random) -> str:
    return to_checksum_address(keccak(text=f"recipient-{rng.randrange(RECIPIENTS)}")[-20:])


def _call_for(item: WorkloadItem, targets: Targets, rng: random.Random):
    """Returns (to, data, value) of a transaction of the given workload type."""
    if item.type == "transfer":
        return _recipient(rng), b"", 1
    if item.type == "erc20_transfer":
        return (
            targets.token,
            SEL_TOKEN_TRANSFER + encode(["address", "uint256"], [_recipient(rng), 1]),
            0,
        )
    if item.type == "cpu":
        return targets.load_target, SEL_BURN_CPU + encode(["uint256"], [item.size]), 0
    if item.type == "io_write":
        return targets.load_target, SEL_WRITE_SLOTS + encode(["uint256"], [item.size]), 0
    if item.type == "io_read":
        start = rng.randrange(max(1, targets.prefilled_slots - item.size))
        return (
            targets.load_target,
            SEL_READ_SLOTS + encode(["uint256", "uint256"], [start, item.size]),
            0,
        )
    raise ValueError(item.type)


def _sign(args) -> tuple[str, str]:
    tx, key = args
    signed = Account.sign_transaction(tx, key)
    return "0x" + signed.hash.hex().removeprefix("0x"), "0x" + signed.raw_transaction.hex().removeprefix("0x")


def build_load(scenario: Scenario, accounts: Accounts, targets: Targets) -> list[SignedTx]:
    """Generates and pre-signs the whole load (single-phase or multi-phase), so signing does
    not limit the injection rate."""
    rng = random.Random(scenario.seed)
    nonces = [0] * len(accounts.senders)
    unsigned = []

    if scenario.phases:
        total_phase_dur = sum(p.duration_seconds for p in scenario.phases)
        phase_slices: list[tuple[str, list[WorkloadItem], int]] = []
        allocated = 0
        for idx, phase in enumerate(scenario.phases):
            if idx == len(scenario.phases) - 1:
                count = scenario.total_transactions - allocated
            else:
                count = int(round(scenario.total_transactions * phase.duration_seconds / total_phase_dur))
            allocated += count
            phase_slices.append((phase.name, phase.workload, max(0, count)))
    else:
        phase_slices = [("", scenario.workload, scenario.total_transactions)]

    tx_index = 0
    for phase_name, items, count in phase_slices:
        weights = [item.weight for item in items]
        for _ in range(count):
            item = rng.choices(items, weights)[0]
            sender_index = tx_index % len(accounts.senders)
            sender = accounts.senders[sender_index]
            to, data, value = _call_for(item, targets, rng)
            priority_fee = int(rng.uniform(*item.priority_fee_gwei) * GWEI)
            tx = {
                "chainId": scenario.chain_id,
                "type": 2,
                "nonce": nonces[sender_index],
                "to": to,
                "value": value,
                "data": data,
                "gas": targets.gas_limits[_key(item)],
                "maxFeePerGas": int(scenario.max_fee_gwei * GWEI),
                "maxPriorityFeePerGas": priority_fee,
            }
            nonces[sender_index] += 1
            unsigned.append((tx_index, item.type, phase_name, sender.address, priority_fee, tx, sender.key))
            tx_index += 1

    with ProcessPoolExecutor() as pool:
        signatures = list(
            pool.map(_sign, [(tx, key) for *_, tx, key in unsigned], chunksize=256)
        )
    return [
        SignedTx(i, tx_type, sender, tx_hash, raw, fee, phase=phase_name)
        for (i, tx_type, phase_name, sender, fee, _, _), (tx_hash, raw) in zip(unsigned, signatures)
    ]


def save_signed_load(path: Path, signed: list[SignedTx], meta: dict) -> str:
    """Saves pre-signed transactions to a deterministic gzipped JSONL file and returns its SHA-256."""
    import io

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as raw_f:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_f, mtime=0) as gz:
            with io.TextIOWrapper(gz, encoding="utf-8") as f:
                f.write(json.dumps({"_meta": meta}, sort_keys=True) + "\n")
                for tx in signed:
                    f.write(json.dumps(asdict(tx), sort_keys=True) + "\n")
    tmp.replace(path)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_signed_load(path: Path) -> tuple[list[SignedTx], dict, str]:
    """Loads pre-signed transactions from disk and returns (signed_txs, meta, sha256)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()
    meta: dict = {}
    signed: list[SignedTx] = []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            if "_meta" in row:
                meta = row["_meta"]
            else:
                signed.append(SignedTx(**row))
    return signed, meta, digest


async def submit_load(
    scenario: Scenario, signed: list[SignedTx], rpc_urls: list[str]
) -> list[SubmitRecord]:
    """Open-loop injection at the scenario rate: late submissions are not compensated by waiting,
    so saturation shows up as latency instead of a lower offered load."""
    records: list[SubmitRecord] = []
    targets = rpc_urls if scenario.rpc_targets == "all" else rpc_urls[:1]
    semaphore = asyncio.Semaphore(scenario.send_concurrency)

    async with new_session(scenario.send_concurrency) as session:
        clients = [AsyncRpc(url, session) for url in targets]

        async def send(tx: SignedTx, node: int):
            submitted_at = time.time()
            error = None
            try:
                await clients[node].call("eth_sendRawTransaction", tx.raw)
            except RpcError as e:
                error = e.error.get("message", "rpc error")
            except Exception as e:  # noqa: BLE001 - every failure is recorded
                error = type(e).__name__
            finally:
                semaphore.release()
            records.append(
                SubmitRecord(
                    tx.index,
                    tx.type,
                    tx.hash,
                    node + 1,
                    submitted_at,
                    time.time(),
                    error,
                    sender=tx.sender,
                    priority_fee=tx.priority_fee,
                    phase=tx.phase,
                )
            )

        start = time.monotonic()
        tasks = []
        for tx in signed:
            delay = start + tx.index / scenario.rate_tps - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            await semaphore.acquire()
            tasks.append(asyncio.create_task(send(tx, tx.index % len(clients))))
        await asyncio.gather(*tasks)
    return records
