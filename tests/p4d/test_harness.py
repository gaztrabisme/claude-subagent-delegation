"""The dsh entry of `container_driver.harness_for`: argv, env, env role, image and the
role-to-proxy options (SPEC sections 1 and 2)."""

from __future__ import annotations

import dataclasses
import subprocess
from pathlib import Path

import pytest

from tests.conftest import make_settings

from .conftest import (
    API_KEY_HEADER,
    DSH_MODEL,
    DSH_TAG,
    GUARD_NAMES,
    IMAGES,
    KEY_ENV,
    ROLE_NAMES,
    WORKER_PATH,
    dsh_table,
)

NAME = "ds"


def _cfg(tmp_path, **over):
    settings = make_settings(tmp_path, providers={NAME: dsh_table(**over)})
    return settings, settings.provider(NAME)


def _harness(cfg):
    from subagent import container_driver as cd

    return cd.harness_for(cfg)


# --- argv ------------------------------------------------------------------------------


def test_argv_is_the_entry_script_with_the_model_and_the_prompt(tmp_path):
    settings, cfg = _cfg(tmp_path)
    argv = _harness(cfg).argv(cfg, settings, "review the diff", DSH_MODEL)
    assert argv == ["subagent-dsh", DSH_MODEL, "review the diff"]


def test_without_a_model_argument_the_lane_model_is_used(tmp_path):
    settings, cfg = _cfg(tmp_path)
    for model in ("", None):
        argv = _harness(cfg).argv(cfg, settings, "x", model)
        assert argv == ["subagent-dsh", DSH_MODEL, "x"]


def test_a_model_argument_overrides_the_lane_model(tmp_path):
    settings, cfg = _cfg(tmp_path)
    argv = _harness(cfg).argv(cfg, settings, "x", "deepseek-flash")
    assert argv == ["subagent-dsh", "deepseek-flash", "x"]


def test_with_no_model_anywhere_argv_is_refused(tmp_path):
    settings, cfg = _cfg(tmp_path)
    bare = dataclasses.replace(cfg, model="")
    with pytest.raises(ValueError):
        _harness(bare).argv(bare, settings, "x", "")


@pytest.mark.parametrize("model", [
    'deep"seek', "deep seek", "-x", "$(id)", "deep\\seek", "deep\nseek", "a;b", "a'b",
    "a:b", "#a", "a/b",
], ids=["dquote", "space", "flag", "subst", "backslash", "newline", "semicolon", "squote",
        "colon", "hash", "slash"])
def test_a_model_that_is_not_a_plain_name_is_refused(tmp_path, model):
    """The model is written into a YAML patch in the VM: only [A-Za-z0-9][A-Za-z0-9._-]*."""
    settings, cfg = _cfg(tmp_path)
    with pytest.raises(ValueError):
        _harness(cfg).argv(cfg, settings, "x", model)


@pytest.mark.parametrize("model", ["deepseek-v4-pro", "deepseek-flash", "deepseek-v3.2",
                                   "DeepSeek_Chat"])
def test_plain_model_names_are_accepted(tmp_path, model):
    settings, cfg = _cfg(tmp_path)
    assert _harness(cfg).argv(cfg, settings, "x", model)[1] == model


def test_the_prompt_is_one_argument_unchanged(tmp_path):
    settings, cfg = _cfg(tmp_path)
    prompt = "-x --patch /etc/passwd\n$(touch PWNED) 'q' \"dq\"\n"
    argv = _harness(cfg).argv(cfg, settings, prompt, DSH_MODEL)
    assert argv[-1] == prompt
    assert len(argv) == 3


@pytest.mark.parametrize("over", [{}, {"effort": "high"}, {"thinking": "low"}],
                         ids=["plain", "effort", "thinking"])
def test_max_steps_and_lane_options_change_nothing(tmp_path, over):
    settings, cfg = _cfg(tmp_path, **over)
    harness = _harness(cfg)
    assert harness.argv(cfg, settings, "x", DSH_MODEL, max_steps=3) == [
        "subagent-dsh", DSH_MODEL, "x"]


def test_resume_is_refused_because_no_session_survives_the_container(tmp_path):
    """Sessions live under DSH_HOME on the run's tmpfs. A `--session-id` for a session that is
    not there must never silently start a fresh conversation: the argv is refused instead."""
    settings, cfg = _cfg(tmp_path)
    with pytest.raises(ValueError):
        _harness(cfg).argv(cfg, settings, "next", DSH_MODEL, resume="session-1")


def test_argv_names_no_host_binary_path_guard_or_login(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "hosthome"))
    settings, cfg = _cfg(tmp_path)
    argv = _harness(cfg).argv(cfg, settings, "x", DSH_MODEL)
    assert argv[0] == "subagent-dsh"
    joined = "\n".join(argv)
    for bad in ("/nonexistent/host-dsh", str(tmp_path), str(Path.home()), "/Users/",
                "--patch", "dsh-guard", "login", "credentials", "deepseek-account",
                "approval", "sandbox-exec", str(settings.session_root)):
        assert bad not in joined, bad


# --- env -------------------------------------------------------------------------------


def test_env_is_path_home_dsh_home_lang_term_with_homes_under_tmp(tmp_path):
    settings, cfg = _cfg(tmp_path)
    env = _harness(cfg).env(cfg, settings)
    assert set(env) == {"PATH", "HOME", "DSH_HOME", "LANG", "TERM"}
    assert env["PATH"] == WORKER_PATH
    assert env["LANG"] == "C.UTF-8"
    assert env["TERM"] == "dumb"
    for name in ("HOME", "DSH_HOME"):
        value = env[name]
        assert value.startswith("/tmp/") and len(value) > len("/tmp/"), (name, value)
        assert ".." not in value.split("/"), (name, value)


def test_env_does_not_follow_the_host_environment(tmp_path, monkeypatch):
    settings, cfg = _cfg(tmp_path)
    before = _harness(cfg).env(cfg, settings)
    monkeypatch.setenv("HOME", str(tmp_path / "hosthome"))
    monkeypatch.setenv("PATH", f"{tmp_path}/bin:/opt/homebrew/bin:/usr/bin:/bin")
    monkeypatch.setenv(KEY_ENV, "FAKE-host-value-should-not-leak")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "FAKE-host-deepseek-should-not-leak")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://host.invalid")
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "host-dsh-home"))
    monkeypatch.setenv("DSH_OWNER_HOME", str(tmp_path / "owner-dsh"))
    monkeypatch.setenv("HTTPS_PROXY", "http://host.invalid:3128")
    monkeypatch.setenv("LANG", "vi_VN.UTF-8")
    after = _harness(cfg).env(cfg, settings)
    assert after == before
    assert not ROLE_NAMES & set(after)
    assert not GUARD_NAMES & set(after)
    assert not [n for n in after if n.startswith("SUBAGENT_")]
    assert not {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy",
                "TMPDIR"} & set(after)
    for value in after.values():
        assert "should-not-leak" not in value and "host.invalid" not in value
        assert str(tmp_path) not in value


# --- role, image and proxy options -----------------------------------------------------


def test_the_env_role_is_deepseek(tmp_path):
    _, cfg = _cfg(tmp_path)
    assert _harness(cfg).env_role == "deepseek"


def test_the_worker_image_defaults_to_the_dsh_image_not_the_vm_image(tmp_path):
    settings, cfg = _cfg(tmp_path)
    tag = _harness(cfg).image(cfg, settings.vm)
    assert tag == DSH_TAG
    assert tag != settings.vm.image_tag


def test_worker_image_overrides_the_dsh_image(tmp_path):
    settings, cfg = _cfg(tmp_path, worker_image="subagent-dsh:v2")
    assert _harness(cfg).image(cfg, settings.vm) == "subagent-dsh:v2"


def test_the_default_dsh_image_is_the_one_vm_build_makes_on_request_only():
    from subagent import vm_build

    specs = [s for s in vm_build.IMAGES if s.name == "dsh"]
    assert len(specs) == 1
    (spec,) = specs
    assert spec.tag == DSH_TAG
    assert spec.containerfile == "Containerfile.dsh"
    # The slot canary runs in the worker image, so the dsh image must carry it.
    assert spec.needs_canary is True
    assert spec.default is False


def test_the_deepseek_role_reads_its_slot_token_from_x_api_key():
    from subagent import container_driver as cd

    assert cd.proxy_kwargs("deepseek") == {**cd.PROXY_CAPS, "api_key_header": API_KEY_HEADER}


def test_the_other_roles_keep_their_proxy_options():
    from subagent import container_driver as cd

    assert cd.proxy_kwargs("anthropic") == cd.PROXY_CAPS
    assert cd.proxy_kwargs("gemini") == {**cd.PROXY_CAPS, "api_key_header": "x-goog-api-key"}


# --- the argv runs the entry script as intended ----------------------------------------


FAKE_DSH = """#!/bin/sh
printf '%s\\n' "$@" > "$P4D_OUT/args"
cat > "$P4D_OUT/stdin"
exit 0
"""


def test_the_harness_argv_drives_the_entry_script_end_to_end(tmp_path):
    """argv[1:] given to images/subagent-dsh (with a fake dsh) puts the prompt on dsh's stdin."""
    entry = IMAGES / "subagent-dsh"
    assert entry.is_file(), "images/subagent-dsh does not exist"
    settings, cfg = _cfg(tmp_path)
    prompt = "line one\n-x $(touch PWNED)\n"
    argv = _harness(cfg).argv(cfg, settings, prompt, DSH_MODEL)
    env = _harness(cfg).env(cfg, settings)
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "dsh").write_text(FAKE_DSH)
    (fakebin / "dsh").chmod(0o755)
    out = tmp_path / "out"
    out.mkdir()
    run_env = {
        "PATH": f"{fakebin}:/usr/bin:/bin",
        "HOME": str(tmp_path / "tmpfs" / "home"),
        "DSH_HOME": str(tmp_path / "tmpfs" / env["DSH_HOME"].strip("/").replace("/", "_")),
        "P4D_OUT": str(out),
    }
    proc = subprocess.run(["/bin/sh", str(entry), *argv[1:]], env=run_env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert (out / "stdin").read_text() == prompt
    assert not (tmp_path / "PWNED").exists()
