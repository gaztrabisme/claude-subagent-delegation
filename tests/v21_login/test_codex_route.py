"""The codex-login route: the host proxy holds the ChatGPT login; the container never does.

Contract (wiki/status/v21-login-spike/REPORT.md, shape C1):
- only POST /backend-api/codex/responses is forwarded; every other method or path is refused
  and never reaches the upstream;
- the proxy reads access_token and account_id from auth.json at request time, in its own
  process, and injects `Authorization: Bearer <access>` and `chatgpt-account-id`;
- the worker's placeholder bearer (the slot token) is replaced, never forwarded;
- the proxy never refreshes and never writes: a changed auth.json is picked up on the next
  request; a missing or malformed file is a 502 with no token in the answer;
- token values never appear in a response or in the proxy's log records.
"""

from __future__ import annotations

import json
import logging

import pytest

from subagent import login_lanes
from subagent.bridge_proxy import Route
from tests.v21_login.conftest import (
    CODEX_BODY,
    CODEX_PATH,
    FAKE_ACCESS,
    FAKE_ACCESS_2,
    FAKE_ACCOUNT,
    FAKE_REFRESH,
    SLOT,
    json_responder,
    make_proxy,
    send,
    sse_responder,
    write_codex_auth,
)

AUTH = [("Authorization", f"Bearer {SLOT}")]


def _route(upstream, auth_path) -> Route:
    real = login_lanes.codex_route_for(auth_path)
    # Same allow list and header provider, pointed at the loopback upstream.
    return Route(
        name=real.name,
        upstream_base=f"http://127.0.0.1:{upstream.server_port}",
        allow=real.allow,
        inject_headers=dict(real.inject_headers),
        local=True,
        default_max_tokens=real.default_max_tokens,
        header_provider=real.header_provider,
    )


@pytest.fixture
def auth_file(tmp_path):
    return write_codex_auth(tmp_path / "home")


def _start(proxies, upstream, auth_file):
    proxy = make_proxy([_route(upstream, auth_file)], api_key_header=None)
    proxies.append(proxy)
    return proxy


def test_the_production_route_points_at_chatgpt_and_allows_one_path(auth_file):
    route = login_lanes.codex_route_for(auth_file)
    assert route.upstream_base == "https://chatgpt.com"
    assert [(m, p) for m, p, _ in route.allow] == [("POST", r"/backend-api/codex/responses")]
    assert all(not keys for _, _, keys in route.allow), "no query keys are allowed"
    assert route.inject_headers == {}, "no static secret on the route object"
    assert route.header_provider is not None


def test_headers_are_injected_and_the_placeholder_is_replaced(proxies, upstream, auth_file):
    proxy = _start(proxies, upstream, auth_file)
    status, _, _ = send(proxy.port, CODEX_PATH, headers=AUTH, body=CODEX_BODY)
    assert status == 200
    [seen] = upstream.state.seen
    headers = seen.lower()
    assert seen.path == CODEX_PATH
    assert headers["authorization"] == [f"Bearer {FAKE_ACCESS}"]
    assert headers["chatgpt-account-id"] == [FAKE_ACCOUNT]
    assert all(SLOT not in value for _, value in seen.headers), "slot token forwarded"
    assert all(FAKE_REFRESH not in value for _, value in seen.headers)


def test_a_worker_supplied_account_header_is_overridden(proxies, upstream, auth_file):
    proxy = _start(proxies, upstream, auth_file)
    status, _, _ = send(proxy.port, CODEX_PATH,
                        headers=AUTH + [("chatgpt-account-id", "attacker")], body=CODEX_BODY)
    assert status == 200
    assert upstream.state.seen[0].lower()["chatgpt-account-id"] == [FAKE_ACCOUNT]


@pytest.mark.parametrize("method,path", [
    ("GET", CODEX_PATH),
    ("GET", "/backend-api/codex/models?client_version=0.160.1"),
    ("GET", "/backend-api/wham/accounts/check"),
    ("GET", "/backend-api/ps/plugins/list?scope=GLOBAL&limit=200"),
    ("POST", "/backend-api/codex/responses/compact"),
    ("POST", "/backend-api/codex/responses?x=1"),
    ("POST", "/v1/responses"),
    ("POST", "/backend-api/codex/../codex/responses"),
])
def test_only_the_responses_path_is_forwarded(proxies, upstream, auth_file, method, path):
    proxy = _start(proxies, upstream, auth_file)
    status, _, body = send(proxy.port, path, headers=AUTH, body=CODEX_BODY if method == "POST"
                           else b"", method=method)
    assert status in (403, 404), (method, path, status)
    assert upstream.state.seen == []
    assert FAKE_ACCESS.encode() not in body


def test_no_slot_token_no_forward(proxies, upstream, auth_file):
    proxy = _start(proxies, upstream, auth_file)
    status, _, _ = send(proxy.port, CODEX_PATH, headers=[("Authorization", "Bearer nope")],
                        body=CODEX_BODY)
    assert status == 403
    assert upstream.state.seen == []


def test_auth_json_is_read_per_request(proxies, upstream, auth_file):
    proxy = _start(proxies, upstream, auth_file)
    assert send(proxy.port, CODEX_PATH, headers=AUTH, body=CODEX_BODY)[0] == 200
    write_codex_auth(auth_file.parent, access=FAKE_ACCESS_2)
    assert send(proxy.port, CODEX_PATH, headers=AUTH, body=CODEX_BODY)[0] == 200
    first, second = (s.lower()["authorization"] for s in upstream.state.seen)
    assert first == [f"Bearer {FAKE_ACCESS}"]
    assert second == [f"Bearer {FAKE_ACCESS_2}"]


def test_the_proxy_never_writes_auth_json(proxies, upstream, auth_file):
    before = (auth_file.read_bytes(), auth_file.stat().st_mtime_ns)
    proxy = _start(proxies, upstream, auth_file)
    for _ in range(3):
        send(proxy.port, CODEX_PATH, headers=AUTH, body=CODEX_BODY)
    assert (auth_file.read_bytes(), auth_file.stat().st_mtime_ns) == before
    assert sorted(p.name for p in auth_file.parent.iterdir()) == ["auth.json"]


@pytest.mark.parametrize("content", [
    None, b"", b"not json", b"[]", b'{"tokens": {}}',
    b'{"tokens": {"access_token": "", "account_id": "a"}}',
    b'{"tokens": {"access_token": "x\\r\\nInjected: 1", "account_id": "a"}}',
    b'{"tokens": {"access_token": "abc", "account_id": 5}}',
])
def test_a_missing_or_malformed_auth_file_is_502_and_nothing_forwarded(
        proxies, upstream, auth_file, content):
    if content is None:
        auth_file.unlink()
    else:
        auth_file.write_bytes(content)
    proxy = _start(proxies, upstream, auth_file)
    status, _, body = send(proxy.port, CODEX_PATH, headers=AUTH, body=CODEX_BODY)
    assert status == 502
    assert upstream.state.seen == []
    assert proxy.stats()["tokens_used"] == 0


def test_an_echoed_token_is_redacted_in_json_and_sse(proxies, upstream, auth_file):
    proxy = _start(proxies, upstream, auth_file)
    upstream.state.responder = json_responder(
        json.dumps({"echo": FAKE_ACCESS, "acct": FAKE_ACCOUNT}).encode(),
        extra_headers={"X-Echo": FAKE_ACCESS})
    status, headers, body = send(proxy.port, CODEX_PATH, headers=AUTH, body=CODEX_BODY)
    assert status == 200
    assert FAKE_ACCESS.encode() not in body and FAKE_ACCOUNT.encode() not in body
    assert all(FAKE_ACCESS not in v for _, v in headers)

    half = len(FAKE_ACCESS) // 2
    upstream.state.responder = sse_responder([
        b"data: {\"t\": \"" + FAKE_ACCESS[:half].encode(),
        FAKE_ACCESS[half:].encode() + b"\"}\n\n",
    ])
    status, _, body = send(proxy.port, CODEX_PATH, headers=AUTH, body=CODEX_BODY)
    assert status == 200
    assert FAKE_ACCESS.encode() not in body


def test_no_token_in_log_records(proxies, upstream, auth_file, caplog):
    caplog.set_level(logging.DEBUG)
    proxy = _start(proxies, upstream, auth_file)
    send(proxy.port, CODEX_PATH, headers=AUTH, body=CODEX_BODY)
    auth_file.write_bytes(b"not json")
    send(proxy.port, CODEX_PATH, headers=AUTH, body=CODEX_BODY)
    text = caplog.text
    for secret in (FAKE_ACCESS, FAKE_ACCOUNT, FAKE_REFRESH):
        assert secret not in text


def test_read_codex_auth_errors_never_carry_values(auth_file):
    auth_file.write_bytes(b'{"tokens": {"access_token": "abc", "account_id": 5}}')
    with pytest.raises(login_lanes.LoginAuthError) as info:
        login_lanes.codex_auth_headers(auth_file)
    assert "abc" not in str(info.value)
