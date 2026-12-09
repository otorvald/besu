"""Scenario definition, loaded from a JSON file."""

import json
from dataclasses import dataclass, field
from pathlib import Path

WORKLOAD_TYPES = {"transfer", "erc20_transfer", "cpu", "io_write", "io_read"}


@dataclass
class WorkloadItem:
    type: str
    weight: float
    priority_fee_gwei: tuple[float, float] = (1.0, 2.0)
    # cpu: keccak iterations; io_write / io_read: number of storage slots
    size: int = 0

    def __post_init__(self):
        if self.type not in WORKLOAD_TYPES:
            raise ValueError(f"Unknown workload type {self.type}, expected one of {WORKLOAD_TYPES}")
        self.priority_fee_gwei = tuple(self.priority_fee_gwei)


@dataclass
class WorkloadPhase:
    name: str
    duration_seconds: float
    workload: list[WorkloadItem] = field(default_factory=list)

    def __post_init__(self):
        self.workload = [
            item if isinstance(item, WorkloadItem) else WorkloadItem(**item)
            for item in self.workload
        ]
        if not self.workload:
            raise ValueError(f"Phase {self.name!r} must define at least one workload item")


@dataclass
class VariantConfig:
    """Variant configuration: Besu CLI args, optional per-variant genesis gas limit,
    per-node extra CLI args (for heterogeneous networks like E11), and optional RATEM alpha JSON."""

    args: list[str] = field(default_factory=list)
    gas_limit: str | None = None
    per_node_args: dict[str, list[str]] = field(default_factory=dict)
    alpha_file: str | None = None

    @staticmethod
    def parse(raw) -> "VariantConfig":
        if isinstance(raw, VariantConfig):
            return raw
        if isinstance(raw, list):
            return VariantConfig(args=list(raw))
        if isinstance(raw, dict):
            return VariantConfig(
                args=list(raw.get("args", [])),
                gas_limit=raw.get("gas_limit"),
                per_node_args={
                    str(k): list(v) for k, v in raw.get("per_node_args", {}).items()
                },
                alpha_file=raw.get("alpha_file"),
            )
        raise TypeError(f"Unsupported variant spec: {type(raw)}")

    def args_for_node(self, node_index: int) -> list[str]:
        return [*self.args, *self.per_node_args.get(str(node_index), [])]


@dataclass
class NodeResources:
    """Resource limits of a node container (docker runtime only). 0 means unlimited."""

    # physical cores, each with all its hardware threads
    cores: int = 2
    memory_gb: float = 6
    heap_gb: float = 3
    write_mbps: int = 300
    read_mbps: int = 0
    write_iops: int = 0
    read_iops: int = 0


@dataclass
class DockerSettings:
    base_image: str = "eclipse-temurin:25-jre"
    subnet: str = "172.28.0.0/24"
    network: str = "ratem-bench"
    disk_device: str = "/dev/nvme0n1"
    # physical cores given to the nodes in order: the default is the second CCD of the
    # Ryzen 9950X3D (cores 8-15), the first CCD (with 3D V-Cache) is left to the load generator
    node_core_pool: str = "8-15"
    harness_cores: str = "0-3"
    netem_delay_ms: int = 0
    netem_jitter_ms: int = 0


def parse_cpu_list(spec: str) -> list[int]:
    """Parses a CPU list like "0-3,8,10-11"."""
    cpus = []
    for part in spec.split(","):
        if "-" in part:
            start, end = part.split("-")
            cpus.extend(range(int(start), int(end) + 1))
        elif part.strip():
            cpus.append(int(part))
    return cpus


@dataclass
class Scenario:
    name: str
    description: str = ""
    nodes: int = 4
    chain_id: int = 1337
    block_period_seconds: int = 2
    request_timeout_seconds: int = 4
    gas_limit: str = "0x1fffffffffffff"
    senders: int = 400
    rate_tps: float = 200
    duration_seconds: int = 60
    warmup_seconds: int = 10
    drain_timeout_seconds: int = 60
    seed: int = 42
    # gas limit set by the "wallet" = eth_estimateGas * multiplier
    gas_limit_multiplier: float = 1.25
    max_fee_gwei: float = 1000
    # "all": round robin over every node, "first": only node 1
    rpc_targets: str = "all"
    send_concurrency: int = 256
    fetch_receipts: bool = True
    java_opts: str = "-Xmx4g"
    besu_args: list[str] = field(default_factory=list)
    # "process": nodes are plain processes sharing the whole machine,
    # "docker": every node runs in a container with dedicated cores and resource limits
    runtime: str = "process"
    docker: DockerSettings = field(default_factory=DockerSettings)
    # node index (as a string) or "default" -> resource limits
    node_resources: dict[str, NodeResources] = field(
        default_factory=lambda: {"default": NodeResources()}
    )
    workload: list[WorkloadItem] = field(default_factory=list)
    # Optional multi-phase workload (e.g. phased_mix); if set, overrides single-phase `workload`
    phases: list[WorkloadPhase] = field(default_factory=list)
    # variant name -> VariantConfig (or plain list of extra Besu CLI args)
    variants: dict[str, VariantConfig] = field(
        default_factory=lambda: {
            "vanilla": VariantConfig(),
            "ratem": VariantConfig(args=["--Xratem-enabled"]),
        }
    )

    @staticmethod
    def load(path: Path) -> "Scenario":
        raw = json.loads(Path(path).read_text())
        raw["workload"] = [WorkloadItem(**item) for item in raw.get("workload", [])]
        raw["phases"] = [WorkloadPhase(**p) for p in raw.get("phases", [])]
        raw["docker"] = DockerSettings(**raw.get("docker", {}))
        raw["node_resources"] = {
            key: NodeResources(**value)
            for key, value in raw.get("node_resources", {"default": {}}).items()
        }
        raw["node_resources"].setdefault("default", NodeResources())
        if "variants" in raw:
            raw["variants"] = {
                name: VariantConfig.parse(spec) for name, spec in raw["variants"].items()
            }
        scenario = Scenario(**raw)
        if scenario.runtime not in ("process", "docker"):
            raise ValueError(f"Unknown runtime {scenario.runtime}")
        if not scenario.workload and not scenario.phases:
            raise ValueError("The scenario must define workload or phases")
        return scenario

    def all_workload_items(self) -> list[WorkloadItem]:
        if self.phases:
            return [item for phase in self.phases for item in phase.workload]
        return list(self.workload)

    def variant_config(self, name: str) -> VariantConfig:
        return VariantConfig.parse(self.variants[name])

    def gas_limit_of(self, variant: str) -> str:
        return self.variant_config(variant).gas_limit or self.gas_limit

    def resources_of(self, node_index: int) -> NodeResources:
        return self.node_resources.get(str(node_index), self.node_resources["default"])

    @property
    def total_transactions(self) -> int:
        return int(self.rate_tps * self.duration_seconds)
