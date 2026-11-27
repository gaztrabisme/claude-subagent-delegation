"""Locked acceptance tests OM-PIN (S157): the oMLX lane may send max_tokens equal to the
model's own max_model_len and no other generation field. F1: the smoke's built-in omlx
path; F2: the smoke's forbidden-field check; F3: the owner-config path end to end.
Offline: fake upstream on loopback, fake CLI, no contact with the real oMLX port."""

from __future__ import annotations

import io
import json
import time
from contextlib import redirect_stderr, redirect_stdout
from urllib.parse import urlsplit

import pytest

from ._support import (
    GENERATION_FIELDS,
    MAX_MODEL_LEN,
    SMOKE_MODEL,
    USER_MODEL,
    FakeUpstream,
    forbid_real_omlx,
    load_script,
    sampling_fields,
    write_fake_cli,
    write_user_config,
)

smoke = load_script("smoke_lanes")
harness = load_script("lane_harness")


@pytest.fixture(autouse=True)
def _leave_no_process_state():
    import logging

    from subagent import adapter

    log = logging.getLogger("sam")
    saved = (list(log.handlers), log.level, log.propagate)
    yield
    adapter.shutdown()
    log.handlers[:] = saved[0]
    log.setLevel(saved[1])
    log.propagate = saved[2]


def _status_ok(monkeypatch) -> None:
    from subagent import health

    real_get = health._http_get

    def status_ok(url, headers=None, timeout=health.PROBE_TIMEOUT):
        if urlsplit(url).path == "/api/status":
            return 200, b'{"status": "ok", "loaded_models": []}'
        return real_get(url, headers, timeout)

    monkeypatch.setattr(health, "_http_get", status_ok)


def _run_smoke(tmp_path, monkeypatch, upstream):
    """smoke_lanes --provider omlx; returns (exit code or SystemExit code, output, out dir)."""
    monkeypatch.setattr(smoke, "OMLX_UPSTREAM", upstream.url)
    _status_ok(monkeypatch)
    out = tmp_path / "out"
    buf, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(buf), redirect_stderr(err):
            code = smoke.main(["--provider", "omlx", "--timeout", "60", "--out", str(out)])
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    return code, buf.getvalue() + err.getvalue(), out


def _sampling_checks(out) -> list[dict]:
    result = json.loads((out / "result.json").read_text())
    return [c for c in result["outcome"]["checks"]
            if any(w in c["name"].lower() for w in ("sampling", "generation", "max_tokens"))]


def _owner_home(tmp_path, monkeypatch, upstream, *, adapter: bool, body_fields=None):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    binary = write_fake_cli(tmp_path, body_fields=body_fields)
    path = write_user_config(upstream.url, binary)
    if not adapter:
        path.write_text("".join(ln for ln in path.read_text().splitlines(keepends=True)
                                if not ln.startswith("adapter")))


# --- F1: built-in omlx path ---------------------------------------------------------


def _clean(body: dict, models: tuple[str, ...]) -> list[str]:
    problems = []
    if body.get("max_tokens") != MAX_MODEL_LEN:
        problems.append(f"max_tokens={body.get('max_tokens')!r}")
    problems += [f"field {f}" for f in sampling_fields(body)]
    if body.get("model") not in models:
        problems.append(f"model={body.get('model')!r}")
    return problems


def test_f1_builtin_omlx_never_sends_an_unstripped_request(tmp_path, monkeypatch):
    """No config defines omlx and there is no --config: either every upstream request is
    pinned and clean with a real model, or the smoke refuses (non-zero, message names the
    model) before any generation request is sent."""
    forbid_real_omlx(monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SUBAGENT_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("OMLX_API_KEY", "k")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    write_fake_cli(bindir, name="claude")
    monkeypatch.setenv("PATH", f"{bindir}:" + __import__("os").environ["PATH"])
    models = (USER_MODEL, SMOKE_MODEL)
    with FakeUpstream(models=models) as upstream:
        code, output, _ = _run_smoke(tmp_path, monkeypatch, upstream)
        bodies = [r["body"] or {} for r in upstream.messages]
    if bodies:
        bad = {i: _clean(b, models) for i, b in enumerate(bodies) if _clean(b, models)}
        assert not bad, f"unstripped request(s) reached the upstream: {bad}"
    else:
        low = output.lower()
        assert code not in (0, None), output
        assert "omlx" in low and "model" in low, output


# --- F2: the smoke's forbidden-field check -------------------------------------------


def _check_outcome(tmp_path, monkeypatch, body_fields, *, max_model_len=MAX_MODEL_LEN):
    forbid_real_omlx(monkeypatch)
    with FakeUpstream(max_model_len=max_model_len) as upstream:
        _owner_home(tmp_path, monkeypatch, upstream, adapter=False, body_fields=body_fields)
        _run_smoke(tmp_path, monkeypatch, upstream)
        assert upstream.messages, "the child sent nothing"
    checks = _sampling_checks(tmp_path / "out")
    assert checks, "the smoke has no sampling/generation check"
    return all(c["ok"] for c in checks), checks


def test_f2_max_tokens_equal_to_max_model_len_passes(tmp_path, monkeypatch):
    ok, checks = _check_outcome(tmp_path, monkeypatch, {"max_tokens": MAX_MODEL_LEN})
    assert ok, checks


@pytest.mark.parametrize("value", [1000, MAX_MODEL_LEN - 1, MAX_MODEL_LEN + 1, 131072, 32000])
def test_f2_max_tokens_with_any_other_value_fails(tmp_path, monkeypatch, value):
    ok, checks = _check_outcome(tmp_path, monkeypatch, {"max_tokens": value})
    assert not ok, checks


def test_f2_max_tokens_without_a_reported_max_model_len_fails(tmp_path, monkeypatch):
    ok, checks = _check_outcome(tmp_path, monkeypatch, {"max_tokens": MAX_MODEL_LEN},
                                max_model_len=None)
    assert not ok, checks


@pytest.mark.parametrize("field,value", [
    ("temperature", 1), ("top_p", 0.95), ("top_k", 40), ("min_p", 0.05),
    ("presence_penalty", 0.1), ("frequency_penalty", 0.1), ("repetition_penalty", 1.1),
    ("seed", 7), ("max_completion_tokens", MAX_MODEL_LEN),
    ("thinking", {"type": "enabled", "budget_tokens": 31999}),
    ("reasoning_effort", "high"), ("thinking_budget", 100),
])
def test_f2_any_other_generation_field_fails(tmp_path, monkeypatch, field, value):
    assert field in GENERATION_FIELDS
    ok, checks = _check_outcome(tmp_path, monkeypatch,
                                {"max_tokens": MAX_MODEL_LEN, field: value})
    assert not ok, checks


# --- F3: owner config, real adapter, end to end ---------------------------------------


def test_f3_owner_config_sends_only_the_pinned_max_tokens(tmp_path, monkeypatch):
    forbid_real_omlx(monkeypatch)
    with FakeUpstream() as upstream:
        _owner_home(tmp_path, monkeypatch, upstream, adapter=True)
        ws = tmp_path / "ws"
        ws.mkdir()
        core = {"workspace": str(ws), "default_provider": "omlx", "max_steps": 8,
                "run_timeout": 60.0, "sample_seconds": 5.0}
        server = harness.InProcessServer(tmp_path / "sessions", None,
                                         overrides={"core": core}).start()
        try:
            run = server.delegate(provider="omlx", task="say hi", verification="true",
                                  workspace=ws, fallback="none", name="om-pin")
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and not run.done.wait(0.5):
                pass
            server.close_agent(run.agent_id)
        finally:
            server.stop()
        bodies = [r["body"] or {} for r in upstream.messages]
    assert bodies
    for body in bodies:
        assert body.get("max_tokens") == MAX_MODEL_LEN, body
        assert sampling_fields(body) == [], body
