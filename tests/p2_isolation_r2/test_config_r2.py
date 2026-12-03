"""New VmConfig fields in r2: bounded timeouts and the copy-out byte cap."""

from __future__ import annotations

import pytest

from subagent.vm import VmConfig, VmConfigError


def test_r2_defaults():
    cfg = VmConfig()
    assert cfg.canary_timeout == 15.0
    assert cfg.cli_timeout == 120.0
    assert cfg.copy_out_max_bytes == 2 * 1024**3


def test_r2_fields_come_from_the_table():
    cfg = VmConfig.from_table({"canary_timeout": 5, "cli_timeout": 30, "copy_out_max_bytes": 1 << 20})
    assert (cfg.canary_timeout, cfg.cli_timeout, cfg.copy_out_max_bytes) == (5, 30, 1 << 20)


@pytest.mark.parametrize("field,value", [
    ("canary_timeout", 0), ("canary_timeout", -1), ("canary_timeout", None),
    ("canary_timeout", "x"), ("canary_timeout", 601),
    ("cli_timeout", 0), ("cli_timeout", -5), ("cli_timeout", None), ("cli_timeout", 3601),
    ("copy_out_max_bytes", 0), ("copy_out_max_bytes", -1), ("copy_out_max_bytes", None),
    ("copy_out_max_bytes", True), ("copy_out_max_bytes", 1.5), ("copy_out_max_bytes", 9 * 1024**3),
])
def test_r2_limits_cannot_be_disabled_or_unbounded(field, value):
    with pytest.raises(VmConfigError):
        VmConfig(**{field: value})
