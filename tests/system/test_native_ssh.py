"""Exercise the native OpenSSH client against an isolated loopback server."""

from __future__ import annotations

import asyncio
import os
import subprocess

import pytest

from aap_demo.exec import ssh

pytestmark = pytest.mark.skipif(
    os.environ.get("AAP_DEMO_TEST_NATIVE_SSH") != "1",
    reason="requires the native OpenSSH client and AsyncSSH",
)


@pytest.mark.parametrize("interactive", [False, True], ids=["command", "shell"])
def test_native_ssh_accepts_a_new_crc_host_key(tmp_path, monkeypatch, interactive):
    import asyncssh

    class LoopbackServer(asyncssh.SSHServer):
        def begin_auth(self, username):
            assert username == "core"
            return False

    def echo_request(process):
        # Report what OpenSSH sent without running a guest command or shell.
        process.stdout.write((process.command or "shell requested") + "\n")
        process.exit(17)

    config = tmp_path / "empty ssh config"
    config.touch()
    key = tmp_path / "unused client key"
    results = []
    windows_statuses = []

    def run_client(argv):
        result = subprocess.run(
            [argv[0], "-F", str(config), *argv[1:]],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
        results.append(result)
        return result

    async def connect():
        async with asyncssh.listen(
            "127.0.0.1",
            0,
            server_factory=LoopbackServer,
            server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")],
            process_factory=echo_request,
        ) as server:
            monkeypatch.setattr(ssh, "CRC_SSH_PORT", server.get_port())
            if interactive:
                await asyncio.to_thread(
                    ssh.interactive_shell,
                    key,
                    exec_func=lambda _file, argv: run_client(argv),
                    run_func=run_client,
                    exit_func=windows_statuses.append,
                )
            else:
                await asyncio.to_thread(
                    run_client, ssh.remote_argv(key, "systemctl", "restart", "microshift")
                )

    asyncio.run(connect())

    (result,) = results
    assert result.returncode == 17, result.stderr
    expected = "shell requested" if interactive else "sudo systemctl restart microshift"
    assert result.stdout.strip() == expected
    if os.name == "nt" and interactive:
        assert windows_statuses == [17]
