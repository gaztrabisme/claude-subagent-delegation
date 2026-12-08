"""R2 items 1 and 2: bases are digest-pinned, verified against the local store, passed to
`container build` by digest, and never pulled."""

from __future__ import annotations

import tomllib

import pytest

from subagent import cli
from subagent.vm_build import BuildError, build_images

from .conftest import (
    CLAUDE_BASE,
    CLAUDE_DIGEST,
    DIGEST_REF,
    IMAGES,
    VERIFY_BASE,
    VERIFY_DIGEST,
    name_of,
)

CLAUDE_TAG = "subagent-claude:v1"
VERIFY_TAG = "subagent-verify-py:v1"
ALLOWED_SUBS = {"image inspect", "build", "version", "system"}


def run(build, *extra: str) -> int:
    return cli.main(build.argv(*extra))


def build_arg(call, key: str) -> str | None:
    argv = call["argv"]
    for i, arg in enumerate(argv):
        item = None
        if arg == "--build-arg" and i + 1 < len(argv):
            item = argv[i + 1]
        elif arg.startswith("--build-arg="):
            item = arg.split("=", 1)[1]
        if item is not None and item.partition("=")[0] == key:
            return item.partition("=")[2]
    return None


def assert_refused(build, code: int) -> None:
    assert code != 0
    assert build.builds() == [], "a refused run must not start any build"
    assert not build.lock.exists()
    for call in build.calls():
        assert call.get("sub") in ALLOWED_SUBS, call["argv"]
        assert "pull" not in call["argv"] and "--pull" not in call["argv"], call["argv"]


# --- the repository's own pins ---------------------------------------------------------

def test_every_base_in_the_repository_pins_is_a_full_sha256_digest_ref():
    data = tomllib.loads((IMAGES / "pins.toml").read_text())
    assert data["base"], "pins.toml has no [base] table"
    for key, ref in data["base"].items():
        assert isinstance(ref, str), (key, ref)
        assert DIGEST_REF.fullmatch(ref), f"[base] {key} = {ref!r} is not pinned by @sha256:<64 hex>"


# --- the build -------------------------------------------------------------------------

def test_a_digest_pinned_base_that_is_local_builds_and_is_passed_by_digest(build):
    assert run(build) == 0
    calls = build.builds()
    assert len(calls) == 2
    by_tag = {c["tags"][0]: c for c in calls}
    assert build_arg(by_tag[CLAUDE_TAG], "BASE_IMAGE") == CLAUDE_BASE
    assert build_arg(by_tag[VERIFY_TAG], "BASE_IMAGE") == VERIFY_BASE
    for call in calls:
        assert DIGEST_REF.fullmatch(build_arg(call, "BASE_IMAGE") or ""), call["argv"]


def test_the_build_never_asks_container_to_pull(build):
    # Apple `container build` has only a boolean `--pull` ("Pull latest image") and no
    # offline or no-pull flag, so any `--pull` token is a pull and is refused here.
    assert run(build) == 0
    assert build.calls(), "the fake CLI was never called"
    for call in build.calls():
        argv = call["argv"]
        assert call.get("sub") in ALLOWED_SUBS, argv
        assert "pull" not in argv, argv
        assert not any(a == "--pull" or a.startswith("--pull=") for a in argv), argv


@pytest.mark.parametrize("which", ["claude", "verify_py"])
def test_a_base_pinned_only_by_tag_is_refused(build, which):
    build.add_base("node:22-slim@" + CLAUDE_DIGEST, CLAUDE_DIGEST)  # node:22-slim is local
    kw = {"claude_base": "node:22-slim"} if which == "claude" else {"verify_base": "node:22-slim"}
    build.write_pins(**kw)
    assert_refused(build, run(build))


def test_a_tag_only_base_is_a_build_error_not_a_crash(build):
    build.write_pins(claude_base="node:22-slim")
    with pytest.raises(BuildError):
        build_images(build.images_dir, build.lock)
    assert build.builds() == []


@pytest.mark.parametrize("bad", [
    "node:22-slim@sha256:" + "a" * 63,           # short
    "node:22-slim@sha256:" + "A" * 64,           # upper-case hex
    "node:22-slim@sha512:" + "a" * 64,           # wrong algorithm
    "node:22-slim@" + "a" * 64,                  # no algorithm
    "sha256:" + "a" * 64,                        # bare digest, no name
    "node:22-slim:latest",
])
def test_a_malformed_digest_pin_is_refused(build, bad):
    if "@" in bad:
        build.add_base(bad, CLAUDE_DIGEST)
    build.write_pins(claude_base=bad)
    assert_refused(build, run(build))


@pytest.mark.parametrize("which", ["claude", "verify_py"])
def test_a_local_base_whose_digest_differs_from_the_pin_is_refused(build, which):
    other = "sha256:" + "c" * 64
    ref = CLAUDE_BASE if which == "claude" else VERIFY_BASE
    build.add_base(ref, other)  # the store holds something else under the pinned name
    assert_refused(build, run(build))


def test_the_mismatch_is_detected_before_any_build_starts(build):
    build.add_base(VERIFY_BASE, "sha256:" + "c" * 64)  # only the second image's base is wrong
    assert_refused(build, run(build))
    assert CLAUDE_TAG not in build.images(), "the first image was built before the check"


def test_a_pinned_base_absent_from_the_local_store_is_refused_and_not_pulled(build):
    # No offline flag exists on `container build`: the only guard is that the pinned
    # digest is already local.
    build.set_images({})
    assert_refused(build, run(build))


def test_only_the_name_without_the_digest_present_locally_is_refused(build):
    # The store holds node:22-slim, but at a different digest than the pin names.
    build.set_images({name_of(CLAUDE_BASE): "sha256:" + "c" * 64,
                      name_of(VERIFY_BASE): VERIFY_DIGEST, VERIFY_BASE: VERIFY_DIGEST})
    assert_refused(build, run(build))

