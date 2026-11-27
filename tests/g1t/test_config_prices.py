"""G1t section 3: prices in the config are validated at load, never raise, and warn."""

from __future__ import annotations

import pytest

from subagent import config

from .helpers import isolate_config, provider_block, write_config


@pytest.fixture
def env(tmp_path, monkeypatch):
    isolate_config(monkeypatch, tmp_path)
    return tmp_path


def _load(tmp_path, text, name="config.toml"):
    path = write_config(tmp_path, text, name)
    return config.load(extra=path)


def _values(settings, provider="zed"):
    return settings.providers[provider].pricing.values


def _price_warnings(settings, provider="zed"):
    return [w for w in settings.warnings if provider in w and "API key" not in w]


# (toml literal, repr of the loaded Python value, id)
BAD_LITERALS = [
    ("-1", "-1", "neg-int"),
    ("-0.5", "-0.5", "neg-float"),
    ('"nan"', "'nan'", "nan-string"),
    ('"NaN"', "'NaN'", "NaN-string"),
    ("nan", "nan", "nan-float"),
    ("inf", "inf", "inf-float"),
    ("-inf", "-inf", "neg-inf-float"),
    ('"inf"', "'inf'", "inf-string"),
    ("true", "True", "true"),
    ("false", "False", "false"),
    ('"abc"', "'abc'", "garbage"),
    ('"-3"', "'-3'", "neg-string"),
]
IDS = [i for _, _, i in BAD_LITERALS]


@pytest.mark.parametrize(("lit", "rep", "_id"), BAD_LITERALS, ids=IDS)
def test_bad_usd_per_credit_warns_and_is_none(env, lit, rep, _id):
    text = provider_block("zed", f'kind = "credits"\nusd_per_credit = {lit}\n')
    settings = _load(env, text)
    assert _values(settings).get("usd_per_credit") is None
    warned = [w for w in _price_warnings(settings) if "usd_per_credit" in w]
    assert len(warned) == 1, settings.warnings
    assert rep in warned[0]
    assert "zed" in warned[0]


@pytest.mark.parametrize("key", ["input", "output", "cache_read", "monthly_usd", "usd"])
@pytest.mark.parametrize(("lit", "rep", "_id"), BAD_LITERALS[:6], ids=IDS[:6])
def test_every_flat_price_key_is_validated(env, key, lit, rep, _id):
    text = provider_block("zed", f'kind = "per_token"\n{key} = {lit}\n')
    settings = _load(env, text)
    assert _values(settings).get(key) is None
    warned = [w for w in _price_warnings(settings) if key in w and rep in w]
    assert warned, settings.warnings


@pytest.mark.parametrize(("lit", "rep", "_id"), BAD_LITERALS, ids=IDS)
@pytest.mark.parametrize("leaf", ["input", "output", "cache_read"])
def test_nested_api_equivalent_bad_rate_warns_with_the_dotted_key(env, lit, rep, _id, leaf):
    good = {"input": "1.0", "output": "2.0", "cache_read": "0.1"}
    good[leaf] = lit
    leaves = "".join(f"{k} = {v}\n" for k, v in good.items())
    text = provider_block(
        "zed",
        'kind = "flat_plan"\nmonthly_usd = 20\n'
        f"[providers.zed.pricing.api_equivalent]\n{leaves}",
    )
    settings = _load(env, text)
    ae = _values(settings)["api_equivalent"]
    assert ae.get(leaf) is None
    for other in {"input", "output", "cache_read"} - {leaf}:
        assert ae[other] == pytest.approx({"input": 1.0, "output": 2.0, "cache_read": 0.1}[other])
    warned = [w for w in _price_warnings(settings) if f"api_equivalent.{leaf}" in w]
    assert len(warned) == 1, settings.warnings
    assert rep in warned[0]
    assert _values(settings)["monthly_usd"] == pytest.approx(20.0)


@pytest.mark.parametrize("lit", ['"null"', '"NULL"', '"unknown"', '" Unknown "', '""', '"  "'])
def test_explicit_unknown_is_none_without_a_warning(env, lit):
    text = provider_block("zed", f'kind = "credits"\nusd_per_credit = {lit}\n')
    settings = _load(env, text)
    assert _values(settings).get("usd_per_credit") is None
    assert not [w for w in settings.warnings if "usd_per_credit" in w]
    assert not _price_warnings(settings)


def test_explicit_unknown_nested_is_none_without_a_warning(env):
    text = provider_block(
        "zed",
        'kind = "flat_plan"\nmonthly_usd = "null"\n'
        '[providers.zed.pricing.api_equivalent]\ninput = "null"\noutput = 2.0\ncache_read = ""\n',
    )
    settings = _load(env, text)
    assert _values(settings).get("monthly_usd") is None
    ae = _values(settings)["api_equivalent"]
    assert ae.get("input") is None and ae.get("cache_read") is None
    assert ae["output"] == pytest.approx(2.0)
    assert not _price_warnings(settings)


def test_good_prices_load_unchanged_with_no_warning(env):
    text = provider_block(
        "zed",
        'kind = "per_token"\ninput = 2\noutput = 10.5\ncache_read = 0\nusd_per_credit = "0.25"\n'
        "offpeak_hours_utc = [16, 0]\n",
    )
    settings = _load(env, text)
    v = _values(settings)
    assert v["input"] == pytest.approx(2.0)
    assert v["output"] == pytest.approx(10.5)
    assert v["cache_read"] == 0.0
    assert v["usd_per_credit"] == pytest.approx(0.25)
    assert list(v["offpeak_hours_utc"]) == [16, 0]
    assert settings.providers["zed"].pricing.kind == "per_token"
    assert not _price_warnings(settings)


def test_loading_all_bad_prices_never_raises_and_names_each_provider(env):
    text = (
        provider_block("a", 'kind = "credits"\nusd_per_credit = -1\n')
        + provider_block("b", 'kind = "credits"\nusd_per_credit = "nan"\n')
        + provider_block("c", 'kind = "credits"\nusd_per_credit = true\n')
        + provider_block(
            "d",
            'kind = "flat_plan"\n[providers.d.pricing.api_equivalent]\ninput = -2\noutput = 1\n'
            "cache_read = 1\n",
        )
    )
    settings = _load(env, text)
    assert set(settings.providers) == {"a", "b", "c", "d"}
    for name in "abc":
        assert _values(settings, name).get("usd_per_credit") is None
        assert [w for w in settings.warnings if f"provider {name}" in w and "usd_per_credit" in w]
    assert _values(settings, "d")["api_equivalent"].get("input") is None
    assert [w for w in settings.warnings if "provider d" in w and "api_equivalent.input" in w]


def test_one_bad_price_does_not_stop_the_rest_of_the_config_loading(env):
    text = (
        provider_block("a", 'kind = "credits"\nusd_per_credit = -1\n')
        + provider_block("b", 'kind = "per_token"\ninput = 1\noutput = 2\ncache_read = 0.5\n')
    )
    settings = _load(env, text)
    assert _values(settings, "b")["output"] == pytest.approx(2.0)
    assert settings.providers["a"].driver == "claude"


# ---- monthly_usd_cap ---------------------------------------------------------------


def _cap(settings, provider="zed"):
    return settings.providers[provider].extra.get("monthly_usd_cap")


@pytest.mark.parametrize(("lit", "rep", "_id"), BAD_LITERALS, ids=IDS)
def test_bad_monthly_usd_cap_warns_and_is_none(env, lit, rep, _id):
    text = provider_block("zed", extra=f"monthly_usd_cap = {lit}\n")
    settings = _load(env, text)
    assert _cap(settings) is None
    warned = [w for w in _price_warnings(settings) if "monthly_usd_cap" in w]
    assert len(warned) == 1, settings.warnings
    assert rep in warned[0]


@pytest.mark.parametrize("lit", ['"null"', '"unknown"', '""'])
def test_monthly_usd_cap_explicit_unknown_is_none_without_a_warning(env, lit):
    settings = _load(env, provider_block("zed", extra=f"monthly_usd_cap = {lit}\n"))
    assert _cap(settings) is None
    assert not [w for w in settings.warnings if "monthly_usd_cap" in w]


@pytest.mark.parametrize(("lit", "want"), [("25", 25.0), ("0", 0.0), ("12.5", 12.5),
                                           ('"7.5"', 7.5)])
def test_guard_good_monthly_usd_cap_is_kept(env, lit, want):
    settings = _load(env, provider_block("zed", extra=f"monthly_usd_cap = {lit}\n"))
    assert _cap(settings) == pytest.approx(want)
    assert not [w for w in settings.warnings if "monthly_usd_cap" in w]


def test_guard_a_provider_with_no_pricing_and_no_cap_loads_clean(env):
    settings = _load(env, provider_block("zed"))
    assert settings.providers["zed"].pricing.kind == "none"
    assert _cap(settings) is None
    assert not _price_warnings(settings)
