from __future__ import annotations

import errno
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import unicodedata
import warnings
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
    # The fixed tail only: every "-----BEGIN ... PRIVATE KEY-----" header contains it,
    # whatever the middle length, and 16 bytes fit the scan overlap (no cap to fail open).
    re.compile(rb"PRIVATE KEY-----"),
    re.compile(rb"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(rb"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(rb"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(rb"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(rb"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(rb"npm_[A-Za-z0-9_-]{16,}"),
    # Google OAuth (v2.1 agy token-copy lane): access token, offline refresh token.
    re.compile(rb"ya29\.[0-9A-Za-z_-]{20,}"),
    re.compile(rb"1//0[0-9A-Za-z_-]{30,}"),
)
_SCAN_CHUNK_BYTES = 1 << 20
# Bytes of the previous chunk kept with each new chunk so a secret match
# that crosses a read boundary is still found. Every pattern's longest
# match must stay below this window.
_SCAN_OVERLAP_BYTES = 256
_COPY_OUT_SECRET = "secret-shaped content; not copied out"
_SECRET_ALLOW_MAX_BYTES = 4 * 1024 * 1024
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_ALLOW_ENTRY_KEYS = frozenset({"repo", "path", "sha256", "reason"})


_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW

# Exactly the temp names _stage_write creates: "." + pid + "." + 16 hex + ".tmp".
_STALE_TEMP_RE = re.compile(r"^\.\d+\.[0-9a-f]{16}\.tmp$")
# Hard-link probes. They are extra links to data we already own, so a crash-left
# one is safe to sweep; _own_entry_name also keeps copy_in from staging one.
_PROBE_RE = re.compile(r"^\.\d+\.[0-9a-f]{16}\.(?:linkprobe|probe)$")
# Moved-aside baseline data. Deliberately distinct from _STALE_TEMP_RE: these
# hold host data, so a crash leaving one must never be swept automatically.
_HOLD_RE = re.compile(r"^\.\d+\.[0-9a-f]{16}\.hold$")
_SWEEP_RE = re.compile(r"^\.\d+\.[0-9a-f]{16}\.(?:tmp|linkprobe|probe)$")

_HOST_CHANGED = "changed on host since copy_in"

_NO_HARDLINK_ERRNOS = {
    errno.EPERM,
    errno.ENOTSUP,
    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
    errno.ENOSYS,
}


def _own_entry_name(name: str) -> bool:
    """Whether *name* is one of our own crash-left temp/hold/probe names."""
    return bool(
        _STALE_TEMP_RE.fullmatch(name)
        or _PROBE_RE.fullmatch(name)
        or _HOLD_RE.fullmatch(name)
    )


class StagingError(Exception):
    pass


class SecretFound(StagingError):
    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(f"secret found in {path}")


class SourceChanged(StagingError):
    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(f"source changed between scan and copy: {path}")


class QuotaExceeded(StagingError):
    pass


class SecretAllowError(Exception):
    pass


class SecretAllowMissing(SecretAllowError):
    pass


@dataclass(frozen=True)
class SecretAllowEntry:
    repo: str
    path: str
    sha256: str
    reason: str


def _canonical_repo(repo: str) -> str:
    return os.path.realpath(os.path.abspath(repo))


def _valid_allow_rel(path: object) -> bool:
    if not isinstance(path, str) or not path or "\0" in path:
        return False
    if path.startswith("/"):
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


def _parse_secret_allow_bytes(raw: bytes) -> tuple[SecretAllowEntry, ...]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise SecretAllowError(f"not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SecretAllowError("must hold a JSON object")
    if set(data) != {"version", "entries"}:
        raise SecretAllowError("must hold exactly 'version' and 'entries'")
    if type(data["version"]) is not int or data["version"] != 1:
        raise SecretAllowError("version must be 1")
    raw_entries = data["entries"]
    if not isinstance(raw_entries, list):
        raise SecretAllowError("entries must be a list")
    parsed: list[SecretAllowEntry] = []
    for item in raw_entries:
        if not isinstance(item, dict):
            raise SecretAllowError("each entry must be an object")
        if set(item) != _ALLOW_ENTRY_KEYS:
            raise SecretAllowError(
                "each entry must hold exactly repo, path, sha256 and reason"
            )
        repo = item["repo"]
        if (
            not isinstance(repo, str)
            or not repo
            or "\0" in repo
            or not os.path.isabs(repo)
            or ".." in Path(repo).parts
        ):
            raise SecretAllowError("entry repo must be an absolute path")
        path = item["path"]
        if not _valid_allow_rel(path):
            raise SecretAllowError("entry path must be a repo-relative posix path")
        digest = item["sha256"]
        if not isinstance(digest, str) or _SHA256_HEX_RE.fullmatch(digest) is None:
            raise SecretAllowError("entry sha256 must be 64 lowercase hex characters")
        reason = item["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise SecretAllowError("entry reason must be nonempty text")
        parsed.append(SecretAllowEntry(repo, path, digest, reason))
    return tuple(parsed)


def _owner_checked_secret_allow_bytes(
    path: str | Path,
    workspace: str | Path | None,
    write_roots: Sequence[str | Path],
) -> bytes:
    from .config import ConfigError, check_owner_layer, path_inside_roots

    target = Path(path).expanduser()
    if not target.is_absolute() or "\0" in str(target):
        raise SecretAllowError("path must be absolute")
    roots: list[str | Path] = []
    if workspace is not None:
        roots.append(workspace)
    roots.extend(write_roots)
    if roots and path_inside_roots(target, roots):
        raise SecretAllowError("lies inside the workspace or a worker write root")
    try:
        present = check_owner_layer(target)
    except ConfigError as exc:
        raise SecretAllowError(str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise SecretAllowError(f"cannot check its owner: {exc}") from exc
    if not present:
        raise SecretAllowMissing("file does not exist")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(target), flags)
    except FileNotFoundError as exc:
        raise SecretAllowMissing("file does not exist") from exc
    except OSError as exc:
        raise SecretAllowError(f"cannot be opened: {exc.strerror or exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise SecretAllowError("not a regular file")
        if info.st_uid != os.getuid():
            raise SecretAllowError("not owned by the server user")
        if info.st_mode & 0o022:
            raise SecretAllowError("group- or world-writable")
        if info.st_nlink > 1:
            raise SecretAllowError("has another hard link")
        handle = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with handle:
        try:
            raw = handle.read(_SECRET_ALLOW_MAX_BYTES + 1)
        except OSError as exc:
            raise SecretAllowError(
                f"cannot be read: {exc.strerror or exc}"
            ) from exc
    if len(raw) > _SECRET_ALLOW_MAX_BYTES:
        raise SecretAllowError(
            f"larger than {_SECRET_ALLOW_MAX_BYTES} bytes"
        )
    return raw


def load_secret_allow_entries(
    path: str | Path,
    *,
    workspace: str | Path | None = None,
    write_roots: Sequence[str | Path] = (),
) -> tuple[SecretAllowEntry, ...]:
    """Read and validate the allow file, fail closed on any owner or schema fault."""
    raw = _owner_checked_secret_allow_bytes(path, workspace, write_roots)
    return _parse_secret_allow_bytes(raw)


def load_secret_allowlist(
    path: str | Path,
    *,
    workspace: str | Path | None = None,
    write_roots: Sequence[str | Path] = (),
) -> frozenset[tuple[str, str, str]]:
    """The allowed (repo, path, sha256) set; any fault warns once and allows nothing."""
    try:
        entries = load_secret_allow_entries(
            path, workspace=workspace, write_roots=write_roots
        )
    except SecretAllowError as exc:
        warnings.warn(
            f"secret_allow_file {path}: {exc}; using strict secret scan",
            UserWarning,
            stacklevel=2,
        )
        return frozenset()
    return frozenset(
        (_canonical_repo(item.repo), item.path, item.sha256) for item in entries
    )


def write_secret_allow_file(
    path: str | Path, entries: Sequence[SecretAllowEntry]
) -> None:
    """Write the allow file atomically (temp file beside it + os.replace), mode 600."""
    target = Path(path).expanduser()
    if not target.is_absolute():
        raise SecretAllowError("path must be absolute")
    payload = {
        "version": 1,
        "entries": [
            {
                "repo": item.repo,
                "path": item.path,
                "sha256": item.sha256,
                "reason": item.reason,
            }
            for item in entries
        ],
    }
    data = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SecretAllowError(
            f"cannot create its directory: {exc.strerror or exc}"
        ) from exc
    temp_name: Path | None = None
    fd = -1
    for _ in range(16):
        candidate = target.parent / (
            f".{target.name}.{os.getpid()}.{os.urandom(8).hex()}.tmp"
        )
        try:
            fd = os.open(
                candidate,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
                0o600,
            )
        except FileExistsError:
            continue
        except OSError as exc:
            raise SecretAllowError(
                f"cannot create its temp file: {exc.strerror or exc}"
            ) from exc
        temp_name = candidate
        break
    if temp_name is None:
        raise SecretAllowError("cannot allocate a temp file")
    try:
        try:
            _write_all(fd, data)
            os.fchmod(fd, 0o600)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp_name, target)
    except OSError as exc:
        with suppress(OSError):
            os.unlink(temp_name)
        raise SecretAllowError(f"cannot be written: {exc.strerror or exc}") from exc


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
    # Held-aside files from an earlier crash. They hold host data, so they are
    # reported and left in place, never swept or deleted.
    leftovers: list[str] = field(default_factory=list)
    # Digests of regular files actually delivered, used to bind independent review.
    delivered_sha256: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Item:
    rel: str
    source: str
    kind: Literal["file", "symlink"]
    mode: int
    sha256: str
    size: int
    link: str | None = None
    # When set, the source is reopened through this root with O_NOFOLLOW on
    # every path component instead of trusting item.source as a path.
    source_root: str | None = None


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


def _scan_fd(
    fd: int,
    rel: str,
    max_bytes: int | None = None,
    *,
    secret_repo: str | None = None,
    secret_allowed: frozenset[tuple[str, str, str]] = frozenset(),
) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    tail = b""
    matched = False
    defer = bool(secret_allowed) and secret_repo is not None
    while True:
        chunk = os.read(fd, _SCAN_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if max_bytes is not None and total > max_bytes:
            raise QuotaExceeded(f"staging quota exceeded at {rel}")
        digest.update(chunk)
        probe = tail + chunk
        if not matched and any(pattern.search(probe) for pattern in _SECRET_PATTERNS):
            if not defer:
                raise SecretFound(rel)
            matched = True
        tail = probe[-_SCAN_OVERLAP_BYTES:]
    sha256 = digest.hexdigest()
    if matched and not (
        secret_repo is not None
        and (secret_repo, rel, sha256) in secret_allowed
    ):
        raise SecretFound(rel)
    return sha256, total


def _scan_file(
    path: str,
    rel: str,
    max_bytes: int | None = None,
    *,
    secret_repo: str | None = None,
    secret_allowed: frozenset[tuple[str, str, str]] = frozenset(),
) -> tuple[str, int]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        return _scan_fd(
            fd, rel, max_bytes,
            secret_repo=secret_repo, secret_allowed=secret_allowed,
        )
    finally:
        os.close(fd)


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
            if _own_entry_name(entry.name):
                continue
            if _excluded(rel, entry.name, patterns):
                inodes.add((info.st_dev, info.st_ino))
            if stat.S_ISDIR(info.st_mode):
                visit(entry.path, rel)

    visit(str(src), "")
    return inodes


def _collect(
    src: Path,
    patterns: Sequence[str],
    quota: int,
    *,
    secret_repo: str | None = None,
    secret_allowed: frozenset[tuple[str, str, str]] = frozenset(),
) -> list[_Item]:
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
            if _own_entry_name(entry.name):
                continue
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
            digest, size = _scan_file(
                entry.path, rel, remaining,
                secret_repo=secret_repo, secret_allowed=secret_allowed,
            )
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


def _copy_fd_checked(
    source_fd: int, dest_fd: int, expected_sha256: str, rel: str
) -> None:
    """Copy *source_fd* to *dest_fd*, refusing bytes that changed since scan."""
    digest = hashlib.sha256()
    while True:
        chunk = os.read(source_fd, _SCAN_CHUNK_BYTES)
        if not chunk:
            break
        digest.update(chunk)
        _write_all(dest_fd, chunk)
    if digest.hexdigest() != expected_sha256:
        raise SourceChanged(rel)


def _copy_items(items: Sequence[_Item], dst: Path) -> None:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    for item in items:
        target = dst / item.rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if item.kind == "symlink":
            os.symlink(item.link or "", target)
            continue
        if item.source_root is not None:
            try:
                root_fd = os.open(item.source_root, _DIR_FLAGS)
            except OSError as exc:
                raise StagingError(f"cannot open source root for {item.rel}") from exc
            try:
                source_fd = _open_selected_file(root_fd, item.rel)
            finally:
                os.close(root_fd)
            if source_fd is None:
                raise StagingError(f"cannot open staged source {item.rel}")
        else:
            source_fd = os.open(item.source, os.O_RDONLY | nofollow)
        try:
            dest_fd = os.open(
                target,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow,
                stat.S_IMODE(item.mode),
            )
            copied = False
            try:
                _copy_fd_checked(
                    source_fd, dest_fd, item.sha256, item.rel
                )
                os.fchmod(dest_fd, stat.S_IMODE(item.mode))
                copied = True
            finally:
                os.close(dest_fd)
                if not copied:
                    with suppress(OSError):
                        os.unlink(target)
        finally:
            os.close(source_fd)


def _clear_dir(path: Path) -> None:
    for entry in list(os.scandir(path)):
        (shutil.rmtree if entry.is_dir(follow_symlinks=False) else os.unlink)(entry.path)


def _git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }


def _git_output(src: str | Path, *args: str) -> bytes:
    """Run one read-only git listing in *src*; fail closed if git cannot list it."""
    try:
        result = subprocess.run(
            [
                "git",
                "-c", "core.fsmonitor=false",
                "-c", "core.hooksPath=/dev/null",
                "-C", str(src), *args,
            ],
            capture_output=True,
            env=_git_env(),
            check=False,
        )
    except OSError as exc:
        raise StagingError(f"cannot run git to list the worktree: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise StagingError(f"cannot list git files in {src}: {detail or 'git failed'}")
    return result.stdout


def _git_paths(src: Path, *args: str) -> list[str]:
    return [
        item.decode("utf-8", "surrogateescape")
        for item in _git_output(src, *args).split(b"\0")
        if item
    ]


def _git_repo_top(src: Path) -> str:
    """The resolved top level of *src*'s main git repository (worktree-safe)."""
    raw = _git_output(src, "rev-parse", "--git-common-dir")
    lines = raw.decode("utf-8", "surrogateescape").splitlines()
    if not lines or not lines[0].strip():
        raise StagingError(f"git did not report a common dir for {src}")
    common = Path(lines[0].strip())
    if not common.is_absolute():
        common = Path(src) / common
    try:
        common = common.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise StagingError(f"cannot resolve git common dir for {src}: {exc}") from exc
    if common.name != ".git":
        raise StagingError(f"unexpected git common dir for {src}: {common}")
    top = common.parent
    if not top.is_dir():
        raise StagingError(f"git repository top for {src} is not a directory: {top}")
    return str(top)


def _scan_allow_file(path: Path) -> tuple[str, tuple[int, ...]] | None:
    """Hash one regular file and report which secret patterns occur, if any."""
    try:
        fd = os.open(str(path), os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        digest = hashlib.sha256()
        tail = b""
        hits: set[int] = set()
        while True:
            chunk = os.read(fd, _SCAN_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            probe = tail + chunk
            for index, pattern in enumerate(_SECRET_PATTERNS):
                if index not in hits and pattern.search(probe):
                    hits.add(index)
            tail = probe[-_SCAN_OVERLAP_BYTES:]
        return digest.hexdigest(), tuple(sorted(hits))
    except OSError:
        return None
    finally:
        os.close(fd)


def _safe_allow_patterns(patterns: Sequence[str]) -> tuple[str, ...]:
    """Allowlist globs that stay inside the worktree and out of git/subagent state."""
    safe: list[str] = []
    for raw in patterns:
        if not isinstance(raw, str):
            continue
        pattern = raw.strip()
        if not pattern or pattern.startswith(("/", "~")):
            continue
        parts = pattern.split("/")
        if any(part == ".." for part in parts):
            continue
        folded = [part.casefold() for part in parts if part not in ("", ".")]
        if any(part in (".git", ".subagent") for part in folded):
            continue
        safe.append(pattern)
    return tuple(safe)


def _tracked_selection(src: Path, allow: Sequence[str]) -> list[str]:
    tracked = _git_paths(src, "ls-files", "-z")
    patterns = _safe_allow_patterns(allow)
    if not patterns:
        return tracked
    untracked = _git_paths(src, "ls-files", "--others", "--exclude-standard", "-z")
    extra = [
        rel for rel in untracked
        if any(_glob_match(rel, pattern) for pattern in patterns)
        and not any(part.casefold() in (".git", ".subagent") for part in rel.split("/"))
    ]
    return [*tracked, *extra]


def _open_selected_file(root_fd: int, rel: str) -> int | None:
    """Open *rel* below *root_fd*, refusing any symlink in any component."""
    parts = rel.split("/")
    try:
        parent_fd = _open_parent(root_fd, parts, create=False)
    except OSError:
        return None
    try:
        fd = os.open(
            parts[-1],
            os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK,
            dir_fd=parent_fd,
        )
    except OSError:
        return None
    finally:
        os.close(parent_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None
    except OSError:
        os.close(fd)
        return None
    return fd


def _excluded_selection(parts: list[str], patterns: Sequence[str]) -> bool:
    return _own_entry_name(parts[-1]) or any(
        _excluded("/".join(parts[: index + 1]), part, patterns)
        for index, part in enumerate(parts)
    )


def verify_only_refusal(src: Path, paths: Sequence[str]) -> str | None:
    """Preflight private inputs without reading their contents or staging other files.

    Copy-in remains authoritative for content, quota and digest checks. A
    copy_in_allow match cannot substitute for a tracked acceptance file.
    """
    if not paths:
        return None
    try:
        tracked = set(_tracked_selection(src, ()))
        root_fd = os.open(src, _DIR_FLAGS)
        try:
            for rel in paths:
                eligible = (rel in tracked and _valid_rel(rel)
                            and not _excluded_selection(rel.split("/"), DEFAULT_EXCLUDES))
                fd = _open_selected_file(root_fd, rel) if eligible else None
                if fd is None:
                    return f"verify_only requires a tracked regular file without symlinks: {rel}"
                os.close(fd)
        finally:
            os.close(root_fd)
    except (OSError, StagingError):
        return "verify_only: cannot inspect the worktree's tracked files"
    return None


def _collect_selected(
    src: Path,
    rels: Sequence[str],
    patterns: Sequence[str],
    quota: int,
    *,
    secret_repo: str | None = None,
    secret_allowed: frozenset[tuple[str, str, str]] = frozenset(),
) -> list[_Item]:
    root = os.path.realpath(src)
    try:
        root_fd = os.open(root, _DIR_FLAGS)
    except OSError as exc:
        raise StagingError(f"cannot open source directory {src}") from exc
    items: list[_Item] = []
    total = 0
    try:
        for rel in sorted(set(rels)):
            if not _valid_rel(rel):
                continue
            parts = rel.split("/")
            if _excluded_selection(parts, patterns):
                continue
            try:
                parent_fd = _open_parent(root_fd, parts, create=False)
            except OSError:
                continue  # a parent is missing, a file, or a symlink
            target: str | None = None
            try:
                try:
                    info = os.stat(
                        parts[-1], dir_fd=parent_fd, follow_symlinks=False
                    )
                except OSError:
                    continue
                if stat.S_ISLNK(info.st_mode):
                    try:
                        target = os.readlink(parts[-1], dir_fd=parent_fd)
                    except OSError:
                        continue
            finally:
                os.close(parent_fd)
            path = Path(root) / rel
            if stat.S_ISLNK(info.st_mode):
                assert target is not None
                encoded = target.encode("utf-8")
                if not _inside(root, os.path.realpath(path)):
                    continue
                digest = hashlib.sha256(encoded).hexdigest()
                items.append(
                    _Item(
                        rel, str(path), "symlink", info.st_mode,
                        digest, len(encoded), target, root,
                    )
                )
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            fd = _open_selected_file(root_fd, rel)
            if fd is None:
                continue
            try:
                finfo = os.fstat(fd)
                if not stat.S_ISREG(finfo.st_mode):
                    continue
                remaining = quota - total
                if finfo.st_size > remaining:
                    raise QuotaExceeded(f"staging quota exceeded at {rel}")
                digest, size = _scan_fd(
                    fd, rel, remaining,
                    secret_repo=secret_repo, secret_allowed=secret_allowed,
                )
            finally:
                os.close(fd)
            total += size
            if total > quota:
                raise QuotaExceeded(f"staging quota exceeded at {rel}")
            items.append(
                _Item(rel, str(path), "file", finfo.st_mode, digest, size, None, root)
            )
    finally:
        os.close(root_fd)
    return items


def copy_in(
    src: Path,
    dst: Path,
    *,
    exclude: Sequence[str] = DEFAULT_EXCLUDES,
    quota_bytes: int = DEFAULT_QUOTA_BYTES,
    tracked_only: bool = True,
    allow: Sequence[str] = (),
    secret_allow_file: str | Path | None = None,
    secret_allow_write_roots: Sequence[str | Path] = (),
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
    secret_repo: str | None = None
    secret_allowed: frozenset[tuple[str, str, str]] = frozenset()
    if secret_allow_file is not None:
        secret_allowed = load_secret_allowlist(
            secret_allow_file, workspace=src, write_roots=secret_allow_write_roots
        )
        if secret_allowed:
            try:
                secret_repo = _git_repo_top(src)
            except (StagingError, OSError, ValueError) as exc:
                warnings.warn(
                    f"secret_allow_file {secret_allow_file}: cannot determine the "
                    f"repository for {src}: {exc}; using strict secret scan",
                    UserWarning,
                    stacklevel=2,
                )
                secret_allowed = frozenset()
    try:
        if tracked_only:
            selected = [
                rel for rel in _tracked_selection(src, allow)
                if not any(
                    part.casefold() in (".git", ".subagent")
                    for part in rel.split("/")
                )
            ]
            items = _collect_selected(
                src, selected, patterns, quota_bytes,
                secret_repo=secret_repo, secret_allowed=secret_allowed,
            )
        else:
            items = _collect(
                src, patterns, quota_bytes,
                secret_repo=secret_repo, secret_allowed=secret_allowed,
            )
        _copy_items(items, dst)
    except BaseException:
        _clear_dir(dst)
        raise
    entries = {
        item.rel: ManifestEntry(item.sha256, item.mode, item.kind)
        for item in items
    }
    return Manifest(entries)


def _casefolded_name(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _folded_related(rel: str, other: str) -> bool:
    folded, folded_other = _casefolded_name(rel), _casefolded_name(other)
    return (folded == folded_other or folded.startswith(folded_other + "/")
            or folded_other.startswith(folded + "/"))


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


def _glob_match_folded(path: str, pattern: str) -> bool:
    """`_glob_match` on the host's fold model: NFC then casefold.

    Protected paths must match the way the host filesystem would: a worker
    that adds ``CONFTEST.PY`` or an NFD spelling of a protected name must
    still be refused on a case- and normalisation-insensitive volume.
    """
    return _glob_match(_casefolded_name(path), _casefolded_name(pattern))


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


def _has_secret(data: bytes) -> bool:
    return any(pattern.search(data) for pattern in _SECRET_PATTERNS)


def _report_name(rel: str) -> str:
    """A refused path as reported: secret-shaped parts of the name are masked."""
    data = rel.encode("utf-8", "surrogateescape")
    for pattern in _SECRET_PATTERNS:
        data = pattern.sub(b"[REDACTED]", data)
    return data.decode("utf-8", "replace")


def _hash_scan_fd(fd: int) -> tuple[str, int, bool]:
    """Like _hash_fd, plus whether a secret pattern occurs (across chunk edges too)."""
    digest = hashlib.sha256()
    total = 0
    tail = b""
    hit = False
    while True:
        chunk = os.read(fd, _SCAN_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        digest.update(chunk)
        probe = tail + chunk
        if not hit and any(pattern.search(probe) for pattern in _SECRET_PATTERNS):
            hit = True
        tail = probe[-_SCAN_OVERLAP_BYTES:]
    return digest.hexdigest(), total, hit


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
            if _has_secret(entry.name.encode("utf-8")):
                refused[rel] = _COPY_OUT_SECRET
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
                if _has_secret(encoded):
                    refused[rel] = _COPY_OUT_SECRET
                    continue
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
                    digest, size, secret = _hash_scan_fd(fd)
                finally:
                    os.close(fd)
                if secret:
                    # A worker-written credential (v2.1 token-copy lanes) never reaches
                    # the host; the reason names no value.
                    refused[rel] = _COPY_OUT_SECRET
                    continue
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


def _stat_target(root_fd: int, parts: Sequence[str]) -> os.stat_result | None:
    """lstat *parts* below *root_fd*, creating nothing; None when it is absent."""
    try:
        parent_fd = _open_parent(root_fd, parts, create=False)
    except FileNotFoundError:
        return None
    try:
        try:
            return os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
    finally:
        os.close(parent_fd)


def _refusal_reason(exc: OSError) -> str:
    return exc.strerror or str(exc) or "cannot apply change"


def _stage_write(root_fd: int, item: _Item, parts: Sequence[str]) -> tuple[int, str]:
    """Write ``item`` to a temp name beside its target; return (parent_fd, name)."""
    # Open the source first: if it fails, _open_parent(create=True) has not yet
    # created any new directories in dst.
    source_fd = os.open(item.source, os.O_RDONLY | _NOFOLLOW)
    try:
        parent_fd = _open_parent(root_fd, parts, create=True)
    except BaseException:
        os.close(source_fd)
        raise
    try:
        temp_name = f".{os.getpid()}.{os.urandom(8).hex()}.tmp"
        try:
            temp_fd = os.open(
                temp_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
                stat.S_IMODE(item.mode) & 0o777,
                dir_fd=parent_fd,
            )
            try:
                _copy_fd_checked(
                    source_fd, temp_fd, item.sha256, item.rel
                )
                os.fchmod(temp_fd, stat.S_IMODE(item.mode) & 0o777)
            finally:
                os.close(temp_fd)
            return parent_fd, temp_name
        except BaseException:
            with suppress(OSError):
                os.unlink(temp_name, dir_fd=parent_fd)
            os.close(parent_fd)
            raise
    finally:
        os.close(source_fd)


class _HostChanged(Exception):
    def __init__(self, leftovers: Sequence[str] = ()) -> None:
        self.leftovers = list(leftovers)
        super().__init__(_HOST_CHANGED)


@dataclass
class _Held:
    parent_fd: int
    name: str


def _new_temp_name() -> str:
    return f".{os.getpid()}.{os.urandom(8).hex()}.tmp"


def _link_no_replace(
    src_name: str, dst_name: str, parent_fd: int
) -> str | None:
    """Hard-link *src* to *dst* without replacing *dst*, then remove *src*.

    Returns the source name when the link succeeded but its removal did not.
    Raises FileExistsError when *dst* exists and OSError when the filesystem
    cannot hard-link (or the link otherwise fails).
    """
    os.link(
        src_name,
        dst_name,
        src_dir_fd=parent_fd,
        dst_dir_fd=parent_fd,
        follow_symlinks=False,
    )
    try:
        os.unlink(src_name, dir_fd=parent_fd)
    except OSError:
        return src_name
    return None


def _copy_file_no_replace(
    src_name: str,
    dst_name: str,
    parent_fd: int,
    *,
    created: list[bool] | None = None,
) -> None:
    """Create *dst* exclusively and fill it from the regular file *src*.

    The destination name is never unlinked here. Once O_EXCL has created it,
    the name may be a partial copy of ours or a host save that replaced it, so
    only the caller knows which path to report and whether the data is safe.
    ``created[0]`` tells the caller that *dst_name* may now exist because of us.
    """
    src_fd = os.open(
        src_name,
        os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK,
        dir_fd=parent_fd,
    )
    try:
        info = os.fstat(src_fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "entry is not a regular file")
        mode = stat.S_IMODE(info.st_mode)
        dst_fd = os.open(
            dst_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
            mode,
            dir_fd=parent_fd,
        )
        if created is not None:
            created[0] = True
        try:
            while True:
                chunk = os.read(src_fd, 1 << 20)
                if not chunk:
                    break
                _write_all(dst_fd, chunk)
            os.fchmod(dst_fd, mode)
        finally:
            os.close(dst_fd)
    finally:
        os.close(src_fd)


def _link_probe(src_name: str, parent_fd: int) -> bool:
    """Whether this directory can hard-link *src_name* at all.

    A volume-wide "no hard links" error also fails this probe, while a refusal
    of one particular link (for example EPERM for one destination) does not.
    """
    for _ in range(8):
        probe = f".{os.getpid()}.{os.urandom(8).hex()}.linkprobe"
        try:
            os.link(
                src_name,
                probe,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
                follow_symlinks=False,
            )
        except FileExistsError:
            continue
        except (NotImplementedError, OSError):
            return False
        try:
            os.unlink(probe, dir_fd=parent_fd)
        except OSError:
            return True
        return True
    return False


def _move_no_replace(
    src_name: str,
    dst_name: str,
    parent_fd: int,
    *,
    created: list[bool] | None = None,
) -> str | None:
    """Place *src* at *dst* without replacing an existing entry.

    Uses a hard link when the volume supports it and an exclusive create+copy
    otherwise (some volumes, e.g. FAT, have no hard links). ``created[0]`` is
    set when the fallback has exposed *dst_name* even if the copy then fails.
    """
    try:
        return _link_no_replace(src_name, dst_name, parent_fd)
    except FileExistsError:
        raise
    except (NotImplementedError, OSError) as exc:
        if isinstance(exc, OSError) and exc.errno not in _NO_HARDLINK_ERRNOS:
            raise
        # EPERM/ENOTSUP may describe one refused link rather than a volume
        # without hard links. Probe before falling back to the copy path.
        if isinstance(exc, OSError) and _link_probe(src_name, parent_fd):
            raise
    _copy_file_no_replace(src_name, dst_name, parent_fd, created=created)
    try:
        os.unlink(src_name, dir_fd=parent_fd)
    except OSError:
        return src_name
    return None


def _hold_target(root_fd: int, parts: Sequence[str]) -> _Held | None:
    """Atomically rename one non-directory dst entry to a private ``.hold`` name.

    A single ``os.rename`` with directory fds keeps a concurrent host atomic
    save either at the target name or in the hold; it never destroys it. A
    directory is refused before the rename, and a symlink is refused rather
    than followed or moved.
    """
    try:
        parent_fd = _open_parent(root_fd, parts, create=False)
    except FileNotFoundError:
        return None
    try:
        info = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        os.close(parent_fd)
        return None
    except BaseException:
        os.close(parent_fd)
        raise
    if stat.S_ISDIR(info.st_mode):
        os.close(parent_fd)
        raise OSError(errno.EISDIR, "destination target is an existing directory")
    if stat.S_ISLNK(info.st_mode):
        os.close(parent_fd)
        raise OSError(errno.ELOOP, "dst entry is a symlink")
    name = ""
    try:
        for _ in range(16):
            candidate = f".{os.getpid()}.{os.urandom(8).hex()}.hold"
            try:
                os.stat(candidate, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                name = candidate
                break
    except BaseException:
        os.close(parent_fd)
        raise
    if not name:
        os.close(parent_fd)
        raise OSError(errno.EEXIST, "cannot allocate a private hold name")
    try:
        os.rename(
            parts[-1],
            name,
            src_dir_fd=parent_fd,
            dst_dir_fd=parent_fd,
        )
    except FileNotFoundError:
        os.close(parent_fd)
        return None
    except BaseException:
        os.close(parent_fd)
        raise
    return _Held(parent_fd, name)


def _held_matches(held: _Held, base: ManifestEntry) -> bool:
    """Whether the held entry is the regular baseline file, byte for byte."""
    if base.kind != "file":
        return False
    try:
        fd = os.open(
            held.name,
            os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK,
            dir_fd=held.parent_fd,
        )
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        digest, _ = _hash_fd(fd)
    except OSError:
        return False
    finally:
        os.close(fd)
    return digest == base.sha256


def _held_still_matches(held: _Held, base: ManifestEntry) -> bool:
    """Re-check the held inode immediately before the hold is dropped.

    A host process may keep a writable descriptor to the baseline inode open
    and append through it after the manifest hash. A fresh hash detects those
    bytes; the fstat pair rejects a hash that raced a concurrent write.
    """
    if base.kind != "file":
        return False
    try:
        fd = os.open(
            held.name,
            os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK,
            dir_fd=held.parent_fd,
        )
    except OSError:
        return False
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            return False
        digest, _ = _hash_fd(fd)
        after = os.fstat(fd)
    except OSError:
        return False
    finally:
        os.close(fd)
    identity_before = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    identity_after = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
    return identity_before == identity_after and digest == base.sha256


def _restore_conflict(
    held: _Held, target: str
) -> tuple[bool, list[str]]:
    """Copy the held entry to a visible conflict name, replacing nothing."""
    for _ in range(16):
        conflict = f"{target}.subagent-conflict-{os.urandom(8).hex()}"
        created = [False]
        try:
            leftover = _move_no_replace(
                held.name, conflict, held.parent_fd, created=created
            )
        except FileExistsError:
            continue
        except (NotImplementedError, OSError):
            leftovers = [held.name]
            if created[0]:
                leftovers.append(conflict)
            return False, leftovers
        leftovers = [conflict]
        if leftover is not None:
            leftovers.append(leftover)
        return False, leftovers
    return False, [held.name]


def _restore_held(
    held: _Held, parts: Sequence[str]
) -> tuple[bool, list[str]]:
    """Put the held entry back at its own name, replacing nothing.

    Uses a hard link when the volume supports it and an exclusive create+copy
    otherwise. Returns ``(restored, leftover_names)``. The names are a visible
    ``<name>.subagent-conflict-<hex>`` when the target was taken, the hold name
    when the put-back failed (the hold is kept), or both when the copy reached
    a conflict name but removing our own hold then failed. Callers report every
    name in the same run.
    """
    target = parts[-1]
    created = [False]
    try:
        leftover = _move_no_replace(
            held.name, target, held.parent_fd, created=created
        )
    except FileExistsError:
        return _restore_conflict(held, target)
    except (NotImplementedError, OSError):
        leftovers = [held.name]
        if created[0]:
            leftovers.append(target)
        return False, leftovers
    if leftover is not None:
        return True, [leftover]
    return True, []


def _finish_held(
    held: _Held, parts: Sequence[str], base: ManifestEntry
) -> tuple[bool, list[str]]:
    """Drop an unchanged hold; if it changed, keep its late bytes visible.

    Returns ``(unchanged, leftovers)``. When the held inode still matches the
    copy_in hash it is unlinked and ``(True, [])`` is returned. If late bytes
    landed through a host descriptor, the hold is never unlinked: it goes back
    to its own name when that is free, otherwise to a reported
    ``<name>.subagent-conflict-<hex>`` name.
    """
    if _held_still_matches(held, base):
        try:
            os.unlink(held.name, dir_fd=held.parent_fd)
        except OSError:
            return True, [held.name]
        return True, []
    _, leftovers = _restore_held(held, parts)
    return False, leftovers


def _host_changed_reason(exc: _HostChanged) -> str:
    if not exc.leftovers:
        return _HOST_CHANGED
    return f"{_HOST_CHANGED}; previous content kept as {', '.join(exc.leftovers)}"


def _refusal_with_leftovers(exc: OSError, leftovers: Sequence[str]) -> str:
    """The real refusal reason, plus the names where previous content was kept."""
    reason = _refusal_reason(exc)
    if leftovers:
        return f"{reason}; previous content kept as {', '.join(leftovers)}"
    return reason


def _leftover_rel(rel: str, name: str) -> str:
    prefix = rel.rsplit("/", 1)[0] if "/" in rel else ""
    return f"{prefix}/{name}" if prefix else name


def _hold_baseline(root_fd: int, rel: str, base: ManifestEntry) -> _Held:
    """Hold a baseline target and prove it still matches copy_in."""
    parts = rel.split("/")
    try:
        held = _hold_target(root_fd, parts)
    except OSError as exc:
        if exc.errno in (errno.EISDIR, errno.ELOOP):
            raise _HostChanged() from exc
        raise
    if held is None:
        raise _HostChanged()
    try:
        if _held_matches(held, base):
            return held
        _, leftovers = _restore_held(held, parts)
    except BaseException:
        os.close(held.parent_fd)
        raise
    os.close(held.parent_fd)
    raise _HostChanged(leftovers)


def _delete_baseline(
    root_fd: int, rel: str, base: ManifestEntry
) -> tuple[bool, list[str]]:
    """Delete a baseline file only after proving it is still the baseline one.

    Returns ``(deleted, leftover_names)``. Any hold that changed while it was
    held is put back or copied to a reported conflict name, never unlinked.
    """
    parts = rel.split("/")
    try:
        held = _hold_target(root_fd, parts)
    except OSError as exc:
        if exc.errno in (errno.EISDIR, errno.ELOOP):
            raise _HostChanged() from exc
        raise
    if held is None:
        return False, []
    try:
        if not _held_matches(held, base):
            _, leftovers = _restore_held(held, parts)
            raise _HostChanged(leftovers)
        # Claim the target again without replacing anything. This detects a
        # host save that landed after the hold and lets a test/observer see the
        # target operation, without ever unlinking the target by name.
        try:
            leftover_first = _link_no_replace(held.name, parts[-1], held.parent_fd)
        except FileExistsError:
            # A host file now owns the target name; keep it and drop the old
            # baseline copy we had moved aside, unless late bytes changed it.
            _, leftovers = _finish_held(held, parts, base)
            raise _HostChanged(leftovers) from None
        except (NotImplementedError, OSError):
            # No hard links: remove the held baseline directly, after checking
            # that no host file has reappeared at the target name.
            if _stat_target(root_fd, parts) is not None:
                _, leftovers = _finish_held(held, parts, base)
                raise _HostChanged(leftovers) from None
            unchanged, leftovers = _finish_held(held, parts, base)
            if not unchanged:
                raise _HostChanged(leftovers) from None
            return True, leftovers
        # The target names the baseline again. Remove it with a second atomic
        # hold so a host save cannot be deleted by name.
        held_again = _hold_target(root_fd, parts)
        if held_again is None:
            return True, [leftover_first] if leftover_first is not None else []
        try:
            unchanged, leftovers = _finish_held(held_again, parts, base)
            if leftover_first is not None:
                leftovers.append(leftover_first)
            if not unchanged:
                raise _HostChanged(leftovers)
            return True, leftovers
        finally:
            os.close(held_again.parent_fd)
    finally:
        os.close(held.parent_fd)


def _report_previous_holds(root_fd: int, parts: Sequence[str]) -> list[str]:
    """Names of held-aside files an earlier run left behind in this directory."""
    try:
        parent_fd = _open_parent(root_fd, parts, create=False)
    except OSError:
        return []
    prefix = "/".join(parts[:-1])
    found: list[str] = []
    try:
        with os.scandir(parent_fd) as scanned:
            for entry in scanned:
                if _HOLD_RE.fullmatch(entry.name):
                    found.append(f"{prefix}/{entry.name}" if prefix else entry.name)
    except OSError:
        return []
    finally:
        os.close(parent_fd)
    return found


def _sweep_stale_temps(root_fd: int, parts: Sequence[str]) -> list[str]:
    """Remove only our own stale temp/probe names from the target's directory.

    The name must match a private shape we create exactly; every look-alike
    (``.env.tmp``, ``.cache.tmp``, a different pid/hex shape, ...) is left alone.
    ``unlink`` never follows symlinks and only removes non-directories. Returns
    the names that were present, for the caller's hard-stop reporting.
    """
    try:
        parent_fd = _open_parent(root_fd, parts, create=False)
    except OSError:
        return []
    try:
        with os.scandir(parent_fd) as scanned:
            stale = [
                entry.name for entry in scanned if _SWEEP_RE.fullmatch(entry.name)
            ]
        for name in stale:
            with suppress(OSError):
                os.unlink(name, dir_fd=parent_fd)
        return stale
    finally:
        os.close(parent_fd)


def _refuse_unsafe_target(root_fd: int, parts: Sequence[str]) -> None:
    try:
        parent_fd = _open_parent(root_fd, parts, create=False)
    except FileNotFoundError:
        return
    try:
        try:
            info = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
    finally:
        os.close(parent_fd)
    if stat.S_ISDIR(info.st_mode):
        raise OSError("destination target is an existing directory")
    if stat.S_ISLNK(info.st_mode):
        raise OSError("dst entry is a symlink")


def copy_out(
    staged: Path,
    dst: Path,
    baseline: Manifest,
    *,
    allowed_write_paths: Sequence[str],
    allow_agent_files: bool = False,
    refused: Mapping[str, str] | Sequence[str] | None = None,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> CopyOutReport:
    """Copy staged changes back; every refused name in the report is secret-masked."""
    report = _copy_out(
        staged,
        dst,
        baseline,
        allowed_write_paths=allowed_write_paths,
        allow_agent_files=allow_agent_files,
        refused=refused,
        max_file_bytes=max_file_bytes,
    )
    masked: dict[str, str] = {}
    for rel, reason in report.refused.items():
        masked.setdefault(_report_name(rel), reason)
    report.refused = masked
    return report


def _copy_out(
    staged: Path,
    dst: Path,
    baseline: Manifest,
    *,
    allowed_write_paths: Sequence[str],
    allow_agent_files: bool = False,
    refused: Mapping[str, str] | Sequence[str] | None = None,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> CopyOutReport:
    report = CopyOutReport()
    provided_refused: dict[str, str] = {}
    if refused is not None:
        entries = refused.items() if isinstance(refused, Mapping) else (
            (name, "") for name in refused
        )
        for name, reason in entries:
            if not isinstance(name, str) or not name:
                continue
            text = reason if isinstance(reason, str) and reason else "refused during extraction"
            provided_refused[name] = text
    for rel, reason in provided_refused.items():
        report.refused.setdefault(rel, reason)
    current, scan_refused = _scan_staged(staged, max_file_bytes)
    for rel, reason in scan_refused.items():
        report.refused[_report_name(rel)] = reason
    refused_prefixes = set(scan_refused) | set(provided_refused)
    refused_folded = {_casefolded_name(name) for name in refused_prefixes}

    def is_refused(rel: str) -> bool:
        """Whether *rel* is, or is below, a refused path on the host's fold model."""
        folded = _casefolded_name(rel)
        return any(
            folded == prefix or folded.startswith(prefix + "/")
            for prefix in refused_folded
        )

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
                            if refused is None and data is not None and _has_secret(data):
                                refused = _COPY_OUT_SECRET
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
        if is_refused(rel):
            report.refused.setdefault(
                rel, "path was refused during extraction"
            )
            continue
        item = current.get(rel)
        if item is None or item.kind != base.kind or item.sha256 != base.sha256:
            changes.add(rel)
    for rel in current:
        if rel in known or rel in REPORT_FILE_PATHS:
            continue
        if is_refused(rel):
            report.refused.setdefault(rel, "path was refused during extraction")
            continue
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
        if any(part.casefold() == ".running" for part in parts):
            report.refused[rel] = "run marker files are always refused"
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

    # A fold group with more than one delete is refused whole: on a folding
    # filesystem the spellings are one entry, so no subset of them is safe.
    delete_changes: dict[str, list[str]] = {}
    for rel in changes:
        if current.get(rel) is None:
            delete_changes.setdefault(_casefolded_name(rel), []).append(rel)
    group_refused: set[str] = set()
    for rels in delete_changes.values():
        if len(rels) > 1:
            group_refused.update(rels)
    for rel in group_refused:
        report.refused[rel] = "fold group has more than one delete"
    pending = [(rel, is_delete) for rel, is_delete in pending if rel not in group_refused]

    baseline_files = {_casefolded_name(rel) for rel in known}

    # C1: fold groups are all-or-nothing. A write is refused when it collides
    # with another pending write or with a dst path that survives; every delete
    # in a fold group whose write was refused is held back.
    while True:
        progress = False

        refused_writes = {
            rel for rel in report.refused
            if rel in current or rel in scan_refused or rel in provided_refused
        }
        kept = []
        for rel, is_delete in pending:
            if is_delete and any(_folded_related(rel, write) for write in refused_writes):
                report.refused[rel] = "underlying write was refused"
                progress = True
            else:
                kept.append((rel, is_delete))
        pending = kept

        deleting = {rel for rel, is_delete in pending if is_delete}
        kept = []
        for rel, is_delete in pending:
            if not is_delete:
                folded = _casefolded_name(rel)
                parts = folded.split("/")
                if any("/".join(parts[:index]) in baseline_files for index in range(1, len(parts))):
                    report.refused[rel] = "write is beneath a file in the baseline"
                    progress = True
                    continue
                if any(_casefolded_name(d).startswith(folded + "/") for d in deleting):
                    report.refused[rel] = "write has a pending delete beneath it"
                    progress = True
                    continue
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
        if collided:
            progress = True
            for rel in collided:
                report.refused[rel] = "path collides after casefold/NFC normalization"
            pending = [
                (rel, is_delete) for rel, is_delete in pending if rel not in collided
            ]
        if not progress:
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
    write_by_fold = {_casefolded_name(rel): rel for rel in writes}
    paired_old: dict[str, str] = {}
    for rel in deletes:
        fold = _casefolded_name(rel)
        if fold in write_by_fold:
            paired_old[write_by_fold[fold]] = rel
    early = [rel for rel in deletes if rel not in paired_old.values()]

    # A paired delete and write that already name two distinct dst entries must
    # not be folded together: the rename would destroy the new spelling.
    refused_probe: set[str] = set()
    for rel in writes:
        old_rel = paired_old.get(rel)
        baseline_rel = old_rel if old_rel is not None else (rel if rel in known else None)
        try:
            _refuse_unsafe_target(root_fd, rel.split("/"))
            if old_rel is not None:
                old_info = _stat_target(root_fd, old_rel.split("/"))
                new_info = _stat_target(root_fd, rel.split("/"))
                if (
                    old_info is not None
                    and new_info is not None
                    and (old_info.st_dev, old_info.st_ino)
                    != (new_info.st_dev, new_info.st_ino)
                ):
                    raise OSError(
                        errno.EEXIST,
                        "fold group would replace a different existing file",
                    )
        except OSError as exc:
            report.refused[rel] = (
                _HOST_CHANGED
                if baseline_rel is not None
                else _refusal_reason(exc)
            )
            refused_probe.add(rel)
    if refused_probe:
        writes = [write for write in writes if write not in refused_probe]
        held = {delete for delete in deletes
                if any(_folded_related(delete, write) for write in refused_probe)}
        for delete in held:
            report.refused[delete] = "underlying write was refused"
        deletes = [delete for delete in deletes if delete not in held]

    def note_leftover(rel: str, name: str | None) -> None:
        if name is None:
            return
        note_path(_leftover_rel(rel, name))

    def note_path(path: str) -> None:
        if path not in report.leftovers:
            report.leftovers.append(path)

    def note_leftovers(rel: str, names: Sequence[str]) -> None:
        for name in names:
            note_leftover(rel, name)

    def run_delete(rel: str) -> None:
        try:
            deleted, leftovers = _delete_baseline(root_fd, rel, known[rel])
            note_leftovers(rel, leftovers)
            if deleted:
                report.applied.append(rel)
        except _HostChanged as exc:
            note_leftovers(rel, exc.leftovers)
            report.refused[rel] = _host_changed_reason(exc)
        except OSError as exc:
            report.refused[rel] = _refusal_reason(exc)

    def refuse_write(rel: str, reason: str) -> None:
        report.refused[rel] = reason
        for old_rel in paired_old.values():
            if _folded_related(rel, old_rel):
                report.refused[old_rel] = "underlying write was refused"

    def rollback_write(
        held: _Held | None,
        baseline_rel: str | None,
        parent_fd: int,
        staged_name: str,
    ) -> list[str]:
        """Remove only our staged temp, then put the baseline entry back.

        The target name is never unlinked here: every commit goes through a
        no-replace move, so a target we did not commit belongs to the host.
        """
        with suppress(OSError):
            os.unlink(staged_name, dir_fd=parent_fd)
        if held is None or baseline_rel is None:
            return []
        _, leftovers = _restore_held(held, baseline_rel.split("/"))
        return leftovers

    # Report held-aside host data from an earlier crash and sweep only our own
    # stale .tmp/probe names. Nothing else in dst is touched. A directory that
    # held a stale .tmp is remembered: if a new-file commit is then refused at
    # an existing name, that file is reported as a possible hard-stop partial.
    parents = sorted(
        {tuple(rel.split("/")) for rel in writes}
        | {tuple(rel.split("/")) for rel in deletes}
        | {tuple(rel.split("/")) for rel in paired_old.values()}
    )
    stale_tmp_dirs: set[tuple[str, ...]] = set()
    for parent in parents:
        for leftover in _report_previous_holds(root_fd, parent):
            if leftover not in report.leftovers:
                report.leftovers.append(leftover)
        swept = _sweep_stale_temps(root_fd, parent)
        if any(_STALE_TEMP_RE.fullmatch(name) for name in swept):
            stale_tmp_dirs.add(tuple(parent[:-1]))

    try:
        for rel in early:
            run_delete(rel)
        for rel in writes:
            parts = rel.split("/")
            old_rel = paired_old.get(rel)
            baseline_rel = (
                old_rel if old_rel is not None else (rel if rel in known else None)
            )
            held: _Held | None = None
            if baseline_rel is not None:
                try:
                    held = _hold_baseline(root_fd, baseline_rel, known[baseline_rel])
                except _HostChanged as exc:
                    note_leftovers(baseline_rel, exc.leftovers)
                    refuse_write(rel, _host_changed_reason(exc))
                    continue
                except OSError as exc:
                    refuse_write(rel, _refusal_reason(exc))
                    continue
            try:
                try:
                    parent_fd, temp_name = _stage_write(root_fd, current[rel], parts)
                except OSError as exc:
                    leftovers: list[str] = []
                    if held is not None and baseline_rel is not None:
                        _, leftovers = _restore_held(held, baseline_rel.split("/"))
                    note_leftovers(baseline_rel or rel, leftovers)
                    refuse_write(rel, _refusal_with_leftovers(exc, leftovers))
                    continue
                except BaseException:
                    if held is not None and baseline_rel is not None:
                        _, leftovers = _restore_held(held, baseline_rel.split("/"))
                        note_leftovers(baseline_rel, leftovers)
                    raise
                committed = False
                created = [False]
                staged_name = temp_name
                try:
                    _refuse_unsafe_target(root_fd, parts)
                    # Rename between our own private names first, so the one
                    # injectable replace happens before any target name exists.
                    commit_name = _new_temp_name()
                    os.replace(
                        staged_name,
                        commit_name,
                        src_dir_fd=parent_fd,
                        dst_dir_fd=parent_fd,
                    )
                    staged_name = commit_name
                    # Atomic no-replace move: EEXIST means a host file appeared
                    # in the window, so refuse and leave it untouched. The
                    # content is committed as soon as this returns.
                    duplicate = _move_no_replace(
                        staged_name, parts[-1], parent_fd, created=created
                    )
                    committed = True
                    if duplicate is not None:
                        with suppress(OSError):
                            os.unlink(duplicate, dir_fd=parent_fd)
                except OSError as exc:
                    if not committed:
                        leftovers = rollback_write(
                            held, baseline_rel, parent_fd, staged_name
                        )
                        # The exclusive-create fallback may have exposed our
                        # partial file under the live name. Never unlink it by
                        # name; report it and leave whatever is there.
                        if created[0]:
                            note_path(rel)
                        # A new name that already exists in a directory holding
                        # a stale .tmp may be a hard-stop partial of ours: keep
                        # it untouched and report it, never delete or replace it.
                        if (
                            baseline_rel is None
                            and exc.errno == errno.EEXIST
                            and tuple(parts[:-1]) in stale_tmp_dirs
                        ):
                            note_path(rel)
                        if leftovers:
                            note_leftovers(baseline_rel or rel, leftovers)
                            refuse_write(rel, _refusal_with_leftovers(exc, leftovers))
                        elif held is not None and exc.errno == errno.EEXIST:
                            refuse_write(rel, _HOST_CHANGED)
                        else:
                            refuse_write(rel, _refusal_reason(exc))
                    continue
                except BaseException:
                    if not committed:
                        leftovers = rollback_write(
                            held, baseline_rel, parent_fd, staged_name
                        )
                        if created[0]:
                            note_path(rel)
                        note_leftovers(baseline_rel or rel, leftovers)
                    raise
                finally:
                    os.close(parent_fd)
                if held is not None and baseline_rel is not None:
                    # Re-check the held inode immediately before dropping it: a
                    # host descriptor opened before the hold can still append
                    # in place. If it did, keep those bytes visible at a
                    # reported conflict name instead of unlinking them.
                    unchanged, leftovers = _finish_held(
                        held, baseline_rel.split("/"), known[baseline_rel]
                    )
                    if not unchanged and not leftovers:
                        # The late bytes went back to their own free name; name
                        # that path so the change is reported, not silent.
                        leftovers = [baseline_rel.rsplit("/", 1)[-1]]
                    note_leftovers(baseline_rel or rel, leftovers)
                if old_rel is not None:
                    report.applied.append(old_rel)
                report.applied.append(rel)
                if current[rel].kind == "file":
                    report.delivered_sha256[rel] = current[rel].sha256
            finally:
                if held is not None:
                    os.close(held.parent_fd)
    finally:
        os.close(root_fd)
    return report
