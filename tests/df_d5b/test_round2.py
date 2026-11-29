"""D5 round 2: fixes for the security review findings (path segments, command word, deny set)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, classify_verification

BASE = ".venv/bin/python -m pytest -q"


def _v(cmd: str, ws: Path):
    return classify_verification(cmd, ws)


# 1. every :/=/,-separated segment of a value is checked

@pytest.mark.parametrize("name,value", [
    ("PYTHONPATH", ".:/tmp/evil"),
    ("X", "-toolexec=/bin/sh"),
    ("PYTHONPATH", ".."),
    ("X", "a/../.."),
    ("X", "-v"),
    ("X", "a:/etc"),
    ("X", "k=/etc/passwd"),
    ("X", "a,/tmp/x"),
    ("X", "src:.."),
])
def test_value_segments_refused_and_named(tmp_path: Path, name: str, value: str):
    v = _v(f"{name}={value} {BASE}", tmp_path)
    assert v.action != ALLOW
    assert name in v.reason


def test_value_symlink_escape_refused(tmp_path: Path):
    ws = tmp_path / "ws"
    out = tmp_path / "out" / "deep"
    ws.mkdir()
    out.mkdir(parents=True)
    os.symlink(out, ws / "link")
    v = _v(f"X=link/../.. {BASE}", ws)
    assert v.action != ALLOW
    assert "X" in v.reason


@pytest.mark.parametrize("prefix", ["PYTHONPATH=src:tests", "PYTHONPATH=.", "X=src/sub"])
def test_value_segments_still_allowed(tmp_path: Path, prefix: str):
    v = _v(f"{prefix} {BASE}", tmp_path)
    assert v.action == ALLOW, v.reason


# 2. a command word must follow the assignments

@pytest.mark.parametrize("cmd", [
    "FOO=1 ;",
    "FOO=1 ; rg x",
    "FOO=1 && cmd",
    "FOO=1 || cmd",
    "FOO=1 | cmd",
    "FOO=1",
    "FOO=1 export CI=1",
    "FOO=1 ( x )",
])
def test_command_must_follow_assignments(tmp_path: Path, cmd: str):
    v = _v(cmd, tmp_path)
    assert v.action != ALLOW
    reason = v.reason.lower()
    assert "command" in reason
    assert "follow" in reason


def test_newline_after_assignment_refused(tmp_path: Path):
    assert _v("FOO=1\n cmd", tmp_path).action != ALLOW
    assert _v("FOO=1 \n cmd", tmp_path).action != ALLOW


def test_multiple_assignments_then_baseline_allowed(tmp_path: Path):
    v = _v(f"FOO=1 BAR=2 {BASE}", tmp_path)
    assert v.action == ALLOW, v.reason


# 3. extended deny set

DENIED_NAMES_R2 = [
    "GOFLAGS", "MAKEFLAGS", "MFLAGS", "RUSTC_WRAPPER", "RUSTFLAGS", "CARGO_HOME",
    "CARGO_TARGET_DIR", "CARGO_BUILD_RUSTC_WRAPPER", "CARGO_X", "PYTEST_ADDOPTS",
    "PYTEST_PLUGINS", "JDK_JAVA_OPTIONS", "GRADLE_OPTS", "GRADLE_USER_HOME", "UV_PYTHON",
    "UV_INDEX_URL", "PYTHONUSERBASE", "PYTHONWARNINGS", "PYTHONPYCACHEPREFIX",
    "PYTHONBREAKPOINT", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
    "RIPGREP_CONFIG_PATH", "OPENSSL_CONF", "TMPDIR", "SHELL", "PAGER", "EDITOR", "VISUAL",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS", "npm_config_script_shell", "NPM_CONFIG_PREFIX",
    "Npm_Config_registry", "BASH_FUNC_x", "BASH_FUNC_foo",
]


@pytest.mark.parametrize("name", DENIED_NAMES_R2)
def test_extended_denied_name_refused_and_named(tmp_path: Path, name: str):
    v = _v(f"{name}=1 {BASE}", tmp_path)
    assert v.action != ALLOW
    assert name in v.reason


@pytest.mark.parametrize("name", [
    "MYVAR", "CI", "NODE_ENV", "TZ", "LANG", "LC_ALL", "PYTHONDONTWRITEBYTECODE",
    "PYTHONHASHSEED", "FOO", "A", "B", "X",
])
def test_ordinary_names_still_allowed(tmp_path: Path, name: str):
    v = _v(f"{name}=1 {BASE}", tmp_path)
    assert v.action == ALLOW, v.reason
