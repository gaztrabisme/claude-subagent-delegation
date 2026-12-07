"""Every production Registry comes from settings; protected matching folds case and NFC
(REVIEW-P3-neon-r1 3, 4)."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import pytest

from subagent.vm import AppleContainerBackend
from tests.p2_isolation.conftest import new_slot

from .conftest import needs_real_tar

SRC = Path(__file__).resolve().parents[2] / "src" / "subagent"
BARE = re.compile(r"(?<![\w.])Registry\(")


def test_no_production_module_builds_a_bare_registry():
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "runs.py":
            continue  # the class itself and its from_settings
        for number, line in enumerate(path.read_text().splitlines(), 1):
            code = line.split("#", 1)[0]
            if BARE.search(code) and not code.lstrip().startswith(("class ", "def ")):
                offenders.append(f"{path.relative_to(SRC)}:{number}")
    assert offenders == []


@pytest.mark.parametrize("module", ["mcp_server.py", "core.py", "graph/worker.py"])
def test_each_entry_point_uses_from_settings(module):
    assert "Registry.from_settings(" in (SRC / module).read_text()


def test_the_graph_worker_keeps_its_entry_name():
    text = (SRC / "graph" / "worker.py").read_text()
    assert re.search(r"Registry\.from_settings\([^)]*entry=\"graph\"", text)


def copy_out_with(make_cfg, fake, worktree, files, protected):
    fake.scenario(tar_style="real")
    backend = AppleContainerBackend(make_cfg())
    vm = new_slot(backend, worktree)
    backend.copy_in(vm)
    vol = fake.volume_dir(vm.volume)
    for rel, text in files.items():
        target = vol / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    report = backend.copy_out(vm, allowed_write_paths=["**"], protected=protected)
    backend.destroy(vm)
    return report


@needs_real_tar
@pytest.mark.parametrize(
    "added, pattern, host_name",
    [
        ("CONFTEST.PY", "conftest.py", "conftest.py"),
        ("PYTEST.INI", "pytest.ini", "pytest.ini"),
        ("Conftest.Py", "**/conftest.py", "conftest.py"),
        ("TESTS/New_Test.py", "tests/**", "tests/new_test.py"),
    ],
)
def test_a_case_variant_of_a_protected_path_is_refused(
    make_cfg, fake, worktree, added, pattern, host_name
):
    report = copy_out_with(make_cfg, fake, worktree, {added: "boom = 1\n"}, [pattern])
    assert any(k.casefold() == added.casefold() for k in report.refused), report
    assert not any(a.casefold() == added.casefold() for a in report.applied)
    assert not (worktree / host_name).exists()
    assert not (worktree / added).exists()


@needs_real_tar
def test_an_nfd_spelling_of_a_protected_nfc_path_is_refused(make_cfg, fake, worktree):
    composed = "tests/café_test.py"
    decomposed = unicodedata.normalize("NFD", composed)
    assert composed != decomposed
    report = copy_out_with(make_cfg, fake, worktree, {decomposed: "boom = 1\n"}, [composed])
    assert any(unicodedata.normalize("NFC", k) == composed for k in report.refused), report
    assert not (worktree / composed).exists()


@needs_real_tar
def test_unprotected_names_are_unaffected_by_folding(make_cfg, fake, worktree):
    report = copy_out_with(
        make_cfg, fake, worktree, {"src/NEW.py": "ok = 1\n", "Conftest_helper.py": "x = 1\n"},
        ["conftest.py", "pytest.ini"],
    )
    assert report.refused == {}, report.refused
    assert "src/NEW.py" in report.applied and "Conftest_helper.py" in report.applied
