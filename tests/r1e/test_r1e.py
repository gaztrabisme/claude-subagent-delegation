"""R1e acceptance tests: hook drivers refuse without an OS boundary (RR-17)."""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

import pytest

from subagent import config
from subagent.cli import main
from subagent.providers import claude as claude_driver
from subagent.providers import codex as codex_driver
from subagent.providers import dsh as dsh_driver
from subagent.providers.base import Session
from tests.conftest import make_settings

HOOK = ("claude_p", "codex_p")
OFF = ("linux", "win32")


def _bin(tmp_path: Path, name: str) -> Path:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    p.chmod(0o755)
    return p


def _env(tmp_path: Path, monkeypatch):
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir(exist_ok=True)
    (codex_home / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    settings = make_settings(
        tmp_path,
        providers={
            "claude_p": {"driver": "claude", "vendor": "zai", "base_url": "http://127.0.0.1:1",
                         "api_key": "k", "binary": str(_bin(tmp_path, "claude"))},
            "codex_p": {"driver": "codex", "vendor": "codex", "binary": str(_bin(tmp_path, "codex"))},
        },
    )
    spawned: list[str] = []
    monkeypatch.setattr(claude_driver, "_spawn_claude",
                        lambda argv, env, cwd: spawned.append("claude") or ("claude", argv, env))
    monkeypatch.setattr(codex_driver, "_spawn_codex",
                        lambda argv, env, cwd, prompt: spawned.append("codex") or ("codex", argv, env))
    return settings, ws, spawned


DRIVERS = {
    "claude_p": claude_driver.CLAUDE_PROVIDER,
    "codex_p": codex_driver.CODEX_PROVIDER,
}


def _boot_message(driver, settings, name):
    """boot() may return the error or raise; either way the message."""
    try:
        err, _ = driver.boot(settings, f"agent-{name}", settings.providers[name])
    except RuntimeError as exc:
        return str(exc)
    return err


@pytest.mark.parametrize("plat", OFF)
@pytest.mark.parametrize("name", HOOK)
def test_re1_boot_and_spawn_refuse_off_macos(tmp_path, monkeypatch, plat, name) -> None:
    """RE1: on linux and win32, boot() and spawn() of claude and codex refuse, naming RR-17 and the OS boundary; nothing is spawned."""
    settings, ws, spawned = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", plat)
    driver = DRIVERS[name]
    msg = _boot_message(driver, settings, name)
    assert msg, f"{name} boot() must refuse on {plat}"
    assert "RR-17" in msg, msg
    assert any(t in msg for t in ("OS boundary", "sandbox", "macOS")), msg
    cfg = settings.providers[name]
    with pytest.raises(RuntimeError, match="RR-17"):
        driver.spawn(cfg, settings, f"agent-{name}", "hi", ws, Session(provider=name), None)
    assert spawned == [], f"{name} spawned a child on {plat}"


@pytest.mark.parametrize("name", HOOK)
def test_re2_darwin_starts_as_today(tmp_path, monkeypatch, name) -> None:
    """RE2 (regression guard): with sys.platform darwin, claude and codex boot with no error and spawn."""
    settings, ws, spawned = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", "darwin")
    driver = DRIVERS[name]
    cfg = settings.providers[name]
    err, session = driver.boot(settings, f"agent-{name}", cfg)
    assert err is None, err
    assert driver.spawn(cfg, settings, f"agent-{name}", "hi", ws, session, None) is not None
    assert spawned


def _doctor_cfg(tmp_path: Path, monkeypatch) -> None:
    cfg_path = tmp_path / "doctor.toml"
    cfg_path.write_text(
        "[core]\n"
        'default_provider = "c"\n'
        f'session_root = "{tmp_path / "sessions"}"\n\n'
        "[providers.c]\n"
        'driver = "claude"\n'
        f'binary = "{_bin(tmp_path, "claude")}"\n'
        'base_url = "http://127.0.0.1:1"\n'
        'api_key = "k"\n\n'
        "[providers.x]\n"
        'driver = "codex"\n'
        f'binary = "{_bin(tmp_path, "codex")}"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(config.CONFIG_ENV, str(cfg_path))


@pytest.mark.parametrize("plat", OFF)
def test_re3_doctor_json_marks_hook_providers_unavailable(tmp_path, monkeypatch, capsys, plat) -> None:
    """RE3: doctor --json off macOS has available=false and a reason naming RR-17 and the platform for each hook provider."""
    _doctor_cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", plat)
    main(["doctor", "--no-probe", "--json"])
    rows = {r["name"]: r for r in json.loads(capsys.readouterr().out)["providers"]}
    for name in ("c", "x"):
        assert rows[name].get("available") is False, (name, rows[name])
        reason = rows[name].get("reason") or ""
        assert "RR-17" in reason and plat in reason, (name, reason)


@pytest.mark.parametrize("plat", OFF)
def test_re3_doctor_text_prints_the_reason(tmp_path, monkeypatch, capsys, plat) -> None:
    """RE3: the text doctor prints the RR-17 reason (stdout or stderr) for each hook provider off macOS."""
    _doctor_cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", plat)
    main(["doctor", "--no-probe"])
    out = capsys.readouterr()
    text = out.out + out.err
    assert text.count("RR-17") >= 2, text
    assert plat in text, text


def test_re3_doctor_json_on_darwin_is_not_unavailable(tmp_path, monkeypatch, capsys) -> None:
    """RE3 (regression guard): on darwin no hook provider is marked unavailable."""
    _doctor_cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", "darwin")
    main(["doctor", "--no-probe", "--json"])
    rows = {r["name"]: r for r in json.loads(capsys.readouterr().out)["providers"]}
    for name in ("c", "x"):
        assert rows[name].get("available") is not False, rows[name]


def _strings(node) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for v in node.values() for s in _strings(v)]
    if isinstance(node, list):
        return [s for v in node for s in _strings(v)]
    return []


@pytest.mark.parametrize("plat", OFF)
@pytest.mark.parametrize("example", ["claude", "codex"])
def test_re4_init_off_macos_never_succeeds_silently(tmp_path, monkeypatch, capsys, plat, example) -> None:
    """RE4: `subagent init --yes --from <hook driver>` off macOS exits non-zero naming RR-17 and the platform, or writes a config whose hook provider tables carry an RR-17 refusal text."""
    monkeypatch.setattr(sys, "platform", plat)
    # Python 3.13+ shutil.which calls _winapi when sys.platform is win32; macOS has no _winapi.
    monkeypatch.setattr("subagent.commands.init.shutil.which", lambda *_a, **_k: None)
    dest = tmp_path / f"{example}.toml"
    rc = main(["init", "--yes", "--from", example, "--path", str(dest)])
    out = capsys.readouterr()
    text = out.out + out.err
    if rc != 0:
        assert "RR-17" in text and plat in text, text
        return
    data = tomllib.loads(dest.read_text(encoding="utf-8"))
    hook_tables = [t for t in data.get("providers", {}).values()
                   if isinstance(t, dict) and t.get("driver") in ("claude", "codex")]
    assert hook_tables, "the example has no hook provider"
    for table in hook_tables:
        assert any("RR-17" in s for s in _strings(table)), table


def test_re4_init_on_darwin_is_unchanged(tmp_path, monkeypatch, capsys) -> None:
    """RE4 (regression guard): on darwin init writes the config and exits 0 with no RR-17 text."""
    monkeypatch.setattr(sys, "platform", "darwin")
    dest = tmp_path / "c.toml"
    assert main(["init", "--yes", "--from", "claude", "--path", str(dest)]) == 0
    out = capsys.readouterr()
    assert "RR-17" not in out.out + out.err + dest.read_text(encoding="utf-8")


@pytest.mark.parametrize("plat", ("linux", "win32", "darwin"))
@pytest.mark.parametrize("driver_name", ["antigravity", "grok"])
def test_re5_non_hook_drivers_have_no_rr17_error(tmp_path, monkeypatch, plat, driver_name) -> None:
    """RE5 (regression guard): antigravity and grok (no hook guard; dsh is a hook driver, see RE6) boot() never produce an RR-17 error on any platform."""
    from subagent.providers import for_driver

    monkeypatch.setattr(sys, "platform", plat)
    table = {"driver": driver_name, "vendor": driver_name, "binary": str(_bin(tmp_path, driver_name)),
             "api_key": "k", "base_url": "http://127.0.0.1:1", "model": "m"}
    settings = make_settings(tmp_path, providers={"p": table})
    try:
        err, _ = for_driver(driver_name).boot(settings, "agent-p", settings.providers["p"])
    except Exception as exc:  # noqa: BLE001 - only the RR-17 text matters here
        err = str(exc)
    assert "RR-17" not in (err or "")


def _dsh_settings(tmp_path: Path):
    return make_settings(
        tmp_path,
        providers={"dsh_p": {"driver": "dsh", "vendor": "deepseek", "binary": str(_bin(tmp_path, "dsh")),
                             "api_key_env": "DEEPSEEK_API_KEY", "experimental": True}},
    )


@pytest.mark.parametrize("plat", OFF)
def test_re6_dsh_refuses_off_macos_naming_rr17(tmp_path, monkeypatch, plat) -> None:
    """RE6: dsh is a hook driver (runs.py _HOOK_DRIVERS); off macOS boot() and spawn() refuse naming RR-17 and the OS boundary, and nothing runs."""
    monkeypatch.setattr(sys, "platform", plat)
    settings = _dsh_settings(tmp_path)
    cfg = settings.providers["dsh_p"]
    ws = tmp_path / "ws"
    ws.mkdir()
    msg = _boot_message(dsh_driver.DSH_PROVIDER, settings, "dsh_p")
    assert msg, f"dsh boot() must refuse on {plat}"
    assert "RR-17" in msg, msg
    assert any(t in msg for t in ("OS boundary", "sandbox", "macOS")), msg
    with pytest.raises(RuntimeError, match="RR-17"):
        dsh_driver.DSH_PROVIDER.spawn(cfg, settings, "agent-dsh", "hi", ws, Session(provider="dsh_p"), None)


def test_re6_dsh_boots_on_darwin_without_an_rr17_error(tmp_path, monkeypatch) -> None:
    """RE6 (regression guard): with sys.platform darwin, dsh boot() gives no RR-17 refusal."""
    monkeypatch.setattr(sys, "platform", "darwin")
    settings = _dsh_settings(tmp_path)
    msg = _boot_message(dsh_driver.DSH_PROVIDER, settings, "dsh_p")
    assert "RR-17" not in (msg or "")
    assert msg is None, msg
