"""`subagent vm build-images --only agy` with the IMG-1 fake build CLI (SPEC section 7). Offline:
the fake records the build and never fetches; the pins are synthetic."""

from __future__ import annotations

import json

import pytest

from subagent import cli
from tests.img1.conftest import HOST_SECRETS

from .conftest import (
    AGY_TAG,
    CLAUDE_BASE,
    FIXTURE_SHA512,
    SPIKE_URL,
    SPIKE_VERSION,
    agy_pins_text,
)

CLAUDE_TAG = "subagent-claude:v1"
VERIFY_TAG = "subagent-verify-py:v1"
ALLOWED_SUBS = {"image inspect", "build", "version", "system"}


def run(build, *extra: str) -> int:
    return cli.main(build.argv(*extra))


def build_args(call) -> dict[str, str]:
    out = {}
    argv = call["argv"]
    for i, arg in enumerate(argv):
        if arg == "--build-arg":
            key, _, value = argv[i + 1].partition("=")
            out[key] = value
        elif arg.startswith("--build-arg="):
            key, _, value = arg.split("=", 1)[1].partition("=")
            out[key] = value
    return out


@pytest.fixture
def agy_build(build):  # noqa: F811
    build.images_dir.joinpath("pins.toml").write_text(agy_pins_text())
    return build


def _spec():
    from subagent import vm_build

    (spec,) = [s for s in vm_build.IMAGES if s.name == "agy"]
    return spec


def assert_refused(build, code: int) -> None:
    assert code != 0
    assert build.builds() == [], "a refused run must not start any build"
    assert not build.lock.exists(), "a refused run must not write a lock"
    for call in build.calls():
        assert call.get("sub") in ALLOWED_SUBS, call["argv"]


# --- the build -------------------------------------------------------------------------


def test_only_agy_builds_the_agy_image_with_exactly_its_pins(agy_build):
    assert run(agy_build, "--only", "agy") == 0
    (call,) = agy_build.builds()
    assert call["tags"] == [AGY_TAG]
    assert call["containerfile"].endswith("Containerfile.agy")
    spec = _spec()
    assert spec.base_key in ("agy", "claude")
    assert build_args(call) == {
        "BASE_IMAGE": CLAUDE_BASE,
        "AGY_VERSION": SPIKE_VERSION,
        "AGY_URL": SPIKE_URL,
        "AGY_SHA512": FIXTURE_SHA512,
    }


def test_the_build_context_is_the_containerfile_entry_script_and_canary_only(agy_build):
    assert run(agy_build, "--only", "agy") == 0
    (call,) = agy_build.builds()
    assert set(call["context_files"]) == {"Containerfile.agy", "subagent-agy", "subagent-canary"}


def test_the_agy_build_gets_no_host_secret_and_never_pulls(agy_build):
    assert run(agy_build, "--only", "agy") == 0
    for call in agy_build.calls():
        env = call.get("env") or {}
        for name, value in HOST_SECRETS.items():
            assert name not in env and value not in json.dumps(env), name
        assert "pull" not in call["argv"] and "--pull" not in call["argv"]
        assert call.get("sub") in ALLOWED_SUBS, call["argv"]


def test_the_agy_lock_entry_is_merged_into_an_existing_lock(agy_build):
    existing = {CLAUDE_TAG: "sha256:" + "1" * 64}
    agy_build.lock.write_text(json.dumps(existing))
    assert run(agy_build, "--only", "agy") == 0
    lock = json.loads(agy_build.lock.read_text())
    assert lock[CLAUDE_TAG] == existing[CLAUDE_TAG]
    assert lock[AGY_TAG] == agy_build.images()[AGY_TAG]
    assert set(lock) == {CLAUDE_TAG, AGY_TAG}


def test_the_default_build_does_not_build_agy(agy_build):
    """agy is opt-in (S276 experimental): the default run builds claude and verify-py only."""
    assert run(agy_build) == 0
    assert sorted(c["tags"][0] for c in agy_build.builds()) == sorted([CLAUDE_TAG, VERIFY_TAG])
    assert AGY_TAG not in json.loads(agy_build.lock.read_text())


def test_the_default_build_needs_no_agy_pin(build):  # noqa: F811
    """The IMG-1 synthetic pins have no [agy] table; the default run still builds."""
    assert run(build) == 0
    assert AGY_TAG not in json.loads(build.lock.read_text())


# --- refusals before any build ---------------------------------------------------------




@pytest.mark.parametrize("case, kw", [
    ("no-agy-table", {"table": False}),
    ("no-version", {"omit": ("version",)}),
    ("no-url", {"omit": ("url",)}),
    ("no-sha512", {"omit": ("sha512",)}),
    ("sha-short", {"sha512": FIXTURE_SHA512[:-1]}),
    ("sha-long", {"sha512": FIXTURE_SHA512 + "0"}),
    ("sha-upper", {"sha512": FIXTURE_SHA512.upper()}),
    ("sha-prefixed", {"sha512": "sha512:" + FIXTURE_SHA512}),
    ("sha-nonhex", {"sha512": "g" + FIXTURE_SHA512[1:]}),
    ("sha-sha256", {"sha512": "a" * 64}),
    ("sha-int", {"sha512": 7}),
    ("sha-space", {"sha512": FIXTURE_SHA512[:64] + " " + FIXTURE_SHA512[65:]}),
    ("version-short", {"version": "1.5"}),
    ("version-shell", {"version": "1.5.26;id"}),
    ("version-flag", {"version": "-1.5.26"}),
    ("version-int", {"version": 1}),
    ("url-http", {"url": SPIKE_URL.replace("https://", "http://")}),
    ("url-other-host", {"url": SPIKE_URL.replace("storage.googleapis.com", "example.com")}),
    ("url-other-version", {"url": SPIKE_URL.replace("1.5.26-", "1.5.25-")}),
    ("url-amd64", {"url": SPIKE_URL.replace("linux-arm/cli_linux_arm64",
                                            "linux-x64/cli_linux_amd64")}),
    ("url-musl", {"url": SPIKE_URL.replace("cli_linux_arm64", "cli_linux_arm64_musl")}),
    ("url-query", {"url": SPIKE_URL + "?x=1"}),
    ("url-quote", {"url": SPIKE_URL + '"'}),
    ("url-space", {"url": SPIKE_URL.replace("/linux-arm/", "/linux-arm /")}),
    ("url-installer", {"url": "https://antigravity.google/cli/install.sh"}),
    ("url-int", {"url": 3}),
])
def test_a_bad_or_mismatched_agy_pin_is_refused_before_any_build(build, case, kw):  # noqa: F811
    build.images_dir.joinpath("pins.toml").write_text(agy_pins_text(**kw))
    assert_refused(build, run(build, "--only", "agy"))


def test_a_base_that_is_not_local_is_refused(agy_build):
    agy_build.set_images({})
    assert_refused(agy_build, run(agy_build, "--only", "agy"))


def test_an_unpinned_arg_in_containerfile_agy_is_refused(agy_build):
    path = agy_build.images_dir / "Containerfile.agy"
    path.write_text(path.read_text().replace("ARG AGY_URL", "ARG AGY_URL\nARG AGY_MIRROR", 1))
    assert_refused(agy_build, run(agy_build, "--only", "agy"))


def test_a_failed_in_image_checksum_leaves_the_lock_untouched(agy_build):
    """A tarball that does not match the pinned sha512 fails `sha512sum -c` inside the build;
    the fake stands that in as a failed build of the agy tag."""
    existing = {CLAUDE_TAG: "sha256:" + "1" * 64}
    agy_build.lock.write_text(json.dumps(existing))
    (agy_build.state / "scenario.json").write_text(json.dumps({"fail_build_tags": [AGY_TAG]}))
    assert run(agy_build, "--only", "agy") != 0
    assert json.loads(agy_build.lock.read_text()) == existing


def test_the_vm_build_api_refuses_a_bad_pin_with_build_error(build):  # noqa: F811
    from subagent.vm_build import BuildError, build_images

    build.images_dir.joinpath("pins.toml").write_text(agy_pins_text(sha512="0" * 127))
    with pytest.raises(BuildError):
        build_images(build.images_dir, build.lock, "agy")
    assert build.builds() == []
