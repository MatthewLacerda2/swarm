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
bridges, the host's own addresses), except port 53 of the DNS servers a sandbox is given.
Those are the servers in the host's /etc/resolv.conf that are not on the host itself, or,
where it names none (systemd-resolved's stub on 127.0.0.53, unreachable from the
sandbox's own network), the servers systemd-resolved forwards to (`dns_file`). That file
is bound read-only where the sandbox's /etc/resolv.conf leads, which on such a host is
inside its own /run. A host where neither file names a server a sandbox can reach is
refused before a run starts (`dns_problem`); a sandbox started later while that is so
(the network down for a moment) starts without DNS for its life, as it would have
before. A spec without network gets no pasta, no DNS and an unshared network.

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


# Where the host keeps its DNS servers (tests point these elsewhere). systemd-resolved's
# stub, the Ubuntu default, makes /etc/resolv.conf name 127.0.0.53 on the host's own
# loopback and lists the servers it forwards to in RESOLVED_UPSTREAM.
HOST_RESOLV = Path("/etc/resolv.conf")
RESOLVED_UPSTREAM = Path("/run/systemd/resolve/resolv.conf")
RESOLVED_STUB = "127.0.0.53"
# What a program inside a sandbox reads, whatever the host file was.
RESOLV_INSIDE = "/etc/resolv.conf"


def resolv_nameservers(path: Path) -> list[str]:
    """The DNS servers a resolv.conf names, without an IPv6 zone; none if it can't be read."""
    servers = []
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "nameserver":
            try:
                servers.append(str(ipaddress.ip_address(parts[1].split("%")[0])))
            except ValueError:
                continue  # the resolver skips it too
    return servers


def _on_this_host(server: str) -> bool:
    ip = ipaddress.ip_address(server)
    return ip.is_loopback or ip.is_unspecified


def reachable_nameservers(path: Path) -> list[str]:
    """The servers a resolv.conf names that a sandbox can reach: not the host's own, which
    lie on a loopback the sandbox, on a network of its own, does not share."""
    return [s for s in resolv_nameservers(path) if not _on_this_host(s)]


def dns_file() -> Path | None:
    """The host file a sandbox reads as its resolv.conf: /etc/resolv.conf if it names a
    server a sandbox can reach, else the servers systemd-resolved's stub (127.0.0.53)
    forwards to. A server on the host itself listed beside a reachable one does no harm:
    inside, its port is closed and the resolver moves on at once. None when neither file
    names a reachable server (`dns_problem` says why)."""
    for path in (HOST_RESOLV, RESOLVED_UPSTREAM):
        if reachable_nameservers(path):
            return path
    return None


def dns_problem() -> str | None:
    """Why no name would resolve in a sandbox on this host, and what to do; None if one would."""
    resolv = dns_file()
    if resolv is not None:
        try:
            if _dns_target() is not None:
                return None
        except SandboxError as e:
            return f"{e}, so a sandbox could find no DNS server. Make {RESOLV_INSIDE} a file."
        return (
            f"{RESOLV_INSIDE} is missing on this machine, and it is where a sandbox's programs "
            f"look for DNS servers. Create it: with systemd-resolved, `sudo ln -s "
            f"{RESOLVED_UPSTREAM.parent}/stub-resolv.conf {RESOLV_INSIDE}`."
        )
    if not os.access(HOST_RESOLV, os.R_OK):
        return (
            f"{HOST_RESOLV} is missing or can't be read, so no name would resolve in a "
            f"sandbox. Make it a file that names a DNS server outside this machine."
        )
    named = resolv_nameservers(HOST_RESOLV)
    # What waiting can fix: a file that names no server yet (NetworkManager while the link
    # is down), or systemd-resolved's stub with no upstream server yet.
    stub_waiting = set(named) == {RESOLVED_STUB} and RESOLVED_UPSTREAM.exists()
    if not named or (stub_waiting and not resolv_nameservers(RESOLVED_UPSTREAM)):
        return (
            f"this machine knows no DNS server now ({HOST_RESOLV} names "
            f"{', '.join(named) or 'none'}, {RESOLVED_UPSTREAM} "
            f"{'names none' if RESOLVED_UPSTREAM.exists() else 'is not there'}), so no name "
            "would resolve in a sandbox. Is the network up? Try again once it is."
        )
    return (
        f"{HOST_RESOLV} names {', '.join(named)}, on this machine itself, and a sandbox has a "
        f"network of its own, so no name would resolve in it. {RESOLVED_UPSTREAM}, where "
        "systemd-resolved lists the servers it forwards to, names none a sandbox can reach "
        f"either. Make {HOST_RESOLV} name a DNS server outside this machine (your router's, "
        "or your provider's)."
    )


def _leads_to(path: str, root: str = "/") -> str:
    """Where `path` leads inside a sandbox. Links are followed as the host has them in the
    directories a sandbox shares with the host; one it gets empty (its own /run) holds
    none, so there the rest of the path is taken as written. `root` is the host's / (a
    test gives another)."""
    done, rest, hops = "/", path.split("/"), 0
    while rest:
        part = rest.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            done = os.path.dirname(done)
            continue
        here = os.path.join(done, part)
        if here.split("/")[1] in _NOT_BOUND:
            return os.path.normpath(os.path.join(here, *rest))
        host = os.path.join(root, here.lstrip("/"))
        if not os.path.islink(host):
            done = here
            continue
        hops += 1
        if hops > 40:
            raise SandboxError(f"{path} on this host: too many levels of symbolic links")
        target = os.readlink(host)
        rest = target.split("/") + rest
        if target.startswith("/"):
            done = "/"
    return done


def _dns_target() -> str | None:
    """Where a sandbox's resolv.conf leads, if a file can be put there. Inside a folder it
    gets empty (its own /run, where /etc/resolv.conf links on a host with systemd-resolved
    or NetworkManager) one is made; in one it shares with the host, read-only, only a file
    that exists can be covered. None: nowhere."""
    target = _leads_to(RESOLV_INSIDE)
    if target.split("/")[1] in _NOT_BOUND or os.path.isfile(target):
        return target
    return None


def _dns_bind(resolv: Path | None) -> list[str]:
    """The host's DNS file, read-only, where the sandbox's resolv.conf leads: always, even
    over itself (a plain /etc/resolv.conf), so the sandbox reads it as it was at start,
    when its egress rules were built from it. Where the host's file links into /run, the
    sandbox's own /run is empty, and without this the link would lead nowhere."""
    if resolv is None or (target := _dns_target()) is None:
        return []
    return ["--ro-bind", str(resolv), target]


def egress_rules(dns_servers: list[str]) -> str:
    """nftables table loaded inside the sandbox's network namespace: `dns_servers` are
    the only private addresses it reaches, on port 53 only."""
    allow = []
    for ns in dns_servers:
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


def bwrap_args(spec: SandboxSpec, resolv: Path | None = None) -> list[str]:
    """`resolv` is the host's DNS file (`dns_file`), for a sandbox with network."""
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
    if spec.network:
        args += _dns_bind(resolv)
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
    if not spec.network:
        return scope + bwrap_args(spec)
    resolv = dns_file()
    inner = bwrap_args(spec, resolv)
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
        rules.write_text(egress_rules(reachable_nameservers(resolv) if resolv else []))
        # Inside pasta's namespace we are root: load the egress filter, then drop
        # into bwrap, which takes every capability away.
        pasta += ["/bin/sh", "-c", 'nft -f "$0" && exec "$@"', str(rules)]
    return scope + pasta + inner
