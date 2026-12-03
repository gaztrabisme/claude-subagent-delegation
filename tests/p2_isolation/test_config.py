"""VmConfig: defaults, validation, and the [vm] table. Offline."""

from __future__ import annotations

from pathlib import Path

import pytest
from subagent.vm import VmConfig, VmConfigError

from subagent import config

from ..conftest import make_settings


def test_defaults_are_the_safe_values():
    cfg = VmConfig()
    assert (cfg.slots, cfg.subnet_base, cfg.proxy_port) == (8, "10.77", 8787)
    assert (cfg.cpus, cfg.memory, cfg.nproc) == (2, "4G", 256)
    assert (cfg.volume_size, cfg.user) == ("2G", "1000:1000")
    assert cfg.image_tag == "subagent-claude:v1"
    assert cfg.lock_path == Path("vm_images.lock")
    assert cfg.container_bin == "container"
    assert cfg.canary == "live"
    assert cfg.state_dir is None


def test_from_table_overrides_and_keeps_other_defaults():
    cfg = VmConfig.from_table({"cpus": 3, "memory": "6G", "slots": 5})
    assert (cfg.cpus, cfg.memory, cfg.slots) == (3, "6G", 5)
    assert cfg.nproc == 256 and cfg.volume_size == "2G"


def test_from_table_empty_gives_defaults():
    assert VmConfig.from_table({}) == VmConfig()


def test_from_table_rejects_unknown_key():
    with pytest.raises(VmConfigError, match="bogus"):
        VmConfig.from_table({"bogus": 1})


@pytest.mark.parametrize("field,value", [
    ("cpus", 0), ("cpus", -1), ("cpus", None), ("cpus", 65),
    ("memory", ""), ("memory", "lots"), ("memory", "0G"), ("memory", None),
    ("nproc", 0), ("nproc", None), ("nproc", 100001),
    ("volume_size", ""), ("volume_size", "0G"), ("volume_size", "64G"), ("volume_size", None),
    ("user", ""), ("user", "root"), ("user", "0"), ("user", "0:0"), ("user", "0:1000"),
    ("slots", 0), ("slots", 33),
    ("proxy_port", 0), ("proxy_port", 70000), ("proxy_port", 80),
    ("subnet_base", "192.0.2"), ("subnet_base", "10.77.1"),
    ("image_tag", ""), ("image_tag", "img@sha256:" + "a" * 64), ("image_tag", "a" * 64),
    ("image_tag", "sha256:" + "a" * 64), ("image_tag", "untagged"),
    ("canary", "maybe"), ("canary", None),
])
def test_unsafe_or_missing_limits_are_a_config_error(field, value):
    with pytest.raises(VmConfigError):
        VmConfig(**{field: value})


def with_vm_table(tmp_path, body: str) -> Path:
    """A loadable config (written by the suite's own helper) with a [vm] table appended."""
    make_settings(tmp_path)
    path = tmp_path / "subagent.toml"
    path.write_text(path.read_text() + "\n[vm]\n" + body + "\n")
    return path


def test_vm_table_in_the_config_file(tmp_path):
    path = with_vm_table(tmp_path, 'cpus = 3\nmemory = "6G"\nuser = "1001:1001"')
    vm = config.load(extra=path).vm
    assert isinstance(vm, VmConfig)
    assert (vm.cpus, vm.memory, vm.user) == (3, "6G", "1001:1001")
    assert vm.volume_size == "2G"


def test_no_vm_table_gives_default_vm_settings(tmp_path):
    make_settings(tmp_path)
    assert config.load(extra=tmp_path / "subagent.toml").vm == VmConfig()


def test_invalid_vm_table_is_a_config_error(tmp_path):
    path = with_vm_table(tmp_path, "cpus = 0")
    with pytest.raises(config.ConfigError):
        config.load(extra=path)


def test_unknown_key_in_the_vm_table_is_a_config_error(tmp_path):
    path = with_vm_table(tmp_path, "turbo = true")
    with pytest.raises(config.ConfigError):
        config.load(extra=path)
