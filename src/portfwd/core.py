"""Forward definitions, persistence, and the ssh processes behind them.

Each forward runs as its own `ssh -N` process in a new session, so it keeps
running after the TUI or CLI exits. Its pid is saved in the state dir; on the
next start we check /proc to make sure that pid is still the same tunnel.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import socket
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from glob import glob
from pathlib import Path


class ForwardError(Exception):
    """A problem worth showing to the user as-is."""


def _xdg(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default) / "portfwd"


def default_config_path() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "forwards.json"


def default_state_dir() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state")


@dataclass
class Forward:
    """One tunnel.

    Local (-L): localhost:local_port here reaches target_host:remote_port as seen from `host`.
    Reverse (-R): `host`:remote_port reaches target_host:local_port as seen from this machine.
    """

    host: str
    local_port: int
    remote_port: int
    target_host: str = "localhost"
    reverse: bool = False
    name: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    @classmethod
    def from_dict(cls, data: dict) -> Forward:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    @property
    def flag(self) -> str:
        return "-R" if self.reverse else "-L"

    @property
    def spec(self) -> str:
        if self.reverse:
            return f"{self.remote_port}:{self.target_host}:{self.local_port}"
        return f"{self.local_port}:{self.target_host}:{self.remote_port}"

    @property
    def listen(self) -> str:
        """Where the forwarded port opens."""
        if self.reverse:
            return f"{self.host}:{self.remote_port}"
        return f"localhost:{self.local_port}"

    @property
    def target(self) -> str:
        """Where connections end up."""
        if self.reverse:
            return f"{self.target_host}:{self.local_port} (this machine)"
        return f"{self.target_host}:{self.remote_port} (from {self.host})"

    @property
    def label(self) -> str:
        return self.name or f"{self.host} {self.flag} {self.spec}"


@dataclass
class Status:
    state: str  # "up", "starting", "stopped" or "exited"
    detail: str = ""
    pid: int | None = None


def parse_ports(text: str) -> list[tuple[int, int]]:
    """Parse '8888, 8889 8080:80' into [(local, remote), ...]."""
    pairs = []
    for chunk in re.split(r"[,\s]+", text.strip()):
        if not chunk:
            continue
        m = re.fullmatch(r"(\d+)(?::(\d+))?", chunk)
        if not m:
            raise ForwardError(f"can't read port {chunk!r}: use 8888 or local:remote like 8080:80")
        local, remote = int(m[1]), int(m[2] or m[1])
        for port in (local, remote):
            if not 1 <= port <= 65535:
                raise ForwardError(f"port {port} is out of range (1-65535)")
        pairs.append((local, remote))
    if not pairs:
        raise ForwardError("enter at least one port")
    return pairs


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """True if something is listening on host:port. Opens no connections."""
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except PermissionError:
            return False  # privileged port: can't tell, let ssh report it
        except OSError:
            return True
    return False


def ssh_hosts(path: Path | None = None) -> list[str]:
    """Concrete Host aliases in ~/.ssh/config, following Include."""
    ssh_dir = Path.home() / ".ssh"
    hosts: list[str] = []

    def walk(p: Path, depth: int) -> None:
        if depth > 8:
            return
        try:
            lines = p.read_text().splitlines()
        except OSError:
            return
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = re.split(r"[\s=]+", line, maxsplit=1)
            if len(parts) < 2:
                continue
            key, rest = parts[0].lower(), parts[1]
            if key == "host":
                for tok in rest.split():
                    if not any(c in tok for c in "*?!") and tok not in hosts:
                        hosts.append(tok)
            elif key == "include":
                for pattern in rest.split():
                    pattern = os.path.expanduser(pattern)
                    if not os.path.isabs(pattern):
                        pattern = str(ssh_dir / pattern)
                    for inc in sorted(glob(pattern)):
                        walk(Path(inc), depth + 1)

    walk(path or ssh_dir / "config", 0)
    return hosts


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def _pid_runs(pid: int, f: Forward) -> bool:
    """Is pid alive and still the ssh process for this forward?"""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    proc = Path(f"/proc/{pid}")
    try:
        stat = (proc / "stat").read_text()
        raw = (proc / "cmdline").read_bytes()
    except FileNotFoundError:
        # No /proc (e.g. macOS): trust the pid. Otherwise it just exited.
        return not Path("/proc/self").exists()
    if stat.rsplit(")", 1)[-1].split()[0] == "Z":
        return False
    args = [a.decode(errors="replace") for a in raw.split(b"\0") if a]
    return f.spec in args and f.host in args


def _signal(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)  # each tunnel leads its own session
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass


def _trim_log(path: Path, max_bytes: int = 256_000, keep: int = 64_000) -> None:
    try:
        if path.stat().st_size > max_bytes:
            with open(path, "rb") as fh:
                fh.seek(-keep, os.SEEK_END)
                tail = fh.read()
            path.write_bytes(tail.split(b"\n", 1)[-1])
    except FileNotFoundError:
        pass


class Manager:
    def __init__(
        self,
        config_path: Path | None = None,
        state_dir: Path | None = None,
        ssh: str = "ssh",
    ) -> None:
        self.config_path = Path(config_path or default_config_path())
        self.state_dir = Path(state_dir or default_state_dir())
        self.ssh = ssh
        self._children: dict[str, subprocess.Popen] = {}
        self.forwards: list[Forward] = []
        self.pids: dict[str, int] = {}
        self.reload()

    # persistence -------------------------------------------------------

    @property
    def pids_path(self) -> Path:
        return self.state_dir / "pids.json"

    def log_path(self, fid: str) -> Path:
        return self.state_dir / "logs" / f"{fid}.log"

    def reload(self) -> None:
        """Re-read both files, so the TUI sees changes made by the CLI."""
        try:
            data = json.loads(self.config_path.read_text())
            self.forwards = [Forward.from_dict(d) for d in data.get("forwards", [])]
        except FileNotFoundError:
            self.forwards = []
        except json.JSONDecodeError as e:
            raise ForwardError(f"{self.config_path} is not valid JSON: {e}") from e
        try:
            self.pids = {k: int(v) for k, v in json.loads(self.pids_path.read_text()).items()}
        except (FileNotFoundError, json.JSONDecodeError):
            self.pids = {}

    def _save(self) -> None:
        _write_json(self.config_path, {"forwards": [asdict(f) for f in self.forwards]})

    def _save_pids(self) -> None:
        _write_json(self.pids_path, self.pids)

    # definitions -------------------------------------------------------

    def get(self, fid: str) -> Forward:
        for f in self.forwards:
            if f.id == fid:
                return f
        raise ForwardError(f"no forward with id {fid}")

    def find(self, key: str) -> list[Forward]:
        """Match by id, name, host or port."""
        return [
            f
            for f in self.forwards
            if key in (f.id, f.name, f.host, str(f.local_port), str(f.remote_port))
        ]

    def _conflict(self, f: Forward) -> str | None:
        for o in self.forwards:
            if o.id == f.id or o.reverse != f.reverse:
                continue
            if not f.reverse and o.local_port == f.local_port:
                return f"local port {f.local_port} is already used by {o.label}"
            if f.reverse and o.host == f.host and o.remote_port == f.remote_port:
                return f"{f.host}:{f.remote_port} is already used by {o.label}"
        return None

    def add(self, f: Forward) -> Forward:
        if err := self._conflict(f):
            raise ForwardError(err)
        self.forwards.append(f)
        self._save()
        return f

    def update(self, f: Forward) -> None:
        """Replace the forward with the same id, restarting it if it was running."""
        old = self.get(f.id)
        if err := self._conflict(f):
            raise ForwardError(err)
        was_running = self.is_running(f.id)
        if was_running and (old.spec, old.host, old.reverse) != (f.spec, f.host, f.reverse):
            self.stop(f.id)
        else:
            was_running = False
        self.forwards[self.forwards.index(old)] = f
        self._save()
        if was_running:
            self.start(f.id)

    def remove(self, fid: str) -> None:
        self.stop(fid)
        self.forwards.remove(self.get(fid))
        self._save()
        self.log_path(fid).unlink(missing_ok=True)

    # processes ---------------------------------------------------------

    def argv(self, f: Forward) -> list[str]:
        return [
            self.ssh, "-N", "-T",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "BatchMode=yes",  # never hang on a password prompt
            f.flag, f.spec, f.host,
        ]  # fmt: skip

    def is_running(self, fid: str) -> bool:
        pid = self.pids.get(fid)
        if pid is None:
            return False
        child = self._children.get(fid)
        if child is not None and child.pid == pid:
            return child.poll() is None
        return _pid_runs(pid, self.get(fid))

    def status(self, fid: str) -> Status:
        f = self.get(fid)
        pid = self.pids.get(fid)
        if pid is None:
            return Status("stopped")
        if self.is_running(fid):
            if f.reverse or port_in_use(f.local_port):
                return Status("up", pid=pid)
            return Status("starting", pid=pid)
        return Status("exited", self.last_error(fid))

    def log_tail(self, fid: str, lines: int = 8) -> list[str]:
        try:
            text = self.log_path(fid).read_text(errors="replace")
        except FileNotFoundError:
            return []
        return text.splitlines()[-lines:]

    def last_error(self, fid: str) -> str:
        for line in reversed(self.log_tail(fid, 20)):
            if line.strip() and not line.startswith("--- "):
                return line.strip()
        return "ssh exited"

    def start(self, fid: str) -> None:
        f = self.get(fid)
        if self.is_running(fid):
            return
        if not f.reverse and port_in_use(f.local_port):
            raise ForwardError(f"local port {f.local_port} is already in use")
        argv = self.argv(f)
        log = self.log_path(fid)
        log.parent.mkdir(parents=True, exist_ok=True)
        _trim_log(log)
        with open(log, "ab") as fh:
            fh.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {shlex.join(argv)}\n".encode())
            fh.flush()
            try:
                child = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=fh,
                    start_new_session=True,
                )
            except FileNotFoundError as e:
                raise ForwardError(f"{self.ssh} not found") from e
        self._children[fid] = child
        self.pids[fid] = child.pid
        self._save_pids()

    def stop(self, fid: str) -> None:
        running = self.is_running(fid)
        pid = self.pids.pop(fid, None)
        child = self._children.pop(fid, None)
        self._save_pids()
        if pid is None or not running:
            return
        _signal(pid, signal.SIGTERM)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if child is not None:
                if child.poll() is not None:
                    return
            else:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    return
            time.sleep(0.05)
        _signal(pid, signal.SIGKILL)
        if child is not None:
            child.wait(timeout=1)

    def start_all(self) -> list[str]:
        """Start every forward; return error messages for the ones that failed."""
        errors = []
        for f in self.forwards:
            try:
                self.start(f.id)
            except ForwardError as e:
                errors.append(f"{f.label}: {e}")
        return errors

    def stop_all(self) -> None:
        for f in self.forwards:
            self.stop(f.id)
