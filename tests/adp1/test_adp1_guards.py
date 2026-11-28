"""ADP-1 guards that already pass on current code. They stop an over-eager fix: a relay that
is never released leaks a listening port, and a registry's own shutdown must still end the
relays it took. Listed separately so the red count of the other files is unambiguous."""

from __future__ import annotations

import pytest

from subagent import adapter

from ._support import (
    FakeUpstream,
    HeldChild,
    make_registry,
    omlx_provider,
    relay_answers,
    wait_until,
)


@pytest.fixture(autouse=True)
def _clean_relays():
    adapter.shutdown()
    yield
    adapter.shutdown()


def test_guard_a_lone_registrys_shutdown_closes_its_own_relay(tmp_path, monkeypatch):
    with FakeUpstream() as up:
        reg = make_registry(tmp_path, monkeypatch, HeldChild, omlx_provider(up.url))
        agent = reg.create_agent("t", tmp_path, "omlx")
        agent.delegate("work", "true")
        assert wait_until(lambda: reg.spawned, 10)
        relay = reg.spawned[0].base
        assert relay_answers(relay)
        reg.shutdown()
        assert wait_until(lambda: not relay_answers(relay, timeout=1), 5), \
            "a registry's shutdown must release the relay it took"


def test_guard_two_agents_in_one_registry_share_the_same_relay(tmp_path, monkeypatch):
    with FakeUpstream() as up:
        reg = make_registry(tmp_path, monkeypatch, HeldChild,
                            omlx_provider(up.url, max_agents=2))
        try:
            for name in ("t1", "t2"):
                reg.create_agent(name, tmp_path, "omlx").delegate("work", "true")
            assert wait_until(lambda: len(reg.spawned) == 2, 10)
            assert reg.spawned[0].base == reg.spawned[1].base
        finally:
            reg.shutdown()
