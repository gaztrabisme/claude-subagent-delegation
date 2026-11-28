"""ADP-1 (PMD-53): adapter relays are module-global (`adapter._proxies`), and every
`Registry.shutdown()` calls `adapter.shutdown()`, which stops all of them. One registry's
shutdown (a lane probe, `doctor --prompt`, a second in-process server) therefore closes the
relay of every other live adapter run; its next request is refused.

Required behaviour: a relay is released only by the holders that took it. A registry's
shutdown ends the relays that registry took, and a relay shared by two holders stays up
until the last one lets go. Offline: fake upstream on loopback, in-process children."""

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


def _start(tmp_path, monkeypatch, name: str, upstream_url: str):
    """A registry with one running agent on the adapter lane; returns (registry, relay url)."""
    root = tmp_path / name
    root.mkdir()
    reg = make_registry(root, monkeypatch, HeldChild, omlx_provider(upstream_url, max_agents=2))
    agent = reg.create_agent("t", root, "omlx")
    run = agent.delegate("work", "true")
    assert wait_until(lambda: reg.spawned, 10), f"no child spawned: {run.state} {run.error}"
    relay = reg.spawned[0].base
    assert relay and relay != upstream_url, "the child must be given the relay, not the upstream"
    assert relay_answers(relay), "relay must answer while its run is live"
    return reg, relay


def test_a_second_registry_shutting_down_does_not_close_the_first_ones_relay(
        tmp_path, monkeypatch):
    # Different upstreams, so two distinct relays: nothing is shared, and still one dies.
    with FakeUpstream() as up_a, FakeUpstream() as up_b:
        reg_a, relay_a = _start(tmp_path, monkeypatch, "a", up_a.url)
        reg_b, relay_b = _start(tmp_path, monkeypatch, "b", up_b.url)
        assert relay_a != relay_b
        try:
            reg_b.shutdown()
            assert relay_answers(relay_a), "registry B's shutdown closed registry A's relay"
        finally:
            reg_a.shutdown()


def test_a_registry_that_never_took_a_relay_cannot_close_anothers(tmp_path, monkeypatch):
    # The probe case: a server or doctor --prompt registry with no adapter run of its own.
    with FakeUpstream() as up:
        reg_a, relay_a = _start(tmp_path, monkeypatch, "a", up.url)
        probe_root = tmp_path / "probe"
        probe_root.mkdir()
        probe = make_registry(probe_root, monkeypatch, HeldChild, omlx_provider(up.url))
        try:
            probe.shutdown()
            assert relay_answers(relay_a), "an idle registry's shutdown closed a live relay"
        finally:
            reg_a.shutdown()


def test_two_registries_on_one_provider_share_one_relay_until_the_last_lets_go(
        tmp_path, monkeypatch):
    with FakeUpstream() as up:
        reg_a, relay_a = _start(tmp_path, monkeypatch, "a", up.url)
        reg_b, relay_b = _start(tmp_path, monkeypatch, "b", up.url)
        assert relay_a == relay_b, "one (adapter, upstream) pair has one relay"
        try:
            reg_a.shutdown()
            assert relay_answers(relay_b), "first holder's release closed a relay still in use"
            reg_b.shutdown()
            assert wait_until(lambda: not relay_answers(relay_b, timeout=1), 5), \
                "relay still open after its last holder released it"
        finally:
            reg_a.shutdown()
            reg_b.shutdown()


def test_shutdown_order_does_not_matter_for_a_shared_relay(tmp_path, monkeypatch):
    with FakeUpstream() as up:
        reg_a, relay_a = _start(tmp_path, monkeypatch, "a", up.url)
        reg_b, relay_b = _start(tmp_path, monkeypatch, "b", up.url)
        try:
            reg_b.shutdown()
            assert relay_answers(relay_a), "second holder's release closed a relay still in use"
        finally:
            reg_a.shutdown()
            reg_b.shutdown()


def test_a_new_run_after_a_neighbours_shutdown_still_gets_a_working_relay(
        tmp_path, monkeypatch):
    with FakeUpstream() as up:
        reg_a, relay_a = _start(tmp_path, monkeypatch, "a", up.url)
        reg_b, _ = _start(tmp_path, monkeypatch, "b", up.url)
        try:
            reg_b.shutdown()
            # A second agent in registry A takes the relay again and it must answer.
            agent = reg_a.create_agent("t2", tmp_path / "a", "omlx")
            agent.delegate("work", "true")
            assert wait_until(lambda: len(reg_a.spawned) >= 2, 10)
            assert relay_answers(reg_a.spawned[1].base)
            assert relay_answers(relay_a)
        finally:
            reg_a.shutdown()
