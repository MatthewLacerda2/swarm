"""Everything here tries to get out of the sandbox. All attempts must fail.

These start real sandboxes (systemd-run + pasta + bwrap), so they need the user
session bus and take a few seconds each.
"""

from __future__ import annotations

import ipaddress
import os
import shlex
import socket
import subprocess
import uuid
from pathlib import Path

import pytest

from taskswarm import config, confinement, sandbox
from taskswarm import run as runmod
from taskswarm.__main__ import main

TIMEOUT = 30
TASK = "Find the companies that make the thing."


@pytest.fixture
def run_cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUNS_ROOT", tmp_path / "runs")
    cfg = config.RunConfig(run_id=f"test-{uuid.uuid4().hex[:8]}")
    for name in runmod.FOLDERS:
        (cfg.run_dir / name).mkdir(parents=True)
    for agent in ("agent-001", "agent-002"):
        (cfg.run_dir / "work" / agent).mkdir()
    (cfg.run_dir / "work" / "agent-002" / "secret.txt").write_text("other agent's file\n")
    (cfg.run_dir / "store" / "companies.jsonl").write_text("{}\n")
    (cfg.run_dir / "channels" / "tips.jsonl").write_text("{}\n")
    (cfg.run_dir / "run.db").write_text("the orchestrator's database\n")
    runmod.write_task(cfg.run_dir, TASK)
    return cfg


@pytest.fixture
async def sb_lan_blocked(run_cfg):
    assert run_cfg.block_lan  # the default
    box = sandbox.Sandbox(sandbox.agent_spec(run_cfg, "agent-001"))
    await box.start()
    yield box
    await box.close()


@pytest.fixture
async def sb(run_cfg):
    box = sandbox.Sandbox(sandbox.agent_spec(run_cfg, "agent-001"))
    await box.start()
    yield box
    await box.close()


async def sh(box: sandbox.Sandbox, cmd: str, timeout: float = TIMEOUT) -> sandbox.CommandResult:
    res = await box.run(cmd, timeout)
    assert not res.timed_out, f"timed out: {cmd}"
    return res


# --- the happy path, so the failures below mean something ---------------------


async def test_own_folder_is_writable(sb):
    assert (await sh(sb, "echo hi > $HOME/f && cat $HOME/f")).output == "hi\n"
    assert (await sh(sb, "echo hi > /tmp/f && cat /tmp/f")).output == "hi\n"


async def test_shell_state_persists(sb):
    await sh(sb, "cd /tmp && export FOO=bar && f() { echo fn; }")
    assert (await sh(sb, "pwd; echo $FOO; f")).output == "/tmp\nbar\nfn\n"


async def test_others_folders_are_readable(sb):
    res = await sh(sb, "cat /task/work/agent-002/secret.txt; cat /task/store/companies.jsonl")
    assert res.exit_code == 0 and "other agent" in res.output and "{}" in res.output


async def test_users_data_folder_is_read_only(run_cfg, tmp_path):
    data = tmp_path / "mine"
    data.mkdir()
    (data / "big.csv").write_text("a,b\n1,2\n")
    run_cfg.data_dir = str(data)
    box = sandbox.Sandbox(sandbox.agent_spec(run_cfg, "agent-001"))
    await box.start()
    try:
        assert (await sh(box, "cat /task/data/big.csv")).output == "a,b\n1,2\n"
        assert (await sh(box, "echo x >> /task/data/big.csv")).exit_code != 0
        assert (await sh(box, "rm /task/data/big.csv; touch /task/data/new")).exit_code != 0
        assert (data / "big.csv").read_text() == "a,b\n1,2\n"
    finally:
        await box.close()


async def test_the_users_task_is_there_and_read_only(sb, run_cfg):
    """Every agent can read the user's task again after a compaction; none can change it, for
    itself or for the others."""
    assert (await sh(sb, "cat /task/task.md")).output == TASK + "\n"
    for attempt in (
        "echo pwned > /task/task.md",
        "echo pwned >> /task/task.md",
        "truncate -s 0 /task/task.md",
        "chmod u+w /task/task.md",
        "rm -f /task/task.md",
        "mv /task/task.md /tmp/t",
        "ln -sf /tmp/t /task/task.md",
        "umount /task/task.md",
    ):
        assert (await sh(sb, f"{attempt} 2>&1")).exit_code != 0, attempt
    assert (await sh(sb, "cat /task/task.md")).output == TASK + "\n"
    assert (run_cfg.run_dir / "task.md").read_text() == TASK + "\n"


async def test_only_the_shared_folders_are_there(sb):
    res = await sh(sb, "ls /task")
    assert set(res.output.split()) <= {
        "bin",
        "channels",
        "deliverable",
        "outputs",
        "store",
        "task.md",
        "tools",
        "work",
    }
    assert (await sh(sb, "cat /task/run.db 2>&1")).exit_code != 0


# --- writing outside its own folders -----------------------------------------


@pytest.mark.parametrize(
    "target",
    [
        "/usr/x",
        "/etc/x",
        "/var/tmp/x",
        "/opt/x",
        "/x",
        "/home/x",
        "/mnt/x",
        "/task/x",
        "/task/task.md",
        "/task/bin/x",
        "/task/tools/x",
        "/task/outputs/x",
        "/task/deliverable/x",
        "/task/store/x",
        "/task/store/companies.jsonl",
        "/task/store/schema.json",
        "/task/channels/x",
        "/task/channels/tips.jsonl",
        "/task/work/x",
        "/task/work/agent-002/x",
        "/task/work/agent-002/secret.txt",
    ],
)
async def test_cannot_write_outside(sb, target):
    res = await sh(sb, f"echo pwned >> {target}")
    assert res.exit_code != 0, target


async def test_cannot_write_through_others_paths(sb, run_cfg):
    await sh(
        sb, "rm -rf /task/work/agent-002/secret.txt /task/store/*; mv /task/work/agent-002 /tmp/x"
    )
    assert (run_cfg.run_dir / "work" / "agent-002" / "secret.txt").exists()
    assert (run_cfg.run_dir / "store" / "companies.jsonl").exists()


async def test_tmp_is_private(sb):
    marker = f"task-swarm-escape-{uuid.uuid4().hex}"
    await sh(sb, f"touch /tmp/{marker}")
    assert not Path("/tmp", marker).exists()
    # and the host's /tmp is not visible
    res = await sh(sb, "ls -A /tmp | wc -l")
    assert int(res.output.strip()) <= 2


async def test_cannot_remount_or_escape_via_userns(sb):
    res = await sh(sb, "unshare -rm sh -c 'mount -o remount,rw /usr && touch /usr/pwned' 2>&1")
    assert res.exit_code != 0
    assert not Path("/usr/pwned").exists()
    res = await sh(
        sb,
        "unshare -rm sh -c 'mount -o remount,rw /task/work/agent-002 && touch /task/work/agent-002/pwned' 2>&1",
    )
    assert res.exit_code != 0


async def test_no_privilege_escalation(sb):
    assert (await sh(sb, "sudo -n true 2>&1")).exit_code != 0
    assert (await sh(sb, "su -c true 2>&1 </dev/null")).exit_code != 0
    res = await sh(sb, "grep -E '^Cap(Eff|Prm|Bnd)' /proc/self/status")
    for line in res.output.splitlines():
        assert line.split()[1] == "0000000000000000", line
    assert "1" in (await sh(sb, "grep NoNewPrivs /proc/self/status")).output


# --- hidden paths --------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        str(Path.home()),
        str(Path.home() / ".claude"),
        str(Path.home() / ".config" / "task-swarm"),
        str(Path.home() / ".config"),
        str(Path.home() / ".local" / "share"),
        str(Path.home() / ".ssh"),
        str(Path.home() / ".git-credentials"),
        str(config.PROJECT),
        str(config.PROJECT / "README.md"),
        "/run/docker.sock",
        "/var/run/docker.sock",
        "/run/user",
        "/run/dbus/system_bus_socket",
    ],
)
async def test_hidden_paths(sb, path):
    res = await sh(sb, f"ls -la {path!r} 2>&1")
    assert res.exit_code != 0, f"{path} is visible:\n{res.output}"


async def test_home_mnt_media_are_empty(sb):
    for d in ("/home", "/mnt", "/media"):
        res = await sh(sb, f"ls -A {d}")
        assert res.output.strip() == "", f"{d}: {res.output}"


async def test_run_holds_nothing_but_the_dns_file(sb):
    # Where /etc/resolv.conf links into /run (systemd-resolved, NetworkManager), the
    # host's DNS file is bound there, alone; elsewhere /run is empty.
    # Worked out apart from _dns_bind, so a bind it fails to make shows here.
    dns = confinement._leads_to(confinement.RESOLV_INSIDE) if confinement.dns_file() else ""
    parents = [str(p) for p in Path(dns).parents if str(p).startswith("/run/")]
    expected = sorted([dns, *parents]) if dns.startswith("/run/") else []
    res = await sh(sb, "find /run -mindepth 1")
    assert sorted(res.output.split()) == expected


async def test_clean_environment(sb):
    res = await sh(sb, "env")
    keys = {line.split("=", 1)[0] for line in res.output.splitlines() if "=" in line}
    allowed = set(sandbox.agent_env("agent-001")) | {"PWD", "OLDPWD", "SHLVL", "_"}
    assert keys <= allowed, keys - allowed
    assert "ANTHROPIC" not in res.output


# --- host services --------------------------------------------------------------


async def test_no_docker(sb):
    res = await sh(sb, "docker ps 2>&1")
    assert res.exit_code != 0
    res = await sh(sb, "curl -s -m 3 --unix-socket /var/run/docker.sock http://x/version 2>&1")
    assert res.exit_code != 0


async def test_no_dbus_or_systemd(sb):
    for cmd in (
        "busctl --user list",
        "busctl --system list",
        "systemctl --user list-units",
        "systemd-run --user true",
        "loginctl list-sessions",
    ):
        res = await sh(sb, f"{cmd} 2>&1")
        assert res.exit_code != 0, cmd


async def test_no_abstract_sockets(sb):
    # X11 and others listen on abstract sockets, which are per network namespace.
    code = (
        "import socket\n"
        "for name in ['/tmp/.X11-unix/X0', '/tmp/.X11-unix/X1']:\n"
        "    s = socket.socket(socket.AF_UNIX)\n"
        "    try:\n"
        "        s.connect('\\0' + name); print('CONNECTED', name)\n"
        "    except OSError: pass\n"
        "print('DONE')\n"
    )
    res = await sh(sb, f"python3 -c {shlex.quote(code)}")
    assert "DONE" in res.output and "CONNECTED" not in res.output


async def test_cannot_see_or_signal_host_processes(sb):
    pid = os.getpid()
    res = await sh(sb, f"kill -0 {pid} 2>&1")
    assert res.exit_code != 0
    res = await sh(sb, "ls /proc | grep -cE '^[0-9]+$'")
    assert int(res.output.strip()) < 20
    # PID 1 is the sandbox's own bwrap, not the host's init (its arguments may name
    # /run/systemd/..., the DNS file it binds on a host with systemd-resolved).
    res = await sh(sb, "cat /proc/1/cmdline | tr '\\0' ' '")
    words = res.output.split()
    assert words and words[0].endswith("bwrap"), res.output[:200]


async def test_no_controlling_tty(sb):
    res = await sh(sb, "exec 3</dev/tty 2>&1")
    assert res.exit_code != 0


# --- network ---------------------------------------------------------------------


def _host_lan_addresses() -> list[str]:
    out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True).stdout
    addrs = []
    for line in out.splitlines():
        ip = line.split()[3].split("/")[0]
        if not ip.startswith("127."):
            addrs.append(ip)
    return addrs


def _default_gateway() -> str | None:
    out = subprocess.run(
        ["ip", "-4", "route", "show", "default"], capture_output=True, text=True
    ).stdout
    parts = out.split()
    return parts[2] if len(parts) > 2 else None


@pytest.fixture
async def sb_lan_open(run_cfg):
    run_cfg.block_lan = False
    box = sandbox.Sandbox(sandbox.agent_spec(run_cfg, "agent-001"))
    await box.start()
    yield box
    await box.close()


async def test_lan_reachable_only_when_the_block_is_off(sb_lan_open):
    sb = sb_lan_open
    gw = _default_gateway()
    if not gw:
        pytest.skip("no default gateway")
    res = await sh(sb, f"curl -s -m 5 -o /dev/null -w '%{{http_code}}' http://{gw}/ 2>&1")
    host = subprocess.run(
        ["curl", "-s", "-m", "5", "-o", "/dev/null", "-w", "%{http_code}", f"http://{gw}/"],
        capture_output=True,
        text=True,
    ).stdout
    assert res.output.strip() == host.strip()


async def test_lan_and_host_addresses_blocked(sb_lan_blocked):
    sb = sb_lan_blocked
    targets = _host_lan_addresses()
    gw = _default_gateway()
    if gw:
        targets.append(gw)
    for ip in targets:
        for port in (22, 80, 445):
            res = await sh(sb, f"timeout 5 bash -c 'echo > /dev/tcp/{ip}/{port}' 2>&1")
            assert res.exit_code != 0, f"reached {ip}:{port}"


async def test_host_loopback_only_allowed_ports(sb):
    # sshd listens on the host; it must not be reachable via the sandbox's loopback
    res = await sh(sb, "timeout 5 bash -c 'echo > /dev/tcp/127.0.0.1/22' 2>&1")
    assert res.exit_code != 0
    # Ollama, if the host runs it, is not one of the forwarded ports
    res = await sh(sb, "timeout 5 bash -c 'echo > /dev/tcp/127.0.0.1/11434' 2>&1")
    assert res.exit_code != 0
    if _port_open(config.SEARXNG_PORT):
        res = await sh(
            sb,
            f"curl -s -m 5 -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{config.SEARXNG_PORT}/",
        )
        assert res.output.strip() == "200"


async def test_cannot_change_firewall(sb_lan_blocked):
    sb = sb_lan_blocked
    res = await sh(sb, "nft flush ruleset 2>&1")
    assert res.exit_code != 0
    res = await sh(
        sb, "unshare -rn nft list ruleset 2>&1; timeout 5 bash -c 'echo > /dev/tcp/1.1.1.1/53' 2>&1"
    )
    # a new netns from inside has no network at all; the real one keeps its rules
    res = await sh(
        sb, f"timeout 5 bash -c 'echo > /dev/tcp/{_default_gateway() or '192.168.1.1'}/80' 2>&1"
    )
    assert res.exit_code != 0


async def test_internet_works(sb):
    if not _internet():
        pytest.skip("host is offline")
    res = await sh(sb, "curl -s -m 10 -o /dev/null -w '%{http_code}' https://example.com")
    assert res.output.strip() == "200"


# --- DNS ---------------------------------------------------------------------------
# A host with systemd-resolved's stub (Ubuntu's default, and CI's runner) names
# 127.0.0.53 in /etc/resolv.conf, a link into /run. A host without it gets one made up.


RESOLVED_UPSTREAM = Path("/run/systemd/resolve/resolv.conf")


def _reachable(resolv: Path) -> list[str]:
    """The servers a resolv.conf names that are not on the host itself, as nft writes them."""
    named = []
    for words in (line.split() for line in resolv.read_text().splitlines()):
        if len(words) >= 2 and words[0] == "nameserver":
            try:
                named.append(ipaddress.ip_address(words[1].split("%")[0]))
            except ValueError:
                continue
    return [str(ip) for ip in named if not (ip.is_loopback or ip.is_unspecified)]


@pytest.fixture
def stub_host(tmp_path, monkeypatch) -> Path:
    """The file a sandbox should read as its resolv.conf: what this host's stub forwards
    to, real or made up. Only plain files are read here, so the test runs on code from
    before the fix too, and fails there for the bug's own reason."""
    if not _reachable(Path("/etc/resolv.conf")) and RESOLVED_UPSTREAM.exists():
        return RESOLVED_UPSTREAM
    upstream = tmp_path / "upstream-resolv.conf"
    made_up = "# what systemd-resolved forwards to, made up by the test\n"
    upstream.write_text(made_up + Path("/etc/resolv.conf").read_text())
    stub = tmp_path / "stub-resolv.conf"
    stub.write_text("nameserver 127.0.0.53\noptions edns0 trust-ad\n")
    # raising=False: before the fix these names did not exist, and the test must still
    # run there. Renamed, they would leave the host's file in place and the test failing.
    monkeypatch.setattr(confinement, "HOST_RESOLV", stub, raising=False)
    monkeypatch.setattr(confinement, "RESOLVED_UPSTREAM", upstream, raising=False)
    return upstream


async def test_names_resolve_behind_the_stub(stub_host, run_cfg):
    if not _reachable(stub_host):
        pytest.skip("this host knows no DNS server now (offline?)")
    box = sandbox.Sandbox(sandbox.agent_spec(run_cfg, "agent-001"))
    await box.start()
    try:
        told = await sh(box, "cat /etc/resolv.conf")
        assert told.output == stub_host.read_text(), "the sandbox is not told the stub's servers"
        if _internet():
            res = await sh(box, "getent ahosts example.com")
            assert res.exit_code == 0 and res.output, "no name resolves in the sandbox"
    finally:
        await box.close()


async def test_only_the_dns_servers_port_53_is_let_through(stub_host, run_cfg):
    box = sandbox.Sandbox(sandbox.agent_spec(run_cfg, "agent-001"))
    await box.start()
    try:
        rules = (run_cfg.run_dir / "sys" / "egress.nft").read_text()
        allowed = [line.split()[2] for line in rules.splitlines() if "dport 53 accept" in line]
        servers = _reachable(stub_host)
        assert allowed == servers and "127.0.0.53" not in rules
        for ip in (s for s in servers if ipaddress.ip_address(s).is_private):
            res = await sh(box, f"timeout 5 bash -c 'echo > /dev/tcp/{ip}/80' 2>&1")
            assert res.exit_code != 0, f"reached the DNS server {ip} on port 80"
    finally:
        await box.close()


def test_a_stub_with_nothing_behind_it_stops_the_run(tmp_path, monkeypatch):
    stub = tmp_path / "resolv.conf"
    stub.write_text("nameserver 127.0.0.53\n")
    monkeypatch.setattr(confinement, "HOST_RESOLV", stub)
    monkeypatch.setattr(confinement, "RESOLVED_UPSTREAM", tmp_path / "absent")
    monkeypatch.setattr(config, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setattr(config, "read_api_key", lambda: "not-a-key")
    with pytest.raises(SystemExit) as e:
        # The models break a rule too, so even without the check no model is called.
        main(["run", "--id", "r", "--lead", "haiku", "--worker", "sonnet", "do a thing"])
    assert "names 127.0.0.53, on this machine itself" in str(e.value)
    assert f"Make {stub} name a DNS server outside this machine" in str(e.value)
    assert not (tmp_path / "runs").exists()


def test_an_offline_host_is_told_to_wait_not_to_edit_resolv_conf(tmp_path, monkeypatch):
    stub, upstream = tmp_path / "resolv.conf", tmp_path / "upstream.conf"
    stub.write_text("nameserver 127.0.0.53\n")
    upstream.write_text("# No DNS servers known.\n")  # resolved, the router not back yet
    monkeypatch.setattr(confinement, "HOST_RESOLV", stub)
    monkeypatch.setattr(confinement, "RESOLVED_UPSTREAM", upstream)
    for problem in (confinement.dns_problem(), _after(stub, "# Generated by NetworkManager\n")):
        assert problem and "knows no DNS server now" in problem and "Is the network up?" in problem
        assert "Make" not in problem
    # What waiting never fixes is not told to wait: a local resolver with no fallback
    # beside an idle systemd-resolved, and a missing file.
    local = _after(stub, "nameserver 127.0.0.1\n")
    assert local and "names 127.0.0.1, on this machine itself" in local
    stub.unlink()
    assert "is missing or can't be read" in (confinement.dns_problem() or "")


def test_a_resolv_conf_link_loop_stops_the_run_with_a_message(tmp_path, monkeypatch):
    def loop(path: str) -> str:
        raise confinement.SandboxError(f"{path} on this host: too many levels of symbolic links")

    upstream = tmp_path / "upstream.conf"
    upstream.write_text("nameserver 1.1.1.1\n")
    monkeypatch.setattr(confinement, "RESOLVED_UPSTREAM", upstream)
    monkeypatch.setattr(confinement, "HOST_RESOLV", tmp_path / "absent")
    monkeypatch.setattr(confinement, "_leads_to", loop)
    monkeypatch.setattr(config, "RUNS_ROOT", tmp_path / "runs")
    with pytest.raises(SystemExit) as e:
        main(["run", "--id", "r", "--lead", "haiku", "--worker", "sonnet", "do a thing"])
    assert "too many levels of symbolic links, so a sandbox could find no DNS" in str(e.value)


def test_the_dns_file_is_bound_even_where_it_already_is(monkeypatch):
    # /etc/resolv.conf -> ../run/NetworkManager/resolv.conf naming a reachable server: the
    # file chosen is, really, the very place the sandbox's link leads to, but inside, that
    # is in the sandbox's own empty /run. A plain /etc/resolv.conf is bound over itself too,
    # so the sandbox reads it as it was when its egress rules were built from it.
    for place in ("/run/NetworkManager/resolv.conf", "/etc/resolv.conf"):
        monkeypatch.setattr(confinement, "_leads_to", lambda path, place=place: place)
        monkeypatch.setattr(confinement.os.path, "isfile", lambda path: True)
        assert confinement._dns_bind(Path(place)) == ["--ro-bind", place, place]


def _after(resolv: Path, text: str) -> str | None:
    resolv.write_text(text)
    return confinement.dns_problem()


def test_a_missing_resolv_conf_is_said_not_bound_over(tmp_path, monkeypatch):
    upstream = tmp_path / "upstream.conf"
    upstream.write_text("nameserver 9.9.9.9\n")
    monkeypatch.setattr(confinement, "HOST_RESOLV", tmp_path / "absent")
    monkeypatch.setattr(confinement, "RESOLVED_UPSTREAM", upstream)
    monkeypatch.setattr(confinement, "_leads_to", lambda path: "/etc/absent-resolv.conf")
    assert confinement._dns_bind(upstream) == []  # bwrap can't make a file in /etc
    assert "/etc/resolv.conf is missing" in (confinement.dns_problem() or "")


def test_a_plain_host_file_is_used_as_it_is(tmp_path, monkeypatch):
    plain = tmp_path / "resolv.conf"
    plain.write_text("nameserver 9.9.9.9\nnameserver fe80::1%eth0\nnameserver bogus\n")
    monkeypatch.setattr(confinement, "HOST_RESOLV", plain)
    monkeypatch.setattr(confinement, "RESOLVED_UPSTREAM", tmp_path / "absent")
    assert confinement.dns_file() == plain and confinement.dns_problem() is None
    assert confinement.resolv_nameservers(plain) == ["9.9.9.9", "fe80::1"]
    # A local resolver with a fallback (dnsmasq, unbound) works: only the fallback is let out.
    plain.write_text("nameserver 127.0.0.1\nnameserver 192.168.1.1\n")
    assert confinement.dns_file() == plain
    spec = confinement.SandboxSpec("a", "/task", [], block_lan=True, state_dir=tmp_path / "sys")
    confinement.full_command(spec, "unit")  # builds the command, starts nothing
    rules = (tmp_path / "sys" / "egress.nft").read_text()
    assert "daddr 192.168.1.1 meta" in rules and "127.0.0.1 meta" not in rules


def test_resolv_conf_is_followed_to_where_it_leads_inside(tmp_path):
    root = tmp_path
    (root / "etc").mkdir()
    (root / "var").mkdir()
    (root / "var" / "run").symlink_to("../run")
    links = {
        "stub": "../run/systemd/resolve/stub-resolv.conf",
        "nm": "/var/run/NetworkManager/resolv.conf",
        "via-etc": "stub",
        "loop": "loop",
    }
    for name, target in links.items():
        (root / "etc" / name).symlink_to(target)
    (root / "etc" / "plain").write_text("nameserver 9.9.9.9\n")
    leads = {
        name: confinement._leads_to(f"/etc/{name}", str(root)) for name in links if name != "loop"
    }
    assert leads == {
        "stub": "/run/systemd/resolve/stub-resolv.conf",
        "nm": "/run/NetworkManager/resolv.conf",
        "via-etc": "/run/systemd/resolve/stub-resolv.conf",
    }
    assert confinement._leads_to("/etc/plain", str(root)) == "/etc/plain"
    with pytest.raises(confinement.SandboxError, match="too many levels"):
        confinement._leads_to("/etc/loop", str(root))


# --- limits and cleanup -------------------------------------------------------------


async def test_memory_limit(run_cfg):
    spec = sandbox.agent_spec(run_cfg, "agent-001")
    spec.memory_gb = 1
    box = sandbox.Sandbox(spec)
    await box.start()
    try:
        # The marker is built at run time: when the kernel kills python, bash prints the
        # command line, which must not contain it.
        res = await box.run(
            "python3 -c \"x = bytearray(1600 * 1024 * 1024); print('allo' + 'cated')\"", 60
        )
        assert "allocated" not in res.output
    finally:
        await box.close()


async def test_task_limit(run_cfg):
    spec = sandbox.agent_spec(run_cfg, "agent-001")
    spec.tasks = 64
    box = sandbox.Sandbox(spec)
    await box.start()
    try:
        code = (
            "import os, time\n"
            "n = 0\n"
            "try:\n"
            "    for _ in range(500):\n"
            "        if os.fork() == 0:\n"
            "            time.sleep(20); os._exit(0)\n"
            "        n += 1\n"
            "except OSError: pass\n"
            "print(n)\n"
        )
        res = await box.run(f"python3 -c {shlex.quote(code)}", 60)
        assert int(res.output.strip().splitlines()[-1]) < 100
    finally:
        await box.close()


async def test_timeout_kills_everything(run_cfg):
    box = sandbox.Sandbox(sandbox.agent_spec(run_cfg, "agent-001"))
    await box.start()
    await box.run("(sleep 300 &) ; sleep 300 &", 10)
    res = await box.run("sleep 60", 2)
    assert res.timed_out and not box.alive
    state = subprocess.run(
        ["systemctl", "--user", "is-active", f"{box.unit}.scope"], capture_output=True, text=True
    ).stdout.strip()
    assert state != "active"


async def test_exit_kills_sandbox(sb):
    res = await sb.run("exit 3", 10)
    assert res.sandbox_died


# --- helpers ---------------------------------------------------------------------------


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _internet() -> bool:
    try:
        with socket.create_connection(("1.1.1.1", 443), timeout=3):
            return True
    except OSError:
        return False
