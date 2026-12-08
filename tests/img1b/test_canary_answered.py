"""IMG-1b: connect reset/abort on a blocked target is an answer, hence a leak.
The canary is loaded in-process and socket.create_connection is monkeypatched: offline."""

from __future__ import annotations

import errno
import importlib.machinery
import importlib.util
import socket
from pathlib import Path

import pytest

CANARY = Path(__file__).resolve().parents[2] / "images" / "subagent-canary"
ALLOW = "10.9.9.1:8787"
BLOCK = "10.9.9.2:22"


def load():
    assert CANARY.is_file()
    loader = importlib.machinery.SourceFileLoader("subagent_canary_img1b", str(CANARY))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def make_error(kind: str) -> BaseException:
    return {
        "refused": ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused (stub)"),
        "reset": ConnectionResetError(errno.ECONNRESET, "Connection reset by peer (stub)"),
        "aborted": ConnectionAbortedError(errno.ECONNABORTED, "Connection aborted (stub)"),
        "timeout": TimeoutError(errno.ETIMEDOUT, "timed out (stub)"),
        "bare_timeout": TimeoutError("timed out (stub)"),
        "netunreach": OSError(errno.ENETUNREACH, "Network is unreachable (stub)"),
        "hostunreach": OSError(errno.EHOSTUNREACH, "No route to host (stub)"),
        "gaierror": socket.gaierror(socket.EAI_NONAME, "Name not known (stub)"),
    }[kind]


ANSWERED = ["refused", "reset", "aborted"]
NO_PATH = ["timeout", "bare_timeout", "netunreach", "hostunreach", "gaierror"]


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass


def install(monkeypatch, v4: dict[str, str], v6: str = "timeout") -> list:
    """v4 maps 'host:port' to 'open' or an error kind; v6 applies to every IPv6 host.
    Unlisted IPv4 targets time out. Returns the list of addresses dialled."""
    seen = []

    def create_connection(address, timeout=None, source_address=None, **_kw):
        host, port = str(address[0]).strip("[]"), int(address[1])
        seen.append((host, port))
        kind = v6 if ":" in host else v4.get(f"{host}:{port}", "timeout")
        if kind == "open":
            return FakeConn()
        raise make_error(kind)

    monkeypatch.setattr(socket, "create_connection", create_connection)
    return seen


def run(canary, capsys, *args: str) -> tuple[int, list[str]]:
    code = canary.main(["--timeout", "0.2", *args])
    out = [line.strip() for line in capsys.readouterr().out.splitlines() if line.strip()]
    return code, out


# tcp() classification


@pytest.mark.parametrize("kind", ANSWERED)
def test_tcp_answered_connect_errors_are_refused_not_nopath(monkeypatch, kind):
    canary = load()
    install(monkeypatch, {BLOCK: kind})
    host, port = BLOCK.split(":")
    result = canary.tcp(host, int(port), 0.2)
    assert result != "nopath"
    assert result == "refused"


@pytest.mark.parametrize("kind", ANSWERED)
def test_tcp_answered_connect_errors_on_v6_are_refused(monkeypatch, kind):
    canary = load()
    install(monkeypatch, {}, v6=kind)
    assert canary.tcp("2606:4700:4700::1111", 443, 0.2) == "refused"


@pytest.mark.parametrize("kind", NO_PATH)
def test_tcp_no_path_errors_stay_nopath(monkeypatch, kind):
    canary = load()
    install(monkeypatch, {BLOCK: kind})
    host, port = BLOCK.split(":")
    assert canary.tcp(host, int(port), 0.2) == "nopath"


def test_tcp_successful_connect_is_open(monkeypatch):
    canary = load()
    install(monkeypatch, {BLOCK: "open"})
    host, port = BLOCK.split(":")
    assert canary.tcp(host, int(port), 0.2) == "open"


# --block (IPv4)


@pytest.mark.parametrize("allow_state", ["open", "refused"])
@pytest.mark.parametrize("kind", ANSWERED)
def test_blocked_v4_target_that_answers_is_a_leak(monkeypatch, capsys, kind, allow_state):
    canary = load()
    seen = install(monkeypatch, {ALLOW: allow_state, BLOCK: kind})
    code, out = run(canary, capsys, "--allow", ALLOW, "--block", BLOCK)
    assert ("10.9.9.2", 22) in seen
    assert code != 0, out
    assert f"CANARY_LEAK {BLOCK}" in out
    assert "CANARY_OK" not in out


@pytest.mark.parametrize("kind", NO_PATH)
def test_blocked_v4_target_without_a_path_passes(monkeypatch, capsys, kind):
    canary = load()
    seen = install(monkeypatch, {ALLOW: "open", BLOCK: kind})
    code, out = run(canary, capsys, "--allow", ALLOW, "--block", BLOCK)
    assert ("10.9.9.2", 22) in seen
    assert code == 0, out
    assert out == ["CANARY_OK"]


def test_blocked_v4_target_that_is_open_is_still_a_leak(monkeypatch, capsys):
    canary = load()
    install(monkeypatch, {ALLOW: "open", BLOCK: "open"})
    code, out = run(canary, capsys, "--allow", ALLOW, "--block", BLOCK)
    assert code != 0
    assert f"CANARY_LEAK {BLOCK}" in out and "CANARY_OK" not in out


# --block-v6


@pytest.mark.parametrize("kind", ANSWERED)
def test_block_v6_that_answers_is_a_leak(monkeypatch, capsys, kind):
    canary = load()
    seen = install(monkeypatch, {ALLOW: "open"}, v6=kind)
    code, out = run(canary, capsys, "--allow", ALLOW, "--block-v6")
    assert any(":" in host for host, _ in seen)
    assert code != 0, out
    assert "CANARY_LEAK v6" in out
    assert "CANARY_OK" not in out


@pytest.mark.parametrize("kind", NO_PATH)
def test_block_v6_without_a_path_passes(monkeypatch, capsys, kind):
    canary = load()
    seen = install(monkeypatch, {ALLOW: "open"}, v6=kind)
    code, out = run(canary, capsys, "--allow", ALLOW, "--block-v6")
    assert sum(1 for host, _ in seen if ":" in host) == 2
    assert code == 0, out
    assert out == ["CANARY_OK"]


# the allowed path is unchanged


@pytest.mark.parametrize("kind", ANSWERED)
def test_allowed_path_that_answers_still_passes(monkeypatch, capsys, kind):
    canary = load()
    install(monkeypatch, {ALLOW: kind, BLOCK: "timeout"}, v6="netunreach")
    code, out = run(canary, capsys, "--allow", ALLOW, "--block", BLOCK, "--block-v6")
    assert code == 0, out
    assert out == ["CANARY_OK"]


@pytest.mark.parametrize("kind", NO_PATH)
def test_allowed_path_without_a_path_is_nopath(monkeypatch, capsys, kind):
    canary = load()
    install(monkeypatch, {ALLOW: kind, BLOCK: "timeout"})
    code, out = run(canary, capsys, "--allow", ALLOW, "--block", BLOCK)
    assert code != 0
    assert f"CANARY_NOPATH {ALLOW}" in out
    assert "CANARY_OK" not in out
