"""Reviewer regression tests for the r1 review of the container-parity adapter (283316d9).

Written by the reviewer, not the builder. Offline: the same seams as
tests/v2/test_container_parity.py (recorded proxy build call, a real BridgeProxy on loopback,
a recording fake upstream).

(a) On a strip_sampling route, a path the adapter does not rewrite (`/v1/complete` is in the
    claude worker allowlist) is refused and never reaches the upstream.
(b) strip_sampling on the antigravity driver would rewrite nothing (its path is
    `:streamGenerateContent`), so it must be refused (config load or run start), not ignored.
(c) made-up model names cannot drive an unbounded number of upstream `/v1/models` lookups.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from subagent import config
from subagent.runs import FAILED, Registry, RegistryError
from tests.p4c.conftest import AGY_DIGEST, AGY_TAG

from .conftest import LANE, container_provider, wait
from .test_container_parity import (  # noqa: F401
    _body,
    _port,
    _post,
    real_proxy,
    upstream,
)

# ---- (a) non-adapted paths are refused on a strip_sampling route ---------------------------


@pytest.mark.parametrize("path,body", [
    ("/v1/complete", {"model": "m1", "prompt": "\n\nHuman: hi\n\nAssistant:",
                      "max_tokens_to_sample": 32000, "max_tokens": 100,
                      "temperature": 2.0, "top_k": 1}),
    ("/v1/chat/completions", {"model": "m1", "messages": [{"role": "user", "content": "hi"}],
                              "temperature": 2.0, "max_tokens": 32000}),
])
def test_a_non_adapted_path_never_reaches_the_upstream(real_proxy, upstream, path, body):  # noqa: F811
    p = real_proxy(adapter="strip_sampling")
    status = _post(_port(p), path, body)
    assert upstream.posts == [], f"{path} reached the upstream unadapted: {upstream.posts}"
    assert status >= 400, status


# ---- (b) strip_sampling on the antigravity driver fails closed -----------------------------


def test_strip_sampling_on_the_antigravity_driver_is_refused(
    make_lane_settings, lane_env, tmp_path, worktree
):
    # Lock the agy image as tests/p4c/conftest.py agy_env does, so nothing but the adapter
    # rule can stop the run.
    lock = tmp_path / "vm_images.lock"
    data = json.loads(lock.read_text())
    data[AGY_TAG] = AGY_DIGEST
    lock.write_text(json.dumps(data))
    lane_env.add_image(AGY_TAG, AGY_DIGEST)
    lane_env.scenario(execute=False)
    provider: dict[str, Any] = container_provider(
        driver="antigravity", model="gemini-flash", adapter="strip_sampling"
    )
    try:
        settings = make_lane_settings(provider=provider)
    except config.ConfigError as exc:
        assert "adapter" in str(exc) or "strip_sampling" in str(exc), exc
        return
    reg = Registry(settings, start_reaper=False)
    try:
        try:
            agent = reg.create_agent("v2", worktree, provider=LANE)
        except RegistryError as exc:
            assert "adapter" in str(exc) or "strip_sampling" in str(exc), exc
            return
        run = wait(agent.delegate("do it", "true"))
    finally:
        reg.shutdown()
    assert run.state == FAILED, (
        "strip_sampling on antigravity was silently ignored", run.state, run.error)
    assert "adapter" in str(run.error) or "strip_sampling" in str(run.error), run.error
    assert lane_env.worker_runs() == [], "a worker ran with an adapter that does nothing"


# ---- (c) made-up model names give a bounded number of /v1/models lookups ------------------

MAX_LOOKUPS = 3


def test_made_up_model_names_do_not_drive_unbounded_model_lookups(real_proxy, upstream):  # noqa: F811
    p = real_proxy(adapter="strip_sampling")
    for n in range(20):
        status = _post(_port(p), "/v1/messages", _body(model=f"made-up-{n}"))
        assert status == 502, status
    assert upstream.posts == []
    lookups = [g for g in upstream.gets if g.split("?", 1)[0].endswith("/v1/models")]
    assert len(lookups) <= MAX_LOOKUPS, (
        f"{len(lookups)} upstream /v1/models calls for 20 made-up names")
