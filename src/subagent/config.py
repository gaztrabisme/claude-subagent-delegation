"""Server settings, read from TOML config files at startup.

Three files are layered, each overriding the one before, tables merged key by
key: `$XDG_CONFIG_HOME/subagent/config.toml` (default
`~/.config/subagent/config.toml`), `<project_root>/.subagent/config.toml`, and
whatever `$SUBAGENT_CONFIG` names.

Configuration is the file. The only environment variables this server reads
are `SUBAGENT_CONFIG`, the `api_key_env` names the providers declare, and the
two plumbing variables it sets on its own children
(`SUBAGENT_APPROVAL_SOCKET`, `SUBAGENT_HOOK_TIMEOUT`). There are no built-in
providers: a config with no `[providers]` table can run nothing.
"""

from __future__ import annotations

import errno
import itertools
import json
import logging
import math
import os
import pwd
import re
import shlex
import stat
import sys
import tempfile
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import adapter
from .amounts import read_amount
from .providers.base import (
    DRIVER_CLAUDE,
    DRIVER_DSH,
    DRIVER_GROK,
    DRIVERS,
    HealthSpec,
    PricingSpec,
    ProbeSpec,
    ProviderConfig,
    derive_vendor,
)

log = logging.getLogger("sam")

_CHILD_EGRESS_ENV: ContextVar[dict[str, str] | None] = ContextVar(
    "subagent_child_egress_env", default=None
)
_EGRESS_ENV_NAMES = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"})


@contextmanager
def child_egress_environment(values: Mapping[str, str]) -> Iterator[None]:
    """Apply this agent's proxy variables while a provider builds its child env."""
    if any(name not in _EGRESS_ENV_NAMES or not isinstance(value, str)
           for name, value in values.items()):
        raise ValueError("child egress environment contains an unsupported value")
    token = _CHILD_EGRESS_ENV.set(dict(values))
    try:
        yield
    finally:
        _CHILD_EGRESS_ENV.reset(token)

APPROVAL_HOOK = Path(__file__).parent / "guard" / "approval_hook.py"

CONFIG_ENV = "SUBAGENT_CONFIG"
CONFIG_NAME = "config.toml"
PROJECT_DIR = ".subagent"
UNIX_SOCKET_PATH_MAX = 104
SHORT_SOCKET_ROOT = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".subagent" / "run"
_APPROVAL_SOCKET_IDS = itertools.count()

# Names the child must never inherit from this server, whatever the providers
# declare: the parent's own Claude credentials and endpoint.
FIXED_LEAKED_KEYS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CONFIG_DIR",
)


class ConfigError(RuntimeError):
    """A config file this server cannot run with. The message says why."""


def prepare_private_directory(path: str | Path) -> Path:
    """Create or validate a directory owned by this user with mode 0700."""
    directory = Path(path)
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
    except OSError as exc:
        raise ConfigError(f"cannot prepare private directory {directory}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ConfigError(f"private directory {directory} must be a real directory")
    if info.st_uid != getattr(os, "getuid", lambda: info.st_uid)():
        raise ConfigError(f"private directory {directory} is not owned by this user")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise ConfigError(f"private directory {directory} is group- or world-writable")
    if stat.S_IMODE(info.st_mode) != 0o700:
        try:
            directory.chmod(0o700)
            info = directory.lstat()
        except OSError as exc:
            raise ConfigError(f"cannot secure private directory {directory}: {exc}") from exc
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != getattr(os, "getuid", lambda: info.st_uid)()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ConfigError(f"private directory {directory} could not be secured")
    return directory


def _unsafe_short_socket_path(path: Path) -> bool:
    """Whether a short-path fallback is in any system temporary directory."""
    forbidden_roots = (
        Path(tempfile.gettempdir()), Path("/tmp"), Path("/private/tmp"),
        Path("/var/folders"), Path("/private/var/folders"),
    )
    for root in forbidden_roots:
        for candidate in (path, path.resolve()):
            if candidate.is_relative_to(root) or candidate.is_relative_to(root.resolve()):
                return True
    return False


def _under_temporary_root(path: Path) -> bool:
    """Resolve aliases before deciding whether the preferred socket is temporary."""
    candidate = Path(path).expanduser()
    resolved = candidate.resolve()
    roots = (
        Path(tempfile.gettempdir()), Path("/tmp"), Path("/private/tmp"),
        Path("/var/folders"), Path("/private/var/folders"),
    )
    for root in roots:
        for canonical in (root, root.resolve()):
            if candidate.is_relative_to(canonical) or resolved.is_relative_to(canonical):
                return True
    return False


def _approval_socket_path(preferred: str | Path) -> str:
    """Use a preferred socket path or a private, short home-based fallback."""
    path = Path(preferred)
    if (len(os.fsencode(path)) >= UNIX_SOCKET_PATH_MAX
            or _under_temporary_root(path.parent)):
        uid = os.getuid()
        private_dir = SHORT_SOCKET_ROOT / f"subagent-{uid}"
        path = private_dir / f"a-{os.getpid()}-{next(_APPROVAL_SOCKET_IDS)}.sock"
        if len(os.fsencode(path)) >= UNIX_SOCKET_PATH_MAX:
            # The fallback root can itself sit in a long path (an operator
            # override, a checkout). Then use a compact directory and a short
            # random basename that still avoids stale/live collisions.
            private_dir = SHORT_SOCKET_ROOT / f"u{uid:x}"
            path = private_dir / os.urandom(7).hex()
        if len(os.fsencode(path)) >= UNIX_SOCKET_PATH_MAX:
            raise ConfigError("short approval socket path still exceeds the Unix socket limit")
        if _unsafe_short_socket_path(path):
            raise ConfigError(
                "short approval socket fallback must not be under a temporary directory"
            )
        prepare_private_directory(private_dir)
        return str(path)
    prepare_private_directory(path.parent)
    return str(path)


def _configured_approval_socket_path(preferred: str | Path) -> str:
    """Keep a configured socket pathname verbatim while securing its parent."""
    path = Path(preferred)
    prepare_private_directory(path.parent)
    return str(path)


def _default_approval_socket(session_root: Path) -> str:
    """Place the socket in a private directory inside the configured session root."""
    preferred = Path(session_root) / "s" / f"a{os.getpid():x}.sock"
    return _approval_socket_path(preferred)


def configure_logging(level: str) -> None:
    """Attach a stderr handler. Safe to call more than once."""
    log.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("sam %(levelname)s %(name)s: %(message)s"))
    log.addHandler(handler)
    log.setLevel(getattr(logging, level.upper(), logging.INFO))
    log.propagate = False


# --- reading and merging -------------------------------------------------------


def _merge(base: dict[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    """`over` on top of `base`, tables merged key by key (loop.common)."""
    out = dict(base)
    for key, value in over.items():
        current = out.get(key)
        if isinstance(value, Mapping) and isinstance(current, Mapping):
            out[key] = _merge(dict(current), value)
        else:
            out[key] = value
    return out


# SV-95: a project layer (`<root>/.subagent/config.toml`) lies in a workspace a
# worker can write, so it may set only these keys, by dotted path. Every other
# key, including any key this server does not know yet, is owner-only: it runs a
# command, picks a binary, endpoint, environment, path, sandbox or guard
# behaviour, budget, credential or the test lock. An owner-only key in a project
# layer is refused, never ignored.
PROJECT_SAFE_KEYS = frozenset({
    "core.transcript_limit",
    "core.summary_tokens",
    "core.chars_per_token",
    "loop.test_output_cap",
    "loop.parallel_tool_calls",
    "loop.no_narration",
})
_PROJECT_SAFE_TABLES = frozenset(
    ".".join(key.split(".")[:n]) for key in PROJECT_SAFE_KEYS
    for n in range(1, key.count(".") + 1)
)


def is_project_layer(path: str | Path) -> bool:
    """Whether `path` is a project layer: named `.subagent/config.toml` in any case,
    by its own spelling or by its real path, whichever layer named it."""
    raw = Path(path).expanduser()
    candidates = [raw]
    with suppress(OSError, RuntimeError):
        candidates.append(raw.resolve())
    return any(
        c.name.casefold() == CONFIG_NAME and c.parent.name.casefold() == PROJECT_DIR
        for c in candidates
    )


def _key_paths(data: Mapping[str, Any], prefix: tuple[str, ...] = ()) -> Iterator[str]:
    """Every key a TOML document sets, as a dotted path; an empty table is one too."""
    for key, value in data.items():
        parts = (*prefix, str(key))
        if isinstance(value, Mapping) and value:
            yield from _key_paths(value, parts)
        else:
            yield ".".join(parts)


def check_project_layer(data: Mapping[str, Any], path: str | Path) -> None:
    """Raise ConfigError naming the first owner-only key a project layer sets."""
    for dotted in _key_paths(data):
        if dotted in PROJECT_SAFE_KEYS or dotted in _PROJECT_SAFE_TABLES:
            continue
        raise ConfigError(
            f"{path}: {dotted} is owner-only and cannot be set in a project config "
            f"({PROJECT_DIR}/{CONFIG_NAME}); a worker can write that file. Move it to "
            f"the user config or the file ${CONFIG_ENV} names, outside every workspace"
        )


def kernel_path(path: str | Path) -> Path:
    """The path the kernel, and so Seatbelt, sees: symlinks, `/tmp`, firmlinks
    (`/System/Volumes/Data/...`) and letter case resolved. For a path that does not
    exist yet, its nearest existing ancestor is resolved and the rest appended."""
    # Python 3.13+ no longer raises on a symlink loop in a non-strict resolve(), so probe
    # strictly first: ELOOP (3.13+) or RuntimeError (3.11/3.12) is a loop on any version.
    expanded = Path(path).expanduser()
    try:
        expanded.resolve(strict=True)
    except RuntimeError as exc:
        raise ValueError(f"{path}: cannot be resolved ({exc}); remove the symlink loop") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            msg = f"{path}: cannot be resolved ({exc}); remove the symlink loop"
            raise ValueError(msg) from exc
    try:
        p = expanded.resolve()
    except (OSError, RuntimeError) as exc:  # a symlink loop, or an unreadable parent
        raise ValueError(f"{path}: cannot be resolved ({exc}); remove the symlink loop") from exc
    rest: list[str] = []
    while True:
        try:
            os.lstat(p)  # existence only: never open the path itself (SV-95 privacy)
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ENOTDIR):
                # Unreadable (EACCES, ...): climbing would keep this spelling's case.
                raise ValueError(
                    f"{path}: cannot be resolved ({exc}); fix its permissions"
                ) from exc
            if p.parent == p:
                return Path(path).expanduser().resolve()
            rest.append(p.name)
            p = p.parent
            continue
        return Path(_kernel_existing(p), *reversed(rest))


def _kernel_existing(p: Path) -> str:
    """Kernel spelling of an existing, symlink-free path. On macOS the PARENT is
    opened for F_GETPATH (firmlinks, case of the directories above) and the last
    name is matched against the parent's listing for its on-disk case, so `p`
    itself is never opened: it may be a privacy-watched state directory (SV-95)."""
    if sys.platform != "darwin":
        return os.path.realpath(p)
    import fcntl
    import unicodedata

    def getpath(target: Path) -> str:
        fd = os.open(target, os.O_RDONLY | os.O_NONBLOCK)
        try:
            return fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024).rstrip(b"\0").decode()
        finally:
            os.close(fd)

    parent = p.parent
    if parent != p:
        try:
            names = os.listdir(parent)
            fold = lambda n: unicodedata.normalize("NFC", n).casefold()  # noqa: E731
            hits = [n for n in names if n == p.name] or [
                n for n in names if fold(n) == fold(p.name)]
            if len(hits) == 1:
                return str(Path(getpath(parent), hits[0]))
        except OSError:
            pass
    # Root, an unreadable parent, or an ambiguous name: resolve through p itself.
    try:
        return getpath(p)
    except OSError as exc:
        raise ValueError(f"{p}: cannot be resolved ({exc}); fix its permissions") from exc


def _inside(path: Path, root: Path) -> bool:
    a, b = str(path).casefold(), str(root).casefold().rstrip("/")
    return a == b or a.startswith(b + "/")


def owner_layers_inside(workspace: str | Path, write_roots: Sequence[str | Path] = ()) -> list[str]:
    """Every owner config layer path inside `workspace` or another write root, by
    spelling or kernel path, whether or not the file exists yet (a worker could
    create it). Both spellings are returned so the profile denies the one the
    kernel sees (SV-95)."""
    roots = [kernel_path(r) for r in (workspace, *write_roots)]
    roots += [Path(r).expanduser().absolute() for r in (workspace, *write_roots)]
    found: list[str] = []
    for layer in config_paths():
        if is_project_layer(layer):
            continue
        spelling = Path(layer).expanduser().absolute()
        real = kernel_path(spelling)
        if any(_inside(c, r) for c in (spelling, real) for r in roots):
            found.extend(s for s in (str(spelling), str(real)) if s not in found)
    return found


def path_inside_roots(path: str | Path, roots: Sequence[str | Path]) -> bool:
    """Whether *path* lies inside any root by spelling or kernel path (fail closed)."""
    if not roots:
        return False
    try:
        candidates = (Path(path).expanduser().absolute(), kernel_path(path))
    except (OSError, ValueError):
        return True
    checked: list[Path] = []
    for root in roots:
        spelling = Path(root).expanduser().absolute()
        try:
            checked.extend((spelling, kernel_path(root)))
        except (OSError, ValueError):
            checked.append(spelling)
    return any(_inside(candidate, root) for candidate in candidates for root in checked)


def check_single_link(paths: Sequence[str | Path]) -> None:
    """Refuse a config layer with another hard link: a path deny cannot cover a name
    the worker made earlier (SV-95)."""
    for path in paths:
        try:
            links = os.stat(path).st_nlink
        except OSError:
            continue
        if links > 1:
            raise ValueError(f"{path} has {links} hard links; remove the others before a run")


MAX_CONFIG_DEPTH = 32


def check_depth(data: Any, path: str | Path) -> None:
    """Refuse a document nested deeper than MAX_CONFIG_DEPTH, walking without recursion:
    a deep table or array would otherwise crash the recursive walkers (SV-95)."""
    stack = [(data, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_CONFIG_DEPTH:
            raise ConfigError(f"{path}: nested deeper than {MAX_CONFIG_DEPTH} levels")
        children = (
            node.values() if isinstance(node, Mapping)
            else node if isinstance(node, list) else ()
        )
        stack.extend((child, depth + 1) for child in children)


def parse_toml(text: str, path: str | Path) -> dict[str, Any]:
    """tomllib.loads that raises only ConfigError, deep nesting included."""
    try:
        return tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError) as exc:
        if isinstance(exc, RecursionError):
            raise ConfigError(f"{path}: nested too deeply to parse") from exc
        raise ConfigError(f"{path}: {exc}") from exc


def _layer(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    check_depth(data, path)
    if is_project_layer(path):
        check_project_layer(data, path)
    return data


MAX_CONFIG_BYTES = 1 << 20


_FIRMLINKS = frozenset({"/tmp", "/var", "/etc"})


def check_owner_layer(path: Path) -> bool:
    """Admit an owner layer by its path (SV-95): no symlink component below HOME (below / for
    a path outside HOME; the /tmp, /var, /etc firmlinks excepted), a parent directory that is
    ours and not group/world-writable. A layer inside the workspace is not refused here: the
    sandbox deny (owner_layers_inside) covers it by every spelling. False means plain
    absence; anything else wrong raises ConfigError."""
    p = Path(path).expanduser()
    p = p if p.is_absolute() else Path.cwd() / p
    if ".." in p.parts:
        raise ConfigError(f"{path}: refused: a '..' component hides which link is followed")
    home = Path.home()
    base = home if p.is_relative_to(home) else Path("/")
    cur = base
    for part in p.relative_to(base).parts:
        cur = cur / part
        try:
            linked = stat.S_ISLNK(os.lstat(cur).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError as exc:
            raise ConfigError(f"{path}: refused: {cur} cannot be inspected: {exc}") from exc
        if linked and not (
            str(cur) in _FIRMLINKS
            and os.path.realpath(cur) == "/private" + str(cur)
        ):
            raise ConfigError(f"{path}: refused: {cur} is a symlink")
    parent = os.stat(p.parent)
    if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        raise ConfigError(f"{path}: refused: its directory is not ours or is group/world-writable")
    return True


def _read(path: Path) -> dict[str, Any]:
    owner = not is_project_layer(path)
    if owner and not check_owner_layer(path):
        return {}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | (os.O_NOFOLLOW if owner else 0))
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError as exc:
        raise ConfigError(f"{path}: cannot be read: {exc}") from exc
    try:
        # fdopen refuses a directory with IsADirectoryError, so check the type first.
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ConfigError(f"{path}: not a regular file")
        if owner and (info.st_uid != os.getuid() or info.st_mode & 0o022):
            raise ConfigError(f"{path}: refused: not ours or group/world-writable")
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        raw = fh.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError(f"{path}: larger than {MAX_CONFIG_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except ValueError as exc:
        # A layer that exists but cannot be decoded must not read as absent.
        raise ConfigError(f"{path}: not valid UTF-8: {exc}") from exc
    return _layer(path, parse_toml(text, path))


def config_paths(project_root: Path | None = None, extra: Path | None = None) -> list[Path]:
    """The config files that are layered, in order, whether or not they exist."""
    home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(home).expanduser() if home else Path.home() / ".config"
    paths = [base / "subagent" / CONFIG_NAME]
    if project_root is not None:
        paths.append(Path(project_root).expanduser() / PROJECT_DIR / CONFIG_NAME)
    named = os.environ.get(CONFIG_ENV)
    if named and named.strip():
        paths.append(Path(named.strip()).expanduser())
    if extra is not None:
        paths.append(Path(extra))
    return paths


def read_config(project_root: Path | None = None, extra: Path | None = None) -> dict[str, Any]:
    """The merged config table from every layer that exists."""
    data: dict[str, Any] = {}
    for path in config_paths(project_root, extra):
        # No exists() gate: it reads a loop or an unreadable ancestor as absent.
        data = _merge(data, _read(path))
    return data


# --- typed getters -------------------------------------------------------------


def _table(data: Mapping[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"[{name}] must be a table, got {type(value).__name__}")
    return dict(value)


def _str(table: Mapping[str, Any], key: str, default: str | None) -> str | None:
    raw = table.get(key, default)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ConfigError(f"{key} must be a string, got {raw!r}")
    return raw


def _bool(table: Mapping[str, Any], key: str, default: bool) -> bool:
    raw = table.get(key, default)
    if not isinstance(raw, bool):
        raise ConfigError(f"{key} must be true or false, got {raw!r}")
    return raw


def _num(table: Mapping[str, Any], key: str, default: float | None,
         *, positive: bool = True) -> float | None:
    raw = table.get(key, default)
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigError(f"{key} must be a number, got {raw!r}")
    try:
        finite = math.isfinite(raw) and math.isfinite(float(raw))
    except OverflowError:
        finite = False
    if not finite:
        raise ConfigError(f"{key} must be a finite number, got {raw!r}")
    if positive and raw <= 0:
        raise ConfigError(f"{key} must be positive, got {raw!r}")
    if not positive and raw < 0:
        raise ConfigError(f"{key} must be 0 or more, got {raw!r}")
    return float(raw)


def _int(table: Mapping[str, Any], key: str, default: int | None,
         *, positive: bool = True) -> int | None:
    value = _num(table, key, default, positive=positive)
    return None if value is None else int(value)


def _positive_int_knob(
    table: Mapping[str, Any], key: str, where: str, default: int | None = None
) -> int | None:
    """Read an optional positive integer knob without truncating floats."""
    value = table.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"{where} must be a positive integer")
    return value


def _knob_bool(table: Mapping[str, Any], key: str) -> bool:
    value = table.get(key, False)
    if not isinstance(value, bool):
        raise ConfigError(f"[loop].{key} must be a boolean")
    return value


def _strings(table: Mapping[str, Any], key: str) -> tuple[str, ...]:
    """A key given either as one string or as a list of strings."""
    raw = table.get(key)
    if raw is None:
        return ()
    if isinstance(raw, str):
        return (raw,) if raw.strip() else ()
    if isinstance(raw, list) and all(isinstance(v, str) for v in raw):
        return tuple(v for v in raw if v.strip())
    raise ConfigError(f"{key} must be a string or a list of strings, got {raw!r}")


def _path(raw: str | None, default: Path) -> Path:
    return (Path(raw).expanduser() if raw else default).resolve()


# --- providers -----------------------------------------------------------------


def _health(table: Mapping[str, Any]) -> HealthSpec:
    spec = _table(table, "health")
    kind = _str(spec, "kind", "none") or "none"
    start = _str(spec, "start_command", None)
    seconds = _num(spec, "cold_load_seconds", 0.0, positive=False) or 0.0
    if start is not None:
        if (kind != "llamacpp" or not _bool(table, "local", False)
                or not table.get("base_url") or not seconds):
            raise ConfigError("health.start_command requires local llama.cpp, a fixed "
                              "base_url and positive cold_load_seconds")
        if not Path(start).expanduser().is_absolute() or "\0" in start:
            raise ConfigError("health.start_command must name one absolute executable")
        start = str(Path(start).expanduser())
    return HealthSpec(
        kind=kind,
        url=_str(spec, "url", None),
        candidates=_strings(spec, "candidates"),
        resolve_cmd=_strings(spec, "resolve_cmd"),
        warm=_bool(spec, "warm", False),
        warm_path=_str(spec, "warm_path", "/v1/models") or "/v1/models",
        cold_load_seconds=seconds,
        start_command=start,
        require_model=_bool(spec, "require_model", False),
    )


def _probe(table: Mapping[str, Any]) -> ProbeSpec:
    spec = _table(table, "probe")
    admit = _table(spec, "admit")
    return ProbeSpec(
        gpu_cmd=_strings(spec, "gpu_cmd"),
        metrics_url=_str(spec, "metrics_url", None),
        slots_url=_str(spec, "slots_url", None),
        host_cmd=_strings(spec, "host_cmd"),
        host_parser=_str(spec, "host_parser", None),
        admit=admit,
    )


_EXPLICIT_UNKNOWN = frozenset({"null", "unknown", ""})


def _amount(value: Any, where: str, warnings: list[str]) -> float | None:
    """A price or cap read through `read_amount`. An explicit unknown ("null",
    "unknown", "") is None without a warning; any other rejected value is None
    with a warning naming `where` and the value's repr. Never raises."""
    amount = read_amount(value)
    if amount is None and value is not None and not (
        isinstance(value, str) and value.strip().lower() in _EXPLICIT_UNKNOWN
    ):
        warnings.append(f"{where} = {value!r} is not a valid amount; treated as unknown")
    return amount


def _price_values(values: Mapping[str, Any], where: str, warnings: list[str]) -> dict[str, Any]:
    """Every scalar price under a pricing table read through `read_amount`, nested
    tables included. Lists (such as offpeak_hours_utc) pass through unchanged."""
    out: dict[str, Any] = {}
    for key, value in values.items():
        if isinstance(value, Mapping):
            out[key] = _price_values(value, f"{where}.{key}", warnings)
        elif isinstance(value, (list, tuple)):
            out[key] = value
        else:
            out[key] = _amount(value, f"{where}.{key}", warnings)
    return out


def _pricing(table: Mapping[str, Any], name: str = "?",
             warnings: list[str] | None = None) -> PricingSpec:
    sink = warnings if warnings is not None else []
    spec = _table(table, "pricing")
    kind = _str(spec, "kind", "none") or "none"
    values = _price_values(
        {k: v for k, v in spec.items() if k != "kind"}, f"provider {name}: pricing", sink
    )
    return PricingSpec(kind=kind, values=values)


_PROVIDER_KEYS = frozenset({
    "driver", "vendor", "base_url", "model", "effort", "api_key_env", "api_key", "local",
    "send_sampling", "max_agents", "compact_window", "max_steps", "run_timeout",
    "idle_timeout", "no_progress_steps", "no_progress_seconds",
    "slot_release_grace_seconds", "adapter", "binary", "experimental", "health",
    "probe", "pricing", "thinking", "deny_read", "network_allow", "monthly_usd_cap",
    "isolation", "verify_image", "worker_image", "roles", "family", "profile",
})
_ROLE_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")


def _driver_needs_key(driver: str) -> bool:
    """Whether the driver fails a run without an API key (runs.py's late check).

    Asked through `providers.for_driver`, which imports the driver module on
    first use: at load() time this package is already importable, and a driver
    name `_provider` has not validated cannot happen here.
    """
    from .providers import for_driver

    return bool(for_driver(driver).needs_api_key)


def _provider(name: str, table: Mapping[str, Any], core: Mapping[str, Any],
              warnings: list[str] | None = None) -> ProviderConfig:
    driver = _str(table, "driver", None)
    if not driver:
        raise ConfigError(f"provider {name!r} has no driver")
    if driver not in DRIVERS:
        raise ConfigError(
            f"provider {name!r} has unknown driver {driver!r}; "
            f"expected one of {', '.join(DRIVERS)}"
        )
    isolation = table.get("isolation")
    if isolation is not None and (
        not isinstance(isolation, str) or isolation not in ("host", "container")
    ):
        raise ConfigError(
            f"provider {name!r} isolation must be 'host' or 'container'"
        )
    if isolation == "container" and driver not in (
        DRIVER_CLAUDE, DRIVER_DSH, "antigravity", "codex"
    ):
        raise ConfigError(
            f"provider {name!r} isolation = 'container' requires driver "
            "'claude', 'antigravity', 'codex' or 'dsh'"
        )
    if isolation == "container" and driver == "antigravity":
        model = table.get("model")
        if not isinstance(model, str) or not model.strip():
            raise ConfigError(
                f"provider {name!r} needs a model: the default agy model is refused "
                "on the free tier"
            )
    if isolation == "container" and driver == DRIVER_DSH:
        model = table.get("model")
        if not isinstance(model, str) or not model.strip():
            raise ConfigError(
                f"provider {name!r} needs a model: a contained dsh lane writes it into "
                "the in-image model patch"
            )
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", model) is None:
            raise ConfigError(
                f"provider {name!r} model must be a plain name ([A-Za-z0-9][A-Za-z0-9._-]*) "
                "in a contained dsh lane"
            )
        if table.get("auth") == "login":
            raise ConfigError(
                f"provider {name!r}: auth = 'login' cannot run in the container lane "
                "(the VM holds no account login); use api_key_env"
            )
    worker_image = table.get("worker_image")
    if worker_image is not None:
        from .vm import _safe_image_ref

        if not _safe_image_ref(worker_image):
            raise ConfigError(
                f"provider {name!r} worker_image must be a tagged local image, "
                "never a digest or id"
            )
    verify_image = table.get("verify_image")
    if verify_image is not None:
        from .vm import _safe_image_ref

        if not _safe_image_ref(verify_image):
            raise ConfigError(
                f"provider {name!r} verify_image must be a tagged local image, "
                "never a digest or id"
            )
    auth = table.get("auth")
    if auth is not None and auth != "login":
        raise ConfigError(f"provider {name!r} auth must be 'login'")
    if auth == "login" and driver not in (DRIVER_CLAUDE, DRIVER_DSH):
        raise ConfigError(
            f"provider {name!r} auth = 'login' requires driver = 'claude' or 'dsh'"
        )
    if auth == "login" and "api_key_env" in table:
        raise ConfigError(f"provider {name!r} auth = 'login' cannot set api_key_env")
    base_url = _str(table, "base_url", None)
    if base_url:
        base_url = base_url.rstrip("/")
    adapter_name = _str(table, "adapter", None)
    if adapter_name and adapter_name.lower() in ("none", "off"):
        adapter_name = None
    if adapter_name and driver == "antigravity":
        adapter_names = [part.strip() for part in adapter_name.split(",")]
        if adapter.STRIP_SAMPLING in adapter_names:
            raise ConfigError(
                f"provider {name!r}: adapter strip_sampling is not supported on the "
                "antigravity driver; its :streamGenerateContent path cannot be adapted"
            )
    thinking = table.get("thinking")
    if thinking is not None and thinking not in ("off", "low"):
        raise ConfigError(f"provider {name!r} thinking must be 'off' or 'low'")
    api_key_envs = _strings(table, "api_key_env")
    api_key_default = None if auth == "login" else _str(table, "api_key", None)
    deny_read = table.get("deny_read", [])
    if not isinstance(deny_read, list) or not all(
        isinstance(path, str) and path.strip() for path in deny_read
    ):
        raise ConfigError(f"provider {name!r} deny_read must be a list of nonempty paths")
    network_allow = table.get("network_allow", [])
    if not isinstance(network_allow, list) or not all(
        isinstance(host, str) and host.strip() for host in network_allow
    ):
        raise ConfigError(f"provider {name!r} network_allow must be a list of nonempty hosts")
    monthly_usd_cap = _amount(
        table.get("monthly_usd_cap"), f"provider {name}: monthly_usd_cap",
        warnings if warnings is not None else [],
    )
    roles_value = table.get("roles")
    roles: tuple[str, ...] | None = None
    if roles_value is not None:
        if not isinstance(roles_value, list):
            raise ConfigError(
                f"provider {name!r} roles must be a list of role names, got {roles_value!r}"
            )
        for item in roles_value:
            if not isinstance(item, str) or not _ROLE_NAME_RE.fullmatch(item):
                raise ConfigError(
                    f"provider {name!r} role {item!r} must match "
                    f"{_ROLE_NAME_RE.pattern}"
                )
        roles = tuple(roles_value)
    family_value = table.get("family")
    if family_value is not None and (
        not isinstance(family_value, str) or not _ROLE_NAME_RE.fullmatch(family_value)
    ):
        raise ConfigError(
            f"provider {name!r} family {family_value!r} must match {_ROLE_NAME_RE.pattern}"
        )
    profile_value = table.get("profile")
    if profile_value is not None:
        if not isinstance(profile_value, str) or not profile_value.strip():
            raise ConfigError(f"provider {name!r} profile must be a nonempty path")
        expanded_profile = Path(profile_value).expanduser()
        if not expanded_profile.is_absolute():
            raise ConfigError(
                f"provider {name!r} profile {profile_value!r} must be an absolute path"
            )
        profile_value = str(expanded_profile)
        if warnings is not None and not expanded_profile.exists():
            warnings.append(
                f"provider {name}: profile {profile_value} does not exist"
            )
    extra = {k: v for k, v in table.items() if k not in _PROVIDER_KEYS}
    if roles is not None:
        extra["roles"] = roles
    if family_value is not None:
        extra["family"] = family_value
    if profile_value is not None:
        extra["profile"] = profile_value
    if isolation is not None:
        extra["isolation"] = isolation
    if verify_image is not None:
        extra["verify_image"] = verify_image
    if worker_image is not None:
        extra["worker_image"] = worker_image
    if monthly_usd_cap is not None:
        extra["monthly_usd_cap"] = monthly_usd_cap
    return ProviderConfig(
        name=name,
        driver=driver,
        vendor=_str(table, "vendor", None) or derive_vendor(driver, base_url),
        base_url=base_url,
        model=_str(table, "model", None),
        effort=_str(table, "effort", None),
        api_key_envs=api_key_envs,
        api_key_default=api_key_default,
        local=_bool(table, "local", False),
        send_sampling=_bool(table, "send_sampling", True),
        max_agents=int(_int(
            table, "max_agents", 1 if auth == "login" else core["max_agents"]
        )),
        compact_window=int(_positive_int_knob(
            table, "compact_window", f"[providers.{name}].compact_window",
            core["compact_window"],
        )),
        max_steps=int(_int(table, "max_steps", core["max_steps"])),
        run_timeout=float(_num(table, "run_timeout", core["run_timeout"])),
        idle_timeout=float(_num(table, "idle_timeout", core["idle_timeout"])),
        no_progress_steps=int(
            _int(table, "no_progress_steps", 0, positive=False)
        ),
        no_progress_seconds=float(
            _num(table, "no_progress_seconds", 0.0, positive=False)
        ),
        slot_release_grace_seconds=float(
            _num(table, "slot_release_grace_seconds", 120.0, positive=False)
        ),
        adapter=adapter_name,
        binary=_str(table, "binary", None),
        experimental=_bool(table, "experimental", False),
        health=_health(table),
        probe=_probe(table),
        pricing=_pricing(table, name, warnings),
        thinking=thinking,
        deny_read=tuple(str(Path(path).expanduser()) for path in deny_read),
        network_allow=tuple(network_allow),
        extra=extra,
    )


@dataclass(frozen=True, slots=True)
class LoopTarget:
    """One `[loop]` slot that names a provider/model: a tier, review, or the test writer."""

    provider: str | None = None
    model: str | None = None


@dataclass(frozen=True, slots=True)
class LoopSettings:
    """The parsed `[loop]` table. Defaults mirror the schema in plan-architecture."""

    fallback: str = "none"
    auto: str = "ask"
    test_output_cap: int | None = None
    parallel_tool_calls: bool = False
    no_narration: bool = False
    delegate_test_writer: bool = False
    whole_suite: bool = False
    auto_max_rounds: int = 4
    auto_review: bool = True
    auto_review_cycles: int = 2
    review_tests: bool = True
    count_tests: bool = True
    keep_checkpoints: int = 20
    live_view: Any = None
    test_cmd: str | None = None
    test_globs: tuple[str, ...] = ()
    extra_protected: tuple[str, ...] = ()
    tiers: dict[str, LoopTarget] = field(default_factory=dict)
    review: LoopTarget = field(default_factory=LoopTarget)
    review_hard: LoopTarget = field(default_factory=LoopTarget)
    test_writer: LoopTarget = field(default_factory=LoopTarget)


def _loop_target(table: Mapping[str, Any]) -> LoopTarget:
    return LoopTarget(
        provider=_str(table, "provider", None),
        model=_str(table, "model", None),
    )


def _loop_settings(loop: Mapping[str, Any]) -> LoopSettings:
    tiers = _table(loop, "tiers")
    tier_targets = {
        str(name): _loop_target(table)
        for name, table in tiers.items()
        if isinstance(table, Mapping)
    }
    review = _table(loop, "review")
    auto = loop.get("auto", "ask")
    if auto not in ("ask", "always", "never"):
        raise ConfigError("[loop].auto must be 'ask', 'always' or 'never'")
    return LoopSettings(
        fallback=_str(loop, "fallback", "none") or "none",
        auto=auto,
        test_output_cap=_positive_int_knob(
            loop, "test_output_cap", "[loop].test_output_cap"
        ),
        parallel_tool_calls=_knob_bool(loop, "parallel_tool_calls"),
        no_narration=_knob_bool(loop, "no_narration"),
        delegate_test_writer=_knob_bool(loop, "delegate_test_writer"),
        whole_suite=_knob_bool(loop, "whole_suite"),
        auto_max_rounds=int(_int(loop, "auto_max_rounds", 4)),
        auto_review=_bool(loop, "auto_review", True),
        auto_review_cycles=int(_int(loop, "auto_review_cycles", 2)),
        review_tests=_bool(loop, "review_tests", True),
        count_tests=_bool(loop, "count_tests", True),
        keep_checkpoints=int(_int(loop, "keep_checkpoints", 20, positive=False)),
        live_view=loop.get("live_view"),
        test_cmd=_str(loop, "test_cmd", None),
        test_globs=_strings(loop, "test_globs"),
        extra_protected=_strings(loop, "extra_protected"),
        tiers=tier_targets,
        review=_loop_target(review),
        review_hard=_loop_target(_table(review, "hard")),
        test_writer=_loop_target(_table(loop, "test_writer")),
    )


def _default_vm() -> Any:
    # Imported lazily: vm imports the trace module, which imports this one.
    from .vm import VmConfig

    return VmConfig()


@dataclass(frozen=True, slots=True)
class Settings:
    """Server-wide settings. Per-backend values live on the providers.

    The numeric knobs here (max_agents, max_steps, timeouts, compact_window)
    are the `[core]` defaults each provider resolves its own from, so a
    provider's copy is the one a child actually runs with. max_agents is also
    the cap on live agents across all providers.
    """

    workspace: Path
    session_root: Path
    max_agents: int = 4
    transcript_limit: int = 400
    summary_tokens: int = 2000
    idle_timeout: float = 900.0
    run_timeout: float = 1800.0
    turn_token_budget: int | None = None
    # 8, not 3: a child re-running its tests between edits repeats one call
    # legitimately, and a tighter loop detector would kill it.
    loop_strikes: int = 8
    supervisor: str = "auto"
    supervisor_cmd: str | None = None
    supervisor_timeout: float = 120.0
    approval_socket: str = ""
    # The background run this process serves (`subagent run --run-id`); None: no run.
    run_id: str | None = None
    log_level: str = "info"
    max_steps: int = 40
    verify_timeout: float = 300.0
    chars_per_token: float = 3.5
    run_archive: int = 200
    trace: str | None = None
    # The lane plan whose usage envelopes gate dispatch. None means the
    # pre-dispatch envelope check is off.
    envelope_lane_plan: Path | None = None
    compact_window: int = 1_000_000
    # Explicit non-secret variables for provider subprocesses, primarily test
    # harness controls. Secret-looking names are still rejected below.
    child_env_passthrough: tuple[str, ...] = ()
    # Transient rate limits (HTTP 429/529) are retried with exponential
    # backoff: backoff * 2**attempt, capped at 300s.
    rate_limit_retries: int = 3
    rate_limit_backoff: float = 5.0
    # Antigravity streams cut mid-run (unexpected EOF) are resumed.
    stream_cut_retries: int = 2
    stream_cut_backoff: float = 5.0
    # A fair-use throttle clears in minutes: 60s, then doubled per attempt,
    # capped at 900s. Plan quota is never retried.
    throttle_backoff: float = 60.0
    sample_seconds: float = 10.0
    default_provider: str = ""
    providers: dict[str, ProviderConfig] = field(default_factory=dict)
    fallback_chain: tuple[str, ...] = ()
    routing: dict[str, tuple[str, ...]] = field(default_factory=dict)
    pricing: Mapping[str, Any] = field(default_factory=dict)
    loop: LoopSettings = field(default_factory=LoopSettings)
    vm: Any = field(default_factory=_default_vm)
    instructions: str = ""
    # Provider memory: how long a refusal with no reset time keeps one closed.
    balance_close_hours: float = 6.0
    throttle_close_minutes: float = 15.0
    # How long lane observations remain fresh. Zero disables background probes.
    lane_status_ttl_seconds: float = 1800.0
    # Config problems that are not fatal (a provider with no key in the
    # environment); `doctor` and the server banner print them.
    warnings: tuple[str, ...] = ()

    # --- providers -------------------------------------------------------

    def require_providers(self) -> None:
        """Raise unless at least one provider is configured."""
        if not self.providers:
            raise ConfigError("no providers configured; run `subagent init`")

    def provider(self, name: str | None = None) -> ProviderConfig:
        """The named provider, or the default one. KeyError if there is none."""
        return self.providers[name or self.default_provider]

    def chain(self, primary: str, mode: str | None = "full") -> list[ProviderConfig]:
        """The providers a delegation may run on, in order (router.chain)."""
        from . import router

        names = router.chain(
            primary, mode if mode is not None else "full",
            list(self.fallback_chain), self.providers,
        )
        return [self.providers[n] for n in names if n in self.providers]

    def cold_load_seconds(self, name: str) -> float:
        """Deadline extension for a cold-load run on `name`."""
        cfg = self.providers.get(name)
        return cfg.health.cold_load_seconds if cfg else 0.0

    # --- derived ---------------------------------------------------------

    @property
    def result_cap_chars(self) -> int:
        return max(200, int(self.summary_tokens * self.chars_per_token))

    def agent_home(self, agent_id: str) -> Path:
        path = self.session_root / "agents" / agent_id / "claude-home"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def guard_hook_command(self, agent_id: str, *extra: str) -> str:
        """The PreToolUse guard hook command line for one agent, any driver."""
        key_file = self.session_root / "agents" / agent_id / "approval.key"
        parts = [
            sys.executable, str(APPROVAL_HOOK), "--agent", agent_id,
            "--key-file", str(key_file), *extra,
        ]
        return " ".join(shlex.quote(p) for p in parts)

    @property
    def leaked_keys(self) -> tuple[str, ...]:
        """Key variables this server holds that no child may inherit."""
        from .secrets import KeyNames

        declared = {n for cfg in self.providers.values() for n in cfg.api_key_envs}
        # Short literals ("local" and similar) are placeholders, not secrets.
        literals = sorted({
            str(c.api_key_default) for c in self.providers.values()
            if len(str(getattr(c, "api_key_default", None) or "").strip()) >= 12
        })
        return KeyNames((*sorted(declared), *FIXED_LEAKED_KEYS), literals)

    @property
    def guard_secret_env_names(self) -> tuple[str, ...]:
        """Names a child guard must refuse to print from its environment."""
        names = {name for cfg in self.providers.values() for name in cfg.api_key_envs}
        drivers = {cfg.driver for cfg in self.providers.values()}
        if DRIVER_CLAUDE in drivers:
            names.add("ANTHROPIC_AUTH_TOKEN")
        if DRIVER_GROK in drivers:
            names.add("XAI_API_KEY")
        return tuple(sorted(names))

    def base_child_env(self) -> dict[str, str]:
        """Runtime allowlist plus explicitly configured non-secret child variables.

        `[core].child_env_passthrough` is intended mainly for test harnesses
        that drive fake provider CLIs. Names containing KEY, TOKEN, SECRET or
        PASSWORD are excluded even when explicitly listed.
        """
        allowed = {"PATH", "HOME", "LANG", "TERM", "TMPDIR", *self.child_env_passthrough}
        env = {
            name: value
            for name, value in os.environ.items()
            if value is not None
            and (name in allowed or name.startswith("LC_"))
            and not any(marker in name.upper() for marker in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
        }
        env.update(_CHILD_EGRESS_ENV.get() or {})
        return env

    def hooks_config(
        self, agent_id: str, cfg: ProviderConfig | None = None, model: str | None = None
    ) -> Path:
        """Per-agent Claude Code settings.json with the PreToolUse hook.

        `cfg` defaults to the default provider and `model` to its model. No
        sampling setting (temperature, top_p, top_k) is written here for any
        provider; one with send_sampling False depends on that.
        """
        cfg = cfg or self.provider()
        model = model or cfg.model or ""
        path = self.agent_home(agent_id) / "settings.json"
        if self.supervisor == "off":
            hooks: dict = {}
        else:
            command = self.guard_hook_command(agent_id)
            hooks = {
                "PreToolUse": [
                    {
                        "matcher": "*",
                        "hooks": [
                            {
                                "type": "command",
                                "command": command,
                                "timeout": int(self.supervisor_timeout + 30),
                            }
                        ],
                    }
                ]
            }
        env = {
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
            "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(cfg.compact_window),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "API_TIMEOUT_MS": "3000000",
        }
        if cfg.extra.get("auth") != "login":
            env["ANTHROPIC_BASE_URL"] = adapter.child_base_url(cfg) or ""
        payload = {
            "env": env,
            "hooks": hooks,
            "autoCompactWindow": cfg.compact_window,
        }
        path.write_text(json.dumps(payload, indent=2))
        return path

    def child_env(
        self, agent_id: str, cfg: ProviderConfig | None = None, model: str | None = None
    ) -> dict[str, str]:
        """Environment for one `claude -p` subprocess. Isolated from parent OAuth.

        `cfg` defaults to the default provider and `model` to its model. The
        key is that provider's: its first set api_key_env, else its default.
        """
        cfg = cfg or self.provider()
        model = model or cfg.model or ""
        # Start from the runtime allowlist; provider credentials are added only
        # below after mapping the selected provider's key to Claude's name.
        env = self.base_child_env()
        login = cfg.extra.get("auth") == "login"
        key = "" if login else (cfg.api_key() or "")
        env.update({
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
            "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(cfg.compact_window),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "API_TIMEOUT_MS": "3000000",
            # Every Bash call starts in the workspace. The guard resolves
            # relative paths from there; a cwd carried over from an earlier
            # call's `cd` would make `../x` mean something else.
            "CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR": "1",
            "SUBAGENT_APPROVAL_SOCKET": self.approval_socket,
            "SUBAGENT_HOOK_TIMEOUT": str(self.supervisor_timeout + 20),
        })
        if login:
            # R1a round 6 (H2, H3): the login child runs on its own per-agent
            # config directory, never the owner's. The claude driver copies
            # only the owner's credential into it (from the owner's config
            # file, or on macOS from the Keychain item) before each launch.
            env["CLAUDE_CONFIG_DIR"] = str(self.agent_home(agent_id))
            env.pop("ANTHROPIC_BASE_URL", None)
            env.pop("ANTHROPIC_AUTH_TOKEN", None)
            env.pop("ANTHROPIC_API_KEY", None)
            env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
            # A login child runs as the owner, so it needs the owner's identity
            # for tools that key off it; the owner's Claude credential is still
            # never copied.
            for var in ("USER", "LOGNAME"):
                value = os.environ.get(var)
                if value:
                    env[var] = value
        else:
            env.update({
                "CLAUDE_CONFIG_DIR": str(self.agent_home(agent_id)),
                "ANTHROPIC_BASE_URL": adapter.child_base_url(cfg) or "",
                "ANTHROPIC_AUTH_TOKEN": key,
            })
        return env

    def workspace_refusal(self, workspace: Path) -> str | None:
        """Why `workspace` cannot be delegated into, or None.

        The hook the guard runs as is `sys.executable APPROVAL_HOOK`. A
        workspace containing either makes the guard's own code writable by the
        child it guards.
        """
        root = Path(workspace).resolve()
        owned = [
            ("the guard hook", Path(APPROVAL_HOOK)),
            ("this server's Python", Path(sys.prefix)),
        ]
        try:
            served = json.loads((self.session_root / "served.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            served = None
        install = served.get("install_path") if isinstance(served, dict) else None
        if isinstance(install, str) and install:
            owned.append(("the pinned install", Path(install)))
        for label, path in owned:
            try:
                Path(path).resolve().relative_to(root)
            except ValueError:
                continue
            return (
                f"workspace {root} contains {label} ({path}); a child there could "
                "rewrite its own guard. Delegate into a subdirectory or a worktree."
            )
        # R1a A4: the approval socket's directory, by its configured spelling
        # or its real path, must not be the workspace or lie inside it.
        socket_spelling = Path(self.approval_socket).expanduser().absolute().parent
        socket_dirs = (socket_spelling, socket_spelling.resolve())
        if any(candidate == root or candidate.is_relative_to(root) for candidate in socket_dirs):
            return (
                f"workspace {root} contains the approval socket directory ({socket_dirs[-1]}); "
                "a child there could access its supervisor transport"
            )
        # The session root holds every agent's state (hook settings, homes,
        # keys); a workspace containing it would make other agents' writable.
        session_spelling = Path(self.session_root).expanduser().absolute()
        session_dirs = (session_spelling, session_spelling.resolve())
        if any(candidate == root or candidate.is_relative_to(root) for candidate in session_dirs):
            return (
                f"workspace {root} contains the session root ({session_dirs[-1]}); "
                "a child there could rewrite other agents' state"
            )
        return None

    def resolve_workspace(self, requested: str | None) -> Path:
        if not requested:
            return self.workspace
        candidate = Path(requested).expanduser()
        if not candidate.is_absolute():
            candidate = self.workspace / candidate
        return candidate.resolve()


def _routing(
    table: Mapping[str, Any], providers: Mapping[str, ProviderConfig]
) -> dict[str, tuple[str, ...]]:
    """Parse and validate the `[routing]` role -> provider preference table."""
    out: dict[str, tuple[str, ...]] = {}
    for role, order in table.items():
        if not isinstance(role, str) or not _ROLE_NAME_RE.fullmatch(role):
            raise ConfigError(
                f"[routing] role {role!r} must match {_ROLE_NAME_RE.pattern}"
            )
        if not isinstance(order, list) or not all(isinstance(name, str) for name in order):
            raise ConfigError(f"[routing].{role} must be a list of provider names")
        for name in order:
            cfg = providers.get(name)
            if cfg is None:
                raise ConfigError(
                    f"[routing].{role} names {name!r}, which is not a declared provider"
                )
            if role not in (cfg.extra.get("roles") or ()):
                raise ConfigError(
                    f"[routing].{role} names {name!r}, which does not declare role {role!r}"
                )
        out[role] = tuple(order)
    return out


def _validate(settings: Settings, loop: LoopSettings) -> None:
    """Every config error that is about more than one table."""
    known = set(settings.providers)
    if settings.default_provider and settings.default_provider not in known:
        raise ConfigError(
            f"[core].default_provider {settings.default_provider!r} is not a declared "
            f"provider; declared: {', '.join(sorted(known)) or '(none)'}"
        )
    for name in settings.fallback_chain:
        if name not in known:
            raise ConfigError(
                f"[fallback].chain names {name!r}, which is not a declared provider"
            )
    for where, target in _loop_targets(loop):
        if target.provider and target.provider not in known:
            raise ConfigError(
                f"{where} names provider {target.provider!r}, which is not declared"
            )
    if settings.supervisor == "agent" and not (settings.supervisor_cmd or "").strip():
        raise ConfigError('[guard].supervisor = "agent" needs [guard].supervisor_cmd')
    if loop.delegate_test_writer and (not loop.test_writer.provider or not loop.review_tests):
        raise ConfigError(
            "[loop].delegate_test_writer requires [loop.test_writer].provider and "
            "[loop].review_tests = true"
        )


def _loop_targets(loop: LoopSettings) -> list[tuple[str, LoopTarget]]:
    """The `[loop]` slots that name a provider, with a label for the error."""
    found: list[tuple[str, LoopTarget]] = []
    for tier, target in loop.tiers.items():
        found.append((f"[loop.tiers.{tier}]", target))
    found.append(("[loop.review]", loop.review))
    found.append(("[loop.review.hard]", loop.review_hard))
    found.append(("[loop.test_writer]", loop.test_writer))
    return found


def load(project_root: Path | None = None, extra: Path | None = None) -> Settings:
    """Settings from the layered config files. ConfigError says what is wrong."""
    return load_paths(config_paths(project_root, extra))


def load_blobs(entries: Sequence[tuple[Path, bytes | None]]) -> Settings:
    """Settings from file contents the caller already read (None = file absent); nothing is
    re-opened, so what was hashed is what is parsed. Undecodable or invalid TOML raises."""
    return load_paths([path for path, _ in entries], blobs=entries)


def load_paths(
    paths: Sequence[Path], blobs: Sequence[tuple[Path, bytes | None]] | None = None
) -> Settings:
    """Settings from exactly these files, merged in order; no discovery. Missing files skip.
    `blobs` (see load_blobs) replaces reading the files."""
    data: dict[str, Any] = {}
    if blobs is not None:
        for path, blob in blobs:
            if blob is None:
                continue
            try:
                text = blob.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ConfigError(f"{path}: {exc}") from exc
            parsed = parse_toml(text, path)
            data = _merge(data, _layer(Path(path), parsed))
    else:
        for path in paths:
            # No exists() gate: it reads a loop or an unreadable ancestor as absent.
            data = _merge(data, _read(path))
    core = _table(data, "core")
    guard = _table(data, "guard")
    telemetry = _table(data, "telemetry")
    fallback = _table(data, "fallback")
    pricing = _table(data, "pricing")
    loop = _table(data, "loop")
    envelope = _table(data, "envelope")
    vm_table = _table(data, "vm")
    provider_tables = _table(data, "providers")
    routing_table = _table(data, "routing")

    from .vm import VmConfig, VmConfigError

    try:
        vm_settings = VmConfig.from_table(vm_table)
    except VmConfigError as exc:
        raise ConfigError(str(exc)) from exc

    defaults = {
        "max_agents": _int(core, "max_agents", 4),
        "compact_window": _positive_int_knob(
            core, "compact_window", "[core].compact_window", 1_000_000
        ),
        "max_steps": _int(core, "max_steps", 40),
        "run_timeout": _num(core, "run_timeout", 1800.0),
        "idle_timeout": _num(core, "idle_timeout", 900.0),
    }
    providers: dict[str, ProviderConfig] = {}
    warnings: list[str] = []
    for name, table in provider_tables.items():
        if not isinstance(table, Mapping):
            raise ConfigError(f"[providers.{name}] must be a table")
        cfg = _provider(str(name), table, defaults, warnings)
        providers[cfg.name] = cfg
        if cfg.extra.get("auth") == "login":
            pass
        elif cfg.api_key_envs:
            if not cfg.api_key():
                warnings.append(
                    f"provider {cfg.name}: no API key in this server's environment; "
                    f"set one of {', '.join(cfg.api_key_envs)}"
                )
        elif _driver_needs_key(cfg.driver):
            warnings.append(
                f"provider {cfg.name}: driver {cfg.driver!r} needs an API key but the config "
                "declares neither api_key_env nor api_key; every run on it fails until one is set"
            )

    # Outside every workspace by default: the session root holds the per-agent
    # settings file that installs the guard hook, and a child that could write
    # it could remove its own guard.
    session_root = _path(
        _str(core, "session_root", None), Path.home() / ".subagent" / "sessions"
    )
    envelope_plan = _str(envelope, "lane_plan", None)
    envelope_lane_plan = (
        Path(envelope_plan).expanduser().resolve() if envelope_plan else None
    )
    configured_socket = _str(guard, "approval_socket", None)
    approval_socket = (
        _configured_approval_socket_path(configured_socket)
        if configured_socket else _default_approval_socket(session_root)
    )

    settings = Settings(
        workspace=_path(_str(core, "workspace", None), Path.cwd()),
        session_root=session_root,
        max_agents=int(defaults["max_agents"]),
        transcript_limit=int(_int(core, "transcript_limit", 400)),
        summary_tokens=int(_int(core, "summary_tokens", 2000)),
        idle_timeout=float(defaults["idle_timeout"]),
        run_timeout=float(defaults["run_timeout"]),
        turn_token_budget=_int(core, "turn_token_budget", None),
        loop_strikes=int(_int(core, "loop_strikes", 8)),
        supervisor=_str(guard, "supervisor", "auto") or "auto",
        supervisor_cmd=_str(guard, "supervisor_cmd", None),
        supervisor_timeout=float(_num(guard, "supervisor_timeout", 120.0)),
        approval_socket=approval_socket,
        log_level=_str(core, "log_level", "info") or "info",
        max_steps=int(defaults["max_steps"]),
        verify_timeout=float(_num(core, "verify_timeout", 300.0)),
        chars_per_token=float(_num(core, "chars_per_token", 3.5)),
        run_archive=int(_int(core, "run_archive", 200)),
        trace=_str(core, "trace", None),
        envelope_lane_plan=envelope_lane_plan,
        compact_window=int(defaults["compact_window"]),
        child_env_passthrough=_strings(core, "child_env_passthrough"),
        rate_limit_retries=int(_int(core, "rate_limit_retries", 3, positive=False)),
        rate_limit_backoff=float(_num(core, "rate_limit_backoff", 5.0)),
        stream_cut_retries=int(_int(core, "stream_cut_retries", 2, positive=False)),
        stream_cut_backoff=float(_num(core, "stream_cut_backoff", 5.0, positive=False)),
        throttle_backoff=float(_num(core, "throttle_backoff", 60.0)),
        sample_seconds=float(_num(telemetry, "sample_seconds", 10.0)),
        default_provider=_str(core, "default_provider", None)
        or (next(iter(providers)) if providers else ""),
        providers=providers,
        fallback_chain=_strings(fallback, "chain"),
        routing=_routing(routing_table, providers),
        pricing=pricing,
        loop=_loop_settings(loop),
        vm=vm_settings,
        instructions=_str(core, "instructions", "") or "",
        balance_close_hours=float(_num(core, "balance_close_hours", 6.0)),
        throttle_close_minutes=float(_num(core, "throttle_close_minutes", 15.0)),
        lane_status_ttl_seconds=float(
            _num(core, "lane_status_ttl_seconds", 1800.0, positive=False)
        ),
        warnings=tuple(warnings),
    )
    _validate(settings, settings.loop)
    return settings
