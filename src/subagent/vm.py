"""Isolation backend for Apple `container` (P2).

One slot is one internal container network, one sized volume and one worker
container. The host never runs root: the static pf anchor is installed once by
the owner, and every call here is an unprivileged `container` invocation.
Images run by local tag only, after their digest has been checked against the
operator-built lock file.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import plistlib
import re
import select
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from . import staging
from .bridge_proxy import BridgeProxy, Route

if TYPE_CHECKING:
    from .telemetry.trace import Trace

PF_ANCHOR_NAME = "com.apple/subagent"
PF_ANCHOR_INSTALL_PATH = "/etc/pf.anchors/com.apple.subagent"
PF_PLIST_INSTALL_PATH = "/Library/LaunchDaemons/com.subagent.pfanchor.plist"
PF_PLIST_LABEL = "com.subagent.pfanchor"

REFUSAL_REASONS = frozenset({
    "cli_unavailable",
    "slot_out_of_range",
    "slot_in_use",
    "worktree_missing",
    "worktree_not_registered",
    "worktree_is_main_checkout",
    "network_missing",
    "network_not_internal",
    "subnet_mismatch",
    "gateway_mismatch",
    "inspect_unreadable",
    "image_unlocked",
    "image_missing",
    "image_digest_mismatch",
    "image_ref_unsafe",
    "lock_invalid",
    "volume_missing",
    "volume_size_mismatch",
    "canary_failed",
    "bridge_unreachable",
    "env_refused",
    "token_invalid",
    "protected_unrestorable",
})

_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD")
_SENSITIVE_PARTS = frozenset({
    "AUTH", "AUTHORIZATION", "CREDENTIAL", "CREDENTIALS", "PASSWD", "COOKIE",
    "COOKIES", "PAT",
})
_SENSITIVE_SUBSTRINGS = ("CREDENTIAL", "PASSWD")
_ROUTE_ENV = frozenset({
    "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
    "GOOGLE_GEMINI_BASE_URL", "GEMINI_API_KEY",
    "DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY",
    "SUBAGENT_CODEX_BASE_URL", "SUBAGENT_CODEX_KEY", "SUBAGENT_SLOT_TOKEN",
})
# Worker env roles: role -> (base-URL name, token name). The caller picks a
# role, never a value; the backend fills both from the slot.
ENV_ROLES = {
    "anthropic": ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"),
    "gemini": ("GOOGLE_GEMINI_BASE_URL", "GEMINI_API_KEY"),
    "deepseek": ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY"),
    # v2.1 login lanes (login_lanes.py). codex: the C1 provider's base URL and placeholder
    # key (the slot token). gemini-login: agy's CONNECT proxy; the slot token is unused there.
    "codex": ("SUBAGENT_CODEX_BASE_URL", "SUBAGENT_CODEX_KEY"),
    "gemini-login": ("HTTPS_PROXY", "SUBAGENT_SLOT_TOKEN"),
}
# A login volume mounted read-only into a worker (login_lanes.AGY_LOGIN_MOUNT).
_LOGIN_VOLUME_RE = re.compile(r"subagent-login-[a-z0-9][a-z0-9-]{0,40}")
_LOGIN_MOUNT_RE = re.compile(r"/run/subagent-login(?:-[a-z0-9-]{1,40})?")
_CLI_ENV_NAMES = ("PATH", "HOME", "LANG", "TERM", "TMPDIR")
_SIZE_RE = re.compile(r"^([0-9]+)([MG])$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_IMAGE_ID_RE = re.compile(r"(?:sha256:)?[0-9a-f]{64}")
_SUBNET_RE = re.compile(r"^10\.(0|[1-9][0-9]{0,2})$")
_USER_RE = re.compile(r"^([0-9]+)(?::([0-9]+))?$")
_MISSING = object()


class VmConfigError(ValueError):
    """A `[vm]` value that cannot be used safely."""


def _size_bytes(value: object, *, maximum: int | None = None) -> int:
    if not isinstance(value, str):
        raise VmConfigError(f"size must be a string like '2G', got {value!r}")
    match = _SIZE_RE.fullmatch(value)
    if match is None or int(match.group(1)) < 1:
        raise VmConfigError(f"size must be <n>M or <n>G with n >= 1, got {value!r}")
    number = int(match.group(1))
    total = number * ((1 << 20) if match.group(2) == "M" else (1 << 30))
    if maximum is not None and total > maximum:
        raise VmConfigError(f"size {value!r} exceeds the maximum")
    return total


def _safe_image_ref(value: object) -> bool:
    if not isinstance(value, str) or not value or "@" in value:
        return False
    if value.startswith("-") or any(char.isspace() for char in value):
        return False
    if _IMAGE_ID_RE.fullmatch(value):
        return False
    name, separator, tag = value.rpartition(":")
    return bool(separator and name and tag and "/" not in tag)


def _valid_slot_token(value: object) -> bool:
    """A per-slot token: a non-empty string of printable ASCII without whitespace."""
    if not isinstance(value, str) or len(value) < 16:
        return False
    return all(0x21 <= ord(char) <= 0x7E for char in value)


def _bounded_timeout(value: object, maximum: float) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and 0 < value <= maximum
    )


def _subnet_base_ok(value: object) -> bool:
    if not isinstance(value, str):
        return False
    match = _SUBNET_RE.fullmatch(value)
    return match is not None and int(match.group(1)) <= 255


def _git_env() -> dict[str, str]:
    """A minimal environment for read-only git listings, as staging._git_paths."""
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }


def _run_git(cwd: str | Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run one read-only git listing with fsmonitor and hooks disabled."""
    return subprocess.run(
        [
            "git",
            "-c", "core.fsmonitor=false",
            "-c", "core.hooksPath=/dev/null",
            "-C", str(cwd),
            *args,
        ],
        capture_output=True,
        env=_git_env(),
        check=False,
    )


def _git_worktree_paths(repo: Path) -> set[Path]:
    """The worktree paths git itself lists for *repo*; empty on any failure."""
    try:
        result = _run_git(repo, "worktree", "list", "--porcelain", "-z")
    except OSError:
        return set()
    if result.returncode != 0:
        return set()
    paths: set[Path] = set()
    for item in result.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if not item.startswith("worktree "):
            continue
        raw = item[len("worktree "):]
        if not raw or "\n" in raw or "\0" in raw:
            continue
        try:
            paths.add(Path(raw).resolve())
        except (OSError, RuntimeError):
            continue
    return paths


def _git_common_dir(workspace: Path) -> Path | None:
    """The common git dir git reports for *workspace*, resolved; None on failure."""
    try:
        result = _run_git(workspace, "rev-parse", "--git-common-dir")
    except OSError:
        return None
    if result.returncode != 0:
        return None
    lines = result.stdout.decode("utf-8", "surrogateescape").splitlines()
    if not lines:
        return None
    raw = lines[0].strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = workspace / path
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def _valid_package_repo(entry: str) -> str:
    """Resolve one owner-listed repository and refuse anything but its top level."""
    if not isinstance(entry, str) or not entry or not Path(entry).is_absolute():
        raise VmConfigError("package_repos must be a list of absolute path strings")
    try:
        resolved = Path(entry).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise VmConfigError(
            f"package_repos entry {entry!r} must be an existing git repository top level"
        ) from exc
    if not resolved.is_dir():
        raise VmConfigError(
            f"package_repos entry {entry!r} must be the top level of a git repository"
        )
    if not (resolved / ".git").is_dir():
        raise VmConfigError(
            f"package_repos entry {entry!r} must be the top level of a git repository "
            "(not a linked worktree or a subdirectory)"
        )
    try:
        result = _run_git(resolved, "rev-parse", "--show-toplevel")
    except OSError as exc:
        raise VmConfigError(
            f"package_repos entry {entry!r} could not be checked as a git repository: {exc}"
        ) from exc
    if result.returncode != 0:
        raise VmConfigError(
            f"package_repos entry {entry!r} is not a git repository top level"
        )
    lines = result.stdout.decode("utf-8", "surrogateescape").splitlines()
    toplevel = Path(lines[0]).resolve() if lines and lines[0].strip() else None
    if toplevel != resolved:
        raise VmConfigError(
            f"package_repos entry {entry!r} must be the top level of a git repository, "
            "not a subdirectory"
        )
    return str(resolved)


@dataclass(frozen=True)
class VmConfig:
    """The `[vm]` table, with safe defaults."""

    slots: int = 8
    subnet_base: str = "10.77"
    proxy_port: int = 8787
    cpus: int = 2
    memory: str = "4G"
    nproc: int = 256
    volume_size: str = "2G"
    user: str = "1000:1000"
    image_tag: str = "subagent-claude:v1"
    lock_path: Path = Path("vm_images.lock")
    state_dir: Path | None = None
    container_bin: str = "container"
    canary: str = "live"
    canary_timeout: float = 15.0
    cli_timeout: float = 120.0
    copy_out_max_bytes: int = 2 * 1024**3
    # Untracked, non-ignored files that may join the tracked copy-in, as globs
    # relative to the worktree root. Owner-only, like the rest of [vm].
    copy_in_allow: tuple[str, ...] = ()
    # The package worktrees production container runs may copy back into. Empty
    # by default: a container lane needs an operator to register its target.
    package_worktrees: tuple[str, ...] = ()
    # Git repositories whose linked worktrees a container run may use. Entries
    # are resolved, existing repository top levels (never linked worktrees or
    # subdirectories); owner-only, like the rest of [vm].
    package_repos: tuple[str, ...] = ()
    # Owner-reviewed allowlist for secret-shaped files in staging (SV-103).
    # Absent means today's strict scan.
    secret_allow_file: Path | None = None
    # Exact tracked files withheld from workers and restored for offline verification.
    verify_only: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.slots) is not int or not 1 <= self.slots <= 32:
            raise VmConfigError("slots must be an integer from 1 to 32")
        if not _subnet_base_ok(self.subnet_base):
            raise VmConfigError("subnet_base must look like 10.<0..255>")
        if type(self.proxy_port) is not int or not 1024 <= self.proxy_port <= 65535:
            raise VmConfigError("proxy_port must be an integer from 1024 to 65535")
        if type(self.cpus) is not int or not 1 <= self.cpus <= 64:
            raise VmConfigError("cpus must be an integer from 1 to 64")
        _size_bytes(self.memory)
        if type(self.nproc) is not int or not 1 <= self.nproc <= 100000:
            raise VmConfigError("nproc must be an integer from 1 to 100000")
        _size_bytes(self.volume_size, maximum=32 << 30)
        match = _USER_RE.fullmatch(self.user) if isinstance(self.user, str) else None
        if match is None or int(match.group(1)) == 0:
            raise VmConfigError("user must be a numeric uid[:gid] whose uid is not 0")
        if not _safe_image_ref(self.image_tag):
            raise VmConfigError("image_tag must be a tagged local image, never a digest or id")
        if isinstance(self.lock_path, str):
            object.__setattr__(self, "lock_path", Path(self.lock_path))
        elif not isinstance(self.lock_path, Path):
            raise VmConfigError("lock_path must be a path")
        if self.state_dir is not None:
            if isinstance(self.state_dir, str):
                object.__setattr__(self, "state_dir", Path(self.state_dir))
            elif not isinstance(self.state_dir, Path):
                raise VmConfigError("state_dir must be a path or null")
        if not isinstance(self.container_bin, str) or not self.container_bin:
            raise VmConfigError("container_bin must be a non-empty string")
        if self.canary not in ("live", "off"):
            raise VmConfigError("canary must be 'live' or 'off'")
        if not _bounded_timeout(self.canary_timeout, 600):
            raise VmConfigError("canary_timeout must be a number greater than 0 and at most 600")
        if not _bounded_timeout(self.cli_timeout, 3600):
            raise VmConfigError("cli_timeout must be a number greater than 0 and at most 3600")
        if type(self.copy_out_max_bytes) is not int or not (
            1 <= self.copy_out_max_bytes <= 8 * 1024**3
        ):
            raise VmConfigError(
                "copy_out_max_bytes must be an integer from 1 to 8 GiB"
            )
        raw_worktrees = self.package_worktrees
        if isinstance(raw_worktrees, str) or not isinstance(
            raw_worktrees, (list, tuple)
        ):
            raise VmConfigError(
                "package_worktrees must be a list of absolute path strings"
            )
        worktrees = list(raw_worktrees)
        for item in worktrees:
            if (
                not isinstance(item, str)
                or not item
                or not Path(item).is_absolute()
            ):
                raise VmConfigError(
                    "package_worktrees must be a list of absolute path strings"
                )
        object.__setattr__(self, "package_worktrees", tuple(worktrees))
        raw_repos = self.package_repos
        if isinstance(raw_repos, str) or not isinstance(raw_repos, (list, tuple)):
            raise VmConfigError(
                "package_repos must be a list of absolute path strings"
            )
        repos = [_valid_package_repo(item) for item in raw_repos]
        object.__setattr__(self, "package_repos", tuple(repos))
        raw_allow = self.copy_in_allow
        if isinstance(raw_allow, str) or not isinstance(raw_allow, (list, tuple)):
            raise VmConfigError("copy_in_allow must be a list of glob strings")
        allow = list(raw_allow)
        for item in allow:
            if not isinstance(item, str) or not item.strip():
                raise VmConfigError("copy_in_allow entries must be nonempty strings")
        object.__setattr__(self, "copy_in_allow", tuple(allow))
        if not isinstance(self.verify_only, (list, tuple)):
            raise VmConfigError("verify_only must be a list of relative file paths")
        for rel in self.verify_only:
            if (
                not isinstance(rel, str) or not staging._valid_rel(rel)
                or not rel.isprintable() or rel.startswith("~") or rel.strip() != rel
                or any(c in rel for c in "*?[]\\:")
                or any(part.casefold() in (".git", ".subagent") for part in rel.split("/"))
            ):
                raise VmConfigError("verify_only requires exact safe relative files, no globs")
        object.__setattr__(self, "verify_only", tuple(dict.fromkeys(self.verify_only)))
        allow_file = self.secret_allow_file
        if allow_file is not None:
            if isinstance(allow_file, (str, os.PathLike)):
                raw_file = os.fspath(allow_file)
                if not isinstance(raw_file, str) or "\0" in raw_file:
                    raise VmConfigError("secret_allow_file must be an absolute path")
                expanded = Path(raw_file).expanduser()
            else:
                raise VmConfigError("secret_allow_file must be an absolute path")
            if not expanded.is_absolute():
                raise VmConfigError(
                    "secret_allow_file must be an absolute path (after expanding ~)"
                )
            object.__setattr__(self, "secret_allow_file", expanded)

    @classmethod
    def from_table(cls, table: Mapping[str, Any]) -> VmConfig:
        if not isinstance(table, Mapping):
            raise VmConfigError("[vm] must be a table")
        known = {item.name for item in fields(cls)}
        unknown = sorted(set(table) - known)
        if unknown:
            raise VmConfigError(f"[vm] unknown key: {unknown[0]}")
        data = dict(table)
        for key in ("lock_path", "state_dir"):
            if key in data and data[key] is not None and not isinstance(
                data[key], (str, os.PathLike)
            ):
                raise VmConfigError(f"[vm].{key} must be a path")
        return cls(**data)


class IsolationError(Exception):
    """A backend call that could not do what it was asked to do."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


class SpawnRefused(IsolationError):
    """The spawn gate refused before any worker container started."""


class DestroyFailed(IsolationError):
    """Some resources survived destroy; the report says which."""

    def __init__(self, report: DestroyReport, detail: str = "") -> None:
        self.report = report
        super().__init__("destroy_failed", detail or "resources remain")


class ImageLockError(IsolationError):
    """`vm_images.lock` is missing, unreadable or malformed."""


def _checked_login_mounts(mounts: object) -> list[tuple[str, str]]:
    """Only named login volumes, only at their fixed read-only path; anything else refuses."""
    out: list[tuple[str, str]] = []
    for item in list(mounts or ()):  # type: ignore[call-overload]
        if (
            not isinstance(item, tuple) or len(item) != 2
            or not isinstance(item[0], str) or not _LOGIN_VOLUME_RE.fullmatch(item[0])
            or not isinstance(item[1], str) or not _LOGIN_MOUNT_RE.fullmatch(item[1])
        ):
            raise SpawnRefused("mount_refused", f"refusing mount {item!r}")
        out.append(item)
    return out


def load_image_lock(path: Path) -> dict[str, str]:
    """Read the operator's tag-to-digest lock file, fail closed."""
    source = Path(path)
    try:
        raw = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise ImageLockError("lock_invalid", f"cannot read {source}: {exc}") from exc
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ImageLockError("lock_invalid", f"{source} is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ImageLockError("lock_invalid", f"{source} must hold a JSON object")
    result: dict[str, str] = {}
    for tag, digest in data.items():
        if not _safe_image_ref(tag):
            raise ImageLockError("lock_invalid", f"{source} has an unsafe tag {tag!r}")
        if not isinstance(digest, str) or _DIGEST_RE.fullmatch(digest) is None:
            raise ImageLockError("lock_invalid", f"{source} has a malformed digest for {tag!r}")
        result[tag] = digest
    return result


class WorktreeRegistry:
    """The package worktrees a container copy_out may write into.

    Membership compares resolved paths, so a symlink alias of a registered
    worktree is that worktree. In addition, a linked worktree of a listed
    package repository is accepted when git itself lists it for that
    repository and the workspace path is not itself a symlink.
    """

    def __init__(self) -> None:
        self._paths: set[Path] = set()
        self._repos: set[Path] = set()
        self._lock = threading.Lock()

    @staticmethod
    def _key(path: str | Path) -> Path:
        return Path(path).resolve()

    def register(self, path: str | Path) -> None:
        with self._lock:
            self._paths.add(self._key(path))

    def unregister(self, path: str | Path) -> None:
        with self._lock:
            self._paths.discard(self._key(path))

    def register_repo(self, path: str | Path) -> None:
        with self._lock:
            self._repos.add(self._key(path))

    def unregister_repo(self, path: str | Path) -> None:
        with self._lock:
            self._repos.discard(self._key(path))

    def refusal(self, path: object) -> tuple[str, str] | None:
        """Why *path* is not accepted, or None when it is."""
        if not isinstance(path, (str, os.PathLike)):
            return ("worktree_not_registered", "workspace is not a path")
        try:
            key = self._key(path)
        except (OSError, RuntimeError):
            return ("worktree_not_registered", f"{path} cannot be resolved")
        with self._lock:
            if key in self._paths:
                return None
            repos = tuple(self._repos)
        workspace = Path(path)
        if (workspace / ".git").is_dir():
            return ("worktree_is_main_checkout",
                    f"{workspace} is a main checkout, not a dedicated worktree")
        if not (workspace / ".git").is_file():
            return ("worktree_not_registered",
                    f"{workspace} is not a linked git worktree")
        given = os.path.abspath(os.fspath(workspace))
        try:
            real = os.path.realpath(os.fspath(workspace))
        except OSError:
            real = ""
        if not real or given != real:
            return ("worktree_not_registered",
                    f"{workspace} is a symlink, not a linked worktree path")
        for repo in repos:
            listed = _git_worktree_paths(repo)
            if key not in listed:
                continue
            common = _git_common_dir(workspace)
            if common is not None and common == (repo / ".git").resolve():
                return None
        return ("worktree_not_registered",
                f"{workspace} is not a listed linked worktree of a package repository")

    def __contains__(self, path: object) -> bool:
        return self.refusal(path) is None

    def __len__(self) -> int:
        with self._lock:
            return len(self._paths)



def render_pf_anchor(slots: int, *, proxy_port: int, subnet_base: str = "10.77") -> str:
    """The exact static pf anchor text for N fixed slot subnets."""
    if type(slots) is not int or not 1 <= slots <= 32:
        raise ValueError("slots must be an integer from 1 to 32")
    if type(proxy_port) is not int or not 1024 <= proxy_port <= 65535:
        raise ValueError("proxy_port must be an integer from 1024 to 65535")
    if not _subnet_base_ok(subnet_base):
        raise ValueError("subnet_base must look like 10.<0..255>")
    lines = [
        "# subagent isolation anchor (generated by `subagent vm install-pf`; do not edit)",
        f"# slots: {slots}, proxy port: {proxy_port}",
        "block drop quick on bridge inet6 all",
    ]
    for slot in range(1, slots + 1):
        prefix = f"{subnet_base}.{slot}"
        lines.append(f"# slot {slot}: {prefix}.0/29 gateway {prefix}.1")
        lines.append(
            f"pass in quick inet proto tcp from {prefix}.0/29 to {prefix}.1 "
            f"port {proxy_port} flags S/SA keep state"
        )
        lines.append(f"block drop quick inet from {prefix}.0/29 to any")
    return "\n".join(lines) + "\n"


def render_launchd_plist() -> bytes:
    payload = {
        "Label": PF_PLIST_LABEL,
        "ProgramArguments": [
            "/bin/sh",
            "-c",
            f"/sbin/pfctl -E && /sbin/pfctl -a {PF_ANCHOR_NAME} "
            f"-f {PF_ANCHOR_INSTALL_PATH}",
        ],
        "RunAtLoad": True,
        "StandardErrorPath": "/var/log/subagent-pfanchor.log",
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML)


@dataclass
class VmSlot:
    """One allocated slot. The bridge token is never rendered."""

    slot: int
    network: str
    volume: str
    subnet: str
    gateway: str
    guest_ip: str
    proxy_port: int
    worktree: Path
    image_tag: str
    slot_token: str = field(default="", repr=False)
    baseline: staging.Manifest | None = None


@dataclass(frozen=True)
class RunResult:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    container: str


@dataclass(frozen=True)
class GateResult:
    image_digest: str
    subnet: str
    gateway: str


@dataclass
class DestroyReport:
    removed: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    failed: dict[str, str] = field(default_factory=dict)
    # Containers deliberately left in place (name -> reason), in none of the lists above.
    kept: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class IsolationBackend(Protocol):
    def create(
        self, slot: int, worktree: Path, *, slot_token: str, image_tag: str | None = None
    ) -> VmSlot: ...

    def run(
        self, vm: VmSlot, argv: Sequence[str], *, env: Mapping[str, str] | None = None,
        timeout: float | None = None, env_role: str = "anthropic",
        mounts: Sequence[tuple[str, str]] = (),
    ) -> RunResult: ...

    def verify(
        self, vm: VmSlot, argv: Sequence[str], *, env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> RunResult: ...

    def destroy(self, vm: VmSlot) -> DestroyReport: ...


def _network_name(slot: int) -> str:
    return f"subagent-net-{slot}"


def _volume_name(slot: int) -> str:
    return f"subagent-vol-{slot}"


def _run_name(slot: int) -> str:
    return f"subagent-run-{slot}"


def _verify_name(slot: int) -> str:
    return f"subagent-verify-{slot}"


def _xfer_name(slot: int) -> str:
    return f"subagent-xfer-{slot}"


_HOLDER_LABEL = "subagent.holder"
_HOLDER_LOCKS: dict[str, threading.Lock] = {}
_HOLDER_LOCKS_GUARD = threading.Lock()


# Slot allocations (slot, slot_token) whose holder ensure_gateway refused as foreign;
# destroy of such an allocation must not sweep the holder name by name.
_HOLDER_CONFLICTS: set[tuple[int, str]] = set()


def _record_conflict(vm: VmSlot) -> None:
    with _HOLDER_LOCKS_GUARD:
        _HOLDER_CONFLICTS.add((vm.slot, vm.slot_token))


def _clear_conflict(vm: VmSlot) -> None:
    with _HOLDER_LOCKS_GUARD:
        _HOLDER_CONFLICTS.discard((vm.slot, vm.slot_token))


def _conflict_recorded(vm: VmSlot) -> bool:
    with _HOLDER_LOCKS_GUARD:
        return (vm.slot, vm.slot_token) in _HOLDER_CONFLICTS


def _holder_lock(name: str) -> threading.Lock:
    with _HOLDER_LOCKS_GUARD:
        return _HOLDER_LOCKS.setdefault(name, threading.Lock())


def _holder_name(slot: int) -> str:
    return f"subagent-hold-{slot}"


def _canary_name(slot: int) -> str:
    return f"subagent-canary-{slot}"


def _decode(data: bytes) -> str:
    return data.decode("utf-8", "replace")


def _tar_dir(root: Path) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for path in sorted(root.rglob("*")):
            archive.add(path, arcname=str(path.relative_to(root)), recursive=False)
    return buffer.getvalue()


def _split_member_name(name: str) -> tuple[str | None, tuple[str, ...]]:
    """Return ``(normalised, parts)`` for a tar member name.

    Real ``tar -cf - -C dir .`` writes ``./src/a.py`` and a ``./`` root entry,
    while staging's baseline keys are bare relative paths. ``"".join`` above
    strips any leading ``./`` and trailing ``/`` so a refused member can match
    its baseline path. An unsafe name (absolute or containing ``..``) returns
    ``(None, ())``; the caller keeps its raw form as the refusal key. The root
    entry returns ``("", ())`` and is skipped.
    """
    if not name or name.startswith("/"):
        return None, ()
    raw_parts = name.split("/")
    if any(part == ".." for part in raw_parts):
        return None, ()
    parts = tuple(part for part in raw_parts if part not in ("", "."))
    if not parts:
        return "", ()
    return "/".join(parts), parts


def _folded_member_path(name: str) -> str:
    """The host fold key: NFC then casefold, per path component."""
    return "/".join(
        unicodedata.normalize("NFC", part).casefold() for part in name.split("/")
    )


def _special_member_reason(member: tarfile.TarInfo) -> str:
    if member.issym():
        return "symlink members are not extracted"
    if member.islnk():
        return "hard link members are not extracted"
    if member.ischr():
        return "character device members are not extracted"
    if member.isblk():
        return "block device members are not extracted"
    if member.isfifo():
        return "fifo members are not extracted"
    return f"unsupported tar member type {member.type!r} is not extracted"


def _member_refusal(member: tarfile.TarInfo, max_member_bytes: int) -> str:
    if not (member.isreg() or member.isdir()):
        return _special_member_reason(member)
    if member.isreg() and member.size > max_member_bytes:
        return "file exceeds the size cap"
    return ""


def _member_digest(
    archive: tarfile.TarFile, member: tarfile.TarInfo
) -> str | None:
    """Hash one regular member without extracting it; None when unreadable."""
    try:
        source = archive.extractfile(member)
    except (OSError, tarfile.TarError):
        return None
    if source is None:
        return None
    digest = hashlib.sha256()
    try:
        with source:
            while True:
                chunk = source.read(1 << 20)
                if not chunk:
                    break
                digest.update(chunk)
    except (OSError, tarfile.TarError):
        return None
    return digest.hexdigest()


def _archive_workspace_state(archive_path: Path) -> dict[str, tuple[str, str]] | None:
    """Map regular files and symlinks in a volume tar to (kind, sha256)."""
    state: dict[str, tuple[str, str]] = {}
    try:
        with tarfile.open(archive_path, mode="r:*") as archive:
            for member in archive:
                normalised, parts = _split_member_name(member.name)
                if normalised is None:
                    return None
                if not parts or member.isdir():
                    continue
                if any(part in (".git", ".subagent") for part in parts):
                    continue
                if member.isreg():
                    digest = _member_digest(archive, member)
                    if digest is None:
                        return None
                    state[normalised] = ("file", digest)
                elif member.issym():
                    encoded = (member.linkname or "").encode("utf-8", "surrogateescape")
                    state[normalised] = (
                        "symlink", hashlib.sha256(encoded).hexdigest()
                    )
                else:
                    state[normalised] = ("other", "")
    except (OSError, tarfile.TarError):
        return None
    return state


def _changed_workspace_files(
    baseline: staging.Manifest | None,
    current: dict[str, tuple[str, str]] | None,
    withheld: Sequence[str] = (),
) -> int | None:
    if baseline is None or current is None:
        return None
    changed = 0
    for rel in baseline.keys() | current.keys():
        if any(part in (".git", ".subagent") for part in rel.split("/")):
            continue
        expected = baseline.entries.get(rel)
        actual = current.get(rel)
        if actual is None and rel in withheld:
            continue
        if (expected is None or actual is None
                or expected.kind != actual[0] or expected.sha256 != actual[1]):
            changed += 1
    return changed


def _staged_matches_baseline(target: Path, expected: object) -> bool:
    """Whether *target* is the regular baseline file, byte for byte."""
    if getattr(expected, "kind", None) != "file":
        return False
    try:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return False
    digest = hashlib.sha256()
    try:
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            digest.update(chunk)
    except OSError:
        return False
    finally:
        os.close(fd)
    return digest.hexdigest() == getattr(expected, "sha256", None)


_COLLISION_REASON = "path collides after casefold/NFC normalization"
_BELOW_REFUSED_REASON = "member is below a refused path"
_LOST_FOUND_REASON = "volume-root lost+found is never copied out"


def _is_lost_found(name: str) -> bool:
    """True when a root entry name folds to ``lost+found`` (NFC, casefold)."""
    return _folded_member_path(name) == "lost+found"


def _extract_host_tar(
    archive_path: Path,
    root: Path,
    *,
    max_member_bytes: int,
    max_total_bytes: int,
    baseline: Mapping[str, object] | None = None,
) -> tuple[dict[str, str], set[str]]:
    """Extract safe regular files/directories, listing every refused member by name.

    The tar is read from a file, never from memory. The sum of the members'
    apparent sizes is bounded by ``max_total_bytes``; crossing it aborts the
    whole transfer before staging applies anything.

    Names are normalised before they are used as refusal keys, and the whole
    archive is inspected before anything is written. Members that fold to the
    same host path (NFC then casefold, per component), including a new member
    that is a case twin of a baseline path, are refused as a group so the
    first-seen spelling cannot overwrite the other on a case-insensitive host.

    A regular member over the per-file cap whose bytes still match the baseline
    is returned in the second value instead of being refused: it is unchanged,
    so it neither needs staging nor may become a host delete (P3 r3, BLOCKING 1).
    """
    root.mkdir(parents=True, exist_ok=True)
    base = root.resolve()
    baseline_entries = baseline or {}
    refused: dict[str, str] = {}
    total = 0
    entries: list[tuple[tarfile.TarInfo, str, tuple[str, ...], str]] = []
    large_unchanged: set[int] = set()
    lost_found_roots: set[str] = set()
    lost_found_bad: set[str] = set()

    # First pass: read only. Nothing is created under ``root`` until every
    # collision group and every unsafe member is known.
    with tarfile.open(archive_path, mode="r:*") as archive:
        for member in archive:
            if member.isreg():
                total += member.size
                if total > max_total_bytes:
                    raise IsolationError(
                        "copy_out_too_large",
                        f"copy_out tar exceeds {max_total_bytes} bytes at apparent size",
                    )
            normalised, parts = _split_member_name(member.name)
            if normalised is None:
                if member.isreg() or member.isdir():
                    refused[member.name] = "member name is absolute or contains '..'"
                else:
                    refused[member.name] = _special_member_reason(member)
                continue
            if not parts:
                continue  # the archive's "." / "./" root entry
            if _is_lost_found(parts[0]):
                # copy_in empties the volume root, so a lost+found present at
                # copy_out time was created by the worker, not by the file
                # system. Only the exact empty lowercase directory (what ext4
                # recreates) is dropped silently; any other spelling, type or
                # content is reported under its own name. Keep this filter: it
                # stops a worker's case-variant from reaching the host.
                lost_found_roots.add(parts[0])
                if parts[0] != "lost+found" or len(parts) > 1 or not member.isdir():
                    lost_found_bad.add(parts[0])
                    refused[normalised] = _LOST_FOUND_REASON
                continue
            reason = _member_refusal(member, max_member_bytes)
            index = len(entries)
            entries.append((member, normalised, parts, reason))
            expected = baseline_entries.get(normalised)
            if (
                reason == "file exceeds the size cap"
                and getattr(expected, "kind", None) == "file"
                and _member_digest(archive, member)
                == getattr(expected, "sha256", None)
            ):
                large_unchanged.add(index)

    # Two root spellings of lost+found are a fold collision: refuse both.
    if len(lost_found_roots) > 1:
        lost_found_bad.update(lost_found_roots)
    for name in lost_found_bad:
        refused[name] = _LOST_FOUND_REASON

    baseline_by_fold: dict[str, set[str]] = {}
    for rel in baseline_entries:
        baseline_by_fold.setdefault(_folded_member_path(rel), set()).add(rel)

    groups: dict[str, list[int]] = {}
    for index, (_, normalised, _, _) in enumerate(entries):
        groups.setdefault(_folded_member_path(normalised), []).append(index)

    collided: set[int] = set()
    for fold, indices in groups.items():
        names = {entries[index][1] for index in indices}
        baselines = baseline_by_fold.get(fold, set())
        twin = bool(baselines) and any(name not in baselines for name in names)
        if len(indices) > 1 or twin:
            collided.update(indices)
            for index in indices:
                refused[entries[index][1]] = _COLLISION_REASON
            for rel in baselines:
                refused.setdefault(rel, _COLLISION_REASON)

    for index, (_, normalised, _, reason) in enumerate(entries):
        if index in collided or not reason or index in large_unchanged:
            continue
        refused.setdefault(normalised, reason)

    # Members below a refused path (notably below a colliding directory) are
    # refused too, before any of them is written.
    protected = {normalised for _, normalised, _, _ in entries
                 if normalised in refused}
    protected_folds = {_folded_member_path(name) for name in protected}
    for _, normalised, parts, _ in entries:
        if normalised in refused:
            continue
        if any(
            _folded_member_path("/".join(parts[:index])) in protected_folds
            for index in range(1, len(parts))
        ):
            refused[normalised] = _BELOW_REFUSED_REASON

    unchanged = {
        entries[index][1]
        for index in large_unchanged
        if entries[index][1] not in refused
    }

    # Second pass: write only the members that survived the first pass. Every
    # file is created exclusively and is never unlinked by name afterwards.
    with tarfile.open(archive_path, mode="r:*") as archive:
        for member in archive:
            normalised, parts = _split_member_name(member.name)
            if (
                normalised is None
                or not parts
                or _is_lost_found(parts[0])
                or normalised in refused
                or normalised in unchanged
            ):
                continue
            try:
                target = base.joinpath(*parts).resolve()
            except OSError as exc:
                refused[normalised] = (
                    f"cannot resolve member name: {exc.strerror or exc}"
                )
                continue
            if target != base and base not in target.parents:
                refused[normalised] = "member escapes the staging directory"
                continue
            if member.isdir():
                try:
                    target.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    refused[normalised] = (
                        f"cannot create directory: {exc.strerror or exc}"
                    )
                continue
            if not member.isreg():
                refused[normalised] = _special_member_reason(member)
                continue
            if member.size > max_member_bytes:
                refused[normalised] = "file exceeds the size cap"
                continue
            mode = member.mode & 0o777
            try:
                source = archive.extractfile(member)
                if source is None:
                    refused[normalised] = "cannot read member contents"
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(
                    target,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL
                    | getattr(os, "O_NOFOLLOW", 0),
                    mode,
                )
            except (OSError, tarfile.TarError) as exc:
                refused[normalised] = (
                    f"cannot write member on host: "
                    f"{getattr(exc, 'strerror', None) or exc}"
                )
                continue
            try:
                with os.fdopen(fd, "wb") as handle:
                    with source:
                        shutil.copyfileobj(source, handle, 1 << 16)
                    os.fchmod(handle.fileno(), mode)
            except (OSError, tarfile.TarError) as exc:
                # The partial file stays under its refused key; never unlink a
                # name after a failed write (on a folding host it could be a
                # different spelling's file).
                refused[normalised] = (
                    f"cannot write member on host: "
                    f"{getattr(exc, 'strerror', None) or exc}"
                )
    return refused, unchanged


class AppleContainerBackend:
    """The four-call isolation backend over the unprivileged `container` CLI."""

    def __init__(
        self,
        config: VmConfig,
        *,
        trace: Trace | None = None,
        worktrees: WorktreeRegistry | None = None,
    ) -> None:
        self.config = config
        self.trace = trace
        self.worktrees = worktrees
        self._active_process: subprocess.Popen[bytes] | None = None
        self._active_name: str | None = None
        # Absolute wall-clock deadline shared by setup, worker, verifier and copy-out.
        # Cleanup is outside this budget so cancellation can always release a slot.
        self.run_deadline: float | None = None
        # Set by cancel(): a container operation that has not spawned yet must
        # not start, and one already running is killed by _active_process.
        self._cancelled = threading.Event()
        # Holders this object ran itself and verified (never adopted ones).
        self._holders: set[str] = set()

    # --- process plumbing -------------------------------------------------

    def _cli_path(self) -> str:
        path = shutil.which(self.config.container_bin)
        if path is None:
            raise SpawnRefused(
                "cli_unavailable",
                f"{self.config.container_bin!r} is not on PATH",
            )
        return path

    def _cli_env(self) -> dict[str, str]:
        env: dict[str, str] = {}
        for name in _CLI_ENV_NAMES:
            value = os.environ.get(name)
            if value is not None:
                env[name] = value
        for name, value in os.environ.items():
            if name.startswith("LC_") and not any(marker in name.upper() for marker in _MARKERS):
                env[name] = value
        return env

    def _run_cli(
        self, argv: Sequence[str], *, data: bytes | None = None, timeout: float | None = None
    ) -> tuple[int, bytes, bytes]:
        path = self._cli_path()
        if timeout is None:
            timeout = self.config.cli_timeout
        try:
            process = subprocess.Popen(
                [path, *argv],
                stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self._cli_env(),
            )
        except OSError as exc:
            raise IsolationError("cli_failed", f"cannot start container: {exc}") from exc
        try:
            out, err = process.communicate(data, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self._reap(process)
            raise IsolationError(
                "timeout", f"container command timed out after {timeout} seconds"
            ) from exc
        return process.returncode or 0, out, err

    def _reap(self, process: subprocess.Popen[bytes]) -> None:
        """Kill a timed-out child and close its pipes without waiting forever."""
        if process.poll() is None:
            with contextlib.suppress(OSError):
                process.kill()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                process.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=5)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()

    def _run_cli_to_file(
        self,
        argv: Sequence[str],
        destination: Path,
        *,
        cap: int,
        timeout: float | None = None,
    ) -> tuple[int, bytes]:
        """Stream a CLI's stdout to a file, enforcing a hard byte cap and timeout.

        Memory use stays bounded by the read chunk; the tar is never buffered.
        Crossing ``cap`` kills the CLI and raises ``copy_out_too_large``.
        """
        path = self._cli_path()
        if timeout is None:
            timeout = self.config.cli_timeout
        with tempfile.TemporaryFile() as error_file, open(destination, "wb") as output:
            try:
                process = subprocess.Popen(
                    [path, *argv],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=error_file,
                    env=self._cli_env(),
                )
            except OSError as exc:
                raise IsolationError("cli_failed", f"cannot start container: {exc}") from exc
            assert process.stdout is not None
            descriptor = process.stdout.fileno()
            deadline = time.monotonic() + timeout
            total = 0
            failure: IsolationError | None = None
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if self._cancelled.is_set():
                        failure = IsolationError("cancelled", "container transfer was cancelled")
                        break
                    if self.run_deadline is not None:
                        remaining = min(remaining, self.run_deadline - time.time())
                    if remaining <= 0:
                        failure = IsolationError(
                            "timeout", f"container command timed out after {timeout} seconds"
                        )
                        break
                    try:
                        ready, _, _ = select.select([descriptor], [], [], min(remaining, 0.25))
                    except (OSError, ValueError) as exc:
                        failure = IsolationError(
                            "cli_failed", f"cannot read container output: {exc}"
                        )
                        break
                    if not ready:
                        continue
                    try:
                        chunk = os.read(descriptor, 1 << 16)
                    except OSError as exc:
                        failure = IsolationError(
                            "cli_failed", f"cannot read container output: {exc}"
                        )
                        break
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > cap:
                        failure = IsolationError(
                            "copy_out_too_large",
                            f"copy_out stream exceeds {cap} bytes",
                        )
                        break
                    try:
                        output.write(chunk)
                    except OSError as exc:
                        failure = IsolationError(
                            "copy_out_failed", f"cannot stage container output: {exc}"
                        )
                        break
            finally:
                if failure is not None:
                    self._reap(process)
                else:
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self._reap(process)
                        failure = IsolationError(
                            "timeout", f"container command timed out after {timeout} seconds"
                        )
                    finally:
                        with contextlib.suppress(OSError):
                            process.stdout.close()
            if failure is not None:
                raise failure
            error_file.seek(0)
            return process.returncode or 0, error_file.read()

    def _checked(
        self, argv: Sequence[str], reason: str, *, data: bytes | None = None
    ) -> tuple[bytes, bytes]:
        code, out, err = self._run_cli(argv, data=data)
        if code != 0:
            raise IsolationError(reason, _decode(err).strip() or f"exit {code}")
        return out, err

    # --- trace ------------------------------------------------------------

    def _trace(
        self,
        op: str,
        slot: int,
        *,
        outcome: str,
        reason: str | None = None,
        network: str | None = None,
        volume: str | None = None,
        image: str | None = None,
        image_digest: str | None = None,
        elapsed: float = 0.0,
        exit_code: object = _MISSING,
        detail: str | None = None,
        secret: str | None = None,
    ) -> None:
        if self.trace is None:
            return
        if isinstance(secret, str) and secret and detail:
            detail = detail.replace(secret, "<redacted>")
        fields: dict[str, Any] = {
            "op": op,
            "slot": slot,
            "outcome": outcome,
            "reason": reason,
            "network": network if network is not None else _network_name(slot),
            "volume": volume if volume is not None else _volume_name(slot),
            "image": image if image is not None else self.config.image_tag,
            "image_digest": image_digest,
            "elapsed_seconds": max(0.0, elapsed),
        }
        if exit_code is not _MISSING:
            fields["exit_code"] = exit_code
        if detail:
            fields["detail"] = detail
        with contextlib.suppress(Exception):
            self.trace.write("vm", **fields)

    # --- validation -------------------------------------------------------

    def _check_slot(self, slot: int) -> None:
        if type(slot) is not int or not 1 <= slot <= self.config.slots:
            raise SpawnRefused(
                "slot_out_of_range",
                f"slot {slot!r} is outside 1..{self.config.slots}",
            )

    def _check_image_ref(self, image: str) -> None:
        if not _safe_image_ref(image):
            raise SpawnRefused("image_ref_unsafe", f"unsafe image reference {image!r}")

    def _check_worktree(self, worktree: Path) -> None:
        if not worktree.is_dir():
            raise SpawnRefused("worktree_missing", f"worktree {worktree} does not exist")
        if (worktree / ".git").is_dir():
            raise SpawnRefused(
                "worktree_is_main_checkout",
                f"{worktree} is a main checkout, not a dedicated worktree",
            )

    def _check_env(self, env: Mapping[str, str]) -> None:
        refused: list[str] = []
        for name in env:
            if not isinstance(name, str) or not name:
                refused.append(repr(name))
                continue
            upper = name.upper()
            parts = upper.split("_")
            if (
                upper in _ROUTE_ENV
                or any(marker in upper for marker in _MARKERS)
                or any(part in _SENSITIVE_PARTS for part in parts)
                or any(needle in upper for needle in _SENSITIVE_SUBSTRINGS)
            ):
                refused.append(name)
        if refused:
            raise SpawnRefused(
                "env_refused",
                "refusing to pass credential or proxy variables: " + ", ".join(sorted(refused)),
            )

    # --- create and destroy ----------------------------------------------

    def create(
        self, slot: int, worktree: Path, *, slot_token: str, image_tag: str | None = None
    ) -> VmSlot:
        started = time.monotonic()
        image = image_tag if image_tag is not None else self.config.image_tag
        network = _network_name(slot)
        volume = _volume_name(slot)
        try:
            self._check_slot(slot)
            if not _valid_slot_token(slot_token):
                raise SpawnRefused(
                    "token_invalid",
                    "slot_token must be a printable ASCII string of at least 16 characters "
                    "without whitespace",
                )
            self._check_image_ref(image)
            self._check_worktree(Path(worktree))
            if self._network_present(slot):
                raise SpawnRefused(
                    "slot_in_use", f"network {network} already exists"
                )
            vm = VmSlot(
                slot=slot,
                network=network,
                volume=volume,
                subnet=f"{self.config.subnet_base}.{slot}.0/29",
                gateway=f"{self.config.subnet_base}.{slot}.1",
                guest_ip=f"{self.config.subnet_base}.{slot}.2",
                proxy_port=self.config.proxy_port,
                worktree=Path(worktree),
                image_tag=image,
                slot_token=slot_token,
            )
            try:
                self._checked(
                    ["network", "create", "--internal", "--subnet", vm.subnet, vm.network],
                    "network_create_failed",
                )
            except IsolationError:
                # The CLI can report failure after creating the network.
                if self._network_present(slot):
                    self._remove_resource(["network", "delete", vm.network])
                raise
            try:
                self._network_gate(vm)
                self._checked(
                    ["volume", "create", "-s", self.config.volume_size, vm.volume],
                    "volume_create_failed",
                )
            except Exception:
                self._remove_resource(["network", "delete", vm.network])
                raise
        except SpawnRefused as exc:
            self._trace(
                "create", slot, outcome="refused", reason=exc.reason,
                network=network, volume=volume, image=image,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=slot_token,
            )
            raise
        except IsolationError as exc:
            self._trace(
                "create", slot, outcome="error", reason=exc.reason,
                network=network, volume=volume, image=image,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=slot_token,
            )
            raise
        self._trace(
            "create", slot, outcome="ok", network=network, volume=volume, image=image,
            elapsed=time.monotonic() - started, secret=slot_token,
        )
        return vm

    @contextlib.contextmanager
    def session(
        self, slot: int, worktree: Path, *, slot_token: str, image_tag: str | None = None
    ) -> Iterator[VmSlot]:
        vm = self.create(slot, worktree, slot_token=slot_token, image_tag=image_tag)
        try:
            yield vm
        finally:
            self.destroy(vm)

    def destroy(self, vm: VmSlot) -> DestroyReport:
        started = time.monotonic()
        removed: list[str] = []
        missing: list[str] = []
        failed: dict[str, str] = {}
        kept: dict[str, str] = {}
        containers = (
            _run_name(vm.slot), _verify_name(vm.slot),
            _xfer_name(vm.slot), _canary_name(vm.slot),
        )
        holder = _holder_name(vm.slot)
        self._holders.discard(holder)
        for name in containers:
            self._destroy_one("container", name, removed, missing, failed)
        # Ownership is decided by the holder's own label, on every path. The conflict
        # record plays no part here: destroy never reads it.
        kind, row = self._holder_probe(holder)
        if kind == "none":
            missing.append(holder)
        elif row is not None and self._row_owned_by_label(row, vm.slot):
            self._destroy_one("container", holder, removed, missing, failed)
        else:
            kept[holder] = (
                "inspect did not prove the ownership label; left in place"
                if row is None
                else f"not labelled {_HOLDER_LABEL}={vm.slot}; left in place"
            )
        self._destroy_one("volume", vm.volume, removed, missing, failed)
        self._destroy_one("network", vm.network, removed, missing, failed)
        report = DestroyReport(tuple(removed), tuple(missing), failed, kept)
        self._trace(
            "destroy", vm.slot, outcome="error" if failed else "ok",
            reason="destroy_failed" if failed else None,
            network=vm.network, volume=vm.volume, image=vm.image_tag,
            elapsed=time.monotonic() - started,
            detail="; ".join(sorted(failed)) if failed else None,
            secret=vm.slot_token,
        )
        if failed:
            raise DestroyFailed(report)
        _clear_conflict(vm)
        return report

    def _destroy_one(
        self,
        kind: str,
        name: str,
        removed: list[str],
        missing: list[str],
        failed: dict[str, str],
    ) -> None:
        try:
            if not self._exists(kind, name):
                missing.append(name)
                return
            if kind == "container":
                for verb in ("kill", "stop"):
                    code, _, _ = self._run_cli([verb, name])
                    if code == 0:
                        break
                self._run_cli(["rm", "-f", name])
            elif kind == "volume":
                self._run_cli(["volume", "delete", name])
            else:
                self._run_cli(["network", "delete", name])
            if self._exists(kind, name):
                failed[name] = "still present after removal"
            else:
                removed.append(name)
        except Exception as exc:  # noqa: BLE001 - every step is attempted
            failed[name] = str(exc) or type(exc).__name__

    def _exists(self, kind: str, name: str) -> bool:
        if kind == "container":
            argv = ["inspect", name]
        elif kind == "volume":
            argv = ["volume", "inspect", name]
        else:
            argv = ["network", "inspect", name]
        code, _, _ = self._run_cli(argv)
        return code == 0

    def _remove_resource(self, argv: Sequence[str]) -> None:
        with contextlib.suppress(Exception):
            self._run_cli(argv)

    def _network_present(self, slot: int) -> bool:
        code, out, err = self._run_cli(["network", "inspect", _network_name(slot)])
        if code != 0:
            return False
        try:
            data = json.loads(out)
        except ValueError as exc:
            raise SpawnRefused(
                "inspect_unreadable", f"network inspect is not JSON: {exc}"
            ) from exc
        if not isinstance(data, list):
            raise SpawnRefused("inspect_unreadable", "network inspect is not a list")
        return bool(data)

    # --- spawn gate -------------------------------------------------------

    def check_spawn(self, vm: VmSlot) -> GateResult:
        return self._gate_call(
            vm, network=True, canary=self.config.canary == "live"
        )

    def check_image(self, vm: VmSlot, image_tag: str) -> GateResult:
        """Gate one additional local image by tag and locked digest, no network."""
        return self.check_image_tag(vm.worktree, image_tag)

    def check_image_tag(self, worktree: Path, image_tag: str) -> GateResult:
        """Gate an image before any slot resource exists.

        The verification container may use a different image from the worker's;
        both are gated first so a bad image cannot leave resources behind.
        """
        self._cli_path()
        self._check_image_ref(image_tag)
        probe = VmSlot(
            slot=1,
            network=_network_name(1),
            volume=_volume_name(1),
            subnet=f"{self.config.subnet_base}.1.0/29",
            gateway=f"{self.config.subnet_base}.1.1",
            guest_ip=f"{self.config.subnet_base}.1.2",
            proxy_port=self.config.proxy_port,
            worktree=Path(worktree),
            image_tag=image_tag,
        )
        lock = self._image_lock(probe)
        if image_tag not in lock:
            raise SpawnRefused(
                "image_unlocked", f"tag {image_tag!r} is not in the image lock"
            )
        digest = self._image_gate(probe, lock[image_tag])
        return GateResult(digest, probe.subnet, probe.gateway)

    def cancel(self) -> None:
        """Kill the container run this backend currently has attached, if any.

        The flag also makes a later ``run``/``verify``/copy refuse to spawn:
        cancel can land between the caller's check and the process start.
        """
        self._cancelled.set()
        process, name = self._active_process, self._active_name
        if process is not None and process.poll() is None:
            with contextlib.suppress(OSError):
                process.kill()
        if name is not None:
            self._stop_by_name(name)

    def _check_cancelled(self) -> None:
        if self._cancelled.is_set():
            raise IsolationError("cancelled", "container operation was cancelled")
        if self.run_deadline is not None and time.time() >= self.run_deadline:
            raise IsolationError("timeout", "container run deadline expired")

    def _gate_call(
        self, vm: VmSlot, *, network: bool, canary: bool, http: bool = False
    ) -> GateResult:
        started = time.monotonic()
        try:
            gate = self._gate(vm, network=network, canary=canary, http=http)
        except SpawnRefused as exc:
            self._trace(
                "gate", vm.slot, outcome="refused", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=vm.slot_token,
            )
            raise
        except IsolationError as exc:
            self._trace(
                "gate", vm.slot, outcome="error", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=vm.slot_token,
            )
            raise
        self._trace(
            "gate", vm.slot, outcome="ok", network=vm.network, volume=vm.volume,
            image=vm.image_tag, image_digest=gate.image_digest,
            elapsed=time.monotonic() - started, secret=vm.slot_token,
        )
        return gate

    def _gate(
        self, vm: VmSlot, *, network: bool, canary: bool, http: bool = False
    ) -> GateResult:
        self._cli_path()
        if network:
            self._network_gate(vm)
        lock = self._image_lock(vm)
        if vm.image_tag not in lock:
            raise SpawnRefused(
                "image_unlocked", f"tag {vm.image_tag!r} is not in the image lock"
            )
        digest = self._image_gate(vm, lock[vm.image_tag])
        self._volume_gate(vm)
        if canary:
            self._canary_gate(vm, http=http)
        return GateResult(digest, vm.subnet, vm.gateway)

    def _network_gate(self, vm: VmSlot) -> None:
        code, out, _ = self._run_cli(["network", "inspect", vm.network])
        if code != 0:
            raise SpawnRefused("network_missing", f"network {vm.network} does not exist")
        try:
            data = json.loads(out)
        except ValueError as exc:
            raise SpawnRefused(
                "inspect_unreadable", f"network inspect is not JSON: {exc}"
            ) from exc
        if not isinstance(data, list):
            raise SpawnRefused("inspect_unreadable", "network inspect is not a list")
        if not data:
            raise SpawnRefused("network_missing", f"network {vm.network} is not listed")
        item = data[0]
        if not isinstance(item, dict):
            raise SpawnRefused("inspect_unreadable", "network inspect entry is not an object")
        configuration = item.get("configuration")
        status = item.get("status")
        if not isinstance(configuration, dict) or not isinstance(status, dict):
            raise SpawnRefused("inspect_unreadable", "network inspect has no configuration/status")
        if configuration.get("mode") != "hostOnly":
            raise SpawnRefused(
                "network_not_internal",
                f"network {vm.network} mode is {configuration.get('mode')!r}",
            )
        if status.get("ipv4Subnet") != vm.subnet:
            raise SpawnRefused(
                "subnet_mismatch",
                f"network subnet is {status.get('ipv4Subnet')!r}, expected {vm.subnet!r}",
            )
        if status.get("ipv4Gateway") != vm.gateway:
            raise SpawnRefused(
                "gateway_mismatch",
                f"network gateway is {status.get('ipv4Gateway')!r}, expected {vm.gateway!r}",
            )

    def _image_lock(self, vm: VmSlot) -> dict[str, str]:
        try:
            resolved = Path(self.config.lock_path).resolve()
            worktree = Path(vm.worktree).resolve()
        except OSError as exc:
            raise SpawnRefused(
                "lock_invalid", f"cannot resolve the image lock path: {exc}"
            ) from exc
        if resolved == worktree or worktree in resolved.parents:
            raise SpawnRefused(
                "lock_invalid",
                f"image lock {resolved} is inside the worktree the worker can write",
            )
        try:
            return load_image_lock(resolved)
        except ImageLockError as exc:
            raise SpawnRefused("lock_invalid", exc.detail or str(exc)) from exc

    def _image_gate(self, vm: VmSlot, expected: str) -> str:
        code, out, _ = self._run_cli(["image", "inspect", vm.image_tag])
        if code != 0 or not out.strip():
            raise SpawnRefused(
                "image_missing", f"image {vm.image_tag!r} is not in the local store"
            )
        try:
            data = json.loads(out)
        except ValueError as exc:
            raise SpawnRefused(
                "inspect_unreadable", f"image inspect is not JSON: {exc}"
            ) from exc
        if not isinstance(data, list) or not data:
            raise SpawnRefused("inspect_unreadable", "image inspect is not a non-empty list")
        try:
            digest = data[0]["configuration"]["descriptor"]["digest"]
        except (KeyError, IndexError, TypeError) as exc:
            raise SpawnRefused("inspect_unreadable", "image inspect has no digest") from exc
        if not isinstance(digest, str):
            raise SpawnRefused("inspect_unreadable", "image digest is not a string")
        if digest != expected:
            raise SpawnRefused(
                "image_digest_mismatch",
                f"image digest is {digest!r}, lock says {expected!r}",
            )
        return digest

    def _volume_gate(self, vm: VmSlot) -> None:
        code, out, _ = self._run_cli(["volume", "inspect", vm.volume])
        if code != 0:
            raise SpawnRefused("volume_missing", f"volume {vm.volume} does not exist")
        try:
            data = json.loads(out)
        except ValueError as exc:
            raise SpawnRefused(
                "inspect_unreadable", f"volume inspect is not JSON: {exc}"
            ) from exc
        if not isinstance(data, list) or not data:
            raise SpawnRefused("inspect_unreadable", "volume inspect is not a non-empty list")
        try:
            size = data[0]["configuration"]["sizeInBytes"]
        except (KeyError, IndexError, TypeError) as exc:
            raise SpawnRefused("inspect_unreadable", "volume inspect has no size") from exc
        expected = _size_bytes(self.config.volume_size)
        if type(size) is not int or size != expected:
            raise SpawnRefused(
                "volume_size_mismatch",
                f"volume size is {size!r}, expected {expected}",
            )

    def _other_slot(self, slot: int) -> int:
        if slot < self.config.slots:
            return slot + 1
        if slot > 1:
            return slot - 1
        return 2

    def _canary_gate(self, vm: VmSlot, http: bool = False) -> None:
        name = _canary_name(vm.slot)
        other_port = 22 if vm.proxy_port != 22 else 8000
        other_gateway = f"{self.config.subnet_base}.{self._other_slot(vm.slot)}.1"
        argv = [
            "run", "--rm", "--read-only", "--cap-drop", "ALL",
            "-u", self.config.user, "--name", name, "--network", vm.network,
            vm.image_tag,
            "subagent-canary",
            "--allow", f"{vm.gateway}:{vm.proxy_port}",
            "--block", f"{vm.gateway}:{other_port}",
            "--block", f"{other_gateway}:{vm.proxy_port}",
            "--block", "1.1.1.1:443",
            "--block-udp", f"{vm.gateway}:53",
            "--block-v6",
        ]
        if http:
            argv += ["--http", f"{vm.gateway}:{vm.proxy_port}"]
        try:
            code, out, err = self._run_cli(
                argv, timeout=self.config.canary_timeout
            )
        except IsolationError as exc:
            self._remove_container(name)
            detail = exc.detail or str(exc)
            if exc.reason == "timeout":
                detail = f"canary timed out after {self.config.canary_timeout}s: {detail}"
            raise SpawnRefused("canary_failed", detail) from exc
        text = _decode(out)
        if code != 0 or not any(line.strip() == "CANARY_OK" for line in text.splitlines()):
            self._remove_container(name)
            detail = (text + "\n" + _decode(err)).strip() or f"canary exited {code}"
            lines = [line.strip() for line in text.splitlines()]
            if any(line.startswith("CANARY_BRIDGE_UNREACHABLE") for line in lines) and not any(
                line.startswith("CANARY_LEAK") for line in lines
            ):
                exe = os.path.realpath(sys.executable)
                raise SpawnRefused(
                    "bridge_unreachable",
                    f"{detail}\nThe host bridge accepted no HTTP request from inside the slot. "
                    f"Likely cause: the macOS Application Firewall blocks incoming connections "
                    f"to {exe}. Check with: "
                    f"/usr/libexec/ApplicationFirewall/socketfilterfw --getappblocked {exe}",
                )
            raise SpawnRefused("canary_failed", detail)

    # --- run and verify ---------------------------------------------------

    def _worker_argv(
        self,
        vm: VmSlot,
        name: str,
        network: str,
        command: Sequence[str],
        env: Mapping[str, str],
        mounts: Sequence[tuple[str, str]] = (),
    ) -> list[str]:
        argv = [
            "run", "--rm", "--name", name, "--network", network,
            "--cpus", str(self.config.cpus), "-m", self.config.memory,
            "-u", self.config.user, "--ulimit",
            f"nproc={self.config.nproc}:{self.config.nproc}",
            "--read-only", "--cap-drop", "ALL", "--tmpfs", "/tmp",
            "-v", f"{vm.volume}:/workspace", "-w", "/workspace",
        ]
        for volume, target in mounts:
            argv.extend(["--mount", f"type=volume,source={volume},target={target},readonly"])
        for key, value in env.items():
            argv.extend(["-e", f"{key}={value}"])
        argv.append(vm.image_tag)
        argv.extend(str(item) for item in command)
        return argv

    def _execute(
        self, vm: VmSlot, name: str, argv: Sequence[str], timeout: float | None
    ) -> RunResult:
        self._check_cancelled()
        if self.run_deadline is not None:
            # The spawn gate itself may have consumed most of the caller's budget.
            remaining = max(0.0, self.run_deadline - time.time())
            timeout = min(timeout, remaining) if timeout is not None else remaining
        path = self._cli_path()
        try:
            process = subprocess.Popen(
                [path, *argv],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self._cli_env(),
            )
        except OSError as exc:
            raise IsolationError("spawn_failed", f"cannot start container: {exc}") from exc
        self._active_process, self._active_name = process, name
        timed_out = False
        try:
            # cancel() may have run while Popen was returning, before publication.
            if self._cancelled.is_set():
                self.cancel()
            out, err = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._stop_by_name(name)
            process.kill()
            try:
                out, err = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                self._reap(process)
                out, err = b"", b""
        finally:
            self._active_process, self._active_name = None, None
        stdout = _decode(out)
        stderr = _decode(err)
        if vm.slot_token:
            stdout = stdout.replace(vm.slot_token, "<redacted>")
            stderr = stderr.replace(vm.slot_token, "<redacted>")
        return RunResult(
            exit_code=None if timed_out else process.returncode,
            stdout=stdout,
            stderr=stderr,
            timed_out=timed_out,
            container=name,
        )

    def _stop_by_name(self, name: str) -> None:
        for verb in ("kill", "stop"):
            try:
                code, _, _ = self._run_cli([verb, name], timeout=min(2.0, self.config.cli_timeout))
            except Exception:  # noqa: BLE001 - cleanup never masks the timeout
                continue
            if code == 0:
                return

    def run(
        self, vm: VmSlot, argv: Sequence[str], *, env: Mapping[str, str] | None = None,
        timeout: float | None = None, env_role: str = "anthropic",
        mounts: Sequence[tuple[str, str]] = (),
    ) -> RunResult:
        started = time.monotonic()
        self._check_cancelled()
        caller = dict(env or {})
        try:
            if not isinstance(env_role, str) or env_role not in ENV_ROLES:
                raise SpawnRefused("env_refused", f"unknown env role {env_role!r}")
            self._check_env(caller)
            mounts = _checked_login_mounts(mounts)
        except SpawnRefused as exc:
            self._trace(
                "run", vm.slot, outcome="refused", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=vm.slot_token,
            )
            raise
        gate = self._gate_call(
            vm, network=True, canary=self.config.canary == "live", http=True
        )
        name = _run_name(vm.slot)
        url_name, token_name = ENV_ROLES[env_role]
        entries = {
            url_name: f"http://{vm.gateway}:{vm.proxy_port}",
            token_name: vm.slot_token,
            **caller,
        }
        full = self._worker_argv(vm, name, vm.network, argv, entries, mounts)
        try:
            result = self._execute(vm, name, full, timeout)
        except IsolationError as exc:
            self._trace(
                "run", vm.slot, outcome="error", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                image_digest=gate.image_digest, elapsed=time.monotonic() - started,
                detail=exc.detail, secret=vm.slot_token,
            )
            raise
        self._trace(
            "run", vm.slot, outcome="ok", network=vm.network, volume=vm.volume,
            image=vm.image_tag, image_digest=gate.image_digest,
            elapsed=time.monotonic() - started, exit_code=result.exit_code,
            secret=vm.slot_token,
        )
        return result

    def verify(
        self, vm: VmSlot, argv: Sequence[str], *, env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> RunResult:
        started = time.monotonic()
        self._check_cancelled()
        caller = dict(env or {})
        try:
            self._check_env(caller)
        except SpawnRefused as exc:
            self._trace(
                "verify", vm.slot, outcome="refused", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=vm.slot_token,
            )
            raise
        gate = self._gate_call(vm, network=False, canary=False)
        name = _verify_name(vm.slot)
        full = self._worker_argv(vm, name, "none", argv, caller)
        try:
            result = self._execute(vm, name, full, timeout)
        except IsolationError as exc:
            self._trace(
                "verify", vm.slot, outcome="error", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                image_digest=gate.image_digest, elapsed=time.monotonic() - started,
                detail=exc.detail, secret=vm.slot_token,
            )
            raise
        self._trace(
            "verify", vm.slot, outcome="ok", network=vm.network, volume=vm.volume,
            image=vm.image_tag, image_digest=gate.image_digest,
            elapsed=time.monotonic() - started, exit_code=result.exit_code,
            secret=vm.slot_token,
        )
        return result

    # --- transfers --------------------------------------------------------

    def _temp_dir(self) -> Path:
        base = self.config.state_dir
        if base is None:
            return Path(tempfile.mkdtemp(prefix="subagent-vm-"))
        path = Path(base)
        path.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="subagent-vm-", dir=path))

    def _start_helper(self, vm: VmSlot, name: str) -> None:
        argv = [
            "run", "-d", "--name", name, "--network", "none",
            "--cpus", str(self.config.cpus), "-m", self.config.memory,
            "--read-only",
            # The helper works on the volume as root: a fresh ext4 volume has a
            # root-owned /workspace and lost+found that uid 1000 can neither wipe,
            # extract into nor chown. It has no network, a read-only root file
            # system and only the slot volume, and it drops every capability but
            # three: CHOWN (final `chown -R user`), DAC_OVERRIDE (read, remove and
            # write worker files whatever their mode or owner), FOWNER (removing
            # entries under a sticky-bit directory owned by another uid, and
            # mode changes on files the helper does not own). No SETUID/SETGID/MKNOD/
            # NET_*/SYS_*. The worker container's own user and flags are unchanged.
            "-u", "0", "--cap-drop", "ALL",
            "--cap-add", "CHOWN", "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER",
            "-v", f"{vm.volume}:/workspace", vm.image_tag,
            "sh", "-c", "sleep 3600",
        ]
        self._checked(argv, "helper_failed")

    def _holder_probe(self, name: str) -> tuple[str, dict[str, Any] | None]:
        """("none", None): the CLI reports no such container (non-zero exit);
        ("unknown", None): inspect raised or printed something that is not a list of
        objects, so nothing is proven; ("row", row): the first inspected row."""
        try:
            code, out, _ = self._run_cli(["inspect", name])
        except IsolationError:
            return "unknown", None
        if code != 0:
            return "none", None
        try:
            data = json.loads(_decode(out))
        except ValueError:
            return "unknown", None
        if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
            return "unknown", None
        row = data[0]
        conf = row.get("configuration")
        cid = conf.get("id") if isinstance(conf, dict) else None
        if not isinstance(cid, str) or cid != name:
            return "unknown", None
        if "id" in row and row["id"] != name:
            return "unknown", None
        return "row", row

    def _holder_row(self, name: str) -> dict[str, Any] | None:
        """The inspected row of `name`, or None when there is none or it is unreadable."""
        return self._holder_probe(name)[1]

    @staticmethod
    def _row_running(row: dict[str, Any] | None) -> bool:
        if row is None:
            return False
        status = row.get("status")
        if isinstance(status, dict):
            status = status.get("state")
        return isinstance(status, str) and status == "running"

    @staticmethod
    def _row_owned_by_label(row: dict[str, Any] | None, slot: int) -> bool:
        if row is None:
            return False
        conf = row.get("configuration")
        labels = conf.get("labels") if isinstance(conf, dict) else None
        if not isinstance(labels, dict):
            return False
        value = labels.get(_HOLDER_LABEL)
        return isinstance(value, str) and value == str(slot)

    def _holder_running(self, name: str) -> bool:
        return self._row_running(self._holder_row(name))

    def ensure_gateway(self, vm: VmSlot) -> None:
        """Keep one hardened sleeping container on the slot network so the gateway
        address exists on the host before BridgeProxy binds it. Only a holder proven
        to be ours (label, or this object's own record) is adopted or removed."""
        self._check_cancelled()
        name = _holder_name(vm.slot)
        with _holder_lock(name):
            self._check_cancelled()
            try:
                self._ensure_gateway_locked(vm, name)
            except IsolationError as exc:
                if exc.reason == "holder_conflict":
                    _record_conflict(vm)
                elif exc.reason == "holder_failed":
                    # Nothing foreign is at the name (or what is there is ours).
                    _clear_conflict(vm)
                raise
            _clear_conflict(vm)

    def _ensure_gateway_locked(self, vm: VmSlot, name: str) -> None:
        kind, row = self._holder_probe(name)
        owned = row is not None and (
            name in self._holders or self._row_owned_by_label(row, vm.slot))
        if owned and self._row_running(row):
            return
        if kind != "none" and not owned:
            # Something at the name is not proven ours: protect it from destroy before
            # any gate or cancel check can end the call.
            _record_conflict(vm)
        self._holders.discard(name)
        # The holder is a spawn like any other: same slot, image and network gates.
        self._check_slot(vm.slot)
        self._check_image_ref(vm.image_tag)
        lock = self._image_lock(vm)
        if vm.image_tag not in lock:
            raise SpawnRefused(
                "image_unlocked", f"tag {vm.image_tag!r} is not in the image lock"
            )
        self._image_gate(vm, lock[vm.image_tag])
        self._network_gate(vm)
        self._check_cancelled()
        if owned:
            # Ours but not running: replace it.
            self._remove_container(name)
        argv = [
            "run", "-d", "--name", name, "--network", vm.network,
            "--label", f"{_HOLDER_LABEL}={vm.slot}",
            "--cpus", str(self.config.cpus), "-m", self.config.memory,
            "-u", self.config.user, "--ulimit",
            f"nproc={self.config.nproc}:{self.config.nproc}",
            "--read-only", "--cap-drop", "ALL",
            vm.image_tag, "sleep", "86400",
        ]
        try:
            code, _, err = self._run_cli(argv)
            detail = _decode(err).strip() or f"exit {code}"
        except IsolationError as exc:
            code, detail = None, exc.detail or str(exc)
        if code != 0:
            # Nothing is known to be created by this call: reconcile by inspecting.
            kind, existing = self._holder_probe(name)
            if kind == "none":
                raise IsolationError("holder_failed", detail)
            if existing is not None and self._row_owned_by_label(existing, vm.slot):
                if self._row_running(existing):
                    return  # adopted; not recorded, re-proven by label each call
                self._remove_container(name)
                raise IsolationError("holder_failed", detail)
            raise IsolationError(
                "holder_conflict",
                f"{name} exists or is unreadable and is not a proven holder of slot "
                f"{vm.slot}; left untouched",
            )
        try:
            if not self._holder_running(name):
                raise IsolationError("holder_failed", f"{name} is not running")
            self._holders.add(name)
        except IsolationError as exc:
            self._remove_container(name)
            if exc.reason == "holder_failed":
                raise
            raise IsolationError("holder_failed", exc.detail or str(exc)) from exc

    def _remove_container(self, name: str) -> None:
        try:
            code, _, _ = self._run_cli(["rm", "-f", name])
        except Exception:  # noqa: BLE001 - cleanup is best effort
            return
        if code != 0:
            self._stop_by_name(name)
            with contextlib.suppress(Exception):
                self._run_cli(["rm", "-f", name])

    def copy_in(self, vm: VmSlot) -> staging.Manifest:
        started = time.monotonic()
        self._check_cancelled()
        stage: Path | None = None
        helper = _xfer_name(vm.slot)
        try:
            stage = self._temp_dir()
            manifest = staging.copy_in(
                vm.worktree,
                stage,
                tracked_only=True,
                allow=self.config.copy_in_allow,
                secret_allow_file=self.config.secret_allow_file,
                secret_allow_write_roots=(vm.worktree,),
            )
            if self.config.verify_only:
                # copy_in_allow can also select untracked files. A private check
                # must always be tracked, even when those globs overlap it.
                tracked = (
                    set(staging._tracked_selection(vm.worktree, ()))
                    if self.config.copy_in_allow else manifest.keys()
                )
                for rel in self.config.verify_only:
                    entry = manifest.get(rel)
                    if rel not in tracked or entry is None or entry.kind != "file":
                        raise SpawnRefused(
                            "protected_unrestorable", f"verify_only needs a tracked file: {rel}"
                        )
                    # Retain its digest and copy-out protection in the baseline.
                    (stage / rel).unlink()
            gate = self._gate(vm, network=False, canary=False)
            self._check_cancelled()
            try:
                self._start_helper(vm, helper)
                self._checked(
                    ["exec", "-u", "0", helper, "find", "/workspace", "-mindepth", "1", "-delete"],
                    "copy_in_failed",
                )
                self._checked(
                    ["exec", "-i", "-u", "0", helper, "tar", "-xf", "-",
                     "--no-same-owner", "--no-same-permissions", "-C", "/workspace"],
                    "copy_in_failed",
                    data=_tar_dir(stage),
                )
                self._checked(
                    ["exec", "-u", "0", helper, "chown", "-h", "-R",
                     self.config.user, "/workspace"],
                    "copy_in_failed",
                )
            finally:
                self._remove_container(helper)
            vm.baseline = manifest
        except SpawnRefused as exc:
            self._trace(
                "copy_in", vm.slot, outcome="refused", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=vm.slot_token,
            )
            raise
        except IsolationError as exc:
            self._trace(
                "copy_in", vm.slot, outcome="error", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=vm.slot_token,
            )
            raise
        except Exception as exc:
            self._trace(
                "copy_in", vm.slot, outcome="error", reason="copy_in_failed",
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=str(exc),
                secret=vm.slot_token,
            )
            raise
        finally:
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)
        self._trace(
            "copy_in", vm.slot, outcome="ok", network=vm.network, volume=vm.volume,
            image=vm.image_tag, image_digest=gate.image_digest,
            elapsed=time.monotonic() - started, secret=vm.slot_token,
        )
        return manifest

    def copy_out(
        self, vm: VmSlot, *, allowed_write_paths: Sequence[str],
        allow_agent_files: bool = False,
        protected: Sequence[str] = (),
    ) -> staging.CopyOutReport:
        protected = (*protected, *self.config.verify_only)
        started = time.monotonic()
        self._check_cancelled()

        def refuse(exc: IsolationError) -> None:
            self._trace(
                "copy_out", vm.slot, outcome="refused", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=vm.slot_token,
            )
            raise exc

        if self.worktrees is not None and vm.worktree not in self.worktrees:
            refuse(IsolationError(
                "worktree_not_registered",
                f"{vm.worktree} is not a registered package worktree",
            ))
        if vm.baseline is None:
            refuse(IsolationError("no_baseline", "copy_out needs a completed copy_in"))
        if (vm.worktree / ".git").is_dir():
            refuse(IsolationError(
                "worktree_is_main_checkout",
                f"{vm.worktree} became a main checkout after create",
            ))
        stage_root: Path | None = None
        helper = _xfer_name(vm.slot)
        try:
            stage_root = self._temp_dir()
            stage = stage_root / "stage"
            archive = stage_root / "copy-out.tar"
            gate = self._gate(vm, network=False, canary=False)
            try:
                self._start_helper(vm, helper)
                code, err = self._run_cli_to_file(
                    ["exec", "-u", "0", helper, "tar", "-cf", "-", "-C", "/workspace", "."],
                    archive,
                    cap=self.config.copy_out_max_bytes,
                )
                if code != 0:
                    raise IsolationError(
                        "copy_out_failed", _decode(err).strip() or f"exit {code}"
                    )
                refused, unchanged = _extract_host_tar(
                    archive,
                    stage,
                    max_member_bytes=staging.DEFAULT_MAX_FILE_BYTES,
                    max_total_bytes=self.config.copy_out_max_bytes,
                    baseline=vm.baseline,
                )
            finally:
                self._remove_container(helper)
            if protected:
                # A protected baseline path is refused when the volume no
                # longer holds the host's file: a worker edit, delete or
                # rename must never reach the host. An unchanged path needs no
                # refusal, so a run that restored it reports nothing (r3 item 1).
                for rel, entry in vm.baseline.entries.items():
                    if not any(
                        staging._glob_match_folded(rel, pattern) for pattern in protected
                    ):
                        continue
                    if rel in unchanged:
                        continue
                    if _staged_matches_baseline(stage / rel, entry):
                        continue
                    refused.setdefault(rel, "path is protected by the loop")
                # A protected path the worker added is dropped, never returned.
                for entry in sorted(stage.rglob("*")):
                    if entry.is_dir() and not entry.is_symlink():
                        continue
                    rel = entry.relative_to(stage).as_posix()
                    if rel in vm.baseline.entries:
                        continue
                    if any(
                        staging._glob_match_folded(rel, pattern) for pattern in protected
                    ):
                        refused.setdefault(rel, "path is protected by the loop")
            self._check_cancelled()
            apply_baseline = vm.baseline
            if unchanged:
                apply_baseline = staging.Manifest({
                    rel: entry for rel, entry in vm.baseline.entries.items()
                    if rel not in unchanged
                })
            report = staging.copy_out(
                stage,
                vm.worktree,
                apply_baseline,
                allowed_write_paths=allowed_write_paths,
                allow_agent_files=allow_agent_files,
                refused=refused,
            )
        except SpawnRefused as exc:
            self._trace(
                "copy_out", vm.slot, outcome="refused", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=vm.slot_token,
            )
            raise
        except IsolationError as exc:
            self._trace(
                "copy_out", vm.slot, outcome="error", reason=exc.reason,
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=exc.detail,
                secret=vm.slot_token,
            )
            raise
        except Exception as exc:
            self._trace(
                "copy_out", vm.slot, outcome="error", reason="copy_out_failed",
                network=vm.network, volume=vm.volume, image=vm.image_tag,
                elapsed=time.monotonic() - started, detail=str(exc),
                secret=vm.slot_token,
            )
            raise
        finally:
            if stage_root is not None:
                shutil.rmtree(stage_root, ignore_errors=True)
        self._trace(
            "copy_out", vm.slot, outcome="ok", network=vm.network, volume=vm.volume,
            image=vm.image_tag, image_digest=gate.image_digest,
            elapsed=time.monotonic() - started, secret=vm.slot_token,
        )
        return report

    def workspace_changed_files(self, vm: VmSlot) -> int | None:
        """Count files changed in the slot volume since copy_in; None if unknown."""
        if vm.baseline is None:
            return None
        helper = _xfer_name(vm.slot)
        stage_root: Path | None = None
        try:
            stage_root = self._temp_dir()
            archive = stage_root / "snapshot.tar"
            self._gate(vm, network=False, canary=False)
            self._check_cancelled()
            try:
                self._start_helper(vm, helper)
                code, err = self._run_cli_to_file(
                    ["exec", "-u", "0", helper, "tar", "-cf", "-", "-C", "/workspace", "."],
                    archive,
                    cap=self.config.copy_out_max_bytes,
                )
                if code != 0:
                    raise IsolationError(
                        "copy_out_failed", _decode(err).strip() or f"exit {code}"
                    )
            finally:
                self._remove_container(helper)
            return _changed_workspace_files(
                vm.baseline, _archive_workspace_state(archive), self.config.verify_only
            )
        except IsolationError as exc:
            if exc.reason == "cancelled":
                raise
            return None
        finally:
            if stage_root is not None:
                shutil.rmtree(stage_root, ignore_errors=True)

    # --- verification against the host's locked files (P3 r2) -------------

    def restore_protected(
        self, vm: VmSlot, protected: Sequence[str]
    ) -> None:
        """Put the host worktree's protected files back inside the volume only.

        A worker may rewrite, delete, rename or add a protected file inside the
        volume. Verification must still read the locked files as they are on the
        host, but the worker's other files (including symlinks and files over
        the staging cap) must survive untouched for verification and copy_out.
        So this removes the protected paths in place, plus any non-directory
        ancestor that would divert the extraction, then extracts a tar of the
        host's protected files. It never rebuilds the volume from a filtered
        copy (REVIEW-P3-claude-r2 BLOCKING 1).

        A baseline protected path that the host deleted since copy_in is
        skipped unless the owner requires it via verify_only. One that still
        exists but cannot be copied safely (a symlink, a directory, a path
        outside the worktree) fails closed with
        ``protected_unrestorable``: verification must not silently run with
        fewer locked tests.
        """
        protected = (*protected, *self.config.verify_only)
        if not protected:
            return
        self._check_cancelled()
        stage_root = self._temp_dir()
        helper = _xfer_name(vm.slot)
        try:
            stage = stage_root / "protected"
            stage.mkdir()
            self._stage_protected(
                vm.worktree, stage, vm.baseline, protected, self.config.verify_only
            )
            for rel in self.config.verify_only:
                if vm.baseline is None or not _staged_matches_baseline(
                    stage / rel, vm.baseline.get(rel)
                ):
                    raise IsolationError(
                        "protected_unrestorable", f"missing or changed verify_only file: {rel}"
                    )
            archive = stage_root / "volume.tar"
            self._gate(vm, network=False, canary=False)
            self._check_cancelled()
            try:
                self._start_helper(vm, helper)
                code, err = self._run_cli_to_file(
                    ["exec", "-u", "0", helper, "tar", "-cf", "-", "-C", "/workspace", "."],
                    archive,
                    cap=self.config.copy_out_max_bytes,
                )
                if code != 0:
                    raise IsolationError(
                        "copy_out_failed", _decode(err).strip() or f"exit {code}"
                    )
                staged_rels = [
                    entry.relative_to(stage).as_posix()
                    for entry in stage.rglob("*")
                    if not entry.is_dir()
                ]
                removals = self._protected_volume_paths(
                    archive, vm.baseline, protected, staged_rels
                )
                self._check_cancelled()
                if removals:
                    self._checked(
                        ["exec", "-u", "0", helper, "rm", "-rf", "--", *removals],
                        "copy_in_failed",
                    )
                if any(stage.iterdir()):
                    self._checked(
                        ["exec", "-i", "-u", "0", helper, "tar", "-xf", "-",
                     "--no-same-owner", "--no-same-permissions", "-C", "/workspace"],
                        "copy_in_failed",
                        data=_tar_dir(stage),
                    )
                self._checked(
                    ["exec", "-u", "0", helper, "chown", "-h", "-R",
                     self.config.user, "/workspace"],
                    "copy_in_failed",
                )
            finally:
                self._remove_container(helper)
        finally:
            shutil.rmtree(stage_root, ignore_errors=True)

    @staticmethod
    def _stage_protected(
        source: Path,
        stage: Path,
        baseline: staging.Manifest | None,
        protected: Sequence[str],
        verify_only: Sequence[str] = (),
    ) -> None:
        """Collect the host's protected regular files, failing closed otherwise."""
        if baseline is None:
            return
        try:
            root = Path(source).resolve()
        except OSError as exc:
            raise IsolationError(
                "protected_unrestorable",
                f"cannot resolve the worktree: {exc}",
            ) from exc
        candidates: set[str] = {
            rel for rel in baseline
            if any(staging._glob_match_folded(rel, pattern) for pattern in protected)
        }
        for rel in sorted(candidates):
            candidate = root / rel
            if candidate.is_symlink():
                raise IsolationError(
                    "protected_unrestorable", f"{rel} is a symlink"
                )
            try:
                resolved = candidate.resolve()
            except OSError as exc:
                raise IsolationError(
                    "protected_unrestorable", f"cannot resolve {rel}: {exc}"
                ) from exc
            if rel in verify_only and resolved != candidate:
                raise IsolationError(
                    "protected_unrestorable", f"{rel} has a symlinked parent"
                )
            if resolved != root and root not in resolved.parents:
                raise IsolationError(
                    "protected_unrestorable",
                    f"{rel} resolves outside the worktree",
                )
            if not resolved.exists():
                continue  # the host deleted it since copy_in: nothing to restore
            if not resolved.is_file():
                raise IsolationError(
                    "protected_unrestorable", f"{rel} is not a regular file"
                )
            target = stage / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(resolved, target)
            except OSError as exc:
                raise IsolationError(
                    "protected_unrestorable", f"cannot copy {rel}: {exc}"
                ) from exc

    @staticmethod
    def _protected_volume_paths(
        archive_path: Path,
        baseline: staging.Manifest | None,
        protected: Sequence[str],
        extra_paths: Sequence[str] = (),
    ) -> list[str]:
        """The in-volume paths to remove before restoring the protected files.

        A path matching a protected pattern is removed in place, as before.
        So is any ancestor of a protected baseline file that is not a real
        directory in the volume: if the worker replaced it with a symlink or a
        file, extracting the host tar would write through the link or crash
        (REVIEW-P3-claude-r3 NOTE 1). An ancestor that is absent from the
        archive is fine; extraction creates it as a real directory.
        """
        ancestors: set[str] = set()
        baseline_rels = (
            [rel for rel in baseline
             if any(staging._glob_match_folded(rel, pattern) for pattern in protected)]
            if baseline is not None else []
        )
        for rel in [*baseline_rels, *extra_paths]:
            _, parts = _split_member_name(rel)
            for index in range(1, len(parts)):
                ancestors.add("/".join(parts[:index]))
        paths: set[str] = set()
        with tarfile.open(archive_path, mode="r:*") as archive:
            for member in archive:
                normalised, parts = _split_member_name(member.name)
                if not parts or (parts == ("lost+found",) and member.isdir()):
                    continue  # never remove the exact volume-root lost+found
                if any(
                    staging._glob_match_folded(normalised, pattern) for pattern in protected
                ) or (normalised in ancestors and not member.isdir()):
                    paths.add("/workspace/" + normalised)
        return sorted(paths)

    def bridge_proxy(
        self,
        vm: VmSlot,
        routes: Sequence[Route],
        *,
        max_request_bytes: int,
        max_response_bytes: int,
        max_requests: int,
        max_tokens: int,
        **extra: Any,
    ) -> BridgeProxy:
        self.ensure_gateway(vm)
        route_list = list(routes)
        options = dict(extra)
        options["bearer_auth"] = True
        if "default_route" not in options:
            options["default_route"] = (
                route_list[0].name if len(route_list) == 1 else None
            )
        return BridgeProxy(
            route_list,
            bind_host=vm.gateway,
            bind_port=vm.proxy_port,
            slot_token=vm.slot_token,
            allowed_sources=[vm.subnet],
            max_request_bytes=max_request_bytes,
            max_response_bytes=max_response_bytes,
            max_requests=max_requests,
            max_tokens=max_tokens,
            **options,
        )
