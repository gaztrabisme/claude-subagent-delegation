"""What `run` and `verify` ask the container CLI for: quotas, no host mounts, no credentials."""

from __future__ import annotations

import json
import re
import time

import pytest

from subagent.vm import RunResult, SpawnRefused

from .conftest import HOST_SECRETS, TAG, TOKEN, new_slot

MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


@pytest.fixture
def vm(backend, worktree):
    return new_slot(backend, worktree)


def worker_call(fake):
    (call,) = fake.worker_runs()
    return call


def test_worker_container_has_the_slot_names_and_runs_the_command(backend, vm, fake):
    backend.run(vm, ["claude", "-p", "do the thing"])
    parsed = worker_call(fake)["parsed"]
    assert parsed["other"]["name"] == "subagent-run-1"
    assert parsed["other"]["network"] == "subagent-net-1"
    assert parsed["command"] == ["claude", "-p", "do the thing"]


def test_default_quotas_are_all_applied(backend, vm, fake):
    backend.run(vm, ["true"])
    parsed = worker_call(fake)["parsed"]
    assert parsed["other"]["cpus"] == "2"
    assert parsed["other"]["memory"] == "4G"
    assert parsed["other"]["user"] == "1000:1000"
    assert parsed["ulimits"] in (["nproc=256:256"], ["nproc=256"])
    assert "--read-only" in parsed["bools"] and "--rm" in parsed["bools"]
    assert parsed["cap_drop"] == ["ALL"] and parsed["cap_add"] == []
    assert parsed["other"]["workdir"] == "/workspace"


def test_quotas_follow_the_config(make_backend, fake, worktree):
    b = make_backend(cpus=3, memory="6G", nproc=128, user="1001:1002")
    vm = new_slot(b, worktree)
    b.run(vm, ["true"])
    parsed = worker_call(fake)["parsed"]
    assert (parsed["other"]["cpus"], parsed["other"]["memory"]) == ("3", "6G")
    assert parsed["other"]["user"] == "1001:1002"
    assert parsed["ulimits"] in (["nproc=128:128"], ["nproc=128"])


def test_worktree_lives_on_the_slot_volume_and_tmp_is_the_only_tmpfs(backend, vm, fake):
    backend.run(vm, ["true"])
    parsed = worker_call(fake)["parsed"]
    assert parsed["volumes"] == ["subagent-vol-1:/workspace"]
    assert parsed["tmpfs"] == ["/tmp"]


def test_no_host_path_is_ever_mounted_into_any_container(backend, vm, fake, worktree):
    backend.copy_in(vm)
    backend.run(vm, ["true"])
    backend.verify(vm, ["true"])
    backend.copy_out(vm, allowed_write_paths=["src/**"])
    for call in fake.subs("run", "create"):
        parsed = call["parsed"]
        assert parsed["mounts"] == [], "--mount is not used: volumes only"
        for spec in parsed["volumes"]:
            source = spec.split(":")[0]
            assert not source.startswith(("/", ".", "~")) and "/" not in source, spec
            assert str(worktree) not in spec


def test_worker_container_asks_for_nothing_privileged(backend, vm, fake):
    backend.run(vm, ["true"])
    parsed = worker_call(fake)["parsed"]
    assert set(parsed["bools"]) <= {"--rm", "--read-only", "--init"}
    assert parsed["publish"] == [] and parsed["env_files"] == []
    assert set(parsed["other"]) <= {"name", "network", "cpus", "memory", "user", "workdir"}


def test_image_is_the_local_tag_only(backend, vm, fake):
    backend.run(vm, ["true"])
    image = worker_call(fake)["parsed"]["image"]
    assert image == TAG
    assert "@" not in image and not re.fullmatch(r"(sha256:)?[0-9a-f]{64}", image)


def test_worker_env_has_the_proxy_url_and_the_slot_token_and_nothing_secret(backend, vm, fake):
    backend.run(vm, ["true"])
    env = dict(e.split("=", 1) for e in worker_call(fake)["parsed"]["env"])
    assert env["ANTHROPIC_BASE_URL"] == "http://10.77.1.1:8787"
    assert env["ANTHROPIC_AUTH_TOKEN"] == TOKEN
    for name in env:
        if name != "ANTHROPIC_AUTH_TOKEN":
            assert not any(m in name.upper() for m in MARKERS), name
    assert set(env) <= {"ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "HOME", "PATH", "LANG",
                        "TERM", "TMPDIR", "TZ", "NO_PROXY", "no_proxy"}


def test_every_env_entry_carries_its_value_so_nothing_is_inherited_from_the_host(
        backend, vm, fake):
    backend.run(vm, ["true"])
    assert all("=" in e for e in worker_call(fake)["parsed"]["env"])


def test_no_host_secret_reaches_any_container_cli_call(backend, vm, fake, worktree):
    backend.copy_in(vm)
    backend.run(vm, ["true"], env={"PLAIN": "value"})
    backend.verify(vm, ["true"])
    backend.copy_out(vm, allowed_write_paths=["src/**"])
    backend.destroy(vm)
    for call in fake.calls():
        text = json.dumps(call)
        for name, value in HOST_SECRETS.items():
            assert value not in text, f"{name} leaked into {call['argv']}"
        cli_env = call["env"]
        assert not [n for n in cli_env if any(m in n.upper() for m in MARKERS)], sorted(cli_env)


def test_caller_env_is_passed_when_safe(backend, vm, fake):
    backend.run(vm, ["true"], env={"PLAIN": "value", "TZ": "UTC"})
    env = dict(e.split("=", 1) for e in worker_call(fake)["parsed"]["env"])
    assert env["PLAIN"] == "value" and env["TZ"] == "UTC"


@pytest.mark.parametrize("name", [
    "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "AWS_ACCESS_KEY_ID", "DB_PASSWORD", "MY_SECRET",
    "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
    "http_proxy", "https_proxy",
])
def test_credential_or_route_changing_env_is_refused_before_any_container_starts(
        backend, vm, fake, name):
    with pytest.raises(SpawnRefused) as err:
        backend.run(vm, ["true"], env={name: "x"})
    assert err.value.reason == "env_refused"
    assert fake.worker_runs() == []


def test_run_result_carries_exit_code_and_output(backend, vm, fake):
    fake.scenario(run_exit=3, run_stdout="hello\n", run_stderr="warn\n")
    result = backend.run(vm, ["false"])
    assert isinstance(result, RunResult)
    assert (result.exit_code, result.stdout, result.stderr) == (3, "hello\n", "warn\n")
    assert result.timed_out is False
    assert result.container == "subagent-run-1"


def test_nonzero_exit_is_a_result_not_an_exception(backend, vm, fake):
    fake.scenario(run_exit=1)
    assert backend.run(vm, ["false"]).exit_code == 1


def test_timeout_kills_the_container_by_name_and_reports_it(backend, vm, fake):
    fake.scenario(run_hang=True)
    start = time.monotonic()
    result = backend.run(vm, ["sleep", "1000"], timeout=0.5)
    assert time.monotonic() - start < 20
    assert result.timed_out is True and result.exit_code is None
    stops = [c for c in fake.subs("kill", "stop") if "subagent-run-1" in c["argv"]]
    assert stops, "the hung container must be killed or stopped by name"
    assert fake.state_json()["containers"] == {}


def test_secret_token_is_not_echoed_back_in_run_output(backend, vm, fake):
    fake.scenario(run_stdout=f"token is {TOKEN}\n")
    result = backend.run(vm, ["true"])
    assert TOKEN not in result.stdout


def test_verify_runs_with_no_network_and_no_proxy_env(backend, vm, fake):
    backend.verify(vm, ["pytest", "-q"])
    (call,) = fake.named_runs("subagent-verify-")
    parsed = call["parsed"]
    assert parsed["other"]["network"] == "none"
    assert parsed["command"] == ["pytest", "-q"]
    assert not [e for e in parsed["env"] if e.startswith("ANTHROPIC")]
    assert TOKEN not in json.dumps(call)


def test_verify_has_the_same_quotas_and_volume(backend, vm, fake):
    backend.verify(vm, ["true"])
    parsed = fake.named_runs("subagent-verify-")[0]["parsed"]
    assert parsed["other"]["cpus"] == "2" and parsed["other"]["memory"] == "4G"
    assert parsed["other"]["user"] == "1000:1000"
    assert parsed["ulimits"] in (["nproc=256:256"], ["nproc=256"])
    assert "--read-only" in parsed["bools"] and "--rm" in parsed["bools"]
    assert parsed["volumes"] == ["subagent-vol-1:/workspace"] and parsed["tmpfs"] == ["/tmp"]
    assert parsed["image"] == TAG


def test_verify_returns_the_command_result(backend, vm, fake):
    fake.scenario(run_exit=5, run_stdout="3 failed\n")
    result = backend.verify(vm, ["pytest"])
    assert (result.exit_code, result.stdout) == (5, "3 failed\n")
    assert result.container == "subagent-verify-1"


def test_worker_user_is_never_root(backend, vm, fake):
    backend.run(vm, ["true"])
    backend.verify(vm, ["true"])
    for call in fake.named_runs("subagent-"):
        user = call["parsed"]["other"].get("user", "")
        assert user and not re.match(r"^(root|0)(:|$)", user)
