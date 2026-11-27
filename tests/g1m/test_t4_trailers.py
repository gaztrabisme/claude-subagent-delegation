"""G1m item 3: T4 reads trailers in any paragraph, counts every Defect-id, warns on duplicate register ids."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.g5._helpers import git, make_repo, run_json, short

S = "post_merge_defects.py"
HDR = "| id | package | found | by | fixed in | note |\n|---|---|---|---|---|---|\n"


def msg_commit(repo: Path, message: str, name: str) -> str:
    (repo / name).write_text(name, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message, date="2026-11-10T12:00:00Z")
    return git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = make_repo(tmp_path)
    msg_commit(r, "init", "init.txt")
    return r


def go(repo: Path, register: Path | None = None) -> dict:
    return run_json(S, ["--repo", repo, "--base", "fuse", "--register", register or repo.parent / "none.md"])


def test_trailers_in_non_final_paragraph_are_counted(repo: Path) -> None:
    msg_commit(
        repo,
        "fix a\n\nBody text.\n\nFixes-pkg: R1a\nDefect-id: D-1\n\nCo-Authored-By: Someone <s@example.com>\n",
        "a.txt",
    )
    out = go(repo)
    assert out["packages"] == {"R1a": {"defects": 1, "ids": ["D-1"]}}
    assert out["total"] == 1


def test_trailer_block_followed_by_two_paragraphs(repo: Path) -> None:
    sha = msg_commit(
        repo,
        "fix b\n\nFixes-pkg: T12\n\nMore prose here.\n\nSigned-off-by: A <a@example.com>\n",
        "b.txt",
    )
    out = go(repo)
    assert out["packages"] == {"T12": {"defects": 1, "ids": [f"commit:{short(repo, sha)}"]}}


def test_fixes_pkg_and_defect_id_in_separate_paragraphs(repo: Path) -> None:
    msg_commit(repo, "fix c\n\nFixes-pkg: R1a\n\nBody.\n\nDefect-id: D-7\n", "c.txt")
    out = go(repo)
    assert out["packages"] == {"R1a": {"defects": 1, "ids": ["D-7"]}}


def test_every_defect_id_on_one_commit_counts(repo: Path) -> None:
    msg_commit(repo, "fix d\n\nBody.\n\nFixes-pkg: R1a\nDefect-id: D-1\nDefect-id: D-2\nDefect-id: D-3\n", "d.txt")
    out = go(repo)
    assert out["packages"]["R1a"] == {"defects": 3, "ids": ["D-1", "D-2", "D-3"]}
    assert out["total"] == 3 and out["from_commits"] == 3


def test_several_ids_apply_to_every_package(repo: Path) -> None:
    msg_commit(repo, "fix e\n\nFixes-pkg: R1a\nFixes-pkg: T12\nDefect-id: D-4\nDefect-id: D-5\n", "e.txt")
    out = go(repo)
    assert out["packages"]["R1a"]["ids"] == ["D-4", "D-5"]
    assert out["packages"]["T12"]["ids"] == ["D-4", "D-5"]
    assert out["total"] == 2


def test_several_ids_split_across_paragraphs(repo: Path) -> None:
    msg_commit(repo, "fix f\n\nFixes-pkg: R1a\nDefect-id: D-1\n\nnote\n\nDefect-id: D-2\n", "f.txt")
    out = go(repo)
    assert out["packages"]["R1a"]["ids"] == ["D-1", "D-2"]


def test_duplicate_register_id_warns(repo: Path, tmp_path: Path) -> None:
    reg = tmp_path / "reg.md"
    reg.write_text(
        "# R\n\n" + HDR
        + "| D-1 | R1a | 2026-11-12 | qa | abc1234 | one |\n"
        + "| D-1 | R1a | 2026-11-13 | qa | abc1234 | two |\n"
        + "| D-2 | T12 | 2026-11-12 | qa | abc1234 | three |\n",
        encoding="utf-8",
    )
    out = go(repo, reg)
    assert any("D-1" in w for w in out["warnings"])
    assert not any("D-2" in w for w in out["warnings"])
    assert out["total"] == 2  # a duplicate id is still one defect


def test_distinct_register_ids_no_warning(repo: Path, tmp_path: Path) -> None:  # guard
    reg = tmp_path / "reg.md"
    reg.write_text(
        "# R\n\n" + HDR
        + "| D-1 | R1a | 2026-11-12 | qa | abc1234 | one |\n"
        + "| D-2 | R1a | 2026-11-12 | qa | abc1234 | two |\n",
        encoding="utf-8",
    )
    assert go(repo, reg)["warnings"] == []


def test_plain_commit_still_ignored(repo: Path) -> None:  # guard
    msg_commit(repo, "plain\n\nJust prose, no trailers.\n", "p.txt")
    assert go(repo)["total"] == 0
