"""Reusable SSH/SFTP connection with an optional explicit jump host."""

from __future__ import annotations

import errno
import shlex
import stat
from pathlib import Path, PurePosixPath
from typing import Any

import paramiko

from .models import SSHHost, SSHSettings


class RemoteCommandError(RuntimeError):
    def __init__(self, command: str, status: int, stderr: str):
        self.command, self.status, self.stderr = command, status, stderr
        super().__init__(f"Remote command exited {status}: {stderr.strip()}")


class SSHTransport:
    def __init__(self, settings: SSHSettings):
        self.settings = settings
        self._client: paramiko.SSHClient | None = None
        self._jump: paramiko.SSHClient | None = None
        self._sftp: paramiko.SFTPClient | None = None

    def _connect(self, host: SSHHost, sock: Any = None) -> paramiko.SSHClient:
        client = paramiko.SSHClient()
        client.load_system_host_keys(self.settings.known_hosts)
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        try:
            client.connect(host.host, port=host.port, username=host.user,
                           key_filename=str(Path(host.identity_file).expanduser()) if host.identity_file else None,
                           sock=sock, timeout=self.settings.connect_timeout,
                           banner_timeout=self.settings.connect_timeout,
                           auth_timeout=self.settings.connect_timeout)
        except Exception:
            client.close()
            raise
        return client

    @property
    def client(self) -> paramiko.SSHClient:
        if self._client is None:
            try:
                sock = None
                if self.settings.jump:
                    self._jump = self._connect(self.settings.jump)
                    transport = self._jump.get_transport()
                    assert transport is not None
                    sock = transport.open_channel("direct-tcpip", (self.settings.host, self.settings.port),
                                                  ("127.0.0.1", 0), timeout=self.settings.connect_timeout)
                self._client = self._connect(self.settings, sock)
            except Exception:
                self.close()
                raise
        return self._client

    @property
    def sftp(self) -> paramiko.SFTPClient:
        if self._sftp is None:
            self._sftp = self.client.open_sftp()
        return self._sftp

    def command(self, args: list[str], timeout: float = 30.0, *, include_stderr: bool = False) -> str:
        command = shlex.join(args)
        stdin, stdout, stderr = self.client.exec_command(command, timeout=timeout)
        stdin.close()
        # These control commands emit small JSON replies. Native output goes to files.
        output, errors = stdout.read().decode("utf-8"), stderr.read().decode("utf-8")
        status = stdout.channel.recv_exit_status()
        stdout.close()
        stderr.close()
        if status:
            raise RemoteCommandError(command, status, errors or output)
        return output + errors if include_stderr else output

    def read_text(self, path: str) -> str:
        with self.sftp.open(path, "rb") as stream:
            return stream.read().decode("utf-8")

    def write_text(self, path: str, text: str) -> None:
        with self.sftp.open(path, "wb") as stream:
            stream.write(text.encode("utf-8"))

    def require_file(self, path: str) -> int:
        metadata = self.sftp.stat(path)
        if not stat.S_ISREG(metadata.st_mode) or not metadata.st_size:
            raise ValueError(f"Expected a nonempty remote file: {path}")
        return int(metadata.st_size)

    def mkdir_parents(self, path: str) -> None:
        current = PurePosixPath("/")
        for part in PurePosixPath(path).parts[1:]:
            current /= part
            try:
                info = self.sftp.stat(str(current))
            except OSError as exc:
                if exc.errno != errno.ENOENT:
                    raise
                self.sftp.mkdir(str(current), mode=0o700)
            else:
                if not stat.S_ISDIR(info.st_mode):
                    raise NotADirectoryError(str(current))

    def close(self) -> None:
        if self._sftp is not None:
            self._sftp.close()
            self._sftp = None
        for name in ("_client", "_jump"):
            client = getattr(self, name)
            if client is not None:
                client.close()
                setattr(self, name, None)

    def __enter__(self) -> SSHTransport:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
