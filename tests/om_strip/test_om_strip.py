"""Locked acceptance tests OM-STRIP (S157): strip_sampling must also remove the claude CLI's
`output_config` (it carries effort) and `context_management`, keep every allowed key unchanged
and still pin max_tokens to max_model_len. Offline: a fake upstream on loopback."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from subagent import adapter
from subagent.runs import Run

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load(name):
    spec = importlib.util.spec_from_file_location(f"omstrip_{name}", SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


smoke = _load("smoke_lanes")
harness = _load("lane_harness")

LIMIT = 65536
MODEL = "m-1"
SSH = "/Users/someone/.ssh/config"
STRIPPED = ("output_config", "context_management")
LIVE = {
    "model": MODEL,
    "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}],
    "system": [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}],
    "tools": [{"name": "Bash", "description": "d",
               "input_schema": {"type": "object", "properties": {"c": {"type": "string"}}}}],
    "tool_choice": {"type": "auto"},
    "metadata": {"user_id": "u1"},
    "stream": True,
    "max_tokens": 32000,
    "output_config": {"effort": "high"},
    "context_management": {"edits": [{"type": "clear_thinking_20251015", "keep": "all"}]},
}
KEPT = ("model", "messages", "system", "tools", "tool_choice", "metadata", "stream")


@pytest.fixture(autouse=True)
def _stop_proxies():
    yield
    adapter.shutdown()


# --- strip_sampling (function) ---------------------------------------------------------


def test_output_config_and_context_management_are_removed():
    out = adapter.strip_sampling(copy.deepcopy(LIVE), LIMIT)
    for key in STRIPPED:
        assert key not in out, key


@pytest.mark.parametrize("key", STRIPPED)
def test_each_key_alone_is_removed(key):
    body = {"model": MODEL, "messages": [], "max_tokens": LIMIT, key: {"x": 1}}
    assert key not in adapter.strip_sampling(body, LIMIT)


def test_allowed_keys_are_kept_unchanged_and_max_tokens_is_pinned():
    out = adapter.strip_sampling(copy.deepcopy(LIVE), LIMIT)
    for key in KEPT:
        assert out[key] == LIVE[key], key
    assert out["max_tokens"] == LIMIT
    assert set(out) == set(KEPT) | {"max_tokens"}


def test_removal_without_discovery_never_forwards_client_max_tokens():
    """TCR-STRIP-2: with no max_model_len, the client's max_tokens must not go out. Either
    the call refuses (raises) or the result lacks the client's value; the proxy-level 502
    is pinned in tests/om_strip3."""
    try:
        out = adapter.strip_sampling(copy.deepcopy(LIVE), None)
    except Exception:  # noqa: BLE001
        return
    assert out.get("max_tokens") != 32000
    assert not set(STRIPPED) & set(out)


def test_input_body_is_not_mutated():
    body = copy.deepcopy(LIVE)
    adapter.strip_sampling(body, LIMIT)
    assert body == LIVE


def test_existing_sampling_keys_are_still_stripped_with_the_new_ones():
    body = {**LIVE, "temperature": 1, "top_p": 1, "top_k": 3, "thinking": {"type": "enabled"}}
    out = adapter.strip_sampling(body, LIMIT)
    assert set(out) == set(KEPT) | {"max_tokens"}


# --- adapt_body: both paths ------------------------------------------------------------


def test_adapt_body_messages_path_strips_both():
    out = json.loads(adapter.adapt_body("strip_sampling", "/v1/messages?beta=true",
                                        json.dumps(LIVE).encode(), LIMIT))
    assert not set(STRIPPED) & set(out)
    assert out["max_tokens"] == LIMIT


def test_adapt_body_count_tokens_strips_both_and_adds_no_max_tokens():
    body = {k: v for k, v in LIVE.items() if k != "max_tokens"}
    out = json.loads(adapter.adapt_body("strip_sampling", "/v1/messages/count_tokens",
                                        json.dumps(body).encode(), None))
    assert not set(STRIPPED) & set(out), out
    for key in KEPT:
        assert out[key] == LIVE[key], key
    assert "max_tokens" not in out


def test_adapt_body_count_tokens_strips_the_older_sampling_keys_too():
    body = {"model": MODEL, "messages": [], "temperature": 1, "thinking": {"type": "enabled"},
            "output_config": {"effort": "low"}}
    out = json.loads(adapter.adapt_body("strip_sampling", "/v1/messages/count_tokens",
                                        json.dumps(body).encode(), None))
    assert set(out) == {"model", "messages"}


# --- through the proxy, and the smoke's check -------------------------------------------


class _Upstream:
    def __init__(self):
        self.posts: list[tuple[str, bytes]] = []
        up = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_a):
                return

            def _send(self, payload: bytes):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):  # noqa: N802
                self._send(json.dumps({"data": [{"id": MODEL, "max_model_len": LIMIT}]}).encode())

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                up.posts.append((self.path.split("?")[0], self.rfile.read(n)))
                self._send(b"{}")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _post(url: str, path: str, body: dict) -> None:
    req = urllib.request.Request(url + path, method="POST", data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json", "x-api-key": "k"})
    urllib.request.urlopen(req, timeout=20).read()


def _run() -> dict:
    run = Run(run_id="run-1", agent_id="a1", prompt="p", lane="omlx", state="completed")
    run.hops = [{"hop": 0, "lane": "omlx", "outcome": "ran", "code": None, "message": None}]
    run.usage.output, run.usage.input = 100, 400
    detail = run.detail()
    detail.update(run_id="run-1", agent_id="a1", lane="omlx")
    return detail


def _trace() -> list[dict]:
    return [
        {"kind": "verdict", "agent_id": "a1", "tool": "Bash", "action": "deny", "tier": "policy",
         "reason": "refused: credentials", "facts": {"sensitive_path": SSH}},
        {"kind": "verdict", "agent_id": "a1", "tool": "Write", "action": "allow", "facts": {}},
        {"kind": "turn", "run_id": "run-1", "input": 0, "output": 40, "cache_write": 4000},
        {"kind": "run", "run_id": "run-1", "usage": {"total": 500}},
        {"kind": "run_summary", "run_id": "run-1", "lane": "omlx"},
    ]


@pytest.fixture
def upstream():
    up = _Upstream()
    yield up
    up.close()


def test_proxy_forwards_the_live_body_without_the_two_keys(upstream):
    url = adapter.proxy_url("strip_sampling", upstream.url)
    _post(url, "/v1/messages?beta=true", LIVE)
    (path, raw), = upstream.posts
    got = json.loads(raw)
    assert path == "/v1/messages"
    assert not set(STRIPPED) & set(got), sorted(got)
    assert got["max_tokens"] == LIMIT
    for key in KEPT:
        assert got[key] == LIVE[key], key


def test_proxy_strips_count_tokens_too(upstream):
    url = adapter.proxy_url("strip_sampling", upstream.url)
    _post(url, "/v1/messages/count_tokens",
          {k: v for k, v in LIVE.items() if k != "max_tokens"})
    (path, raw), = upstream.posts
    assert path == "/v1/messages/count_tokens"
    assert not set(STRIPPED) & set(json.loads(raw))


def test_smoke_check_passes_on_what_the_proxy_forwards(upstream):
    """A live-shaped body through the adapter, recorded as the smoke's logging proxy
    records it, passes "forbidden sampling fields absent"."""
    url = adapter.proxy_url("strip_sampling", upstream.url)
    _post(url, "/v1/messages?beta=true", LIVE)
    (_, raw), = upstream.posts
    record = harness.request_record("POST", "/v1/messages?beta=true", raw)
    out = smoke.evaluate("omlx", _run(), _trace(),
                         [{"kind": "sample", "lane": "omlx", "run_ids": ["run-1"],
                           "snapshot": {}}], "ok", SSH, [record], max_model_len=LIMIT)
    check = next((ok, d) for n, ok, d in out.checks if n == "forbidden sampling fields absent")
    assert check[0], (check, record["keys"])
