"""ADP-1d (S177): strip_sampling pins max_tokens to the served context of a llama.cpp model.

llama.cpp's /v1/models entry has no `max_model_len`; it has `meta.n_ctx` (the served context)
and `meta.n_ctx_train` (what the model was trained for). Required:
- `max_model_len` present (oMLX): pinned to it, exactly as before, even when `meta.n_ctx` is there;
- else `meta.n_ctx` when it is a positive int (not a bool): pinned to it, never to `n_ctx_train`;
- else (neither, or `n_ctx` bool, non-positive or non-int): the request is blocked, 502, and
  nothing reaches the upstream;
- the smoke's `_model_max_len` reads the same way.
Offline: fake model server on loopback; no real endpoint."""

from __future__ import annotations

import pytest

from subagent import adapter
from subagent.adapter import AdapterProxy

from ..adp1._support import HttpChild, make_registry, omlx_provider, wait_until
from ._support import (
    MODEL,
    N_CTX,
    N_CTX_TRAIN,
    ModelServer,
    llama_entry,
    load_smoke,
    omlx_entry,
    post_messages,
)


@pytest.fixture(autouse=True)
def _clean_relays():
    adapter.shutdown()
    yield
    adapter.shutdown()


def _through_proxy(entries):
    """Post one request through a strip_sampling proxy; (status, upstream POST bodies)."""
    with ModelServer(entries) as up:
        proxy = AdapterProxy("strip_sampling", up.url)
        try:
            status = post_messages(proxy.url)
        finally:
            proxy.stop()
        return status, list(up.posts)


# --- the llama.cpp fallback (red on base) -------------------------------------------------

def test_llamacpp_model_is_pinned_to_n_ctx_through_the_proxy():
    status, posts = _through_proxy([llama_entry()])
    assert status == 200, f"request was refused with {status}"
    assert len(posts) == 1 and posts[0]["max_tokens"] == N_CTX
    assert posts[0]["max_tokens"] != N_CTX_TRAIN
    assert "temperature" not in posts[0] and "top_p" not in posts[0]


def test_the_pin_follows_whatever_n_ctx_the_server_reports():
    status, posts = _through_proxy([llama_entry(n_ctx=8192, n_ctx_train=131072)])
    assert status == 200 and posts[0]["max_tokens"] == 8192


def test_llamacpp_model_is_pinned_through_a_registry_run_and_its_relay(tmp_path, monkeypatch):
    with ModelServer([llama_entry()]) as up:
        reg = make_registry(tmp_path, monkeypatch, lambda a, e: HttpChild(a, e, requests=1),
                            omlx_provider(up.url))
        try:
            reg.create_agent("t", tmp_path, "omlx").delegate("work", "true")
            assert wait_until(lambda: up.posts, 15), "the upstream never received the request"
            assert up.posts[0]["max_tokens"] == N_CTX
            assert "temperature" not in up.posts[0]
        finally:
            reg.shutdown()


def test_the_smoke_reads_n_ctx_for_a_llamacpp_model():
    smoke = load_smoke()
    with ModelServer([llama_entry()]) as up:
        assert smoke._model_max_len(up.url, MODEL) == N_CTX


# --- guards: green on base and must stay green ----------------------------------------------

def test_guard_omlx_shape_is_pinned_to_max_model_len():
    status, posts = _through_proxy([omlx_entry(32768)])
    assert status == 200 and posts[0]["max_tokens"] == 32768


def test_guard_max_model_len_wins_over_meta_n_ctx():
    entry = {**omlx_entry(32768), "meta": {"n_ctx": N_CTX, "n_ctx_train": N_CTX_TRAIN}}
    status, posts = _through_proxy([entry])
    assert status == 200 and posts[0]["max_tokens"] == 32768


def test_guard_smoke_keeps_reading_max_model_len():
    smoke = load_smoke()
    with ModelServer([omlx_entry(32768)]) as up:
        assert smoke._model_max_len(up.url, MODEL) == 32768


def test_guard_neither_field_is_blocked_with_502():
    status, posts = _through_proxy([{"id": MODEL, "object": "model"}])
    assert status == 502 and posts == []


def test_guard_n_ctx_train_alone_is_never_used():
    entry = {"id": MODEL, "meta": {"n_ctx_train": N_CTX_TRAIN}}
    status, posts = _through_proxy([entry])
    assert status == 502 and posts == []


def test_guard_meta_that_is_not_an_object_is_treated_as_missing():
    status, posts = _through_proxy([{"id": MODEL, "meta": "oops"}])
    assert status == 502 and posts == []


@pytest.mark.parametrize("bad", [True, False, 0, -4096, 65536.0, "65536", None, [65536]],
                         ids=lambda v: repr(v))
def test_guard_bad_n_ctx_is_treated_as_missing(bad):
    status, posts = _through_proxy([llama_entry(n_ctx=bad)])
    assert status == 502 and posts == [], f"n_ctx={bad!r} must not be used"


@pytest.mark.parametrize("bad", [True, 0, -1, "65536", None], ids=lambda v: repr(v))
def test_guard_smoke_ignores_a_bad_n_ctx(bad):
    smoke = load_smoke()
    with ModelServer([llama_entry(n_ctx=bad)]) as up:
        assert smoke._model_max_len(up.url, MODEL) is None


def test_the_smoke_never_reads_n_ctx_train_and_finds_the_named_model():
    smoke = load_smoke()
    with ModelServer([{"id": MODEL, "meta": {"n_ctx_train": N_CTX_TRAIN}},
                      llama_entry(model="other")]) as up:
        assert smoke._model_max_len(up.url, MODEL) is None
        assert smoke._model_max_len(up.url, "other") == N_CTX
