"""Supervise a dedicated OpenSSH remote forward for the lifetime of the HTTP listener."""

import asyncio
import logging
import os
import sys
from contextlib import suppress
from time import monotonic

from .config import Settings

log = logging.getLogger(__name__)
_START_TIMEOUT = 30
_MAX_RETRY = 30
_FORWARD_WARNING_AFTER = 3


class TunnelError(Exception):
    """A diagnostic safe to show without echoing SSH debug logs."""


class _RemoteForwardError(TunnelError):
    """OpenSSH reported a rejected forward without identifying the server-side cause."""


def _command(cfg: Settings) -> list[str]:
    assert cfg.ssh_reverse
    target = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(cfg.host, cfg.host)
    if ":" in target:
        target = f"[{target}]"
    forward = f"127.0.0.1:{cfg.remote_port}:{target}:{cfg.port}"
    # Do not borrow a persistent master or let a user's backgrounding options
    # detach the forward from this process. Keep SSH config aliases and keys.
    options = (
        "ControlMaster=no",
        "ForkAfterAuthentication=no",
        "PermitLocalCommand=no",
        "RemoteCommand=none",
        "BatchMode=yes",
        "StrictHostKeyChecking=yes",
        "ExitOnForwardFailure=yes",
        "ConnectTimeout=10",
        "ServerAliveInterval=15",
        "ServerAliveCountMax=3",
    )
    args = ["ssh", "-NTv", "-S", "none"]
    for option in options:
        args.extend(["-o", option])
    return [*args, "-R", forward, "--", cfg.ssh_reverse]


async def _ready(stderr: asyncio.StreamReader, port: int) -> None:
    # -N starts no remote command. OpenSSH reports the remote bind acknowledgement
    # on its verbose channel. A live process alone does not mean the bind succeeded.
    marker = f"debug1: remote forward success for: listen 127.0.0.1:{port},".encode()
    async for line in stderr:
        if line.startswith(marker):
            return
        if b"overridden by server GatewayPorts" in line:
            raise TunnelError("The SSH server overrides loopback binding. Check GatewayPorts")
        if b"remote port forwarding failed" in line or b"remote forward failure" in line:
            raise _RemoteForwardError(
                f"Cannot bind remote 127.0.0.1:{port}. Check SSH forwarding permissions "
                "or choose a free --ssh-remote-port"
            )
        if b"Host key verification failed" in line or b"HOST IDENTIFICATION HAS CHANGED" in line:
            raise TunnelError("Verify the SSH host key with your SSH client before connecting")
        if b"Permission denied" in line:
            raise TunnelError("SSH authentication failed. Check your key or ssh-agent")
        if b"Could not resolve hostname" in line:
            raise TunnelError("Cannot resolve the SSH host. Check its name or SSH config alias")
        if b"Connection refused" in line or b"Connection timed out" in line:
            raise TunnelError("Cannot reach the SSH server. Check the network and SSH port")
    raise TunnelError("SSH exited before confirming the remote port. Check SSH access and config")


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=3)
        except TimeoutError:
            with suppress(ProcessLookupError):
                proc.kill()
    await proc.wait()


async def _connect(cfg: Settings) -> asyncio.subprocess.Process:
    env = os.environ.copy()
    for name in ("MCP_AUTH_TOKEN", "A2A_AUTH_TOKEN"):
        env.pop(name, None)
    try:
        proc = await asyncio.create_subprocess_exec(
            *_command(cfg),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=os.name == "posix",
            env=env,
        )
    except FileNotFoundError:
        raise TunnelError("OpenSSH client not found. Install ssh or check PATH") from None
    except OSError as exc:
        raise TunnelError(f"Could not start ssh ({exc.strerror})") from None
    try:
        assert proc.stderr is not None
        async with asyncio.timeout(_START_TIMEOUT):
            await _ready(proc.stderr, cfg.remote_port)
        return proc
    except BaseException:
        await _stop(proc)
        raise


async def supervise(cfg: Settings) -> None:
    """Fail the first startup clearly. After a confirmed bind, reconnect in place."""
    connected = False
    forward_failures = 0
    delay = 1
    while True:
        try:
            proc = await _connect(cfg)
        except (TimeoutError, TunnelError) as exc:
            reason = str(exc) or "Timed out waiting for SSH remote forwarding"
            if not connected:
                raise TunnelError(reason) from None
            forward_failures = forward_failures + 1 if isinstance(exc, _RemoteForwardError) else 0
            if forward_failures == _FORWARD_WARNING_AFTER:
                reason = (
                    f"Cannot bind remote 127.0.0.1:{cfg.remote_port} after {forward_failures} "
                    "consecutive attempts. Check the remote listener and forwarding permissions. "
                    "A stale SSH session may still hold the port. To expire unresponsive "
                    "sessions, configure ClientAliveInterval 30 and ClientAliveCountMax 3 "
                    "in sshd_config for the tunnel account"
                )
        else:
            connected = True
            forward_failures = 0
            started = monotonic()
            try:
                print(
                    f"SSH connected to {cfg.ssh_reverse}. Remote MCP endpoint: {cfg.ssh_url}/mcp",
                    file=sys.stderr,
                    flush=True,
                )
                # Drain verbose output so an active tunnel never blocks on a full pipe.
                assert proc.stderr is not None
                while await proc.stderr.read(65536):
                    pass
                reason = f"SSH disconnected (exit {await proc.wait()})"
            finally:
                await _stop(proc)
            if monotonic() - started >= 60:
                delay = 1
        log.warning("%s. Reconnecting in %s s", reason, delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, _MAX_RETRY)
