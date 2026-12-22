"""P4b fixtures: the P2 fake `container` CLI and the P3 container-lane settings, re-exported.

Nothing here starts a real VM, network, proxy or model CLI. See tests/p4b/SPEC.md.
"""

from __future__ import annotations

from typing import Any

from tests.p2_isolation.conftest import (  # noqa: F401
    GOOD,
    TAG,
    TOKEN,
    backend,
    cfg,
    decoy,
    fake,
    lock_file,
    make_backend,
    make_cfg,
    new_slot,
    worktree,
)
from tests.p3_driver.conftest import (  # noqa: F401
    LANE,
    NODE_DIGEST,
    NODE_TAG,
    UPSTREAM_KEY,
    UPSTREAM_URL,
    container_provider,
    exec_log,
    lane_env,
    make_lane_settings,
    proxy,
    read_trace,
    wait,
)

# The fixed role table P4b pins (DESIGN section 2, "Shared plumbing").
ROLES = {
    "anthropic": ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"),
    "gemini": ("GOOGLE_GEMINI_BASE_URL", "GEMINI_API_KEY"),
    "deepseek": ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY"),
    # v2.1 login lanes (tests/v21_login).
    "codex": ("SUBAGENT_CODEX_BASE_URL", "SUBAGENT_CODEX_KEY"),
    "gemini-login": ("HTTPS_PROXY", "SUBAGENT_SLOT_TOKEN"),
}
ROLE_NAMES = frozenset(name for pair in ROLES.values() for name in pair)
GATEWAY_URL = "http://10.77.1.1:8787"  # slot 1, the P2 default subnet base and proxy port
UNLOCKED_TAG = "subagent-unlocked:v1"


def env_of(call: dict[str, Any]) -> dict[str, str]:
    """The `-e NAME=value` entries a recorded `container run` carried."""
    return dict(item.split("=", 1) for item in call["parsed"]["env"])


def agy_provider(**over: Any) -> dict[str, Any]:
    table: dict[str, Any] = {
        "driver": "antigravity",
        "model": "gemini-3-flash",
        "base_url": "http://upstream.invalid/gemini",
        "api_key_env": "P4B_GEMINI_KEY",
        "isolation": "container",
        "binary": "/nonexistent/host-agy",
        "pricing": {"kind": "flat_plan"},
    }
    table.update(over)
    return {k: v for k, v in table.items() if v is not None}


def dsh_provider(**over: Any) -> dict[str, Any]:
    table: dict[str, Any] = {
        "driver": "dsh",
        "model": "deepseek-flash",
        "base_url": "http://upstream.invalid/deepseek",
        "api_key_env": "P4B_DEEPSEEK_KEY",
        "isolation": "container",
        "binary": "/nonexistent/host-dsh",
        "pricing": {"kind": "flat_plan"},
    }
    table.update(over)
    return {k: v for k, v in table.items() if v is not None}
