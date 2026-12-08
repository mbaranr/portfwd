import socket
import sys
import time

import pytest

from portfwd.core import Manager

# Stands in for ssh: listens on the -L port like a real tunnel, then idles.
FAKE_OK = """\
import socket, sys, time
args = sys.argv[1:]
if "-L" in args:
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", int(args[args.index("-L") + 1].split(":")[0])))
    s.listen()
time.sleep(60)
"""

FAKE_FAIL = """\
import sys
print("Permission denied (publickey).", file=sys.stderr)
sys.exit(255)
"""


def _fake(dirpath, body):
    dirpath.mkdir()
    path = dirpath / "ssh"
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def fake_ssh(tmp_path):
    return _fake(tmp_path / "ok", FAKE_OK)


@pytest.fixture
def failing_ssh(tmp_path):
    return _fake(tmp_path / "fail", FAKE_FAIL)


@pytest.fixture
def make_manager(tmp_path):
    made = []

    def make(ssh="ssh"):
        m = Manager(tmp_path / "cfg" / "forwards.json", tmp_path / "state", ssh=ssh)
        made.append(m)
        return m

    yield make
    for m in made:
        m.reload()
        m.stop_all()


@pytest.fixture
def free_port():
    def get():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    return get


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False
