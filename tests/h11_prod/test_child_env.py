"""The child environment on the production graph path: allowlisted names plus the provider's own key only."""

from __future__ import annotations

from ._helpers import SECRETS

BASE = {"PATH", "HOME", "LANG", "TERM", "TMPDIR"}
EGRESS = {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY"}  # the per-agent CONNECT proxy
TEST_PASSTHROUGH_PREFIX = "FAKE_"  # tests/conftest.py TEST_CHILD_ENV_PASSTHROUGH, named by the harness
PER_DRIVER = {
    "claude": {"ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
               "ANTHROPIC_DEFAULT_OPUS_MODEL", "CLAUDE_CODE_AUTO_COMPACT_WINDOW",
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "API_TIMEOUT_MS",
               "CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR", "SUBAGENT_APPROVAL_SOCKET",
               "SUBAGENT_HOOK_TIMEOUT", "CLAUDE_CONFIG_DIR", "ANTHROPIC_BASE_URL",
               "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_TMPDIR"},
    "dsh": {"DSH_HOME", "SUBAGENT_GUARD_HOOK", "SUBAGENT_APPROVAL_SOCKET",
            "SUBAGENT_HOOK_TIMEOUT", "SUBAGENT_DSH_GUARD_NONCE", "DEEPSEEK_API_KEY",
            "SUBAGENT_PROCESS_TREE_MARKER"},
    "antigravity": set(),
}
KEY_NAMED = {"claude": "ANTHROPIC_AUTH_TOKEN", "dsh": "DEEPSEEK_API_KEY", "antigravity": None}
MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


def _allowed(name: str, driver: str) -> bool:
    return (name in BASE or name.startswith("LC_") or name in EGRESS
            or name.startswith(TEST_PASSTHROUGH_PREFIX) or name in PER_DRIVER[driver])


def test_a_child_is_spawned_and_its_environment_holds_only_allowlisted_names(make_rig, driver):
    rig = make_rig(driver)
    outcome = rig.run()
    spawns = rig.spawns()
    assert outcome.status == "completed", outcome
    assert len(spawns) == 1, "no child was spawned: the environment checks below would be vacuous"
    names = set(spawns[0]["env_keys"])
    assert names, "the child's environment is empty"
    stray = sorted(n for n in names if not _allowed(n, driver))
    assert not stray, f"{driver} child environment holds names outside the allowlist: {stray}"


def test_no_parent_secret_or_other_providers_key_reaches_the_child(make_rig, driver):
    rig = make_rig(driver)
    rig.run()
    spawns = rig.spawns()
    assert len(spawns) == 1, "no child was spawned"
    env = spawns[0]["env"]
    names = set(spawns[0]["env_keys"])
    assert not set(SECRETS) & names, f"parent secrets present: {sorted(set(SECRETS) & names)}"
    if driver == "dsh":  # the fake records these; every one must be absent, not merely unset-looking
        for name in ("GLM_API_KEY", "ANTHROPIC_AUTH_TOKEN", "AWS_SECRET_ACCESS_KEY", "GH_TOKEN",
                     "DB_PASSWORD"):
            assert env[name] is None, name
        assert "GLM_API_KEY" not in names
    else:
        blob = "\n".join(str(v) for v in env.values())
        for value in (*SECRETS.values(), "h11-deepseek-key-1a2b3c4d5e6f"):
            assert value not in blob
        assert "GLM_API_KEY" not in names and "DEEPSEEK_API_KEY" not in names
    assert "H11_PLAIN_UNLISTED" not in names, "an unlisted plain variable was inherited"


def test_the_only_key_named_variable_is_the_providers_own_and_carries_its_key(make_rig, driver):
    rig = make_rig(driver)
    rig.run()
    spawns = rig.spawns()
    assert len(spawns) == 1, "no child was spawned"
    key_like = {n for n in spawns[0]["env_keys"] if any(m in n.upper() for m in MARKERS)}
    expected = KEY_NAMED[driver]
    assert key_like == ({expected} if expected else set()), key_like
    if driver == "claude":
        assert spawns[0]["env"][expected] == rig.key
    if driver == "dsh":
        # the dsh driver maps the provider's api_key_env onto DEEPSEEK_API_KEY
        assert spawns[0]["env"][expected] == rig.key
