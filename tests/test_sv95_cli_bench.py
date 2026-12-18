"""SV-95 (callers): nothing the tool itself writes puts owner-only keys in a project layer."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from subagent import config
from subagent.cli import main

ROOT = Path(__file__).resolve().parents[1]


def _user_layer(tmp_path: Path, monkeypatch) -> Path:
    xdg = tmp_path / "xdg"
    (xdg / "subagent").mkdir(parents=True)
    path = xdg / "subagent" / "config.toml"
    path.write_text("", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)
    return path


def test_sv95_provider_add_project_is_refused_and_writes_nothing(tmp_path, monkeypatch, capsys):
    user = _user_layer(tmp_path, monkeypatch)
    root = tmp_path / "project"
    root.mkdir()
    code = main(["--root", str(root), "provider", "add", "local-copy", "--from", "omlx",
                 "--project"])
    assert code != 0
    assert not (root / ".subagent" / "config.toml").exists()
    assert user.read_text(encoding="utf-8") == ""
    assert "owner-only" in capsys.readouterr().err


def test_sv95_provider_add_without_project_still_writes_the_user_layer(tmp_path, monkeypatch):
    user = _user_layer(tmp_path, monkeypatch)
    root = tmp_path / "project"
    root.mkdir()
    assert main(["--root", str(root), "provider", "add", "local-copy", "--from", "omlx"]) == 0
    assert "local-copy" in user.read_text(encoding="utf-8")
    assert not (root / ".subagent" / "config.toml").exists()


@pytest.mark.parametrize("argv", [["provider", "remove", "glm", "--project"],
                                  ["use", "glm", "--project"]], ids=["remove", "use"])
def test_sv95_provider_remove_and_use_project_are_refused(tmp_path, monkeypatch, argv):
    _user_layer(tmp_path, monkeypatch)
    root = tmp_path / "project"
    root.mkdir()
    assert main(["--root", str(root), *argv]) != 0
    assert not (root / ".subagent" / "config.toml").exists()


def _bench_run():
    spec = importlib.util.spec_from_file_location("sv95_bench_run", ROOT / "bench" / "run.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["sv95_bench_run"] = module
    spec.loader.exec_module(module)
    return module


def test_sv95_bench_cell_config_is_written_outside_the_cell(tmp_path, monkeypatch):
    run = _bench_run()
    cell = tmp_path / "cell"
    cell.mkdir()
    path = run.write_cell_config(ROOT / "examples" / "config.glm.toml", cell, cell / "sessions")
    assert path.is_file()
    assert not path.resolve().is_relative_to(cell.resolve())
    assert not (cell / ".subagent" / "config.toml").exists()
    monkeypatch.setenv(config.CONFIG_ENV, str(path))
    assert config.load(project_root=cell).session_root == (cell / "sessions").resolve()
