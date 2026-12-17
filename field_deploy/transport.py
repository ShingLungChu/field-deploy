from __future__ import annotations

import base64
import hashlib
import hmac
import json
import shlex
import socket
import stat
import time
from pathlib import Path, PurePosixPath

import paramiko

from .models import Server


class RemoteExecutionError(RuntimeError):
    def __init__(self, message, technical_detail="", error_type=""):
        super().__init__(message)
        self.technical_detail = technical_detail
        self.error_type = error_type


def fingerprint(key):
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def probe_host(host: str, port: int):
    """Read key without sending any password. Caller must verify out-of-band."""
    with socket.create_connection((host, port), timeout=10) as sock:
        transport = paramiko.Transport(sock)
        try:
            transport.start_client(timeout=10)
            key = transport.get_remote_server_key()
            return dict(host=host, port=port, algorithm=key.get_name(), fingerprint=fingerprint(key))
        finally:
            transport.close()


class SSH:
    def __init__(self, server: Server, allow_first_use=False):
        if (not server.host_key and not allow_first_use) or not server.username or not server.password:
            raise ValueError("请先配置登录用户、密码和已核对的 SSH 主机指纹")
        self.server = server
        self.client = paramiko.SSHClient()
        expected = server.host_key

        owner = self
        self.observed_key = ""

        class Pinned(paramiko.MissingHostKeyPolicy):
            def missing_host_key(self, client, hostname, key):
                observed = fingerprint(key)
                if expected and not hmac.compare_digest(observed, expected):
                    raise ValueError("SSH 主机指纹不一致，已拒绝连接")
                owner.observed_key = observed

        self.client.set_missing_host_key_policy(Pinned())

    def __enter__(self):
        try:
            self.client.connect(self.server.host, port=self.server.port, username=self.server.username, password=self.server.password, timeout=15, auth_timeout=15, banner_timeout=15, allow_agent=False, look_for_keys=False)
            self.client.get_transport().set_keepalive(15)
            self.sftp = self.client.open_sftp()
            self.sftp.get_channel().settimeout(60)
            return self
        except Exception:
            self.client.close()
            raise

    def __exit__(self, *args):
        self.client.close()

    def mkdir(self, path):
        current = PurePosixPath("/")
        for part in PurePosixPath(path).parts[1:]:
            current /= part
            value = str(current)
            try:
                item = self.sftp.lstat(value)
                if not stat.S_ISDIR(item.st_mode):
                    raise ValueError("远端路径不是普通目录：" + value)
            except FileNotFoundError:
                self.sftp.mkdir(value, mode=0o700)

    def upload(self, local: Path, remote: str):
        self.sftp.put(str(local), remote, confirm=True)
        self.sftp.chmod(remote, 0o600)

    def download(self, remote: str, local: Path):
        self.sftp.get(remote, str(local))

    def run_worker(self, worker: str, action: str, spec: dict, callback):
        command = "python3 -u " + shlex.quote(worker) + " " + shlex.quote(action)
        stdin, stdout, stderr = self.client.exec_command(command, timeout=30)
        stdin.write(json.dumps(spec, ensure_ascii=False).encode("utf-8"))
        stdin.flush()
        stdin.channel.shutdown_write()
        channel = stdout.channel
        # Keep both streams drained, avoiding pipe deadlocks for long operations.
        deadline = time.monotonic() + 6 * 3600
        buffer, errors, result, failed, error_type = b"", b"", None, None, ""
        while True:
            if time.monotonic() > deadline:
                channel.close()
                raise TimeoutError("远端任务超过 6 小时，请检查远端日志和锁")
            if channel.recv_ready():
                buffer += channel.recv(65536)
                if len(buffer) > 2 * 1024 * 1024:
                    raise ValueError("远端响应超限")
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    callback(event)
                    if event.get("failed"):
                        failed = event["message"]
                        error_type = event.get("error_type", "")
                    if event["stage"] == "complete":
                        result = event.get("result", {})
            if channel.recv_stderr_ready():
                errors = (errors + channel.recv_stderr(65536))[-16000:]
            if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                break
            time.sleep(0.05)
        code = channel.recv_exit_status()
        if code or failed or result is None:
            # stderr may contain arbitrary application data, keep it out of audit/API.
            raise RemoteExecutionError(failed or f"远端执行失败（退出码 {code}），请确认 Linux Python3 可用并检查任务临时目录", errors.decode("utf-8", errors="replace"), error_type)
        return result


def test_connection(server: Server):
    """TOFU is permitted only for this explicit authenticated connection test."""
    with SSH(server, allow_first_use=True) as remote:
        return {"fingerprint": remote.observed_key, "authenticated": True, "sftp": True,
                "message": "登录与 SFTP 测试通过；指纹已比对" if server.host_key else "登录与 SFTP 测试通过；首次指纹已获取，请保存"}


class LocalTransport:
    """Same worker protocol on the target Linux host, without SSH or passwords."""
    def __init__(self, server):
        import sys
        if sys.platform not in {"linux", "darwin"}:
            raise ValueError("本机执行支持 Linux 和 macOS；Windows 请使用 SSH 或导出离线包")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def mkdir(self, path):
        from .remote_agent import assert_no_symlink
        assert_no_symlink(Path(path))
        Path(path).mkdir(parents=True, exist_ok=True, mode=0o700)

    def upload(self, local, remote):
        import shutil
        from .remote_agent import assert_no_symlink
        assert_no_symlink(Path(remote))
        with Path(local).open("rb") as source, Path(remote).open("xb") as dest:
            shutil.copyfileobj(source, dest)

    def download(self, remote, local):
        self.upload(remote, local)

    def run_worker(self, worker, action, spec, callback):
        import subprocess
        import sys
        import tempfile
        # stderr goes to a file to avoid deadlocks; stdout keeps stage updates live.
        with tempfile.TemporaryFile() as errors:
            interpreter = "python3" if getattr(sys, "frozen", False) else sys.executable
            process = subprocess.Popen([interpreter, "-u", worker, action], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=errors)
            try:
                process.stdin.write(json.dumps(spec, ensure_ascii=False).encode("utf-8"))
                process.stdin.close()
                result, failure, error_type = None, None, ""
                for line in process.stdout:
                    event = json.loads(line)
                    callback(event)
                    if event.get("failed"):
                        failure = event["message"]
                        error_type = event.get("error_type", "")
                    if event["stage"] == "complete":
                        result = event.get("result", {})
                code = process.wait()
                if code or failure or result is None:
                    errors.seek(max(0, errors.tell() - 16000))
                    raise RemoteExecutionError(failure or f"本机执行失败（退出码 {code}）", errors.read().decode("utf-8", errors="replace"), error_type)
                return result
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait()
