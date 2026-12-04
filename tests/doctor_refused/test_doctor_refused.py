"""`subagent doctor` does not probe a lane whose driver is refused on this platform (RR-17). Spec: SPEC.md. Offline."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from subagent import cli, config
from subagent.cli import main


def _bin(tmp_path: Path, name: str) -> Path:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    p.chmod(0o755)
    return p


def _config(tmp_path: Path, monkeypatch, *, refused_binary: str | None = None, with_open_lane: bool = False) -> None:
    refused = refused_binary or str(_bin(tmp_path, "claude"))
    text = (
        "[core]\n"
        'default_provider = "c"\n'
        f'session_root = "{tmp_path / "sessions"}"\n\n'
        "[providers.c]\n"
        'driver = "claude"\n'
        f'binary = "{refused}"\n'
        'base_url = "http://127.0.0.1:1"\n'
        'api_key = "k"\n'
    )
    if with_open_lane:  # grok has no hook guard, so it is never refused
        text += f'\n[providers.g]\ndriver = "grok"\nbinary = "{_bin(tmp_path, "grok")}"\n'
    path = tmp_path / "doctor.toml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv(config.CONFIG_ENV, str(path))


class Probes:
    """Records every health check and prompt probe; `fail_for` names lanes whose health check fails."""

    def __init__(self, fail_for=()):
        self.health: list[str] = []
        self.prompts: list[str] = []
        self.fail_for = set(fail_for)

    def install(self, monkeypatch):
        def health(cfg):
            self.health.append(cfg.name)
            ok = cfg.name not in self.fail_for
            return SimpleNamespace(ok=ok, message="ok" if ok else "down")

        def prompt(settings, cfg):
            self.prompts.append(cfg.name)
            return {"ok": True, "output_tokens": 1, "ttft_seconds": 0.1, "wall_seconds": 0.1}

        monkeypatch.setattr(cli, "health_check", health)
        monkeypatch.setattr(cli, "_prompt_turn", prompt)


def _rows(capsys):
    return {r["name"]: r for r in json.loads(capsys.readouterr().out)["providers"]}


# ---- a refused lane is not probed -----------------------------------------------------------------------------------


def test_a_refused_lane_runs_no_health_check(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch)
    probes = Probes()
    probes.install(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    main(["doctor", "--json"])
    assert probes.health == [], "doctor ran a health check on a refused lane"


def test_a_refused_lane_runs_no_prompt_probe(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch)
    probes = Probes()
    probes.install(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    main(["doctor", "--json", "--prompt"])
    assert probes.prompts == [], "doctor sent a prompt to a refused lane"
    assert probes.health == []


def test_the_json_row_says_unavailable_with_the_reason_and_not_probed(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch)
    Probes().install(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    main(["doctor", "--json"])
    row = _rows(capsys)["c"]
    assert row.get("available") is False
    assert "RR-17" in (row.get("reason") or "") and "linux" in row["reason"]
    assert row.get("health") == "skipped: refused", row
    assert row.get("health_ok") is not True, "a lane that was not probed must not look healthy"
    assert not row.get("prompt"), "a refused lane has no prompt result"


def test_the_text_table_shows_the_not_probed_marker(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch)
    Probes().install(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    main(["doctor"])
    out = capsys.readouterr()
    assert "skipped: refused" in out.out, out.out
    assert "RR-17" in out.err, "the reason is still printed"


# ---- the exit code keeps its meaning --------------------------------------------------------------------------------


def test_a_refused_lane_with_its_binary_present_does_not_fail_the_exit_code(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch)
    Probes().install(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    assert main(["doctor"]) == 0, "being refused is not itself a hard failure (--no-probe gives 0 today)"
    capsys.readouterr()
    assert main(["doctor", "--prompt"]) == 0


def test_a_refused_lane_with_a_missing_binary_still_fails_the_exit_code(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch, refused_binary=str(tmp_path / "nowhere" / "claude"))
    Probes().install(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    assert main(["doctor"]) == 1, "a missing binary is a hard failure when probing, as today"


def test_no_probe_still_exits_zero_for_a_refused_lane(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch)
    Probes().install(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    assert main(["doctor", "--no-probe", "--json"]) == 0
    assert _rows(capsys)["c"].get("available") is False


# ---- other lanes are probed as before -------------------------------------------------------------------------------


def test_a_lane_that_is_not_refused_is_still_probed_beside_a_refused_one(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch, with_open_lane=True)
    probes = Probes()
    probes.install(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    assert main(["doctor", "--json", "--prompt"]) == 0
    rows = _rows(capsys)
    assert probes.health == ["g"], probes.health
    assert probes.prompts == ["g"], probes.prompts
    assert rows["g"].get("health") == "ok" and rows["g"].get("health_ok") is True
    assert rows["g"].get("available") is not False
    assert rows["c"].get("available") is False


def test_a_failing_open_lane_still_fails_the_exit_code(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch, with_open_lane=True)
    Probes(fail_for={"g"}).install(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    assert main(["doctor"]) == 1


def test_on_darwin_the_same_lane_is_probed(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch)
    probes = Probes()
    probes.install(monkeypatch)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert main(["doctor", "--json"]) == 0
    row = _rows(capsys)["c"]
    assert probes.health == ["c"]
    assert row.get("available") is not False and row.get("health") == "ok"


@pytest.mark.parametrize("plat", ["linux", "win32"])
def test_refusal_applies_on_every_non_darwin_platform(tmp_path, monkeypatch, capsys, plat):
    _config(tmp_path, monkeypatch)
    probes = Probes()
    probes.install(monkeypatch)
    monkeypatch.setattr(sys, "platform", plat)
    main(["doctor", "--json"])
    assert probes.health == []
    assert _rows(capsys)["c"].get("health") == "skipped: refused"
