"""The agy (Gemini) token-copy lane: CONNECT allowlist, login volume mount, copy-out scan.

- egress: CONNECT to cloudcode-pa.googleapis.com:443 or oauth2.googleapis.com:443 only, from the
  slot subnet only, to a public address only; plain HTTP, other hosts and ports are refused;
- the worker gets the per-lane login volume read-only at one fixed path, HTTPS_PROXY at the slot
  gateway, and no API key or host value;
- copy-out refuses a file that carries a Google OAuth access or refresh token.
"""

from __future__ import annotations

import json
import socket
import threading

import pytest

from subagent import container_driver, login_lanes, staging
from subagent.login_egress import ConnectAllowlistProxy
from subagent.runs import COMPLETED, Registry
from subagent.telemetry.trace import Trace
from tests.conftest import make_settings
from tests.p2_isolation.conftest import GOOD, TAG
from tests.v21_login.conftest import FAKE_GOOGLE_ACCESS, FAKE_GOOGLE_REFRESH, wait

LANE = "gm"
VOLUME = "subagent-login-gemini"
AGY_DIGEST = "sha256:" + "e" * 64


def agy_provider(**over):
    table = {
        "driver": "antigravity",
        "vendor": "gemini",
        "model": "gemini-x",
        "isolation": "container",
        "login_volume": VOLUME,
        "binary": "/nonexistent/host-agy",
        "pricing": {"kind": "flat_plan"},
    }
    table.update(over)
    return table


# ---- CONNECT allowlist ------------------------------------------------------------------------


class Echo:
    """A loopback TCP server standing in for the vendor: echoes bytes back."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.dials = 0
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.dials += 1
            data = conn.recv(1024)
            conn.sendall(b"echo:" + data)
            conn.close()


@pytest.fixture
def echo():
    server = Echo()
    yield server
    server.sock.close()


def _proxy(echo, *, sources=("127.0.0.1/32",), resolve=("93.184.216.34",), private=False):
    seen: list[tuple[str, int]] = []

    def connector(address, port):
        seen.append((address, port))
        return socket.create_connection(("127.0.0.1", echo.port), timeout=5)

    proxy = ConnectAllowlistProxy(
        bind_host="127.0.0.1", bind_port=0, allowed_sources=list(sources),
        allow_hosts=login_lanes.AGY_LOGIN_HOSTS,
        resolver=lambda host: list(resolve), connector=connector, allow_private=private,
        refuse_sources=(),  # client and bind share 127.0.0.1 here
    )
    proxy.start()
    return proxy, seen


def _exchange(port: int, request: bytes, then: bytes = b"") -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(request)
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(4096)
            if not chunk:
                return head
            head += chunk
        if then and head.startswith(b"HTTP/1.1 200"):
            sock.sendall(then)
            rest = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                rest += chunk
            return head + rest
        return head


@pytest.mark.parametrize("host", login_lanes.AGY_LOGIN_HOSTS)
def test_allowed_hosts_tunnel(echo, host):
    proxy, seen = _proxy(echo)
    try:
        hello = client_hello(host)
        out = _exchange(proxy.port, f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n"
                        .encode(), then=hello)
    finally:
        proxy.stop()
    assert out.startswith(b"HTTP/1.1 200"), out
    assert out.endswith(b"echo:" + hello)
    assert seen == [("93.184.216.34", 443)], "dialled the resolved public address on 443"


def test_the_allowlist_is_exactly_the_two_google_hosts():
    assert set(login_lanes.AGY_LOGIN_HOSTS) == {
        "cloudcode-pa.googleapis.com", "oauth2.googleapis.com"}


@pytest.mark.parametrize("request_bytes", [
    b"CONNECT generativelanguage.googleapis.com:443 HTTP/1.1\r\n\r\n",
    b"CONNECT www.googleapis.com:443 HTTP/1.1\r\n\r\n",
    b"CONNECT cloudcode-pa.googleapis.com:80 HTTP/1.1\r\n\r\n",
    b"CONNECT cloudcode-pa.googleapis.com:8443 HTTP/1.1\r\n\r\n",
    b"CONNECT cloudcode-pa.googleapis.com HTTP/1.1\r\n\r\n",
    b"CONNECT evil.cloudcode-pa.googleapis.com:443 HTTP/1.1\r\n\r\n",
    b"CONNECT cloudcode-pa.googleapis.com.evil.test:443 HTTP/1.1\r\n\r\n",
    b"CONNECT 93.184.216.34:443 HTTP/1.1\r\n\r\n",
    b"GET http://oauth2.googleapis.com/token HTTP/1.1\r\nHost: oauth2.googleapis.com\r\n\r\n",
    b"POST https://oauth2.googleapis.com/token HTTP/1.1\r\n\r\n",
    b"connect cloudcode-pa.googleapis.com:443 HTTP/1.1\r\n\r\n",
])
def test_everything_else_is_refused_and_never_dialled(echo, request_bytes):
    proxy, seen = _proxy(echo)
    try:
        out = _exchange(proxy.port, request_bytes)
    finally:
        proxy.stop()
    assert out.startswith(b"HTTP/1.1 403"), out
    assert seen == [] and echo.dials == 0


def test_a_client_outside_the_slot_subnet_is_refused(echo):
    proxy, seen = _proxy(echo, sources=("10.77.3.0/24",))
    try:
        out = _exchange(proxy.port, b"CONNECT oauth2.googleapis.com:443 HTTP/1.1\r\n\r\n")
    finally:
        proxy.stop()
    assert out.startswith(b"HTTP/1.1 403") and seen == []


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "192.0.2.17", "169.254.1.1",
                                     "::1", "fd00::1"])
def test_a_host_that_resolves_to_a_private_address_is_not_dialled(echo, address):
    proxy, seen = _proxy(echo, resolve=(address,))
    try:
        out = _exchange(proxy.port, b"CONNECT oauth2.googleapis.com:443 HTTP/1.1\r\n\r\n")
    finally:
        proxy.stop()
    assert out.startswith(b"HTTP/1.1 502") and seen == []


# ---- harness and dispatch -----------------------------------------------------------------------


def _cfg(tmp_path, **over):
    return make_settings(tmp_path, providers={LANE: agy_provider(**over)}).providers[LANE]


def test_harness_shape(tmp_path):
    cfg = _cfg(tmp_path)
    harness = container_driver.harness_for(cfg)
    assert harness.env_role == "gemini-login"
    assert harness.needs_key is False
    assert harness.mounts(cfg) == [(VOLUME, "/run/subagent-login")]
    argv = harness.argv(cfg, None, "say ok", None)
    assert argv[:2] == ["sh", "-c"] and "exec agy" in argv[2]
    assert "/run/subagent-login" in argv[2] and "cp -R" not in argv[2]
    assert argv[-2:] == ["--model", "gemini-x"]
    env = harness.env(cfg, None)
    assert set(env) <= {"PATH", "HOME", "LANG", "TERM"} and env["HOME"].startswith("/tmp/")
    assert harness.image(cfg, None) == "subagent-agy:v1"


@pytest.mark.parametrize("bad", ["gemini", "subagent-login-", "subagent-login-A",
                                 "subagent-login-x/../y", "subagent-login-" + "a" * 60])
def test_a_bad_login_volume_name_is_refused(tmp_path, bad):
    cfg = _cfg(tmp_path, login_volume=bad)
    with pytest.raises(ValueError):
        container_driver.harness_for(cfg)


def test_the_backend_refuses_any_other_mount():
    from subagent.vm import SpawnRefused, _checked_login_mounts

    assert _checked_login_mounts([(VOLUME, "/run/subagent-login")]) == [
        (VOLUME, "/run/subagent-login")]
    for bad in [("slot-vol", "/run/subagent-login"), (VOLUME, "/workspace"),
                (VOLUME, "/home/worker"), ("/Users/x/.gemini", "/run/subagent-login"),
                (VOLUME, "/run/subagent-login/../x")]:
        with pytest.raises(SpawnRefused):
            _checked_login_mounts([bad])


@pytest.fixture
def agy_lane(tmp_path, lane_env, make_lane_settings, monkeypatch):
    lock = tmp_path / "vm_images.lock"
    lock.write_text(json.dumps({TAG: GOOD, "subagent-agy:v1": AGY_DIGEST}))
    lane_env.add_image("subagent-agy:v1", AGY_DIGEST)
    from pathlib import Path

    stream = (Path(__file__).resolve().parents[1] / "p4c" / "fixtures"
              / "success.stdout.jsonl").read_text()
    lane_env.scenario(execute=False, run_stdout=stream)
    started: list = []

    class StubConnect:
        def __init__(self, **kwargs):
            started.append(kwargs)

        def start(self):
            pass

        def stop(self):
            pass

        def stats(self):
            return {}

    import subagent.login_egress as egress

    monkeypatch.setattr(egress, "ConnectAllowlistProxy", StubConnect)
    settings = make_lane_settings(provider=None, providers={LANE: agy_provider()})
    return settings, started


def test_a_login_lane_run_mounts_the_volume_read_only_and_uses_the_connect_proxy(
        tmp_path, lane_env, agy_lane, proxy, worktree):
    settings, started = agy_lane
    reg = Registry(settings, start_reaper=False, trace=Trace(tmp_path / "trace.jsonl"))
    try:
        agent = reg.create_agent("gm", worktree, provider=LANE, fallback="none")
        run = wait(agent.delegate("say ok", "true"))
    finally:
        reg.shutdown()
    assert proxy.calls == [], "no BridgeProxy route: the worker holds its own login"
    [kwargs] = started
    assert kwargs["allow_hosts"] == login_lanes.AGY_LOGIN_HOSTS
    assert kwargs["allowed_sources"] and "/" in kwargs["allowed_sources"][0]
    [worker] = lane_env.worker_runs()
    parsed = worker["parsed"]
    assert parsed["mounts"] == [
        f"type=volume,source={VOLUME},target=/run/subagent-login,readonly"]
    env = dict(item.split("=", 1) for item in parsed["env"])
    assert env["HTTPS_PROXY"].startswith("http://")
    assert not {"GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GEMINI_BASE_URL"} & set(env)
    # The verify container never gets the login volume.
    verifies = lane_env.named_runs("subagent-verify-")
    assert verifies and all(v["parsed"]["mounts"] == [] for v in verifies)
    assert run.state == COMPLETED, (run.state, run.error)


# ---- copy-out secret scan -------------------------------------------------------------------


@pytest.mark.parametrize("token", [FAKE_GOOGLE_REFRESH, FAKE_GOOGLE_ACCESS])
def test_copy_out_refuses_a_file_carrying_a_google_token(tmp_path, token):
    host = tmp_path / "host"
    host.mkdir()
    (host / "keep.py").write_text("x = 1\n")
    (tmp_path / "stage0").mkdir()
    baseline = staging.copy_in(host, tmp_path / "stage0", tracked_only=False)
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "keep.py").write_text("x = 2\n")
    (stage / "creds.json").write_text(json.dumps({"refresh_token": token}))
    (stage / "notes.md").write_text(f"see {token} here\n")
    report = staging.copy_out(stage, host, baseline, allowed_write_paths=["**"])
    assert "creds.json" in report.refused and "notes.md" in report.refused
    assert not (host / "creds.json").exists() and not (host / "notes.md").exists()
    assert (host / "keep.py").read_text() == "x = 2\n", "clean files still copy out"
    assert token not in json.dumps(report.refused)


def test_copy_out_refuses_an_edit_that_adds_a_token_to_a_tracked_file(tmp_path):
    host = tmp_path / "host"
    host.mkdir()
    (host / "app.py").write_text("x = 1\n")
    (tmp_path / "stage0").mkdir()
    baseline = staging.copy_in(host, tmp_path / "stage0", tracked_only=False)
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "app.py").write_text(f"TOKEN = '{FAKE_GOOGLE_REFRESH}'\n")
    report = staging.copy_out(stage, host, baseline, allowed_write_paths=["**"])
    assert "app.py" in report.refused
    assert (host / "app.py").read_text() == "x = 1\n"


def test_the_trace_redactor_knows_google_tokens():
    from subagent.secrets import redact_secrets as redact

    for token in (FAKE_GOOGLE_ACCESS, FAKE_GOOGLE_REFRESH):
        assert token not in redact(f"result: {token} end")


# ---- review r1 --------------------------------------------------------------------------------


def test_a_refused_request_line_never_reaches_the_log(echo, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    proxy, _ = _proxy(echo)
    try:
        _exchange(proxy.port, f"GET /{FAKE_GOOGLE_ACCESS} HTTP/1.1\r\n\r\n".encode())
        _exchange(proxy.port, f"CONNECT {FAKE_GOOGLE_REFRESH}:443 HTTP/1.1\r\n\r\n".encode())
    finally:
        proxy.stop()
    assert FAKE_GOOGLE_ACCESS not in caplog.text and FAKE_GOOGLE_REFRESH not in caplog.text


def test_the_gateway_address_itself_is_not_a_client(echo):
    """Host processes reach the proxy from the gateway address; only slot guests may tunnel."""
    seen: list = []
    proxy = ConnectAllowlistProxy(
        bind_host="127.0.0.1", bind_port=0, allowed_sources=["127.0.0.0/8"],
        allow_hosts=login_lanes.AGY_LOGIN_HOSTS, resolver=lambda h: ["93.184.216.34"],
        connector=lambda a, p: seen.append(a))
    proxy.start()
    try:
        out = _exchange(proxy.port, b"CONNECT oauth2.googleapis.com:443 HTTP/1.1\r\n\r\n")
    finally:
        proxy.stop()
    assert out.startswith(b"HTTP/1.1 403") and seen == []


def test_copy_out_refuses_a_token_in_a_symlink_target_or_a_name(tmp_path):
    host = tmp_path / "host"
    host.mkdir()
    (host / "keep.py").write_text("x = 1\n")
    (tmp_path / "stage0").mkdir()
    baseline = staging.copy_in(host, tmp_path / "stage0", tracked_only=False)
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "keep.py").write_text("x = 1\n")
    (stage / "link").symlink_to(FAKE_GOOGLE_ACCESS)
    named = stage / ("d" + FAKE_GOOGLE_ACCESS)
    named.mkdir()
    (named / "f.txt").write_text("plain\n")
    report = staging.copy_out(stage, host, baseline, allowed_write_paths=["**"])
    assert not (host / "link").is_symlink() and not (host / "link").exists()
    assert not any(FAKE_GOOGLE_ACCESS in p.name for p in host.iterdir())
    assert FAKE_GOOGLE_ACCESS not in json.dumps(report.refused)


# ---- the real agy login file format (key names from the owner's login; values fake) ---------

AGY_TOKEN_PATH = ".gemini/antigravity-cli/antigravity-oauth-token"
FAKE_REAL_REFRESH = "1//0" + "eFakeRealShape" + "Q" * (127 - 4 - 14)  # real length: 127


def agy_token_file() -> str:
    return json.dumps({
        "token": {
            "access_token": FAKE_GOOGLE_ACCESS,
            "token_type": "Bearer",
            "refresh_token": FAKE_REAL_REFRESH,
            "expiry": "2026-12-19T08:33:43.000000000Z",
            "expires_in": 3599,
        },
        "auth_method": "consumer",
        "id_token_email": "owner@example.invalid",
    })


def test_copy_out_refuses_a_copy_of_the_agy_login_file(tmp_path):
    assert len(FAKE_REAL_REFRESH) == 127
    host = tmp_path / "host"
    host.mkdir()
    (host / "app.py").write_text("x = 1\n")
    (tmp_path / "stage0").mkdir()
    baseline = staging.copy_in(host, tmp_path / "stage0", tracked_only=False)
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "app.py").write_text("x = 1\n")
    target = stage / AGY_TOKEN_PATH
    target.parent.mkdir(parents=True)
    target.write_text(agy_token_file())
    (stage / "token.json").write_text(agy_token_file())
    # The refresh token alone, as a worker might paste it.
    (stage / "rt.txt").write_text(FAKE_REAL_REFRESH + "\n")
    report = staging.copy_out(stage, host, baseline, allowed_write_paths=["**"])
    for rel in (AGY_TOKEN_PATH, "token.json", "rt.txt"):
        assert rel in report.refused, rel
        assert not (host / rel).exists(), rel
    assert FAKE_REAL_REFRESH not in json.dumps(report.refused)


def test_the_redactor_masks_the_agy_login_file(tmp_path):
    from subagent.secrets import redact_secrets

    out = redact_secrets(agy_token_file())
    assert FAKE_REAL_REFRESH not in out and FAKE_GOOGLE_ACCESS not in out


# ---- only the login file (and two small state files) is copied from the volume --------------


def _run_login_script(tmp_path, volume_files: dict[str, str]):
    """Run the harness's in-container script on the host with a fake volume and a fake agy."""
    import subprocess

    volume = tmp_path / "vol"
    for rel, text in volume_files.items():
        path = volume / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    home = tmp_path / "home"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    agy = bindir / "agy"
    agy.write_text('#!/bin/sh\ncd "$HOME" && find . -type f | sort\necho "args:$*"\n')
    agy.chmod(0o755)
    cfg = make_settings(tmp_path, providers={LANE: agy_provider()}).providers[LANE]
    argv = login_lanes.agy_login_argv(cfg, None, "say ok", None)
    script = argv[2].replace(login_lanes.AGY_LOGIN_MOUNT, str(volume))
    out = subprocess.run(["sh", "-c", script, *argv[3:]], capture_output=True, text=True,
                         env={"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(home)})
    return out


def test_only_the_token_and_small_state_files_reach_the_worker_home(tmp_path):
    base = ".gemini/antigravity-cli/"
    out = _run_login_script(tmp_path, {
        base + "antigravity-oauth-token": "{}",
        base + "installation_id": "id",
        base + "cache/onboarding.json": "{}",
        base + "cli.log": "log",
        base + "conversations/c.db": "db",
        base + "brain/x/.system_generated/logs/transcript.jsonl": "{}",
        ".gemini/config/config.json": "{}",
    })
    assert out.returncode == 0, out.stderr
    listed = [line for line in out.stdout.splitlines() if line.startswith("./")]
    assert listed == sorted([
        "./" + base + "antigravity-oauth-token",
        "./" + base + "cache/onboarding.json",
        "./" + base + "installation_id",
    ])
    assert "args:-p say ok" in out.stdout


def test_a_volume_without_the_token_fails_before_agy_runs(tmp_path):
    out = _run_login_script(tmp_path, {".gemini/antigravity-cli/installation_id": "id"})
    assert out.returncode != 0
    assert "args:" not in out.stdout


# ---- cross-family review (DeepSeek) r1 --------------------------------------------------------


def client_hello(sni: str | None) -> bytes:
    """A minimal TLS ClientHello record, with an SNI extension when `sni` is given."""
    import struct

    ext = b""
    if sni is not None:
        name = sni.encode()
        entry = b"\x00" + struct.pack(">H", len(name)) + name
        body = struct.pack(">H", len(entry)) + entry
        ext = struct.pack(">HH", 0, len(body)) + body
    hello = (b"\x03\x03" + b"\x11" * 32 + b"\x00" + b"\x00\x02\x13\x01" + b"\x01\x00"
             + struct.pack(">H", len(ext)) + ext)
    handshake = b"\x01" + struct.pack(">I", len(hello))[1:] + hello
    return b"\x16\x03\x01" + struct.pack(">H", len(handshake)) + handshake


def _tunnel(port: int, host: str, payloads: list[bytes]) -> bytes:
    import time

    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(4096)
            if not chunk:
                return head
            head += chunk
        for piece in payloads:
            sock.sendall(piece)
            time.sleep(0.05)
        rest = b""
        try:
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                rest += chunk
        except OSError:
            pass
        return rest


@pytest.mark.parametrize("split", [False, True])
def test_a_matching_sni_tunnels(echo, split):
    proxy, seen = _proxy(echo)
    hello = client_hello("oauth2.googleapis.com")
    try:
        out = _tunnel(proxy.port, "oauth2.googleapis.com",
                      [hello[:7], hello[7:]] if split else [hello])
    finally:
        proxy.stop()
    assert out == b"echo:" + hello
    assert seen == [("93.184.216.34", 443)]


@pytest.mark.parametrize("payload", [
    client_hello("storage.googleapis.com"),
    client_hello("www.googleapis.com"),
    client_hello("OAUTH2.googleapis.com.evil.test"),
    client_hello(None),
    b"GET / HTTP/1.1\r\nHost: oauth2.googleapis.com\r\n\r\n",
    b"\x16\x03\x01\x00\x05\x02\x00\x00\x01\x00",
])
def test_any_other_first_flight_is_never_forwarded(echo, payload):
    proxy, seen = _proxy(echo)
    try:
        out = _tunnel(proxy.port, "oauth2.googleapis.com", [payload])
    finally:
        proxy.stop()
    assert not out.startswith(b"echo:")
    assert seen == [] and echo.dials == 0


def test_copy_out_masks_every_refused_name_and_drops_report_files_with_tokens(tmp_path):
    host = tmp_path / "host"
    host.mkdir()
    (host / "app.py").write_text("x = 1\n")
    (tmp_path / "stage0").mkdir()
    baseline = staging.copy_in(host, tmp_path / "stage0", tracked_only=False)
    stage = tmp_path / "stage"
    (stage / ".subagent").mkdir(parents=True)
    (stage / "app.py").write_text("x = 1\n")
    (stage / ".subagent" / "result.json").write_text(
        json.dumps({"verdict": "PASS", "note": FAKE_GOOGLE_REFRESH}))
    (stage / ".subagent" / "test_change_request.md").write_text(f"use {FAKE_GOOGLE_ACCESS}\n")
    provided = {f"evil-{FAKE_GOOGLE_ACCESS}": "member is a symlink"}
    report = staging.copy_out(stage, host, baseline, allowed_write_paths=["**"],
                              refused=provided)
    dumped = json.dumps(report.refused)
    assert FAKE_GOOGLE_ACCESS not in dumped and FAKE_GOOGLE_REFRESH not in dumped
    assert report.result_json is None and report.test_change_request is None
    assert ".subagent/result.json" in report.refused
