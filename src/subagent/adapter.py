"""Per-provider request adapters: a small HTTP proxy on 127.0.0.1 between a
child and a backend that cannot take Claude Code's requests as sent.

A provider that sets `adapter` gets its child's ANTHROPIC_BASE_URL pointed at one
of these proxies instead of at the backend. The proxy rewrites the JSON body
of each POST to /v1/messages and /v1/messages/count_tokens with the named
adapters, in order. Everything else is forwarded untouched:
method, path, query, headers (the key included) and the answer, streamed back
as it arrives. It never logs bodies or headers.

The provider's own base_url stays the backend's, so the health gate and
telemetry keep probing the real host. One proxy per (adapter, upstream) is
started on first use. It is owned: each holder (a Registry, or the anonymous
module owner) is recorded, release(owner) drops that holder, and the proxy
stops when its last holder is gone. A proxy keeps its port for as long as any
holder remains. shutdown() stops every proxy regardless of holders (tests,
process exit). Each proxy also records when a request or an upstream byte last
crossed it (activity()), which the run watchdog reads.

Adapters:

fold_system  llama.cpp's chat template for Qwen3.8 raises "System message must
             be at the beginning" when a {"role": "system"} entry appears in
             `messages`, and Claude Code 2.1.276 sends one (its environment
             block) after the first user message. Each such entry is removed
             and its text folded into the next user message, or the previous
             one when none follows, or the top-level system when there is no
             user message. The top-level `system` stays first and unchanged.

strip_sampling  Removes generation settings so the model server owns sampling,
                thinking budgets and stop sequences. On /v1/messages pins
                max_tokens to the requested model's max_model_len from
                /v1/models because oMLX requires the field; if discovery
                fails the request is blocked (502). On count_tokens no
                max_tokens is forwarded. A failing adapter blocks both paths.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import http.client
import json
import logging
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("sam")

FOLD_SYSTEM = "fold_system"
STRIP_SAMPLING = "strip_sampling"

_SAMPLING_KEYS = frozenset({
    "temperature", "top_p", "top_k", "min_p", "max_tokens", "stop_sequences", "seed",
    "presence_penalty", "frequency_penalty", "repetition_penalty", "thinking",
    "chat_template_kwargs", "thinking_budget", "reasoning_effort", "stop",
    "max_completion_tokens", "enable_thinking", "reasoning", "reasoning_budget",
})

# Sent by the live claude CLI (effort, context edits); the oMLX lane forwards neither.
_EXTRA_STRIP_KEYS = frozenset({"output_config", "context_management"})

_MESSAGES = "/v1/messages"
_COUNT_TOKENS = "/v1/messages/count_tokens"
_ADAPTED_PATHS = (_MESSAGES, _COUNT_TOKENS)

_HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
               "trailer", "trailers", "transfer-encoding", "upgrade", "host", "content-length"}


def _text_blocks(content: Any) -> list[dict[str, Any]]:
    """A system message's content as Anthropic text blocks."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks: list[dict[str, Any]] = []
    for block in content if isinstance(content, list) else []:
        if isinstance(block, dict) and block.get("type") == "text":
            blocks.append({"type": "text", "text": str(block.get("text") or "")})
        elif isinstance(block, str):
            blocks.append({"type": "text", "text": block})
        elif block is not None:
            blocks.append({"type": "text", "text": json.dumps(block)})
    return [b for b in blocks if b["text"]]


def _as_list(content: Any) -> list[Any]:
    if isinstance(content, list):
        return content
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    return []


def fold_system(body: dict[str, Any]) -> dict[str, Any]:
    """`body` with every system-role entry of `messages` folded into a user turn.

    Returns the body unchanged (the same object) when there is nothing to fold.
    """
    messages = body.get("messages")
    if not isinstance(messages, list) or not any(
        isinstance(m, dict) and m.get("role") == "system" for m in messages
    ):
        return body
    out = copy.deepcopy(body)
    kept: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []  # system text waiting for the next user turn
    for message in out["messages"]:
        if not isinstance(message, dict):
            kept.append(message)
            continue
        if message.get("role") == "system":
            pending.extend(_text_blocks(message.get("content")))
            continue
        if message.get("role") == "user" and pending:
            content = _as_list(message.get("content"))
            # tool_result blocks lead a user turn; the folded text goes after them.
            lead = 0
            while lead < len(content) and isinstance(content[lead], dict) \
                    and content[lead].get("type") == "tool_result":
                lead += 1
            message["content"] = content[:lead] + pending + content[lead:]
            pending = []
        kept.append(message)
    if pending:
        last_user = next((m for m in reversed(kept)
                          if isinstance(m, dict) and m.get("role") == "user"), None)
        if last_user is not None:
            last_user["content"] = _as_list(last_user.get("content")) + pending
        else:
            system = out.get("system")
            if isinstance(system, str):
                system = [{"type": "text", "text": system}] if system else []
            out["system"] = (system if isinstance(system, list) else []) + pending
    out["messages"] = kept
    return out


def strip_sampling(body: dict[str, Any], limit: int | None = None) -> dict[str, Any]:
    """Strip generation settings and pin max_tokens; with no limit, drop it.

    Preserve identity on a no-op; discovery is the proxy handler's responsibility.
    """
    removed = (_SAMPLING_KEYS - {"max_tokens"}) | _EXTRA_STRIP_KEYS
    if limit is None:
        # No max_model_len: the client's max_tokens is never forwarded.
        removed = removed | {"max_tokens"}
    if removed.isdisjoint(body) and (limit is None or body.get("max_tokens") == limit):
        return body
    out = {key: value for key, value in body.items() if key not in removed}
    if limit is not None:
        out["max_tokens"] = limit
    return out


def parse_model_limits(info: Any) -> dict[str, int | None] | None:
    """Per-model context limits from a /v1/models response, or None when malformed."""
    data = info.get("data") if isinstance(info, dict) else None
    if not isinstance(data, list):
        return None
    limits: dict[str, int | None] = {}
    for entry in data:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            continue
        value = entry.get("max_model_len")
        if not (type(value) is int and value > 0):
            # llama.cpp reports the served context as meta.n_ctx;
            # n_ctx_train (the trained context) is never used.
            meta = entry.get("meta")
            value = meta.get("n_ctx") if isinstance(meta, dict) else None
        limits[entry["id"]] = value if type(value) is int and value > 0 else None
    return limits


def adapts_path(name: str, path: str) -> bool:
    """Whether the adapter list rewrites requests to `path`."""
    names = [part.strip() for part in name.split(",") if part.strip()]
    return (
        bool(names)
        and all(adapter_name in ADAPTERS for adapter_name in names)
        and path.split("?", 1)[0] in _ADAPTED_PATHS
    )


def needs_model_limit(name: str, path: str) -> bool:
    """Whether the adapter list needs the model limit on this path (strip_sampling)."""
    names = [part.strip() for part in name.split(",")]
    return STRIP_SAMPLING in names and path.split("?", 1)[0] == _MESSAGES


# Unknown model names must not turn into an unbounded stream of /v1/models reads:
# remember a negative answer briefly and bound refreshes per window.
MODEL_NEGATIVE_TTL_SECONDS = 60.0
MODEL_REFRESH_WINDOW_SECONDS = 60.0
MODEL_REFRESH_MAX = 3


def allow_model_refresh(attempts: list[float], now: float) -> bool:
    """Whether another upstream /v1/models read is allowed now.

    `attempts` holds the monotonic timestamps of recent reads. Expired entries
    are pruned in place; the caller holds the model-discovery lock.
    """
    cutoff = now - MODEL_REFRESH_WINDOW_SECONDS
    while attempts and attempts[0] <= cutoff:
        attempts.pop(0)
    return len(attempts) < MODEL_REFRESH_MAX


def blocks_on_error(name: str, path: str) -> bool:
    """Whether a failing adapter blocks this path instead of forwarding it as sent."""
    names = [part.strip() for part in name.split(",")]
    return STRIP_SAMPLING in names and path.split("?", 1)[0] in _ADAPTED_PATHS


ADAPTERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    FOLD_SYSTEM: fold_system,
    STRIP_SAMPLING: strip_sampling,
}


def adapt_body(name: str, path: str, raw: bytes, limit: int | None = None) -> bytes:
    """The body to forward for a request to `path`. Anything that is not a
    JSON object sent to /v1/messages or /v1/messages/count_tokens passes
    through byte for byte."""
    names = [part.strip() for part in name.split(",")]
    path = path.split("?", 1)[0]
    if any(n not in ADAPTERS for n in names) or not raw or path not in _ADAPTED_PATHS:
        return raw
    try:
        body = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(body, dict):
        return raw
    adapted = body
    for adapter_name in names:
        if adapter_name == STRIP_SAMPLING:
            if path == _MESSAGES:
                adapted = strip_sampling(adapted, limit)
            else:
                # count_tokens generates nothing: no max_tokens, client's value included.
                adapted = strip_sampling(adapted)
                if "max_tokens" in adapted:
                    adapted = {k: v for k, v in adapted.items() if k != "max_tokens"}
        else:
            adapted = ADAPTERS[adapter_name](adapted)
    if adapted is body:
        return raw
    # json.loads accepts escaped lone surrogates; keep them escaped on the wire.
    return json.dumps(adapted, ensure_ascii=False).encode("utf-8", errors="backslashreplace")


class AdapterProxy:
    """127.0.0.1:<free port> -> `upstream`, rewriting bodies with adapter `name`."""

    def __init__(self, name: str, upstream: str):
        names = [part.strip() for part in name.split(",")]
        for adapter_name in names:
            if adapter_name not in ADAPTERS:
                raise ValueError(
                    f"unknown adapter {adapter_name!r}; known: {', '.join(ADAPTERS)}")
        parts = urlsplit(upstream)
        self.name = name
        self.upstream = upstream
        host = parts.hostname or "127.0.0.1"
        port = parts.port or (443 if parts.scheme == "https" else 80)
        https = parts.scheme == "https"
        prefix = parts.path.rstrip("/")
        adapter = name
        strip_required = STRIP_SAMPLING in names
        cls = http.client.HTTPSConnection if https else http.client.HTTPConnection
        model_limits: dict[str, int | None] = {}
        negative_models: dict[str, float] = {}
        refresh_attempts: list[float] = []
        model_lock = threading.Lock()
        proxy = self
        self.last_activity = time.monotonic()

        class Handler(BaseHTTPRequestHandler):
            # HTTP/1.0: one request per connection, so a streamed answer ends
            # when the connection closes and needs no length up front.
            protocol_version = "HTTP/1.0"

            def log_message(self, *_args: Any) -> None:
                return

            def _body(self) -> bytes:
                if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                    data = b""
                    while True:
                        size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                        if size == 0:
                            self.rfile.readline()
                            return data
                        data += self.rfile.read(size)
                        self.rfile.readline()
                length = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(length) if length else b""

            def _model_limit(self, model: Any) -> int | None:
                limit = None
                if isinstance(model, str):
                    # Cache hits never wait for discovery of a different model.
                    if model in model_limits:
                        limit = model_limits[model]
                    elif not (negative_models.get(model, 0.0) > time.monotonic()):
                        with model_lock:
                            now = time.monotonic()
                            if model in model_limits:
                                limit = model_limits[model]
                            elif not (negative_models.get(model, 0.0) > now) \
                                    and allow_model_refresh(refresh_attempts, now):
                                refresh_attempts.append(now)
                                self._refresh_models()
                                limit = model_limits.get(model)
                                if limit is not None:
                                    negative_models.pop(model, None)
                                else:
                                    negative_models[model] = (
                                        time.monotonic() + MODEL_NEGATIVE_TTL_SECONDS
                                    )
                if limit is None:
                    log.warning("strip_sampling: model %r has no available max_model_len; "
                                "request blocked",
                                model if isinstance(model, str) else "<missing or invalid>")
                return limit

            def _refresh_models(self) -> None:
                nonlocal model_limits
                headers = {k: v for k, v in self.headers.items()
                           if k.lower() in ("authorization", "x-api-key")}
                conn = cls(host, port, timeout=10)
                try:
                    conn.request("GET", prefix + "/v1/models", headers=headers)
                    resp = conn.getresponse()
                    info = json.loads(resp.read()) if resp.status == 200 else None
                    refreshed = parse_model_limits(info)
                    if refreshed is not None:
                        model_limits = refreshed
                except (OSError, http.client.HTTPException, ValueError):
                    pass  # discovery must not prevent forwarding the message
                finally:
                    conn.close()

            def _forward(self) -> None:
                raw = self._body()
                proxy.last_activity = time.monotonic()
                has_body = self.command in ("POST", "PUT", "PATCH")
                path = self.path.split("?", 1)[0]
                if has_body:
                    try:
                        limit = None
                        if strip_required and path == _MESSAGES:
                            try:
                                body = json.loads(raw)
                            except ValueError:
                                body = None
                            if isinstance(body, dict):
                                limit = self._model_limit(body.get("model"))
                                if limit is None:
                                    self.send_error(502, "model max_model_len unavailable")
                                    return
                        raw = adapt_body(adapter, self.path, raw, limit)
                    except Exception:  # noqa: BLE001
                        if strip_required and path in _ADAPTED_PATHS:
                            log.warning("adapter %s failed; request blocked", adapter,
                                        exc_info=True)
                            self.send_error(502, "request adapter failed")
                            return
                        log.warning("adapter %s failed; forwarding the body as sent", adapter,
                                    exc_info=True)
                headers = {k: v for k, v in self.headers.items()
                           if k.lower() not in _HOP_BY_HOP}
                conn = cls(host, port, timeout=3600)
                try:
                    conn.request(self.command, prefix + self.path,
                                 body=raw if raw or has_body else None, headers=headers)
                    resp = conn.getresponse()
                    proxy.last_activity = time.monotonic()
                except OSError as exc:
                    conn.close()
                    self.send_error(502, f"upstream unreachable: {type(exc).__name__}")
                    return
                try:
                    self.send_response(resp.status, resp.reason)
                    for key, value in resp.getheaders():
                        if key.lower() not in _HOP_BY_HOP:
                            self.send_header(key, value)
                    self.send_header("Connection", "close")
                    self.end_headers()
                    while True:
                        chunk = resp.read1(65536)
                        if not chunk:
                            break
                        proxy.last_activity = time.monotonic()
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except OSError:
                    pass  # the child went away mid-stream
                finally:
                    conn.close()

            do_GET = do_POST = do_HEAD = do_PUT = do_PATCH = do_DELETE = _forward

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True,
                                        name=f"sam-adapter-{name}")
        self._thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


_lock = threading.Lock()
_proxies: dict[tuple[str, str], AdapterProxy] = {}
_holders: dict[tuple[str, str], set[Any]] = {}
# Holder used when nothing names one (the CLI, tests): released only by shutdown().
_ANON = object()
_owner: contextvars.ContextVar[Any] = contextvars.ContextVar("adapter_owner", default=None)


@contextlib.contextmanager
def holding(owner: Any):
    """Within this block, proxies taken without an explicit owner belong to `owner`."""
    token = _owner.set(owner)
    try:
        yield
    finally:
        _owner.reset(token)


def proxy_url(name: str, upstream: str, owner: Any = None) -> str:
    """The local URL that forwards to `upstream` through adapter `name`.

    The caller becomes a holder of the proxy: `owner`, else the owner set by
    holding(), else the anonymous module owner."""
    key = (name, upstream.rstrip("/"))
    who = owner if owner is not None else (_owner.get() or _ANON)
    with _lock:
        proxy = _proxies.get(key)
        if proxy is None:
            proxy = AdapterProxy(name, key[1])
            _proxies[key] = proxy
            log.info("adapter %s on %s -> %s", name, proxy.url, key[1])
        _holders.setdefault(key, set()).add(who)
        return proxy.url


def child_base_url(cfg: Any, owner: Any = None) -> str | None:
    """The base URL a child on `cfg` is given: the provider's own, or the local
    adapter proxy in front of it when the provider sets one."""
    base = getattr(cfg, "base_url", None)
    name = getattr(cfg, "adapter", None)
    if not base or not name:
        return base
    return proxy_url(name, base, owner)


def activity(name: str, upstream: str) -> float | None:
    """Monotonic time a request or upstream byte last crossed the proxy for
    (`name`, `upstream`); None when no such proxy is up. Never creates one."""
    with _lock:
        proxy = _proxies.get((name, upstream.rstrip("/")))
    return proxy.last_activity if proxy is not None else None


def release(owner: Any) -> None:
    """Drop `owner` as a holder; stop each proxy it was the last holder of."""
    stopping: list[AdapterProxy] = []
    with _lock:
        for key in list(_holders):
            holders = _holders[key]
            holders.discard(owner)
            if not holders:
                del _holders[key]
                proxy = _proxies.pop(key, None)
                if proxy is not None:
                    stopping.append(proxy)
    _stop_all(stopping)


def _stop_all(proxies: list[AdapterProxy]) -> None:
    for proxy in proxies:
        try:
            proxy.stop()
        except Exception:  # noqa: BLE001
            log.warning("adapter proxy stop failed", exc_info=True)


def shutdown() -> None:
    """Stop every adapter proxy, whoever holds it."""
    with _lock:
        proxies = list(_proxies.values())
        _proxies.clear()
        _holders.clear()
    _stop_all(proxies)
