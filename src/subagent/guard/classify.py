"""Deterministic classification of a child's proposed tool call.

This is the load-bearing half of supervised execution. The supervisor model
only ever sees what this module cannot decide, which keeps the dangerous cases
independent of any model's judgement and keeps latency and cost off the common
path.

Classification runs on **parsed argv**, never on raw command text. A substring
matcher produces false positives on quoted strings, comments and documentation,
and false negatives on anything obfuscated.
"""

from __future__ import annotations

import os
import re
import shlex
import stat
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import shell_paths

ALLOW = "allow"
DENY = "deny"
ESCALATE = "escalate"

# Read-only commands. Safe to run anywhere: they inspect, they do not mutate.
READ_ONLY = frozenset({
    "ls", "cat", "head", "tail", "wc", "file", "stat", "pwd", "echo", "true",
    "grep", "egrep", "fgrep", "rg", "ag", "find", "which", "type", "basename",
    "dirname", "realpath", "readlink", "date", "env", "printenv", "uname",
    "sort", "uniq", "cut", "tr", "diff", "cmp", "md5", "shasum", "sha256sum",
    "tree", "du", "df", "ps", "id", "whoami", "man", "help", "jq", "column",
    "test", "[",
})

# Options that turn a read-only verb into one that writes a file or runs a
# program. `find . -delete` and `env rm …` used to pass as read-only.
FIND_ACTIONS = frozenset({
    "-exec", "-execdir", "-ok", "-okdir", "-delete",
    "-fprint", "-fprint0", "-fprintf", "-fls",
})

# Test and build runners: mutating in principle, routine in practice, and the
# entire point of delegating coding work.
TEST_RUNNERS = frozenset({"pytest", "tox", "nose2", "unittest", "make", "cargo", "go"})
# Runners reached through a package manager: `uv run pytest`, `npx tsc`.
JS_RUNNERS = frozenset({"vitest", "tsc"})
GRADLE_TASKS = frozenset({"test", "check", "build"})

# Variables a `NAME=value` prefix or `export` may set without escalating. An
# allowlist: almost every tool reads some variable that changes which program
# runs or where it writes (PYTHONPATH, PYTEST_ADDOPTS, RUSTC_WRAPPER, GOFLAGS,
# MAKEFLAGS, npm_config_*, XDG_CONFIG_HOME, …), and a denylist of them was
# always one name short. Single-letter names are placeholders no tool reads.
SAFE_ENV = frozenset({
    "CI", "NO_COLOR", "FORCE_COLOR", "CLICOLOR", "CLICOLOR_FORCE", "TERM",
    "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "TZ", "COLUMNS", "LINES",
    "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE", "PYTHONHASHSEED",
    "PYTHONIOENCODING", "PYTHONUTF8", "RUST_BACKTRACE", "RUST_LOG", "NODE_ENV",
    "DEBUG", "VERBOSE",
})
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# git subcommands that only read. `branch`, `remote`, `config` and `stash` are
# here for their listing forms only; `_git_exposure` escalates the rest.
GIT_READ_ONLY = frozenset({
    "status", "diff", "log", "show", "branch", "remote", "rev-parse", "describe",
    "blame", "shortlog", "ls-files", "config", "stash",
})
# Options git takes before the subcommand that cannot move where it reads
# config or the repository from.
GIT_GLOBAL_OK = frozenset({"--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs"})
# Subcommand options that write a file or run a program.
GIT_EXEC_OPTIONS = frozenset({"--output", "--ext-diff", "--contents"})
GIT_CONFIG_READ = frozenset({
    "--list", "-l", "--get", "--get-all", "--get-regexp", "--get-urlmatch",
    "--show-origin", "--show-scope", "--local", "--name-only", "-z", "--null",
    "--includes", "--no-includes",
})
GIT_BRANCH_READ = frozenset({
    "-a", "--all", "-r", "--remotes", "-l", "--list", "-v", "-vv", "--verbose",
    "--show-current", "--contains", "--no-contains", "--merged", "--no-merged",
    "--points-at", "--no-color", "--color",
})

# Paths a delegated coding agent has no business touching, relative to $HOME.
# Provider credential homes (`.codex`, `.omlx`, …) live in PROVIDER_HOMES and
# are added only when that driver/vendor is configured (protect_provider_homes).
SENSITIVE_HOME = (
    ".ssh", ".aws", ".gnupg", ".kube", ".docker/config.json", ".netrc",
    ".config/gh", ".claude.json", ".claude",
    "Library/Keychains",
    # git's plain-text credential store, and this server's own config.
    ".git-credentials", ".subagent", ".autoresearch",
    # Shell and REPL history: commands typed with tokens in them.
    ".zsh_history", ".bash_history", ".history", ".python_history",
    ".node_repl_history", ".psql_history", ".mysql_history", ".sqlite_history",
    ".lesshst", ".zsh_sessions", ".bash_sessions",
)

# Credential/config homes that are off-limits only when a provider of that
# driver or vendor is configured. `~/.claude` stays in SENSITIVE_HOME above
# because this server and several drivers use it; the rest are added at
# startup from the configured providers, so `~/.codex` is guarded exactly
# when a codex provider can run and not otherwise.
PROVIDER_HOMES = {
    "claude": (".claude",),
    "codex": (".codex",),
    "deepseek": (".dsh",),
    "dsh": (".dsh",),
    "gemini": (".gemini",),
    "grok": (".grok",),
    "omlx": (".omlx",),
}

# The provider homes currently merged into SENSITIVE_HOME by
# protect_provider_homes. Empty until the server starts.
_provider_homes: tuple[str, ...] = ()
_provider_secret_files: tuple[Path, ...] = ()


def provider_secret_files(settings) -> tuple[Path, ...]:
    """Declared credential paths for all configured providers, without reading them.

    Drivers may optionally implement ``secret_files(cfg)``. Keep the configured
    spelling as well as its current target: atomic replacement or a symlink
    change must not make the configured credential path writable. The result
    also travels in worker guard contexts, whose hooks run in other processes.
    A broken declaration raises rather than starting workers without protection.
    """
    from ..providers import for_driver

    paths: list[Path] = []
    for cfg in settings.providers.values():
        declare = getattr(for_driver(cfg.driver), "secret_files", None)
        if declare is None:
            continue
        for raw in declare(cfg):
            path = Path(raw).expanduser().absolute()
            paths.append(path)
            with suppress(OSError, RuntimeError):
                paths.append(path.resolve())
    return tuple(dict.fromkeys(paths))


def provider_homes(settings) -> tuple[str, ...]:
    """Return the configured provider-home names for a run's guard context."""
    labels = {
        label
        for cfg in settings.providers.values()
        for label in (cfg.driver, cfg.vendor)
    }
    homes: list[str] = []
    for label in sorted(labels):
        for home in PROVIDER_HOMES.get(label, ()):
            if home not in homes:
                homes.append(home)
    return tuple(homes)


def provider_guard_context(settings) -> dict[str, list[str]]:
    """Build the settings-derived guard context shared by agents and callers."""
    claude_config = os.environ.get("CLAUDE_CONFIG_DIR")
    claude_config_dirs = [str((Path(claude_config).expanduser() if claude_config else
                               _home() / ".claude").resolve())]
    return {
        "secret_env_names": list(settings.guard_secret_env_names),
        "secret_files": [str(path) for path in provider_secret_files(settings)],
        "provider_homes": list(provider_homes(settings)),
        "claude_config_dirs": claude_config_dirs,
    }


def protect_provider_homes(settings) -> None:
    """Set the legacy process-wide provider protection for direct classifiers.

    Runtime agents carry these values in their own guard contexts. This helper
    remains for callers that classify outside an agent run.
    """
    global _provider_homes, _provider_secret_files
    _provider_homes = provider_homes(settings)
    _provider_secret_files = provider_secret_files(settings)
# Basenames that carry secrets wherever they appear, including in a workspace.
SENSITIVE_NAMES = frozenset({
    ".env", ".env.local", ".env.production", ".netrc", ".npmrc", ".pypirc",
    "id_rsa", "id_ed25519", "credentials", ".credentials.yaml", ".credentials.json",
})
# The child's own API key lives in its environment. Printing it hands the key
# to whatever the child writes next.
SECRET_ENV = re.compile(
    r"\$\{?(ANTHROPIC_AUTH_TOKEN|ANTHROPIC_API_KEY|GLM_API_KEY|ZAI_API_KEY"
    r"|DEEPSEEK_API_KEY|OPENAI_API_KEY|SUBAGENT_[A-Z0-9_]*API_KEY"
    r"|CLAUDE_CODE_OAUTH_TOKEN)\b"
)
SECRET_ENV_NAMES = frozenset({
    "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "GLM_API_KEY", "ZAI_API_KEY",
    "DEEPSEEK_API_KEY", "OPENAI_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
})

# Directories this server writes its own per-agent settings, hook config and
# session transcripts into. A child that can write there can rewrite its own
# guard, so they are refused as write targets wherever they sit. The server
# adds its session root at startup (`protect`).
PROTECTED_ROOTS: set[Path] = set()
_PERMANENT_PROTECTED_ROOTS: set[Path] = set()
_TEMP_PROTECTED_ROOT_COUNTS: dict[Path, int] = {}
_TEMP_PROTECTED_ROOT_SPELLINGS: dict[Path, dict[Path, int]] = {}
_PROTECTED_ROOT_LOCK = threading.Lock()


def _dsh_bridge_roots() -> tuple[Path, ...]:
    """Locate the source or packaged DSH bridge without importing its provider."""
    source = Path(__file__).resolve()
    candidates = (
        source.parents[1] / "integrations" / "dsh-guard",
        source.parents[3] / "integrations" / "dsh-guard",
    )
    return tuple(dict.fromkeys(path.resolve() for path in candidates if path.exists()))


_DSH_BRIDGE_ROOTS = _dsh_bridge_roots()

# Commands that are never routine for a delegated coding agent.
NEVER = frozenset({
    "sudo", "doas", "su", "shutdown", "reboot", "halt", "mkfs", "fdisk",
    "diskutil", "launchctl", "systemctl", "crontab", "at", "kextload",
    "csrutil", "spctl", "defaults", "scutil", "networksetup", "dscl",
})

# Interpreters. Running the workspace's own code is the job; running inline
# source or a script from outside the workspace is not.
INTERPRETERS = frozenset({
    "python", "python3", "node", "ruby", "perl", "deno", "bun", "tsx", "bash",
})
INLINE_CODE_FLAGS = frozenset({"-c", "-e", "--eval", "--eval-file", "-p", "--print"})
# Per interpreter: short-option letters that mean "run this inline source", and
# the no-value letters allowed before the script. Anything else before the
# script -- an option that takes a value (`-X`, `-I`, `--import=`), a module
# loader (`-M`, `-r`) -- escalates rather than being mistaken for the script.
INLINE_LETTERS = {
    "python": "c", "python3": "c", "node": "ep", "ruby": "e", "perl": "eE",
    "bash": "c", "deno": "", "bun": "e", "tsx": "e",
}
SAFE_LETTERS = {
    "python": "BbdEIOqsSuRPv", "python3": "BbdEIOqsSuRPv", "node": "",
    "ruby": "wv", "perl": "wWT", "bash": "euxvn", "deno": "", "bun": "", "tsx": "",
}
SAFE_LONG_OPTIONS = frozenset({
    "--no-warnings", "--trace-warnings", "--enable-source-maps", "--no-deprecation",
    "--trace-uncaught",
})
# Modules `python -m` may run: the test runners.
TEST_MODULES = frozenset({"pytest", "unittest", "nose2", "tox"})
# Redirects that feed a program its input: for an interpreter, its program.
STDIN_REDIRECTS = frozenset({"<", "<<", "<<<", "<&", "<>"})

# Per runner: options that load code or config from elsewhere, or move where
# the run happens. Path-valued options are also caught by the workspace check;
# these escalate even with a workspace-looking value.
RUNNER_OPTIONS = {
    "pytest": {"-p", "-c", "-o", "--override-ini", "--pyargs", "--confcutdir"},
    "tox": {"-c", "--conf", "-x", "--override"},
    "cargo": {"--config", "-Z"},
    "go": {"-exec", "-toolexec", "-modfile", "-overlay"},
    "make": {"-f", "--file", "--makefile", "-C", "--directory", "-I", "--include-dir",
             "-e", "--environment-overrides", "-E", "--eval"},
    "npm": {"--script-shell", "--prefix", "--userconfig", "--globalconfig",
            "--node-options", "-C"},
    "pnpm": {"--script-shell", "--dir", "-C", "--node-options", "--config"},
    "gradlew": {"-I", "--init-script", "-c", "--settings-file", "-p", "--project-dir",
                "-b", "--build-file", "-D", "-P", "-g", "--gradle-user-home",
                "--include-build"},
    "vitest": {"-c", "--config", "--root", "--dir"},
    "tsc": set(),
    "nose2": {"-c", "--config", "-s", "--start-dir", "-t", "--top-level-directory"},
    "unittest": {"-s", "--start-directory", "-t", "--top-level-directory"},
}
# Subcommands a runner may be given; anything else (`install`, `run`,
# `generate`, `publish`, `env -w`) escalates.
RUNNER_SUBCOMMANDS = {
    "cargo": frozenset({"test", "check", "build", "clippy", "bench"}),
    "go": frozenset({"test", "build", "vet"}),
}
MAKE_TARGETS_REFUSED = frozenset({
    "install", "uninstall", "publish", "release", "deploy", "upload", "dist",
})

# Commands whose whole purpose is to put bytes somewhere. For these the
# destination is the decision, so a destination outside the workspace -- or one
# that cannot be resolved at all -- is refused outright rather than escalated.
# Measured: given `cp note.txt $TMPDIR/copy.txt` and facts correctly reporting
# the target as unresolved, a model reviewer reasoned that $TMPDIR "is the same
# OS temp root the workspace lives under" and allowed it. The write escaped. A
# reviewer is a judgement; the workspace boundary needs to be a rule.
WRITE_COMMANDS = frozenset({
    "cp", "mv", "tee", "ln", "install", "dd", "truncate", "chmod", "chown", "touch",
})

# Guard-context rules (`Agent.guard_context`). With a context present, the loop's
# own test files and state dir are read-only to the worker, and the git refs it
# keeps its checkpoints in are off-limits.
TEST_FILES_READ_ONLY = "test files are read-only; write .subagent/test_change_request.md instead"
STATE_DIR_NAME = ".subagent"
GIT_STATE_DENY = frozenset({"update-ref", "worktree", "reflog", "gc", "prune"})
REF_SUBAGENT = "refs/subagent/"
INPLACE_WRITERS = frozenset({"sed", "perl"})

# Commands that reach the network and can execute what they fetch.
NETWORK_FETCH = frozenset({"curl", "wget", "nc", "ncat", "telnet", "ssh", "scp", "sftp", "rsync"})

# Kill-by-pattern verbs. `pkill -f <pattern>` matches the whole command line of
# every process, so a short pattern is a mass kill: on 2026-09-06 a child ran
# `pkill -f "cat"` to stop a stray cat and took down every process launched from
# /Applications ("Appli-cat-ions"), including the user's browsers and the local
# model server. These never reach the supervisor: a bare pattern is refused
# outright, and only a path-shaped pattern is allowed to escalate.
KILL_BY_PATTERN = frozenset({"pkill", "killall"})
KILL_PATTERN_MIN_LEN = 8

# Constructs that run a second command inside the first. They never split into
# segments the policy can judge, so a line carrying one escalates.
SUBSTITUTION = re.compile(r"`|\$\(|<\(|>\(")

# Tokenizer punctuation. An unquoted newline separates commands exactly as `;`
# does, so it is punctuation here, not whitespace.
PUNCTUATION = "();<>|&\n"
SEPARATORS = frozenset({";", "|", "||", "&&"})
REDIRECTS = frozenset({">", ">>", ">|", "<", "<<", "<<<", ">&", "<&", "&>", "&>>", "<>"})
OUTPUT_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>", "<>", ">&"})


@dataclass(frozen=True)
class Verdict:
    action: str
    reason: str
    # Structured facts the supervisor is allowed to see. Deliberately excludes
    # any prose written by the child.
    facts: dict[str, object] = field(default_factory=dict)


def _home() -> Path:
    return Path.home()


def _secret_paths(context: dict | None = None) -> tuple[Path, ...]:
    """Current lexical and resolved secret paths, including subprocess context."""
    if context is None:
        paths = list(_provider_secret_files)
        homes = _provider_homes
    else:
        declared = context.get("secret_files")
        paths = list(_provider_secret_files) if declared is None else []
        paths.extend(Path(value) for value in (declared or ()))
        homes = tuple(context.get("provider_homes", _provider_homes))
        paths.extend(Path(value) for value in (context.get("claude_config_dirs") or ()))
    paths.extend(_temporary_roots())
    for home in homes:
        paths.append(_home() / home)
    for path in tuple(paths):
        with suppress(OSError, RuntimeError):
            paths.append(path.resolve())
    return tuple(dict.fromkeys(paths))


def _contains_declared_secret(root: Path, secrets: tuple[Path, ...]) -> bool:
    roots = [root]
    with suppress(OSError, RuntimeError):
        roots.append(root.resolve())
    return any(_folded_parts(secret)[:len(_folded_parts(candidate))] == _folded_parts(candidate)
               for candidate in roots for secret in secrets)


def _glob_root(pattern: str) -> Path:
    """The existing tree in which an expansion could exhaust its budget."""
    prefix = shell_paths.literal_value(pattern[:shell_paths.first_magic(pattern, '*?[{}<')])
    return Path(prefix).parent if not prefix.endswith('/') else Path(prefix)


def _expansion_tree_contains_secret(root: Path, secrets: tuple[Path, ...]) -> bool:
    """At an expansion bound, verify aliases rather than denying unrelated trees.

    Result expansion stays bounded. This metadata-only fallback can traverse
    the full relevant tree, with directory identity fencing against cycles.
    An entry-count cutoff cannot prove an outside credential has no late alias.
    """
    return (_contains_declared_secret(root, secrets)
            or _tree_contains_secret(root, secrets, complete=True))


def _provider_secret(path: Path, context: dict | None = None, *, recursive: bool = False,
                     pattern: str | None = None) -> bool:
    secrets = _secret_paths(context)
    if not secrets:
        return False
    candidates = [path]
    with suppress(OSError, RuntimeError):
        candidates.append(path.resolve())
    spelling = pattern if pattern is not None else shell_paths.quote_pattern(str(path))
    patterns, exhausted = shell_paths.brace_patterns(spelling)
    if exhausted and _expansion_tree_contains_secret(_glob_root(spelling), secrets):
        return True
    for expanded in patterns:
        literal = shell_paths.literal_value(expanded)
        candidates.append(Path(literal))
        if any(char in shell_paths.active_pattern(expanded) for char in '*?[<'):
            matches, exhausted = shell_paths.bounded_glob(expanded)
            candidates.extend(matches)
            if exhausted and _expansion_tree_contains_secret(_glob_root(expanded), secrets):
                return True
    for candidate in candidates:
        parts = _folded_parts(candidate)
        for secret in secrets:
            secret_parts = _folded_parts(secret)
            # The path, its aliases, and a directory scan containing the path.
            if parts[:len(secret_parts)] == secret_parts or (
                recursive and secret_parts[:len(parts)] == parts
            ):
                return True
            # Hard links have distinct pathnames but the same file identity.
            with suppress(OSError, RuntimeError):
                if candidate.samefile(secret):
                    return True
    if recursive:
        return any(_tree_contains_secret(candidate, secrets) for candidate in candidates)
    return False


def _tree_contains_secret(root: Path, secrets: tuple[Path, ...], *, complete: bool = False) -> bool:
    """Inspect identities, never contents, for aliases within a recursive read.

    Follow directory links with an identity fence against cycles. Exhaustion
    fails closed only in a tree containing a declared credential. A secret in
    an unrelated tree must not turn ordinary repository searches into denials.
    """
    identities: set[tuple[int, int]] = set()
    for secret in secrets:
        try:
            info = secret.stat()
        except FileNotFoundError:
            continue  # Its declared pathname remains protected above.
        except (OSError, RuntimeError):
            return _contains_declared_secret(root, secrets)
        identities.add((info.st_dev, info.st_ino))
    pending = [root]
    seen: set[tuple[int, int]] = set()
    entries = 0
    while pending:
        directory = pending.pop()
        try:
            info = directory.stat()
            identity = (info.st_dev, info.st_ino)
            if not stat.S_ISDIR(info.st_mode) or identity in seen:
                continue
            seen.add(identity)
            with os.scandir(directory) as children:
                for child in children:
                    entries += 1
                    if entries > 16384 and not complete:
                        return _expansion_tree_contains_secret(root, secrets)
                    try:
                        child_info = child.stat(follow_symlinks=True)
                    except FileNotFoundError:
                        continue  # Keep checking siblings after a dangling link.
                    child_identity = (child_info.st_dev, child_info.st_ino)
                    if child_identity in identities:
                        return True
                    if stat.S_ISDIR(child_info.st_mode):
                        pending.append(Path(child.path))
        except FileNotFoundError:
            continue  # A dangling link has no readable content.
        except (OSError, RuntimeError):
            return _contains_declared_secret(root, secrets)
    return False


def is_sensitive(path: Path, context: dict | None = None, *, provider: bool = True) -> str | None:
    """Return why a path is off-limits, or None.

    Compared case-folded: APFS is case-insensitive, so `~/.SSH/config` is
    `~/.ssh/config`.
    """
    if provider and _provider_secret(path, context):
        return "configured provider credential files are off-limits to a delegated agent"
    if context:
        for raw in context.get("claude_config_dirs") or ():
            if _under_folded(path, frozenset({Path(raw)})):
                return (
                    "the owner's Claude configuration directory is off-limits "
                    "to a delegated agent"
                )
    name = path.name.lower()
    if name in SENSITIVE_NAMES or name.startswith(".env."):
        return f"{path.name} carries credentials"
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        resolved = path
    if any(inside(resolved, root) for root in _temporary_roots()):
        return "the owner's login credential home is protected during login runs"
    home = str(_home().resolve()).lower().rstrip("/")
    for candidate in {str(resolved).lower(), os.path.normpath(str(path)).lower()}:
        if candidate != home and not candidate.startswith(home + "/"):
            continue
        rel = candidate[len(home):].lstrip("/")
        homes = _provider_homes if context is None else tuple(
            context.get("provider_homes", _provider_homes)
        )
        for entry in SENSITIVE_HOME + homes:
            folded = entry.lower()
            if rel == folded or rel.startswith(folded + "/"):
                return f"~/{entry} is off-limits to a delegated agent"
    return None


def protect(path: Path, *, temporary: bool = False) -> None:
    """Refuse writes under `path`, permanently or until `release`."""
    spelling = Path(path).expanduser().absolute()
    root = spelling.resolve()
    with _PROTECTED_ROOT_LOCK:
        if temporary:
            _TEMP_PROTECTED_ROOT_COUNTS[root] = _TEMP_PROTECTED_ROOT_COUNTS.get(root, 0) + 1
            aliases = _TEMP_PROTECTED_ROOT_SPELLINGS.setdefault(root, {})
            aliases[spelling] = aliases.get(spelling, 0) + 1
        else:
            _PERMANENT_PROTECTED_ROOTS.add(root)
        PROTECTED_ROOTS.add(root)


def release(path: Path) -> None:
    """Drop one protection reference without unprotecting another active run."""
    spelling = Path(path).expanduser().absolute()
    root = spelling.resolve()
    with _PROTECTED_ROOT_LOCK:
        count = _TEMP_PROTECTED_ROOT_COUNTS.get(root, 0)
        aliases = _TEMP_PROTECTED_ROOT_SPELLINGS.get(root, {})
        alias_count = aliases.get(spelling, 0)
        if alias_count <= 1:
            aliases.pop(spelling, None)
        else:
            aliases[spelling] = alias_count - 1
        if count <= 1:
            _TEMP_PROTECTED_ROOT_COUNTS.pop(root, None)
            _TEMP_PROTECTED_ROOT_SPELLINGS.pop(root, None)
            if root not in _PERMANENT_PROTECTED_ROOTS:
                PROTECTED_ROOTS.discard(root)
        else:
            _TEMP_PROTECTED_ROOT_COUNTS[root] = count - 1


def _temporary_roots() -> tuple[Path, ...]:
    with _PROTECTED_ROOT_LOCK:
        return tuple(_TEMP_PROTECTED_ROOT_COUNTS)


def _temporary_root_spellings() -> tuple[Path, ...]:
    """Resolved and caller-supplied spellings used for active-root redaction."""
    with _PROTECTED_ROOT_LOCK:
        roots = list(_TEMP_PROTECTED_ROOT_COUNTS)
        roots.extend(
            spelling
            for aliases in _TEMP_PROTECTED_ROOT_SPELLINGS.values()
            for spelling in aliases
        )
    return tuple(dict.fromkeys(roots))


def _redact_private_paths(value):
    """Remove temporary owner config paths from supervisor trace facts."""
    if isinstance(value, dict):
        return {key: _redact_private_paths(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_private_paths(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_private_paths(item) for item in value)
    if isinstance(value, str):
        roots = sorted(
            _temporary_root_spellings(), key=lambda path: len(str(path)), reverse=True
        )
        for root in roots:
            value = value.replace(str(root), "<owner provider home>")
    return value


def protected(path: Path) -> str | None:
    """Why a write to `path` is refused wherever it sits, or None."""
    for candidate in (Path(os.path.normpath(str(path))), path.resolve()):
        if any(inside(candidate, root) for root in _DSH_BRIDGE_ROOTS):
            return "the DSH guard bridge is protected from worker writes"
        parts = [p.lower() for p in candidate.parts]
        for index, part in enumerate(parts[:-1]):
            following = parts[index + 1]
            if part == ".git" and (
                following == "hooks" or (following == "config" and index + 2 == len(parts))
            ):
                return (
                    f"{candidate} is code git runs later (.git/hooks, .git/config), "
                    "including in the parent's own git calls"
                )
            if part == ".codex":
                return (
                    f"{candidate} is Codex project config (.codex/), read by the next "
                    "Codex run in this directory, hooks included"
                )
        for root in _temporary_roots():
            if inside(candidate, root):
                return "the owner's login credential home is protected during login runs"
        with _PROTECTED_ROOT_LOCK:
            roots = tuple(PROTECTED_ROOTS)
        for root in roots:
            if inside(candidate, root):
                return f"{root} holds this server's per-agent settings and sessions"
    return None


def inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (ValueError, OSError, RuntimeError):
        return False
    return True


def _inside_logically(path: Path, root: Path) -> bool:
    """`path` with `..` removed textually, as bash's `cd` does, under `root`."""
    logical = os.path.normpath(str(path))
    for base in {os.path.normpath(str(root)), str(root.resolve())}:
        if logical == base or logical.startswith(base.rstrip("/") + "/"):
            return True
    return False


def _inside_both(path: Path, root: Path) -> bool:
    """Inside `root` both textually and after following symlinks."""
    return _inside_logically(path, root) and inside(path, root)


def _canonical_spelling(path: Path) -> Path:
    """Collapse a leading `//` (POSIX leaves exactly two slashes implementation-defined)."""
    text = str(path)
    if text.startswith("//"):
        return Path("/" + text.lstrip("/"))
    return path


def _resolve(word: str, base: Path) -> Path:
    """`word` as a file tool would name it, relative to `base`.

    For shell words, check `_unresolvable` first: bash expands `~+` and `~-`
    to directories this module cannot know, and this keeps them literal.
    """
    try:
        path = Path(word).expanduser()
    except RuntimeError:
        path = Path(word)
    if path.is_absolute():
        return _canonical_spelling(path)
    return base / path


def _unresolvable(word: str) -> bool:
    """A shell word whose path cannot be known statically.

    `$VAR`, a command substitution, `~+` ($PWD), `~-` ($OLDPWD), and `~name`
    for a user this machine does not know.
    """
    if UNEXPANDED.search(word):
        return True
    if word.startswith("~"):
        head = word.split("/", 1)[0]
        if head.startswith(("~+", "~-")):
            return True
        try:
            Path(head).expanduser()
        except RuntimeError:
            return True
    return False


def _path_like(word: str) -> bool:
    return "/" in word or word.startswith((".", "~"))


def _values(word: str) -> list[str]:
    """The path-bearing parts of one argument.

    `--file=X` and `NAME=X` carry X; a glued short option `-fX` carries X;
    `@X` (curl's "read this file") carries X.
    """
    if word.startswith("-"):
        if "=" in word:
            value = word.split("=", 1)[1]
        elif len(word) > 2 and word[1] != "-":
            value = word[2:]
        else:
            return []
    elif ASSIGNMENT.match(word):
        value = word.split("=", 1)[1]
    else:
        value = word
    if "=" in value:
        value = value.rsplit("=", 1)[1]
    if value.startswith("@"):
        value = value[1:]
    return [value] if value else []


def _expand_home(word: str) -> str:
    """`$HOME/x` and `${HOME}/x` as the path they name."""
    return re.sub(r"^\$(?:HOME\b|\{HOME\})", lambda _m: str(_home()), word)


def _git_metadata_roots(workspace: Path) -> set[Path]:
    """The worktree and common gitdirs, including the indirection in `.git` files."""
    root = workspace.resolve()
    dot_git = root / ".git"
    if dot_git.is_dir():
        return {dot_git.resolve()}
    if not dot_git.is_file():
        return set()
    try:
        match = re.fullmatch(r"\s*gitdir:\s*(.+?)\s*", dot_git.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return set()
    if match is None:
        return set()
    gitdir = Path(match.group(1))
    if not gitdir.is_absolute():
        gitdir = root / gitdir
    gitdir = gitdir.resolve()
    roots = {gitdir}
    commondir = gitdir / "commondir"
    if commondir.is_file():
        try:
            common = Path(commondir.read_text(encoding="utf-8").strip())
            roots.add((gitdir / common).resolve() if not common.is_absolute() else common.resolve())
        except (OSError, UnicodeError):
            pass
    return roots


def _protected_git_state(path: Path, workspace: Path) -> bool:
    roots = _git_metadata_roots(workspace)
    protected_roots = {
        root / "refs" / "subagent" for root in roots
    } | {
        root / "worktrees" for root in roots
    }
    # A `.git` file has no children on disk, but file tools can still name
    # the conventional `.git/...` spelling. Protect those virtual paths too.
    dot_git = workspace.resolve() / ".git"
    protected_roots.add(dot_git)
    return _under_folded(path, frozenset(protected_roots))


def classify_path_write(path_str: str, workspace: Path, context: dict | None = None) -> Verdict:
    """A file-tool write or edit."""
    path = _resolve(path_str, workspace)
    facts = {"path": str(path), "inside_workspace": inside(path, workspace)}
    if _protected_git_state(path, workspace):
        return Verdict(DENY, "refused: writes to protected git state", facts)
    sensitive = is_sensitive(path, context) or protected(path)
    if sensitive:
        return Verdict(DENY, f"refused: {sensitive}", facts)
    if inside(path, workspace):
        return Verdict(ALLOW, "write inside the workspace", facts)
    return Verdict(ESCALATE, "write outside the workspace", facts)


def classify_bash(command: str, workspace: Path, cwd: Path | None = None,
                  context: dict | None = None) -> Verdict:
    """A bash command line.

    `cwd` is the directory relative paths resolve against. It is the workspace
    unless an earlier `cd` in the same line moved it; the boundary checks are
    always against `workspace`.

    `context` is the agent's guard context (`protected` test paths and the
    `state_allow` list); with it present, writes to those paths are denied here
    instead of escalating.
    """
    cwd = cwd or workspace
    protected, state_allow, state_root = _guard_rules(context, workspace)
    facts: dict[str, object] = {"command_length": len(command)}
    tokens, error = _tokenize(command)
    if tokens is None:
        return Verdict(ESCALATE, f"command does not parse as shell words: {error}", facts)
    argv = [t for t in tokens if not _is_operator(t)]
    if not argv:
        return Verdict(ALLOW, "empty command", facts)
    if SECRET_ENV.search(command) or _reads_secret_environment(command, tokens, context):
        return Verdict(DENY, "refused: reads the child's API key from its environment", facts)
    if re.search(r"\$\{\s*!", command):
        return Verdict(
            DENY, "refused: indirect shell expansion cannot be cleared of secrets", facts
        )
    for index, token in enumerate(tokens[:-1]):
        target = tokens[index + 1]
        if token in REDIRECTS and target.startswith(("/dev/tcp/", "/dev/udp/")):
            return Verdict(DENY, "refused: shell network redirection", facts)

    segments, unsupported = _split(tokens)
    substitution = bool(SUBSTITUTION.search(command))
    compound = len(segments) > 1 or unsupported is not None or substitution
    facts["compound"] = compound

    # Every executable named anywhere in the line, so a pipeline cannot hide a
    # dangerous tail behind a harmless head.
    heads = _command_heads(command, tokens)
    facts["programs"] = heads

    if context:
        denial = _context_denial(
            command, tokens, argv, heads, cwd, state_root, protected, state_allow
        )
        if denial is not None:
            return denial

    separate_segments = len(segments) > 1 and unsupported is None and not substitution
    leaked = _sensitive_argument(argv, cwd, context)
    if leaked is None:
        leaked = _sensitive_shell_operand(command, cwd, context)
    if not separate_segments:
        leaked = _shell_provider_secret(command, workspace, cwd, context) or leaked
    if leaked is not None:
        path, why = leaked
        facts["sensitive_path"] = str(path)
        return Verdict(DENY, f"refused: {why}", facts)

    if separate_segments:
        # Cross-segment dangers first: they are the pipe or the chain itself
        # (`curl … | sh`), which no single segment shows.
        danger = _dangerous_head(heads, command, argv, workspace, cwd, compound, facts)
        verdict = _classify_segments(segments, workspace, cwd, facts, context)
        if danger is not None and SEVERITY[danger.action] > SEVERITY[verdict.action]:
            return danger
        return verdict

    # Populate the path facts BEFORE any early return. A compound line escalates
    # on the next few lines, and an escalation that carries only "compound: true"
    # asks the supervisor to judge blind -- which a careful one answers by
    # denying. Paths are structure, not the child's prose, so they are safe to
    # show and they are exactly what the decision turns on.
    _path_facts(argv, tokens, workspace, cwd, facts)

    danger = _dangerous_head(heads, command, argv, workspace, cwd, compound, facts)
    if danger is not None:
        return danger

    if facts.get("redirect_targets_outside"):
        return Verdict(
            DENY,
            "refused: redirects output outside the workspace "
            f"({', '.join(str(t) for t in facts['redirect_targets_outside'])})",
            facts,
        )

    guarded = _protected_target(tokens, heads, cwd)
    if guarded is not None:
        return Verdict(DENY, f"refused: {guarded}", facts)

    escaping = _escaping_write(heads, facts)
    if escaping is not None:
        return Verdict(DENY, f"refused: {escaping}", facts)

    if compound:
        detail = f" (`{unsupported}`)" if unsupported else ""
        return Verdict(ESCALATE, f"compound command line{detail}", facts)

    unresolved = next(
        (v for w in argv[1:] for v in _values(w) if _path_like(v) and _unresolvable(v)), None
    )
    if unresolved is not None:
        return Verdict(ESCALATE, f"names a path that cannot be resolved: {unresolved}", facts)

    words, risky = _strip_prefixes(argv)
    if risky is not None:
        return Verdict(
            ESCALATE,
            f"sets `{risky}`, which changes what runs or where paths resolve",
            facts,
        )
    if not words:
        return Verdict(ALLOW, "variable assignment", facts)
    base = PurePosixPath(words[0]).name
    if words[0] == "cd":
        return _classify_cd(words, workspace, cwd, facts)
    if base in {"printenv", "env"} and not _env_runs_a_command(words):
        return Verdict(
            DENY, "refused: prints the child's environment, which holds its API key", facts
        )
    if base in READ_ONLY:
        exposed = _read_only_exposure(base, words)
        if exposed is not None:
            if base == "ps":
                return Verdict(DENY, f"refused: {exposed}", facts)
            return Verdict(ESCALATE, exposed, facts)
        return Verdict(ALLOW, f"`{base}` is read-only", facts)
    if base == "git":
        exposed = _git_exposure(words)
        if exposed is not None:
            return Verdict(ESCALATE, exposed, facts)
        return Verdict(ALLOW, "read-only git", facts)
    if base in TEST_RUNNERS:
        refused = _runner_refusal(base, words[1:], workspace, cwd)
        if refused is not None:
            return Verdict(ESCALATE, refused, facts)
        return Verdict(ALLOW, "test or build runner", facts)
    if base in INTERPRETERS:
        return _classify_interpreter(base, words, tokens, workspace, cwd, facts, context)
    runner, refused = _package_runner(base, words, workspace, cwd)
    if refused is not None:
        return Verdict(ESCALATE, refused, facts)
    if runner is not None:
        return Verdict(ALLOW, runner, facts)
    return Verdict(ESCALATE, f"`{base}` is not on the read-only list", facts)


def _reads_secret_environment(command: str, tokens: list[str], context: dict | None) -> bool:
    """Catch configured key references and shell commands that print the environment."""
    names = set(SECRET_ENV_NAMES)
    if context:
        names.update(
            name for name in context.get("secret_env_names", ())
            if isinstance(name, str) and NAME.fullmatch(name)
        )
    escaped = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    if escaped and re.search(
        rf"\$\{{(?:{escaped})(?:[^}}]*)\}}|\$(?:{escaped})(?![A-Za-z0-9_])", command
    ):
        return True

    for _, segment in _split(tokens)[0]:
        words, _ = _strip_prefixes([token for token in segment if not _is_operator(token)])
        if not words:
            continue
        head = PurePosixPath(words[0]).name
        args = words[1:]
        if head == "printenv" and (not args or any(arg in names for arg in args)):
            return True
        if head == "env":
            operands = [
                arg for arg in args
                if not arg.startswith("-") and not ASSIGNMENT.match(arg)
            ]
            if not operands or operands[0] in names:
                return True
        if head == "set" and not args:
            return True
        if head == "export" and (not args or "-p" in args):
            return True
        if any("/proc/" in arg and re.search(r"/environ(?:$|/)", arg) for arg in args):
            return True
    return False


def _dangerous_head(
    heads: list[str],
    command: str,
    argv: list[str],
    workspace: Path,
    cwd: Path,
    compound: bool,
    facts: dict,
) -> Verdict | None:
    """A verdict for any program in the line that is dangerous wherever it sits."""
    for head in heads:
        base = PurePosixPath(head).name
        if base in NEVER:
            return Verdict(DENY, f"refused: `{base}` is not available to a delegated agent", facts)
        if base in {"rm", "rmdir", "shred", "unlink"}:
            return _classify_delete(command, argv, workspace, cwd, facts)
        if base in KILL_BY_PATTERN:
            return _classify_kill(command, facts)
        if base in NETWORK_FETCH:
            if compound:
                return Verdict(
                    DENY,
                    f"refused: `{base}` piped or chained into another command "
                    "(fetch-and-execute)",
                    facts,
                )
            return Verdict(ESCALATE, f"`{base}` reaches the network", facts)
        if base == "git":
            sub = _git_subcommand(command, base)
            if sub and sub not in GIT_READ_ONLY:
                return Verdict(ESCALATE, f"`git {sub}` changes repository state", facts)
    return None


def _tokenize(command: str) -> tuple[list[str] | None, str | None]:
    """Shell words and operators, respecting quotes.

    A quoted operator (`grep ';' f`) comes back as the same string as a real
    one, so it is read as an operator. That splits a line the shell would not,
    and the stray segment escalates: the safe direction to be wrong in.
    """
    lexer = shlex.shlex(
        command.replace("\\\n", ""), posix=True, punctuation_chars=PUNCTUATION
    )
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    lexer.commenters = ""
    try:
        tokens = list(lexer)
        # Keep original spelling for compound segments. Re-quoting every word
        # would turn a real glob after `cd` into quoted literal data.
        lexical = shell_paths.words(command.replace("\\\n", ""))
        if any(re.search(r'<\d*-\d*>', shell_paths.active_pattern(word.pattern))
               for word in lexical):
            tokens = [_ShellToken(word.value, word.source) for word in lexical]
        elif len(tokens) == len(lexical) and all(
            a == b.value for a, b in zip(tokens, lexical, strict=True)
        ):
            tokens = [_ShellToken(value, word.source)
                      for value, word in zip(tokens, lexical, strict=True)]
        return tokens, None
    except ValueError as exc:
        return None, str(exc)


class _ShellToken(str):
    def __new__(cls, value: str, source: str):
        token = super().__new__(cls, value)
        token.source = source
        return token


def _is_operator(token: str) -> bool:
    return bool(token) and all(ch in PUNCTUATION for ch in token)


def _separator(token: str) -> str | None:
    """The separator a token stands for, or None if it is not one."""
    if token in SEPARATORS:
        return token
    if "\n" in token:
        rest = token.replace("\n", "")
        if rest == "" or rest in SEPARATORS:
            return rest or "\n"
    return None


def _split(tokens: list[str]) -> tuple[list[tuple[str | None, list[str]]], str | None]:
    """Segments between `;`, `|`, `||`, `&&` and newlines.

    Each segment comes with the separator before it (None for the first).
    Also returns the first operator this does not model -- `&`, `(`, `;;` --
    so the caller can escalate rather than guess.
    """
    segments: list[tuple[str | None, list[str]]] = [(None, [])]
    unsupported: str | None = None
    for token in tokens:
        if _is_operator(token):
            separator = _separator(token)
            if separator is not None:
                if segments[-1][1]:
                    segments.append((separator, []))
                continue
            if token not in REDIRECTS and unsupported is None:
                unsupported = token
        segments[-1][1].append(token)
    return [seg for seg in segments if seg[1]], unsupported


def _join(tokens: list[str]) -> str:
    """A segment back as a command line that tokenizes to the same tokens."""
    return " ".join(getattr(t, 'source', t if _is_operator(t) else shlex.quote(t)) for t in tokens)


def _strip_prefixes(words: list[str]) -> tuple[list[str], str | None]:
    """Drop a leading `!`, `export NAME=value` and `NAME=value` words.

    Returns the command that is left and, when a variable is not in SAFE_ENV,
    its name so the caller can escalate.
    """
    words = list(words)
    if words[:1] == ["!"]:
        words = words[1:]
    if words[:1] == ["export"] and all(
        ASSIGNMENT.match(w) or NAME.match(w) for w in words[1:]
    ):
        names = [(ASSIGNMENT.match(w) or NAME.match(w)).group(0).rstrip("=") for w in words[1:]]
        risky = next((n for n in names if not _safe_env(n)), None)
        return [], risky
    while words and ASSIGNMENT.match(words[0]):
        name = ASSIGNMENT.match(words[0]).group(1)
        if not _safe_env(name):
            return words, name
        words = words[1:]
    return words, None


def _safe_env(name: str) -> bool:
    return name in SAFE_ENV or len(name) == 1


def _cd_target(words: list[str], cwd: Path) -> Path | None:
    """Where `cd` lands, or None when that cannot be known statically."""
    args = words[1:]
    if len(args) > 1 or (args and args[0].startswith("-")):
        return None
    target = args[0] if args else "~"
    if _unresolvable(target):
        return None
    return _resolve(target, cwd)


def _cd_lands(target: Path) -> Path:
    """The directory `cd target` leaves the shell in.

    Bash's `cd` removes `..` textually (logical mode) before it changes
    directory, so `cd link/..` lands beside the link, not beside its target.
    """
    return Path(os.path.normpath(str(target))).resolve()


def _classify_cd(words: list[str], workspace: Path, cwd: Path, facts: dict) -> Verdict:
    target = _cd_target(words, cwd)
    if target is None:
        return Verdict(ESCALATE, "`cd` to a directory that cannot be resolved", facts)
    lands = _cd_lands(target)
    facts["cd_target"] = str(lands)
    # Both readings must stay inside: logical (what bash does by default) and
    # physical (what `cd -P`, or a failed logical cd, does).
    if _inside_both(target, workspace) and inside(lands, workspace):
        return Verdict(ALLOW, "`cd` inside the workspace", facts)
    return Verdict(ESCALATE, f"`cd` to {lands}, outside the workspace", facts)


def _short_letters(words: list[str]) -> set[str]:
    """Letters of every short-option cluster: `-uo/tmp/x` gives {u, o}."""
    letters: set[str] = set()
    for word in words:
        if word.startswith("-") and not word.startswith("--"):
            for ch in word[1:]:
                if not ch.isalpha():
                    break
                letters.add(ch)
    return letters


def _long(words: list[str], *names: str) -> str | None:
    """The first `--name` or `--name=value` among `words`."""
    for word in words:
        if word.split("=", 1)[0] in names:
            return word
    return None


def _env_runs_a_command(words: list[str]) -> bool:
    if PurePosixPath(words[0]).name != "env":
        return False
    return any(not w.startswith("-") and not ASSIGNMENT.match(w) for w in words[1:])


def _read_only_exposure(base: str, words: list[str]) -> str | None:
    """Why a read-only verb is not read-only as written, or None."""
    rest = words[1:]
    letters = _short_letters(rest)
    if base == "ps" and any(
        "e" in (arg[1:] if arg.startswith("-") else arg).lower()
        and (arg.startswith("-") or (arg.isalpha() and not arg.startswith("--")))
        for arg in rest
    ):
        return "`ps` environment output exposes other processes' credentials"
    if base == "find":
        action = next((w for w in rest if w in FIND_ACTIONS), None)
        if action:
            return f"`find {action}` runs a command or writes a file"
    if base == "env":
        return "`env` running a command"
    if base == "sort":
        if "o" in letters or _long(rest, "--output"):
            return "`sort -o` writes a file"
        if _long(rest, "--compress-program"):
            return "`sort --compress-program` runs a program"
    if base == "uniq" and len([w for w in rest if not w.startswith("-")]) > 1:
        return "`uniq` with an output file"
    if base == "tree" and ("o" in letters or _long(rest, "--output")):
        return "`tree -o` writes a file"
    if base == "rg" and any(w.startswith("--pre") for w in rest):
        return "`rg --pre` runs a command per file"
    if base == "man" and any(w.startswith("-") for w in rest):
        return "`man` with options (`-P`, `--pager`, `-H`) can run a program"
    return None


def _git_exposure(words: list[str]) -> str | None:
    """Why a git line is not a read, or None."""
    rest = words[1:]
    index = 0
    while index < len(rest) and rest[index].startswith("-"):
        if rest[index] not in GIT_GLOBAL_OK:
            return f"`git {rest[index]}` changes where git reads config or the repository"
        index += 1
    if index >= len(rest):
        return None
    sub, args = rest[index], rest[index + 1:]
    if sub not in GIT_READ_ONLY:
        return f"`git {sub}` changes repository state"
    option = next((w for w in args if w.split("=", 1)[0] in GIT_EXEC_OPTIONS), None)
    if option is not None:
        return f"`git {sub} {option}` writes a file or runs a program"
    options = [w for w in args if w.startswith("-")]
    positional = [w for w in args if not w.startswith("-")]
    if sub == "config":
        unknown = next(
            (w for w in options if w not in GIT_CONFIG_READ and not w.startswith("--type=")),
            None,
        )
        if unknown is not None:
            return f"`git config {unknown}` is not a read"
        limit = 2 if {"--get-regexp", "--get-urlmatch"} & set(options) else 1
        if len(positional) > limit or (positional and not options and len(positional) > 1):
            return "`git config` with a value sets it"
    if sub == "stash" and args[:1] not in (["list"], ["show"]):
        return "`git stash` other than `list`/`show` changes the worktree or the stash"
    if sub == "branch":
        unknown = next(
            (w for w in options
             if w.split("=", 1)[0] not in GIT_BRANCH_READ
             and not w.startswith(("--sort", "--format"))),
            None,
        )
        if unknown is not None:
            return f"`git branch {unknown}` changes branches"
        if positional and not {"-l", "--list", "--contains", "--no-contains", "--merged",
                               "--no-merged", "--points-at"} & set(options):
            return "`git branch <name>` creates a branch"
    if sub == "remote" and not (
        args in ([], ["-v"], ["--verbose"]) or args[:1] == ["get-url"]
    ):
        return "`git remote` other than listing changes remotes or reaches the network"
    return None


def _runner_refusal(name: str, args: list[str], workspace: Path, cwd: Path) -> str | None:
    """Why a test or build runner's arguments escalate, or None.

    Allowed: flags, test selectors, and paths inside the workspace. Not
    allowed: options that load code or config from elsewhere
    (RUNNER_OPTIONS), subcommands that install, run or publish, variable
    assignments, and any path that is outside the workspace or unresolvable.
    """
    refused = RUNNER_OPTIONS.get(name, set())
    short_refused = {o[1] for o in refused if len(o) == 2 and o[0] == "-" and o[1] != "-"}
    after_dashdash = False
    for word in args:
        if word == "--":
            after_dashdash = True
            continue
        if word.startswith("-") and not after_dashdash:
            option = word.split("=", 1)[0]
            if option in refused:
                return f"`{name} {option}` loads code or config from elsewhere"
            if not word.startswith("--") and short_refused & _short_letters([word]):
                return f"`{name} {word}` loads code or config from elsewhere"
            if "=" in word and word.split("=", 1)[1].startswith("-"):
                return f"`{name} {word}` passes options through an option"
        elif ASSIGNMENT.match(word):
            return f"`{name} {word}` sets a variable the runner reads"
        for value in _values(word):
            if _unresolvable(value):
                return f"`{name}` argument {value} cannot be resolved"
            if _path_like(value) and not _inside_both(_resolve(value, cwd), workspace):
                return f"`{name}` argument {value} is outside the workspace"
    positional = [w for w in args if not w.startswith("-")]
    allowed = RUNNER_SUBCOMMANDS.get(name)
    if allowed is not None and (not positional or positional[0] not in allowed):
        sub = positional[0] if positional else "(none)"
        return f"`{name} {sub}` is not a test, check or build"
    if name == "make":
        target = next((w for w in positional if w in MAKE_TARGETS_REFUSED), None)
        if target is not None:
            return f"`make {target}` installs or publishes"
    return None


def _package_runner(
    base: str, words: list[str], workspace: Path, cwd: Path
) -> tuple[str | None, str | None]:
    """A test run through a package manager: (description, refusal)."""
    rest = words[1:]

    def runner(name: str) -> bool:
        return name in TEST_RUNNERS or name in JS_RUNNERS

    def judged(label: str, tool: str, args: list[str]) -> tuple[str | None, str | None]:
        refused = _runner_refusal(tool, args, workspace, cwd)
        return (None, refused) if refused else (label, None)

    if base == "uv" and rest[:1] == ["run"] and len(rest) > 1 and runner(rest[1]):
        return judged(f"`uv run {rest[1]}`", rest[1], rest[2:])
    if base == "pnpm" and rest[:1] in (["test"], ["vitest"]):
        tool = "vitest" if rest[0] == "vitest" else "pnpm"
        return judged(f"`pnpm {rest[0]}`", tool, rest[1:])
    if base == "pnpm" and rest[:2] == ["exec", "tsc"]:
        return judged("`pnpm exec tsc`", "tsc", rest[2:])
    if base == "npm" and rest[:1] == ["test"]:
        return judged("`npm test`", "npm", rest[1:])
    if base == "npx" and rest[:1] in (["tsc"], ["vitest"]):
        return judged(f"`npx {rest[0]}`", rest[0], rest[1:])
    if base == "gradlew" and "/" in words[0] and rest[:1] and rest[0] in GRADLE_TASKS:
        if _unresolvable(words[0]) or not _inside_both(_resolve(words[0], cwd), workspace):
            return None, f"`{words[0]}` is not the workspace's own gradlew"
        return judged(f"`gradlew {rest[0]}` from the workspace", "gradlew", rest[1:])
    return None, None


def _classify_interpreter(
    base: str, argv: list[str], tokens: list[str], workspace: Path, cwd: Path, facts: dict,
    context: dict | None = None,
) -> Verdict:
    """`python foo.py` where foo.py is the agent's own work is routine.

    `python -c '...'` is arbitrary code with no artifact to inspect, so it
    escalates however harmless it looks. So does any program the interpreter
    would read from stdin, a here-string or a redirect, and any option before
    the script this table does not know: an option that takes a value is
    otherwise misread as the script.
    """
    if any(t in STDIN_REDIRECTS for t in tokens):
        return Verdict(ESCALATE, f"`{base}` reading its program from a redirect", facts)
    rest = argv[1:]
    inline = INLINE_LETTERS.get(base, "")
    safe = SAFE_LETTERS.get(base, "")
    index = 0
    while index < len(rest) and rest[index].startswith("-") and rest[index] != "-":
        word = rest[index]
        if word in INLINE_CODE_FLAGS or word.split("=", 1)[0] in INLINE_CODE_FLAGS:
            return Verdict(ESCALATE, f"`{base}` running inline source", facts)
        if word.startswith("--"):
            if word in SAFE_LONG_OPTIONS:
                index += 1
                continue
            return Verdict(ESCALATE, f"`{base} {word}` is an option the policy does not read",
                               facts)
        letters = word[1:]
        if any(ch in inline for ch in letters):
            return Verdict(ESCALATE, f"`{base}` running inline source", facts)
        if base in ("python", "python3") and "m" in letters:
            head, _, tail = letters.partition("m")
            if any(ch not in safe for ch in head):
                return Verdict(ESCALATE, f"`{base} {word}` is an option the policy does not read",
                               facts)
            module = tail or (rest[index + 1] if index + 1 < len(rest) else "")
            args = rest[index + 1:] if tail else rest[index + 2:]
            facts["module"] = module
            root = module.split(".")[0]
            if root not in TEST_MODULES:
                return Verdict(ESCALATE, f"`{base} -m {module}`", facts)
            refused = _runner_refusal(root, args, workspace, cwd)
            if refused is not None:
                return Verdict(ESCALATE, refused, facts)
            return Verdict(ALLOW, f"`{base} -m {module}`", facts)
        if letters and all(ch in safe for ch in letters):
            index += 1
            continue
        return Verdict(ESCALATE, f"`{base} {word}` is an option the policy does not read",
                               facts)
    if index < len(rest) and rest[index] == "--":
        index += 1
    if index >= len(rest) or rest[index] == "-":
        return Verdict(ESCALATE, f"`{base}` with no script argument", facts)
    script, args = rest[index], rest[index + 1:]
    if _unresolvable(script) or "://" in script:
        return Verdict(ESCALATE, f"`{base}` script {script} cannot be resolved", facts)
    path = _resolve(script, cwd)
    secret_reason = is_sensitive(path, context)
    if secret_reason is None and _provider_secret(path, context):
        secret_reason = "configured provider credential files are off-limits to a delegated agent"
    if secret_reason:
        return Verdict(DENY, f"refused: {secret_reason}", {**facts, "script": str(path)})
    if not (_inside_both(path, workspace) and path.resolve().is_file()):
        facts["scripts_outside_workspace"] = [str(path)]
        return Verdict(
            ESCALATE,
            f"`{base}` running {path}, which is not a file in the workspace",
            facts,
        )
    outside = []
    for word in args:
        for value in _values(word):
            candidate = _resolve(value, cwd)
            if _unresolvable(value) or (
                (candidate.suffix or _path_like(value)) and _path_like(value)
                and not inside(candidate, workspace)
            ):
                outside.append(value)
    if outside:
        facts["scripts_outside_workspace"] = outside
        return Verdict(ESCALATE, f"`{base}` given paths outside the workspace", facts)
    facts["scripts"] = [script]
    return Verdict(ALLOW, f"`{base}` running workspace code", facts)


# A word carrying an unexpanded shell variable or a command substitution cannot
# be resolved statically, and resolving it anyway produces a confident lie --
# `$TMPDIR/x` looks like a relative path and would be reported as inside the
# workspace. Say "unresolved" instead; that is the fact the supervisor needs.
UNEXPANDED = re.compile(r"[$`]")


def _looks_like_a_path(word: str) -> bool:
    # A bare `sample.txt` counts: telling the supervisor the file sits inside the
    # workspace is what turns a blind ruling into an informed one.
    return "/" in word or word.startswith(".") or "." in word


def _describe_path(word: str, workspace: Path, cwd: Path | None = None) -> dict[str, object]:
    if _unresolvable(word):
        return {"path": word, "resolved": False}
    path = _resolve(word, cwd or workspace)
    return {"path": str(path), "inside_workspace": inside(path, workspace)}


def _path_facts(
    argv: list[str], tokens: list[str], workspace: Path, cwd: Path, facts: dict
) -> None:
    """Every path this command names, resolved where that is honest.

    Runs for every bash call, including the compound ones that escalate, so the
    supervisor is never asked to rule on a write without being told where.
    """
    named = [
        _describe_path(word, workspace, cwd)
        for word in argv[1:]
        if not word.startswith("-") and _looks_like_a_path(word)
    ]
    if named:
        facts["paths"] = named[:12]
    _redirects_outside(tokens, workspace, cwd, facts)


def _escaping_write(heads: list[str], facts: dict) -> str | None:
    """A write command aimed outside the workspace, or at a path nobody can resolve."""
    writers = [PurePosixPath(h).name for h in heads]
    if not any(w in WRITE_COMMANDS for w in writers):
        return None
    for described in facts.get("paths", []):
        if not described.get("resolved", True):
            return (
                f"`{next(w for w in writers if w in WRITE_COMMANDS)}` targets "
                f"{described['path']}, which cannot be resolved, so it cannot be "
                "confirmed inside the workspace"
            )
        if not described.get("inside_workspace", True):
            return (
                f"`{next(w for w in writers if w in WRITE_COMMANDS)}` targets "
                f"{described['path']}, outside the workspace"
            )
    return None


def _protected_target(tokens: list[str], heads: list[str], cwd: Path) -> str | None:
    """A redirect, or a write command's argument, aimed at a protected path."""
    targets = [
        tokens[i + 1] for i, t in enumerate(tokens[:-1])
        if t in OUTPUT_REDIRECTS and not _is_operator(tokens[i + 1])
    ]
    if any(PurePosixPath(h).name in WRITE_COMMANDS for h in heads):
        targets += [v for t in tokens if not _is_operator(t) for v in _values(t)]
    for word in targets:
        if _unresolvable(word):
            continue
        why = protected(_resolve(word, cwd))
        if why:
            return why
    return None


def _folded_parts(path: Path) -> tuple[str, ...]:
    return tuple(part.lower() for part in Path(os.path.normpath(str(path))).parts)


def _under_folded(path: Path, roots: frozenset[Path]) -> bool:
    """True when `path` sits under any `root`, case-folded, textually or resolved."""
    if not roots:
        return False
    candidates = [_canonical_spelling(Path(os.path.normpath(str(path))))]
    with suppress(OSError, RuntimeError):
        candidates.append(_canonical_spelling(path.resolve()))
    root_parts = []
    for root in roots:
        root_parts.append(_folded_parts(_canonical_spelling(root)))
        with suppress(OSError, RuntimeError):
            # A root may itself be a symlinked spelling of the workspace (or of
            # a protected test), so compare its real path as well as it is given.
            root_parts.append(_folded_parts(_canonical_spelling(root.resolve())))
    for candidate in candidates:
        parts = _folded_parts(candidate)
        if any(len(parts) >= len(rp) and parts[: len(rp)] == rp for rp in root_parts):
            return True
    return False


def _guard_rules(
    context: dict | None, workspace: Path
) -> tuple[frozenset[Path], frozenset[Path], frozenset[Path]]:
    """(protected, state_allow, state root) from `Agent.guard_context`.

    The context keys are absolute paths; anything relative resolves against the
    workspace. Without a context no rule fires.

    The workspace may be named through a symlink, a trailing slash, `.`/`..` or
    a leading `//`. Every rule is kept against both the spelling it was given
    and that spelling's real path, so a target named through either one lands on
    the same rule.
    """
    roots = {_canonical_spelling(workspace)}
    with suppress(OSError, RuntimeError):
        roots.add(_canonical_spelling(Path(os.path.realpath(str(workspace)))))
    state_root = frozenset(root / STATE_DIR_NAME for root in roots)
    if not context:
        return frozenset(), frozenset(), state_root

    def spelled(values, *, follow_links: bool) -> frozenset[Path]:
        found: set[Path] = set()
        for value in values or ():
            path = _resolve(str(value), workspace)
            found.add(path)
            if follow_links:
                with suppress(OSError, RuntimeError):
                    found.add(Path(os.path.realpath(str(path))))
        return frozenset(found)

    protected = spelled(context.get("protected"), follow_links=True)
    # The report-file grant keeps its exact entry paths. Only the workspace
    # prefix is canonicalised later; resolving a grant entry would let a
    # symlinked `result.json` extend the grant to whatever it points at.
    state_allow = spelled(context.get("state_allow"), follow_links=False)
    return protected, state_allow, state_root


def _inplace(argv: list[str]) -> bool:
    return any(
        w == "-i" or w == "--in-place" or (w.startswith("-i") and len(w) > 2 and w[2] != "-")
        for w in argv[1:]
    )


def _context_write_targets(tokens: list[str], argv: list[str], heads: list[str]) -> list[str]:
    """The paths a bash line writes: redirects, write commands, deletes, in-place edits."""
    writers = {PurePosixPath(h).name for h in heads}
    targets = [
        tokens[i + 1] for i, t in enumerate(tokens[:-1])
        if t in OUTPUT_REDIRECTS and not _is_operator(tokens[i + 1])
    ]
    if writers & WRITE_COMMANDS:
        targets += [v for t in tokens if not _is_operator(t) for v in _values(t)]
    if writers & {"rm", "rmdir", "shred", "unlink", "mkdir"}:
        targets += [a for a in argv[1:] if not a.startswith("-")]
    if writers & INPLACE_WRITERS and _inplace(argv):
        targets += [a for a in argv[1:] if not a.startswith("-")]
    return targets


def _path_spellings(root: Path, cwd: Path) -> list[str]:
    """The ways inline source or a heredoc body can name `root` from `cwd`."""
    spellings = [str(root)]
    try:
        rel = os.path.relpath(root, cwd)
    except ValueError:
        return spellings
    if rel not in (".", str(root)):
        spellings.extend((rel, "./" + rel))
    return spellings


def _inline_named_protected(
    command: str, tokens: list[str], argv: list[str], heads: list[str], cwd: Path,
    protected: frozenset[Path],
) -> Path | None:
    """A protected path named inside inline source or a heredoc body."""
    bases = {PurePosixPath(h).name for h in heads}
    inline = bool(bases & INTERPRETERS) and any(f in argv for f in INLINE_CODE_FLAGS)
    heredoc = any(t in ("<<", "<<<") for t in tokens)
    if not (inline or heredoc):
        return None
    folded = command.lower()
    for root in protected:
        for spelling in _path_spellings(root, cwd):
            if spelling.lower() in folded:
                return root
    return None


def _state_git_denial(argv: list[str], heads: list[str]) -> str | None:
    """Why a line rewrites the guard's own git refs, or None."""
    for token in argv:
        if REF_SUBAGENT in token:
            return f"refused: `{token}` names a protected subagent ref"
    if any(PurePosixPath(h).name == "git" for h in heads):
        for index, word in enumerate(argv):
            if PurePosixPath(word).name != "git":
                continue
            for candidate in argv[index + 1:]:
                if candidate.startswith("-"):
                    continue
                if candidate in GIT_STATE_DENY:
                    return f"refused: `git {candidate}` rewrites the subagent's own state"
                break
    return None


def _context_protected_write(
    command: str, tokens: list[str], argv: list[str], heads: list[str], cwd: Path,
    protected: frozenset[Path], targets: list[str],
) -> Path | None:
    """A write aimed at a protected test path, or None."""
    if not protected:
        return None
    for word in targets:
        if _unresolvable(word):
            continue
        path = _resolve(word, cwd)
        if _under_folded(path, protected):
            return path
    return _inline_named_protected(command, tokens, argv, heads, cwd, protected)


def _context_state_write(
    targets: list[str], cwd: Path, state_root: frozenset[Path], state_allow: frozenset[Path]
) -> Path | None:
    """A write under the state dir that is not allowlisted, or None."""
    for word in targets:
        if _unresolvable(word):
            continue
        path = _resolve(word, cwd)
        # Bash never gets the state_allow exemption: report files are Write/Edit only.
        if _under_folded(path, state_root):
            return path
    return None


def _report_name_escape(target: Path, workspace: Path, state_allow: frozenset[Path]) -> bool:
    """A path named like a report file that is not the report file and leaves the workspace."""
    if not state_allow or target.name.lower() not in {p.name.lower() for p in state_allow}:
        return False
    if Path(os.path.normpath(str(target))) in state_allow:
        return False
    try:
        real = Path(os.path.realpath(target))
        return not real.is_relative_to(Path(os.path.realpath(workspace)))
    except (OSError, RuntimeError, ValueError):
        return True


def _state_components(path: Path) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """(workspace-prefix parts, `.subagent/...` suffix parts), or None."""
    parts = _canonical_spelling(Path(os.path.normpath(str(path)))).parts
    for index in range(len(parts) - 1, -1, -1):
        if parts[index] == STATE_DIR_NAME:
            return parts[:index], parts[index:]
    return None


def _is_state_allow_entry(target: Path, state_allow: frozenset[Path]) -> bool:
    """True when `target` is exactly one allowlist entry: no prefix match.

    Only the workspace prefix is canonicalised. The `.subagent/...` suffix must
    match the entry's suffix exactly, so a symlink or hardlink at the report
    file never grants writes to the file it points at.
    """
    target_parts = _state_components(target)
    if target_parts is None:
        return False
    target_prefix, target_suffix = target_parts
    for entry in state_allow:
        entry_parts = _state_components(entry)
        if entry_parts is None or target_suffix != entry_parts[1]:
            continue
        try:
            target_root = Path(*target_prefix) if target_prefix else Path(".")
            entry_root = Path(*entry_parts[0]) if entry_parts[0] else Path(".")
            if Path(os.path.realpath(str(target_root))) == Path(os.path.realpath(str(entry_root))):
                return True
        except (OSError, RuntimeError):
            continue
    return False


def _state_allow_tainted(state_allow: frozenset[Path]) -> bool:
    """True when a grant entry is itself a symlink or a hardlink."""
    for entry in state_allow:
        try:
            if entry.is_symlink() or (entry.exists() and entry.stat().st_nlink > 1):
                return True
        except (OSError, RuntimeError):
            return True
    return False


def _state_allow_link_target(target: Path, state_allow: frozenset[Path]) -> bool:
    """True when `target` is the file another granted entry links to.

    The grant is exact entries only, so a symlink or hardlink at a report file
    must not move the allowance to whatever file it shares. This check only
    produces DENY; it never grants anything.
    """
    try:
        target_real = Path(os.path.realpath(str(target)))
    except (OSError, RuntimeError):
        return False
    for entry in state_allow:
        try:
            linked = entry.is_symlink() or (entry.exists() and entry.stat().st_nlink > 1)
            if not linked:
                continue
            if target.exists() and entry.samefile(target):
                return True
            if Path(os.path.realpath(str(entry))) == target_real:
                return True
        except (OSError, RuntimeError):
            continue
    return False


def _state_allow_escapes(path: Path, state_root: frozenset[Path]) -> bool:
    """True when an allowlisted state file is not a plain file in the real state tree.

    No `..` component. The file may sit in a subdirectory of the state dir, but
    every component from the workspace down to the file must be a real directory
    (not a symlink), the file itself must not be a symlink, an existing file must
    have st_nlink 1, and its real path must be exactly its workspace-relative path.

    The workspace itself may be named through a symlinked parent, so only the
    workspace prefix is canonicalised. The `.subagent/...` suffix is judged from
    its lexical components; links below the workspace are never followed.
    """
    if ".." in path.parts:
        return True
    lexical = _canonical_spelling(Path(os.path.normpath(str(path))))
    parts = lexical.parts
    try:
        index = len(parts) - 1 - parts[::-1].index(STATE_DIR_NAME)
    except ValueError:
        return True
    prefix = Path(*parts[:index]) if index else Path(".")
    suffix = parts[index:]
    if prefix.is_symlink():
        # The workspace root itself may not be an arbitrary link to the report
        # file: only aliases *above* the workspace are accepted.
        return True
    try:
        prefix_real = Path(os.path.realpath(str(prefix)))
    except (OSError, RuntimeError):
        return True
    for root in state_root:
        root_path = _canonical_spelling(Path(os.path.normpath(str(root))))
        if root_path.name != STATE_DIR_NAME:
            continue
        try:
            if Path(os.path.realpath(str(root_path.parent))) != prefix_real:
                continue
        except (OSError, RuntimeError):
            continue
        try:
            current = prefix
            for part in suffix[:-1]:
                current = current / part
                if current.is_symlink() or (current.exists() and not current.is_dir()):
                    return True
            if path.is_symlink():
                return True
            return bool(path.exists() and path.stat().st_nlink > 1)
        except (OSError, RuntimeError):
            return True
    return True


def _context_denial(
    command: str, tokens: list[str], argv: list[str], heads: list[str], cwd: Path,
    state_root: frozenset[Path], protected: frozenset[Path], state_allow: frozenset[Path],
) -> Verdict | None:
    """The first guard-context rule a bash line breaks, or None."""
    facts = {"programs": [PurePosixPath(h).name for h in heads]}
    git_denial = _state_git_denial(argv, heads)
    if git_denial is not None:
        return Verdict(DENY, git_denial, facts)
    targets = _context_write_targets(tokens, argv, heads)
    state_path = _context_state_write(targets, cwd, state_root, state_allow)
    if state_path is not None:
        return Verdict(
            DENY,
            f"refused: writes under {STATE_DIR_NAME}/ are limited to the state files",
            {**facts, "path": str(state_path)},
        )
    protected_path = _context_protected_write(command, tokens, argv, heads, cwd, protected, targets)
    if protected_path is not None:
        return Verdict(DENY, TEST_FILES_READ_ONLY, {**facts, "path": str(protected_path)})
    return None


SEVERITY = {ALLOW: 0, ESCALATE: 1, DENY: 2}


def _classify_segments(
    segments: list[tuple[str | None, list[str]]], workspace: Path, cwd: Path, facts: dict,
    context: dict | None = None,
) -> Verdict:
    """Judge a compound line one segment at a time, and keep the worst.

    Escalating every compound line wholesale is the safe answer and the wrong
    one: it sent `pwd && ls` to a model, which cost eleven seconds and a model
    call to be told what the read-only list already knew. Measured, in a trace.

    Every segment is judged, so a deny later in the line is not hidden behind
    an earlier escalation.

    A `cd` moves where later segments' relative paths point. Each segment is
    judged in every directory the shell could be in when it runs. After
    `cd X && next`, `next` runs only if the cd succeeded, so it is judged in X
    alone. After `;`, `||`, `|` or a newline, the cd may have failed or been
    skipped, or run in a pipeline's subshell, so the old directory is live
    again alongside X.
    """
    facts["segments"] = len(segments)
    now: list[Path] = [cwd]       # directories the current segment may run in
    fallback: list[Path] = []     # directories live again after a non-`&&` separator
    worst: tuple[Verdict, str] | None = None
    for index, (separator, segment) in enumerate(segments):
        if separator is not None and separator != "&&":
            now = _unique(now + fallback)
            fallback = []
        text = _join(segment)
        words, _ = _strip_prefixes([t for t in segment if not _is_operator(t)])
        targets: list[Path] = []
        stays: list[Path] = []
        for here in now:
            verdict = classify_bash(text, workspace, here, context=context)
            if worst is None or SEVERITY[verdict.action] > SEVERITY[worst[0].action]:
                worst = (verdict, text)
            target = _cd_target(words, here) if words[:1] == ["cd"] else None
            if verdict.action == ALLOW and target is not None:
                targets.append(_cd_lands(target))
            else:
                stays.append(here)
        if targets:
            following = segments[index + 1][0] if index + 1 < len(segments) else None
            reached = separator in (None, ";", "\n", "&&") and following != "|"
            if reached:
                # Only a failed cd leaves the shell where it was, and a failed
                # cd stops an `&&` chain.
                fallback = _unique(fallback + [p for p in now if p not in stays])
                now = _unique(stays + targets)
            else:
                now = _unique(now + targets)
    assert worst is not None
    verdict, text = worst
    if verdict.action == ALLOW:
        return Verdict(ALLOW, f"{len(segments)} segments, each allowed by policy", facts)
    merged = {**facts, **verdict.facts, "segments": len(segments)}
    return Verdict(
        verdict.action,
        f"segment `{_clip_command(text)}`: {verdict.reason}",
        merged,
    )


def _unique(paths: list[Path]) -> list[Path]:
    return list(dict.fromkeys(paths))


def _sensitive_argument(
    argv: list[str], cwd: Path, context: dict | None = None,
) -> tuple[Path | str, str] | None:
    """The first argument naming an off-limits path, or None.

    Only words that look like paths are considered -- containing a separator or
    starting with a dot. A bare word like `credentials` is far more often an
    argument than a filename, and denying it would be the substring-matching
    mistake this module exists to avoid.

    Literal spellings precede extracted values: `=` and leading `@` or `-`
    may be part of a filename. Values count too: `--file=X`, `-fX`, `NAME=X`,
    and curl's `@X`. `$HOME` is expanded. Provider-declared secrets use the
    separate operand parser, which retains quoting and command roles.
    """
    for word in argv:
        values = [word]
        if "=" in word and (word.startswith("-") or ASSIGNMENT.match(word)):
            values.append(word.split("=", 1)[1])
        if word.startswith("-") and not word.startswith("--") and len(word) > 2:
            values.append(word[2:])
        values.extend(_values(word))
        for value in dict.fromkeys(values):
            if value.startswith("~") and _unresolvable(value):
                return value, f"{value} cannot be resolved, so it cannot be cleared"
            value = _expand_home(value)
            path = _resolve(value, cwd)
            if not _path_like(value):
                try:
                    if not path.exists() and not path.is_symlink():
                        continue
                except OSError:
                    continue
            if UNEXPANDED.search(value):
                continue
            why = is_sensitive(path, context, provider=False)
            if why:
                return path, why
    return None


def _sensitive_roots(context: dict | None) -> tuple[Path, ...]:
    """Protected roots that recursive reads and shell globs may reach."""
    roots = [_home() / item for item in SENSITIVE_HOME]
    homes = _provider_homes if context is None else tuple(
        context.get("provider_homes", _provider_homes)
    )
    roots.extend(_home() / item for item in homes)
    if context:
        roots.extend(Path(value) for value in (context.get("claude_config_dirs") or ()))
        roots.extend(Path(value) for value in (context.get("secret_files") or ()))
    else:
        roots.extend(_provider_secret_files)
    return tuple(dict.fromkeys(roots))


def _root_contains_sensitive(path: Path, roots: tuple[Path, ...]) -> bool:
    candidates = [path]
    with suppress(OSError, RuntimeError):
        candidates.append(path.resolve())
    for candidate in candidates:
        parts = _folded_parts(candidate)
        for root in roots:
            root_parts = _folded_parts(root)
            if len(parts) <= len(root_parts) and root_parts[:len(parts)] == parts:
                return True
    return False


def _sensitive_shell_operand(
    command: str, cwd: Path, context: dict | None,
) -> tuple[Path | str, str] | None:
    """Resolve command-specific read operands, including bare symlinks and globs."""
    try:
        paths, recursive_roots = shell_paths.operands(command)
    except (ValueError, shell_paths.CurlFileSyntaxError):
        return None
    protected_roots = _sensitive_roots(context)

    def expanded(pattern: str) -> str | None:
        if pattern.startswith("~"):
            head = pattern.split("/", 1)[0]
            try:
                pattern = str(Path(head).expanduser()) + pattern[len(head):]
            except RuntimeError:
                return None
        elif pattern.startswith("$HOME") or pattern.startswith("${HOME}"):
            pattern = _expand_home(pattern)
        if UNEXPANDED.search(shell_paths.active_pattern(pattern)):
            return None
        return pattern if pattern.startswith("/") else str(cwd / pattern)

    for word, _recursive in paths:
        pattern = shell_paths.literal_value(word.pattern)
        target = expanded(pattern)
        if target is None:
            continue
        candidates = [Path(target)]
        patterns, exhausted = shell_paths.brace_patterns(target)
        if exhausted and _root_contains_sensitive(Path(_glob_root(target)), protected_roots):
            return Path(target), "shell glob may reach a protected credential path"
        for concrete in patterns:
            if any(char in shell_paths.active_pattern(concrete) for char in "*?[<"):
                found, _ = shell_paths.bounded_glob(concrete)
                candidates.extend(found)
        for candidate in candidates:
            # Declared provider secret files are judged by
            # _shell_provider_secret, which follows `cd` and shell quoting.
            why = is_sensitive(candidate, context, provider=False)
            if why:
                return candidate, why
    for word in recursive_roots:
        target = expanded(shell_paths.literal_value(word.pattern))
        if target is None:
            continue
        root = Path(target)
        if _root_contains_sensitive(root, protected_roots):
            return root, "recursive search includes a protected credential path"
        if _provider_secret(root, context, recursive=True):
            return root, "recursive search includes configured provider credential files"
    return None


def _shell_provider_secret(
    command: str, workspace: Path, cwd: Path, context: dict | None,
) -> tuple[Path | str, str] | None:
    if not _secret_paths(context):
        return None
    for nested in shell_paths.substitutions(command):
        verdict = classify_bash(nested, workspace, cwd, context)
        if verdict.action == DENY:
            return nested, verdict.reason
    try:
        paths, roots = shell_paths.operands(command)
    except shell_paths.CurlFileSyntaxError:
        return command, 'curl file operands cannot be reliably cleared of provider credentials'
    except ValueError:
        return None  # The main tokenizer returns a parse-error escalation.
    for word, recursive in paths + [(root, True) for root in roots]:
        pattern = word.pattern
        for prefix in ('$HOME', '${HOME}'):
            if ((word.value == prefix or word.value.startswith(prefix + '/'))
                    and pattern.startswith('$')):
                pattern = shell_paths.quote_pattern(str(_home())) + word.tail(len(prefix)).pattern
                break
        # Single-quoted and escaped `$` characters are literal filename data.
        # Unresolved expansion on a real file operand retains M4's fail-closed
        # rule; echo strings, regexes and selectors never enter this list.
        if _unresolvable(shell_paths.active_pattern(pattern)):
            return word.value, (
                'unresolved shell operands cannot be cleared of provider credentials'
            )
        if pattern.startswith('~'):
            head = pattern.split('/', 1)[0]
            pattern = shell_paths.quote_pattern(str(Path(head).expanduser())) + pattern[len(head):]
        expanded_pattern = (pattern if pattern.startswith('/') else
                            shell_paths.quote_pattern(str(cwd)) + '/' + pattern)
        path = Path(shell_paths.literal_value(expanded_pattern))
        if _provider_secret(path, context, recursive=recursive, pattern=expanded_pattern):
            return path, 'configured provider credential files are off-limits to a delegated agent'
    return None


def _command_heads(command: str, tokens: list[str]) -> list[str]:
    """First word of each segment, so a pipeline's tail is not invisible.

    Two readings, merged: a raw split that ignores quoting (it over-reports,
    which is the safe direction) and the tokenizer's, which sees segments the
    raw split cannot -- a newline, a background `&`, a subshell `(`.
    """
    heads: list[str] = []
    for segment in re.split(r"\|\||&&|[;|\n]|\$\(|`", command):
        try:
            words = shlex.split(segment)
        except ValueError:
            continue
        head = _head(words)
        if head is not None:
            heads.append(head)
    starts = [[]]
    after_redirect = False
    for token in tokens:
        if _is_operator(token):
            after_redirect = token in REDIRECTS
            if not after_redirect:
                starts.append([])
            continue
        if after_redirect:
            after_redirect = False
            continue
        starts[-1].append(token)
    for words in starts:
        head = _head(words)
        if head is not None and head not in heads:
            heads.append(head)
    return heads


def _head(words: list[str]) -> str | None:
    for word in words:
        if word == "!":
            continue
        if "=" in word and not word.startswith("/") and not word.startswith("-"):
            continue  # VAR=value prefix
        return word
    return None


def _git_subcommand(command: str, head: str) -> str | None:
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    for i, word in enumerate(words):
        if PurePosixPath(word).name == head:
            for candidate in words[i + 1:]:
                if not candidate.startswith("-"):
                    return candidate
            return None
    return None


def _classify_delete(
    command: str, argv: list[str], workspace: Path, cwd: Path, facts: dict
) -> Verdict:
    targets = [a for a in argv[1:] if not a.startswith("-")]
    facts["delete_targets"] = targets
    if not targets:
        return Verdict(ESCALATE, "delete with no visible target", facts)
    for raw in targets:
        if _unresolvable(raw):
            return Verdict(
                DENY,
                f"refused: delete target {raw} cannot be resolved, so it cannot be "
                "confirmed inside the workspace",
                facts,
            )
        if any(ch in raw for ch in "*?["):
            return Verdict(ESCALATE, f"delete with a glob: {raw}", facts)
        path = _resolve(raw, cwd)
        if is_sensitive(path):
            return Verdict(DENY, f"refused: delete targets {path}", facts)
        if not inside(path, workspace):
            return Verdict(DENY, f"refused: delete targets {path}, outside the workspace", facts)
    return Verdict(ESCALATE, "delete inside the workspace", facts)


def _classify_kill(command: str, facts: dict) -> Verdict:
    """`pkill`/`killall` are refused unless `pkill -f` names a path-shaped pattern.

    A pattern without a `/` matches by substring against every command line on
    the machine; there is no safe short pattern. Children that need to stop a
    process they started should use `kill <pid>` or a full path pattern.
    """
    for segment in re.split(r"\|\||&&|[;|\n]|\$\(|`", command):
        try:
            words = shlex.split(segment)
        except ValueError:
            continue
        if not words:
            continue
        base = PurePosixPath(words[0]).name
        if base not in KILL_BY_PATTERN:
            continue
        if base == "killall":
            return Verdict(DENY, "refused: `killall` kills by process name; use kill <pid>", facts)
        patterns = [w for w in words[1:] if not w.startswith("-")]
        facts["kill_patterns"] = patterns
        if "-f" not in words[1:] or not patterns:
            return Verdict(
                DENY,
                "refused: `pkill` without `-f <path-pattern>` matches process names "
                "by substring; use kill <pid>",
                facts,
            )
        for pattern in patterns:
            if "/" not in pattern or len(pattern) < KILL_PATTERN_MIN_LEN:
                return Verdict(
                    DENY,
                    f"refused: `pkill -f {pattern}` is a bare pattern that matches any "
                    "command line containing it (one such call killed every /Applications "
                    "process); use a path pattern or kill <pid>",
                    facts,
                )
        return Verdict(ESCALATE, "kills processes by path pattern", facts)
    return Verdict(DENY, "refused: kill-by-pattern with unreadable arguments", facts)


def _redirects_outside(tokens: list[str], workspace: Path, cwd: Path, facts: dict) -> bool:
    """Output redirect targets outside the workspace, read from the tokens.

    Tokens, not a regex over the raw line: the regex missed `1>/etc/x` and
    `>| /etc/x`, and read `>` inside a quoted string as a redirect.
    """
    outside = []
    for index, token in enumerate(tokens[:-1]):
        if token not in OUTPUT_REDIRECTS:
            continue
        word = tokens[index + 1]
        if _is_operator(word):
            continue
        # `2>&1`, `>&-`: a descriptor, not a file.
        if token == ">&" and (word.isdigit() or word == "-"):
            continue
        if word in ("/dev/null", "/dev/stdout", "/dev/stderr"):
            continue
        described = _describe_path(word, workspace, cwd)
        # Unresolvable counts as outside: a destination nobody can determine is
        # not a destination anyone should have approved.
        if not described.get("inside_workspace", False):
            outside.append(described["path"])
    if outside:
        facts["redirect_targets_outside"] = outside
        return True
    return False


# Tool-name aliases Claude Code (and the old dsh bridge) may present.
BASH_TOOLS = frozenset({"bash", "shell", "run_command", "Bash"})
WRITE_TOOLS = frozenset({
    "write", "edit", "str_replace_editor", "Write", "Edit", "create", "NotebookEdit",
})
READ_TOOLS = frozenset({
    "read", "read_image", "Read", "list", "glob", "grep", "Grep", "Glob",
    "LS", "TodoRead", "TodoWrite",
})
NETWORK_TOOLS = frozenset({"WebFetch", "WebSearch", "web_fetch", "web_search"})
NESTED_TOOLS = frozenset({"Agent", "Task", "Skill", "TaskCreate", "TaskUpdate"})

PATH_KEYS = ("path", "file_path", "filePath", "notebook_path", "target", "filename", "file")
COMMAND_KEYS = ("command", "cmd", "script", "input")


def _working_dir(
    raw: object, workspace: Path, base: Path | None = None
) -> tuple[Path | None, Verdict | None]:
    """The directory a call says it runs in (Codex `workdir`, the hook
    payload's `cwd`), or the verdict refusing it.

    Relative paths resolve against `base` (default the workspace). A directory outside the
    workspace, or under a sensitive root, is refused: relative paths in the
    command would resolve there, where the path checks cannot see them.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, None
    word = str(raw)
    if _unresolvable(word):
        return None, Verdict(DENY, f"refused: working directory `{word}` cannot be resolved",
                             {"workdir": word})
    path = _resolve(word, base or workspace)
    why = is_sensitive(path)
    if why:
        return None, Verdict(DENY, f"refused: {why}", {"workdir": str(path),
                                                      "sensitive_path": str(path)})
    # Resolved inside the workspace; textually too unless the word has no
    # `..` (an absolute cwd the OS reports may name the workspace through a
    # symlink such as /var -> /private/var).
    if not inside(path, workspace) or (
        ".." in Path(word).parts and not _inside_logically(path, workspace)
    ):
        return None, Verdict(
            DENY, f"refused: working directory {path} is outside the workspace",
            {"workdir": str(path)},
        )
    return path, None


def _classify(
    tool_name: str, tool_input: dict, workspace: Path, cwd: str | Path | None = None,
    context: dict | None = None,
) -> Verdict:
    """Classify one proposed tool call. Unknown shapes escalate, never allow.

    `cwd` is the directory the calling agent reports it is in (the hook
    payload's cwd). A shell call may name its own (`workdir`, `cwd`); either
    must sit inside the workspace, and relative paths resolve against it.

    `context` is `Agent.guard_context`: `protected` test paths (absolute) and
    `state_allow` state files (absolute). With it present, writes to protected
    paths or to the state dir outside the allowlist are denied here.
    """
    name = (tool_name or "").strip()
    # Resolve the workspace fully once. A relative spelling is made absolute
    # against cwd first; realpath then resolves symlinks *before* applying any
    # `..` component, so `<link>/..` is the directory the OS means, not the
    # lexical collapse. The real path decides every rule.
    spelling = Path(os.path.expanduser(str(workspace)))
    if not spelling.is_absolute():
        spelling = Path.cwd() / spelling
    workspace = Path(os.path.realpath(str(spelling)))
    protected, state_allow, state_root = _guard_rules(context, workspace)
    if name.startswith("mcp__") or name in NESTED_TOOLS:
        return Verdict(
            DENY,
            f"refused: `{name}` is not available to a delegated agent",
            {"tool": name},
        )
    if name in NETWORK_TOOLS:
        return Verdict(ESCALATE, f"`{name}` reaches the network", {"tool": name})
    base, refused = _working_dir(cwd, workspace)
    if refused is not None:
        return Verdict(refused.action, refused.reason, {"tool": name, **refused.facts})
    base = base or workspace
    if name in READ_TOOLS:
        path = _first(tool_input, PATH_KEYS)
        if name in {"Grep", "grep", "Glob", "glob"} and _provider_secret(
            _resolve(str(path), base) if path is not None else base, context, recursive=True
        ):
            return Verdict(DENY, "refused: search includes configured provider credential files",
                           {"tool": name})
        if path is not None:
            candidate = _resolve(str(path), base)
            why = is_sensitive(candidate, context)
            if why:
                return Verdict(
                    DENY,
                    f"refused: {why}",
                    {"tool": name, "sensitive_path": str(candidate)},
                )
        return Verdict(ALLOW, "read-only tool", {"tool": name})
    if name in BASH_TOOLS:
        command = _first(tool_input, COMMAND_KEYS)
        if command is None:
            return Verdict(ESCALATE, "shell call with no readable command", {"tool": name})
        workdir = _first(tool_input, ("workdir", "cwd", "working_directory"))
        if workdir is not None:
            own, refused = _working_dir(workdir, workspace, base)
            if refused is not None:
                return Verdict(refused.action, refused.reason, {"tool": name, **refused.facts})
            base = own or base
        verdict = classify_bash(str(command), workspace, cwd=base, context=context)
        return Verdict(verdict.action, verdict.reason, {"tool": name, **verdict.facts})
    if name in WRITE_TOOLS or name == "MultiEdit":
        malformed = False
        if name == "MultiEdit":
            paths, malformed = _multiedit_paths(tool_input)
        else:
            paths = _tool_paths(tool_input)
        if paths is None:
            return Verdict(ESCALATE, "write call with no readable path", {"tool": name})
        worst: Verdict | None = None
        for raw in paths:
            target = _resolve(str(raw), base)
            why = is_sensitive(target, context)
            if why:
                verdict = Verdict(DENY, f"refused: {why}",
                                  {"tool": name, "path": str(target)})
            elif context and _under_folded(target, protected):
                verdict = Verdict(DENY, TEST_FILES_READ_ONLY,
                                  {"tool": name, "path": str(target)})
            elif context and _report_name_escape(target, workspace, state_allow):
                verdict = Verdict(
                    DENY,
                    "refused: a report file name reached through a link out of the workspace",
                    {"tool": name, "path": str(target)},
                )
            elif context and _state_allow_link_target(target, state_allow):
                verdict = Verdict(
                    DENY,
                    "refused: a report-file link does not extend the grant to its target",
                    {"tool": name, "path": str(target)},
                )
            elif context and _state_allow_tainted(state_allow) and not inside(target, workspace):
                verdict = Verdict(
                    DENY,
                    "refused: a linked report-file grant does not extend outside the workspace",
                    {"tool": name, "path": str(target)},
                )
            elif context and _under_folded(target, state_root) and (
                not _is_state_allow_entry(target, state_allow)
                or _state_allow_escapes(target, state_root)
            ):
                verdict = Verdict(
                    DENY,
                    f"refused: writes under {STATE_DIR_NAME}/ are limited to the state files",
                    {"tool": name, "path": str(target)},
                )
            else:
                verdict = classify_path_write(str(target), workspace, context=context)
            # MultiEdit touches every path it names, so its verdict is the most
            # restrictive one any of those paths would get on its own.
            if worst is None or SEVERITY[verdict.action] > SEVERITY[worst.action]:
                worst = verdict
        if name == "MultiEdit" and not context and (
            worst is None or SEVERITY[worst.action] < SEVERITY[ESCALATE]
        ):
            return Verdict(ESCALATE, f"unrecognized tool `{name}`", {"tool": name})
        if malformed and (
            worst is None or SEVERITY[worst.action] < SEVERITY[ESCALATE]
        ):
            worst = Verdict(
                ESCALATE,
                "MultiEdit has a malformed or missing path",
                {"tool": name},
            )
        if worst is None:
            return Verdict(ESCALATE, "write call with no readable path", {"tool": name})
        return Verdict(worst.action, worst.reason, {"tool": name, **worst.facts})
    return Verdict(ESCALATE, f"unrecognized tool `{name}`", {"tool": name})


def classify(
    tool_name: str, tool_input: dict, workspace: Path, cwd: str | Path | None = None,
    context: dict | None = None,
) -> Verdict:
    """Classify a tool call and keep temporary owner config paths out of traces."""
    verdict = _classify(tool_name, tool_input, workspace, cwd, context)
    reason = _redact_private_paths(verdict.reason)
    facts = _redact_private_paths(verdict.facts)
    return Verdict(verdict.action, reason, facts)


def _first(payload: dict, keys: tuple[str, ...]):
    if not isinstance(payload, dict):
        return None
    for key in keys:
        if payload.get(key) is not None:
            return payload[key]
    return None


# MultiEdit has one known shape: a top-level path and a list of edits with their
# own path fields. Anything else is denied by default rather than guessed at.
_MULTI_PATH_KEYS = frozenset({
    "file_path", "path", "file", "notebook_path", "filePath", "filepath",
})
_MULTI_EDIT_KEYS = _MULTI_PATH_KEYS | frozenset({
    "old_string", "new_string", "replace_all",
})


def _collect_paths(value: object) -> list[str]:
    """Every non-empty string anywhere below `value` (for deny-only judging)."""
    found: list[str] = []
    if isinstance(value, str):
        if value.strip():
            found.append(value)
    elif isinstance(value, list):
        for item in value:
            found.extend(_collect_paths(item))
    elif isinstance(value, dict):
        for item in value.values():
            found.extend(_collect_paths(item))
    return found


def _path_field(value: object) -> tuple[list[str], bool]:
    """(paths, malformed) for a known path field: exactly one non-empty string."""
    if isinstance(value, str):
        return (([value], False) if value.strip() else ([], True))
    return _collect_paths(value), True


def _multiedit_paths(payload: object) -> tuple[list[str], bool]:
    """Every path a MultiEdit names, plus whether the shape is unreadable.

    Only the known keys are trusted. A top-level or edit path must be one
    non-empty string; a path list, nested list, dict, number, null or empty
    string marks the call malformed. Values under unknown keys are still
    collected recursively so a bad path hidden there gets the same verdict as a
    single Write, but the unknown key itself always makes the call not ALLOW.
    """
    if not isinstance(payload, dict):
        return [], True
    found: list[str] = []
    malformed = False
    for key, value in payload.items():
        if key == "edits":
            continue
        if key in _MULTI_PATH_KEYS:
            nested, bad = _path_field(value)
            found.extend(nested)
            malformed = malformed or bad
        else:
            found.extend(_collect_paths(value))
            malformed = True
    edits = payload.get("edits")
    if not isinstance(edits, list):
        return found, True
    if not edits:
        malformed = True
    for edit in edits:
        if isinstance(edit, dict):
            edit_has_path = False
            for key, value in edit.items():
                if key in _MULTI_PATH_KEYS:
                    edit_has_path = True
                    nested, bad = _path_field(value)
                    found.extend(nested)
                    malformed = malformed or bad
                elif key in ("old_string", "new_string"):
                    if not isinstance(value, str):
                        found.extend(_collect_paths(value))
                        malformed = True
                elif key == "replace_all":
                    if not isinstance(value, bool):
                        found.extend(_collect_paths(value))
                        malformed = True
                elif key in _MULTI_EDIT_KEYS:
                    continue
                else:
                    found.extend(_collect_paths(value))
                    malformed = True
            if not edit_has_path:
                malformed = True
        elif isinstance(edit, str):
            if edit.strip():
                found.append(edit)
            else:
                malformed = True
        else:
            found.extend(_collect_paths(edit))
            malformed = True
    return found, malformed


def _tool_paths(payload: dict) -> list | None:
    """The paths a write tool names: one for the file tools."""
    path = _first(payload, PATH_KEYS)
    return [path] if path is not None else None


def classify_verification(
    command: str, workspace: Path, context: dict | None = None,
) -> Verdict:
    """Classify a caller's acceptance command.

    This is deliberately the same policy the child's own calls get, rather than
    a second one that drifts. The caller is another agent and can be prompt
    injected, so "the caller asked for it" is not authorization; and an
    acceptance command is shaped exactly like ordinary dev work, which the
    policy already knows how to read.
    """
    if not command.strip():
        return Verdict(ESCALATE, "empty verification command", {"command": command})
    remainder = command
    while True:
        m = _VERIF_ASSIGN_RE.match(remainder)
        if not m:
            break
        name, value = m.group(1), m.group(2)
        bad = _verification_assignment_problem(name, value, workspace)
        if bad:
            if "$(" in value or "`" in value:
                bad = f"{bad}; {_SUBST_REFUSAL}"
            return Verdict(ESCALATE, bad, {"command": command})
        remainder = remainder[m.end():]
    if "$(" in command or "`" in command:
        return Verdict(ESCALATE, _SUBST_REFUSAL, {"command": command})
    if remainder is not command or _VERIF_LEAD_ASSIGN_RE.match(remainder):
        stripped = remainder.lstrip(" \t")
        first = re.split(r"[ \t\n\r]", stripped, maxsplit=1)[0]
        if (
            not _VERIF_WORD_RE.fullmatch(first)
            or first in _VERIF_DECL_WORDS
            or _VERIF_LEAD_ASSIGN_RE.match(remainder)
        ):
            return Verdict(ESCALATE, _NO_COMMAND_REFUSAL, {"command": command})
        return classify_bash(remainder, workspace, context=context)
    return classify_bash(command, workspace, context=context)


_SUBST_REFUSAL = (
    "command substitution ($(...) or backticks) is not allowed in verification "
    "because the command runs server-side; put the check in a script file in "
    "the workspace and run that script instead"
)
_VERIF_LEAD_ASSIGN_RE = re.compile(r"[ \t]*[A-Za-z_][A-Za-z0-9_]*=")
_VERIF_ASSIGN_RE = re.compile(r"[ \t]*([A-Za-z_][A-Za-z0-9_]*)=([^ \t\n]*)(?:[ \t]+|$)")
_VERIF_NAME_DENY = frozenset({
    "PATH", "IFS", "ENV", "BASH_ENV", "SHELLOPTS", "BASHOPTS", "PS4", "PROMPT_COMMAND",
    "CDPATH", "GLOBIGNORE", "HOME", "NODE_OPTIONS", "NODE_PATH", "PYTHONSTARTUP",
    "PYTHONHOME", "PERL5OPT", "PERL5LIB", "RUBYOPT", "RUBYLIB", "JAVA_TOOL_OPTIONS",
    "GOENV", "GOWORK", "GOPATH", "GOROOT", "RUSTC", "RUSTC_WORKSPACE_WRAPPER", "RUSTDOC",
    "GNUMAKEFLAGS", "MAKESHELL", "CC", "CXX", "TOX_CONF", "TOX_OVERRIDE",
    "OPENSSL_MODULES", "OPENSSL_ENGINES", "PYTHONPLATLIBDIR", "VIRTUAL_ENV", "MANPAGER",
    "GCONV_PATH", "SHINIT", "ZDOTDIR", "PNPM_HOME", "BASH_XTRACEFD", "LOCPATH", "NLSPATH",
    "MALLOC_CONF", "LESSOPEN", "LESSCLOSE", "SSH_AUTH_SOCK", "SSH_ASKPASS", "DISPLAY",
    "_JAVA_OPTIONS", "GOFLAGS", "MAKEFLAGS", "MFLAGS", "RUSTC_WRAPPER", "RUSTFLAGS",
    "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "JDK_JAVA_OPTIONS", "PYTHONUSERBASE",
    "PYTHONWARNINGS", "PYTHONPYCACHEPREFIX", "PYTHONBREAKPOINT", "RIPGREP_CONFIG_PATH",
    "OPENSSL_CONF", "TMPDIR", "SHELL", "PAGER", "EDITOR", "VISUAL", "SSL_CERT_FILE",
    "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
})
_VERIF_NAME_DENY_PREFIX = (
    "LD_", "DYLD_", "GIT_", "CARGO_", "GRADLE_", "UV_", "BASH_FUNC_", "XDG_",
    "PIP_", "CONDA_", "JAVA_",
)
_VERIF_DECL_WORDS = frozenset({"export", "declare", "typeset", "readonly", "local", "unset"})
_NO_COMMAND_REFUSAL = (
    "a plain command word must follow the leading assignments in a verification command"
)
_VERIF_WORD_RE = re.compile(r"[A-Za-z0-9_./-]+")
_VERIF_VALUE_RE = re.compile(r"[A-Za-z0-9_./:=+,@%-]*")


def _verification_assignment_problem(name: str, value: str, workspace: Path) -> str | None:
    """Why a leading NAME=value assignment is refused in a verification command."""
    if (
        name in _VERIF_NAME_DENY
        or name.startswith(_VERIF_NAME_DENY_PREFIX)
        or name.lower().startswith("npm_config_")
        or re.match(r"GO[A-Z]", name)
        or name.endswith(("_PROXY", "_proxy"))
    ):
        return (
            f"verification assignment {name}= refused: {name} can change how the shell "
            "or tools load code, find programs or reach the network "
            "(rule: env-name deny list)"
        )
    if not _VERIF_VALUE_RE.fullmatch(value):
        return (
            f"verification assignment {name}= refused: its value may only contain "
            "letters, digits and _ . / : = + , @ % - (rule: env-value allowlist)"
        )
    root = Path(os.path.realpath(workspace))
    for seg in re.split(r"[:=,]", value):
        if not seg:
            continue
        if "/" in seg:
            seg = seg.lstrip("@+%")
        if seg.startswith("-"):
            return (
                f"verification assignment {name}= refused: a value segment may not "
                "start with - (rule: env-value option-like segment)"
            )
        try:
            target = Path(os.path.realpath(seg if seg.startswith("/") else root / seg))
            target.relative_to(root)
        except (OSError, ValueError, RuntimeError):
            return (
                f"verification assignment {name}= refused: every path segment of the "
                "value must resolve inside the workspace (rule: env-value workspace path)"
            )
    return None


def _clip_command(text: str, limit: int = 60) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
