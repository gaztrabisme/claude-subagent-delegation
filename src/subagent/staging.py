from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import stat
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

DEFAULT_QUOTA_BYTES: int = 2 * 1024 * 1024 * 1024
DEFAULT_MAX_FILE_BYTES: int = 10 * 1024 * 1024
REPORT_FILE_CAP_BYTES: int = 64 * 1024

DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".git/",
    ".subagent/",
    ".env",
    ".env.*",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "*.pem",
    "*.key",
    "id_rsa*",
    "credentials.json",
)

AGENT_INSTRUCTION_FILES: frozenset[str] = frozenset(
    {"CLAUDE.md", "AGENTS.md", "GEMINI.md", ".mcp.json"}
)
AGENT_INSTRUCTION_FOLDED: frozenset[str] = frozenset(
    name.casefold() for name in AGENT_INSTRUCTION_FILES
)
REPORT_FILE_PATHS: frozenset[str] = frozenset(
    {".subagent/result.json", ".subagent/test_change_request.md"}
)

_SECRET_PATTERNS: tuple[re.Pattern[bytes], ...] = (
    re.compile(rb"AKIA[0-9A-Z]{16}"),
    re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(rb"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(rb"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(rb"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(rb"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(rb"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(rb"npm_[A-Za-z0-9_-]{16,}"),
)


_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW


class StagingError(Exception):
    pass


class SecretFound(StagingError):
    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(f"secret found in {path}")


class QuotaExceeded(StagingError):
    pass


@dataclass(frozen=True)
class ManifestEntry:
    sha256: str
    mode: int
    kind: Literal["file", "symlink"]


@dataclass
class Manifest(Mapping[str, ManifestEntry]):
    entries: dict[str, ManifestEntry] = field(default_factory=dict)

    def __getitem__(self, key: str) -> ManifestEntry:
        return self.entries[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)


@dataclass
class CopyOutReport:
    applied: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)
    result_json: bytes | None = None
    test_change_request: bytes | None = None


@dataclass(frozen=True)
class _Item:
    rel: str
    source: str
    kind: Literal["file", "symlink"]
    mode: int
    sha256: str
    size: int
    link: str | None = None


def _excluded(rel: str, name: str, patterns: Sequence[str]) -> bool:
    folded_rel = rel.casefold()
    folded_name = name.casefold()
    for raw in patterns:
        pattern = raw.strip()
        if not pattern:
            continue
        pattern = pattern.casefold()
        if pattern.endswith("/"):
            pattern = pattern[:-1]
        if "/" in pattern:
            if fnmatch.fnmatchcase(folded_rel, pattern):
                return True
        elif fnmatch.fnmatchcase(folded_name, pattern):
            return True
    return False


def _inside(root: str, target: str) -> bool:
    try:
        return os.path.commonpath((root, target)) == root
    except ValueError:
        return False


def _scan_file(path: str, rel: str, max_bytes: int | None = None) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    tail = b""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                raise QuotaExceeded(f"staging quota exceeded at {rel}")
            digest.update(chunk)
            probe = tail + chunk
            if any(pattern.search(probe) for pattern in _SECRET_PATTERNS):
                raise SecretFound(rel)
            tail = probe[-128:]
    finally:
        os.close(fd)
    return digest.hexdigest(), total


def _excluded_inodes(src: Path, patterns: Sequence[str]) -> set[tuple[int, int]]:
    inodes: set[tuple[int, int]] = set()

    def visit(directory: str, prefix: str) -> None:
        with os.scandir(directory) as scanned:
            ordered = sorted(scanned, key=lambda entry: entry.name)
        for entry in ordered:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if _excluded(rel, entry.name, patterns):
                inodes.add((info.st_dev, info.st_ino))
            if stat.S_ISDIR(info.st_mode):
                visit(entry.path, rel)

    visit(str(src), "")
    return inodes


def _collect(src: Path, patterns: Sequence[str], quota: int) -> list[_Item]:
    root = os.path.realpath(src)
    items: list[_Item] = []
    total = 0
    excluded_inodes = _excluded_inodes(src, patterns)

    def visit(directory: str, prefix: str) -> None:
        nonlocal total
        with os.scandir(directory) as scanned:
            ordered = sorted(scanned, key=lambda entry: entry.name)
        for entry in ordered:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise StagingError(f"cannot inspect {rel}") from exc
            is_dir = stat.S_ISDIR(info.st_mode)
            if _excluded(rel, entry.name, patterns):
                continue
            if (info.st_dev, info.st_ino) in excluded_inodes:
                continue
            if entry.is_symlink():
                target = os.readlink(entry.path)
                encoded = target.encode("utf-8")
                if not _inside(root, os.path.realpath(entry.path)):
                    continue
                digest = hashlib.sha256(encoded).hexdigest()
                items.append(
                    _Item(rel, entry.path, "symlink", info.st_mode,
                          digest, len(encoded), target)
                )
                continue
            if is_dir:
                visit(entry.path, rel)
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            remaining = quota - total
            if info.st_size > remaining:
                raise QuotaExceeded(f"staging quota exceeded at {rel}")
            digest, size = _scan_file(entry.path, rel, remaining)
            total += size
            if total > quota:
                raise QuotaExceeded(f"staging quota exceeded at {rel}")
            items.append(
                _Item(rel, entry.path, "file", info.st_mode, digest, size)
            )

    visit(str(src), "")
    return items


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def _remove_tree(path: str) -> None:
    with os.scandir(path) as scanned:
        entries = list(scanned)
    for entry in entries:
        if entry.is_dir(follow_symlinks=False):
            _remove_tree(entry.path)
            os.rmdir(entry.path)
        else:
            os.unlink(entry.path)


def _remove_tree_at(parent_fd: int, name: str) -> None:
    dir_fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    try:
        with os.scandir(dir_fd) as scanned:
            children = [entry.name for entry in scanned]
        for child in children:
            info = os.stat(child, dir_fd=dir_fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                _remove_tree_at(dir_fd, child)
                os.rmdir(child, dir_fd=dir_fd)
            else:
                os.unlink(child, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    os.rmdir(name, dir_fd=parent_fd)


def _copy_items(items: Sequence[_Item], dst: Path) -> None:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    for item in items:
        target = dst / item.rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if item.kind == "symlink":
            os.symlink(item.link or "", target)
            continue
        source_fd = os.open(item.source, os.O_RDONLY | nofollow)
        try:
            dest_fd = os.open(
                target,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow,
                stat.S_IMODE(item.mode),
            )
            try:
                while True:
                    chunk = os.read(source_fd, 1 << 20)
                    if not chunk:
                        break
                    _write_all(dest_fd, chunk)
                os.fchmod(dest_fd, stat.S_IMODE(item.mode))
            finally:
                os.close(dest_fd)
        finally:
            os.close(source_fd)


def copy_in(
    src: Path,
    dst: Path,
    *,
    exclude: Sequence[str] = DEFAULT_EXCLUDES,
    quota_bytes: int = DEFAULT_QUOTA_BYTES,
) -> Manifest:
    if not src.is_dir() or not dst.is_dir():
        raise StagingError("src and dst must be existing directories")
    try:
        with os.scandir(dst) as scanned:
            if next(scanned, None) is not None:
                raise StagingError("dst must be an empty directory")
    except OSError as exc:
        raise StagingError("cannot inspect dst") from exc
    patterns = tuple(DEFAULT_EXCLUDES) + tuple(exclude)
    try:
        items = _collect(src, patterns, quota_bytes)
        _copy_items(items, dst)
    except BaseException:
        _remove_tree(str(dst))
        raise
    entries = {
        item.rel: ManifestEntry(item.sha256, item.mode, item.kind)
        for item in items
    }
    return Manifest(entries)


def _casefolded_name(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _glob_match(path: str, pattern: str) -> bool:
    path_parts = path.split("/")
    pattern_parts = pattern.split("/")
    memo: dict[tuple[int, int], bool] = {}

    def walk(index: int, part: int) -> bool:
        key = (index, part)
        if key in memo:
            return memo[key]
        if part == len(pattern_parts):
            result = index == len(path_parts)
        elif pattern_parts[part] == "**":
            result = walk(index, part + 1) or (
                index < len(path_parts) and walk(index + 1, part)
            )
        elif index == len(path_parts):
            result = False
        else:
            result = fnmatch.fnmatchcase(
                path_parts[index], pattern_parts[part]
            ) and walk(index + 1, part + 1)
        memo[key] = result
        return result

    return walk(0, 0)


def _valid_rel(path: str) -> bool:
    if not path or path.startswith("/"):
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


def _is_valid_utf8_str(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _hash_fd(fd: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    while True:
        chunk = os.read(fd, 1 << 20)
        if not chunk:
            break
        total += len(chunk)
        digest.update(chunk)
    return digest.hexdigest(), total


def _scan_staged(staged: Path, max_file_bytes: int) -> tuple[dict[str, _Item], dict[str, str]]:
    found: dict[str, _Item] = {}
    refused: dict[str, str] = {}
    pending: list[tuple[str, str]] = [(str(staged), "")]
    while pending:
        directory, prefix = pending.pop()
        try:
            with os.scandir(directory) as scanned:
                ordered = sorted(scanned, key=lambda entry: entry.name)
        except OSError as exc:
            if prefix:
                refused[prefix] = f"cannot scan directory: {exc.strerror or exc}"
            continue
        for entry in ordered:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                refused[rel] = "cannot inspect entry"
                continue
            if not _is_valid_utf8_str(entry.name):
                refused[rel] = "name is not valid UTF-8"
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append((entry.path, rel))
                continue
            if stat.S_ISLNK(info.st_mode):
                try:
                    target = os.readlink(entry.path)
                except OSError:
                    refused[rel] = "cannot read symlink target"
                    continue
                if not _is_valid_utf8_str(target):
                    refused[rel] = "symlink target is not valid UTF-8"
                    continue
                encoded = target.encode("utf-8")
                digest = hashlib.sha256(encoded).hexdigest()
                found[rel] = _Item(
                    rel, entry.path, "symlink", info.st_mode,
                    digest, len(encoded), target,
                )
                continue
            if stat.S_ISREG(info.st_mode):
                if info.st_size > max_file_bytes:
                    refused[rel] = "file exceeds the size cap"
                    continue
                try:
                    fd = os.open(entry.path, os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK)
                except OSError:
                    refused[rel] = "cannot open file"
                    continue
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        refused[rel] = "entry is not a regular file"
                        continue
                    digest, size = _hash_fd(fd)
                finally:
                    os.close(fd)
                found[rel] = _Item(
                    rel, entry.path, "file", info.st_mode, digest, size
                )
                continue
            refused[rel] = "entry is not a regular file"
    return found, refused


def _open_parent(root_fd: int, parts: Sequence[str], create: bool) -> int:
    fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            try:
                next_fd = os.open(part, _DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                with suppress(FileExistsError):
                    os.mkdir(part, 0o755, dir_fd=fd)
                next_fd = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _stage_write(root_fd: int, item: _Item, parts: Sequence[str]) -> tuple[int, str]:
    """Write ``item`` to a temp name beside its target; return (parent_fd, name)."""
    parent_fd = _open_parent(root_fd, parts, create=True)
    temp_name = f".{os.getpid()}.{os.urandom(8).hex()}.tmp"
    try:
        source_fd = os.open(item.source, os.O_RDONLY | _NOFOLLOW)
        try:
            temp_fd = os.open(
                temp_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
                stat.S_IMODE(item.mode) & 0o777,
                dir_fd=parent_fd,
            )
            try:
                while True:
                    chunk = os.read(source_fd, 1 << 20)
                    if not chunk:
                        break
                    _write_all(temp_fd, chunk)
                os.fchmod(temp_fd, stat.S_IMODE(item.mode) & 0o777)
            finally:
                os.close(temp_fd)
        finally:
            os.close(source_fd)
        return parent_fd, temp_name
    except BaseException:
        with suppress(OSError):
            os.unlink(temp_name, dir_fd=parent_fd)
        os.close(parent_fd)
        raise


def _commit_write(parent_fd: int, temp_name: str, name: str) -> None:
    """Rename a staged temp over ``name``; swap a directory aside, never lose it."""
    try:
        dst_info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        dst_info = None
    if dst_info is not None and stat.S_ISLNK(dst_info.st_mode):
        with suppress(OSError):
            os.unlink(temp_name, dir_fd=parent_fd)
        raise OSError("dst entry is a symlink")
    backup: str | None = None
    if dst_info is not None and stat.S_ISDIR(dst_info.st_mode):
        backup = f".{os.getpid()}.{os.urandom(8).hex()}.bak"
        os.rename(name, backup, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    try:
        os.replace(temp_name, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    except BaseException:
        if backup is not None:
            with suppress(OSError):
                os.rename(backup, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        with suppress(OSError):
            os.unlink(temp_name, dir_fd=parent_fd)
        raise
    if backup is not None:
        with suppress(OSError):
            _remove_tree_at(parent_fd, backup)


def _apply_delete(root_fd: int, parts: Sequence[str]) -> bool:
    parent_fd = _open_parent(root_fd, parts, create=False)
    try:
        try:
            dst_info = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(dst_info.st_mode):
            raise OSError("dst entry is a symlink")
        os.unlink(parts[-1], dir_fd=parent_fd)
        return True
    except FileNotFoundError:
        return False
    finally:
        os.close(parent_fd)


def _move_aside(root_fd: int, parts: Sequence[str]) -> tuple[int, str]:
    """Rename a path to a backup name; return (parent_fd, backup) or (-1, "")."""
    parent_fd = _open_parent(root_fd, parts, create=False)
    try:
        info = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        os.close(parent_fd)
        return -1, ""
    except OSError:
        os.close(parent_fd)
        raise
    if stat.S_ISLNK(info.st_mode):
        os.close(parent_fd)
        raise OSError("dst entry is a symlink")
    backup = f".{os.getpid()}.{os.urandom(8).hex()}.old"
    try:
        os.rename(parts[-1], backup, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    except BaseException:
        os.close(parent_fd)
        raise
    return parent_fd, backup


def copy_out(
    staged: Path,
    dst: Path,
    baseline: Manifest,
    *,
    allowed_write_paths: Sequence[str],
    allow_agent_files: bool = False,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> CopyOutReport:
    report = CopyOutReport()
    current, scan_refused = _scan_staged(staged, max_file_bytes)
    for rel, reason in scan_refused.items():
        report.refused[rel] = reason
    known = baseline.entries

    staged_fd: int | None = None
    try:
        staged_fd = os.open(staged, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW)
    except OSError:
        staged_fd = None
    if staged_fd is not None:
        sub_fd: int | None = None
        try:
            try:
                sub_fd = os.open(
                    ".subagent",
                    os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW,
                    dir_fd=staged_fd,
                )
            except FileNotFoundError:
                pass
            except OSError:
                report.refused[".subagent"] = "report path is not a regular directory"
            if sub_fd is not None:
                try:
                    for rel, name in (
                        (".subagent/result.json", "result.json"),
                        (".subagent/test_change_request.md", "test_change_request.md"),
                    ):
                        try:
                            fd = os.open(
                                name,
                                os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK,
                                dir_fd=sub_fd,
                            )
                        except FileNotFoundError:
                            continue
                        except OSError:
                            report.refused[rel] = "report path is not readable"
                            continue
                        try:
                            fi = os.fstat(fd)
                            refused: str | None = None
                            data: bytes | None = None
                            if not (
                                stat.S_ISREG(fi.st_mode)
                                and fi.st_nlink == 1
                                and fi.st_size <= REPORT_FILE_CAP_BYTES
                            ):
                                refused = "report path is not a regular file"
                            else:
                                chunks: list[bytes] = []
                                total = 0
                                over_cap = False
                                while True:
                                    chunk = os.read(fd, 1 << 20)
                                    if not chunk:
                                        break
                                    total += len(chunk)
                                    if total > REPORT_FILE_CAP_BYTES:
                                        over_cap = True
                                        break
                                    chunks.append(chunk)
                                if over_cap:
                                    refused = "report file exceeds its size cap"
                                else:
                                    data = b"".join(chunks)
                            if refused is not None:
                                report.refused[rel] = refused
                            elif data is not None:
                                if rel == ".subagent/result.json":
                                    report.result_json = data
                                else:
                                    report.test_change_request = data
                        finally:
                            os.close(fd)
                finally:
                    os.close(sub_fd)
        finally:
            os.close(staged_fd)

    changes: set[str] = set()
    for rel, base in known.items():
        if rel in REPORT_FILE_PATHS:
            continue
        if any(
            rel == r or rel.startswith(r + "/") for r in scan_refused
        ):
            continue
        item = current.get(rel)
        if item is None or item.kind != base.kind or item.sha256 != base.sha256:
            changes.add(rel)
    for rel in current:
        if rel not in known and rel not in REPORT_FILE_PATHS:
            changes.add(rel)

    try:
        name_max = os.pathconf(str(dst), "PC_NAME_MAX")
    except (OSError, ValueError):
        name_max = 255

    pending: list[tuple[str, bool]] = []
    for rel in sorted(changes):
        item = current.get(rel)
        if not _valid_rel(rel):
            report.refused[rel] = "path is absolute or contains '..'"
            continue
        parts = rel.split("/")
        folded_parts = [_casefolded_name(part) for part in parts]
        if any(part == ".git" for part in folded_parts):
            report.refused[rel] = "changes under .git are always refused"
            continue
        if any(part == ".subagent" for part in folded_parts):
            report.refused[rel] = "changes under .subagent are always refused"
            continue
        if item is not None and item.kind == "symlink":
            report.refused[rel] = "staged symlinks are always refused"
            continue
        if item is not None and item.size > max_file_bytes:
            report.refused[rel] = "file exceeds the size cap"
            continue
        encoded_name = parts[-1].encode("utf-8", "surrogatepass")
        if item is not None and len(encoded_name) > name_max:
            report.refused[rel] = "file name is too long to write"
            continue
        if _casefolded_name(parts[-1]) in AGENT_INSTRUCTION_FOLDED and not allow_agent_files:
            report.refused[rel] = "agent instruction files are refused"
            continue
        if not any(_glob_match(rel, pattern) for pattern in allowed_write_paths):
            report.refused[rel] = "path is not allowed to be written"
            continue
        pending.append((rel, item is None))

    # C1: fold groups are all-or-nothing. A write is refused when it collides
    # with another pending write or with a dst path that survives; every delete
    # in a fold group whose write was refused is refused too.
    while True:
        refused_write_folds = {
            _casefolded_name(rel)
            for rel in report.refused
            if rel in current or rel in scan_refused
        }
        kept: list[tuple[str, bool]] = []
        for rel, is_delete in pending:
            if is_delete and _casefolded_name(rel) in refused_write_folds:
                report.refused[rel] = "paired write was refused"
            else:
                kept.append((rel, is_delete))
        pending = kept
        deleted = {rel for rel, is_delete in pending if is_delete}
        written_rels = [rel for rel, is_delete in pending if not is_delete]
        by_fold: dict[str, list[str]] = {}
        for rel in written_rels:
            by_fold.setdefault(_casefolded_name(rel), []).append(rel)
        collided: set[str] = set()
        for fold, rels in by_fold.items():
            if len(rels) > 1:
                collided.update(rels)
                continue
            rel = rels[0]
            if any(
                other != rel
                and other not in deleted
                and _casefolded_name(other) == fold
                for other in known
            ):
                collided.add(rel)
        if not collided:
            break
        for rel in collided:
            report.refused[rel] = "path collides after casefold/NFC normalization"
        pending = [
            (rel, is_delete) for rel, is_delete in pending if rel not in collided
        ]
        if not pending:
            break
    pending.sort(key=lambda item: (0 if item[1] else 1, item[0]))

    if not pending:
        return report
    try:
        root_fd = os.open(dst, _DIR_FLAGS)
    except OSError:
        for rel, _ in pending:
            report.refused[rel] = "destination directory is not safe"
        return report
    writes = [rel for rel, is_delete in pending if not is_delete]
    deletes = [rel for rel, is_delete in pending if is_delete]
    write_folds = {_casefolded_name(rel) for rel in writes}
    write_prefixes = tuple(rel + "/" for rel in writes)
    paired = {rel for rel in deletes if _casefolded_name(rel) in write_folds}
    under = {rel for rel in deletes if rel.startswith(write_prefixes)}
    early = [rel for rel in deletes if rel not in paired and rel not in under]
    deferred = [rel for rel in deletes if rel in paired or rel in under]

    def run_delete(rel: str) -> None:
        try:
            if _apply_delete(root_fd, rel.split("/")):
                report.applied.append(rel)
        except OSError as exc:
            report.refused[rel] = exc.strerror or "cannot apply change"

    def refuse_write(rel: str, exc: OSError, resolved: set[str]) -> None:
        report.refused[rel] = exc.strerror or "cannot apply change"
        fold = _casefolded_name(rel)
        for drel in deferred:
            if drel in resolved:
                continue
            if _casefolded_name(drel) == fold or drel.startswith(rel + "/"):
                report.refused[drel] = "underlying write was refused"
                resolved.add(drel)

    try:
        for rel in early:
            run_delete(rel)
        resolved: set[str] = set()
        for rel in writes:
            parts = rel.split("/")
            try:
                parent_fd, temp_name = _stage_write(root_fd, current[rel], parts)
            except OSError as exc:
                refuse_write(rel, exc, resolved)
                continue
            backups: list[tuple[int, str, str]] = []
            failed: OSError | None = None
            try:
                for drel in deferred:
                    if drel in resolved or _casefolded_name(drel) != _casefolded_name(rel):
                        continue
                    try:
                        bfd, bname = _move_aside(root_fd, drel.split("/"))
                    except OSError as exc:
                        failed = exc
                        break
                    if bfd >= 0:
                        backups.append((bfd, bname, drel.split("/")[-1]))
                if failed is None:
                    try:
                        _commit_write(parent_fd, temp_name, parts[-1])
                    except OSError as exc:
                        failed = exc
            finally:
                if failed is not None:
                    with suppress(OSError):
                        os.unlink(temp_name, dir_fd=parent_fd)
                    for bfd, bname, original in backups:
                        with suppress(OSError):
                            os.rename(
                                bname, original, src_dir_fd=bfd, dst_dir_fd=bfd
                            )
                elif backups:
                    for bfd, bname, _ in backups:
                        with suppress(OSError):
                            info = os.stat(
                                bname, dir_fd=bfd, follow_symlinks=False
                            )
                            if stat.S_ISDIR(info.st_mode):
                                _remove_tree_at(bfd, bname)
                            else:
                                os.unlink(bname, dir_fd=bfd)
                for bfd, _, _ in backups:
                    with suppress(OSError):
                        os.close(bfd)
                os.close(parent_fd)
            if failed is not None:
                refuse_write(rel, failed, resolved)
                continue
            report.applied.append(rel)
            for drel in deferred:
                if drel in resolved:
                    continue
                if drel.startswith(rel + "/"):
                    report.applied.append(drel)
                    resolved.add(drel)
                elif _casefolded_name(drel) == _casefolded_name(rel):
                    resolved.add(drel)
    finally:
        os.close(root_fd)
    return report
