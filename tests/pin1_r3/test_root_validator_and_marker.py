"""Default root, validator, served-commit reader, neutral docs (REVIEW-PIN1-deepseek-r1 2, 4, 5, 6)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .conftest import (
    COMMIT,
    LAUNCHER,
    OTHER_COMMIT,
    install_stubs,
    pin_for,
    record,
    run,
)

REPO = Path(__file__).resolve().parents[2]


def settings_root(home: Path, monkeypatch) -> Path:
    """Where `subagent promote` writes: Settings.session_root with this HOME and no override."""
    from subagent import config

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SUBAGENT_SESSION_ROOT", raising=False)
    empty = home / "project"
    empty.mkdir(exist_ok=True)
    return Path(config.load(empty).session_root)


def pin_at(root: Path, commit: str = COMMIT) -> None:
    root.mkdir(parents=True, exist_ok=True)
    install_stubs(root, commit)
    (root / "served.json").write_text(json.dumps(pin_for(root, commit)))


def test_the_default_root_is_the_one_promote_writes_to(env, monkeypatch):
    root = settings_root(env.home, monkeypatch)
    pin_at(root)
    r = run(env, use_root_env=False)
    assert r.returncode == 0, r.stderr
    assert record(env)["COMMIT"] == [COMMIT]


def test_a_stale_pin_under_the_old_default_is_never_used(env, monkeypatch):
    root = settings_root(env.home, monkeypatch)
    pin_at(root, COMMIT)
    pin_at(env.home / ".subagent-mcp" / "sessions", OTHER_COMMIT)
    r = run(env, use_root_env=False)
    assert r.returncode == 0, r.stderr
    assert record(env)["COMMIT"] == [COMMIT]


def test_nothing_at_the_settings_root_means_refused_even_with_an_old_root_pin(env, monkeypatch):
    settings_root(env.home, monkeypatch)
    pin_at(env.home / ".subagent-mcp" / "sessions", COMMIT)
    r = run(env, use_root_env=False)
    assert r.returncode == 78, (r.returncode, r.stderr)
    assert not env.record.exists()


def test_the_author_specific_root_is_not_in_the_launcher():
    assert ".subagent-mcp" not in LAUNCHER.read_text()


def test_the_validator_python_is_never_looked_up_on_path():
    text = LAUNCHER.read_text()
    assert "command -v" not in text
    assert "which " not in text
    assert "/usr/bin/python3" in text


@pytest.mark.parametrize("spec", ["tests/pin1/SPEC.md", "tests/pin1_r2/SPEC.md"])
def test_specs_carry_no_author_home_paths(spec):
    text = (REPO / spec).read_text()
    for needle in ("~/Documents/", "/Users/", "agent-capabilities/bin"):
        assert needle not in text, f"{spec} names {needle}"


# --- the served commit is checkable ---------------------------------------------------------


def test_running_commit_reads_the_marker():
    from subagent.promote import running_commit

    assert running_commit({"SUBAGENT_SERVED_COMMIT": COMMIT}) == COMMIT
    assert running_commit({}) is None
    for bad in ("", "xyz", COMMIT.upper(), COMMIT[:-1], COMMIT + "0", COMMIT + "\n"):
        assert running_commit({"SUBAGENT_SERVED_COMMIT": bad}) is None


def test_served_status_reports_a_server_running_older_code(tmp_path, monkeypatch):
    from subagent import config, promote

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "p").mkdir()
    settings = config.load(tmp_path / "p")
    root = Path(settings.session_root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "served.json").write_text(json.dumps(pin_for(root, OTHER_COMMIT)))
    stale = promote.served_status(settings, {"SUBAGENT_SERVED_COMMIT": COMMIT})
    assert stale == {"served": OTHER_COMMIT, "running": COMMIT, "stale": True}
    fresh = promote.served_status(settings, {"SUBAGENT_SERVED_COMMIT": OTHER_COMMIT})
    assert fresh == {"served": OTHER_COMMIT, "running": OTHER_COMMIT, "stale": False}
    unmarked = promote.served_status(settings, {})
    assert unmarked["running"] is None and unmarked["served"] == OTHER_COMMIT
    assert unmarked["stale"] is True  # a server that cannot name its commit is not known fresh


def test_served_status_without_a_pin(tmp_path, monkeypatch):
    from subagent import config, promote

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "p").mkdir()
    settings = config.load(tmp_path / "p")
    out = promote.served_status(settings, {"SUBAGENT_SERVED_COMMIT": COMMIT})
    assert out["served"] is None and out["running"] == COMMIT


def test_the_server_reports_the_served_status():
    text = (REPO / "src" / "subagent" / "mcp_server.py").read_text()
    assert "served_status(" in text
