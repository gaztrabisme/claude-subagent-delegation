"""SV-96: the worker Seatbelt profile must deny file-mount and file-unmount."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from subagent import sandbox

OPERATIONS = ("file-mount", "file-unmount")


def _profiles(tmp_path: Path) -> dict[str, str]:
    work = tmp_path / "work"
    work.mkdir()
    return {
        "deny_only": sandbox.build_profile([str(tmp_path / "secret")]),
        "write_roots": sandbox.build_profile([], [str(work)]),
        "devices": sandbox.build_profile([], [str(work)], write_allow_devices=True),
        "network": sandbox.build_profile([], [str(work)], network_loopback_ports=[8000]),
        "ipc": sandbox.build_profile([], [str(work)], deny_ipc_escapes=True),
        "everything": sandbox.build_profile(
            [str(tmp_path / "secret")], [str(work)], [str(tmp_path / "cfg")],
            read_allow=[str(work)], write_allow_exact=[str(work / "f")],
            write_allow_subpaths=[str(work / "s")], read_allow_subpaths=[str(work)],
            network_loopback_ports=[8000], network_deny_ports=[9000],
            read_deny_subpaths=[str(tmp_path / "r")], write_allow_devices=True,
            deny_ipc_escapes=True,
        ),
    }


def _lines(profile: str) -> list[str]:
    return [line.strip() for line in profile.splitlines()]


@pytest.mark.parametrize("operation", OPERATIONS)
def test_every_profile_denies_mount_operations(tmp_path: Path, operation: str):
    for name, profile in _profiles(tmp_path).items():
        denies = [ln for ln in _lines(profile)
                  if re.match(rf"\(deny\s+{re.escape(operation)}[\s)]", ln)]
        assert denies, f"{name}: no (deny {operation}) rule"


@pytest.mark.parametrize("operation", OPERATIONS)
def test_mount_deny_is_unconditional(tmp_path: Path, operation: str):
    # An unfiltered deny: a path filter would leave other folders mountable.
    for name, profile in _profiles(tmp_path).items():
        assert f"(deny {operation})" in _lines(profile), f"{name}: deny is filtered"


@pytest.mark.parametrize("operation", OPERATIONS)
def test_no_later_allow_overrides_mount_deny(tmp_path: Path, operation: str):
    broad = re.compile(rf"\(allow\s+({re.escape(operation)}|file\*|file-mount\*|default)[\s)]")
    for name, profile in _profiles(tmp_path).items():
        lines = _lines(profile)
        idx = [i for i, ln in enumerate(lines) if ln.startswith(f"(deny {operation}")]
        assert idx, f"{name}: no deny for {operation}"
        later = [ln for ln in lines[idx[-1] + 1:] if broad.match(ln)]
        assert not later, f"{name}: later allow overrides {operation}: {later}"
