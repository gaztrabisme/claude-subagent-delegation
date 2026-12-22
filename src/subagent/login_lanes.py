"""Contained login lanes (v2.1): codex and agy (Gemini) on the owner's subscription logins.

Codex (shape C1 of the login spike): the worker container runs codex with a custom provider
whose base URL is the slot gateway and whose key is the per-slot placeholder token. It has no
auth.json. The host BridgeProxy route below reads `access_token` and `account_id` from the
owner's auth.json at request time, in the proxy process only, and injects them. It allows one
call, POST /backend-api/codex/responses, forwarded to chatgpt.com. The proxy never refreshes
the token: the host codex CLI owns refresh, so there is exactly one refresher.

agy (token copy, owner's choice): agy has no base-URL override in login mode, so the worker
holds its own login. The owner logs in once into a per-lane volume (scripts/agy_login_prep.sh);
each run mounts that volume read-only and copies it into the tmpfs HOME. Egress is a CONNECT
allowlist on the slot gateway: cloudcode-pa.googleapis.com and oauth2.googleapis.com only.
The worker can read that token. Copy-out refuses a file, name or symlink target that carries it
raw, and verification output and traces are redacted; an encoded copy (base64, split) is not
caught. That is the accepted residual of token copy: the grant is lane-only and revocable.
"""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .bridge_proxy import Route

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .config import Settings
    from .container_driver import Harness
    from .providers.base import ProviderConfig
    from .vm import RunResult, VmConfig

# --- codex ---------------------------------------------------------------------------------

CODEX_IMAGE = "subagent-codex:v1"
CODEX_UPSTREAM = "https://chatgpt.com"
CODEX_RESPONSES = r"/backend-api/codex/responses"
CODEX_ENV_ROLE = "codex"
# Reserved per request until the stream's usage settles it.
CODEX_DEFAULT_MAX_TOKENS = 32_000
CODEX_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": "/tmp/codex-home",
    "LANG": "C.UTF-8",
    "TERM": "dumb",
}
_AUTH_MAX_BYTES = 1 << 20
_CODEX_VALUE_RE = re.compile(r"[A-Za-z0-9._~+/=-]{1,16384}")


class LoginAuthError(Exception):
    """The login file cannot give the headers. Messages never quote what was read."""


def is_codex_lane(cfg: ProviderConfig) -> bool:
    """A codex provider that runs contained: only with an explicit `isolation = "container"`."""
    return cfg.driver == "codex" and cfg.extra.get("isolation") == "container"


def codex_auth_headers(path: Path) -> dict[str, str]:
    """The two headers the ChatGPT backend needs, read from auth.json now."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise LoginAuthError("codex auth file is missing or unreadable") from None
    if len(raw) > _AUTH_MAX_BYTES:
        raise LoginAuthError("codex auth file is too large")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise LoginAuthError("codex auth file is not JSON") from None
    tokens = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(tokens, dict):
        raise LoginAuthError("codex auth file has no tokens")
    access = tokens.get("access_token")
    account = tokens.get("account_id")
    if not isinstance(access, str) or not _CODEX_VALUE_RE.fullmatch(access):
        raise LoginAuthError("codex auth file has no usable access_token")
    if not isinstance(account, str) or not _CODEX_VALUE_RE.fullmatch(account):
        raise LoginAuthError("codex auth file has no usable account_id")
    return {"Authorization": f"Bearer {access}", "chatgpt-account-id": account}


def codex_route_for(auth_path: Path) -> Route:
    return Route(
        name="codex",
        upstream_base=CODEX_UPSTREAM,
        allow=[("POST", CODEX_RESPONSES, frozenset())],
        inject_headers={},
        default_max_tokens=CODEX_DEFAULT_MAX_TOKENS,
        header_provider=functools.partial(codex_auth_headers, Path(auth_path)),
    )


def codex_route(cfg: ProviderConfig) -> Route:
    """The route over the owner's auth.json (CODEX_HOME or ~/.codex, read per request)."""
    from .providers.codex import source_codex_home

    return codex_route_for(source_codex_home() / "auth.json")


def codex_argv(
    cfg: ProviderConfig,
    settings: Settings | None,
    prompt: str,
    model: str | None,
    *,
    resume: str | None = None,
    max_steps: int | None = None,
) -> list[str]:
    """`subagent-codex` (in the image) writes the C1 config from its env, then runs codex.

    A container run starts with an empty CODEX_HOME, so there is no session to resume:
    `resume` is ignored and a follow-up starts a fresh thread.
    """
    argv = [
        "subagent-codex", "exec", "--json", "--skip-git-repo-check",
        "--dangerously-bypass-approvals-and-sandbox", "-C", "/workspace",
    ]
    chosen = model or cfg.model
    if chosen:
        argv.extend(["-m", chosen])
    if cfg.effort:
        argv.extend(["-c", f"model_reasoning_effort={json.dumps(cfg.effort)}"])
    argv.extend(["--", prompt])
    return argv


def codex_env(cfg: ProviderConfig, settings: Settings | None) -> dict[str, str]:
    return dict(CODEX_ENV)


def codex_image(cfg: ProviderConfig, vm_config: VmConfig | None) -> str:
    return cfg.extra.get("worker_image") or CODEX_IMAGE


def codex_parse_events(result: RunResult) -> list[dict[str, Any]]:
    """codex --json lines through the host translator; an unfinished turn is an error."""
    from .providers.codex import Translator

    translator = Translator()
    events: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if isinstance(raw, dict):
            events.extend(translator.feed(raw))
    if result.timed_out:
        end = translator.failure("container worker timed out")
        end["error"] = "container worker timed out"
        end["error_kind"] = "cli_error"
        events.append(end)
    elif not translator.terminal:
        tail = (result.stderr or "").strip()[-800:]
        events.append(translator.failure(
            f"codex exited {result.exit_code} without finishing the turn: {tail}".strip()))
    return events


# --- agy (Gemini) token copy -----------------------------------------------------------------

AGY_LOGIN_ENV_ROLE = "gemini-login"
AGY_LOGIN_MOUNT = "/run/subagent-login"
AGY_LOGIN_HOSTS = ("cloudcode-pa.googleapis.com", "oauth2.googleapis.com")
_VOLUME_RE = re.compile(r"subagent-login-[a-z0-9][a-z0-9-]{0,40}")
# The files a run takes from the login volume, relative to HOME. Only the token is required;
# the volume also holds the login session's logs, conversations and transcripts, which never
# reach a worker.
AGY_LOGIN_TOKEN = ".gemini/antigravity-cli/antigravity-oauth-token"
AGY_LOGIN_OPTIONAL = (
    ".gemini/antigravity-cli/installation_id",
    ".gemini/antigravity-cli/cache/onboarding.json",
)
# Copy those files into the tmpfs HOME, then run the unmodified agy.
_AGY_LOGIN_SCRIPT = (
    'set -eu; umask 077; v=' + AGY_LOGIN_MOUNT + '; '
    'test -f "$v/' + AGY_LOGIN_TOKEN + '" || { echo "agy login token missing" >&2; exit 3; }; '
    'for f in ' + " ".join([AGY_LOGIN_TOKEN, *AGY_LOGIN_OPTIONAL]) + '; do '
    'if [ -f "$v/$f" ] && [ ! -L "$v/$f" ]; then '
    'mkdir -p "$HOME/$(dirname "$f")"; cp "$v/$f" "$HOME/$f"; fi; done; '
    'exec agy "$@"'
)


def login_volume(cfg: ProviderConfig) -> str | None:
    """The provider's `login_volume`, validated; None when the provider has none."""
    name = cfg.extra.get("login_volume")
    if name is None:
        return None
    if not isinstance(name, str) or not _VOLUME_RE.fullmatch(name):
        raise ValueError(
            f"provider {cfg.name!r} login_volume must match subagent-login-<name>"
        )
    return name


def is_agy_login_lane(cfg: ProviderConfig) -> bool:
    return cfg.driver == "antigravity" and cfg.extra.get("login_volume") is not None


def agy_login_argv(
    cfg: ProviderConfig,
    settings: Settings | None,
    prompt: str,
    model: str | None,
    *,
    resume: str | None = None,
    max_steps: int | None = None,
) -> list[str]:
    chosen = model or cfg.model
    if not chosen:
        raise ValueError(f"provider {cfg.name!r} has no model (the default is refused)")
    argv = [
        "sh", "-c", _AGY_LOGIN_SCRIPT, "subagent-agy-login",
        "-p", prompt, "--output-format", "stream-json",
        "--dangerously-skip-permissions", "--model", chosen,
    ]
    if resume:
        argv.extend(["--conversation", resume])
    return argv


def agy_login_env(cfg: ProviderConfig, settings: Settings | None) -> dict[str, str]:
    from .container_driver import AGY_ENV

    return dict(AGY_ENV)


def agy_login_mounts(cfg: ProviderConfig) -> list[tuple[str, str]]:
    volume = login_volume(cfg)
    if volume is None:
        raise ValueError(f"provider {cfg.name!r} has no login_volume")
    return [(volume, AGY_LOGIN_MOUNT)]


def agy_login_route(cfg: ProviderConfig) -> Route:
    raise RuntimeError("the agy login lane has no BridgeProxy route; it uses the CONNECT proxy")


def agy_login_proxy(backend: Any, vm: Any, cfg: ProviderConfig) -> Any:
    from .login_egress import ConnectAllowlistProxy

    backend.ensure_gateway(vm)
    return ConnectAllowlistProxy(
        bind_host=vm.gateway,
        bind_port=vm.proxy_port,
        allowed_sources=[vm.subnet],
        allow_hosts=AGY_LOGIN_HOSTS,
    )


# --- harness selection -----------------------------------------------------------------------


def harness_for(cfg: ProviderConfig) -> Harness | None:
    """The login-lane harness for `cfg`, or None when it is not a login lane."""
    from . import container_driver as cd

    if is_codex_lane(cfg):
        return cd.Harness(
            codex_argv, codex_env, codex_route, CODEX_ENV_ROLE,
            codex_parse_events, codex_image, needs_key=False,
        )
    if is_agy_login_lane(cfg):
        login_volume(cfg)  # refuse a bad name before any container starts
        return cd.Harness(
            agy_login_argv, agy_login_env, agy_login_route, AGY_LOGIN_ENV_ROLE,
            cd.agy_parse_events, cd.agy_image_tag, needs_key=False,
            proxy=agy_login_proxy, mounts=agy_login_mounts,
        )
    return None


def needs_upstream_key(cfg: ProviderConfig) -> bool:
    """False for a login lane: it has no base URL or API key of its own."""
    return not (is_codex_lane(cfg) or is_agy_login_lane(cfg))


__all__ = [
    "AGY_LOGIN_HOSTS", "AGY_LOGIN_MOUNT", "CODEX_IMAGE", "LoginAuthError",
    "codex_auth_headers", "codex_route_for", "harness_for", "is_agy_login_lane",
    "is_codex_lane", "login_volume", "needs_upstream_key",
]
