"""P4a2 fixtures: reuse the P4a fake upstream, routes and proxy factory unchanged. Offline:
every socket is on loopback; the upstream keys are obvious fakes. See SPEC.md.
"""

from __future__ import annotations

from tests.p4a.conftest import (  # noqa: F401
    ANTHROPIC_BODY,
    API_KEY_HEADER,
    GEMINI_BODY,
    GEMINI_MODEL_PATH,
    GEMINI_PATH,
    SLOT,
    WRONG_SLOT,
    anthropic_route,
    gemini_route,
    json_responder,
    make_proxy,
    proxies,
    send,
    upstream,
    wait_tokens,
)
