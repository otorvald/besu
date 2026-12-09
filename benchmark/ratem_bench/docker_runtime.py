"""Docker runtime: every node runs in its own container, with dedicated physical cores and
memory / disk limits, on a private bridge network."""

import hashlib
import ipaddress
import json
import os
import shutil
import subprocess
from pathlib import Path

P2P_PORT = 30303
RPC_PORT = 8545
METRICS_PORT = 9545
IMAGE_NAME = "ratem-besu"
DOCKERFILE = Path(__file__).resolve().parent.parent / "docker" / "Dockerfile"


def docker(*args: str, check: bool = True) -> str:
    result = subprocess.run(["docker", *args], capture_output=True, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:2])} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def ensure_image(besu_bin: Path, base_image: str) -> str:
    """Builds the image from the local Besu distribution, once per distribution content."""
    dist_dir = besu_bin.resolve().parent.parent
    digest = hashlib.sha256(base_image.encode())
    for path in sorted((dist_dir / "lib").iterdir()):
        stat = path.stat()
        digest.update(f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}".encode())
    tag = f"{IMAGE_NAME}:{digest.hexdigest()[:12]}"
    if docker("images", "-q", tag):
        return tag
    subprocess.run(
        [
            "docker", "build", "-q", "-f", str(DOCKERFILE),
            "--build-arg", f"BASE_IMAGE={base_image}",
            "-t", tag, str(dist_dir.parent),
        ],
        check=True,
        capture_output=True,
    )
    return tag


def ensure_network(name: str, subnet: str) -> None:
    if not docker("network", "ls", "-q", "--filter", f"name=^{name}$"):
        docker("network", "create", "--subnet", subnet, name)


def physical_cores() -> dict[int, list[int]]:
    """Maps every physical core id to its hardware threads (logical CPUs)."""
    cores: dict[int, list[int]] = {}
    for cpu_dir in Path("/sys/devices/system/cpu").glob("cpu[0-9]*"):
        core_file = cpu_dir / "topology" / "core_id"
        if core_file.exists():
            cores.setdefault(int(core_file.read_text()), []).append(int(cpu_dir.name[3:]))
    return {core: sorted(cpus) for core, cpus in cores.items()}


def threads_of(core_ids: list[int]) -> list[int]:
    topology = physical_cores()
    return sorted(cpu for core in core_ids for cpu in topology[core])


def allocate_cpusets(scenario) -> list[list[int]]:
    """Gives every node its own whole physical cores, taken in order from the pool."""
    from .config import parse_cpu_list

    pool = parse_cpu_list(scenario.docker.node_core_pool)
    harness = set(parse_cpu_list(scenario.docker.harness_cores))
    if harness & set(pool):
        raise ValueError("The node core pool and the harness cores overlap")
    cpusets = []
    for index in range(1, scenario.nodes + 1):
        wanted = scenario.resources_of(index).cores
        if wanted > len(pool):
            raise ValueError(
                f"Not enough physical cores in the pool {scenario.docker.node_core_pool} "
                f"for {scenario.nodes} nodes"
            )
        cores, pool = pool[:wanted], pool[wanted:]
        cpusets.append(threads_of(cores))
    return cpusets


def start_nodes(network) -> None:
    scenario = network.scenario
    settings = scenario.docker
    image = ensure_image(network.besu_bin, settings.base_image)
    ensure_network(settings.network, settings.subnet)
    subnet = ipaddress.ip_network(settings.subnet)
    cpusets = allocate_cpusets(scenario)

    for node, cpuset in zip(network.nodes, cpusets):
        node.container = f"ratem-node{node.index}"
        node.container_ip = str(subnet.network_address + 10 + node.index)
        node.cpuset = ",".join(map(str, cpuset))
        docker("rm", "-f", node.container, check=False)

    for node in network.nodes:
        shutil.copy(network.genesis_path, node.data_dir / "genesis.json")
        static_nodes = [n.enode for n in network.nodes if n is not node]
        (node.data_dir / "static-nodes.json").write_text(json.dumps(static_nodes))
        resources = scenario.resources_of(node.index)
        threads = len(node.cpuset.split(","))

        limits = ["--cpuset-cpus", node.cpuset]
        if resources.memory_gb:
            memory = f"{int(resources.memory_gb * 1024)}m"
            limits += ["--memory", memory, "--memory-swap", memory]
        for flag, value, unit in (
            ("--device-write-bps", resources.write_mbps, "mb"),
            ("--device-read-bps", resources.read_mbps, "mb"),
            ("--device-write-iops", resources.write_iops, ""),
            ("--device-read-iops", resources.read_iops, ""),
        ):
            if value:
                limits += [flag, f"{settings.disk_device}:{value}{unit}"]

        java_opts = f"-XX:ActiveProcessorCount={threads}"
        if resources.heap_gb:
            java_opts += f" -Xmx{int(resources.heap_gb * 1024)}m"

        besu_args = [
            "--data-path=/data",
            "--genesis-file=/data/genesis.json",
            f"--p2p-host={node.container_ip}",
            f"--p2p-port={P2P_PORT}",
            "--rpc-http-enabled",
            "--rpc-http-host=0.0.0.0",
            f"--rpc-http-port={RPC_PORT}",
            "--rpc-http-api=ETH,NET,QBFT,WEB3,TXPOOL",
            "--rpc-http-max-active-connections=1000",
            "--host-allowlist=*",
            "--metrics-enabled",
            "--metrics-host=0.0.0.0",
            f"--metrics-port={METRICS_PORT}",
            "--sync-min-peers=0",
            "--min-gas-price=0",
            "--discovery-enabled=false",
            "--color-enabled=false",
            "--static-nodes-file=/data/static-nodes.json",
            *scenario.besu_args,
            *network.node_extra_args(node, in_docker=True),
        ]
        node.cli_args = list(besu_args)
        docker(
            "run", "-d",
            "--name", node.container,
            "--network", settings.network,
            "--ip", node.container_ip,
            "--user", f"{os.getuid()}:{os.getgid()}",
            "-e", "HOME=/data",
            # same time zone as the host, so log timestamps match the harness clock
            "-e", f"TZ={host_time_zone()}",
            "-e", f"BESU_OPTS={java_opts}",
            "-v", f"{node.data_dir.resolve()}:/data",
            "-p", f"127.0.0.1:{node.rpc_port}:{RPC_PORT}",
            "-p", f"127.0.0.1:{node.metrics_port}:{METRICS_PORT}",
            *limits,
            image,
            *besu_args,
        )
        node.container_pid = int(docker("inspect", "-f", "{{.State.Pid}}", node.container))
        node.log_path = node.data_dir.parent / "besu.log"
        node.log_follower = subprocess.Popen(
            ["docker", "logs", "-f", node.container],
            stdout=open(node.log_path, "w"),
            stderr=subprocess.STDOUT,
        )


def host_time_zone() -> str:
    target = os.path.realpath("/etc/localtime")
    return target.split("zoneinfo/", 1)[1] if "zoneinfo/" in target else "UTC"


def exit_code(container: str) -> int | None:
    state = docker("inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}", container, check=False)
    if not state:
        return -1
    running, code = state.split()
    return None if running == "true" else int(code)


def stop_nodes(network) -> None:
    containers = [n.container for n in network.nodes if n.container]
    if containers:
        docker("stop", "-t", "30", *containers, check=False)
        docker("rm", "-f", *containers, check=False)
    for node in network.nodes:
        if node.log_follower:
            try:
                node.log_follower.wait(timeout=10)
            except subprocess.TimeoutExpired:
                node.log_follower.kill()


def describe(network) -> dict:
    """Resource layout of the nodes, recorded in the results."""
    return {
        n.index: {
            "container": n.container,
            "cpuset": n.cpuset,
            "limits": vars(network.scenario.resources_of(n.index)),
        }
        for n in network.nodes
    }
