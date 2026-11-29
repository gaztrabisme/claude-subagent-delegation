"""D5 round 3b: GO[A-Z]*, PIP_, CONDA_, JAVA_ and a few more names are denied."""
from __future__ import annotations

from pathlib import Path

import pytest

from subagent.guard.classify import ALLOW, classify_verification

BASE = ".venv/bin/python -m pytest -q"


@pytest.mark.parametrize("name", [
    "GOPROXY", "GOSUMDB", "GOMODCACHE", "GOPRIVATE", "GOBIN", "GOCACHE", "GOFLAGS",
    "PIP_CONFIG_FILE", "PIP_INDEX_URL", "PIP_X",
    "CONDA_PREFIX", "CONDA_X",
    "JAVA_HOME", "JAVA_X",
    "LESSOPEN", "LESSCLOSE", "SSH_AUTH_SOCK", "SSH_ASKPASS", "DISPLAY",
])
def test_denied_name_refused_and_named(tmp_path: Path, name: str):
    v = classify_verification(f"{name}=1 {BASE}", tmp_path)
    assert v.action != ALLOW
    assert name in v.reason


@pytest.mark.parametrize("name", ["MYVAR", "CI", "TZ", "GREETING"])
def test_ordinary_names_still_allowed(tmp_path: Path, name: str):
    v = classify_verification(f"{name}=1 {BASE}", tmp_path)
    assert v.action == ALLOW, v.reason
