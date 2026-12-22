"""config.load(root, extra) == load_paths(config_paths(root, extra)) == the pre-N3e load (16fa308).

Compared field by field on every example config and the conftest default providers, with and
without a project config, with and without SUBAGENT_CONFIG. Fake values only.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import sys
from pathlib import Path

import pytest

import subagent
from subagent import config
from tests.conftest import default_providers, write_config

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = sorted((REPO / "examples").glob("config.*.toml"))
# SV-95: a project layer may set only project-safe keys.
PROJECT_TABLE = {"core": {"summary_tokens": 2}}


@pytest.fixture(scope="module")
def base_config(tmp_path_factory):
    src = Path(__file__).with_name("config_base.py.txt").read_text(encoding="utf-8")
    # The baseline predates DRV-1 (cefbbe8): it imports DRIVER_OMP, which no longer exists. Give it the
    # removed constant locally so the baseline code runs unchanged; no kept driver is affected.
    imp, anchor = "    DRIVER_OMP,\n", "from . import adapter\n"
    assert src.count(imp) == 1 and src.count(anchor) == 1
    src = src.replace(imp, "").replace(anchor, anchor + 'DRIVER_OMP = "omp"  # removed by DRV-1\n')
    path = tmp_path_factory.mktemp("base") / "config_base.py"
    path.write_text(src)
    spec = importlib.util.spec_from_file_location("subagent._config_base_16fa308", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)  # package-relative imports resolve through the subagent package
    assert hasattr(mod, "load") and not hasattr(mod, "load_paths")
    return mod


# Settings fields that fuse added or removed after the baseline commit 16fa308, in changes unrelated to N3e:
# run_id (FLK-2), stream_cut_backoff and stream_cut_retries (8f10763), vm (P2 b84839f); allow_unguarded was
# removed by DRV-1 (4a019e8). They are excluded from the field-by-field comparison; the test below pins
# that these are the only fields in which the two Settings types differ, so any other drift still fails.
ADDED_SINCE_BASE = {"routing", "run_id", "stream_cut_backoff", "stream_cut_retries", "vm"}
REMOVED_SINCE_BASE = {"allow_unguarded"}


def _view(settings) -> dict:
    """Every field of the Settings, values included, with the per-process approval socket name masked."""
    data = dataclasses.asdict(settings)
    data["approval_socket"] = "<masked>"
    return {"fields": data, "repr_providers": repr(settings.providers)}


def _base_view(settings) -> dict:
    """The view for the comparison with the pre-N3e baseline only (never for new == via_paths): the five drifted
    fields are dropped and the providers are compared exactly except the price fields (PRICE_FIELDS), whose numbers are floats."""
    view = _view(settings)
    for name in ADDED_SINCE_BASE | REMOVED_SINCE_BASE:
        view["fields"].pop(name, None)
    view["repr_providers"] = repr(_norm(settings.providers))
    # S0 3b added [loop].whole_suite (default False) after the baseline.
    if isinstance(view["fields"].get("loop"), dict):
        view["fields"]["loop"].pop("whole_suite", None)
    # v2.1 roles drift, compared normalised on both sides: provider `profile` is expanded at load (see _norm),
    # extra keys may be inserted in another order, and a missing profile file now adds one load warning.
    view["fields"]["providers"] = _norm(settings.providers)
    view["fields"]["warnings"] = tuple(
        w for w in view["fields"].get("warnings", ()) if not (": profile " in w and w.endswith(" does not exist"))
    )
    return view


# The only provider fields G1t (72a5681) changed: prices are read through read_amount and come back as float.
# Paths are relative to one provider.
PRICE_FIELDS = ("extra.monthly_usd_cap", "pricing.values")  # the cap is kept in ProviderConfig.extra


def _floats(node):
    """Every int (not bool) in a price tree as float; lists and everything else unchanged."""
    if isinstance(node, dict):
        return {k: _floats(v) for k, v in node.items()}
    if isinstance(node, int) and not isinstance(node, bool):
        return float(node)
    return node


def _as_data(node, path=""):
    """One provider as plain data. Ints become floats only under PRICE_FIELDS; every other field,
    ints included, is compared exactly."""
    if path in PRICE_FIELDS:
        return _floats(node)
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        return {
            f.name: _as_data(getattr(node, f.name), f"{path}.{f.name}".lstrip("."))
            for f in dataclasses.fields(node)
        }
    if isinstance(node, dict):
        return {k: _as_data(v, f"{path}.{k}".lstrip(".")) for k, v in node.items()}
    if isinstance(node, (list, tuple)):
        return [_as_data(v, path) for v in node]
    return node


def _norm(providers):
    data = {name: _as_data(cfg) for name, cfg in providers.items()}
    # v2.1 roles: a provider's `profile` is now expanded to an absolute path at load (the baseline kept the raw
    # `~/...` text in extra). Compare it expanded on both sides; any other difference still fails.
    for cfg in data.values():
        extra = cfg.get("extra") if isinstance(cfg, dict) else None
        if isinstance(extra, dict) and isinstance(extra.get("profile"), str):
            extra["profile"] = str(Path(extra["profile"]).expanduser())
        if isinstance(extra, dict):
            cfg["extra"] = dict(sorted(extra.items()))
    return data


def test_settings_fields_differ_from_the_baseline_only_by_the_known_drift(base_config, tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    new = {f.name for f in dataclasses.fields(config.Settings)}
    old = {f.name for f in dataclasses.fields(base_config.Settings)}
    assert new - old == ADDED_SINCE_BASE
    assert old - new == REMOVED_SINCE_BASE


def _assert_same(base_config, root, extra, label):
    new = config.load(root, extra)
    via_paths = config.load_paths(config.config_paths(root, extra))
    old = base_config.load(root, extra)
    # new == via_paths is strict: every field, values included, including the five that drifted from the baseline.
    assert _view(new) == _view(via_paths), f"{label}: load differs from load_paths(config_paths)"
    for name in sorted(ADDED_SINCE_BASE | {"max_agents"}):
        assert getattr(new, name) == getattr(via_paths, name), f"{label}: {name} differs from load_paths"
    # against the baseline the drifted fields are excluded and numbers are compared as floats
    want, got = _base_view(new), _base_view(old)
    assert want == got, f"{label}: load differs from the pre-change load"
    for field in want["fields"]:
        assert want["fields"][field] == got["fields"][field], f"{label}: field {field} differs"


def _isolate(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)
    return xdg


def test_integer_price_and_cap_match_the_baseline(base_config, tmp_path, monkeypatch):
    """An int monthly_usd_cap and int prices are floats since G1t; the baseline kept the int. That is the one allowed
    difference, and it must not show up as a failure."""
    _isolate(tmp_path, monkeypatch)
    extra = write_config(tmp_path / "ints.toml", {"providers": {"pi": {
        "driver": "claude", "base_url": "http://127.0.0.1:1", "model": "m",
        "monthly_usd_cap": 80, "pricing": {"kind": "subscription", "monthly_usd": 80}}}})
    new = config.load_paths(config.config_paths(None, extra))
    assert new.providers["pi"].extra["monthly_usd_cap"] == 80.0
    assert isinstance(new.providers["pi"].extra["monthly_usd_cap"], float)
    _assert_same(base_config, None, extra, "integer cap and price")


def test_examples_exist():
    assert len(EXAMPLES) >= 10


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda p: p.name)
def test_example_as_extra(base_config, tmp_path, monkeypatch, example):
    _isolate(tmp_path, monkeypatch)
    _assert_same(base_config, None, example, f"{example.name} as extra")


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda p: p.name)
def test_example_as_env_config_with_project(base_config, tmp_path, monkeypatch, example):
    _isolate(tmp_path, monkeypatch)
    root = tmp_path / "proj"
    (root / ".subagent").mkdir(parents=True)
    write_config(root / ".subagent" / "config.toml", PROJECT_TABLE)
    monkeypatch.setenv(config.CONFIG_ENV, str(example))
    _assert_same(base_config, root, None, f"{example.name} via SUBAGENT_CONFIG + project")
    _assert_same(base_config, None, None, f"{example.name} via SUBAGENT_CONFIG, no project")


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda p: p.name)
def test_example_as_user_config(base_config, tmp_path, monkeypatch, example):
    xdg = _isolate(tmp_path, monkeypatch)
    (xdg / "subagent").mkdir()
    (xdg / "subagent" / config.CONFIG_NAME).write_text(example.read_text())
    _assert_same(base_config, None, None, f"{example.name} as user config")
    _assert_same(base_config, tmp_path / "no-such-project", None, f"{example.name} missing project")


def test_conftest_default_providers_all_layers(base_config, tmp_path, monkeypatch):
    xdg = _isolate(tmp_path, monkeypatch)
    (xdg / "subagent").mkdir()
    write_config(xdg / "subagent" / config.CONFIG_NAME, {"providers": default_providers()})
    root = tmp_path / "proj"
    (root / ".subagent").mkdir(parents=True)
    write_config(root / ".subagent" / "config.toml", PROJECT_TABLE)
    env_cfg = write_config(tmp_path / "env.toml", {"core": {"max_steps": 7}})
    extra = write_config(tmp_path / "extra.toml", {"core": {"run_timeout": 99}})
    monkeypatch.setenv(config.CONFIG_ENV, str(env_cfg))
    _assert_same(base_config, root, extra, "all four layers")
    _assert_same(base_config, root, None, "user + project + env")
    _assert_same(base_config, None, extra, "user + env + extra")
    monkeypatch.delenv(config.CONFIG_ENV)
    _assert_same(base_config, root, None, "user + project")
    _assert_same(base_config, None, None, "user only")


def test_empty_and_missing_files(base_config, tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    _assert_same(base_config, None, None, "no files at all")
    _assert_same(base_config, None, tmp_path / "missing.toml", "missing extra")
    empty = tmp_path / "empty.toml"
    empty.write_text("")
    _assert_same(base_config, None, empty, "empty extra")


def test_bad_toml_raises_same_error(base_config, tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    bad = tmp_path / "bad.toml"
    bad.write_text("[core\n")
    with pytest.raises(config.ConfigError) as new:
        config.load(None, bad)
    with pytest.raises(config.ConfigError) as via:
        config.load_paths(config.config_paths(None, bad))
    with pytest.raises(base_config.ConfigError) as old:
        base_config.load(None, bad)
    assert str(new.value) == str(via.value) == str(old.value)


def test_package_is_this_worktree():
    assert str(Path(subagent.__file__).resolve()).startswith(str(REPO))
