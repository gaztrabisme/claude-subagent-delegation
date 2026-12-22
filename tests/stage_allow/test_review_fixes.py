"""Regression tests for the round-1 staging review findings.

Secret-shaped values are always assembled at runtime so this file itself never
contains a literal the staging scanner would flag.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

import pytest

import subagent.staging as staging
from subagent.staging import (
    QuotaExceeded,
    SecretAllowError,
    SecretFound,
    SourceChanged,
    copy_in,
    load_secret_allow_entries,
)
from tests.stage_allow.conftest import (
    fake_key,
    make_repo,
    write_tracked,
)


def _minimal_secret(index: int) -> bytes:
    """The shortest real match for ``staging._SECRET_PATTERNS[index]``."""
    examples = [
        b"AKIA" + b"0" * 16,
        b"PRIVATE KEY" + b"-" * 5,
        b"sk" + b"-" + b"a" * 20,
        b"gh" + b"p_" + b"a" * 20,
        b"github" + b"_pat_" + b"a" * 20,
        b"AI" + b"za" + b"a" * 20,
        b"xox" + b"b-" + b"a" * 10,
        b"npm" + b"_" + b"a" * 16,
        b"ya" + b"29." + b"a" * 20,
        b"1//" + b"0" + b"a" * 30,
    ]
    return examples[index]


def test_every_pattern_minimal_match_is_shorter_than_the_overlap():
    overlap = staging._SCAN_OVERLAP_BYTES
    assert overlap == 256
    assert len(_minimal_secret(0)) == 20
    for index, pattern in enumerate(staging._SECRET_PATTERNS):
        sample = _minimal_secret(index)
        match = pattern.search(sample)
        assert match is not None, index
        assert match.group(0) == sample, index
        assert len(sample) < overlap, (index, len(sample))


@pytest.mark.parametrize("index", range(len(staging._SECRET_PATTERNS)))
def test_every_pattern_match_across_a_chunk_boundary_is_found(
    monkeypatch, index
):
    overlap = staging._SCAN_OVERLAP_BYTES
    chunk_size = 512
    monkeypatch.setattr(staging, "_SCAN_CHUNK_BYTES", chunk_size)
    sample = _minimal_secret(index)
    assert staging._SECRET_PATTERNS[index].search(sample) is not None
    suffix = b"|" * (overlap + len(sample))
    for offset in range(overlap + 1):
        data = b"." * (chunk_size - offset) + sample + suffix
        with tempfile.TemporaryFile() as handle:
            handle.write(data)
            handle.flush()
            handle.seek(0)
            with pytest.raises(SecretFound):
                staging._scan_fd(handle.fileno(), "boundary.bin")
            handle.seek(0)
            _, size, hit = staging._hash_scan_fd(handle.fileno())
        assert size == len(data)
        assert hit is True, offset


@pytest.mark.parametrize("tracked_only", [False, True])
def test_source_changed_between_scan_and_copy_is_refused(
    tmp_path: Path, monkeypatch, tracked_only: bool
):
    repo = make_repo(tmp_path / "repo")
    rel = "data.txt"
    write_tracked(repo, rel, b"clean before scan\n")
    dst = tmp_path / "staged"
    dst.mkdir()

    real_copy_items = staging._copy_items

    def mutate_then_copy(items, out):
        (repo / rel).write_bytes(b"mutated after scan\n")
        return real_copy_items(items, out)

    monkeypatch.setattr(staging, "_copy_items", mutate_then_copy)
    with pytest.raises(SourceChanged) as exc:
        copy_in(repo, dst, tracked_only=tracked_only)
    assert exc.value.path == rel
    assert list(dst.iterdir()) == []


def _write_allow_fixture(path: Path, raw: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    path.write_bytes(raw)
    os.chmod(path, 0o600)
    return path


def test_no_allowlist_raises_secret_at_the_matching_chunk_before_quota(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(staging, "_SCAN_CHUNK_BYTES", 64)
    data = fake_key().encode() + b"x" * 100
    path = tmp_path / "leak.txt"
    path.write_bytes(data)
    fd = os.open(path, os.O_RDONLY)
    try:
        with pytest.raises(SecretFound) as exc:
            staging._scan_fd(fd, "leak.txt", 64)
    finally:
        os.close(fd)
    assert exc.value.path == "leak.txt"


def test_allowlist_defers_the_secret_decision_until_end_of_file(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(staging, "_SCAN_CHUNK_BYTES", 64)
    repo = str(tmp_path / "repo")
    rel = "leak.txt"
    data = fake_key().encode() + b"x" * 100
    digest = hashlib.sha256(data).hexdigest()
    path = tmp_path / rel
    path.write_bytes(data)
    fd = os.open(path, os.O_RDONLY)
    try:
        with pytest.raises(QuotaExceeded):
            staging._scan_fd(
                fd,
                rel,
                64,
                secret_repo=repo,
                secret_allowed=frozenset({(repo, rel, digest)}),
            )
    finally:
        os.close(fd)


def test_deeply_nested_allow_json_is_a_secret_allow_error(tmp_path: Path):
    allow = _write_allow_fixture(
        tmp_path / "allow" / "secrets.json", b"[" * 5000
    )
    with pytest.raises(SecretAllowError):
        load_secret_allow_entries(allow)


def test_deeply_nested_allow_json_fails_closed_with_one_warning(
    tmp_path: Path,
):
    repo = make_repo(tmp_path / "repo")
    rel = "leak.txt"
    write_tracked(repo, rel, f"KEY={fake_key()!r}\n")
    allow = _write_allow_fixture(
        tmp_path / "allow" / "secrets.json", b"[" * 5000
    )
    dst = tmp_path / "staged"
    dst.mkdir()
    with pytest.warns(UserWarning) as recorded, pytest.raises(SecretFound):
        copy_in(repo, dst, secret_allow_file=allow)
    assert len(recorded) == 1
    assert list(dst.iterdir()) == []

def test_long_pem_header_is_still_found():
    """NemoChonk re-check: a header longer than any cap must still match (no fail-open)."""
    from subagent import staging
    data = b"-" * 5 + b"BEGIN " + b"A" * 500 + b" PRIVATE KEY" + b"-" * 5 + b"\nMIIE\n"
    assert any(p.search(data) for p in staging._SECRET_PATTERNS)

