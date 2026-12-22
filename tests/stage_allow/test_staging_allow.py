"""Staging allowlist behaviour (SV-103): exact bytes, repo and path only."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from subagent.staging import SecretFound, copy_in, copy_out
from subagent.vm import VmConfig, VmConfigError
from tests.conftest import git_add_all
from tests.stage_allow.conftest import (
    entry,
    fake_key,
    make_allow_file,
    make_repo,
    sha256_file,
    write_tracked,
)


def _dst(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


def test_allowed_exact_file_stages(tmp_path, repo_and_secret):
    repo, target, rel, digest = repo_and_secret
    allow = make_allow_file(tmp_path / "allow" / "secrets.json", [entry(repo, rel, digest)])
    dst = _dst(tmp_path, "staged")
    manifest = copy_in(repo, dst, secret_allow_file=allow)
    assert rel in manifest
    assert (dst / rel).read_bytes() == target.read_bytes()
    assert manifest[rel].sha256 == digest


def test_one_changed_byte_is_refused(tmp_path, repo_and_secret):
    repo, target, rel, digest = repo_and_secret
    allow = make_allow_file(tmp_path / "allow" / "secrets.json", [entry(repo, rel, digest)])
    target.write_bytes(target.read_bytes() + b"\n")
    dst = _dst(tmp_path, "staged")
    with pytest.raises(SecretFound) as exc:
        copy_in(repo, dst, secret_allow_file=allow)
    assert exc.value.path == rel
    assert list(dst.iterdir()) == []


def test_same_bytes_at_another_path_is_refused(tmp_path, repo_and_secret):
    repo, target, rel, digest = repo_and_secret
    allow = make_allow_file(tmp_path / "allow" / "secrets.json", [entry(repo, rel, digest)])
    other = "a_copy.py"
    (repo / other).write_bytes(target.read_bytes())
    git_add_all(repo)
    dst = _dst(tmp_path, "staged")
    with pytest.raises(SecretFound) as exc:
        copy_in(repo, dst, secret_allow_file=allow)
    assert exc.value.path == other


def test_same_path_in_another_repo_is_refused(tmp_path, repo_and_secret):
    repo, target, rel, digest = repo_and_secret
    allow = make_allow_file(tmp_path / "allow" / "secrets.json", [entry(repo, rel, digest)])
    other_repo = make_repo(tmp_path / "other")
    write_tracked(other_repo, rel, target.read_bytes())
    dst = _dst(tmp_path, "staged")
    with pytest.raises(SecretFound) as exc:
        copy_in(other_repo, dst, secret_allow_file=allow)
    assert exc.value.path == rel


def test_second_unlisted_secret_file_is_refused(tmp_path, repo_and_secret):
    repo, target, rel, digest = repo_and_secret
    allow = make_allow_file(tmp_path / "allow" / "secrets.json", [entry(repo, rel, digest)])
    extra = "src/other_secret.txt"
    write_tracked(repo, extra, f"TOKEN={fake_key('y')}\n")
    dst = _dst(tmp_path, "staged")
    with pytest.raises(SecretFound) as exc:
        copy_in(repo, dst, secret_allow_file=allow)
    assert exc.value.path == extra


def test_worktree_matches_entries_for_its_main_repo(tmp_path):
    main = make_repo(tmp_path / "main")
    rel = "fixtures/leak.py"
    target = write_tracked(main, rel, f"KEY = {fake_key()!r}\n")
    assert target.exists()
    digest = sha256_file(target)
    git_add_all(main)
    subprocess_env_git(main, "commit", "-q", "-m", "init")
    allow = make_allow_file(tmp_path / "allow" / "secrets.json", [entry(main, rel, digest)])
    wt = tmp_path / "wt"
    subprocess_env_git(main, "worktree", "add", "-q", "-b", "wt", str(wt))
    assert (wt / ".git").is_file()
    dst = _dst(tmp_path, "staged")
    manifest = copy_in(wt, dst, secret_allow_file=allow)
    assert rel in manifest
    assert (dst / rel).read_bytes() == (wt / rel).read_bytes()


def subprocess_env_git(cwd: Path, *args: str) -> None:
    from tests.conftest import _git_run

    _git_run(cwd, *args)


def test_match_across_a_one_mib_chunk_border_is_found_and_needs_an_entry(tmp_path):
    repo = make_repo(tmp_path / "repo")
    rel = "chunk.bin"
    data = b"a" * ((1 << 20) - 1) + fake_key().encode() + b"\n"
    target = write_tracked(repo, rel, data)
    digest = sha256_file(target)
    allow = make_allow_file(tmp_path / "allow" / "secrets.json", [entry(repo, rel, digest)])
    dst1 = _dst(tmp_path, "staged1")
    with pytest.raises(SecretFound) as exc:
        copy_in(repo, dst1, secret_allow_file=make_allow_file(
            tmp_path / "other" / "empty.json", []))
    assert exc.value.path == rel
    dst2 = _dst(tmp_path, "staged2")
    manifest = copy_in(repo, dst2, secret_allow_file=allow)
    assert rel in manifest
    assert (dst2 / rel).read_bytes() == data


def _invalid_doc_entry(repo: Path, rel: str, digest: str) -> dict:
    return entry(repo, rel, digest)


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "invalid_json",
        "wrong_version",
        "bad_hash",
        "relative_path",
        "dotdot_path",
        "empty_reason",
        "unknown_key",
        "symlink",
        "group_writable",
        "world_writable",
        "inside_workspace",
    ],
)
def test_bad_allow_file_falls_back_to_strict_scan_with_one_warning(
    tmp_path, repo_and_secret, case
):
    repo, target, rel, digest = repo_and_secret
    valid = _invalid_doc_entry(repo, rel, digest)
    allow = tmp_path / "allow" / "secrets.json"
    allow.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(allow.parent, 0o700)
    if case == "missing":
        pass
    elif case == "invalid_json":
        allow.write_text("{not json", encoding="utf-8")
        os.chmod(allow, 0o600)
    elif case == "wrong_version":
        make_allow_file(allow, [valid], version=2)
    elif case == "bad_hash":
        bad = dict(valid, sha256="not-a-hash")
        make_allow_file(allow, [valid, bad])
    elif case == "relative_path":
        bad = dict(valid, path="fixtures/../leak.py")
        make_allow_file(allow, [valid, bad])
    elif case == "dotdot_path":
        bad = dict(valid, path="../outside.py")
        make_allow_file(allow, [valid, bad])
    elif case == "empty_reason":
        bad = dict(valid, reason="")
        make_allow_file(allow, [valid, bad])
    elif case == "unknown_key":
        bad = dict(valid, extra="nope")
        make_allow_file(allow, [valid, bad])
    elif case == "symlink":
        real = make_allow_file(tmp_path / "real.json", [valid])
        os.symlink(real, allow)
    elif case == "group_writable":
        make_allow_file(allow, [valid])
        os.chmod(allow, 0o660)
    elif case == "world_writable":
        make_allow_file(allow, [valid])
        os.chmod(allow, 0o606)
    elif case == "inside_workspace":
        inside = repo / "allow.json"
        make_allow_file(inside, [valid])
        allow = inside
    dst = _dst(tmp_path, f"staged-{case}")
    with pytest.warns(UserWarning) as recorded, pytest.raises(SecretFound):
        copy_in(repo, dst, secret_allow_file=allow)
    assert len(recorded) == 1
    assert list(dst.iterdir()) == []
    if allow.exists() and not allow.is_symlink():
        os.chmod(allow, 0o600)


def test_copy_out_stays_strict_with_an_allow_entry_present(tmp_path, repo_and_secret):
    repo, target, rel, digest = repo_and_secret
    allow = make_allow_file(tmp_path / "allow" / "secrets.json", [entry(repo, rel, digest)])
    dst = _dst(tmp_path, "staged")
    baseline = copy_in(repo, dst, secret_allow_file=allow)
    leaked = "src/worker_leak.txt"
    (dst / leaked).parent.mkdir(parents=True, exist_ok=True)
    (dst / leaked).write_text(f"KEY={fake_key('z')}\n", encoding="utf-8")
    report = copy_out(dst, repo, baseline, allowed_write_paths=["**"])
    assert leaked not in report.applied
    assert leaked in report.refused
    assert not (repo / leaked).exists()
    assert rel in report.refused


def test_no_allow_file_configured_is_the_current_behaviour(tmp_path):
    repo = make_repo(tmp_path / "repo")
    write_tracked(repo, "clean.txt", "ok\n")
    write_tracked(repo, "leak.txt", f"KEY={fake_key()!r}\n")
    dst = _dst(tmp_path, "staged")
    with pytest.raises(SecretFound) as exc:
        copy_in(repo, dst)
    assert exc.value.path == "leak.txt"
    assert list(dst.iterdir()) == []

    clean_repo = make_repo(tmp_path / "clean_repo")
    write_tracked(clean_repo, "clean.txt", "ok\n")
    dst2 = _dst(tmp_path, "staged2")
    manifest = copy_in(clean_repo, dst2)
    assert list(manifest) == ["clean.txt"]


def test_vm_config_secret_allow_file_expands_and_requires_absolute(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    cfg = VmConfig.from_table({"secret_allow_file": "~/secrets.json"})
    assert cfg.secret_allow_file == home / "secrets.json"
    assert cfg.secret_allow_file.is_absolute()
    with pytest.raises(VmConfigError):
        VmConfig.from_table({"secret_allow_file": "relative/secrets.json"})
    assert VmConfig.from_table({}).secret_allow_file is None

    from subagent import config

    bad = tmp_path / "bad.toml"
    bad.write_text('[vm]\nsecret_allow_file = "relative.json"\n', encoding="utf-8")
    with pytest.raises(config.ConfigError, match="secret_allow_file"):
        config.load(extra=bad)
