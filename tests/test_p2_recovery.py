"""Recovery reads bounded evidence and never resumes or reruns the worker."""

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from subagent import cli, config
from subagent.lane_features import cost_key, features
from subagent.providers.base import PricingSpec, ProviderConfig
from subagent.recovery import finish_pending, mark_pending, recover_run
from subagent.roles import RouteError, pick_lane
from subagent.trace_tail import last_run_event

from .conftest import make_settings

RID = "run-0123456789ab"


def test_ungraceful_server_exit_and_reconnect(tmp_path, monkeypatch, capsys):
    """The child exits without running the Registry shutdown hooks."""
    settings = make_settings(tmp_path)
    monkeypatch.setenv(config.CONFIG_ENV, str(tmp_path / "subagent.toml"))
    script = """
import asyncio, os, threading
from subagent import mcp_server as m
from subagent.providers import claude
from tests.test_runs import FakeProcess, _result
gate = threading.Event()
claude._spawn_claude = lambda argv, env, cwd: FakeProcess(_result("unused"), argv, env, gate=gate)
out = asyncio.run(m.delegate("work", "true", workspace=os.environ["TEMP_PROJECT"],
                             wait_seconds=0))
print(out["run_id"], flush=True)
os._exit(15)
"""
    env = {**os.environ, "TEMP_PROJECT": str(tmp_path), "GLM_API_KEY": "test-only"}
    child = subprocess.run(
        [sys.executable, "-c", script], env=env, text=True, capture_output=True, timeout=25
    )
    assert child.returncode == 15, child.stderr
    rid = child.stdout.strip()
    assert (settings.session_root / "pending" / f"{rid}.json").exists()
    assert cli.main(["wait-run", rid, "--recover", "--json"]) == 1
    recovered = json.loads(capsys.readouterr().out)
    assert recovered["state"] == "interrupted" and not recovered["verified"]
    assert recovered["resumable"] is False and recovered["recovered_from"] == "pending"
    restart = """
import asyncio, json, sys
from subagent import mcp_server as m
out = asyncio.run(m.await_run(sys.argv[1], 0))
assert not m.registry.agents()
print(json.dumps(out))
"""
    process = subprocess.run(
        [sys.executable, "-c", restart, rid], env=env, text=True, capture_output=True, timeout=25
    )
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout)["state"] == "interrupted"


def test_live_receipt_and_protected_cleanup(tmp_path):
    fd = mark_pending(tmp_path, RID)
    assert fd is not None
    pending = tmp_path / "pending" / f"{RID}.json"
    try:
        assert recover_run(tmp_path, None, RID)["state"] == "working"
        assert mark_pending(tmp_path, RID) is None
        pending.rename(tmp_path / "original")
        pending.write_text("someone else's file")
    finally:
        finish_pending(tmp_path, RID, fd, True)
    assert pending.read_text() == "someone else's file"


def test_partial_traces_unsuitable_for_success(tmp_path):
    path = tmp_path / "trace.jsonl"
    partial = {"run_id": RID, "kind": "hop", "outcome": "ran"}
    final = {"run_id": RID, "kind": "run", "state": "completed", "verification_passed": True}
    path.write_text("bad\n" + json.dumps(partial) + "\n" + json.dumps(final))
    assert recover_run(tmp_path, path, RID)["state"] == "unknown"
    assert last_run_event(path, RID, limit=16) is None
    path.write_text(json.dumps(final) + "\n")
    recovered = recover_run(tmp_path, path, RID)
    assert recovered["state"] == "completed" and not recovered["verified"]
    final.update(state="failed", extra={"verified": True})
    path.write_text(json.dumps(final) + "\n")
    assert not recover_run(tmp_path, path, RID)["verified"]


@pytest.mark.parametrize("unsafe", ["link", "directory-link", "writable", "mismatch", "bad"])
def test_rejects_untrusted_done_records(tmp_path, unsafe):
    data = tmp_path / "data"
    data.mkdir()
    done = tmp_path / "done"
    path = data / f"{RID}.json"
    path.write_text(json.dumps({
        "run_id": RID if unsafe != "mismatch" else "run-0123456789ac",
        "state": "completed", "verified": True,
    }))
    if unsafe == "directory-link":
        done.symlink_to(data)
    else:
        done.mkdir()
        target = done / path.name
        if unsafe == "link":
            target.symlink_to(path)
        else:
            path.rename(target)
            if unsafe == "writable":
                target.chmod(0o666)
            elif unsafe == "bad":
                target.write_text("{")
    assert recover_run(tmp_path, None, RID) is None
    assert recover_run(tmp_path, None, "../data/" + RID) is None


def cfg(name, rate, *, local=False, driver="claude", role="builder"):
    price = (PricingSpec("local", {"usd": rate}) if local else
             PricingSpec("per_token", {"input": rate, "output": rate}))
    return ProviderConfig(name, driver, "fixture", pricing=price, local=local,
                          extra={"isolation": "container", "roles": [role]})


def test_route_deterministic_cost_ties_availability_and_capabilities():
    providers = [
        cfg("unknown", None), cfg("first", 1), cfg("second", 1), cfg("third", 1),
        cfg("closed", 0.25), cfg("cheap", 0.5, driver="dsh"), cfg("free", 0, local=True),
        cfg("ineligible", 0, local=True, role="reviewer"),
    ]
    settings = SimpleNamespace(
        providers={p.name: p for p in providers}, routing={"builder": ["third", "second"]}
    )
    view = {p.name: {"state": "open", "slots": {"free": 1}} for p in providers}
    view["closed"]["state"] = "closed"
    view["free"]["slots"]["free"] = 0
    assert pick_lane(settings, view, "builder").provider == "third"
    assert pick_lane(settings, view, "builder", prefer="cost").provider == "cheap"
    picked = pick_lane(settings, view, "builder", require=["max_steps"], prefer="cost")
    assert picked.provider == "third"
    assert picked.order == ["free", "closed", "cheap", "third", "second", "first", "unknown"]
    assert [p["provider"] for p in picked.skipped] == ["free", "closed", "cheap"]
    assert "capabilities" in picked.skipped[-1]["reason"]
    assert pick_lane(settings, view, None, prefer="cost").provider == "ineligible"
    with pytest.raises(RouteError, match="missing capabilities"):
        pick_lane(settings, view, "builder", require=["not_a_feature"])


@pytest.mark.parametrize("rate", [None, float("nan"), float("inf"), -2, "unknown", True])
def test_invalid_pricing_never_implies_a_free_lane(rate):
    assert cost_key(cfg("invalid", rate)) > cost_key(cfg("ok", 10))
    assert cost_key(cfg("invalid", rate, local=True)) > cost_key(cfg("ok", 10))


def test_host_resume_not_implied_by_an_ephemeral_container():
    assert "resume" not in features(cfg("ephemeral", 3))
    host = ProviderConfig("persistent", "claude", "fixture", extra={"isolation": "host"})
    assert "resume" in features(host)
