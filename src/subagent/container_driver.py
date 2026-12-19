"""P3: the headless ``claude`` container driver (P4c adds the antigravity lane).

A claude-provider lane with ``isolation = "container"`` runs the worker inside
the P2 container. The host never needs the claude binary, the worker never sees
the upstream key (it uses the per-slot bearer token), and the acceptance command
runs in a separate ``--network none`` container on the same volume.

The antigravity (agy) container path is EXPERIMENTAL and not mature: it runs only free-tier
Flash display-name models, and inside the VM agy runs without ``--sandbox`` and with its
skip-permissions flag because the VM is the boundary (decision S276).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .bridge_proxy import Route

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .config import Settings
    from .providers.base import ProviderConfig
    from .vm import RunResult, VmConfig

# BridgeProxy caps for a container worker. The proxy is the only network path;
# these bound one run's request/response sizes and total request/token counts.
PROXY_CAPS = {
    "max_request_bytes": 8 * 1024 * 1024,
    "max_response_bytes": 32 * 1024 * 1024,
    "max_requests": 500,
    "max_tokens": 4_000_000,
}

# The MCP/API paths a headless claude worker needs. The route strips its own
# name or forwards these paths unchanged to the provider's base URL.
CLAUDE_PATHS = (
    ("POST", r"/v1/messages", {"beta"}),
    ("POST", r"/v1/messages/count_tokens", {"beta"}),
    ("POST", r"/v1/complete", set()),
    ("GET", r"/v1/models(?:/[^/]+)?", set()),
)

# A minimal environment: no host value and no host path. The backend adds the
# slot's ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN itself.
WORKER_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": "/home/worker",
    "LANG": "C.UTF-8",
    "TERM": "dumb",
}


def is_container_lane(cfg: ProviderConfig) -> bool:
    """Whether this provider runs in the P2 container: the default unless it opts out."""
    return cfg.extra.get("isolation") != "host"


def verify_image_tag(cfg: ProviderConfig, vm_config: VmConfig) -> str:
    """The image the verification container runs: `verify_image` or the VM tag."""
    return cfg.extra.get("verify_image") or vm_config.image_tag


def worker_image_tag(cfg: ProviderConfig, vm_config: VmConfig) -> str:
    """The image the worker container runs: `worker_image` or the VM tag."""
    return cfg.extra.get("worker_image") or vm_config.image_tag


def worker_argv(
    cfg: ProviderConfig,
    settings: Settings,
    prompt: str,
    model: str,
    *,
    resume: str | None = None,
    max_steps: int | None = None,
) -> list[str]:
    """The in-image claude command. No host path and no host guard hook."""
    argv = [
        "claude",
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        model or "",
        "--max-turns",
        str(max_steps or cfg.max_steps),
        "--dangerously-skip-permissions",
        "--strict-mcp-config",
        "--setting-sources",
        "",
    ]
    if resume:
        argv.extend(["--resume", resume])
    return argv


def worker_env(cfg: ProviderConfig, settings: Settings) -> dict[str, str]:
    """The worker's environment: no credential, no host value, no host path."""
    return dict(WORKER_ENV)


def worker_route(cfg: ProviderConfig) -> Route:
    """The one proxy route that holds the upstream key, on the host side."""
    key = cfg.api_key()
    if not cfg.base_url:
        raise ValueError(f"provider {cfg.name!r} has no base URL")
    if not key:
        raise ValueError(f"provider {cfg.name!r} has no API key")
    return Route(
        name="api",
        upstream_base=cfg.base_url,
        allow=[(method, path, keys) for method, path, keys in CLAUDE_PATHS],
        inject_headers={"Authorization": f"Bearer {key}"},
        local=cfg.local,
        adapter=cfg.adapter,
    )


def parse_events(result: RunResult) -> list[dict[str, Any]]:
    """Turn a finished container run's stream-json stdout into events.

    A non-zero exit with no terminal event becomes the same synthetic result
    the host claude driver yields, so the run loop sees an honest error.
    """
    from .providers.claude import exit_event

    events: list[dict[str, Any]] = []
    last_result: dict[str, Any] | None = None
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "result":
            last_result = event
        events.append(event)
    terminal = any(
        event.get("type") == "result" and event.get("is_error") for event in events
    )
    if result.timed_out:
        events.append({
            "type": "result", "is_error": True, "result": "",
            "error": "container worker timed out", "error_kind": "cli_error",
        })
    elif result.exit_code not in (0, None) and not terminal:
        events.append(exit_event(result.exit_code, result.stderr, last_result))
    return events


CONTAINER_DRIVERS = frozenset({"claude", "antigravity", "dsh"})


@dataclass(frozen=True)
class Harness:
    """What one container driver runs: command, env, route, env role, parser, image."""

    argv: Callable[..., list[str]]
    env: Callable[..., dict[str, str]]
    route: Callable[..., Route]
    env_role: str
    parse_events: Callable[..., list[dict[str, Any]]]
    image: Callable[..., str]


AGY_IMAGE = "subagent-agy:v1"
AGY_API_KEY_HEADER = "x-goog-api-key"
AGY_HOME = "/tmp/agy-home"
# Extra BridgeProxy options per env role. Only the agy lane reads its slot token from a header.
PROXY_OPTIONS = {"gemini": {"api_key_header": AGY_API_KEY_HEADER}}

# The one Gemini generate path the agy lane needs: streaming only, `alt` query only.
AGY_PATHS = (
    ("POST", r"/v1beta/models/[A-Za-z0-9][A-Za-z0-9._-]*:streamGenerateContent", {"alt"}),
)

AGY_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": AGY_HOME,
    "LANG": "C.UTF-8",
    "TERM": "dumb",
}


def proxy_kwargs(role: str) -> dict[str, Any]:
    """The BridgeProxy keyword arguments for a lane of this env role."""
    return {**PROXY_CAPS, **PROXY_OPTIONS.get(role, {})}


def agy_argv(
    cfg: ProviderConfig,
    settings: Settings,
    prompt: str,
    model: str | None,
    *,
    resume: str | None = None,
    max_steps: int | None = None,
) -> list[str]:
    """The in-image agy command. The VM is the boundary: no --sandbox, skip permissions."""
    chosen = model or cfg.model
    if not chosen:
        raise ValueError(f"provider {cfg.name!r} has no model (the default is refused)")
    argv = [
        "subagent-agy", "-p", prompt, "--output-format", "stream-json",
        "--dangerously-skip-permissions", "--model", chosen,
    ]
    if resume:
        argv.extend(["--conversation", resume])
    return argv


def agy_env(cfg: ProviderConfig, settings: Settings) -> dict[str, str]:
    """No host value: agy's HOME is on the tmpfs, the root stays read-only."""
    return dict(AGY_ENV)


def agy_route(cfg: ProviderConfig) -> Route:
    """The one Gemini route; the real key is injected host-side as x-goog-api-key."""
    key = cfg.api_key()
    if not cfg.base_url:
        raise ValueError(f"provider {cfg.name!r} has no base URL")
    if not key:
        raise ValueError(f"provider {cfg.name!r} has no API key")
    return Route(
        name="gemini",
        upstream_base=cfg.base_url,
        allow=[(method, path, keys) for method, path, keys in AGY_PATHS],
        inject_headers={AGY_API_KEY_HEADER: key},
        local=cfg.local,
        default_max_tokens=8192,
        adapter=cfg.adapter,
    )


def agy_image_tag(cfg: ProviderConfig, vm_config: VmConfig) -> str:
    """`worker_image` or the agy image; never the VM default (it has no agy)."""
    return cfg.extra.get("worker_image") or AGY_IMAGE


def agy_parse_events(result: RunResult) -> list[dict[str, Any]]:
    """Translate one container run's agy stream with the host translator, fresh per run."""
    from .providers.antigravity import Translator
    from .providers.base import Session

    translator = Translator(Session(provider="antigravity"))
    events: list[dict[str, Any]] = []
    terminal = False
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if not isinstance(raw, dict):
            continue
        for event in translator.feed(raw):
            if event.get("type") == "result":
                terminal = True
            else:
                events.append(event)
        if translator.bypass is not None:
            break
    if translator.bypass is not None:
        events.append(translator.bypass_result())
    elif result.timed_out:
        end = translator.failure(result.exit_code, result.stderr)
        end["error"] = "container worker timed out\n" + end["error"]
        end["error_kind"] = "cli_error"
        events.append(end)
    elif terminal:
        events.append(translator.finish(result.exit_code, result.stderr))
    else:
        events.append(translator.failure(result.exit_code, result.stderr))
    return events


def _pending(driver: str, package: str) -> Callable[..., Any]:
    def call(*args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError(f"container driver {driver!r} lands in {package}")

    return call


def harness_for(cfg: ProviderConfig) -> Harness:
    """The harness for `cfg.driver`, built at call time so patches reach it."""
    if cfg.driver == "claude":
        return Harness(
            worker_argv, worker_env, worker_route, "anthropic",
            parse_events, worker_image_tag,
        )
    if cfg.driver == "antigravity":
        return Harness(
            agy_argv, agy_env, agy_route, "gemini", agy_parse_events, agy_image_tag
        )
    if cfg.driver == "dsh":
        pending = _pending(cfg.driver, "P4d")
        return Harness(
            pending, pending, pending, "deepseek", pending, worker_image_tag
        )
    raise ValueError(f"no container harness for driver {cfg.driver!r}")


class ContainerRun:
    """What Agent._current holds while a container worker runs, so cancel kills it."""

    def __init__(self, backend: Any) -> None:
        self.backend = backend

    def kill(self) -> None:
        self.backend.cancel()
