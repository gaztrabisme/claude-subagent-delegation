"""Container-lane parity with the host lane (SV-103): request adapter and trace records.

Offline. Fake `container` CLI, fake claude, a recording fake upstream on loopback.

Seams these tests read (the builder may change anything behind them):
- Provider keys: `adapter = "strip_sampling"` (unchanged, same key as the host lane) and
  `local = true`. A container lane must honour them.
- `AppleContainerBackend.bridge_proxy(vm, routes, **kwargs)` is what `_execute_container`
  calls to build the host-side proxy. The tests capture `routes` and `kwargs` (the `proxy`
  fixture), then build a real `BridgeProxy` from exactly those on loopback, the same way
  `AppleContainerBackend.bridge_proxy` does. So the adapter may live on the `Route`, in the
  kwargs, or in `BridgeProxy` itself, as long as it reaches the proxy through those two.
- `subagent.adapter.adapt_body` / `strip_sampling` are the host lane's rewrite; the container
  proxy must apply the same result. Worker-side bypass is closed by applying it in the proxy,
  never in the worker.
- `subagent.adapter.child_base_url` / `proxy_url`: the host-lane relay on 127.0.0.1. A
  container worker must never be pointed at it (the VM cannot reach it, and it is no boundary).
- `Registry(settings, trace=, telemetry=)` and `Telemetry(probes=...)`: the same trace and
  metrics files a host run writes; shapes are those of tests/test_trace_schema.py (`problems`).
"""

from __future__ import annotations

import http.client
import http.server
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from subagent import adapter
from subagent.bridge_proxy import BridgeProxy
from subagent.runs import COMPLETED, Registry
from subagent.telemetry.sampler import Telemetry
from subagent.telemetry.trace import Trace
from tests.test_trace_schema import problems

from .conftest import LANE, UPSTREAM_KEY, container_provider, env_map, wait

MODEL_MAX = 262144
SLOT = "slot-tok-parity-0123456789abcdef"
SAMPLING = {
    "temperature": 0.7, "top_p": 0.9, "top_k": 40, "min_p": 0.05, "seed": 7,
    "presence_penalty": 0.1, "frequency_penalty": 0.2, "repetition_penalty": 1.1,
    "thinking": {"type": "enabled", "budget_tokens": 8000},
    "context_management": {"edits": [{"type": "clear_tool_uses_20250919"}]},
    "output_config": {"effort": "high"},
}
STRIPPED = set(SAMPLING)


def _body(**extra: Any) -> dict[str, Any]:
    return {"model": "m1", "max_tokens": 32000,
            "messages": [{"role": "user", "content": "hi"}], **SAMPLING, **extra}


# ---- a fake oMLX upstream that records every request body ----------------------------------


class Upstream:
    def __init__(self) -> None:
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.gets: list[str] = []
        self.models: dict[str, Any] = {"data": [{"id": "m1", "max_model_len": MODEL_MAX}]}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:
                return

            def _send(self, payload: dict[str, Any]) -> None:
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                outer.gets.append(self.path)
                self._send(outer.models)

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                outer.posts.append((self.path, json.loads(raw) if raw else {}))
                self._send({"id": "msg_1", "type": "message", "role": "assistant",
                            "content": [{"type": "text", "text": "ok"}],
                            "usage": {"input_tokens": 1, "output_tokens": 1}})

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def upstream():
    up = Upstream()
    yield up
    up.close()


def _provider(up: Upstream, **over: Any) -> dict[str, Any]:
    return container_provider(base_url=up.url, local=True, **over)


def _lane_proxy(make_lane_settings, tmp_path, worktree, proxy, up, **over):
    """Run the container lane once (stub proxy records the build call), then build a real
    BridgeProxy from the recorded routes and kwargs. Returns (proxy, port)."""
    settings = make_lane_settings(provider=_provider(up, **over))
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("v2", worktree, provider=LANE)
        wait(agent.delegate("do it", "true"))
    finally:
        reg.shutdown()
    (call,) = proxy.calls
    routes = call["routes"]
    real = BridgeProxy(
        routes, bind_host="127.0.0.1", bind_port=0, slot_token=SLOT,
        allowed_sources=["127.0.0.1/32"], bearer_auth=True, default_route=routes[0].name,
        **call["kwargs"],
    )
    real.start()
    return real


def _post(port: int, path: str, body: dict[str, Any]) -> int:
    data = json.dumps(body).encode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("POST", path, body=data, headers={
            "Authorization": f"Bearer {SLOT}", "Content-Type": "application/json",
            "Content-Length": str(len(data))})
        resp = conn.getresponse()
        resp.read()
        return resp.status
    finally:
        conn.close()


@pytest.fixture
def real_proxy(make_lane_settings, tmp_path, worktree, proxy, upstream):
    made: list[BridgeProxy] = []

    def build(**over: Any) -> BridgeProxy:
        p = _lane_proxy(make_lane_settings, tmp_path, worktree, proxy, upstream, **over)
        made.append(p)
        return p

    yield build
    for p in made:
        p.stop()


def _port(p: BridgeProxy) -> int:
    return p.port


# ---- (a) strip_sampling on: the proxy applies the host adapter ------------------------------


def test_strip_sampling_applies_in_the_container_proxy(real_proxy, upstream):
    """Fails now: the route/proxy forward the body untouched, so temperature, thinking,
    context_management and output_config reach the model server and max_tokens stays 32000."""
    p = real_proxy(adapter="strip_sampling")
    assert _post(_port(p), "/v1/messages", _body()) == 200
    (path, got), = upstream.posts
    assert path == "/v1/messages"
    assert not STRIPPED & set(got), sorted(STRIPPED & set(got))
    assert got["max_tokens"] == MODEL_MAX
    assert got["messages"] == _body()["messages"] and got["model"] == "m1"


def test_strip_sampling_count_tokens_forwards_no_max_tokens(real_proxy, upstream):
    """Fails now: count_tokens body is forwarded with sampling keys and max_tokens."""
    p = real_proxy(adapter="strip_sampling")
    assert _post(_port(p), "/v1/messages/count_tokens?beta=true", _body()) == 200
    (_, got), = upstream.posts
    assert not STRIPPED & set(got) and "max_tokens" not in got


def test_strip_sampling_blocks_when_the_model_limit_is_unknown(real_proxy, upstream):
    """Host semantics: no max_model_len for the model -> blocked (502), never forwarded with
    the worker's value. Fails now: the body is forwarded with max_tokens 32000."""
    upstream.models = {"data": [{"id": "other", "max_model_len": 4096}]}
    p = real_proxy(adapter="strip_sampling")
    assert _post(_port(p), "/v1/messages", _body()) == 502
    assert upstream.posts == []


# ---- (b) strip_sampling off: forwarded unchanged --------------------------------------------


def test_without_the_adapter_the_body_is_forwarded_unchanged(real_proxy, upstream):
    """Regression guard: passes now and must keep passing (no adapter, no rewrite)."""
    p = real_proxy()
    body = _body()
    assert _post(_port(p), "/v1/messages", body) == 200
    (_, got), = upstream.posts
    assert got == body


# ---- (c) the proxy is the worker's only path to the upstream --------------------------------


def test_worker_base_url_is_the_slot_proxy_not_the_upstream_or_a_host_relay(
    make_lane_settings, tmp_path, worktree, proxy, upstream, lane_env, monkeypatch
):
    """Fails now only if the builder wires the host adapter relay (127.0.0.1 AdapterProxy) in
    for the worker; asserts the worker never sees the upstream address, never gets a host
    relay URL, and holds the slot token (the proxy credential), not the upstream key."""
    relayed: list[str] = []
    real_child = adapter.child_base_url
    monkeypatch.setattr(adapter, "child_base_url",
                        lambda cfg, owner=None: relayed.append(cfg.name) or real_child(cfg, owner))
    settings = make_lane_settings(provider=_provider(upstream, adapter="strip_sampling"))
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        run = wait(reg.create_agent("v2", worktree, provider=LANE).delegate("do it", "true"))
        assert run.state == COMPLETED
    finally:
        reg.shutdown()
        adapter.shutdown()
    (call,) = lane_env.worker_runs()
    env = env_map(call)
    port = str(upstream.server.server_port)
    assert port not in env["ANTHROPIC_BASE_URL"]
    assert "127.0.0.1" not in env["ANTHROPIC_BASE_URL"] and "localhost" not in env["ANTHROPIC_BASE_URL"]
    assert env["ANTHROPIC_AUTH_TOKEN"] == proxy.calls[0]["token"] != UPSTREAM_KEY
    assert relayed == []
    assert upstream.url not in json.dumps(call)
    assert UPSTREAM_KEY not in json.dumps(call)
    # the lane's one proxy build carries the adapter; the worker has no other route
    assert len(proxy.calls) == 1 and len(proxy.calls[0]["routes"]) == 1


# ---- (d) trace parity: hop, run_summary, metrics sample -------------------------------------


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def test_container_run_writes_hop_run_summary_and_sample(
    make_lane_settings, tmp_path, worktree, upstream, worker_script
):
    """Fails now: `_execute_container` never calls `_hop` (no hop record, run.hops empty),
    never begins/ends sampling (no metrics sample rows) and `_summarize` finds no
    sampling_lane (no run_summary). Shapes are checked with tests/test_trace_schema.problems."""
    worker_script("sleep 0.6")
    settings = make_lane_settings(provider=_provider(upstream))
    telemetry = Telemetry(
        Trace(tmp_path / "metrics.jsonl"),
        probes={LANE: lambda cfg: {"omlx": {"model_memory_used": 5}, "mac": {}}},
        interval=0.05,
    )
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"),
                   telemetry=telemetry)
    try:
        run = wait(reg.create_agent("v2", worktree, provider=LANE).delegate("do it", "true"))
        assert run.state == COMPLETED
    finally:
        reg.shutdown()
    records = _read(tmp_path / "trace.jsonl") + _read(tmp_path / "metrics.jsonl")
    hops = [r for r in records if r["kind"] == "hop"]
    assert [(h["lane"], h["outcome"]) for h in hops] == [(LANE, "ran")]
    assert hops[0]["run_id"] == run.run_id
    summaries = [r for r in records if r["kind"] == "run_summary"]
    assert len(summaries) == 1 and summaries[0]["lane"] == LANE
    assert summaries[0]["run_id"] == run.run_id
    samples = [r for r in records if r["kind"] == "sample"]
    assert samples and all(LANE == s["lane"] and run.run_id in s["run_ids"] for s in samples)
    assert [p for r in records for p in problems(r)] == []
