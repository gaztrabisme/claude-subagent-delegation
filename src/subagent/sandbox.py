"""Optional macOS Seatbelt restrictions inherited by a child and its descendants."""

from __future__ import annotations

import ipaddress
import os
import sys
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

# Drivers whose child the server confines with its own macOS Seatbelt profile.
# `doctor` reports this as `os_boundary`: true only where the profile can be
# applied (macOS), never for a driver that runs without one.
OS_SANDBOX_DRIVERS = frozenset({"claude", "codex", "dsh", "antigravity"})

# Character devices an ordinary process opens for writing (shell redirects,
# subprocess DEVNULL, terminal probes, dtrace helpers, /dev/stdout aliases).
# A write-confined profile keeps exactly these writable, not the rest of /dev.
STANDARD_DEVICE_LITERALS = ("/dev/null", "/dev/zero", "/dev/tty", "/dev/dtracehelper")
STANDARD_DEVICE_SUBPATHS = ("/dev/fd",)

# Ways out of a Seatbelt profile that `(allow default)` leaves open: another
# process started on the child's behalf runs outside the profile (and outside
# the run's process tree). An A9 profile denies sending Apple Events, the
# LaunchServices, ServiceManagement and background-download services, and
# running the three system tools that drive them.
IPC_ESCAPE_MACH_SERVICES = (
    "com.apple.coreservices.launchservicesd",  # LaunchServices: open apps, URLs, files.
    "com.apple.lsd.open",  # LaunchServices open requests.
    "com.apple.lsd.modifydb",  # LaunchServices handler registration (persistence).
    "com.apple.xpc.smd",  # ServiceManagement: launchd job and login-item submission.
    "com.apple.nsurlsessiond",  # Background URL sessions run by the daemon, not the child.
    "com.apple.nsurlsessiond.NSURLSessionProxyService",  # The same daemon's proxy service.
)
IPC_ESCAPE_EXECUTABLES = (
    "/bin/launchctl",  # Submits or bootstraps launchd jobs.
    "/usr/bin/open",  # Launches apps and URLs through LaunchServices.
    "/usr/bin/osascript",  # Sends Apple Events to other apps.
)

# R1a round 6 (H1, H4): every A9 profile writes only the workspace, the
# agent's own directory `<session_root>/agents/<agent_id>/` (its CLI homes,
# temp and cache) and the standard devices. A write root anywhere else under
# the owner's home is refused unless it is listed here, per driver, with the
# reason the CLI cannot run without it (proved by a live run, not assumed).
# Each entry is a residual in the round's report. The hook drivers need none:
# their login credentials are copied (claude) or linked/read in place
# read-only (codex auth.json, dsh .credentials.yaml). antigravity keeps one.
OWNER_HOME_EXCEPTIONS: dict[str, list[tuple[str, str]]] = {
    "claude": [],
    "codex": [],
    "dsh": [],
    "antigravity": [(
        "~/.gemini/antigravity-cli",
        "agy keeps its sign-in, token refresh and conversation store here and has no "
        "documented home override; a per-agent copy of the login is unproven live "
        "(R1a-agy G1.1). The bypass audit reads the run's own record from it.",
    )],
}

# The loopback port of the agent's egress proxy while its driver builds argv.
_EGRESS_PORT: ContextVar[int | None] = ContextVar("subagent_egress_port", default=None)

# Every egress proxy currently serving an agent. Verification must not be able
# to reach one: a CONNECT proxy forwards to hosts its own agent is allowed to
# use, so a loopback connect through it is an outbound route (R2).
_LIVE_EGRESS_PORTS: set[int] = set()
_LIVE_EGRESS_LOCK = threading.Lock()


def register_egress_proxy_port(port: int) -> None:
    """Record a started agent's egress proxy port (thread-safe)."""
    with _LIVE_EGRESS_LOCK:
        _LIVE_EGRESS_PORTS.add(int(port))


def unregister_egress_proxy_port(port: int) -> None:
    """Forget a stopped agent's egress proxy port (thread-safe)."""
    with _LIVE_EGRESS_LOCK:
        _LIVE_EGRESS_PORTS.discard(int(port))


def live_egress_ports() -> set[int]:
    """The ports of every egress proxy alive right now (thread-safe copy)."""
    with _LIVE_EGRESS_LOCK:
        return set(_LIVE_EGRESS_PORTS)


@contextmanager
def egress_port(port: int | None) -> Iterator[None]:
    """Expose the agent's egress proxy port to a driver that builds its own profile."""
    token = _EGRESS_PORT.set(port)
    try:
        yield
    finally:
        _EGRESS_PORT.reset(token)


def loopback_port(base_url: str | None) -> int | None:
    """The port of a loopback `base_url` (a local model server), else None."""
    parsed = urlsplit(base_url or "")
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    if host != "localhost":
        try:
            if not ipaddress.ip_address(host).is_loopback:
                return None
        except ValueError:
            return None
    try:
        port = parsed.port
    except ValueError:
        return None
    return port or (443 if parsed.scheme.lower() == "https" else 80)


def network_ports(base_url: str | None) -> list[int]:
    """Loopback TCP ports an agent's child may reach: its proxy and a local base_url."""
    ports = [port for port in (_EGRESS_PORT.get(), loopback_port(base_url)) if port]
    return list(dict.fromkeys(ports))


def normalize_paths(paths: Sequence[str]) -> tuple[str, ...]:
    """Freeze canonical paths, rejecting values SBPL cannot safely represent."""
    resolved = []
    for path in paths:
        if not isinstance(path, str) or not path.strip():
            raise ValueError("deny_read paths must be nonempty strings")
        if "\x00" in path:
            raise ValueError("deny_read path contains an unsupported control character")
        path = str(Path(path).expanduser().resolve())
        if any((ord(c) < 32 and c not in "\n\r\t") or ord(c) == 127 for c in path):
            raise ValueError("deny_read path contains an unsupported control character")
        resolved.append(path)
    return tuple(dict.fromkeys(resolved))


def _filter(path: str, kind: str) -> str:
    if any((ord(c) < 32 and c not in "\n\r\t") or ord(c) == 127 for c in path):
        raise ValueError("deny_read path contains an unsupported control character")
    escaped = (path.replace("\\", "\\\\").replace('"', '\\"')
               .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"))
    return f'({kind} "{escaped}")'


def approval_socket_write_deny(
    socket_path: str | Path, write_allowed_roots: Sequence[str | Path] = (),
) -> str:
    """Deny the socket directory unless that directory contains another writable root."""
    socket = Path(socket_path).expanduser()
    socket_parent = socket.parent.resolve()
    for raw in write_allowed_roots:
        allowed = Path(raw).expanduser().resolve()
        if allowed == socket_parent or allowed.is_relative_to(socket_parent):
            return str(socket)
    return str(socket.parent)


def build_profile(
    deny_paths: Sequence[str], write_allow: Sequence[str] | None = None,
    write_deny: Sequence[str] = (), *,
    read_allow: Sequence[str] = (), read_metadata_allow: Sequence[str] = (),
    write_allow_exact: Sequence[str] = (), write_allow_subpaths: Sequence[str] = (),
    read_allow_subpaths: Sequence[str] = (),
    network_loopback_ports: Sequence[int] | None = None,
    network_unix_sockets: Sequence[str] = (),
    network_loopback_any: bool = False,
    network_deny_ports: Sequence[int] = (),
    read_deny_subpaths: Sequence[str] = (),
    read_deny_after_allow: Sequence[str] = (),
    write_allow_devices: bool = False,
    deny_ipc_escapes: bool = False,
    write_deny_last: Sequence[str] = (),
    write_deny_before_allow: Sequence[str] = (),
) -> str:
    """Restrict writes, deny excluded realpaths, and prevent ancestor renames.

    `read_deny_subpaths` denies reads only (writes stay governed by the write
    rules); `read_allow_subpaths` re-allows reads below one of them. A network
    policy (`network_loopback_ports` not None, unix sockets,
    `network_loopback_any` or `network_deny_ports`) denies all outbound network
    except loopback TCP on the listed ports, loopback on any port, and those
    socket paths. `network_deny_ports` is emitted after those allows so a
    specific loopback port (another agent's egress proxy) stays unreachable.
    `write_deny_last` is emitted after every write allow (`write_allow_exact`,
    `write_allow_subpaths` included): a path there stays write-denied, with its
    ancestors pinned, whatever any allow covers (SV-95 owner and project layers).
    `write_deny_before_allow` names `write_deny` entries that are NOT repeated after the
    allows, so a `write_allow_exact` file inside one stays writable (the DSH bootstrap
    file). An entry also in `write_deny_last` is still repeated: protection wins.
    """
    rules = ["(version 1)", "(allow default)"]
    if write_allow is not None:
        rules.append('(deny file-write* (subpath "/"))')
        allowed = [_filter(path, "subpath") for path in normalize_paths(write_allow)]
        if allowed:
            rules.append(f'(allow file-write* {" ".join(allowed)})')
    if write_allow is not None and write_allow_devices:
        devices = [
            *(_filter(path, "literal") for path in STANDARD_DEVICE_LITERALS),
            *(_filter(path, "subpath") for path in STANDARD_DEVICE_SUBPATHS),
        ]
        rules.append(f'(allow file-write* {" ".join(devices)})')
    # Later SBPL rules win: exclusions must override even allowed write roots.
    denied = normalize_paths(deny_paths)
    for path in denied:
        for operation in ("file-read*", "file-write*"):
            rules.append(f'(deny {operation} {_filter(path, "subpath")})')
    write_paths: dict[str, None] = {}
    for raw in write_deny:
        resolved = normalize_paths([raw])[0]
        # Protect replacing a symlink as well as writing through its target.
        spelling = os.path.abspath(Path(raw).expanduser())
        write_paths.update(dict.fromkeys((spelling, resolved)))
    for path in write_paths:
        for kind in ("literal", "subpath"):
            rules.append(f'(deny file-write* {_filter(path, kind)})')
    # Narrow exceptions follow subtree denials. Literal filters cannot grant
    # access to siblings or descendants of the exception path.
    read_denied = normalize_paths(read_deny_subpaths)
    for path in read_denied:
        rules.append(f'(deny file-read* {_filter(path, "subpath")})')
        # Renaming the denied directory would move its contents out from under
        # the rule; pin the directory itself as well as its ancestors.
        rules.append(f'(deny file-write* {_filter(path, "literal")})')
    for path in normalize_paths(read_allow):
        rules.append(f'(allow file-read* {_filter(path, "literal")})')
    for path in normalize_paths(read_metadata_allow):
        rules.append(f'(allow file-read-metadata {_filter(path, "literal")})')
    for path in normalize_paths(read_allow_subpaths):
        rules.append(f'(allow file-read* {_filter(path, "subpath")})')
    # Denies that lie inside a re-opened path must win over the re-open.
    for path in normalize_paths(read_deny_after_allow):
        rules.append(f'(deny file-read* {_filter(path, "subpath")})')
    for path in normalize_paths(write_allow_exact):
        rules.append(f'(allow file-write* {_filter(path, "literal")})')
    ancestors = dict.fromkeys(
        str(parent) for path in (*denied, *write_paths, *read_denied)
        for parent in Path(path).parents if parent != Path("/")
    )
    for ancestor in ancestors:
        # Literal only: siblings within an allowed ancestor remain writable.
        # Pin write-denied files too, so renaming CODEX_HOME cannot replace hooks.
        rules.append(f'(deny file-write* {_filter(ancestor, "literal")})')
    # A narrow worker scratch area may be nested below a configured socket
    # parent; it cannot cover the socket file or its direct siblings.
    for path in normalize_paths(write_allow_subpaths):
        rules.append(f'(allow file-write* {_filter(path, "subpath")})')
    # Later SBPL rules win: these go after every write allow, so no allow list
    # can re-open a protected path or rename it away.
    final_paths: dict[str, None] = {}
    open_to_exact = set(write_deny_before_allow)
    for raw in (*(r for r in write_deny if r not in open_to_exact), *write_deny_last):
        resolved = normalize_paths([raw])[0]
        spelling = os.path.abspath(Path(raw).expanduser())
        final_paths.update(dict.fromkeys((spelling, resolved)))
    for path in final_paths:
        for kind in ("literal", "subpath"):
            rules.append(f'(deny file-write* {_filter(path, kind)})')
    final_ancestors = dict.fromkeys(
        str(parent) for path in final_paths
        for parent in Path(path).parents if parent != Path("/")
    )
    for ancestor in final_ancestors:
        rules.append(f'(deny file-write* {_filter(ancestor, "literal")})')
    if write_allow_exact or write_allow_subpaths:
        # The earlier subtree write denials sit before these allows; repeat them.
        for path in denied:
            rules.append(f'(deny file-write* {_filter(path, "subpath")})')
        for path in read_denied:
            rules.append(f'(deny file-write* {_filter(path, "literal")})')
    if (network_loopback_ports is not None or network_unix_sockets
            or network_loopback_any or network_deny_ports):
        rules.append("(deny network-outbound)")
        if network_loopback_any:
            # A verification command may start a loopback server on an
            # ephemeral port, so the port cannot be known when the profile is
            # built. This rule still excludes every non-loopback address.
            rules.append('(allow network-outbound (remote ip "localhost:*"))')
        for port in dict.fromkeys(int(port) for port in (network_loopback_ports or ())):
            if not 1 <= port <= 65535:
                raise ValueError("network loopback ports must be between 1 and 65535")
            rules.append(f'(allow network-outbound (remote ip "localhost:{port}"))')
        for path in normalize_paths(network_unix_sockets):
            # Seatbelt's unix-socket filter is path scoped; it does not grant
            # access to other local sockets.
            rules.append(
                f'(allow network-outbound (remote unix-socket {_filter(path, "literal")}))'
            )
        # Later rules win: these exclusions override the loopback allows above.
        # An agent's egress proxy forwards to its provider allowlist, so a
        # verification command that reached it would have a network route.
        for port in dict.fromkeys(int(port) for port in network_deny_ports):
            if not 1 <= port <= 65535:
                raise ValueError("denied egress ports must be between 1 and 65535")
            rules.append(f'(deny network-outbound (remote ip "localhost:{port}"))')
    if deny_ipc_escapes:
        rules.append("(deny appleevent-send)")
        services = " ".join(f'(global-name "{name}")' for name in IPC_ESCAPE_MACH_SERVICES)
        rules.append(f"(deny mach-lookup {services})")
        programs = " ".join(_filter(path, "literal") for path in IPC_ESCAPE_EXECUTABLES)
        rules.append(f"(deny process-exec {programs})")
    # SV-96: mounting over a user-owned folder must never be possible, so the
    # deny is unconditional (no path filter) and sits last, where no later
    # allow rule can override it.
    rules.append("(deny file-mount)")
    rules.append("(deny file-unmount)")
    return "\n".join(rules)


def check_platform(paths: Sequence[str]) -> None:
    if paths and sys.platform != "darwin":
        raise RuntimeError("deny_read requires macOS sandbox-exec; refusing an unsandboxed child")


def wrap_argv(
    argv: list[str], paths: Sequence[str], write_allow: Sequence[str] | None = None,
    write_deny: Sequence[str] = (), *,
    read_allow: Sequence[str] = (), read_metadata_allow: Sequence[str] = (),
    write_allow_exact: Sequence[str] = (), write_allow_subpaths: Sequence[str] = (),
    read_allow_subpaths: Sequence[str] = (),
    network_loopback_ports: Sequence[int] | None = None,
    network_unix_sockets: Sequence[str] = (),
    network_loopback_any: bool = False,
    network_deny_ports: Sequence[int] = (),
    read_deny_subpaths: Sequence[str] = (),
    read_deny_after_allow: Sequence[str] = (),
    write_allow_devices: bool = False,
    deny_ipc_escapes: bool = False,
    write_deny_last: Sequence[str] = (),
    write_deny_before_allow: Sequence[str] = (),
) -> list[str]:
    """Pass arguments directly to sandbox-exec; never fall back on sandbox failure."""
    network_policy = (
        network_loopback_ports is not None
        or bool(network_unix_sockets)
        or network_loopback_any
        or bool(network_deny_ports)
    )
    if not paths and not network_policy:
        return argv
    check_platform(paths if paths else ("network-policy",))
    return [
        SANDBOX_EXEC, "-p",
        build_profile(paths, write_allow, write_deny, read_allow=read_allow,
                      read_metadata_allow=read_metadata_allow,
                      write_allow_exact=write_allow_exact,
                      write_allow_subpaths=write_allow_subpaths,
                      read_allow_subpaths=read_allow_subpaths,
                      network_loopback_ports=network_loopback_ports,
                      network_unix_sockets=network_unix_sockets,
                      network_loopback_any=network_loopback_any,
                      network_deny_ports=network_deny_ports,
                      read_deny_subpaths=read_deny_subpaths,
                      read_deny_after_allow=read_deny_after_allow,
                      write_allow_devices=write_allow_devices,
                      deny_ipc_escapes=deny_ipc_escapes,
                      write_deny_last=write_deny_last,
                      write_deny_before_allow=write_deny_before_allow),
        *argv,
    ]


def _inside(path: str | Path, root: str | Path) -> bool:
    path, root = os.path.abspath(path), os.path.abspath(root)
    return path == root or path.startswith(root.rstrip("/") + "/")


def check_write_roots(
    driver: str, roots: Sequence[str | Path], *, workspace: str | Path, agent_dir: str | Path,
) -> None:
    """Refuse a write root outside the H1 allowlist (workspace, agent dir, devices, H4)."""
    devices = (*STANDARD_DEVICE_LITERALS, *STANDARD_DEVICE_SUBPATHS)
    listed = [path for path, _reason in OWNER_HOME_EXCEPTIONS.get(driver, [])]
    for root in roots:
        spellings = {os.path.abspath(Path(root).expanduser()),
                     str(Path(root).expanduser().resolve())}
        for spelling in spellings:
            if spelling in devices:
                continue
            if any(_inside(spelling, base) for base in (
                workspace, Path(workspace).resolve(), agent_dir, Path(agent_dir).resolve(),
            )):
                continue
            if any(_inside(spelling, os.path.expanduser(p)) for p in listed):
                continue
            raise ValueError(
                f"{driver} write root {spelling} is outside the workspace and the agent "
                "directory and is not listed in OWNER_HOME_EXCEPTIONS"
            )


def prepare_workspace_state_dir(workspace: str | Path) -> None:
    """Make `<workspace>/.subagent` a real directory; refuse a link or a file there."""
    root = Path(workspace)
    if not root.is_dir():
        return
    state = root / ".subagent"
    try:
        with suppress(FileExistsError):
            state.mkdir(exist_ok=True)
    except OSError as exc:
        raise ValueError(f"workspace {root}: cannot create .subagent: {exc}") from exc
    if state.is_symlink() or not state.is_dir():
        raise ValueError(f"{state} must be a real directory, not a link or a file")


def agent_profile_kwargs(
    *, session_root: Path, agent_id: str, approval_socket: str, base_url: str | None,
    write_roots: Sequence[str], write_deny: Sequence[str] = (),
    read_allow: Sequence[str] = (), read_metadata_allow: Sequence[str] = (),
    write_allow_exact: Sequence[str] = (), write_allow_subpaths: Sequence[str] = (),
    workspace: str | Path | None = None, driver: str | None = None,
    write_deny_before_allow: Sequence[str] = (),
) -> dict:
    """`wrap_argv` keywords for a hook driver's one A9 profile.

    Writes are confined to `write_roots` (plus the standard devices); with
    `workspace` given, each root must be the workspace, the agent directory
    or an OWNER_HOME_EXCEPTIONS entry for `driver` (H1, H4), and
    `<workspace>/.codex` is write-denied (N6). The agent's approval key is
    write-denied. The
    approval socket's directory is write-denied (R1-0 Q2); other agents'
    directories under `<session_root>/agents/` are read-denied while this
    agent's own stays readable (A9.3); outbound network is limited to the
    agent's egress proxy, a loopback `base_url` and the approval socket (A10);
    Apple Events, LaunchServices, ServiceManagement, nsurlsessiond and the
    tools that drive them are denied, so no helper process runs the child's
    request outside the profile.
    """
    agents = Path(session_root) / "agents"
    agent_dir = agents / agent_id
    common_deny = [str(agent_dir / "approval.key")]  # The hook's reply key.
    if workspace is not None:
        check_write_roots(
            driver or "unknown", [*write_roots, *write_allow_exact, *write_allow_subpaths],
            workspace=workspace, agent_dir=agent_dir,
        )
        # Codex reads hook trust and project config from <workspace>/.codex
        # (N6, with --dangerously-bypass-hook-trust): no child may write it.
        common_deny.append(str(Path(workspace) / ".codex"))
        # SV-95: the project config layer. The deny also pins `.subagent`
        # itself, so it is created here, before the child, as a real directory
        # the child can still write its report files into.
        prepare_workspace_state_dir(workspace)
        common_deny.append(str(Path(workspace) / ".subagent" / "config.toml"))
        # An owner layer (the user config, $SUBAGENT_CONFIG) the owner keeps
        # inside this workspace: the child must not rewrite it either.
        from .config import check_single_link, kernel_path, owner_layers_inside

        layer = Path(workspace) / ".subagent" / "config.toml"
        common_deny.append(str(kernel_path(layer)))
        owners = owner_layers_inside(
            workspace, [*write_roots, *write_allow_exact, *write_allow_subpaths])
        common_deny.extend(owners)
        check_single_link([layer, *owners])
    socket_deny = approval_socket_write_deny(
        approval_socket, [*write_roots, *write_allow_subpaths, *write_allow_exact],
    )
    return {
        "write_allow": list(write_roots),
        "write_allow_devices": True,
        # The per-run supervisor locks live here; no worker may touch them.
        "write_deny": [*write_deny, *common_deny, socket_deny,
                       str((Path(session_root) / "runs").resolve())],
        # SV-95: emitted after every write allow, so an allow list can never
        # re-open the approval key, `.codex` or a config layer.
        "write_deny_last": list(common_deny),
        "write_deny_before_allow": list(write_deny_before_allow),
        "read_allow": list(read_allow),
        # Path resolution through agents/ to this agent's own directory needs
        # the directory's metadata, not a listing of its siblings.
        "read_metadata_allow": [*read_metadata_allow, str(agents)],
        "write_allow_exact": list(write_allow_exact),
        "write_allow_subpaths": list(write_allow_subpaths),
        "read_deny_subpaths": [str(agents)],
        "read_allow_subpaths": [str(agents / agent_id)],
        "network_loopback_ports": network_ports(base_url),
        "network_unix_sockets": [approval_socket],
        "deny_ipc_escapes": True,
    }
