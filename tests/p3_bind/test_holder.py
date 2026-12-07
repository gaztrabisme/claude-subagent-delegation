"""The holder container: started by `ensure_gateway`, hardened, removed by `destroy`."""

from __future__ import annotations

import pytest

from subagent.vm import DestroyFailed, IsolationError

from .conftest import EMPTY, TOKEN, flag, holder_runs, new_slot

HOLDER = "subagent-hold-{}"


def gw(backend, worktree, slot: int = 1):
    """A slot whose gateway holder is running."""
    vm = new_slot(backend, worktree, slot=slot)
    backend.ensure_gateway(vm)
    return vm


def test_create_itself_starts_no_holder(backend, fake, worktree):
    new_slot(backend, worktree)
    assert fake.state_json()["containers"] == {}
    assert holder_runs(fake) == []


def test_ensure_gateway_starts_one_running_holder_on_the_slot_network(backend, fake, worktree):
    vm = gw(backend, worktree, slot=3)
    containers = fake.state_json()["containers"]
    assert list(containers) == [HOLDER.format(3)]
    held = containers[HOLDER.format(3)]
    assert held["state"] == "running"
    assert held["network"] == vm.network == "subagent-net-3"
    assert len(holder_runs(fake)) == 1


def test_ensure_gateway_is_idempotent(backend, fake, worktree):
    vm = gw(backend, worktree)
    backend.ensure_gateway(vm)
    backend.ensure_gateway(vm)
    assert len(holder_runs(fake)) == 1
    assert list(fake.state_json()["containers"]) == [HOLDER.format(1)]


def test_ensure_gateway_replaces_a_holder_that_stopped(backend, fake, worktree):
    vm = gw(backend, worktree)
    data = fake.state_json()
    data["containers"][HOLDER.format(1)]["state"] = "stopped"
    fake.save_state(data)
    backend.ensure_gateway(vm)
    assert fake.state_json()["containers"][HOLDER.format(1)]["state"] == "running"
    assert list(fake.state_json()["containers"]) == [HOLDER.format(1)]


def test_holder_starts_after_network_and_volume(backend, fake, worktree):
    gw(backend, worktree)
    subs = [c["sub"] for c in fake.calls()]
    run_at = subs.index("run")
    assert subs.index("network create") < run_at
    assert subs.index("volume create") < run_at


def test_holder_uses_the_slot_image_and_no_root(backend, fake, worktree, cfg):
    vm = gw(backend, worktree)
    (call,) = holder_runs(fake, 1)
    parsed = call["parsed"]
    assert call["parsed"]["image"] == vm.image_tag
    assert "-d" in parsed["bools"]
    assert parsed["other"]["name"] == HOLDER.format(1)
    assert parsed["other"]["network"] == vm.network
    user = parsed["other"].get("user", "")
    assert user and user.split(":")[0] not in ("root", "0", "")
    assert user == cfg.user


def test_holder_is_read_only_with_all_capabilities_dropped_and_limits(
        backend, fake, worktree):
    gw(backend, worktree)
    (call,) = holder_runs(fake, 1)
    parsed = call["parsed"]
    assert "--read-only" in parsed["bools"]
    assert parsed["cap_drop"] == ["ALL"]
    assert parsed["cap_add"] == []
    assert "cpus" in parsed["other"] and "memory" in parsed["other"]
    assert any(u.startswith("nproc=") for u in parsed["ulimits"])


def test_holder_has_no_volume_port_env_or_privilege(backend, fake, worktree):
    gw(backend, worktree)
    (call,) = holder_runs(fake, 1)
    parsed = call["parsed"]
    assert parsed["volumes"] == [] and parsed["mounts"] == []
    assert parsed["publish"] == []
    assert parsed["env"] == [] and parsed["env_files"] == []
    assert not {"--privileged", "-i", "-t", "--init", "--ssh"} & set(parsed["bools"])
    assert "--privileged" not in call["argv"]
    blob = "\n".join(f"{k}={v}" for k, v in call["env"].items())
    for secret in ("sk-ant-hostsecret", "glm-hostsecret", "ds-hostsecret",
                   "ghp_hostsecret", "aws-hostsecret", TOKEN):
        assert secret not in blob
    assert TOKEN not in " ".join(call["argv"])


def test_holder_command_only_sleeps_and_listens_on_nothing(backend, fake, worktree):
    gw(backend, worktree)
    (call,) = holder_runs(fake, 1)
    command = call["parsed"]["command"]
    assert command, "the holder needs an explicit command"
    if command[0] == "sleep":
        assert len(command) == 2 and command[1].isdigit() and int(command[1]) > 0
    else:
        assert command[:2] == ["sh", "-c"] and len(command) == 3
        words = command[2].split()
        assert words[0] == "sleep" and len(words) == 2 and words[1].isdigit()
    joined = " ".join(command)
    for banned in ("nc", "ncat", "socat", "python", "node", "httpd", "http.server", "|", "&",
                   ";", "curl", "wget", "listen", "claude"):
        assert banned not in joined.replace("sleep", "")


def test_each_slot_gets_its_own_holder(backend, fake, worktree):
    gw(backend, worktree, slot=1)
    gw(backend, worktree, slot=2)
    containers = fake.state_json()["containers"]
    assert sorted(containers) == [HOLDER.format(1), HOLDER.format(2)]
    assert containers[HOLDER.format(1)]["network"] == "subagent-net-1"
    assert containers[HOLDER.format(2)]["network"] == "subagent-net-2"


def test_destroy_removes_holder_network_and_volume(backend, fake, worktree):
    vm = gw(backend, worktree)
    report = backend.destroy(vm)
    assert HOLDER.format(1) in report.removed
    assert report.failed == {}
    assert fake.resources() == EMPTY


def test_destroy_is_safe_to_repeat_after_the_holder_is_gone(backend, fake, worktree):
    vm = gw(backend, worktree)
    backend.destroy(vm)
    again = backend.destroy(vm)
    assert again.failed == {}
    assert HOLDER.format(1) in again.missing
    assert fake.resources() == EMPTY


def test_session_context_removes_the_holder(backend, fake, worktree):
    with backend.session(1, worktree, slot_token=TOKEN) as vm:
        backend.ensure_gateway(vm)
        assert HOLDER.format(1) in fake.state_json()["containers"]
        assert vm.network in fake.resources()["networks"]
    assert fake.resources() == EMPTY


def test_destroy_still_removes_network_and_volume_when_holder_removal_fails(
        backend, fake, worktree):
    vm = gw(backend, worktree)
    fake.scenario(fail_container_rm=True)
    with pytest.raises(DestroyFailed) as err:
        backend.destroy(vm)
    assert HOLDER.format(1) in err.value.report.failed
    assert vm.volume not in fake.resources()["volumes"], "volume removal must still happen"
    deleted = [c["argv"] for c in fake.subs("network delete", "network rm")]
    assert any(vm.network in argv for argv in deleted), "network removal must still be tried"


def test_destroy_finds_a_holder_left_by_an_earlier_process(backend, fake, worktree):
    """The sweep works by name: a fresh backend object destroys a slot it did not create."""
    from subagent.vm import AppleContainerBackend

    vm = gw(backend, worktree)
    other = AppleContainerBackend(backend.config)
    other.destroy(vm)
    assert fake.resources() == EMPTY


def test_failed_ensure_gateway_raises_isolation_error_and_leaves_no_holder(
        backend, fake, worktree):
    vm = new_slot(backend, worktree)
    fake.scenario(run_error_before_start=True)
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_failed"
    assert fake.state_json()["containers"] == {}
    assert fake.forbidden_calls() == []
    backend.destroy(vm)
    assert fake.resources() == EMPTY


def test_ensure_gateway_can_be_retried_after_a_failure(backend, fake, worktree):
    vm = new_slot(backend, worktree)
    fake.scenario(run_error_before_start=True)
    with pytest.raises(IsolationError):
        backend.ensure_gateway(vm)
    fake.clear_scenario("run_error_before_start")
    backend.ensure_gateway(vm)
    assert fake.state_json()["containers"][HOLDER.format(1)]["state"] == "running"
    backend.destroy(vm)
    assert fake.resources() == EMPTY


def test_a_holder_that_is_not_running_after_run_d_fails_and_is_removed(
        backend, fake, worktree):
    """`run -d` that exits 0 with the container not running must not count as started."""
    import json

    vm = new_slot(backend, worktree)
    original = backend._run_cli

    def run_cli(argv, *a, **kw):
        result = original(argv, *a, **kw)
        if argv and argv[0] == "run" and "-d" in argv and any(
                str(x).startswith("subagent-hold-") for x in argv):
            state = json.loads((fake.state / "state.json").read_text())
            for cont in state["containers"].values():
                cont["state"] = "stopped"
            (fake.state / "state.json").write_text(json.dumps(state))
        return result

    backend._run_cli = run_cli
    with pytest.raises(IsolationError) as err:
        backend.ensure_gateway(vm)
    assert err.value.reason == "holder_failed"
    assert fake.state_json()["containers"] == {}


class _RecordingBridge:
    """Stands in for BridgeProxy: records whether the holder ran when it was built."""

    built: list[dict] = []
    fake = None

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        containers = {n: c["state"] for n, c in type(self).fake.state_json()["containers"].items()}
        type(self).built.append({"bind_host": kwargs.get("bind_host"), "containers": containers})


def _caps():
    return {"max_request_bytes": 4096, "max_response_bytes": 4096, "max_requests": 20,
            "max_tokens": 10_000}


def _route():
    from subagent.bridge_proxy import Route

    return Route(name="api", upstream_base="https://api.example.com", allow=[],
                 inject_headers={})


def test_bridge_proxy_ensures_the_gateway_before_it_builds_the_proxy(
        backend, fake, worktree, monkeypatch):
    _RecordingBridge.built, _RecordingBridge.fake = [], fake
    monkeypatch.setattr("subagent.vm.BridgeProxy", _RecordingBridge)
    vm = new_slot(backend, worktree)
    assert fake.state_json()["containers"] == {}
    backend.bridge_proxy(vm, [_route()], **_caps())
    (built,) = _RecordingBridge.built
    assert built["bind_host"] == vm.gateway
    assert built["containers"] == {HOLDER.format(1): "running"}


def test_bridge_proxy_twice_starts_one_holder(backend, fake, worktree, monkeypatch):
    _RecordingBridge.built, _RecordingBridge.fake = [], fake
    monkeypatch.setattr("subagent.vm.BridgeProxy", _RecordingBridge)
    vm = new_slot(backend, worktree)
    backend.bridge_proxy(vm, [_route()], **_caps())
    backend.bridge_proxy(vm, [_route()], **_caps())
    assert len(holder_runs(fake)) == 1


def test_bridge_proxy_builds_nothing_when_the_holder_cannot_start(
        backend, fake, worktree, monkeypatch):
    _RecordingBridge.built, _RecordingBridge.fake = [], fake
    monkeypatch.setattr("subagent.vm.BridgeProxy", _RecordingBridge)
    vm = new_slot(backend, worktree)
    fake.scenario(run_error_before_start=True)
    with pytest.raises(IsolationError):
        backend.bridge_proxy(vm, [_route()], **_caps())
    assert _RecordingBridge.built == []
    assert fake.state_json()["containers"] == {}


def test_flag_helper_sees_the_holder_user(backend, fake, worktree, cfg):
    gw(backend, worktree)
    (call,) = holder_runs(fake, 1)
    assert flag(call["argv"], "-u", "--user") == [cfg.user]
