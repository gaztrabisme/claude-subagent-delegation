"""images/subagent-dsh, the in-image entry script: it writes the model patch under DSH_HOME and
runs dsh headless with the prompt on stdin, with no guard, login or approval machinery
(SPEC section 6). Run here with a fake `dsh` on PATH; nothing is built or downloaded."""

from __future__ import annotations

import re
import stat
import subprocess
from pathlib import Path

import pytest

from .conftest import DSH_MODEL, GUARD_NAMES, IMAGES, ROLE_NAMES

ENTRY = IMAGES / "subagent-dsh"
DSH_ARGS_HEAD = ["--profile", "headless", "--patch"]
DSH_ARGS_TAIL = ["--json", "--approval-policy", "never", "--permission-mode",
                 "danger-full-access", "-"]

FAKE_DSH = """#!/bin/sh
printf '%s\\n' "$@" > "$P4D_OUT/args"
cat > "$P4D_OUT/stdin"
env > "$P4D_OUT/env"
prev=""
for a in "$@"; do
  if [ "$prev" = "--patch" ]; then
    cp "$a" "$P4D_OUT/patch.yml"
    printf '%s' "$a" > "$P4D_OUT/patch_path"
  fi
  prev="$a"
done
exit 5
"""


@pytest.fixture
def entry(tmp_path):
    assert ENTRY.is_file(), "images/subagent-dsh does not exist"
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    dsh = fakebin / "dsh"
    dsh.write_text(FAKE_DSH)
    dsh.chmod(0o755)
    out = tmp_path / "out"
    out.mkdir()
    work = tmp_path / "workspace"
    work.mkdir()
    # Neither exists yet, as on the fresh tmpfs.
    dsh_home = tmp_path / "tmpfs" / "dsh-home"
    home = tmp_path / "tmpfs" / "home"

    def call(*args: str, env: dict[str, str | None] | None = None):
        base: dict[str, str | None] = {
            "PATH": f"{fakebin}:/usr/bin:/bin", "HOME": str(home), "DSH_HOME": str(dsh_home),
            "P4D_OUT": str(out), "DEEPSEEK_API_KEY": "slot-token-for-test",
            "DEEPSEEK_BASE_URL": "http://10.77.1.1:8787", "LANG": "C.UTF-8", "TERM": "dumb",
        }
        merged = {k: v for k, v in {**base, **(env or {})}.items() if v is not None}
        return subprocess.run(["/bin/sh", str(ENTRY), *args], env=merged, cwd=work,
                              capture_output=True, text=True, timeout=30)

    call.out = out  # type: ignore[attr-defined]
    call.dsh_home = dsh_home  # type: ignore[attr-defined]
    call.work = work  # type: ignore[attr-defined]
    return call


def patch_lines(text: str) -> list[tuple[int, str]]:
    """(indent, stripped) per non-blank, non-comment line."""
    out = []
    for raw in text.splitlines():
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        out.append((len(raw) - len(raw.lstrip(" ")), raw.strip()))
    return out


def assert_model_patch(text: str, model: str) -> None:
    """Exactly one list item: id agent-default-model, config {provider deepseek-official,
    model <model>} (the host driver's `_model_patch` shape, L-DSH0 section 6)."""
    lines = patch_lines(text)
    assert [s for _, s in lines[:3]] == [
        "- id: agent-default-model", "config:", "provider: deepseek-official"], text
    assert len(lines) == 4, text
    assert lines[3][1] in (f"model: {model}", f'model: "{model}"', f"model: '{model}'"), text
    assert lines[0][0] < lines[1][0] < lines[2][0] == lines[3][0], text


# --- the dsh run -----------------------------------------------------------------------


def test_the_entry_script_is_an_executable_posix_shell_script():
    assert ENTRY.is_file(), "images/subagent-dsh does not exist"
    assert ENTRY.read_text(encoding="utf-8").splitlines()[0] in ("#!/bin/sh", "#!/usr/bin/env sh")
    assert ENTRY.stat().st_mode & stat.S_IXUSR


def test_it_runs_dsh_headless_with_one_model_patch_and_the_prompt_on_stdin(entry):
    proc = entry(DSH_MODEL, "review the diff")
    assert proc.returncode == 5, proc.stderr  # dsh's exit code is passed through
    args = (entry.out / "args").read_text().splitlines()
    assert args[:3] == DSH_ARGS_HEAD
    assert args[4:] == DSH_ARGS_TAIL
    assert args.count("--patch") == 1
    assert (entry.out / "stdin").read_text() == "review the diff"


def test_the_patch_is_a_private_file_under_dsh_home_naming_the_model(entry):
    proc = entry(DSH_MODEL, "x")
    assert proc.returncode == 5, proc.stderr
    patch = Path((entry.out / "patch_path").read_text())
    assert patch.is_absolute()
    home = entry.dsh_home.resolve()
    assert patch.resolve().is_relative_to(home), patch
    assert patch.resolve() != home
    assert_model_patch((entry.out / "patch.yml").read_text(), DSH_MODEL)
    assert stat.S_IMODE(patch.stat().st_mode) & 0o077 == 0, oct(patch.stat().st_mode)


def test_a_second_run_writes_the_new_model(entry):
    assert entry(DSH_MODEL, "x").returncode == 5
    assert entry("deepseek-flash", "y").returncode == 5
    assert_model_patch((entry.out / "patch.yml").read_text(), "deepseek-flash")


def test_the_prompt_reaches_stdin_byte_for_byte_and_is_never_run(entry):
    prompt = ("-x --patch /etc/passwd\n$(touch PWNED1)\n`touch PWNED2`\n"
              "\"dq\" 'sq' \\n %s %%\n\n")
    proc = entry(DSH_MODEL, prompt)
    assert proc.returncode == 5, proc.stderr
    assert (entry.out / "stdin").read_text() == prompt
    assert (entry.out / "args").read_text().splitlines()[4:] == DSH_ARGS_TAIL
    for name in ("PWNED1", "PWNED2"):
        assert not (entry.work / name).exists()
        assert not (entry.dsh_home / name).exists()


def test_the_route_values_and_key_pass_through_and_no_guard_value_is_set(entry):
    proc = entry(DSH_MODEL, "x")
    assert proc.returncode == 5, proc.stderr
    env = dict(line.split("=", 1) for line in (entry.out / "env").read_text().splitlines()
               if "=" in line)
    assert env["DEEPSEEK_API_KEY"] == "slot-token-for-test"
    assert env["DEEPSEEK_BASE_URL"] == "http://10.77.1.1:8787"
    assert not GUARD_NAMES & set(env)
    assert not [n for n in env if n.startswith("SUBAGENT_")]
    assert not {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"} & set(env)


# --- refusals --------------------------------------------------------------------------


def _not_started(entry) -> None:
    assert not (entry.out / "args").exists(), "dsh must not start"


def test_without_dsh_home_it_fails_and_does_not_start_dsh(entry):
    proc = entry(DSH_MODEL, "x", env={"DSH_HOME": None})
    assert proc.returncode != 0
    _not_started(entry)


@pytest.mark.parametrize("args", [(), (DSH_MODEL,)], ids=["none", "model-only"])
def test_without_a_model_and_a_prompt_it_fails_and_does_not_start_dsh(entry, args):
    proc = entry(*args)
    assert proc.returncode != 0
    _not_started(entry)


@pytest.mark.parametrize("model", [
    "", 'deep"seek', "deep seek", "-x", "$(id)", "deep\\seek", "deep\nseek", "a;b", "a'b",
    "a:b", "#a",
], ids=["empty", "dquote", "space", "flag", "subst", "backslash", "newline", "semicolon",
        "squote", "colon", "hash"])
def test_a_model_that_is_not_a_plain_name_is_refused_before_dsh(entry, model):
    proc = entry(model, "x")
    assert proc.returncode != 0
    _not_started(entry)


@pytest.mark.parametrize("model", ["deepseek-v4-pro", "deepseek-flash", "deepseek-v3.2",
                                   "DeepSeek_Chat"])
def test_plain_model_names_are_accepted(entry, model):
    proc = entry(model, "x")
    assert proc.returncode == 5, proc.stderr
    assert_model_patch((entry.out / "patch.yml").read_text(), model)


# --- the script text -------------------------------------------------------------------


def test_the_entry_script_sets_no_route_value_fetches_nothing_and_has_no_guard_or_login():
    body = ENTRY.read_text(encoding="utf-8")
    for name in sorted(ROLE_NAMES | GUARD_NAMES) + ["HTTPS_PROXY", "HTTP_PROXY"]:
        assert not re.search(rf"\b{name}=", body), name
    assert not re.search(r"\b(curl|wget|nc|python3?|node|npm|npx)\b", body)
    for word in ("dsh-guard", "SUBAGENT_", "login", "credentials", "deepseek-account",
                 "sandbox-exec", "--session-id"):
        assert word not in body, word
    assert "deepseek-official" in body
    assert "danger-full-access" in body
