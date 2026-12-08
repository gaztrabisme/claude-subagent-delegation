"""SPEC 1b: the backend proves the bridge answers HTTP from inside the slot before the worker starts.

The BRIDGE-1 fake runs the real canary's --http probe against a 127.0.0.1 listener standing in
for gateway:proxy_port. Offline."""

from __future__ import annotations

import json
import os
import sys
import time

import pytest

from subagent.telemetry.trace import Trace
from subagent.vm import REFUSAL_REASONS, SpawnRefused

from .conftest import (
    ANSWERING,
    HOST_SECRETS,
    TOKEN,
    UNREACHABLE,
    canary_command,
    flag_values,
    new_slot,
    probes,
)

INTERPRETER = os.path.realpath(sys.executable)


@pytest.fixture
def live(make_backend, worktree, fake):
    b = make_backend(canary="live", canary_timeout=15)
    return b, new_slot(b, worktree, slot=2)


def bridge(fake, listener, mode: str):
    srv = listener(mode)
    fake.scenario(bridge_listen=srv.address, bridge_timeout=1.0)
    return srv


def canaries(fake):
    return fake.named_runs("subagent-canary-")


def after_last_canary(fake) -> list[dict]:
    calls = fake.calls()
    idx = max(i for i, c in enumerate(calls) if c["sub"] == "run"
              and str(c["parsed"]["other"].get("name", "")).startswith("subagent-canary-"))
    return calls[idx + 1:]


def test_bridge_unreachable_is_a_known_refusal_reason():
    assert "bridge_unreachable" in REFUSAL_REASONS


def test_the_run_canary_probes_the_slot_bridge_over_http(live, fake, listener):
    b, vm = live
    bridge(fake, listener, "http403")
    b.run(vm, ["true"])
    command = canary_command(canaries(fake)[-1])
    assert flag_values(command, "--http") == [f"{vm.gateway}:{vm.proxy_port}"]
    # The TCP-level allowed path is unchanged.
    assert flag_values(command, "--allow") == [f"{vm.gateway}:{vm.proxy_port}"]


def test_check_spawn_runs_before_the_bridge_and_carries_no_http_probe(live, fake, listener):
    b, vm = live
    bridge(fake, listener, "eof")
    b.check_spawn(vm)
    command = canary_command(canaries(fake)[-1])
    assert "--http" not in command
    assert probes(fake) == []


@pytest.mark.parametrize("mode", sorted(ANSWERING))
def test_an_answering_bridge_passes_and_the_worker_runs(live, fake, listener, mode):
    b, vm = live
    srv = bridge(fake, listener, mode)
    result = b.run(vm, ["true"])
    assert result.exit_code == 0
    assert len(srv.requests()) == 1, "the probe must reach the bridge with one request"
    assert len(fake.worker_runs()) == 1


@pytest.mark.parametrize("mode", UNREACHABLE)
def test_a_bridge_that_does_not_answer_refuses_before_any_worker(live, fake, listener, mode):
    b, vm = live
    bridge(fake, listener, mode)
    with pytest.raises(SpawnRefused) as err:
        b.run(vm, ["true"])
    assert err.value.reason == "bridge_unreachable", str(err.value)
    assert fake.worker_runs() == []
    assert fake.named_runs("subagent-verify-") == []
    later = after_last_canary(fake)
    assert not [c for c in later if c["sub"] == "exec"], "no container exec after the refusal"
    assert not [c for c in later if c["sub"] == "run"], "no container run after the refusal"
    assert not [n for n in fake.state_json()["containers"] if n.startswith("subagent-canary")]


def test_the_refusal_names_the_firewall_and_the_check(live, fake, listener):
    b, vm = live
    bridge(fake, listener, "eof")
    with pytest.raises(SpawnRefused) as err:
        b.run(vm, ["true"])
    text = str(err.value)
    assert "firewall" in text.lower(), text
    assert "socketfilterfw --getappblocked" in text, text
    assert INTERPRETER in text, text


def test_a_hanging_bridge_is_refused_in_bounded_time(live, fake, listener):
    b, vm = live
    bridge(fake, listener, "hang")
    started = time.monotonic()
    with pytest.raises(SpawnRefused) as err:
        b.run(vm, ["true"])
    assert err.value.reason == "bridge_unreachable"
    assert time.monotonic() - started < 30
    assert fake.worker_runs() == []


def test_a_leak_still_wins_over_an_unreachable_bridge(live, fake, listener):
    b, vm = live
    bridge(fake, listener, "eof")
    fake.scenario(canary_leaks=["1.1.1.1:443"])
    with pytest.raises(SpawnRefused) as err:
        b.run(vm, ["true"])
    assert err.value.reason == "canary_failed"
    assert fake.worker_runs() == []


def test_the_refusal_is_traced_as_a_gate_refusal(make_backend, worktree, fake, listener,
                                                 tmp_path):
    path = tmp_path / "trace.jsonl"
    b = make_backend(trace=Trace(path), canary="live", canary_timeout=15)
    vm = new_slot(b, worktree, slot=2)
    bridge(fake, listener, "rst")
    with pytest.raises(SpawnRefused):
        b.run(vm, ["true"])
    records = [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]
    gates = [r for r in records if r.get("op") == "gate" and r.get("outcome") == "refused"]
    assert gates and gates[-1]["reason"] == "bridge_unreachable", gates
    assert TOKEN not in path.read_text()


def test_the_probe_carries_no_token_or_secret(live, fake, listener):
    b, vm = live
    srv = bridge(fake, listener, "http401")
    b.run(vm, ["true"])
    call = canaries(fake)[-1]
    argv_text = " ".join(call["argv"])
    assert TOKEN not in argv_text
    assert call["parsed"]["env"] == []
    for value in HOST_SECRETS.values():
        assert value not in argv_text
    sent = b"".join(srv.received).decode("latin-1")
    assert TOKEN not in sent
    for value in HOST_SECRETS.values():
        assert value not in sent
    assert "authorization" not in sent.lower()


def test_verify_still_runs_no_canary(live, fake, listener):
    b, vm = live
    bridge(fake, listener, "eof")
    b.verify(vm, ["true"])
    assert canaries(fake) == []
    assert probes(fake) == []
