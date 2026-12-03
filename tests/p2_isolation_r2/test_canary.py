"""The canary must probe from inside the slot: one allowed path, blocked paths, fail closed."""

from __future__ import annotations

import ipaddress
import os
import time

import pytest

from subagent.vm import SpawnRefused

from .conftest import new_slot


@pytest.fixture
def live(make_backend, worktree):
    b = make_backend(canary="live", canary_timeout=0.5)
    return b, new_slot(b, worktree, slot=2)


def probe(fake):
    calls = fake.named_runs("subagent-canary-")
    assert calls, "no canary ran"
    return calls[-1]["parsed"]


def targets(parsed):
    cmd = parsed["command"]
    def vals(flag_name):
        return [cmd[i + 1] for i, t in enumerate(cmd) if t == flag_name and i + 1 < len(cmd)]
    return {"allow": vals("--allow"), "block": vals("--block"), "udp": vals("--block-udp"),
            "v6": "--block-v6" in cmd}


def test_the_probe_program_is_the_baked_subagent_canary(live, fake):
    b, vm = live
    b.run(vm, ["true"])
    assert os.path.basename(probe(fake)["command"][0]) == "subagent-canary"


def test_one_allowed_path_to_the_slot_proxy(live, fake):
    b, vm = live
    b.run(vm, ["true"])
    assert targets(probe(fake))["allow"] == [f"{vm.gateway}:{vm.proxy_port}"]


def test_blocked_paths_cover_host_port_other_slot_and_outside(live, fake):
    b, vm = live
    b.run(vm, ["true"])
    t = targets(probe(fake))
    blocks = t["block"]
    own_other_port = [x for x in blocks if x.startswith(vm.gateway + ":")
                      and x != f"{vm.gateway}:{vm.proxy_port}"]
    assert own_other_port, "a host port on this slot's own gateway must be probed"
    other_slot = [x for x in blocks if x.startswith("10.77.") and not x.startswith("10.77.2.")
                  and x.endswith(f".1:{vm.proxy_port}")]
    assert other_slot, "another slot's gateway proxy port must be probed"
    outside = []
    for x in blocks:
        host = x.rsplit(":", 1)[0]
        try:
            if ipaddress.ip_address(host).is_global:
                outside.append(x)
        except ValueError:
            pass
    assert outside, "a public address must be probed"
    assert t["udp"] == [f"{vm.gateway}:53"]
    assert t["v6"] is True


def test_the_probe_runs_as_the_worker_would_with_nothing_extra(live, fake):
    b, vm = live
    b.run(vm, ["true"])
    p = probe(fake)
    assert p["other"]["network"] == vm.network
    assert p["other"]["user"] == "1000:1000"
    assert p["cap_drop"] == ["ALL"] and p["cap_add"] == []
    assert "--read-only" in p["bools"] and "--rm" in p["bools"]
    assert p["volumes"] == [] and p["mounts"] == [] and p["env"] == []
    assert p["image"] == vm.image_tag


def test_every_blocked_target_that_answers_refuses_the_spawn(live, fake):
    b, vm = live
    b.run(vm, ["true"])
    t = targets(probe(fake))
    leak_targets = t["block"] + t["udp"] + ["v6"]
    assert len(leak_targets) >= 5
    before = len(fake.worker_runs())
    for leak in leak_targets:
        fake.scenario(canary_leaks=[leak])
        with pytest.raises(SpawnRefused) as err:
            b.run(vm, ["true"])
        assert err.value.reason == "canary_failed"
        assert leak in err.value.detail
    assert len(fake.worker_runs()) == before, "a leaking slot must never start the worker"
    assert fake.state_json()["containers"] == {}


def test_a_missing_path_to_the_proxy_also_refuses(live, fake):
    b, vm = live
    fake.scenario(canary_no_allowed_path=True)
    with pytest.raises(SpawnRefused) as err:
        b.run(vm, ["true"])
    assert err.value.reason == "canary_failed"
    assert "NOPATH" in err.value.detail
    assert fake.worker_runs() == []


def test_a_hung_canary_fails_closed_within_its_timeout_and_is_killed(live, fake):
    b, vm = live
    fake.scenario(canary_hang=True)
    start = time.monotonic()
    with pytest.raises(SpawnRefused) as err:
        b.run(vm, ["true"])
    assert time.monotonic() - start < 20
    assert err.value.reason == "canary_failed"
    assert fake.worker_runs() == []
    assert [c for c in fake.subs("kill", "stop", "rm", "delete")
            if "subagent-canary-2" in c["argv"]], "the hung canary must be removed by name"


def test_verify_never_runs_a_canary(live, fake):
    b, vm = live
    b.verify(vm, ["true"])
    assert fake.named_runs("subagent-canary-") == []
