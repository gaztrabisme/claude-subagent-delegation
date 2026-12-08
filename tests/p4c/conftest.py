"""P4c fixtures: the agy container lane, its stream fixtures, and re-exported fakes.

Nothing here starts a real VM, network, model CLI or image build, and nothing is downloaded.
Reused (imported, not edited): the P2 fake `container` CLI, the P3 lane settings and stub proxy,
the P4a loopback upstream and BridgeProxy factory, and the IMG-1 r2 fake build CLI.
The upstream key below is an obvious fake. See tests/p4c/SPEC.md.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.img1_r2.conftest import (  # noqa: F401
    CLAUDE_BASE,
    CLAUDE_DIGEST,
    VERIFY_BASE,
    build,
    pins_text,
)
from tests.p2_isolation.conftest import (  # noqa: F401
    GOOD,
    TAG,
    fake,
    lock_file,
    make_cfg,
    worktree,
)
from tests.p3_driver.conftest import (  # noqa: F401
    LANE,
    exec_log,
    lane_env,
    make_lane_settings,
    proxy,
    read_trace,
    wait,
)
from tests.p4a.conftest import (  # noqa: F401
    GEMINI_BODY,
    GEMINI_PATH,
    SLOT,
    make_proxy,
    proxies,
    send,
    upstream,
)

REPO = Path(__file__).resolve().parents[2]
IMAGES = REPO / "images"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

# The free-tier Flash display name the spike's successful real call used (SPIKE 8b).
FLASH = "Gemini 3.6 Flash (Low)"
GEMINI_BASE = "https://generativelanguage.googleapis.com"
KEY_ENV = "P4C_GEMINI_KEY"
FAKE_KEY = "FAKE-p4c-gemini-" + "upstream-key-" + "not-real-0000"
API_KEY_HEADER = "x-goog-api-key"
AGY_TAG = "subagent-agy:v1"
AGY_DIGEST = "sha256:" + "e" * 64
CONVERSATION = "7c1d2e3f-4a5b-4c6d-8e9f-0a1b2c3d4e5f"
GATEWAY_URL = "http://10.77.1.1:8787"
WORKER_PATH = "/usr/local/bin:/usr/bin:/bin"

# The spike's manifest values for agy 1.5.26 linux_arm64 (SPIKE section 1). The sha512 is
# printed there only as e4c21ab9...7ee5f0c7f4a; the fixture value below is a stand-in that
# keeps that prefix and suffix. It is NOT the real checksum.
SPIKE_VERSION = "1.5.26"
SPIKE_URL = ("https://storage.googleapis.com/antigravity-public/antigravity-cli/"
             "1.5.26-5842117080252416/linux-arm/cli_linux_arm64.tar.gz")
SHA_PREFIX = "e4c21ab9"
SHA_SUFFIX = "7ee5f0c7f4a"
FIXTURE_SHA512 = SHA_PREFIX + "0" * (128 - len(SHA_PREFIX) - len(SHA_SUFFIX)) + SHA_SUFFIX

ROLE_NAMES = frozenset({
    "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN",
    "GOOGLE_GEMINI_BASE_URL", "GEMINI_API_KEY",
    "DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY",
})


def agy_table(**over: Any) -> dict[str, Any]:
    """A contained agy reviewer lane (DESIGN section 2, "agy reviewer"; S276: Flash only)."""
    table: dict[str, Any] = {
        "driver": "antigravity",
        "model": FLASH,
        "base_url": GEMINI_BASE,
        "api_key_env": KEY_ENV,
        "isolation": "container",
        "experimental": True,
        # No agy on the host: a container lane must not need one.
        "binary": "/nonexistent/host-agy",
        "pricing": {"kind": "flat_plan"},
    }
    table.update(over)
    return {k: v for k, v in table.items() if v is not None}


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def env_of(call: dict[str, Any]) -> dict[str, str]:
    """The `-e NAME=value` entries a recorded `container run` carried."""
    return dict(item.split("=", 1) for item in call["parsed"]["env"])


def agy_pins_text(*, version: Any = SPIKE_VERSION, url: Any = SPIKE_URL,
                  sha512: Any = FIXTURE_SHA512, omit: tuple[str, ...] = (),
                  table: bool = True, agy_base: str = CLAUDE_BASE) -> str:
    """The IMG-1 r2 synthetic pins plus `[base] agy` and an `[agy]` table.

    `omit` drops keys from `[agy]`; `table=False` leaves the whole `[agy]` table out.
    """
    from tests.img1_r2.conftest import toml_value

    text = pins_text()
    text = text.replace("[base]\n", f"[base]\nagy = {toml_value(agy_base)}\n", 1)
    if table:
        values = {"version": version, "url": url, "sha512": sha512}
        text += "\n[agy]\n" + "".join(
            f"{k} = {toml_value(v)}\n" for k, v in values.items() if k not in omit
        )
    return text


@pytest.fixture
def agy_env(tmp_path, lane_env, monkeypatch):  # noqa: F811
    """The P3 fake container with the agy image locked and present, the fake key set, and the
    worker command NOT executed: the fake prints the scenario's agy stream instead."""
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    lock = tmp_path / "vm_images.lock"
    data = json.loads(lock.read_text())
    data[AGY_TAG] = AGY_DIGEST
    lock.write_text(json.dumps(data))
    lane_env.add_image(AGY_TAG, AGY_DIGEST)
    lane_env.scenario(execute=False)
    return lane_env


def play(env, name: str, exit_code: int = 0) -> None:
    """Make every non-canary `container run` print fixture `name` and exit `exit_code`."""
    stderr = FIXTURES / f"{name}.stderr.txt"
    env.scenario(
        run_stdout=fixture_text(f"{name}.stdout.jsonl"),
        run_stderr=stderr.read_text(encoding="utf-8") if stderr.exists() else "",
        run_exit=exit_code,
    )
