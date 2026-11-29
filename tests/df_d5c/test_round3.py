"""D5 round 3: plain command word, @ + % value prefixes, more denied names."""
from __future__ import annotations

from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, classify_verification

BASE = ".venv/bin/python -m pytest -q"


def _v(cmd: str, ws: Path):
    return classify_verification(cmd, ws)


# 1. the first word after the assignments is a plain command word (raw text)

@pytest.mark.parametrize("cmd", [
    "FOO=1 \\\n; x",
    "FOO=1 \\\n|| pytest -q",
    'FOO=1 "export" CI=1 ; rg x',
    "FOO=1 'export' A=1",
    "FOO=1 \\export A=1",
    'FOO=1 "pytest" -q',
])
def test_command_word_must_be_plain(tmp_path: Path, cmd: str):
    v = _v(cmd, tmp_path)
    assert v.action != ALLOW
    reason = v.reason.lower()
    assert "plain command word" in reason
    assert "follow" in reason


def test_plain_command_word_still_allowed(tmp_path: Path):
    v = _v(f"FOO=1 {BASE}", tmp_path)
    assert v.action == ALLOW, v.reason


# 2. values with leading @ + % followed by a path

@pytest.mark.parametrize("name,value", [
    ("FOO", "@/etc/passwd"),
    ("FOO", "+/tmp/evil"),
    ("FOO", "%/etc/x"),
    ("FOO", "a:@/etc"),
])
def test_prefixed_path_value_refused_and_named(tmp_path: Path, name: str, value: str):
    v = _v(f"{name}={value} {BASE}", tmp_path)
    assert v.action != ALLOW
    assert name in v.reason


@pytest.mark.parametrize("prefix", ["FOO=a@b", "PYTHONPATH=src"])
def test_plain_values_still_allowed(tmp_path: Path, prefix: str):
    v = _v(f"{prefix} {BASE}", tmp_path)
    assert v.action == ALLOW, v.reason


# 3. extra denied names

DENIED_NAMES_R3 = [
    "GOENV", "GOWORK", "GOPATH", "GOROOT", "RUSTC", "RUSTC_WORKSPACE_WRAPPER", "RUSTDOC",
    "GNUMAKEFLAGS", "MAKESHELL", "CC", "CXX", "TOX_CONF", "TOX_OVERRIDE",
    "OPENSSL_MODULES", "OPENSSL_ENGINES", "PYTHONPLATLIBDIR", "VIRTUAL_ENV", "MANPAGER",
    "GCONV_PATH", "SHINIT", "ZDOTDIR", "PNPM_HOME", "BASH_XTRACEFD", "LOCPATH", "NLSPATH",
    "MALLOC_CONF",
]


@pytest.mark.parametrize("name", DENIED_NAMES_R3)
def test_r3_denied_name_refused_and_named(tmp_path: Path, name: str):
    v = _v(f"{name}=1 {BASE}", tmp_path)
    assert v.action != ALLOW
    assert name in v.reason


@pytest.mark.parametrize("name", [
    "MYVAR", "CI", "NODE_ENV", "TZ", "LANG", "LC_ALL", "PYTHONDONTWRITEBYTECODE",
    "PYTHONHASHSEED", "FOO", "A", "B", "X",
])
def test_r3_ordinary_names_still_allowed(tmp_path: Path, name: str):
    v = _v(f"{name}=1 {BASE}", tmp_path)
    assert v.action == ALLOW, v.reason
