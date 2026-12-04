"""N3 port r5: the key-forwarding rule. Only the api_key_env of providers the gate uses as lanes goes to the
worker; a declared provider that is not a lane never does, and a config with no lane provider forwards none."""
from __future__ import annotations

from pathlib import Path

from .test_n3port import _worker_environment


def _lane_config(tmp_path: Path, others: dict[str, str], lanes: dict[str, str]) -> Path:
    """Provider tables for `lanes` (named as the gate's lanes) and `others` (any other name); the default is the first."""
    tables = {**lanes, **others}
    parts = [f'[core]\ndefault_provider = "{next(iter(tables))}"\n']
    for name, env in tables.items():
        parts.append(f'\n[providers.{name}]\ndriver = "claude"\nbase_url = "http://127.0.0.1:1"\n'
                     f'model = "m"\napi_key_env = "{env}"\n')
    path = tmp_path / "r5.toml"
    path.write_text("".join(parts))
    return path

VALUES = {"N3R5_ALPHA_KEY": "n3r5-alpha-value-1a2b3c", "N3R5_BETA_KEY": "n3r5-beta-value-4d5e6f",
          "N3R5_DS_KEY": "n3r5-ds-value-7a8b9c"}


def test_config_with_no_lane_provider_forwards_no_key(tmp_path, monkeypatch):
    cfg = _lane_config(tmp_path, {"alpha": "N3R5_ALPHA_KEY", "beta": "N3R5_BETA_KEY"}, {})
    env = _worker_environment(tmp_path, monkeypatch, cfg, VALUES, "r5a")
    leaked = sorted(n for n in VALUES if n in env)
    assert leaked == [], f"keys of providers that are not lanes were forwarded: {leaked}"


def test_declared_non_lane_provider_is_not_forwarded_beside_a_lane(tmp_path, monkeypatch):
    cfg = _lane_config(tmp_path, {"alpha": "N3R5_ALPHA_KEY", "beta": "N3R5_BETA_KEY"},
                       {"deepseek": "N3R5_DS_KEY"})
    env = _worker_environment(tmp_path, monkeypatch, cfg, VALUES, "r5b")
    assert env.get("N3R5_DS_KEY"), "the lane provider's key is not forwarded"
    leaked = sorted(n for n in ("N3R5_ALPHA_KEY", "N3R5_BETA_KEY") if n in env)
    assert leaked == [], f"keys of declared providers that are not lanes were forwarded: {leaked}"
