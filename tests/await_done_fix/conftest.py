"""Fixture for the await-done-fix tests: the locked await_done harness, re-exported."""

from ..await_done._support import harness  # noqa: F401 - pytest fixture
