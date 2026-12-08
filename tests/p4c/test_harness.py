"""The antigravity entry of `container_driver.harness_for`: argv, env, env role and image
(SPEC sections 1 and 2)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from tests.conftest import make_settings

from .conftest import AGY_TAG, FLASH, KEY_ENV, ROLE_NAMES, WORKER_PATH, agy_table

NAME = "gem"


def _cfg(tmp_path, **over):
    settings = make_settings(tmp_path, providers={NAME: agy_table(**over)})
    return settings, settings.provider(NAME)


def _harness(cfg):
    from subagent import container_driver as cd

    return cd.harness_for(cfg)


# --- argv ------------------------------------------------------------------------------


def test_argv_is_the_entry_script_in_print_mode_with_skip_permissions_and_the_model(tmp_path):
    settings, cfg = _cfg(tmp_path)
    argv = _harness(cfg).argv(cfg, settings, "review the diff", FLASH)
    assert argv == [
        "subagent-agy", "-p", "review the diff", "--output-format", "stream-json",
        "--dangerously-skip-permissions", "--model", FLASH,
    ]


@pytest.mark.parametrize("over", [
    {},
    {"effort": "high"},
    {"effort": "low"},
    {"thinking": "low"},
], ids=["plain", "effort-high", "effort-low", "thinking-low"])
def test_argv_never_carries_sandbox_or_effort(tmp_path, over):
    settings, cfg = _cfg(tmp_path, **over)
    argv = _harness(cfg).argv(cfg, settings, "x", FLASH, resume="conv-1", max_steps=9)
    assert not [a for a in argv if a.startswith("--sandbox")], argv
    assert not [a for a in argv if a.startswith("--effort")], argv
    assert "--dangerously-skip-permissions" in argv


def test_the_model_argument_is_passed_as_one_word(tmp_path):
    settings, cfg = _cfg(tmp_path)
    argv = _harness(cfg).argv(cfg, settings, "x", "Gemini 4 Neon (High)")
    i = argv.index("--model")
    assert argv[i + 1] == "Gemini 4 Neon (High)"
    assert argv.count("--model") == 1


def test_without_a_model_argument_the_lane_model_is_used(tmp_path):
    settings, cfg = _cfg(tmp_path)
    for model in ("", None):
        argv = _harness(cfg).argv(cfg, settings, "x", model)
        assert argv[argv.index("--model") + 1] == FLASH


def test_with_no_model_anywhere_argv_is_refused(tmp_path):
    """The default agy model is a pro model the free tier refuses (S276): never omit --model."""
    settings, cfg = _cfg(tmp_path)
    bare = dataclasses.replace(cfg, model="")
    with pytest.raises(ValueError):
        _harness(bare).argv(bare, settings, "x", "")


def test_resume_adds_the_conversation_flag_and_nothing_else(tmp_path):
    settings, cfg = _cfg(tmp_path)
    base = _harness(cfg).argv(cfg, settings, "next", FLASH)
    resumed = _harness(cfg).argv(cfg, settings, "next", FLASH, resume="conv-7")
    assert "--conversation" not in base
    i = resumed.index("--conversation")
    assert resumed[i + 1] == "conv-7"
    assert resumed[:i] + resumed[i + 2:] == base


def test_max_steps_changes_nothing(tmp_path):
    settings, cfg = _cfg(tmp_path)
    harness = _harness(cfg)
    assert harness.argv(cfg, settings, "x", FLASH, max_steps=3) == harness.argv(
        cfg, settings, "x", FLASH)


def test_argv_names_no_host_binary_or_host_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "hosthome"))
    settings, cfg = _cfg(tmp_path)
    argv = _harness(cfg).argv(cfg, settings, "x", FLASH)
    assert argv[0] == "subagent-agy"
    joined = "\n".join(argv)
    for bad in ("/nonexistent/host-agy", str(tmp_path), str(Path.home()), "/Users/"):
        assert bad not in joined, bad


# --- env -------------------------------------------------------------------------------


def test_env_is_path_home_lang_term_with_home_under_tmp(tmp_path):
    settings, cfg = _cfg(tmp_path)
    env = _harness(cfg).env(cfg, settings)
    assert set(env) == {"PATH", "HOME", "LANG", "TERM"}
    assert env["PATH"] == WORKER_PATH
    assert env["LANG"] == "C.UTF-8"
    assert env["TERM"] == "dumb"
    home = env["HOME"]
    assert home.startswith("/tmp/") and len(home) > len("/tmp/"), home
    assert ".." not in home.split("/")


def test_env_does_not_follow_the_host_environment(tmp_path, monkeypatch):
    settings, cfg = _cfg(tmp_path)
    before = _harness(cfg).env(cfg, settings)
    monkeypatch.setenv("HOME", str(tmp_path / "hosthome"))
    monkeypatch.setenv("PATH", f"{tmp_path}/bin:/opt/homebrew/bin:/usr/bin:/bin")
    monkeypatch.setenv(KEY_ENV, "FAKE-host-value-should-not-leak")
    monkeypatch.setenv("GEMINI_API_KEY", "FAKE-host-gemini-should-not-leak")
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "http://host.invalid")
    monkeypatch.setenv("HTTPS_PROXY", "http://host.invalid:3128")
    monkeypatch.setenv("LANG", "vi_VN.UTF-8")
    after = _harness(cfg).env(cfg, settings)
    assert after == before
    assert not ROLE_NAMES & set(after)
    assert not {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy"} & set(after)
    for value in after.values():
        assert "should-not-leak" not in value and "host.invalid" not in value
        assert str(tmp_path) not in value


# --- role and image --------------------------------------------------------------------


def test_the_env_role_is_gemini(tmp_path):
    _, cfg = _cfg(tmp_path)
    assert _harness(cfg).env_role == "gemini"


def test_the_worker_image_defaults_to_the_agy_image_not_the_vm_image(tmp_path):
    settings, cfg = _cfg(tmp_path)
    tag = _harness(cfg).image(cfg, settings.vm)
    assert tag == AGY_TAG
    assert tag != settings.vm.image_tag


def test_worker_image_overrides_the_agy_image(tmp_path):
    settings, cfg = _cfg(tmp_path, worker_image="subagent-agy:v2")
    assert _harness(cfg).image(cfg, settings.vm) == "subagent-agy:v2"


def test_the_default_agy_image_is_the_one_vm_build_makes():
    from subagent import vm_build

    specs = [s for s in vm_build.IMAGES if s.name == "agy"]
    assert len(specs) == 1
    assert specs[0].tag == AGY_TAG
    assert specs[0].containerfile == "Containerfile.agy"
    # The slot canary runs in the worker image, so the agy image must carry it.
    assert specs[0].needs_canary is True
