"""D5: verification commands may start with safe NAME=value assignments."""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, classify_bash, classify_verification
from subagent.verify import run_verification

from ..conftest import make_settings

BASE = ".venv/bin/python -m pytest -q"


def _v(cmd: str, ws: Path):
    return classify_verification(cmd, ws)


def test_baseline_remainder_is_allowed(tmp_path: Path):
    assert _v(BASE, tmp_path).action == ALLOW


@pytest.mark.parametrize("prefix", [
    "PYTHONPATH=src", "MYVAR=hello", "A=1 B=two", "FOO=a/b", "X=.", "X=src/sub",
    "LEVEL=a:b,c=d+e@f%g-h", "EMPTY=", "_x1=1",
])
def test_allowed_env_prefix(tmp_path: Path, prefix: str):
    v = _v(f"{prefix} {BASE}", tmp_path)
    assert v.action == ALLOW, v.reason


def test_remainder_still_classified(tmp_path: Path):
    assert _v("FOO=1 rm -rf x", tmp_path).action != ALLOW
    assert _v("FOO=1 sudo true", tmp_path).action != ALLOW
    assert _v("FOO=1 curl http://x", tmp_path).action != ALLOW


DENIED_NAMES = [
    "PATH", "IFS", "ENV", "BASH_ENV", "SHELLOPTS", "BASHOPTS", "PS4", "PROMPT_COMMAND",
    "CDPATH", "GLOBIGNORE", "HOME", "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES",
    "GIT_DIR", "GIT_SSH_COMMAND", "NODE_OPTIONS", "NODE_PATH", "PYTHONSTARTUP", "PYTHONHOME",
    "PERL5OPT", "PERL5LIB", "RUBYOPT", "RUBYLIB", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS",
    "HTTP_PROXY", "https_proxy", "ALL_PROXY", "no_proxy",
]


@pytest.mark.parametrize("name", DENIED_NAMES)
def test_denied_name_refused_and_named(tmp_path: Path, name: str):
    v = _v(f"{name}=1 {BASE}", tmp_path)
    assert v.action != ALLOW
    assert name in v.reason


def test_denied_name_after_allowed_one(tmp_path: Path):
    v = _v(f"OKVAR=1 LD_PRELOAD=x {BASE}", tmp_path)
    assert v.action != ALLOW
    assert "LD_PRELOAD" in v.reason


@pytest.mark.parametrize("value", [
    "'a b'", '"x"', "$HOME", "`id`", "a;b", "a|b", "a&b", "a<b", "a>b", "(x)", "a*", "a?",
    "~", "~/x", "!x", "{a,b}", "a\\b", "/etc", "/tmp/x", "../../etc", "a/../../..",
])
def test_bad_value_refused_and_named(tmp_path: Path, value: str):
    v = _v(f"MYVAR={value} {BASE}", tmp_path)
    assert v.action != ALLOW
    assert "MYVAR" in v.reason


def test_newline_value_refused(tmp_path: Path):
    v = _v(f"MYVAR=a\nb {BASE}", tmp_path)
    assert v.action != ALLOW


def test_absolute_path_inside_workspace_ok(tmp_path: Path):
    (tmp_path / "src").mkdir()
    v = _v(f"MYVAR={tmp_path}/src {BASE}", tmp_path)
    assert v.action == ALLOW, v.reason


@pytest.mark.parametrize("cmd", [
    'python -c "$(cat x)"', "echo `id`", 'MYVAR=1 python -c "$(cat x)"',
    f"{BASE} $(echo x)", f"MYVAR=1 {BASE} `id`", "MYVAR=$(id) true",
])
def test_substitution_refused(tmp_path: Path, cmd: str):
    assert _v(cmd, tmp_path).action != ALLOW


@pytest.mark.parametrize("cmd", [
    'python -c "$(cat x)"', 'MYVAR=1 python -c "$(cat x)"', "echo `id`",
])
def test_substitution_refusal_explains(tmp_path: Path, cmd: str):
    r = run_verification(cmd, tmp_path, make_settings(tmp_path))
    assert r.passed is False
    assert r.exit_code is None
    text = f"{r.reason}\n{r.output}".lower()
    assert "command substitution" in text
    assert "script" in text


def test_regressions_still_refused(tmp_path: Path):
    assert _v("rm -rf /", tmp_path).action != ALLOW
    assert _v("a | b", tmp_path).action != ALLOW
    assert _v("cd x && y", tmp_path).action != ALLOW


def test_no_assignment_unchanged(tmp_path: Path):
    for cmd in ["true", "pytest -q && ls", BASE, "sudo pytest", "sh check.sh"]:
        assert _v(cmd, tmp_path).action == classify_bash(cmd, tmp_path).action


def test_worker_bash_policy_unchanged(tmp_path: Path):
    assert classify_bash(f"MYVAR=1 {BASE}", tmp_path).action != ALLOW
    assert classify_bash("PYTHONPATH=src pytest -q", tmp_path).action != ALLOW


@pytest.mark.skipif(sys.platform != "darwin", reason="sandboxed verification runs on macOS")
def test_env_prefix_executes_with_variable_set(tmp_path: Path):
    (tmp_path / "check.sh").write_text('[ "$MYVAR" = hello ] || exit 7\nexit 0\n')
    settings = make_settings(tmp_path)
    ok = run_verification("MYVAR=hello bash check.sh", tmp_path, settings)
    assert ok.passed is True, (ok.reason, ok.output)
    assert ok.exit_code == 0
    bad = run_verification("MYVAR=nope bash check.sh", tmp_path, settings)
    assert bad.passed is False
    assert bad.exit_code == 7


def test_delegate_docstring_mentions_env_and_substitution():
    from subagent import mcp_server

    fn = mcp_server.delegate
    fn = getattr(fn, "fn", fn)
    doc = inspect.getdoc(fn) or ""
    assert "NAME=value" in doc
    assert "$(" in doc
