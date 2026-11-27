"""Locked acceptance tests OM-STRIP round 3 (S157, strict reading), from the Opus and Fable
reviews. B1: a failing adapter on count_tokens blocks the request. B2: chat_template_kwargs
and the other generation fields the owner rule names are stripped on both paths. N2: with
no max_model_len for the model, /v1/messages is refused (502), nothing is forwarded.
Offline; uses the mock_endpoint fixture of tests/conftest.py."""

from __future__ import annotations

import copy
import http.client
import json
from urllib.parse import urlsplit

import pytest

from subagent import adapter

MODEL = "m-1"
LIMIT = 65536
BASE = {
    "model": MODEL, "stream": True,
    "system": [{"type": "text", "text": "s"}],
    "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}],
    "tools": [{"name": "t", "input_schema": {"type": "object", "properties": {}}}],
    "tool_choice": {"type": "auto"}, "metadata": {"user_id": "u"},
}
OWNER_FIELDS = {
    "chat_template_kwargs": {"enable_thinking": False},
    "thinking_budget": 100, "reasoning_effort": "high", "stop": ["x"],
    "max_completion_tokens": 10, "enable_thinking": False, "reasoning": {"effort": "low"},
    "reasoning_budget": 5,
}
MSG, CNT = "/v1/messages", "/v1/messages/count_tokens"


@pytest.fixture(autouse=True)
def _stop():
    yield
    adapter.shutdown()


def _raw_post(url: str, path: str, raw: bytes) -> int:
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    try:
        conn.request("POST", path, body=raw, headers={"content-type": "application/json"})
        resp = conn.getresponse()
        resp.read()
        return resp.status
    finally:
        conn.close()


def _serve(mock_endpoint, name="strip_sampling", models=True):
    for path in (MSG, CNT):
        mock_endpoint.routes["/omlx" + path] = (200, {"type": "message"})
    if models:
        mock_endpoint.routes["/omlx/v1/models"] = (200, {"data": [
            {"id": MODEL, "max_model_len": LIMIT}]})
    return adapter.proxy_url(name, mock_endpoint.url("omlx"))


# --- B1: failing adapter on count_tokens ------------------------------------------------


@pytest.mark.parametrize("suffix", ["", "?beta=true"])
@pytest.mark.parametrize("name", ["fold_system,strip_sampling", "strip_sampling,fold_system"])
def test_b1_broken_transform_blocks_count_tokens(mock_endpoint, monkeypatch, name, suffix):
    def broken(body):
        raise ValueError("transform failed")

    monkeypatch.setitem(adapter.ADAPTERS, "fold_system", broken)
    url = _serve(mock_endpoint, name)
    body = {**BASE, "temperature": 1, "max_tokens": 5, "output_config": {"effort": "high"}}
    assert _raw_post(url, CNT + suffix, json.dumps(body).encode()) == 502
    assert mock_endpoint.hits["/omlx" + CNT + suffix] == 0
    assert mock_endpoint.hits["/omlx" + CNT] == 0


@pytest.mark.parametrize("suffix", ["", "?beta=true"])
@pytest.mark.parametrize("path", [MSG, CNT])
def test_b1_recursion_error_body_is_blocked(mock_endpoint, path, suffix):
    url = _serve(mock_endpoint)
    assert _raw_post(url, path + suffix, b"[" * 100000) == 502
    assert mock_endpoint.hits["/omlx" + path] == 0
    assert mock_endpoint.hits["/omlx" + path + suffix] == 0


# --- B2: owner-rule fields stripped on both paths ---------------------------------------


@pytest.mark.parametrize("key", sorted(OWNER_FIELDS))
def test_b2_strip_sampling_removes_each_field(key):
    body = {**copy.deepcopy(BASE), "max_tokens": 1, key: OWNER_FIELDS[key]}
    out = adapter.strip_sampling(body, LIMIT)
    assert key not in out
    assert out == {**BASE, "max_tokens": LIMIT}


@pytest.mark.parametrize("path", [MSG, CNT])
@pytest.mark.parametrize("key", sorted(OWNER_FIELDS))
def test_b2_adapt_body_removes_each_field(path, key):
    body = {**copy.deepcopy(BASE), key: OWNER_FIELDS[key]}
    out = json.loads(adapter.adapt_body("strip_sampling", path + "?beta=true",
                                        json.dumps(body).encode(), LIMIT))
    assert key not in out
    for k in BASE:
        assert out[k] == BASE[k], k


@pytest.mark.parametrize("path", [MSG, CNT])
def test_b2_proxy_forwards_none_of_them(mock_endpoint, path):
    url = _serve(mock_endpoint)
    body = {**BASE, **OWNER_FIELDS}
    assert _raw_post(url, path, json.dumps(body).encode()) == 200
    got = json.loads(mock_endpoint.bodies["/omlx" + path])
    assert not set(OWNER_FIELDS) & set(got), sorted(got)
    for k in BASE:
        assert got[k] == BASE[k], k
    if path == MSG:
        assert got["max_tokens"] == LIMIT
    else:
        assert "max_tokens" not in got


# --- N2: no max_model_len, no request ---------------------------------------------------

MODELS_ROUTES = {
    "discovery 503": (503, {"error": "down"}),
    "empty data": (200, {"data": []}),
    "no data key": (200, {}),
    "model absent": (200, {"data": [{"id": "other", "max_model_len": LIMIT}]}),
    "no max_model_len": (200, {"data": [{"id": MODEL}]}),
    "zero": (200, {"data": [{"id": MODEL, "max_model_len": 0}]}),
    "string": (200, {"data": [{"id": MODEL, "max_model_len": "65536"}]}),
}


@pytest.mark.parametrize("case", sorted(MODELS_ROUTES))
@pytest.mark.parametrize("sent", [32000, None])
def test_n2_without_max_model_len_messages_is_refused(mock_endpoint, case, sent):
    url = _serve(mock_endpoint, models=False)
    mock_endpoint.routes["/omlx/v1/models"] = MODELS_ROUTES[case]
    body = dict(BASE) if sent is None else {**BASE, "max_tokens": sent}
    assert _raw_post(url, MSG, json.dumps(body).encode()) == 502
    assert mock_endpoint.hits["/omlx" + MSG] == 0


def test_n2_discovery_unreachable_route_missing_is_refused(mock_endpoint):
    url = _serve(mock_endpoint, models=False)  # /v1/models answers 404
    body = {**BASE, "max_tokens": 32000}
    assert _raw_post(url, MSG, json.dumps(body).encode()) == 502
    assert mock_endpoint.hits["/omlx" + MSG] == 0


def test_n2_with_max_model_len_messages_is_still_pinned(mock_endpoint):
    url = _serve(mock_endpoint)
    assert _raw_post(url, MSG, json.dumps({**BASE, "max_tokens": 32000}).encode()) == 200
    assert json.loads(mock_endpoint.bodies["/omlx" + MSG])["max_tokens"] == LIMIT


def test_n2_count_tokens_needs_no_discovery(mock_endpoint):
    url = _serve(mock_endpoint, models=False)
    assert _raw_post(url, CNT, json.dumps(BASE).encode()) == 200
    assert mock_endpoint.hits["/omlx/v1/models"] == 0
