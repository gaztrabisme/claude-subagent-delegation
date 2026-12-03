"""Round-6 acceptance tests for subagent.bridge_proxy.BridgeProxy (LOCKED).

CONTRACT (adds to r3/r4/r5; written by a non-builder; conflicts with none of r1-r5).
Cap and multiplier keys are matched by a NORMALISED name: lowercase with "_" and
"-" removed, at the top level and inside the generation-config object (whose own
key is matched the same way: generationConfig, generation_config, GenerationConfig,
generation-config ...).
  - Output caps: maxtokens, maxcompletiontokens, maxoutputtokens, maxnewtokens.
  - Multipliers: n, candidatecount, bestof.
  - Declared output = max over all matched cap values, times the max matched
    multiplier when that is > 1 (r4/r5 reservation: declared output only).
  - Two keys in one object that normalise to the same name are refused 4xx, even
    with different spellings (same-spelling duplicates are already refused by r5).
  - Each matched value (cap or multiplier) is validated like max_tokens: a
    non-negative int, not bool/float/str/null/list; otherwise 4xx.
  - A key that merely contains "tokens" but does not normalise to a known name
    (max_tokens_hint, num_tokens, stop_tokens, ...) is not counted and not validated.
"""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import threading
from dataclasses import dataclass, field
from typing import Any

import pytest

from subagent.bridge_proxy import BridgeProxy, Route

SLOT_TOKEN = "slot-" + "tok-" + "r6-" + "001"
API_SECRET = "api-" + "key-" + "fake-" + "r6r6"


@dataclass
class UpState:
    requests: list[dict[str, Any]] = field(default_factory=list)
    responder: Any = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class _Srv(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, state: UpState) -> None:
        self.state = state
        super().__init__(("127.0.0.1", 0), _H)


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _h(self) -> None:
        n = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(n) if n > 0 else b""
        st = self.server.state  # type: ignore[attr-defined]
        with st.lock:
            st.requests.append(
                {"method": self.command, "path": self.path, "body": body,
                 "headers": list(self.headers.items())}
            )
        if st.responder is not None:
            st.responder(self, body)
            return
        send(self, b'{"ok":true}')

    do_GET = do_POST = _h


def send(h: http.server.BaseHTTPRequestHandler, data: bytes, ctype="application/json") -> None:
    h.send_response(200)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(data)))
    h.end_headers()
    h.wfile.write(data)


@pytest.fixture()
def upstream():
    state = UpState()
    srv = _Srv(state)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def make_proxy(upstream):
    proxies: list[BridgeProxy] = []

    def _make(*, default=None, max_tokens=100_000, max_request_bytes=20_000):
        route = Route(
            name="llm",
            upstream_base=f"http://127.0.0.1:{upstream.server_address[1]}/v1",
            allow=[("POST", r"/messages", set()), ("GET", r"/models", set())],
            inject_headers={"x-api-key": API_SECRET},
            local=True,
            **({} if default is None else {"default_max_tokens": default}),
        )
        p = BridgeProxy(
            [route],
            slot_token=SLOT_TOKEN,
            allowed_sources=["127.0.0.1/32"],
            max_request_bytes=max_request_bytes,
            max_response_bytes=100_000,
            max_requests=1000,
            max_tokens=max_tokens,
        )
        p.start()
        proxies.append(p)
        return p

    yield _make
    for p in proxies:
        with contextlib.suppress(Exception):
            p.stop()


def call(proxy, body: bytes | None, *, method="POST", path="/llm/messages", headers=None):
    h = {"X-Slot-Token": SLOT_TOKEN}
    h.update(headers or {})
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def canon(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def pretty(obj: Any) -> bytes:
    return json.dumps(obj, indent=2).encode()  # whitespace differs from canon on purpose


def refused(p, upstream, status):
    assert 400 <= status < 500, status
    assert upstream.state.requests == []
    assert p.stats()["tokens_used"] == 0


def run(make_proxy, upstream, obj, expected, *, cap=100_000):
    p = make_proxy(default=1, max_tokens=cap)
    assert call(p, pretty(obj))[0] == 200
    assert p.stats()["tokens_used"] == expected


# ---- spelling variants of every cap name, top level
CAP_KEYS = ["max_tokens", "MAX_TOKENS", "maxTokens", "max-tokens", "Max_Tokens",
            "max_completion_tokens", "maxCompletionTokens", "MAX-COMPLETION-TOKENS",
            "max_output_tokens", "maxOutputTokens", "MaxOutputTokens",
            "max_new_tokens", "maxNewTokens"]


@pytest.mark.parametrize("key", CAP_KEYS)
def test_top_level_cap_spelling_is_reserved(make_proxy, upstream, key):
    run(make_proxy, upstream, {key: 50}, 50)


@pytest.mark.parametrize("key", CAP_KEYS)
def test_top_level_cap_spelling_hides_nothing_over_budget(make_proxy, upstream, key):
    p = make_proxy(default=1, max_tokens=100)
    status, _ = call(p, pretty({key: 1_000_000}))
    assert status == 429
    assert upstream.state.requests == [] and p.stats()["tokens_used"] == 0


GEN_KEYS = ["generationConfig", "generation_config", "GenerationConfig", "generation-config",
            "GENERATION_CONFIG"]
GEN_CAPS = ["maxOutputTokens", "max_output_tokens", "MaxOutputTokens", "MAX_OUTPUT_TOKENS",
            "max-output-tokens", "maxTokens", "max_new_tokens"]


@pytest.mark.parametrize("gk", GEN_KEYS)
@pytest.mark.parametrize("ck", GEN_CAPS)
def test_generation_config_spellings_reserved(make_proxy, upstream, gk, ck):
    run(make_proxy, upstream, {gk: {ck: 40}}, 40)


@pytest.mark.parametrize("gk", GEN_KEYS)
def test_generation_config_over_budget_refused(make_proxy, upstream, gk):
    p = make_proxy(default=1, max_tokens=100)
    status, _ = call(p, pretty({"max_tokens": 1, gk: {"max_output_tokens": 1_000_000}}))
    assert status == 429
    assert upstream.state.requests == [] and p.stats()["tokens_used"] == 0


# ---- multipliers
@pytest.mark.parametrize("mk", ["n", "N", "best_of", "bestOf", "BEST-OF", "candidate_count",
                                "candidateCount", "CandidateCount"])
def test_top_level_multiplier_spellings(make_proxy, upstream, mk):
    run(make_proxy, upstream, {"max_tokens": 10, mk: 3}, 30)


@pytest.mark.parametrize("gk", GEN_KEYS)
@pytest.mark.parametrize("mk", ["candidateCount", "candidate_count", "n", "best_of"])
def test_generation_config_multiplier_spellings(make_proxy, upstream, gk, mk):
    run(make_proxy, upstream, {gk: {"max_output_tokens": 10, mk: 4}}, 40)


def test_max_multiplier_wins_and_one_does_not_multiply(make_proxy, upstream):
    run(make_proxy, upstream, {"max_tokens": 10, "n": 2, "best_of": 5,
                               "generation_config": {"candidate_count": 3}}, 50)
    run(make_proxy, upstream, {"max_tokens": 10, "n": 1, "best_of": 1}, 10)


def test_max_cap_across_locations_times_multiplier(make_proxy, upstream):
    run(make_proxy, upstream, {"MAX_TOKENS": 5, "maxCompletionTokens": 20,
                               "generation_config": {"max_output_tokens": 30}, "best_of": 2}, 60)


def test_multiplier_pushes_over_budget(make_proxy, upstream):
    p = make_proxy(default=1, max_tokens=100)
    assert call(p, pretty({"max_tokens": 60, "best_of": 2}))[0] == 429
    assert call(p, pretty({"generation_config": {"max_output_tokens": 60, "candidate_count": 2}}))[0] == 429
    assert upstream.state.requests == [] and p.stats()["tokens_used"] == 0


# ---- validation of matched values
BAD = ['"10"', "1.5", "true", "-5", "null", "[10]"]


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("key", ["MAX_TOKENS", "maxTokens", "max-tokens", "max_new_tokens",
                                 "MaxCompletionTokens", "best_of", "candidate_count", "N"])
def test_invalid_matched_value_refused_top_level(make_proxy, upstream, key, bad):
    p = make_proxy(default=1)
    status, _ = call(p, b'{"max_tokens":5,"' + key.encode() + b'":' + bad.encode() + b"}")
    refused(p, upstream, status)


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("ck", ["max_output_tokens", "MaxOutputTokens", "candidate_count", "best_of"])
def test_invalid_matched_value_refused_in_generation_config(make_proxy, upstream, ck, bad):
    p = make_proxy(default=1)
    status, _ = call(p, b'{"generation_config":{"' + ck.encode() + b'":' + bad.encode() + b"}}")
    refused(p, upstream, status)


# ---- duplicates after normalisation
DUPES = [
    {"max_tokens": 1, "maxTokens": 2},
    {"max_tokens": 1, "MAX_TOKENS": 2},
    {"max_tokens": 5, "max-tokens": 5},
    {"maxOutputTokens": 1, "max_output_tokens": 2},
    {"n": 1, "N": 2},
    {"best_of": 2, "bestOf": 2},
    {"generationConfig": {"maxOutputTokens": 1}, "generation_config": {"maxOutputTokens": 1}},
    {"generationConfig": {"maxOutputTokens": 1, "max_output_tokens": 9}},
    {"generation_config": {"candidateCount": 2, "candidate_count": 3}},
]


@pytest.mark.parametrize("obj", DUPES, ids=[json.dumps(d)[:60] for d in DUPES])
def test_normalised_duplicate_keys_refused(make_proxy, upstream, obj):
    p = make_proxy(default=1)
    status, _ = call(p, pretty(obj))
    refused(p, upstream, status)


def test_distinct_names_are_not_duplicates(make_proxy, upstream):
    run(make_proxy, upstream, {"max_tokens": 10, "max_completion_tokens": 20,
                               "max_output_tokens": 30, "max_new_tokens": 40}, 40)


# ---- unrelated keys that merely contain "tokens"
def test_unrelated_tokens_keys_not_counted_or_validated(make_proxy, upstream):
    obj = {"max_tokens": 5, "max_tokens_hint": 999_999, "num_tokens": "abc",
           "stop_tokens": ["x"], "prompt_tokens": 12345, "tokens": None,
           "generation_config": {"max_output_tokens": 7, "tokens_seen": 888_888,
                                 "candidate_tokens": True}}
    run(make_proxy, upstream, obj, 7)


def test_unrelated_only_uses_route_default(make_proxy, upstream):
    p = make_proxy(default=9)
    assert call(p, pretty({"max_tokens_hint": 500, "num_tokens": 3}))[0] == 200
    assert p.stats()["tokens_used"] == 9


def test_google_proto3_bodies_from_review(make_proxy, upstream):
    run(make_proxy, upstream,
        {"contents": [{"role": "user", "parts": [{"text": "hi"}]}],
         "generation_config": {"max_output_tokens": 25, "candidate_count": 2}}, 50)
    p = make_proxy(default=1, max_tokens=100)
    status, _ = call(p, pretty({"generation_config": {"max_output_tokens": 1_000_000}}))
    assert status == 429
