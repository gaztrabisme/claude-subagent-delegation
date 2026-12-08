"""SPEC 1: the pytest pin comes from images/pins.toml `[pytest] version`, reaches the
verify-py build as `--build-arg PYTEST_VERSION=<pin>`, and is refused when missing,
malformed or carrying shell or flag syntax, before any `container build` and with no lock."""

from __future__ import annotations

import re
import tomllib

import pytest

from subagent import cli
from subagent.vm_build import BuildError, build_images

from .conftest import CLAUDE_TAG, IMAGES, NO_KEY, OMIT, VERIFY_TAG, build_args

# --- the repository pin ----------------------------------------------------------------


def test_repository_pins_carry_an_exact_pytest_version():
    pins = tomllib.loads((IMAGES / "pins.toml").read_text())
    assert "pytest" in pins, "images/pins.toml has no [pytest] section"
    version = pins["pytest"].get("version")
    assert isinstance(version, str), f"[pytest] version must be a string, got {version!r}"
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"not an exact X.Y.Z version: {version!r}"
    assert int(version.split(".")[0]) >= 8, f"pytest {version} is older than 8"


def test_the_repository_pin_is_passed_to_the_verify_build(repo_build):
    pins = tomllib.loads((IMAGES / "pins.toml").read_text())
    assert cli.main(repo_build.argv()) == 0
    args = build_args(repo_build.build_for(VERIFY_TAG))
    assert args.get("PYTEST_VERSION") == pins.get("pytest", {}).get("version"), args


# --- the build passes the pin ----------------------------------------------------------


def test_verify_build_gets_the_pytest_pin_as_a_build_arg(build):
    build.write_pins(pytest="8.3.4")
    assert cli.main(build.argv()) == 0
    args = build_args(build.build_for(VERIFY_TAG))
    assert args.get("PYTEST_VERSION") == "8.3.4", args
    assert {"BASE_IMAGE", "UV_VERSION", "PYTHON_VERSION", "PYTEST_VERSION"} <= set(args), args


def test_a_changed_pin_changes_the_build_arg(build):
    build.write_pins(pytest="8.4.1")
    assert cli.main(build.argv("--only", "verify-py")) == 0
    assert build_args(build.build_for(VERIFY_TAG)).get("PYTEST_VERSION") == "8.4.1"


def test_the_claude_image_does_not_get_the_pytest_pin(build):
    assert cli.main(build.argv()) == 0
    assert "PYTEST_VERSION" not in build_args(build.build_for(CLAUDE_TAG))


def test_the_pytest_pin_is_passed_once(build):
    assert cli.main(build.argv("--only", "verify-py")) == 0
    argv = build.build_for(VERIFY_TAG)["argv"]
    hits = [a for a in argv if "PYTEST_VERSION=" in a]
    assert len(hits) == 1, argv


# --- refusals --------------------------------------------------------------------------


def refused(build, **pins) -> None:
    build.write_pins(**pins)
    with pytest.raises(BuildError):
        build_images(build.images_dir, build.lock, "verify-py")
    assert build.builds() == []
    assert not build.lock.exists()
    assert cli.main(build.argv("--only", "verify-py")) != 0
    assert build.builds() == []
    assert not build.lock.exists()


def test_a_missing_pytest_section_is_refused(build):
    refused(build, pytest=OMIT)


def test_a_pytest_section_without_a_version_is_refused(build):
    refused(build, pytest=NO_KEY)


def test_a_missing_pytest_pin_also_refuses_a_full_build(build):
    build.write_pins(pytest=OMIT)
    assert cli.main(build.argv()) != 0
    assert build.builds() == [], "the whole run is refused before the first build"
    assert not build.lock.exists()


BAD_VERSIONS = [
    "",
    "-1.0.0",
    "--index-url=http://evil.example",
    "8.3.4 --index-url=http://evil.example",
    "8.3.4;id",
    "8.3.4&&id",
    "8.3.4|id",
    "8.3.4$(id)",
    "8.3.4`id`",
    "8.3.4\nRUN id",
    "8.3.4 ",
    " 8.3.4",
    "8.3.4'",
    '8.3.4"',
    "../8.3.4",
    "8.3.4/x",
    "http://evil.example/pytest.tar.gz",
    "git+https://evil.example/pytest",
    # ranges and specifiers: the pin is one exact version, nothing else
    ">=8.0",
    "<9",
    "~=8.3",
    "!=8.3.4",
    "==8.3.4",
    "8.*",
    "8.3.4,<9",
    "8.3.4 || true",
    "8.3.4 @ file:///tmp/x",
    "8.3.4[extra]",
]


@pytest.mark.parametrize("bad", BAD_VERSIONS)
def test_an_unsafe_or_ranged_pytest_pin_is_refused(build, bad):
    refused(build, pytest=bad)
    if bad.strip():
        for call in build.calls():
            assert not any(bad in arg for arg in call["argv"]), call["argv"]


@pytest.mark.parametrize("bad", [8, 8.3, True, ["8.3.4"]])
def test_a_non_string_pytest_pin_is_a_build_error(build, bad):
    refused(build, pytest=bad)


@pytest.mark.parametrize("good", ["8.3.4", "8.4.1", "9.0.0"])
def test_ordinary_pytest_pins_are_accepted(build, good):
    build.write_pins(pytest=good)
    assert cli.main(build.argv()) == 0
    assert len(build.builds()) == 2
    assert build_args(build.build_for(VERIFY_TAG)).get("PYTEST_VERSION") == good
