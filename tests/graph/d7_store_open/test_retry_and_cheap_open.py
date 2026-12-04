"""The WAL switch is retried with bounded backoff, and skipped when the file is already WAL.

Contract names: `subagent.graph.store.BUSY_TIMEOUT_S` bounds the retries (the tests lower it);
connections come from `Store._connect()`, which the tests wrap.
"""

from __future__ import annotations

import re
import sqlite3
import time

import pytest

from subagent.graph import store as store_module
from subagent.graph.store import Store

SWITCH = re.compile(r"journal_mode\s*=", re.I)


class Proxy:
    """A connection whose WAL switch raises 'database is locked' while `budget['left']` > 0."""

    def __init__(self, conn, budget):
        self._conn, self._budget = conn, budget

    def execute(self, sql, *args):
        if SWITCH.search(sql):
            self._budget["switches"] += 1
            if self._budget["left"] is None or self._budget["left"] > 0:
                if self._budget["left"] is not None:
                    self._budget["left"] -= 1
                raise sqlite3.OperationalError("database is locked")
        return self._conn.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def wrap(monkeypatch, left):
    budget = {"left": left, "switches": 0}
    real = Store._connect

    def connect(self):
        return Proxy(real(self), budget)

    monkeypatch.setattr(Store, "_connect", connect)
    return budget


def test_a_transient_lock_on_the_wal_switch_is_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(store_module, "BUSY_TIMEOUT_S", 5.0)
    budget = wrap(monkeypatch, 3)
    store = Store(tmp_path / "s" / "graph.sqlite3")
    assert budget["switches"] >= 4, budget
    monkeypatch.undo()
    conn = sqlite3.connect(str(store.path))
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    conn.close()
    assert store.schema_version == max(store_module.MIGRATIONS)


def test_a_lock_that_never_clears_raises_within_the_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(store_module, "BUSY_TIMEOUT_S", 0.6)
    budget = wrap(monkeypatch, None)
    started = time.monotonic()
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        Store(tmp_path / "s" / "graph.sqlite3")
    elapsed = time.monotonic() - started
    assert elapsed < 10.0, f"took {elapsed:.1f}s: the retry is not bounded"
    assert elapsed >= 0.3, f"gave up after {elapsed:.2f}s: no real retrying"
    assert budget["switches"] >= 3, budget


def test_other_errors_are_not_retried(tmp_path, monkeypatch):
    budget = {"n": 0}
    real = Store._connect

    class Broken(Proxy):
        def execute(self, sql, *args):
            if SWITCH.search(sql):
                budget["n"] += 1
                raise sqlite3.OperationalError("disk I/O error")
            return self._conn.execute(sql, *args)

    monkeypatch.setattr(Store, "_connect", lambda self: Broken(real(self), {}))
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        Store(tmp_path / "s" / "graph.sqlite3")
    assert budget["n"] == 1


def test_an_already_wal_database_does_not_try_the_switch_again(tmp_path, monkeypatch):
    path = tmp_path / "s" / "graph.sqlite3"
    Store(path)
    budget = wrap(monkeypatch, 0)
    again = Store(path)
    assert budget["switches"] == 0, "re-opening a WAL file must not issue the journal_mode switch"
    assert again.schema_version == max(store_module.MIGRATIONS)


def test_a_wal_file_opens_even_when_the_switch_would_always_fail(tmp_path, monkeypatch):
    path = tmp_path / "s" / "graph.sqlite3"
    Store(path)
    monkeypatch.setattr(store_module, "BUSY_TIMEOUT_S", 0.5)
    wrap(monkeypatch, None)
    assert Store(path).schema_version == max(store_module.MIGRATIONS)


def test_the_migration_is_still_one_immediate_transaction(tmp_path, monkeypatch):
    seen = []
    real = Store._connect

    class Spy(Proxy):
        def execute(self, sql, *args):
            seen.append(sql.strip().split("\n")[0][:40])
            return self._conn.execute(sql, *args)

    monkeypatch.setattr(Store, "_connect", lambda self: Spy(real(self), {}))
    Store(tmp_path / "s" / "graph.sqlite3")
    assert seen.count("BEGIN IMMEDIATE") == 1
    assert seen.count("COMMIT") == 1
    first, last = seen.index("BEGIN IMMEDIATE"), seen.index("COMMIT")
    assert not [s for s in seen[first:last] if s.upper().startswith("PRAGMA JOURNAL_MODE")]
