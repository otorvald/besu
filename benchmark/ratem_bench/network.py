"""Creation and lifecycle of a local multi-node QBFT network."""

import json
import os
import shutil
import signal
import socket
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

from . import docker_runtime
from .config import Scenario, VariantConfig

P2P_BASE_PORT = 31000
RPC_BASE_PORT = 18540
METRICS_BASE_PORT = 19540


@dataclass
class Node:
    index: int
    data_dir: Path
    p2p_port: int
    rpc_port: int
    metrics_port: int
    public_key: str
    process: subprocess.Popen | None = None
    log_path: Path | None = None
    # docker runtime only
    container: str | None = None
    container_ip: str | None = None
    container_pid: int | None = None
    cpuset: str | None = None
    log_follower: subprocess.Popen | None = None
    cli_args: list[str] = field(default_factory=list)

    @property
    def pid(self) -> int:
        return self.container_pid if self.container else self.process.pid

    def exit_code(self) -> int | None:
        """Returns the exit code if the node stopped, None while it is running."""
        if self.container:
            return docker_runtime.exit_code(self.container)
        return self.process.poll()

    @property
    def rpc_url(self) -> str:
        return f"http://127.0.0.1:{self.rpc_port}"

    @property
    def metrics_url(self) -> str:
        return f"http://127.0.0.1:{self.metrics_port}/metrics"

    @property
    def enode(self) -> str:
        if self.container:
            return f"enode://{self.public_key}@{self.container_ip}:{docker_runtime.P2P_PORT}"
        return f"enode://{self.public_key}@127.0.0.1:{self.p2p_port}"


@dataclass
class Network:
    scenario: Scenario
    run_dir: Path
    besu_bin: Path
    extra_args: list[str] | VariantConfig
    funded_accounts: dict[str, int]
    nodes: list[Node] = field(default_factory=list)

    @property
    def variant_config(self) -> VariantConfig:
        return VariantConfig.parse(self.extra_args)

    @property
    def gas_limit(self) -> str:
        return self.variant_config.gas_limit or self.scenario.gas_limit

    def node_extra_args(self, node: Node, in_docker: bool = False) -> list[str]:
        vc = self.variant_config
        args = vc.args_for_node(node.index)
        if vc.alpha_file:
            src = Path(vc.alpha_file).resolve()
            dst = node.data_dir / "ratem-alpha.json"
            shutil.copy(src, dst)
            alpha_arg_path = "/data/ratem-alpha.json" if in_docker else str(dst.resolve())
            if not any(a.startswith("--Xratem-alpha-file") for a in args):
                args.append(f"--Xratem-alpha-file={alpha_arg_path}")
        return args

    def generate(self) -> None:
        """Generates genesis and validator keys with the Besu operator tool."""
        net_dir = self.run_dir / "network"
        if net_dir.exists():
            shutil.rmtree(net_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)

        s = self.scenario
        genesis_config = {
            "chainId": s.chain_id,
            "homesteadBlock": 0,
            "eip150Block": 0,
            "eip155Block": 0,
            "eip158Block": 0,
            "byzantiumBlock": 0,
            "constantinopleBlock": 0,
            "petersburgBlock": 0,
            "istanbulBlock": 0,
            "berlinBlock": 0,
            "londonBlock": 0,
            "shanghaiTime": 0,
            "qbft": {
                "blockperiodseconds": s.block_period_seconds,
                "epochlength": 30000,
                "requesttimeoutseconds": s.request_timeout_seconds,
            },
        }
        operator_config = {
            "genesis": {
                "config": genesis_config,
                "nonce": "0x0",
                "timestamp": "0x0",
                "gasLimit": self.gas_limit,
                "difficulty": "0x1",
                "mixHash": "0x63746963616c2062797a616e74696e65206661756c7420746f6c6572616e6365",
                "coinbase": "0x0000000000000000000000000000000000000000",
                "alloc": {
                    addr[2:].lower(): {"balance": hex(balance)}
                    for addr, balance in self.funded_accounts.items()
                },
            },
            "blockchain": {"nodes": {"generate": True, "count": s.nodes}},
        }
        config_path = self.run_dir / "operator-config.json"
        config_path.write_text(json.dumps(operator_config, indent=2))
        subprocess.run(
            [
                str(self.besu_bin),
                "operator",
                "generate-blockchain-config",
                f"--config-file={config_path}",
                f"--to={net_dir}",
                "--private-key-file-name=key",
            ],
            check=True,
            capture_output=True,
        )

        key_dirs = sorted(p for p in (net_dir / "keys").iterdir() if p.is_dir())
        for i, key_dir in enumerate(key_dirs):
            data_dir = self.run_dir / f"node{i + 1}" / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy(key_dir / "key", data_dir / "key")
            public_key = (key_dir / "key.pub").read_text().strip().removeprefix("0x")
            self.nodes.append(
                Node(
                    index=i + 1,
                    data_dir=data_dir,
                    p2p_port=P2P_BASE_PORT + i,
                    rpc_port=RPC_BASE_PORT + i,
                    metrics_port=METRICS_BASE_PORT + i,
                    public_key=public_key,
                )
            )

    @property
    def genesis_path(self) -> Path:
        return self.run_dir / "network" / "genesis.json"

    def start(self, timeout: float = 120.0) -> None:
        for node in self.nodes:
            for port in (node.p2p_port, node.rpc_port, node.metrics_port):
                if not _port_free(port):
                    raise RuntimeError(f"Port {port} is already in use")

        if self.scenario.runtime == "docker":
            docker_runtime.start_nodes(self)
        else:
            self._start_processes()
        self._wait_ready(timeout)

    def _start_processes(self) -> None:
        for node in self.nodes:
            args = [
                str(self.besu_bin),
                f"--data-path={node.data_dir}",
                f"--genesis-file={self.genesis_path}",
                "--p2p-host=127.0.0.1",
                f"--p2p-port={node.p2p_port}",
                "--rpc-http-enabled",
                "--rpc-http-api=ETH,NET,QBFT,WEB3,TXPOOL",
                f"--rpc-http-port={node.rpc_port}",
                "--rpc-http-max-active-connections=1000",
                "--host-allowlist=*",
                "--metrics-enabled",
                f"--metrics-port={node.metrics_port}",
                "--sync-min-peers=0",
                "--min-gas-price=0",
                "--discovery-enabled=false",
                "--color-enabled=false",
                *self.scenario.besu_args,
                *self.node_extra_args(node, in_docker=False),
            ]
            # static peering, so all validators connect without discovery
            static_nodes = [n.enode for n in self.nodes if n is not node]
            (node.data_dir / "static-nodes.json").write_text(json.dumps(static_nodes))
            args.append(f"--static-nodes-file={node.data_dir / 'static-nodes.json'}")
            node.cli_args = list(args[1:])

            node.log_path = node.data_dir.parent / "besu.log"
            log_file = open(node.log_path, "w")
            env = dict(os.environ)
            env.setdefault("BESU_OPTS", self.scenario.java_opts)
            node.process = subprocess.Popen(
                args,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )

    def _wait_ready(self, timeout: float) -> None:
        deadline = time.time() + timeout
        expected_peers = len(self.nodes) - 1
        initial_head: int | None = None
        while time.time() < deadline:
            for node in self.nodes:
                code = node.exit_code()
                if code is not None:
                    raise RuntimeError(
                        f"Node {node.index} exited with code {code}, see {node.log_path}"
                    )
            try:
                ready = all(
                    _rpc(n.rpc_url, "net_peerCount") is not None
                    and int(_rpc(n.rpc_url, "net_peerCount"), 16) >= expected_peers
                    for n in self.nodes
                )
                head_hex = _rpc(self.nodes[0].rpc_url, "eth_blockNumber")
                if head_hex is not None:
                    head = int(head_hex, 16)
                    if initial_head is None:
                        initial_head = head
                    target_head = max(2, initial_head + 1)
                    if ready and head >= target_head:
                        return
            except (requests.RequestException, TypeError, ValueError):
                pass
            time.sleep(0.5)
        raise TimeoutError("Network did not become ready in time")

    def stop(self) -> None:
        if self.scenario.runtime == "docker":
            docker_runtime.stop_nodes(self)
            return
        for node in self.nodes:
            if node.process and node.process.poll() is None:
                os.killpg(node.process.pid, signal.SIGTERM)
        for node in self.nodes:
            if node.process:
                try:
                    node.process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    os.killpg(node.process.pid, signal.SIGKILL)

    def cleanup_databases(self) -> None:
        """Removes the chain databases, keeping logs and results."""
        for node in self.nodes:
            for name in ("database", "caches"):
                shutil.rmtree(node.data_dir / name, ignore_errors=True)


def _rpc(url: str, method: str, params: list | None = None):
    response = requests.post(
        url,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []},
        timeout=5,
    )
    return response.json().get("result")


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) != 0
