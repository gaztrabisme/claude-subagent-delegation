"""H11-PROD r3: replaces the suite-wide trace schema check with a plain collector (as tests/h11_prod)."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def trace_records():
    yield []


@pytest.fixture(params=["claude", "dsh"])
def driver(request):
    return request.param


@pytest.fixture
def make_rig(tmp_path, monkeypatch):
    from ._helpers import Rig

    rigs = []

    def make(driver, **kwargs):
        rigs.append(Rig(tmp_path, monkeypatch, driver, **kwargs))
        return rigs[-1]

    yield make
    for rig in rigs:
        rig.close()
