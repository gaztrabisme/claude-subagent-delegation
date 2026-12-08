"""P3: the headless ``claude`` container driver.

A claude-provider lane with ``isolation = "container"`` runs the worker inside
the P2 container. The host never needs the claude binary, the worker never sees
the upstream key (it uses the per-slot bearer token), and the acceptance command
runs in a separate ``--network none`` container on the same volume.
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
    """Whether this provider opts into the P2 container."""
    return cfg.extra.get("isolation") == "container"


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
    if cfg.driver in ("antigravity", "dsh"):
        package = "P4c" if cfg.driver == "antigravity" else "P4d"
        role = "gemini" if cfg.driver == "antigravity" else "deepseek"
        pending = _pending(cfg.driver, package)
        return Harness(
            pending, pending, pending, role, pending, worker_image_tag
        )
    raise ValueError(f"no container harness for driver {cfg.driver!r}")


class ContainerRun:
    """What Agent._current holds while a container worker runs, so cancel kills it."""

    def __init__(self, backend: Any) -> None:
        self.backend = backend

    def kill(self) -> None:
        self.backend.cancel()
