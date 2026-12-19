from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

import pytest

from subagent.staging import (
    DEFAULT_EXCLUDES,
    DEFAULT_QUOTA_BYTES,
    REPORT_FILE_CAP_BYTES,
    Manifest,
    ManifestEntry,
    QuotaExceeded,
    SecretFound,
    StagingError,
    copy_out,
)
from subagent.staging import (
    copy_in as _staging_copy_in,
)
from tests.conftest import git_add_all, git_init_repo


def copy_in(src: Path, dst: Path, **kwargs):
    """Track every fixture file before the tracked-only copy-in reads the worktree."""
    if (src / ".git").is_dir():
        git_add_all(src)
    return _staging_copy_in(src, dst, **kwargs)


def _write(base: Path, rel: str, data: str | bytes = "ok\n") -> Path:
    target = base / rel
    if rel.split("/")[0] == ".git" and (base / ".git" / "HEAD").exists():
        return target  # never clobber the real repository's metadata
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        target.write_bytes(data)
    else:
        target.write_text(data, encoding="utf-8")
    return target


def _make_pair(tmp_path: Path) -> tuple[Path, Path]:
    src = tmp_path / "src"
    staged = tmp_path / "staged"
    src.mkdir()
    staged.mkdir()
    git_init_repo(src)
    (src / ".git" / "config").unlink()
    return src, staged


def test_copy_in_copies_files_and_returns_manifest(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    payload = b"print('hello')\n"
    f = _write(src, "pkg/app.py", payload)
    os.chmod(f, 0o750)

    assert DEFAULT_QUOTA_BYTES == 2 * 1024 * 1024 * 1024
    assert ".git/" in DEFAULT_EXCLUDES

    manifest = copy_in(src, staged)

    assert isinstance(manifest, Manifest)
    assert (staged / "pkg/app.py").read_bytes() == payload
    assert "pkg/app.py" in manifest
    assert len(manifest) == 1
    entry = manifest["pkg/app.py"]
    assert isinstance(entry, ManifestEntry)
    assert entry.kind == "file"
    assert entry.sha256 == hashlib.sha256(payload).hexdigest()
    assert stat.S_IMODE(entry.mode) == 0o750


def test_copy_in_requires_empty_dst(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "a.txt", "a\n")
    _write(staged, "existing.txt", "busy\n")

    with pytest.raises(StagingError):
        copy_in(src, staged)


def test_copy_in_excludes_all_defaults(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "src/main.py", "x = 1\n")
    fake_sk = "sk-" + "a1b2c3d4e5f6g7h8i9j0k1"
    excluded_paths = [
        ".git/HEAD",
        ".git/config",
        ".subagent/state.json",
        ".env",
        ".env.local",
        "sub/.env.production",
        ".npmrc",
        "sub/.npmrc",
        ".pypirc",
        ".netrc",
        "cert.pem",
        "certs/ca.pem",
        "server.key",
        "id_rsa",
        "id_rsa.pub",
        "credentials.json",
        "gcp/credentials.json",
    ]
    for rel in excluded_paths:
        content = f"TOKEN={fake_sk}\n" if rel == ".env" else "secret\n"
        _write(src, rel, content)

    manifest = copy_in(src, staged)

    assert list(manifest) == ["src/main.py"]
    assert (staged / "src/main.py").is_file()
    for rel in excluded_paths:
        assert not (staged / rel).exists(), f"excluded path was copied: {rel}"


def test_copy_in_custom_exclude_keeps_mandatory_excludes(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "keep.txt", "ok\n")
    _write(src, "debug.log", "noise\n")
    _write(src, ".git/config", "[core]\n")
    _write(src, ".env", "A=1\n")

    manifest = copy_in(src, staged, exclude=["*.log"])

    assert list(manifest) == ["keep.txt"]
    assert not (staged / "debug.log").exists()
    assert not (staged / ".git").exists()
    assert not (staged / ".env").exists()


def test_copy_in_symlinks_internal_kept_external_excluded(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = _write(outside, "secret.txt", "outside-data\n")
    _write(src, "real.txt", "inside-data\n")

    (src / "internal_link").symlink_to("real.txt")
    (src / "external_link").symlink_to(outside_file)
    (src / "external_dir").symlink_to(outside)
    (src / "broken_external").symlink_to("../outside/missing.txt")

    manifest = copy_in(src, staged)

    assert (staged / "real.txt").is_file()
    dst_internal = staged / "internal_link"
    assert dst_internal.is_symlink()
    assert os.readlink(dst_internal) == "real.txt"
    assert manifest["internal_link"].kind == "symlink"

    for name in ("external_link", "external_dir", "broken_external"):
        candidate = staged / name
        assert not candidate.exists()
        assert not candidate.is_symlink()
        assert name not in manifest


@pytest.mark.parametrize(
    "secret",
    [
        "AKIA" + "0123456789ABCDEF",
        "-----BEGIN " + "RSA PRIVATE KEY-----",
        "sk-" + "a1b2c3d4e5f6g7h8i9j0k1",
        "ghp_" + ("a1b2c3d4e5f6" * 3),
        "xox" + "b-1234567890-abcdef",
        "xox" + "a-1234567890-abcdef",
        "xox" + "p-1234567890-abcdef",
    ],
)
def test_copy_in_secret_scan_raises_and_leaves_dst_empty(
    tmp_path: Path, secret: str
) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "aaa_clean.txt", "safe content\n")
    _write(src, "sub/leak.txt", f"token = {secret}\n")

    with pytest.raises(SecretFound) as exc_info:
        copy_in(src, staged)

    exc = exc_info.value
    assert exc.path == "sub/leak.txt"
    assert "sub/leak.txt" in str(exc)
    assert secret not in str(exc)
    assert secret not in repr(exc)
    assert list(staged.iterdir()) == []


def test_copy_in_quota_exceeded_leaves_dst_empty(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "a.bin", b"x" * 60)
    _write(src, "b.bin", b"y" * 60)

    with pytest.raises(QuotaExceeded):
        copy_in(src, staged, quota_bytes=100)

    assert list(staged.iterdir()) == []


def test_copy_out_allowed_create_modify_delete_preserves_excluded(
    tmp_path: Path,
) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "keep.txt", "keep\n")
    _write(src, "modify.txt", "v1\n")
    _write(src, "delete.txt", "gone\n")
    _write(src, ".env", "LOCAL=1\n")
    _write(src, ".git/HEAD", "ref: refs/heads/main\n")

    baseline = copy_in(src, staged)

    _write(staged, "src/new.py", "print(1)\n")
    _write(staged, "modify.txt", "v2\n")
    (staged / "delete.txt").unlink()

    report = copy_out(
        staged,
        src,
        baseline,
        allowed_write_paths=["src/*.py", "modify.txt", "delete.txt"],
    )

    assert set(report.applied) == {"src/new.py", "modify.txt", "delete.txt"}
    assert report.refused == {}
    assert (src / "src/new.py").read_text(encoding="utf-8") == "print(1)\n"
    assert (src / "modify.txt").read_text(encoding="utf-8") == "v2\n"
    assert not (src / "delete.txt").exists()
    assert (src / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert (src / ".env").read_text(encoding="utf-8") == "LOCAL=1\n"
    assert (src / ".git/HEAD").read_text(encoding="utf-8") == "ref: refs/heads/main\n"


def test_copy_out_rename_as_delete_plus_create(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "old.txt", "body\n")
    _write(src, "locked.txt", "stay\n")

    baseline = copy_in(src, staged)

    (staged / "old.txt").rename(staged / "new.txt")
    (staged / "locked.txt").rename(staged / "unlocked.txt")

    report = copy_out(
        staged,
        src,
        baseline,
        allowed_write_paths=["old.txt", "new.txt", "unlocked.txt"],
    )

    assert set(report.applied) == {"old.txt", "new.txt", "unlocked.txt"}
    assert "locked.txt" in report.refused
    assert not (src / "old.txt").exists()
    assert (src / "new.txt").read_text(encoding="utf-8") == "body\n"
    assert (src / "locked.txt").read_text(encoding="utf-8") == "stay\n"
    assert (src / "unlocked.txt").read_text(encoding="utf-8") == "stay\n"


def test_copy_out_refuses_changes_outside_allow_list(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "locked.txt", "original\n")
    _write(src, "kept.txt", "still-here\n")

    baseline = copy_in(src, staged)

    _write(staged, "extra.txt", "unwanted\n")
    _write(staged, "locked.txt", "tampered\n")
    (staged / "kept.txt").unlink()

    report = copy_out(staged, src, baseline, allowed_write_paths=["allowed/**"])

    assert report.applied == []
    assert {"extra.txt", "locked.txt", "kept.txt"}.issubset(report.refused)
    assert not (src / "extra.txt").exists()
    assert (src / "locked.txt").read_text(encoding="utf-8") == "original\n"
    assert (src / "kept.txt").read_text(encoding="utf-8") == "still-here\n"


def test_copy_out_always_refuses_git_and_non_report_subagent(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "a.txt", "a\n")
    baseline = copy_in(src, staged)

    _write(staged, ".git/hooks/pre-commit", "#!/bin/sh\necho pwn\n")
    _write(staged, ".git/config", "[core]\n")
    _write(staged, ".subagent/state.json", '{"pwn": true}\n')

    report = copy_out(
        staged,
        src,
        baseline,
        allowed_write_paths=["**", ".git/**", ".subagent/**"],
    )

    assert report.applied == []
    assert {".git/hooks/pre-commit", ".git/config", ".subagent/state.json"}.issubset(
        report.refused
    )
    assert not (src / ".git/hooks/pre-commit").exists()
    assert not (src / ".git/config").exists()
    assert not (src / ".subagent/state.json").exists()


def test_copy_out_captures_report_files_without_writing(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "a.txt", "a\n")
    baseline = copy_in(src, staged)

    result_bytes = b'{"verdict": "PASS"}\n'
    tcr_bytes = b"# Change request\nPlease update test.\n"
    _write(staged, ".subagent/result.json", result_bytes)
    _write(staged, ".subagent/test_change_request.md", tcr_bytes)

    assert REPORT_FILE_CAP_BYTES == 64 * 1024
    report = copy_out(staged, src, baseline, allowed_write_paths=[])

    assert report.result_json == result_bytes
    assert report.test_change_request == tcr_bytes
    assert report.applied == []
    assert report.refused == {}
    assert not (src / ".subagent/result.json").exists()
    assert not (src / ".subagent/test_change_request.md").exists()


def test_copy_out_rejects_oversized_or_symlink_report_files(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "real.md", "hi\n")
    baseline = copy_in(src, staged)

    _write(staged, ".subagent/result.json", b"x" * (REPORT_FILE_CAP_BYTES + 1))
    (staged / ".subagent").mkdir(exist_ok=True)
    (staged / ".subagent/test_change_request.md").symlink_to("../real.md")

    report = copy_out(staged, src, baseline, allowed_write_paths=["**"])

    assert report.result_json is None
    assert report.test_change_request is None
    assert ".subagent/result.json" in report.refused
    assert ".subagent/test_change_request.md" in report.refused
    assert not (src / ".subagent").exists()


def test_copy_out_refuses_worker_symlinks(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "real.txt", "real\n")
    _write(src, "replace.txt", "keep-me\n")
    baseline = copy_in(src, staged)

    (staged / "new_link.txt").symlink_to("real.txt")
    (staged / "replace.txt").unlink()
    (staged / "replace.txt").symlink_to("real.txt")

    report = copy_out(staged, src, baseline, allowed_write_paths=["**"])

    assert report.applied == []
    assert {"new_link.txt", "replace.txt"}.issubset(report.refused)
    assert not (src / "new_link.txt").exists()
    assert not (src / "new_link.txt").is_symlink()
    assert not (src / "replace.txt").is_symlink()
    assert (src / "replace.txt").read_text(encoding="utf-8") == "keep-me\n"


def test_copy_out_refuses_symlinked_dst_component(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    _write(outside, "x", "orig\n")
    _write(src, "sub/x", "orig\n")

    baseline = copy_in(src, staged)

    (src / "sub/x").unlink()
    (src / "sub").rmdir()
    (src / "sub").symlink_to(outside)
    _write(staged, "sub/x", "pwned\n")

    report = copy_out(staged, src, baseline, allowed_write_paths=["sub/**"])

    assert (outside / "x").read_text(encoding="utf-8") == "orig\n"
    assert "sub/x" in report.refused
    assert "sub/x" not in report.applied


def test_copy_out_refuses_dotdot_and_absolute_paths(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(tmp_path, "outside.txt", "safe\n")
    baseline = Manifest(
        entries={
            "../outside.txt": ManifestEntry(
                sha256="0" * 64, mode=0o100644, kind="file"
            ),
            "/tmp/abs.txt": ManifestEntry(
                sha256="0" * 64, mode=0o100644, kind="file"
            ),
        }
    )

    report = copy_out(
        staged, src, baseline, allowed_write_paths=["**", "../**", "/tmp/**"]
    )

    assert (tmp_path / "outside.txt").read_text(encoding="utf-8") == "safe\n"
    assert "../outside.txt" in report.refused
    assert "/tmp/abs.txt" in report.refused
    assert report.applied == []


def test_copy_out_refuses_files_over_size_cap(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    baseline = copy_in(src, staged)
    _write(staged, "big.bin", b"a" * 200)

    report = copy_out(
        staged,
        src,
        baseline,
        allowed_write_paths=["**"],
        max_file_bytes=100,
    )

    assert "big.bin" in report.refused
    assert "big.bin" not in report.applied
    assert not (src / "big.bin").exists()


def test_copy_out_agent_files_refused_by_default_and_allowed_with_flag(
    tmp_path: Path,
) -> None:
    src, staged = _make_pair(tmp_path)
    baseline = copy_in(src, staged)
    agent_files = [
        "CLAUDE.md",
        "AGENTS.md",
        "GEMINI.md",
        ".mcp.json",
        "sub/AGENTS.md",
    ]
    for rel in agent_files:
        _write(staged, rel, f"# {rel}\n")

    r_default = copy_out(staged, src, baseline, allowed_write_paths=["**"])
    assert r_default.applied == []
    assert set(agent_files).issubset(r_default.refused)
    for rel in agent_files:
        assert not (src / rel).exists()

    r_unlisted = copy_out(
        staged,
        src,
        baseline,
        allowed_write_paths=["src/**"],
        allow_agent_files=True,
    )
    assert r_unlisted.applied == []
    assert set(agent_files).issubset(r_unlisted.refused)

    r_allowed = copy_out(
        staged,
        src,
        baseline,
        allowed_write_paths=["**"],
        allow_agent_files=True,
    )
    assert set(r_allowed.applied) == set(agent_files)
    assert r_allowed.refused == {}
    for rel in agent_files:
        assert (src / rel).read_text(encoding="utf-8") == f"# {rel}\n"
