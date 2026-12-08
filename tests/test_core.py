import socket

import pytest
from conftest import wait_for

from portfwd.__main__ import main
from portfwd.core import Forward, ForwardError, Manager, parse_ports, port_in_use, ssh_hosts


def test_parse_ports():
    assert parse_ports("8888, 8889 8240") == [(8888, 8888), (8889, 8889), (8240, 8240)]
    assert parse_ports("8080:80") == [(8080, 80)]
    for bad in ["", "abc", "70000", "80:"]:
        with pytest.raises(ForwardError):
            parse_ports(bad)


def test_ssh_hosts_follows_include_and_skips_patterns(tmp_path):
    (tmp_path / "extra").write_text("Host compute4\n  HostName x\n")
    cfg = tmp_path / "config"
    cfg.write_text(
        f"Include {tmp_path}/extra\n"
        "Host compute1 c1\n  HostName a\n"
        "Host *.grid !bad\n  User me\n"
        "# Host commented\n"
        "Host=compute2\n"
    )
    assert ssh_hosts(cfg) == ["compute4", "compute1", "c1", "compute2"]


def test_argv():
    m = Manager.__new__(Manager)
    m.ssh = "ssh"
    assert m.argv(Forward("compute1", 8080, 80))[-3:] == ["-L", "8080:localhost:80", "compute1"]
    assert m.argv(Forward("compute1", 3000, 9000, reverse=True))[-3:] == ["-R", "9000:localhost:3000", "compute1"]


def test_definitions_persist_and_conflict(make_manager):
    m = make_manager()
    f = m.add(Forward("compute1", 8888, 8888, name="jupyter"))
    with pytest.raises(ForwardError, match="already used"):
        m.add(Forward("compute2", 8888, 9999))
    m.add(Forward("compute2", 8888, 8888, reverse=True))  # -R doesn't use the local port

    again = make_manager()
    assert [x.name for x in again.forwards] == ["jupyter", ""]
    assert again.find("jupyter")[0].id == f.id

    f.local_port = 9000
    again.update(f)
    assert make_manager().get(f.id).local_port == 9000

    again.remove(f.id)
    assert len(make_manager().forwards) == 1


def test_start_stop_and_adopt_after_restart(make_manager, fake_ssh, free_port):
    port = free_port()
    m = make_manager(fake_ssh)
    f = m.add(Forward("compute1", port, 8888))
    assert m.status(f.id).state == "stopped"

    m.start(f.id)
    assert wait_for(lambda: m.status(f.id).state == "up")
    pid = m.status(f.id).pid

    # A fresh manager (like reopening the TUI) recognises the running tunnel.
    later = make_manager(fake_ssh)
    assert later.status(f.id).state == "up"
    assert later.status(f.id).pid == pid

    later.stop(f.id)
    assert later.status(f.id).state == "stopped"
    assert wait_for(lambda: not port_in_use(port))


def test_stale_pid_is_not_trusted(make_manager, fake_ssh, free_port):
    m = make_manager(fake_ssh)
    f = m.add(Forward("compute1", free_port(), 8888))
    m.pids[f.id] = 1  # init: alive, but not our tunnel
    assert not m.is_running(f.id)


def test_refuses_busy_port(make_manager, fake_ssh):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        m = make_manager(fake_ssh)
        f = m.add(Forward("compute1", s.getsockname()[1], 80))
        with pytest.raises(ForwardError, match="already in use"):
            m.start(f.id)


def test_failed_ssh_shows_error(make_manager, failing_ssh, free_port):
    m = make_manager(failing_ssh)
    f = m.add(Forward("compute1", free_port(), 80))
    m.start(f.id)
    assert wait_for(lambda: m.status(f.id).state == "exited")
    assert "Permission denied" in m.status(f.id).detail


def test_cli(make_manager, fake_ssh, free_port, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg-cli"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state-cli"))
    p1, p2 = free_port(), free_port()
    assert main(["add", "compute1", f"{p1},{p2}"]) == 0
    assert main(["ls"]) == 0
    out = capsys.readouterr().out
    assert out.count("stopped") == 2
    assert main(["rm", str(p1)]) == 0
    assert main(["up", "nope"]) == 1
    assert len(Manager().forwards) == 1
