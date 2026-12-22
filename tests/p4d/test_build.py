"""`subagent vm build-images --only dsh` with the IMG-1 fake build CLI (SPEC section 8). Offline:
the fake records the build and never fetches; the pins, base and lockfile are synthetic."""

from __future__ import annotations

import json

import pytest

from subagent import cli
from tests.img1.conftest import HOST_SECRETS

from .conftest import (
    DSH_BASE,
    DSH_TAG,
    NPM_REGISTRY,
    OTHER_INTEGRITY,
    PROBE_INTEGRITY,
    PROBE_VERSION,
    dep_integrity,
    dsh_pins_text,
    synth_lock,
    synth_package_json,
    write_lock,
    write_package_json,
)

CLAUDE_TAG = "subagent-claude:v1"
VERIFY_TAG = "subagent-verify-py:v1"
ALLOWED_SUBS = {"image inspect", "build", "version", "system"}
CONTEXT = {"Containerfile.dsh", "subagent-dsh", "subagent-canary", "dsh-package.json",
           "dsh-package-lock.json"}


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


def assert_refused(build, code: int) -> None:
    assert code != 0
    assert build.builds() == [], "a refused run must not start any build"
    assert not build.lock.exists(), "a refused run must not write a lock"
    for call in build.calls():
        assert call.get("sub") in ALLOWED_SUBS, call["argv"]


# --- the build -------------------------------------------------------------------------


def test_only_dsh_builds_the_dsh_image_with_exactly_its_pins(dsh_build):
    assert run(dsh_build, "--only", "dsh") == 0
    (call,) = dsh_build.builds()
    assert call["tags"] == [DSH_TAG]
    assert call["containerfile"].endswith("Containerfile.dsh")
    assert build_args(call) == {
        "BASE_IMAGE": DSH_BASE,
        "DSH_VERSION": PROBE_VERSION,
        "DSH_INTEGRITY": PROBE_INTEGRITY,
    }


def test_the_build_context_is_the_containerfile_entry_script_canary_and_npm_files(dsh_build):
    assert run(dsh_build, "--only", "dsh") == 0
    (call,) = dsh_build.builds()
    assert set(call["context_files"]) == CONTEXT


def test_the_dsh_build_gets_no_host_secret_and_never_pulls(dsh_build):
    assert run(dsh_build, "--only", "dsh") == 0
    for call in dsh_build.calls():
        env = call.get("env") or {}
        for name, value in HOST_SECRETS.items():
            assert name not in env and value not in json.dumps(env), name
        assert "pull" not in call["argv"] and "--pull" not in call["argv"]
        assert call.get("sub") in ALLOWED_SUBS, call["argv"]


def test_the_dsh_lock_entry_is_merged_into_an_existing_lock(dsh_build):
    existing = {CLAUDE_TAG: "sha256:" + "1" * 64, "subagent-agy:v1": "sha256:" + "2" * 64}
    dsh_build.lock.write_text(json.dumps(existing))
    assert run(dsh_build, "--only", "dsh") == 0
    lock = json.loads(dsh_build.lock.read_text())
    assert lock[CLAUDE_TAG] == existing[CLAUDE_TAG]
    assert lock["subagent-agy:v1"] == existing["subagent-agy:v1"]
    assert lock[DSH_TAG] == dsh_build.images()[DSH_TAG]
    assert set(lock) == {CLAUDE_TAG, "subagent-agy:v1", DSH_TAG}


def test_the_default_build_does_not_build_dsh(dsh_build):
    """dsh is opt-in (experimental): the default run builds claude and verify-py only."""
    assert run(dsh_build) == 0
    assert sorted(c["tags"][0] for c in dsh_build.builds()) == sorted([CLAUDE_TAG, VERIFY_TAG])
    assert DSH_TAG not in json.loads(dsh_build.lock.read_text())


def test_the_default_build_needs_no_dsh_pin_base_or_lockfile(build):  # noqa: F811
    """The IMG-1 synthetic pins have no [dsh] table and no node:24 base."""
    (build.images_dir / "dsh-package-lock.json").unlink(missing_ok=True)
    assert run(build) == 0
    assert DSH_TAG not in json.loads(build.lock.read_text())


# --- refusals before any build: the pin ------------------------------------------------


@pytest.mark.parametrize("case, kw", [
    ("no-dsh-table", {"table": False}),
    ("no-version", {"omit": ("version",)}),
    ("no-integrity", {"omit": ("integrity",)}),
    ("no-dsh-base", {"dsh_base": None}),
    ("version-short", {"version": "0.2"}),
    ("version-range", {"version": "^0.2.2-rc.5"}),
    ("version-tag", {"version": "latest"}),
    ("version-shell", {"version": "0.2.2-rc.5;id"}),
    ("version-flag", {"version": "-0.2.2"}),
    ("version-space", {"version": "0.2.2 rc.5"}),
    ("version-newline", {"version": "0.2.2-rc.5\n"}),
    ("version-empty-pre", {"version": "0.2.2-"}),
    ("version-int", {"version": 1}),
    ("integrity-sha1", {"integrity": "sha1-" + "A" * 27 + "="}),
    ("integrity-sha256", {"integrity": "sha256-" + "A" * 43 + "="}),
    ("integrity-hex", {"integrity": "sha512-" + "a" * 128}),
    ("integrity-bare", {"integrity": PROBE_INTEGRITY[len("sha512-"):]}),
    ("integrity-short", {"integrity": PROBE_INTEGRITY[:-3] + "="}),
    ("integrity-upper-prefix", {"integrity": "SHA512-" + PROBE_INTEGRITY[7:]}),
    ("integrity-space", {"integrity": PROBE_INTEGRITY[:20] + " " + PROBE_INTEGRITY[21:]}),
    ("integrity-two", {"integrity": PROBE_INTEGRITY + " " + OTHER_INTEGRITY}),
    ("integrity-int", {"integrity": 7}),
])
def test_a_bad_dsh_pin_is_refused_before_any_build(dsh_build, case, kw):
    dsh_build.images_dir.joinpath("pins.toml").write_text(dsh_pins_text(**kw))
    assert_refused(dsh_build, run(dsh_build, "--only", "dsh"))


def test_a_base_that_is_not_local_is_refused(dsh_build):
    dsh_build.set_images({})
    assert_refused(dsh_build, run(dsh_build, "--only", "dsh"))


def test_a_base_that_is_not_digest_pinned_is_refused(dsh_build):
    dsh_build.images_dir.joinpath("pins.toml").write_text(dsh_pins_text(dsh_base="node:24-slim"))
    assert_refused(dsh_build, run(dsh_build, "--only", "dsh"))


def test_an_unpinned_arg_in_containerfile_dsh_is_refused(dsh_build):
    path = dsh_build.images_dir / "Containerfile.dsh"
    text = path.read_text()
    assert "ARG DSH_VERSION" in text
    path.write_text(text.replace("ARG DSH_VERSION", "ARG DSH_VERSION\nARG DSH_REGISTRY", 1))
    assert_refused(dsh_build, run(dsh_build, "--only", "dsh"))


# --- refusals before any build: the lockfile and package.json ---------------------------


DSH = "node_modules/@deepseek-ai/dsh"
DEP = "node_modules/commander"


def _dep(**over):
    entry = {"version": "15.0.0", "resolved": f"{NPM_REGISTRY}commander/-/commander-15.0.0.tgz",
             "integrity": dep_integrity(1)}
    entry.update(over)
    return {k: v for k, v in entry.items() if v is not None}


@pytest.mark.parametrize("case, lock", [
    ("dsh-version-differs", synth_lock(dsh_over={"version": "0.2.2-rc.4"})),
    ("dsh-integrity-differs", synth_lock(integrity=OTHER_INTEGRITY)),
    ("dsh-resolved-other-version", synth_lock(
        dsh_over={"resolved": f"{NPM_REGISTRY}@deepseek-ai/dsh/-/dsh-0.2.2-rc.4.tgz"})),
    ("dsh-missing", synth_lock(drop=(DSH,))),
    ("dep-http", synth_lock(extra={DEP: _dep(
        resolved="http://registry.npmjs.org/commander/-/commander-15.0.0.tgz")})),
    ("dep-other-host", synth_lock(extra={DEP: _dep(
        resolved="https://registry.example.com/commander/-/commander-15.0.0.tgz")})),
    ("dep-lookalike-host", synth_lock(extra={DEP: _dep(
        resolved="https://registry.npmjs.org.example.com/commander-15.0.0.tgz")})),
    ("dep-git", synth_lock(extra={DEP: _dep(
        resolved="git+https://github.com/tj/commander.js.git#abc")})),
    ("dep-file", synth_lock(extra={DEP: _dep(resolved="file:../commander")})),
    ("dep-no-resolved", synth_lock(extra={DEP: _dep(resolved=None)})),
    ("dep-no-integrity", synth_lock(extra={DEP: _dep(integrity=None)})),
    ("dep-sha1", synth_lock(extra={DEP: _dep(integrity="sha1-" + "A" * 27 + "=")})),
    ("dep-link", synth_lock(extra={"node_modules/local": {"resolved": "../local",
                                                          "link": True}})),
    ("root-extra-dep", synth_lock(extra={"": {"dependencies": {
        "@deepseek-ai/dsh": f"^{PROBE_VERSION}", "left-pad": "1.3.0"}}})),
    ("not-json", "{not json"),
    ("not-object", "[]"),
])
def test_a_lockfile_that_does_not_match_the_pin_or_the_registry_is_refused(dsh_build, case, lock):
    write_lock(dsh_build, lock)
    assert_refused(dsh_build, run(dsh_build, "--only", "dsh"))


def test_a_missing_lockfile_is_refused(dsh_build):
    (dsh_build.images_dir / "dsh-package-lock.json").unlink()
    assert_refused(dsh_build, run(dsh_build, "--only", "dsh"))


def test_a_missing_package_json_is_refused(dsh_build):
    (dsh_build.images_dir / "dsh-package.json").unlink()
    assert_refused(dsh_build, run(dsh_build, "--only", "dsh"))


@pytest.mark.parametrize("case, package", [
    ("other-spec", synth_package_json("^0.2.3")),
    ("extra-dep", {"dependencies": {"@deepseek-ai/dsh": f"^{PROBE_VERSION}", "left-pad": "1"}}),
    ("scripts", {**synth_package_json(), "scripts": {"postinstall": "node x.js"}}),
    ("not-json", "{not json"),
])
def test_a_package_json_that_disagrees_with_the_lockfile_is_refused(dsh_build, case, package):
    write_package_json(dsh_build, package)
    assert_refused(dsh_build, run(dsh_build, "--only", "dsh"))


def test_an_exact_package_json_spec_that_matches_the_lock_root_is_accepted(dsh_build):
    write_lock(dsh_build, synth_lock(root_spec=PROBE_VERSION))
    write_package_json(dsh_build, synth_package_json(PROBE_VERSION))
    assert run(dsh_build, "--only", "dsh") == 0


# --- failures and the API --------------------------------------------------------------


def test_a_failed_in_image_check_leaves_the_lock_untouched(dsh_build):
    """An integrity mismatch inside the build (npm ci, or the in-image check) fails the build;
    the fake stands that in as a failed build of the dsh tag."""
    existing = {CLAUDE_TAG: "sha256:" + "1" * 64}
    dsh_build.lock.write_text(json.dumps(existing))
    (dsh_build.state / "scenario.json").write_text(json.dumps({"fail_build_tags": [DSH_TAG]}))
    assert run(dsh_build, "--only", "dsh") != 0
    assert json.loads(dsh_build.lock.read_text()) == existing


def test_the_vm_build_api_refuses_a_bad_pin_with_build_error(dsh_build):
    from subagent.vm_build import BuildError, build_images

    dsh_build.images_dir.joinpath("pins.toml").write_text(
        dsh_pins_text(integrity=PROBE_INTEGRITY[:-3] + "="))
    with pytest.raises(BuildError):
        build_images(dsh_build.images_dir, dsh_build.lock, "dsh")
    assert dsh_build.builds() == []


def test_the_vm_build_api_refuses_a_mismatched_lockfile_with_build_error(dsh_build):
    from subagent.vm_build import BuildError, build_images

    write_lock(dsh_build, synth_lock(integrity=OTHER_INTEGRITY))
    with pytest.raises(BuildError):
        build_images(dsh_build.images_dir, dsh_build.lock, "dsh")
    assert dsh_build.builds() == []


def test_building_agy_needs_no_dsh_pin(dsh_build):
    """The dsh checks apply to the dsh image only."""
    from tests.p4c.conftest import agy_pins_text

    dsh_build.images_dir.joinpath("pins.toml").write_text(agy_pins_text())
    (dsh_build.images_dir / "dsh-package-lock.json").write_text("{not json")
    assert run(dsh_build, "--only", "agy") == 0
    assert [c["tags"] for c in dsh_build.builds()] == [["subagent-agy:v1"]]
