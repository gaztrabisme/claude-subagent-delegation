"""H11-PROD fixtures: the envelope and graph trace kinds are not in the locked run schema, so the
suite-wide schema check (tests/conftest.py trace_records) is replaced by a plain collector, as in tests/e1."""

from __future__ import annotations

import pytest

from ._helpers import Rig


@pytest.fixture(autouse=True)
def trace_records():
    yield []


@pytest.fixture(params=["claude", "dsh", "antigravity"])
def driver(request):
    return request.param


@pytest.fixture
def make_rig(tmp_path, monkeypatch):
    rigs: list[Rig] = []

    def make(driver: str, **kwargs) -> Rig:
        rig = Rig(tmp_path, monkeypatch, driver, **kwargs)
        rigs.append(rig)
        return rig

    yield make
    for rig in rigs:
        rig.close()
