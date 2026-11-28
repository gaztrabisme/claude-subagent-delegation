"""ADP-1e (Fable B3): the smoke must not send the oMLX key to a lane that is not oMLX.

`OMLX_API_KEY` is the oMLX server's key. When the smoke reads the context limit of a
strip_sampling lane that is not oMLX (gpubox, llama.cpp, on another host), no request to that lane
may carry the oMLX key, whether the smoke keeps the read with the lane's own key (or none) or
drops it. For oMLX the key still goes to the oMLX upstream. Dummy values only. Offline: loopback
fakes and a fake CLI (as tests/omlx_pin)."""

from __future__ import annotations

from ..omlx_pin._support import forbid_real_omlx, write_fake_cli
from ._support import GPUBOX_KEY, DUMMY_KEY, RecordingServer, run_smoke


def _auth_values(request: dict) -> list[str]:
    h = request["headers"]
    return [h[k] for k in ("authorization", "x-api-key") if k in h]


def test_the_omlx_key_never_reaches_a_non_omlx_strip_sampling_lane(tmp_path, monkeypatch):
    forbid_real_omlx(monkeypatch)
    binary = write_fake_cli(tmp_path)
    with RecordingServer("omlx") as omlx, RecordingServer("llama") as gpubox:
        code, output = run_smoke(tmp_path, monkeypatch, "gpubox", gpubox.url, binary, omlx.url,
                                 vendor="llamacpp", api_key=GPUBOX_KEY)
        # The smoke got as far as starting the lane (not a config or parser failure).
        assert "provider: gpubox" in output, f"smoke did not start the lane: {code} {output[-600:]}"
        leaked = gpubox.carrying(DUMMY_KEY)
        assert not leaked, (
            "the oMLX key was sent to the gpubox host: "
            f"{[(r['method'], r['path'], _auth_values(r)) for r in leaked]}")


def test_no_request_the_gpubox_host_receives_carries_the_omlx_key(
        tmp_path, monkeypatch):
    # Every request the gpubox fake receives, whoever sent it (smoke, relay, child): none has the key.
    forbid_real_omlx(monkeypatch)
    binary = write_fake_cli(tmp_path)
    with RecordingServer("omlx") as omlx, RecordingServer("llama") as gpubox:
        run_smoke(tmp_path, monkeypatch, "gpubox", gpubox.url, binary, omlx.url,
                  vendor="llamacpp", api_key=GPUBOX_KEY)
        assert gpubox.requests, "the gpubox fake saw no request at all; the run proves nothing"
        for request in gpubox.requests:
            assert DUMMY_KEY not in " ".join(str(v) for v in request["headers"].values()), request


def test_guard_for_omlx_the_key_is_still_sent_to_the_omlx_upstream(tmp_path, monkeypatch):
    forbid_real_omlx(monkeypatch)
    binary = write_fake_cli(tmp_path)
    with RecordingServer("omlx") as omlx:
        code, output = run_smoke(tmp_path, monkeypatch, "omlx", omlx.url, binary, omlx.url,
                                 vendor="omlx", api_key="local")
        assert "provider: omlx" in output, f"smoke did not start the lane: {code} {output[-600:]}"
        reads = [r for r in omlx.requests if r["method"] == "GET" and r["path"].startswith("/v1/models")]
        assert reads, "the smoke never read /v1/models from the oMLX upstream"
        assert any(f"Bearer {DUMMY_KEY}" in _auth_values(r) for r in reads), \
            f"the oMLX key was not sent to the oMLX upstream: {[_auth_values(r) for r in reads]}"
