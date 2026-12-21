"""OpenSSH lifecycle at the CLI boundary and address selection on both sides."""

import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from a2a_mcp import tunnel
from a2a_mcp.cli import parse_args

SOURCE = ["--acp", sys.executable]


@pytest.mark.parametrize(
    "options",
    [
        ["--ssh-remote-port", "8011"],
        ["--ssh-reverse", "server", "--ssh-remote-port", "0"],
        ["--ssh-reverse", "server", "--ssh-remote-port", "65536"],
        ["--ssh-reverse=-oProxyCommand=oops"],
        ["--ssh-reverse", "user@-bad"],
        ["--ssh-reverse", "user@@host"],
        ["--ssh-reverse", "user@host:22"],
        ["--ssh-reverse", "ssh://user@host"],
        ["--ssh-reverse", "user@host foo"],
        ["--ssh-reverse", "user@::1%bad command"],
        ["--ssh-reverse", "bad;name"],
        ["--ssh-reverse", ""],
    ],
)
def test_invalid_forward(monkeypatch, options):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "secret")
    with pytest.raises(SystemExit) as exc:
        parse_args([*SOURCE, *options])
    assert exc.value.code == 2


def test_ssh_requires_auth(monkeypatch, capsys):
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        parse_args([*SOURCE, "--ssh-reverse", "server"])
    assert "MCP_AUTH_TOKEN" in capsys.readouterr().err
    assert not parse_args(SOURCE).ssh_hosts


@pytest.mark.parametrize(
    ("host", "target"),
    [("127.0.0.1", "127.0.0.1"), ("0.0.0.0", "127.0.0.1"), ("::1", "[::1]"), ("::", "[::1]")],
)
def test_default_mapping(host, target, monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "token")
    cfg = parse_args([*SOURCE, "--host", host, "--port", "8011", "--ssh-reverse", "agent-box"])
    cmd = tunnel._command(cfg)
    assert cmd[-4:] == ["-R", f"127.0.0.1:8011:{target}:8011", "--", "agent-box"]
    assert "ExitOnForwardFailure=yes" in cmd and "StrictHostKeyChecking=yes" in cmd
    assert "ServerAliveInterval=15" in cmd and "ServerAliveCountMax=3" in cmd
    assert "BatchMode=yes" in cmd and cfg.ssh_url == "http://127.0.0.1:8011"


def test_public_url_and_tunnel_select_only_known_endpoints(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "test-token")
    cfg = parse_args(
        [
            *SOURCE,
            "--ssh-reverse",
            "alice@::1",
            "--ssh-remote-port",
            "80",
            "--public-url",
            "https://gateway.example.org/prefix",
        ]
    )
    assert cfg.client_url("127.0.0.1") == cfg.ssh_url
    assert cfg.client_url("localhost:80") == cfg.ssh_url
    assert cfg.client_url("attacker.example.org:80") == "https://gateway.example.org/prefix"
    assert cfg.client_url("127.0.0.1:9000") == cfg.base_url


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (b"debug1: remote forward failure for: listen 127.0.0.1:18011", "18011"),
        (b"Host key verification failed.", "host key"),
        (b"Permission denied (publickey).", "authentication"),
        (
            b"debug1: Remote: Forwarding listen address overridden by server GatewayPorts",
            "GatewayPorts",
        ),
        (
            b"debug1: remote forward success for: listen 127.0.0.1:180110, connect 127.0.0.1:8011",
            "before confirming",
        ),
    ],
)
async def test_handshake_failure(reply, error):
    stream = asyncio.StreamReader()
    stream.feed_data(reply + b"\n")
    stream.feed_eof()
    with pytest.raises(tunnel.TunnelError, match=error):
        await tunnel._ready(stream, 18011)


async def test_repeated_forward_failures_during_reconnect(monkeypatch, caplog):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "test-token")
    cfg = parse_args([*SOURCE, "--ssh-reverse", "remote", "--ssh-remote-port", "18011"])
    bound = b"debug1: remote forward success for: listen 127.0.0.1:18011, connect 127.0.0.1:9000"
    failed = b"debug1: remote forward failure for: listen 127.0.0.1:18011, connect 127.0.0.1:9000"
    denied = b"Error: remote port forwarding failed for listen port 18011"
    # Both a network error and a successful reconnect reset the counter.
    interrupted = [bound, failed, failed, b"Connection timed out", failed, failed]
    first_run = [bound, failed, denied, failed, failed]
    second_run = [bound, denied, denied, denied]
    replies = interrupted + first_run + second_run
    delays = []
    hints = []

    async def start_ssh(*args, **kwargs):
        stderr = asyncio.StreamReader()
        stderr.feed_data(b"private SSH diagnostics\n" + replies[len(delays)] + b"\n")
        stderr.feed_eof()
        return Mock(stderr=stderr, returncode=255, wait=AsyncMock(return_value=255))

    async def retry(delay):
        delays.append(delay)
        if "ClientAliveInterval" in caplog.text:
            assert "127.0.0.1:18011" in caplog.text and "ClientAliveCountMax" in caplog.text
            hints.append(len(delays))
        assert "private SSH diagnostics" not in caplog.text
        caplog.clear()
        if len(delays) == len(replies):
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start_ssh)
    monkeypatch.setattr(asyncio, "sleep", retry)
    with pytest.raises(asyncio.CancelledError):
        await tunnel.supervise(cfg)
    assert delays == [1, 2, 4, 8, 16] + [30] * (len(replies) - 5)
    assert hints == [len(interrupted) + 4, len(replies)]


FAKE_SSH = """
import json,os,sys,time
assert not any(os.environ.get(k) for k in ("A2A_AUTH_TOKEN","MCP_AUTH_TOKEN"))
assert not sys.stdin.read()
spec=sys.argv[sys.argv.index("-R")+1]
assert sys.argv[-1]=="alice@remote"
listen,port,host,target=spec.split(":")
assert listen==host=="127.0.0.1"
print("private SSH diagnostics",file=sys.stderr,flush=True)
if os.getenv("DENY"):
    print("Error: remote port forwarding failed",file=sys.stderr)
    sys.exit(255)
with open("children","a") as log:
    print(json.dumps([os.getpid(),spec]),file=log)
print(f"debug1: remote forward success for: listen {listen}:{port}, connect {host}:{target}",file=sys.stderr,flush=True)
time.sleep(90)
"""


@pytest.mark.skipif(os.name != "posix", reason="POSIX executable and signals")
@pytest.mark.parametrize("deny", [True, False])
async def test_cli_forward_lifecycle(tmp_path, monkeypatch, unused_tcp_port, deny):
    ssh = tmp_path / "ssh"
    ssh.write_text("#!/usr/bin/env python3\n" + FAKE_SSH)
    ssh.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("MCP_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("A2A_AUTH_TOKEN", "upstream-token")
    if deny:
        monkeypatch.setenv("DENY", "1")
    else:
        monkeypatch.delenv("DENY", raising=False)
    cli = os.environ.get("BRIDGE_UNDER_TEST", str(Path(sys.executable).with_name("a2a-mcp")))
    port = unused_tcp_port
    proc = await asyncio.create_subprocess_exec(
        cli,
        *SOURCE,
        "--port",
        str(port),
        "--ssh-reverse",
        "alice@remote",
        "--ssh-remote-port",
        "18011",
        cwd=tmp_path,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        if deny:
            _, log = await asyncio.wait_for(proc.communicate(), timeout=12)
            assert proc.returncode != 0
            assert b"--ssh-remote-port" in log and b"Remote MCP endpoint" not in log
            assert b"ClientAliveInterval" not in log
            assert b"private SSH diagnostics" not in log
            return
        log = bytearray()
        async with asyncio.timeout(15):
            for i in range(2):
                async for line in proc.stderr:
                    log.extend(line)
                    if b"Remote MCP endpoint" in line:
                        assert b"http://127.0.0.1:18011/mcp" in line
                        break
                else:
                    pytest.fail(log.decode())
                child, spec = json.loads((tmp_path / "children").read_text().splitlines()[i])
                assert spec == f"127.0.0.1:18011:127.0.0.1:{port}"
                if i == 0:
                    os.kill(child, signal.SIGTERM)
        assert b"Reconnecting" in log and b"private SSH diagnostics" not in log
        proc.terminate()
        assert await asyncio.wait_for(proc.wait(), 8) == 0
        with pytest.raises(ProcessLookupError):
            os.kill(child, 0)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def test_missing_ssh(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("PATH", str(tmp_path))
    cfg = parse_args([*SOURCE, "--ssh-reverse", "remote"])
    with pytest.raises(tunnel.TunnelError, match="OpenSSH client not found"):
        await tunnel.supervise(cfg)


@pytest.mark.skipif(os.name != "posix", reason="POSIX executable and signals")
async def test_stop_during_handshake(tmp_path, monkeypatch):
    ssh = tmp_path / "ssh"
    ssh.write_text(
        "#!/usr/bin/env python3\nimport time,os\n"
        "from pathlib import Path\nPath('started').write_text(str(os.getpid()))\n"
        "time.sleep(90)\n"
    )
    ssh.chmod(0o700)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MCP_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    task = asyncio.create_task(tunnel.supervise(parse_args([*SOURCE, "--ssh-reverse", "remote"])))
    try:
        async with asyncio.timeout(6):
            while not (tmp_path / "started").exists():  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        child = int((tmp_path / "started").read_text())
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)
