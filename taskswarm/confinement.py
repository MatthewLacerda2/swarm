"""How a sandbox is confined: the systemd-run (limits) -> pasta (network) -> bwrap
(mounts, namespaces) command line built from a `SandboxSpec`.

Limits: each sandbox is a systemd scope in task-swarm.slice, with its memory (no swap),
its tasks and its CPU capped.

Mounts: the system directories are bound read-only, and /proc, /dev, /run and /tmp are
the sandbox's own. /home, /mnt and /media are empty, so the user's personal files and
every credential in their home directory are invisible. /task is a read-only tmpfs that
holds only the spec's binds, each read-only unless it is marked writable. bwrap drops
every capability and replaces the environment with the spec's.

Network: pasta gives the sandbox its own network namespace. Loopback inside it reaches
one host port only, forwarded with -T: the sandbox's SEARXNG_PORT leads to the spec's
`search_port`. In a run that is the port of the run's search gate (searches.py), set by
the orchestrator before any agent starts; a spec built without it (the default, as in
the tests) leads straight to SearXNG, and its searches are not counted. With block_lan
(on by default in `RunConfig`), an nftables table loaded inside that namespace before
bwrap starts rejects private and link-local destinations (LAN, VPN peers, Docker
bridges, the host's own addresses), except the DNS servers in /etc/resolv.conf. A spec
without network gets no pasta and an unshared network.

A change here changes what every sandbox is allowed: it comes with an escape test
(tests/test_sandbox_escape.py).
"""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import config

SANDBOX_UID = os.getuid()
SANDBOX_GID = os.getgid()

# Top-level directories that are never bound from the host.
ROOT = "/task"
_NOT_BOUND = {"proc", "dev", "run", "tmp", "home", "mnt", "media", ROOT.strip("/"), "lost+found"}

_PRIVATE_V4 = (
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "224.0.0.0/3",
)
_PRIVATE_V6 = ("::1/128", "fc00::/7", "fe80::/10", "ff00::/8")


class SandboxError(RuntimeError):
    pass


@dataclass
class Bind:
    host: Path
    inside: str
    writable: bool = False


@dataclass
class SandboxSpec:
    name: str  # agent id
    home_inside: str  # cwd and $HOME inside
    binds: list[Bind]
    env: dict[str, str] = field(default_factory=dict)
    network: bool = True
    memory_gb: int = 3
    cpus: int = 2
    tasks: int = 512
    slice: str = "task-swarm.slice"
    block_lan: bool = False  # nftables egress filter for private addresses
    state_dir: Path | None = None  # host-only dir for the nft rules file
    search_port: int = config.SEARXNG_PORT  # host port the sandbox's search port leads to


def resolv_nameservers() -> list[str]:
    servers = []
    try:
        for line in Path("/etc/resolv.conf").read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "nameserver":
                servers.append(parts[1].split("%")[0])
    except OSError:
        pass
    return servers


def egress_rules() -> str:
    """nftables table loaded inside the sandbox's network namespace."""
    allow = []
    for ns in resolv_nameservers():
        ip = ipaddress.ip_address(ns)
        fam = "ip" if ip.version == 4 else "ip6"
        allow.append(f"    {fam} daddr {ns} meta l4proto {{ udp, tcp }} th dport 53 accept")
    v4 = ", ".join(_PRIVATE_V4)
    v6 = ", ".join(_PRIVATE_V6)
    return "\n".join(
        [
            "table inet taskswarm {",
            "  chain out {",
            "    type filter hook output priority 0; policy accept;",
            '    oifname "lo" accept',
            *allow,
            f"    ip daddr {{ {v4} }} counter reject",
            f"    ip6 daddr {{ {v6} }} counter reject",
            "  }",
            "}",
            "",
        ]
    )


def _unit_safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9-]", "-", name)


def _root_binds() -> list[str]:
    args: list[str] = []
    for entry in sorted(os.listdir("/")):
        if entry in _NOT_BOUND:
            continue
        path = Path("/") / entry
        if path.is_symlink():
            args += ["--symlink", os.readlink(path), str(path)]
        elif path.is_dir():
            args += ["--ro-bind", str(path), str(path)]
    return args


def _mountpoint_dirs(binds: list[Bind]) -> list[str]:
    """--dir for every parent directory under ROOT, so mountpoints exist."""
    dirs: set[str] = set()
    for b in binds:
        parent = Path(b.inside).parent
        while str(parent) not in ("/", ""):
            dirs.add(str(parent))
            parent = parent.parent
    args: list[str] = []
    for d in sorted(dirs, key=lambda p: (p.count("/"), p)):
        if d in ("/home", "/mnt", "/tmp", "/run"):
            continue
        args += ["--dir", d]
    return args


def bwrap_args(spec: SandboxSpec) -> list[str]:
    args = [
        "bwrap",
        "--unshare-user",
        "--uid",
        str(SANDBOX_UID),
        "--gid",
        str(SANDBOX_GID),
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup-try",
        "--hostname",
        _unit_safe(spec.name),
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
    ]
    if not spec.network:
        args.append("--unshare-net")
    args += _root_binds()
    args += [
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/run",
        "--tmpfs",
        "/tmp",
        "--dir",
        "/home",
        "--dir",
        "/mnt",
        "--dir",
        "/media",
        "--tmpfs",
        ROOT,
    ]
    args += _mountpoint_dirs(spec.binds)
    # Read-only binds first, then writable ones (which may be nested inside them).
    for b in sorted(spec.binds, key=lambda b: (b.writable, b.inside.count("/"))):
        if not b.host.exists():
            raise SandboxError(f"bind source missing: {b.host}")
        args += ["--bind" if b.writable else "--ro-bind", str(b.host), b.inside]
    args += ["--remount-ro", ROOT, "--remount-ro", "/"]
    args += ["--clearenv"]
    for k, v in spec.env.items():
        args += ["--setenv", k, v]
    args += ["--chdir", spec.home_inside, "--", "/bin/bash", "--noprofile", "--norc"]
    return args


def full_command(spec: SandboxSpec, unit: str) -> list[str]:
    scope = [
        "systemd-run",
        "--user",
        "--scope",
        "--quiet",
        "--collect",
        f"--unit={unit}",
        f"--slice={spec.slice}",
        "-p",
        f"MemoryMax={spec.memory_gb}G",
        "-p",
        "MemorySwapMax=0",
        "-p",
        f"TasksMax={spec.tasks}",
        "-p",
        f"CPUQuota={spec.cpus * 100}%",
        "--",
    ]
    inner = bwrap_args(spec)
    if not spec.network:
        return scope + inner
    pasta = [
        "pasta",
        "--quiet",
        "--foreground",
        "--config-net",
        "--no-map-gw",
        "-t",
        "none",
        "-u",
        "none",
        "-U",
        "none",
        "-T",
        f"{config.SEARXNG_PORT}:{spec.search_port}",
        "--",
    ]
    if spec.block_lan:
        if spec.state_dir is None:
            raise SandboxError("state_dir is required for the egress rules")
        spec.state_dir.mkdir(parents=True, exist_ok=True)
        rules = spec.state_dir / "egress.nft"
        rules.write_text(egress_rules())
        # Inside pasta's namespace we are root: load the egress filter, then drop
        # into bwrap, which takes every capability away.
        pasta += ["/bin/sh", "-c", 'nft -f "$0" && exec "$@"', str(rules)]
    return scope + pasta + inner
