"""P3-BIND r7: destroy() removes `subagent-hold-<slot>` only when inspect proves our label, on
every path, whatever the conflict record says. See SPEC.md.

Every test uses its own slot token (or the one runs.py makes): the conflict record is
process-wide, and these tests must not depend on it either way.
"""

from __future__ import annotations

import pytest

from subagent.runs import FAILED, Registry
from subagent.telemetry.trace import Trace
from subagent.vm import IsolationError, SpawnRefused
from tests.p3_driver.conftest import wait

from .conftest import (
    EMPTY,
    HOLDER,
    LABEL_KEY,
    LANE,
    container,
    fresh,
    new_slot,
    other_calls_for,
    seed,
)

NAME = HOLDER.format(1)
OURS = {LABEL_KEY: "1"}

# (state, labels, unreadable): what stands on the holder name before the allocation.
NOT_PROVEN = [
    pytest.param("running", None, False, id="unlabelled-running"),
    pytest.param("stopped", None, False, id="unlabelled-stopped"),
    pytest.param("running", {"com.example.app": "web"}, False, id="foreign-label"),
    pytest.param("running", {LABEL_KEY: "2"}, False, id="other-slot"),
    pytest.param("running", OURS, True, id="unreadable-inspect"),
]


def _place(fake, garble, state, labels, unreadable):
    """Put the not-proven holder on the name (on network `default`, so the slot network can
    be created and deleted) and return a snapshot of it."""
    seed(fake, 1, state=state, labels=labels, network="default")
    if unreadable:
        garble(1)
    return dict(container(fake, NAME))


def _kept(fake, snapshot):
    assert container(fake, NAME) == snapshot, "the not-proven holder was changed or removed"
    assert other_calls_for(fake, NAME) == [], "kill/stop/rm/delete named the not-proven holder"


def _slot_cleaned(fake):
    res = fake.resources()
    assert res["networks"] == [] and res["volumes"] == [], res
    assert res["containers"] == [NAME], res


def _reported_kept(report):
    assert NAME not in report.removed
    assert NAME not in report.failed
    assert NAME not in report.missing
    kept = getattr(report, "kept", None)
    assert isinstance(kept, dict) and NAME in kept, f"destroy did not report the holder: {report!r}"
    assert isinstance(kept[NAME], str) and kept[NAME].strip()


# --- 1a. runs.py: cleanup before bridge_proxy/ensure_gateway ------------------------------------


def _go(tmp_path, settings, worktree, box=None):
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("p3bind-r7", worktree, provider=LANE)
        if box is not None:
            box["agent"] = agent
        return wait(agent.delegate("do it", "test -f src/new.py"))
    finally:
        reg.shutdown()


def _fail_check_spawn(monkeypatch, box):
    from subagent.vm import AppleContainerBackend

    def check_spawn(self, vm):
        raise SpawnRefused("network_not_internal", "simulated")

    monkeypatch.setattr(AppleContainerBackend, "check_spawn", check_spawn)


def _fail_copy_in(monkeypatch, box):
    from subagent.vm import AppleContainerBackend

    def copy_in(self, vm):
        raise IsolationError("copy_failed", "simulated")

    monkeypatch.setattr(AppleContainerBackend, "copy_in", copy_in)


def _fail_worker_route(monkeypatch, box):
    def worker_route(cfg):
        raise IsolationError("route_failed", "simulated")

    monkeypatch.setattr("subagent.container_driver.worker_route", worker_route)


def _closing_after_copy_in(monkeypatch, box):
    from subagent.vm import AppleContainerBackend

    def copy_in(self, vm):
        box["agent"]._closing = True

    monkeypatch.setattr(AppleContainerBackend, "copy_in", copy_in)


EARLY = [
    pytest.param(_fail_check_spawn, id="check_spawn"),
    pytest.param(_fail_copy_in, id="copy_in"),
    pytest.param(_fail_worker_route, id="worker_route"),
    pytest.param(_closing_after_copy_in, id="closing"),
]


@pytest.mark.parametrize("early", EARLY)
@pytest.mark.parametrize(("state", "labels", "unreadable"), NOT_PROVEN)
def test_runs_early_cleanup_leaves_a_not_proven_holder(
        make_lane_settings, lane_env, tmp_path, worktree, proxy, monkeypatch,
        garble_holder_inspect, early, state, labels, unreadable):
    snapshot = _place(lane_env, garble_holder_inspect, state, labels, unreadable)
    box: dict = {}
    early(monkeypatch, box)
    run = _go(tmp_path, make_lane_settings(), worktree, box)
    assert run.done.is_set()
    assert proxy["built"] == [] and proxy["start_calls"] == 0
    assert lane_env.worker_runs() == []
    _kept(lane_env, snapshot)
    _slot_cleaned(lane_env)


# --- 1b. session(): early exit and cancel inside ensure_gateway ---------------------------------


@pytest.mark.parametrize(("state", "labels", "unreadable"), NOT_PROVEN)
def test_session_that_raises_before_ensure_gateway_leaves_it(
        backend, fake, worktree, tok, garble_holder_inspect, state, labels, unreadable):
    snapshot = _place(fake, garble_holder_inspect, state, labels, unreadable)
    with pytest.raises(RuntimeError, match="early"), backend.session(1, worktree, slot_token=tok):
        raise RuntimeError("early exit")
    _kept(fake, snapshot)
    _slot_cleaned(fake)


@pytest.mark.parametrize(("state", "labels", "unreadable"), NOT_PROVEN)
def test_session_that_exits_cleanly_without_ensure_gateway_leaves_it(
        backend, fake, worktree, tok, garble_holder_inspect, state, labels, unreadable):
    snapshot = _place(fake, garble_holder_inspect, state, labels, unreadable)
    with backend.session(1, worktree, slot_token=tok):
        pass
    _kept(fake, snapshot)
    _slot_cleaned(fake)


@pytest.mark.parametrize(("state", "labels", "unreadable"), NOT_PROVEN)
def test_cancel_at_the_pre_lock_check_leaves_it(
        backend, fake, worktree, tok, garble_holder_inspect, state, labels, unreadable):
    snapshot = _place(fake, garble_holder_inspect, state, labels, unreadable)
    with pytest.raises(IsolationError) as err, \
            backend.session(1, worktree, slot_token=tok) as vm:
        backend.cancel()
        backend.ensure_gateway(vm)
    assert err.value.reason == "cancelled"
    _kept(fake, snapshot)
    _slot_cleaned(fake)


@pytest.mark.parametrize(("state", "labels", "unreadable"), NOT_PROVEN)
def test_cancel_at_the_post_lock_check_leaves_it(
        backend, fake, worktree, tok, monkeypatch, garble_holder_inspect,
        state, labels, unreadable):
    """cancel() lands between ensure_gateway's entry check and its check after taking the
    holder lock, before any holder inspect."""
    snapshot = _place(fake, garble_holder_inspect, state, labels, unreadable)
    real_check = backend._check_cancelled
    calls = [0]

    def check():
        calls[0] += 1
        real_check()
        if calls[0] == 1:
            backend.cancel()

    with pytest.raises(IsolationError) as err, \
            backend.session(1, worktree, slot_token=tok) as vm:
        monkeypatch.setattr(backend, "_check_cancelled", check)
        backend.ensure_gateway(vm)
    assert err.value.reason == "cancelled"
    assert calls[0] >= 2
    _kept(fake, snapshot)
    _slot_cleaned(fake)


# --- 1c. destroy() directly, with the report -----------------------------------------------------


@pytest.mark.parametrize("use_fresh", [False, True], ids=["same-object", "fresh-object"])
@pytest.mark.parametrize(("state", "labels", "unreadable"), NOT_PROVEN)
def test_destroy_after_create_leaves_it_and_reports_it(
        backend, fake, worktree, tok, garble_holder_inspect, state, labels, unreadable,
        use_fresh):
    snapshot = _place(fake, garble_holder_inspect, state, labels, unreadable)
    vm = new_slot(backend, worktree, token=tok)
    report = (fresh(backend) if use_fresh else backend).destroy(vm)  # must not raise
    _reported_kept(report)
    _kept(fake, snapshot)
    _slot_cleaned(fake)


# --- 2. our own labelled holder is still removed ------------------------------------------------


def test_clean_run_removes_our_holder(make_lane_settings, lane_env, tmp_path, worktree, proxy):
    run = _go(tmp_path, make_lane_settings(), worktree)
    assert run.state != FAILED, (run.state, run.error)
    assert len(proxy["built"]) == 1
    assert lane_env.resources() == EMPTY


def test_failed_run_after_the_holder_started_removes_it(
        make_lane_settings, lane_env, tmp_path, worktree, proxy, monkeypatch):
    from subagent.vm import AppleContainerBackend

    seen = {}

    def run(self, vm, argv, **kw):
        seen["holder"] = dict(container(lane_env, NAME) or {})
        raise IsolationError("worker_failed", "simulated")

    monkeypatch.setattr(AppleContainerBackend, "run", run)
    result = _go(tmp_path, make_lane_settings(), worktree)
    assert result.state == FAILED
    assert seen["holder"].get("labels", {}).get(LABEL_KEY) == "1"
    assert lane_env.resources() == EMPTY


@pytest.mark.parametrize("use_fresh", [False, True], ids=["same-object", "fresh-object"])
def test_destroy_removes_our_running_holder(backend, fake, worktree, tok, use_fresh):
    vm = new_slot(backend, worktree, token=tok)
    backend.ensure_gateway(vm)
    report = (fresh(backend) if use_fresh else backend).destroy(vm)
    assert NAME in report.removed
    assert NAME not in (getattr(report, "kept", None) or {})
    assert fake.resources() == EMPTY


def test_destroy_removes_our_stopped_holder_left_by_an_earlier_process(
        backend, fake, worktree, tok):
    seed(fake, 1, state="stopped", labels=dict(OURS), network="default")
    vm = new_slot(backend, worktree, token=tok)
    report = fresh(backend).destroy(vm)
    assert NAME in report.removed
    assert fake.resources() == EMPTY


def test_session_with_a_holder_removes_it(backend, fake, worktree, tok):
    with backend.session(1, worktree, slot_token=tok) as vm:
        backend.ensure_gateway(vm)
    assert fake.resources() == EMPTY


def test_destroy_after_a_failed_ensure_gateway_removes_our_stopped_leftover(
        backend, fake, worktree, tok, on_holder_run):
    """`run -d` made our labelled holder, which stopped, and then raised. Whatever
    ensure_gateway cleans up itself, nothing of ours may survive the following destroy."""
    vm = new_slot(backend, worktree, token=tok)

    def made_then_raised(real, argv, kw):
        real(argv, **kw)
        data = fake.state_json()
        data["containers"][NAME]["state"] = "stopped"
        fake.save_state(data)
        raise IsolationError("timeout", "simulated")

    on_holder_run(backend, 1, made_then_raised)
    with pytest.raises(IsolationError):
        backend.ensure_gateway(vm)
    backend.destroy(vm)
    assert fake.resources() == EMPTY


def test_nothing_on_the_name_is_reported_missing(backend, fake, worktree, tok):
    vm = new_slot(backend, worktree, token=tok)
    report = backend.destroy(vm)
    assert NAME in report.missing
    assert NAME not in report.removed
    assert fake.resources() == EMPTY
