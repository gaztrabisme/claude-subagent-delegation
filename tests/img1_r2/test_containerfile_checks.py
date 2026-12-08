"""R2 item 3: the build parses every FROM and COPY --from= (case-insensitively, across
stages and continuation lines) and refuses any image source other than the pinned
BASE_IMAGE arg or an internal stage alias. ARG matching is case-insensitive, and a
Containerfile without ARG BASE_IMAGE is a BuildError."""

from __future__ import annotations

import pytest

from subagent import cli
from subagent.vm_build import BuildError, build_images

from .conftest import VERIFY_BASE

VERIFY_TAG = "subagent-verify-py:v1"
TAIL = "RUN true\nUSER 1000:1000\n"


def run_verify(build, text: str) -> int:
    build.write("Containerfile.verify-py", text)
    return cli.main(build.argv("--only", "verify-py"))


def base_arg(call) -> str | None:
    argv = call["argv"]
    for i, arg in enumerate(argv):
        item = argv[i + 1] if arg == "--build-arg" and i + 1 < len(argv) else (
            arg.split("=", 1)[1] if arg.startswith("--build-arg=") else None)
        if item is not None and item.startswith("BASE_IMAGE="):
            return item.partition("=")[2]
    return None


REFUSED = {
    "literal FROM": "ARG BASE_IMAGE\nFROM node:22-slim\n" + TAIL,
    "lower-case from": "ARG BASE_IMAGE\nfrom node:22-slim\n" + TAIL,
    "mixed-case From": "ARG BASE_IMAGE\nFrom node:22-slim\n" + TAIL,
    "second stage literal": (
        "ARG BASE_IMAGE\nFROM ${BASE_IMAGE} AS deps\nRUN true\nFROM node:22-slim\n" + TAIL),
    "second stage lower-case": (
        "ARG BASE_IMAGE\nFROM ${BASE_IMAGE} AS deps\nRUN true\nfrom evil/img:1 as x\n" + TAIL),
    "FROM with --platform": "ARG BASE_IMAGE\nFROM --platform=linux/arm64 node:22-slim\n" + TAIL,
    "BASE_IMAGE with a suffix": "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}-alpine\n" + TAIL,
    "FROM split by a continuation": "ARG BASE_IMAGE\nFROM \\\n    node:22-slim\n" + TAIL,
    "alias used before it is defined": (
        "ARG BASE_IMAGE\nFROM later\nRUN true\nFROM ${BASE_IMAGE} AS later\n" + TAIL),
    "COPY --from an image": (
        "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY --from=node:22-slim /etc/hostname /tmp/x\n"
        + TAIL),
    "lower-case copy --from an image": (
        "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\ncopy --from=evil/img:1 /etc/hostname /tmp/x\n"
        + TAIL),
    "COPY --from an undefined alias": (
        "ARG BASE_IMAGE\nFROM ${BASE_IMAGE} AS deps\nCOPY --from=busybox /bin/sh /tmp/sh\n"
        + TAIL),
    "lower-case unpinned arg": "ARG BASE_IMAGE\narg EXTRA\nFROM ${BASE_IMAGE}\n" + TAIL,
    "mixed-case unpinned Arg": "ARG BASE_IMAGE\nArg EXTRA\nFROM ${BASE_IMAGE}\n" + TAIL,
}


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_an_unpinned_image_source_is_refused_before_any_build(build, case):
    code = run_verify(build, REFUSED[case])
    assert code != 0, case
    assert build.builds() == [], f"{case}: a build was started"
    assert not build.lock.exists()


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_an_unpinned_image_source_is_a_build_error(build, case):
    build.write("Containerfile.verify-py", REFUSED[case])
    with pytest.raises(BuildError):
        build_images(build.images_dir, build.lock, "verify-py")


ALLOWED = {
    "braced": "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n" + TAIL,
    "unbraced": "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n" + TAIL,
    "lower-case keywords": "arg BASE_IMAGE\nfrom ${BASE_IMAGE}\n" + TAIL,
    "multi-stage with aliases": (
        "ARG BASE_IMAGE\n"
        "FROM ${BASE_IMAGE} AS deps\n"
        "RUN true\n"
        "FROM deps AS final\n"
        "COPY --from=deps /etc/hostname /tmp/x\n" + TAIL),
}


@pytest.mark.parametrize("case", sorted(ALLOWED))
def test_the_pinned_base_and_internal_stage_aliases_are_accepted(build, case):
    assert run_verify(build, ALLOWED[case]) == 0, case
    calls = build.builds()
    assert len(calls) == 1
    assert base_arg(calls[0]) == VERIFY_BASE, "BASE_IMAGE must be passed as the pinned ref"


def test_a_missing_arg_base_image_is_a_build_error_not_a_key_error(build):
    build.write("Containerfile.verify-py", "FROM ${BASE_IMAGE}\n" + TAIL)
    with pytest.raises(BuildError):
        build_images(build.images_dir, build.lock, "verify-py")
    assert build.builds() == []
    assert not build.lock.exists()


def test_a_missing_arg_base_image_fails_the_command_cleanly(build):
    assert run_verify(build, "FROM ${BASE_IMAGE}\n" + TAIL) != 0
    assert build.builds() == []
