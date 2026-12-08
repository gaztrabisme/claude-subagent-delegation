"""`AppleContainerBackend.run(env_role=...)`: a fixed table of route variables (SPEC section 1-2)."""

from __future__ import annotations

import inspect

import pytest

from subagent.vm import SpawnRefused

from .conftest import GATEWAY_URL, ROLE_NAMES, ROLES, TOKEN, env_of, new_slot


@pytest.fixture
def vm(backend, worktree):
    return new_slot(backend, worktree)


def worker_env(fake) -> dict[str, str]:
    (call,) = fake.worker_runs()
    return env_of(call)


def test_the_role_table_is_exactly_the_three_roles():
    from subagent import vm as vmmod

    assert {role: tuple(pair) for role, pair in vmmod.ENV_ROLES.items()} == ROLES


def test_every_role_variable_is_a_route_variable():
    from subagent import vm as vmmod

    assert ROLE_NAMES <= vmmod._ROUTE_ENV
    # The P2 proxy names stay refused.
    assert {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"} <= vmmod._ROUTE_ENV


@pytest.mark.parametrize("role", sorted(ROLES))
def test_each_role_sets_exactly_its_two_names_with_the_gateway_and_slot_token(
    backend, vm, fake, role
):
    backend.run(vm, ["true"], env_role=role)
    env = worker_env(fake)
    base, token = ROLES[role]
    assert set(env) == {base, token}
    assert env[base] == GATEWAY_URL
    assert env[token] == TOKEN == vm.slot_token


@pytest.mark.parametrize("role", sorted(ROLES))
def test_a_role_adds_no_other_roles_names_next_to_caller_env(backend, vm, fake, role):
    backend.run(vm, ["true"], env={"PLAIN": "v", "HOME": "/tmp/h"}, env_role=role)
    env = worker_env(fake)
    assert set(env) == set(ROLES[role]) | {"PLAIN", "HOME"}
    assert not (ROLE_NAMES - set(ROLES[role])) & set(env)


def test_the_default_role_is_anthropic(backend, vm, fake):
    backend.run(vm, ["true"])
    assert worker_env(fake) == {"ANTHROPIC_BASE_URL": GATEWAY_URL, "ANTHROPIC_AUTH_TOKEN": TOKEN}


def test_an_explicit_anthropic_role_gives_the_same_container_argv_as_the_default(
    backend, worktree, fake
):
    vm = new_slot(backend, worktree)
    backend.run(vm, ["claude", "-p", "x"], env={"PATH": "/usr/bin", "HOME": "/home/worker"})
    backend.run(
        vm, ["claude", "-p", "x"], env={"PATH": "/usr/bin", "HOME": "/home/worker"},
        env_role="anthropic",
    )
    first, second = fake.worker_runs()
    assert first["argv"] == second["argv"]


def test_role_values_follow_the_slot(make_backend, fake, worktree):
    b = make_backend(proxy_port=9911)
    vm = new_slot(b, worktree, slot=2, token="another-slot-token-0123456789")
    b.run(vm, ["true"], env_role="gemini")
    env = worker_env(fake)
    assert env["GOOGLE_GEMINI_BASE_URL"] == f"http://{vm.gateway}:9911"
    assert env["GEMINI_API_KEY"] == "another-slot-token-0123456789"


@pytest.mark.parametrize("role", ["", "openai", "ANTHROPIC", "Gemini", "codex", "anthropic ",
                                  None, 1, ("anthropic",)])
def test_an_unknown_role_is_refused_before_any_container_starts(backend, vm, fake, role):
    with pytest.raises(SpawnRefused) as err:
        backend.run(vm, ["true"], env_role=role)
    assert err.value.reason == "env_refused"
    assert fake.worker_runs() == []


@pytest.mark.parametrize("role", sorted(ROLES))
@pytest.mark.parametrize("name", sorted(ROLE_NAMES))
def test_a_caller_env_naming_any_role_variable_is_refused_under_every_role(
    backend, vm, fake, role, name
):
    with pytest.raises(SpawnRefused) as err:
        backend.run(vm, ["true"], env={name: "http://evil.invalid"}, env_role=role)
    assert err.value.reason == "env_refused"
    assert fake.worker_runs() == []


@pytest.mark.parametrize("name", ["google_gemini_base_url", "Deepseek_Base_Url",
                                  "anthropic_base_url"])
def test_role_variables_are_refused_in_any_case(backend, vm, fake, name):
    with pytest.raises(SpawnRefused) as err:
        backend.run(vm, ["true"], env={name: "http://evil.invalid"})
    assert err.value.reason == "env_refused"
    assert fake.worker_runs() == []


@pytest.mark.parametrize("name", ["GOOGLE_GEMINI_BASE_URL", "DEEPSEEK_BASE_URL"])
def test_verify_refuses_role_variables_too(backend, vm, fake, name):
    with pytest.raises(SpawnRefused) as err:
        backend.verify(vm, ["true"], env={name: "http://evil.invalid"})
    assert err.value.reason == "env_refused"
    assert fake.named_runs("subagent-verify-") == []


def test_verify_carries_no_role_variable(backend, vm, fake):
    backend.verify(vm, ["true"])
    (call,) = fake.named_runs("subagent-verify-")
    env = env_of(call) if call["parsed"]["env"] else {}
    assert not ROLE_NAMES & set(env)


def test_run_takes_no_parameter_that_could_carry_a_route_value():
    from subagent.vm import AppleContainerBackend

    params = inspect.signature(AppleContainerBackend.run).parameters
    assert "env_role" in params
    assert params["env_role"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["env_role"].default == "anthropic"
    for name in params:
        if name == "env_role":
            continue
        assert not any(word in name.lower() for word in ("url", "token", "key", "base", "route")), \
            name
