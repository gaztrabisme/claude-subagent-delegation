"""Offline tests for scripts/gpubox_preflight.py (ssh and curl mocked)."""
import importlib.util
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "gpubox_preflight.py"
spec = importlib.util.spec_from_file_location("gpubox_preflight", SCRIPT)
bp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bp)


def cp(code=0, out=""):
    return subprocess.CompletedProcess([], code, out, "")


def ws(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("")
    return tmp_path


def test_paths_ok_and_glob(tmp_path):
    w = ws(tmp_path)
    assert bp.check_paths(w, "python3 -m pytest -q tests/test_a.py::t tests/test_*.py")[0]


def test_missing_path_gives_closest(tmp_path):
    w = ws(tmp_path)
    ok, msg = bp.check_paths(w, "pytest tests/test_b.py")
    assert not ok and "tests/test_b.py" in msg and "tests/test_a.py" in msg


def test_glob_without_match_fails(tmp_path):
    assert not bp.check_paths(ws(tmp_path), "pytest tests/zz_*.py")[0]


def test_k_value_not_a_path(tmp_path):
    assert bp.check_paths(ws(tmp_path), "pytest -k foo tests")[0]


def test_flag_p_blocked():
    assert not bp.check_flags("python3 -m pytest -p no:cacheprovider tests")[0]
    assert not bp.check_flags("pytest -xp foo")[0]
    assert not bp.check_flags("pytest --override-ini=a=b")[0]
    assert bp.check_flags("pytest -q -x tests")[0]


def test_health_lan_then_tailscale(monkeypatch):
    calls = []

    def fake(host, remote, timeout=15):
        calls.append(host)
        return cp(255) if host == bp.GPUBOX_HOSTS[0] else cp(0, "200")

    monkeypatch.setattr(bp, "ssh", fake)
    assert bp.health() == (True, bp.GPUBOX_HOSTS[1])
    assert calls == list(bp.GPUBOX_HOSTS)


def test_health_unreachable(monkeypatch):
    monkeypatch.setattr(bp, "ssh", lambda *a, **k: cp(255))
    assert bp.health() == (False, None)


def _args(tmp_path, *extra):
    return ["--workspace", str(ws(tmp_path)), "--verification", "pytest tests", *extra]


def test_main_pass(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bp, "health", lambda: (True, "h"))
    assert bp.main(_args(tmp_path)) == 0
    assert capsys.readouterr().out.count("PASS") == 3


def test_main_fail_no_start_does_not_start(tmp_path, monkeypatch):
    monkeypatch.setattr(bp, "health", lambda: (False, "h"))
    monkeypatch.setattr(bp, "start_server", lambda h: (_ for _ in ()).throw(AssertionError))
    assert bp.main(_args(tmp_path)) == 1


def test_start_path_and_xhigh(tmp_path, monkeypatch, capsys):
    seq = iter([(False, "h"), (True, "h")])
    started = []
    monkeypatch.setattr(bp, "health", lambda: next(seq))
    monkeypatch.setattr(bp, "start_server", started.append)
    monkeypatch.setattr(bp.time, "sleep", lambda s: None)
    monkeypatch.setattr(bp, "has_xhigh", lambda h: True)
    assert bp.main(_args(tmp_path, "--start")) == 0
    assert started == ["h"] and "qwen-xhigh" in capsys.readouterr().out


def test_start_without_xhigh_fails(tmp_path, monkeypatch):
    seq = iter([(False, "h"), (True, "h")])
    monkeypatch.setattr(bp, "health", lambda: next(seq))
    monkeypatch.setattr(bp, "start_server", lambda h: None)
    monkeypatch.setattr(bp.time, "sleep", lambda s: None)
    monkeypatch.setattr(bp, "has_xhigh", lambda h: False)
    assert bp.main(_args(tmp_path, "--start")) == 1


def test_port_is_qwen_only():
    assert bp.QWEN_PORT == 8082
    assert "kill" not in SCRIPT.read_text()
