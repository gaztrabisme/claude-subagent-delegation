"""Offline pieces for the oMLX pin tests (copy of tests/omlx_paths/_support.py with a
configurable fake CLI body and a configurable /v1/models): a fake oMLX upstream on loopback, a fake
Claude Code CLI that talks HTTP to it, and a guard that keeps every connection away
from the real oMLX port."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import stat
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
REAL_OMLX_PORT = 8000
USER_MODEL = "Swift1.5-Qwen3.8-Flash-Next-oQ3.5e-mtp"
SMOKE_MODEL = "Qwen3.6-35B-A3B-OptiQ-4bit-REAP-19B"


def load_script(name: str):
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(f"omlx_smoke_{name}", SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# S157: max_tokens may be sent, pinned to max_model_len; nothing else may be.
GENERATION_FIELDS = (
    "temperature", "top_p", "top_k", "min_p", "typical_p", "presence_penalty",
    "frequency_penalty", "repetition_penalty", "repeat_penalty", "seed",
    "max_completion_tokens", "reasoning", "reasoning_effort", "thinking",
    "thinking_budget", "reasoning_budget", "enable_thinking", "preserve_thinking")
MAX_MODEL_LEN = 65536


def sampling_fields(body: dict) -> list[str]:
    """Every generation parameter other than max_tokens present in a request body."""
    found = [k for k in GENERATION_FIELDS if k in body]
    template = body.get("chat_template_kwargs")
    if isinstance(template, dict):
        found += [f"chat_template_kwargs.{k}" for k in ("enable_thinking", "thinking_budget")
                  if k in template]
    return found


class FakeUpstream:
    """An oMLX stand-in: records every request, serves /v1/models and /v1/messages only."""

    def __init__(self, models: tuple[str, ...] = (USER_MODEL, SMOKE_MODEL),
                 max_model_len: int | None = MAX_MODEL_LEN):
        self.records: list[dict] = []
        self.models = models
        self.max_model_len = max_model_len
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_a):
                return

            def _read(self) -> bytes:
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def _send(self, status: int, payload: bytes, ctype="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):  # noqa: N802
                upstream.records.append({"method": "GET", "path": self.path, "body": None})
                if self.path.split("?")[0] == "/v1/models":
                    data = [{"id": m} if upstream.max_model_len is None
                            else {"id": m, "max_model_len": upstream.max_model_len}
                            for m in upstream.models]
                    self._send(200, json.dumps({"data": data}).encode())
                else:
                    self._send(404, b'{"error":"not found"}')

            def do_POST(self):  # noqa: N802
                raw = self._read()
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = None
                upstream.records.append({"method": "POST", "path": self.path, "body": body})
                if self.path.split("?")[0] == "/v1/messages":
                    msg = {"id": "msg_1", "type": "message", "role": "assistant",
                           "model": (body or {}).get("model"), "stop_reason": "end_turn",
                           "content": [{"type": "text", "text": "ok"}],
                           "usage": {"input_tokens": 1, "output_tokens": 1}}
                    self._send(200, json.dumps(msg).encode())
                else:
                    self._send(404, b'{"error":"not found"}')

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()

    @property
    def messages(self) -> list[dict]:
        return [r for r in self.records if r["method"] == "POST"]


FAKE_CLI_SOURCE = r'''
import json, os, sys, urllib.request, urllib.error
args = sys.argv[1:]
if "--version" in args:
    print("2.1.276 (fake)"); sys.exit(0)
def flag(name, default=""):
    return args[args.index(name) + 1] if name in args else default
model = flag("--model", "")
base = os.environ.get("ANTHROPIC_BASE_URL", "").rstrip("/")
assert ":8000" not in base.split("//", 1)[-1].split("/", 1)[0], "refusing the real oMLX port"
small = (os.environ.get("ANTHROPIC_SMALL_FAST_MODEL")
         or os.environ.get("ANTHROPIC_DEFAULT_HAIKU_MODEL") or "claude-haiku-4-5-20251001")
session = "fake-session-1"
def event(o): print(json.dumps(o), flush=True)
event({"type": "system", "subtype": "init", "session_id": session, "model": model, "cwd": os.getcwd()})
ok = True
# What Claude Code sends: a streamed main request and a non-streamed background one,
# both with generation parameters of its own.
for name, stream in ((model, True), (small, False)):
    extra = {"max_tokens": 32000, "temperature": 1, "top_p": 0.95, "top_k": 40,
             "thinking": {"type": "enabled", "budget_tokens": 31999}}
    side = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_body.json")
    if os.path.exists(side):
        extra = json.load(open(side))
    body = {"model": name, **extra, "stream": stream,
            "system": [{"type": "text", "text": "x"}],
            "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]}
    req = urllib.request.Request(base + "/v1/messages?beta=true", method="POST",
                                 data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json",
                                          "x-api-key": "k", "authorization": "Bearer k"})
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except (urllib.error.URLError, OSError):
        ok = False
if not ok:
    sys.exit(1)
event({"type": "assistant", "session_id": session, "message": {"content": [{"type": "text", "text": "done"}]}})
event({"type": "result", "subtype": "success", "is_error": False, "result": "done",
       "session_id": session, "num_turns": 1, "usage": {"input_tokens": 3, "output_tokens": 2}})
'''


def write_fake_cli(directory: Path, name: str = "fake_claude_http",
                   body_fields: dict | None = None) -> Path:
    """The fake CLI; `body_fields` replaces its generation fields (max_tokens, temperature...)."""
    path = directory / name
    if body_fields is not None:
        (directory / "fake_body.json").write_text(json.dumps(body_fields))
    path.write_text(f"#!{sys.executable}\n{FAKE_CLI_SOURCE}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def write_user_config(base_url: str, binary: Path, model: str = USER_MODEL) -> Path:
    """The owner's ~/.config/subagent/config.toml for oMLX, as stated by the owner."""
    directory = Path(os.environ["XDG_CONFIG_HOME"]) / "subagent"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "config.toml"
    path.write_text(
        "[providers.omlx]\n"
        'driver = "claude"\n'
        'isolation = "host"\n'
        f'base_url = "{base_url}"\n'
        f'model = "{model}"\n'
        'vendor = "omlx"\n'
        'adapter = "strip_sampling"\n'
        "local = true\n"
        'api_key = "local"\n'
        f'binary = "{binary}"\n')
    return path


def forbid_real_omlx(monkeypatch) -> None:
    """Any in-process connection to 127.0.0.1:8000 raises; the fake CLI asserts the same."""
    real = socket.socket.connect

    def guarded(self, address, *a, **k):
        if isinstance(address, tuple) and len(address) >= 2 and address[1] == REAL_OMLX_PORT:
            raise AssertionError("test tried to reach 127.0.0.1:8000")
        return real(self, address, *a, **k)

    monkeypatch.setattr(socket.socket, "connect", guarded)
