from __future__ import annotations

import os
import signal
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TypeVar

import pytest

from subagent.staging import copy_in, copy_out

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
    src, staged = tmp_path / f"src{suffix}", tmp_path / f"staged{suffix}"
    src.mkdir()
    staged.mkdir()
    return src, staged


def _run_with_alarm(seconds: int, fn: Callable[[], _T]) -> _T:
    def _on_alarm(_signum: int, _frame: object) -> None:
        raise TimeoutError(f"operation blocked for >{seconds}s")

    old = signal.signal(signal.SIGALRM, _on_alarm)
    signal.alarm(seconds)
    try:
        return fn()
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def test_b3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dst1, staged1 = _make_pair(tmp_path, "_sym")
    baseline1 = copy_in(dst1, staged1, tracked_only=False)
    outside = tmp_path / "outside"
    outside.mkdir()
    _write(outside, "result.json", b'{"secret": 1}\n')
    _write(outside, "test_change_request.md", b"secret-tcr\n")
    (staged1 / ".subagent").symlink_to(outside)

    r1 = copy_out(staged1, dst1, baseline1, allowed_write_paths=["**"])
    assert r1.result_json is None and r1.test_change_request is None
    assert ".subagent" in r1.refused

    dst2, real_parent = tmp_path / "dst2", tmp_path / "real_parent"
    dst2.mkdir()
    real_staged = real_parent / "staged"
    real_staged.mkdir(parents=True)
    baseline2 = copy_in(dst2, real_staged, tracked_only=False)
    payload = b'{"verdict": "PASS"}\n'
    _write(real_staged, ".subagent/result.json", payload)
    link_parent = tmp_path / "link_parent"
    link_parent.symlink_to(real_parent)
    staged2 = link_parent / "staged"

    real_open = os.open
    opens: list[tuple[str, int, int | None]] = []

    def spy_open(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        opens.append((os.fsdecode(os.fspath(path)), flags, dir_fd))
        return real_open(path, flags, mode, dir_fd=dir_fd)

    with monkeypatch.context() as mp:
        mp.setattr(os, "open", spy_open)
        r2 = copy_out(staged2, dst2, baseline2, allowed_write_paths=["**"])

    assert r2.result_json == payload and r2.test_change_request is None and r2.refused == {}
    staged_paths = (os.fspath(staged2), os.fspath(real_staged))
    assert any(p in staged_paths and d is None and (f & os.O_NOFOLLOW) for p, f, d in opens)
    assert any(p == ".subagent" and d is not None and (f & os.O_NOFOLLOW) for p, f, d in opens)
    assert any(p == "result.json" and d is not None and (f & os.O_NOFOLLOW) for p, f, d in opens)


def test_n1(tmp_path: Path) -> None:
    dst, staged = _make_pair(tmp_path)
    _write(dst, "target.txt", "keep\n")
    (dst / "link").symlink_to("target.txt")
    (dst / "old").symlink_to("target.txt")
    baseline = copy_in(dst, staged, tracked_only=False)
    (staged / "link").unlink()
    _write(staged, "link", "clobber\n")
    (staged / "old").unlink()

    report = copy_out(staged, dst, baseline, allowed_write_paths=["**"])
    assert "link" in report.refused and "old" in report.refused
    assert "link" not in report.applied and "old" not in report.applied
    assert (dst / "link").is_symlink() and os.readlink(dst / "link") == "target.txt"
    assert (dst / "old").is_symlink() and os.readlink(dst / "old") == "target.txt"
    assert (dst / "target.txt").read_text(encoding="utf-8") == "keep\n"


def test_n2(tmp_path: Path) -> None:
    dst, staged = _make_pair(tmp_path)
    for name in ("big.txt", "locked.txt", "pipe.txt"):
        _write(dst, name, f"orig-{name}\n")
    baseline = copy_in(dst, staged, tracked_only=False)
    os.truncate(staged / "big.txt", 128)
    os.chmod(staged / "locked.txt", 0o000)
    (staged / "pipe.txt").unlink()
    os.mkfifo(staged / "pipe.txt")
    try:
        report = _run_with_alarm(
            10,
            lambda: copy_out(
                staged, dst, baseline, allowed_write_paths=["**"], max_file_bytes=64
            ),
        )
        for name in ("big.txt", "locked.txt", "pipe.txt"):
            assert name in report.refused and name not in report.applied
            assert (dst / name).read_text(encoding="utf-8") == f"orig-{name}\n"
    finally:
        with suppress(OSError):
            os.chmod(staged / "locked.txt", 0o644)
