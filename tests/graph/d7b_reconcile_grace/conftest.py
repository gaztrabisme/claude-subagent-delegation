"""D7b fixtures: reuse the c_admission Stack, but stamp accounts with the same injected clock."""

from __future__ import annotations

import pytest

from tests.graph.c_admission.conftest import Stack


@pytest.fixture
def stack(tmp_path) -> Stack:
    st = Stack(tmp_path, {"a": 1})
    st.ledger.clock = st.clock  # created_at comes from the injected clock too
    return st
