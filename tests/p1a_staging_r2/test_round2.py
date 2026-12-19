from __future__ import annotations

import errno
import os
import signal
import socket
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TypeVar

import pytest

from subagent.staging import (
    QuotaExceeded,
    SecretFound,
    copy_in,
    copy_out,
)
from tests.conftest import (
    git_add_all,
    git_add_paths,
    git_init_repo,
    git_track_placeholder,
)

_T = TypeVar("_T")


def _write(base: Path, rel: str, data: str | bytes = "ok\n") -> Path:
    target = base / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        target.write_bytes(data)
    else:
        target.write_text(data, encoding="utf-8")
    return target


def _make_pair(tmp_path: Path, suffix: str = "") -> tuple[Path, Path]:
    src = tmp_path / f"src{suffix}"
    staged = tmp_path / f"staged{suffix}"
    src.mkdir()
    staged.mkdir()
    return src, staged


def _is_case_insensitive(directory: Path) -> bool:
    probe_dir = directory / "_case_probe"
    probe_dir.mkdir(exist_ok=True)
    probe_a = probe_dir / "a"
    probe_a.write_text("", encoding="utf-8")
    try:
        return (probe_dir / "A").exists()
    finally:
        probe_a.unlink(missing_ok=True)


def _run_with_alarm(seconds: int, fn: Callable[[], _T]) -> _T:
    def _on_alarm(_signum: int, _frame: object) -> None:
        raise TimeoutError(f"operation blocked for >{seconds}s")

    old_handler = signal.signal(signal.SIGALRM, _on_alarm)
    signal.alarm(seconds)
    try:
        return fn()
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old_handler)


def _make_deep_tree(root: Path, depth: int) -> None:
    root.mkdir()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for _ in range(depth):
            os.mkdir("d", 0o755, dir_fd=fd)
            next_fd = os.open("d", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        leaf_fd = os.open(
            "leaf.txt",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o644,
            dir_fd=fd,
        )
        try:
            os.write(leaf_fd, b"deep\n")
        finally:
            os.close(leaf_fd)
    finally:
        os.close(fd)


def _remove_deep_tree(root: Path) -> None:
    if not root.exists():
        return
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        while True:
            try:
                d_fd = os.open("d", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            except FileNotFoundError:
                break
            try:
                os.rename("d", "next_d", src_dir_fd=d_fd, dst_dir_fd=root_fd)
            except FileNotFoundError:
                with suppress(FileNotFoundError):
                    os.unlink("leaf.txt", dir_fd=d_fd)
                os.close(d_fd)
                os.rmdir("d", dir_fd=root_fd)
                break
            os.close(d_fd)
            os.rmdir("d", dir_fd=root_fd)
            os.rename("next_d", "d", src_dir_fd=root_fd, dst_dir_fd=root_fd)
    finally:
        os.close(root_fd)
    root.rmdir()


def test_b1_case_insensitive_and_nested_hard_denies(tmp_path: Path) -> None:
    if not _is_case_insensitive(tmp_path):
        pytest.skip("requires a case-insensitive filesystem")

    dst1, staged1 = _make_pair(tmp_path, "_1")
    _write(dst1, ".git/HEAD", "ref: refs/heads/main\n")
    baseline1 = copy_in(dst1, staged1, tracked_only=False)

    denied1 = {
        ".GIT/x",
        "vendor/sub/.git/config",
        ".SUBAGENT/config.toml",
        "src/claude.md",
        "docs/Agents.MD",
        "pkg/.MCP.json",
    }
    for rel in denied1:
        _write(staged1, rel, "pwn\n")
    _write(staged1, "src/ok.py", "x = 1\n")

    r1 = copy_out(staged1, dst1, baseline1, allowed_write_paths=["**"])
    assert r1.applied == ["src/ok.py"]
    assert denied1.issubset(r1.refused)
    for rel in denied1:
        assert not (dst1 / rel).exists()
    assert (dst1 / ".git/HEAD").read_text(encoding="utf-8") == "ref: refs/heads/main\n"

    dst2, staged2 = _make_pair(tmp_path, "_2")
    baseline2 = copy_in(dst2, staged2, tracked_only=False)
    _write(staged2, ".Git/hooks/pre-commit", "#!/bin/sh\necho pwn\n")
    r2 = copy_out(staged2, dst2, baseline2, allowed_write_paths=["**"])
    assert r2.applied == []
    assert ".Git/hooks/pre-commit" in r2.refused
    assert not (dst2 / ".Git/hooks/pre-commit").exists()

    dst3, staged3 = _make_pair(tmp_path, "_3")
    baseline3 = copy_in(dst3, staged3, tracked_only=False)
    for rel in (".GIT/x", "vendor/sub/.git/config", ".SUBAGENT/config.toml"):
        _write(staged3, rel, "pwn\n")
    agent_rel = {"src/claude.md", "docs/Agents.MD", "pkg/.MCP.json"}
    for rel in agent_rel:
        _write(staged3, rel, f"# {rel}\n")

    r3 = copy_out(
        staged3, dst3, baseline3, allowed_write_paths=["**"], allow_agent_files=True
    )
    assert set(r3.applied) == agent_rel
    assert {".GIT/x", "vendor/sub/.git/config", ".SUBAGENT/config.toml"}.issubset(r3.refused)
    for rel in agent_rel:
        assert (dst3 / rel).is_file()


def test_b2_hostile_staged_tree_never_crashes_or_blocks(tmp_path: Path) -> None:
    dst, staged = _make_pair(tmp_path)
    baseline = copy_in(dst, staged, tracked_only=False)

    sparse = staged / "sparse.bin"
    sparse.touch()
    os.truncate(sparse, 1 << 40)

    mode0 = _write(staged, "mode000.txt", "unreadable\n")
    os.chmod(mode0, 0o000)

    os.symlink(b"bad_\xff_target", os.fsencode(staged / "bad_utf8_link"))
    _make_deep_tree(staged / "deep", 2000)
    os.mkfifo(staged / "fifo_entry")

    old_cwd = os.getcwd()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        os.chdir(staged)
        srv.bind("sock_entry")
    finally:
        os.chdir(old_cwd)
        srv.close()

    _write(staged, "good.txt", "ok\n")

    try:
        report = _run_with_alarm(
            20, lambda: copy_out(staged, dst, baseline, allowed_write_paths=["**"])
        )
        assert report.applied == ["good.txt"]
        assert (dst / "good.txt").read_text(encoding="utf-8") == "ok\n"
        expected_refused = {
            "sparse.bin",
            "mode000.txt",
            "bad_utf8_link",
            "fifo_entry",
            "sock_entry",
        }
        assert expected_refused.issubset(report.refused)
        assert any(k == "deep" or k.startswith("deep/") for k in report.refused)
        for name in (*expected_refused, "deep"):
            target = dst / name
            assert not target.exists() and not target.is_symlink()
    finally:
        with suppress(OSError):
            os.chmod(mode0, 0o644)
        _remove_deep_tree(staged / "deep")


def test_b3_report_files_refuse_hardlink_fifo_symlink(tmp_path: Path) -> None:
    dst1, staged1 = _make_pair(tmp_path, "_hlink")
    baseline1 = copy_in(dst1, staged1, tracked_only=False)
    decoy1 = _write(staged1, "decoy.json", b'{"verdict": "PASS"}\n')
    (staged1 / ".subagent").mkdir()
    os.link(decoy1, staged1 / ".subagent/result.json")
    assert (staged1 / ".subagent/result.json").stat().st_nlink > 1
    r1 = copy_out(staged1, dst1, baseline1, allowed_write_paths=["**"])
    assert r1.result_json is None
    assert ".subagent/result.json" in r1.refused
    assert not (dst1 / ".subagent/result.json").exists()

    dst2, staged2 = _make_pair(tmp_path, "_fifo")
    baseline2 = copy_in(dst2, staged2, tracked_only=False)
    (staged2 / ".subagent").mkdir()
    os.mkfifo(staged2 / ".subagent/result.json")
    r2 = _run_with_alarm(
        20, lambda: copy_out(staged2, dst2, baseline2, allowed_write_paths=["**"])
    )
    assert r2.result_json is None
    assert ".subagent/result.json" in r2.refused
    assert not (dst2 / ".subagent/result.json").exists()

    dst3, staged3 = _make_pair(tmp_path, "_sym")
    baseline3 = copy_in(dst3, staged3, tracked_only=False)
    _write(staged3, "decoy.json", b'{"verdict": "PASS"}\n')
    (staged3 / ".subagent").mkdir()
    (staged3 / ".subagent/result.json").symlink_to("../decoy.json")
    r3 = copy_out(staged3, dst3, baseline3, allowed_write_paths=["**"])
    assert r3.result_json is None
    assert ".subagent/result.json" in r3.refused
    assert not (dst3 / ".subagent/result.json").exists()


def test_b4_atomic_replace_no_hardlink_overwrite_and_strip_special_bits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dst1, staged1 = _make_pair(tmp_path, "_hlink")
    target = _write(dst1, "shared.txt", "original\n")
    outside_link = tmp_path / "outside_hardlink.txt"
    os.link(target, outside_link)
    baseline1 = copy_in(dst1, staged1, tracked_only=False)
    _write(staged1, "shared.txt", "updated\n")

    r1 = copy_out(staged1, dst1, baseline1, allowed_write_paths=["**"])
    assert r1.applied == ["shared.txt"]
    assert (dst1 / "shared.txt").read_text(encoding="utf-8") == "updated\n"
    assert outside_link.read_text(encoding="utf-8") == "original\n"

    dst2, staged2 = _make_pair(tmp_path, "_atomic")
    _write(dst2, "atomic.txt", b"original-intact\n")
    baseline2 = copy_in(dst2, staged2, tracked_only=False)
    _write(staged2, "atomic.txt", b"X" * ((2 << 20) + 4096))

    real_read = os.read
    real_write = os.write
    wrote_chunk = False

    def spy_write(fd: int, data: bytes | memoryview) -> int:
        nonlocal wrote_chunk
        if fd > 2 and len(data) >= 4096:
            wrote_chunk = True
        return real_write(fd, data)

    def spy_read(fd: int, count: int) -> bytes:
        if wrote_chunk and fd > 2 and count >= 4096:
            raise OSError(errno.EIO, "simulated read failure")
        return real_read(fd, count)

    with monkeypatch.context() as mp:
        mp.setattr(os, "write", spy_write)
        mp.setattr(os, "read", spy_read)
        r2 = copy_out(staged2, dst2, baseline2, allowed_write_paths=["**"])

    assert "atomic.txt" in r2.refused
    assert "atomic.txt" not in r2.applied
    assert (dst2 / "atomic.txt").read_bytes() == b"original-intact\n"
    assert [p.name for p in dst2.iterdir()] == ["atomic.txt"]

    dst3, staged3 = _make_pair(tmp_path, "_modes")
    _write(dst3, "mod_suid.sh", "#!/bin/sh\n")
    baseline3 = copy_in(dst3, staged3, tracked_only=False)
    modes = {
        "suid.sh": 0o4755,
        "sgid.sh": 0o2755,
        "sticky.sh": 0o1755,
        "all_special.sh": 0o7755,
        "mod_suid.sh": 0o4755,
    }
    for name, mode in modes.items():
        p = _write(staged3, name, f"#!/bin/sh\n# {name}\n")
        os.chmod(p, mode)

    r3 = copy_out(staged3, dst3, baseline3, allowed_write_paths=["**"])
    assert set(r3.applied) == set(modes)
    for name in modes:
        assert ((dst3 / name).stat().st_mode & 0o7000) == 0


def test_b5_copy_in_secrets_case_excludes_git_file_and_hardlink(
    tmp_path: Path,
) -> None:
    secrets = (
        "sk-" + "ant-" + "a1b2c3d4e5f6g7h8i9j0",
        "sk-" + "proj-" + "A1B2C3D4E5F6G7H8I9J0",
    )
    for idx, secret in enumerate(secrets):
        src, staged = _make_pair(tmp_path, f"_sec{idx}")
        _write(src, "cfg.txt", f"KEY={secret}\n")
        git_init_repo(src)
        git_add_all(src)
        with pytest.raises(SecretFound) as exc_info:
            copy_in(src, staged)
        exc = exc_info.value
        assert exc.path == "cfg.txt"
        assert "cfg.txt" in str(exc)
        assert secret not in str(exc)
        assert secret not in repr(exc)
        assert list(staged.iterdir()) == []

    src, staged = _make_pair(tmp_path, "_excl")
    _write(src, "keep.txt", "safe\n")
    fake_ant = "sk-" + "ant-" + "0123456789abcdefghij"
    env_file = _write(src, ".ENV", f"SECRET={fake_ant}\n")
    _write(src, ".Npmrc", "//registry.npmjs.org/:_authToken=dummy\n")
    _write(src, "ID_RSA", "dummy-key\n")
    _write(src, ".git", "gitdir: ../.git/worktrees/p1a\n")
    os.link(env_file, src / "notes.txt")
    (src / ".git").unlink()
    git_init_repo(src)
    git_add_all(src)

    # v2 (tracked-only copy-in): the tracked hard link notes.txt is scanned and
    # carries the secret, so the whole copy fails closed instead of skipping it.
    with pytest.raises(SecretFound) as exc_info:
        copy_in(src, staged)
    assert exc_info.value.path == "notes.txt"
    assert fake_ant not in str(exc_info.value)
    assert list(staged.iterdir()) == []


def test_b6_copy_in_enforces_quota_from_stat_on_sparse_file(tmp_path: Path) -> None:
    src, staged = _make_pair(tmp_path)
    _write(src, "small.txt", "ok\n")
    sparse = src / "sparse.bin"
    sparse.touch()
    os.truncate(sparse, 1 << 40)
    git_init_repo(src)
    git_add_paths(src, "small.txt")
    git_track_placeholder(src, "sparse.bin")

    start = time.monotonic()
    with pytest.raises(QuotaExceeded):
        _run_with_alarm(10, lambda: copy_in(src, staged, quota_bytes=1024 * 1024))
    elapsed = time.monotonic() - start

    assert elapsed < 5.0
    assert list(staged.iterdir()) == []
