"""P4d fixtures: the dsh (DeepSeek Harness) container lane, its stream fixtures, synthetic
build pins and lockfiles, and re-exported fakes.

Nothing here starts a real VM, network, model CLI or image build, and nothing is downloaded.
Reused (imported, not edited): the P2 fake `container` CLI, the P3 lane settings and stub proxy,
the P4a loopback upstream and BridgeProxy factory, and the IMG-1 r2 fake build CLI.
The upstream key below is an obvious fake. See tests/p4d/SPEC.md.
"""

from __future__ import annotations

import base64
import hashlib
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
    SLOT,
    make_proxy,
    proxies,
    send,
    sse_responder,
    upstream,
)

REPO = Path(__file__).resolve().parents[2]
IMAGES = REPO / "images"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

# The model the probe's model patch carried (L-DSH0 section 6).
DSH_MODEL = "deepseek-v4-pro"
# dsh's own default base URL (L-DSH0 section 3, URL rule); `/v1/messages` is appended to it.
DEEPSEEK_BASE = "https://api.deepseek.com/anthropic"
KEY_ENV = "P4D_DEEPSEEK_KEY"
FAKE_KEY = "FAKE-p4d-deepseek-" + "upstream-key-" + "not-real-0000"
API_KEY_HEADER = "x-api-key"
MESSAGES_PATH = "/v1/messages"
DSH_TAG = "subagent-dsh:v1"
DSH_DIGEST = "sha256:" + "d" * 64
SESSION = "session-5b6c7d8e-9f0a-4b1c-8d2e-3f4a5b6c7d8e"
GATEWAY_URL = "http://10.77.1.1:8787"
WORKER_PATH = "/usr/local/bin:/usr/bin:/bin"

# The probe's pinned package (L-DSH0, "Pinned version and integrity").
PROBE_VERSION = "0.2.2-rc.5"
PROBE_INTEGRITY = (
    "sha512-cNbp12tLYLUTXaVli7zwwMjzmmEVCD1PRldg4oKtXM4+lFYckcaliMS2PU/"
    "FoThB4iAN/fKOSID0nrtRZU4Gjw=="
)
# sha256 of the canonical JSON (sort_keys, separators "," ":", ensure_ascii False) of the
# `packages` map of the lockfile the probe generated for PROBE_VERSION (741 packages, every
# `resolved` on registry.npmjs.org, every `integrity` sha512).
PROBE_LOCK_PACKAGES_SHA256 = "ffda53fa8f173fe5bc81f9955476b866bd594f5ae8c3eb5a12552c1032b381a2"
NPM_REGISTRY = "https://registry.npmjs.org/"

# Synthetic build values (the IMG-1 r2 fake store knows only what the test registers).
DSH_BASE_DIGEST = "sha256:" + "4" * 64
DSH_BASE = "node:24-slim@" + DSH_BASE_DIGEST
OTHER_INTEGRITY = "sha512-" + base64.b64encode(bytes(range(64))).decode()

ROLE_NAMES = frozenset({
    "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN",
    "GOOGLE_GEMINI_BASE_URL", "GEMINI_API_KEY",
    "DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY",
})
# Names only the host dsh driver's guard, approval and login machinery uses.
GUARD_NAMES = frozenset({
    "SUBAGENT_DSH_GUARD_NONCE", "SUBAGENT_GUARD_HOOK", "SUBAGENT_APPROVAL_SOCKET",
    "SUBAGENT_HOOK_TIMEOUT", "DSH_OWNER_HOME",
})


def dsh_table(**over: Any) -> dict[str, Any]:
    """A contained dsh reviewer lane (DESIGN section 2, "dsh reviewer"; L-DSH0)."""
    table: dict[str, Any] = {
        "driver": "dsh",
        "vendor": "deepseek",
        "model": DSH_MODEL,
        "base_url": DEEPSEEK_BASE,
        "api_key_env": KEY_ENV,
        "isolation": "container",
        "experimental": True,
        # No dsh on the host: a container lane must not need one.
        "binary": "/nonexistent/host-dsh",
        "pricing": {"kind": "flat_plan"},
    }
    table.update(over)
    return {k: v for k, v in table.items() if v is not None}


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def env_of(call: dict[str, Any]) -> dict[str, str]:
    """The `-e NAME=value` entries a recorded `container run` carried."""
    return dict(item.split("=", 1) for item in call["parsed"]["env"])


def packages_digest(packages: dict[str, Any]) -> str:
    canonical = json.dumps(packages, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def tarball_url(version: str) -> str:
    return f"{NPM_REGISTRY}@deepseek-ai/dsh/-/dsh-{version}.tgz"


def dep_integrity(seed: int) -> str:
    return "sha512-" + base64.b64encode(bytes((seed + i) % 256 for i in range(64))).decode()


def synth_lock(*, version: str = PROBE_VERSION, integrity: str = PROBE_INTEGRITY,
               root_spec: str | None = None, extra: dict[str, Any] | None = None,
               drop: tuple[str, ...] = (), dsh_over: dict[str, Any] | None = None) -> dict:
    """A small npm v3 lockfile shaped like the probe's: a root, the dsh package and two
    registry dependencies. `extra` adds or replaces package entries; `drop` removes them."""
    spec = root_spec if root_spec is not None else f"^{version}"
    dsh = {
        "version": version,
        "resolved": tarball_url(version),
        "integrity": integrity,
        "license": "MIT",
        "dependencies": {"commander": "^15.0.0", "js-yaml": "^4.3.2"},
        "bin": {"dsh": "lib/bin.js"},
        "engines": {"node": ">=24.9.0"},
    }
    dsh.update(dsh_over or {})
    packages: dict[str, Any] = {
        "": {"dependencies": {"@deepseek-ai/dsh": spec}},
        "node_modules/@deepseek-ai/dsh": dsh,
        "node_modules/commander": {
            "version": "15.0.0",
            "resolved": f"{NPM_REGISTRY}commander/-/commander-15.0.0.tgz",
            "integrity": dep_integrity(1),
            "license": "MIT",
        },
        "node_modules/js-yaml": {
            "version": "4.3.2",
            "resolved": f"{NPM_REGISTRY}js-yaml/-/js-yaml-4.3.2.tgz",
            "integrity": dep_integrity(2),
            "license": "MIT",
        },
    }
    packages.update(extra or {})
    for key in drop:
        packages.pop(key, None)
    return {"name": "dsh", "lockfileVersion": 3, "requires": True, "packages": packages}


def synth_package_json(spec: str = f"^{PROBE_VERSION}") -> dict:
    return {"dependencies": {"@deepseek-ai/dsh": spec}}


def dsh_pins_text(*, version: Any = PROBE_VERSION, integrity: Any = PROBE_INTEGRITY,
                  omit: tuple[str, ...] = (), table: bool = True,
                  dsh_base: str | None = DSH_BASE) -> str:
    """The IMG-1 r2 synthetic pins plus `[base] dsh` and a `[dsh]` table.

    `omit` drops keys from `[dsh]`; `table=False` leaves the whole table out; `dsh_base=None`
    leaves out the `[base] dsh` entry.
    """
    from tests.img1_r2.conftest import toml_value

    text = pins_text()
    if dsh_base is not None:
        text = text.replace("[base]\n", f"[base]\ndsh = {toml_value(dsh_base)}\n", 1)
    if table:
        values = {"version": version, "integrity": integrity}
        text += "\n[dsh]\n" + "".join(
            f"{k} = {toml_value(v)}\n" for k, v in values.items() if k not in omit
        )
    return text


@pytest.fixture
def dsh_build(build):  # noqa: F811
    """The IMG-1 r2 fake build with a local node:24 base, synthetic `[dsh]` pins and a
    synthetic lockfile and package.json that agree with them."""
    build.add_base(DSH_BASE, DSH_BASE_DIGEST)
    build.images_dir.joinpath("pins.toml").write_text(dsh_pins_text())
    write_lock(build, synth_lock())
    write_package_json(build, synth_package_json())
    return build


def write_lock(build, data: Any) -> None:  # noqa: F811
    text = data if isinstance(data, str) else json.dumps(data, indent=2)
    (build.images_dir / "dsh-package-lock.json").write_text(text)


def write_package_json(build, data: Any) -> None:  # noqa: F811
    text = data if isinstance(data, str) else json.dumps(data, indent=2)
    (build.images_dir / "dsh-package.json").write_text(text)


@pytest.fixture
def dsh_env(tmp_path, lane_env, monkeypatch):  # noqa: F811
    """The P3 fake container with the dsh image locked and present, the fake key set, and the
    worker command NOT executed: the fake prints the scenario's dsh stream instead."""
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    lock = tmp_path / "vm_images.lock"
    data = json.loads(lock.read_text())
    data[DSH_TAG] = DSH_DIGEST
    lock.write_text(json.dumps(data))
    lane_env.add_image(DSH_TAG, DSH_DIGEST)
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
