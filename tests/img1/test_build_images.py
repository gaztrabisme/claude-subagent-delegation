"""`subagent vm build-images`: local-base builds, lock writing, never pulling, operator-only."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

from subagent import cli
from subagent.vm import (
    AppleContainerBackend,
    SpawnRefused,
    VmConfig,
    load_image_lock,
)

from .conftest import CLAUDE_TAG, HOST_SECRETS, IMAGES, REPO, VERIFY_TAG, load_pins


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


def tag_of(call) -> str:
    argv = call["argv"]
    for i, arg in enumerate(argv):
        if arg in ("-t", "--tag"):
            return argv[i + 1]
    raise AssertionError(f"no tag in {argv}")


def declared_args(call) -> set[str]:
    return {m.group(1) for m in re.finditer(r"^\s*ARG\s+(\w+)", call["containerfile_text"], re.M)}


def test_builds_both_images_from_the_pinned_local_bases(build):
    assert run(build) == 0
    calls = build.builds()
    assert [tag_of(c) for c in calls] == [CLAUDE_TAG, VERIFY_TAG]
    data = load_pins()
    claude, verify = calls
    assert build_args(claude) == {"BASE_IMAGE": data["base"]["claude"],
                                  "CLAUDE_VERSION": data["claude"]["version"]}
    assert build_args(verify) == {"BASE_IMAGE": data["base"]["verify_py"],
                                  "UV_VERSION": data["uv"]["version"],
                                  "PYTHON_VERSION": data["python"]["version"],
                                  "PYTEST_VERSION": data["pytest"]["version"]}
    for call in calls:
        assert set(build_args(call)) == declared_args(call), "args passed must match ARGs declared"
    assert "Containerfile.claude" in claude["containerfile"]
    assert "Containerfile.verify-py" in verify["containerfile"]
    assert "subagent-canary" in claude["context_files"]


def test_the_base_is_checked_locally_before_each_build(build):
    assert run(build) == 0
    seen = []
    for call in build.calls():
        if call.get("sub") == "image inspect":
            seen.append(call["argv"][-1])
        elif call.get("sub") == "build":
            seen.append("BUILD " + build_args(call)["BASE_IMAGE"])
    data = load_pins()
    assert seen.index(data["base"]["claude"]) < seen.index("BUILD " + data["base"]["claude"])
    assert seen.index(data["base"]["verify_py"]) < seen.index("BUILD " + data["base"]["verify_py"])


def test_never_pulls(build):
    assert run(build) == 0
    for call in build.calls():
        argv = call["argv"]
        assert call.get("sub") not in ("pull", "image pull"), argv
        assert "pull" not in argv
        for i, arg in enumerate(argv):
            if arg == "--pull":
                assert argv[i + 1:i + 2] in (["false"], ["never"], ["no"]), argv
            elif arg.startswith("--pull="):
                assert arg.split("=", 1)[1] in ("false", "never", "no"), argv


def test_refuses_when_the_base_is_not_local_and_changes_nothing(build):
    (build.state / "images.json").write_text(json.dumps({}))
    assert run(build) != 0
    assert build.builds() == []
    assert not build.lock.exists()
    for call in build.calls():
        assert "pull" not in call["argv"]


def test_refuses_when_only_one_base_is_local(build):
    data = load_pins()
    images = build.images()
    images.pop(data["base"]["verify_py"])
    (build.state / "images.json").write_text(json.dumps(images))
    assert run(build) != 0
    assert not build.lock.exists(), "a refused run must not write a partial lock"
    assert CLAUDE_TAG not in build.images()


def test_writes_the_lock_vm_py_reads(build):
    assert run(build) == 0
    raw = json.loads(build.lock.read_text())
    assert set(raw) == {CLAUDE_TAG, VERIFY_TAG}
    assert all(re.fullmatch(r"sha256:[0-9a-f]{64}", d) for d in raw.values())
    assert load_image_lock(build.lock) == raw
    assert raw == {CLAUDE_TAG: build.images()[CLAUDE_TAG], VERIFY_TAG: build.images()[VERIFY_TAG]}


def test_lock_digest_is_the_descriptor_digest_image_inspect_reports(build):
    build.scenario(digest_for={CLAUDE_TAG: "sha256:" + "d" * 64, VERIFY_TAG: "sha256:" + "e" * 64})
    assert run(build) == 0
    assert load_image_lock(build.lock) == {CLAUDE_TAG: "sha256:" + "d" * 64,
                                           VERIFY_TAG: "sha256:" + "e" * 64}


def test_written_lock_passes_the_existing_verifier_and_image_gate(build):
    assert run(build) == 0
    lock = load_image_lock(build.lock)
    backend = AppleContainerBackend(VmConfig(lock_path=build.lock, canary="off"))
    for tag in (CLAUDE_TAG, VERIFY_TAG):
        assert backend._image_gate(SimpleNamespace(image_tag=tag), lock[tag]) == lock[tag]
    # The verifier is real: an image rebuilt after the lock was written is refused.
    build.add_image(CLAUDE_TAG, "sha256:" + "f" * 64)
    with pytest.raises(SpawnRefused) as err:
        backend._image_gate(SimpleNamespace(image_tag=CLAUDE_TAG), lock[CLAUDE_TAG])
    assert err.value.reason == "image_digest_mismatch"


def test_a_failed_build_never_touches_an_existing_lock(build):
    old = json.dumps({CLAUDE_TAG: "sha256:" + "9" * 64, "other:v1": "sha256:" + "8" * 64})
    build.lock.write_text(old)
    build.scenario(fail_build_tags=[VERIFY_TAG])
    assert run(build) != 0
    assert build.lock.read_text() == old
    assert sorted(p.name for p in build.lock.parent.iterdir()) == ["vm_images.lock"]


def test_a_failed_build_creates_no_lock(build):
    build.scenario(fail_build_tags=[CLAUDE_TAG])
    assert run(build) != 0
    assert not build.lock.exists()
    assert list(build.lock.parent.iterdir()) == []


def test_a_successful_run_leaves_only_the_lock_beside_it(build):
    assert run(build) == 0
    assert [p.name for p in build.lock.parent.iterdir()] == ["vm_images.lock"]


def test_only_builds_one_image_and_keeps_other_lock_entries(build):
    build.lock.write_text(json.dumps({"other:v1": "sha256:" + "8" * 64}))
    assert run(build, "--only", "claude") == 0
    assert [tag_of(c) for c in build.builds()] == [CLAUDE_TAG]
    lock = load_image_lock(build.lock)
    assert lock["other:v1"] == "sha256:" + "8" * 64
    assert lock[CLAUDE_TAG] == build.images()[CLAUDE_TAG]
    assert VERIFY_TAG not in lock


def test_only_rejects_an_unknown_image(build):
    with pytest.raises(SystemExit) as exc:
        run(build, "--only", "nope")
    assert exc.value.code != 0
    assert build.builds() == []


def test_a_malformed_existing_lock_is_refused_not_overwritten(build):
    build.lock.write_text("not json")
    assert run(build) != 0
    assert build.lock.read_text() == "not json"


def test_build_child_gets_no_host_credentials(build):
    assert run(build) == 0
    for call in build.calls():
        for name in HOST_SECRETS:
            assert name not in call["env"], f"{name} leaked into a container build"


def test_missing_pins_or_containerfile_fails_without_building(build):
    (build.images_dir / "Containerfile.verify-py").unlink()
    assert run(build) != 0
    assert build.builds() == []
    assert not build.lock.exists()


def test_help_lists_the_flags():
    with pytest.raises(SystemExit) as exc:
        cli.main(["vm", "build-images", "--help"])
    assert exc.value.code == 0


def test_build_images_is_not_reachable_through_mcp_or_the_graph_tools():
    for path in [REPO / "src/subagent/mcp_server.py", *(REPO / "src/subagent/graph").rglob("*.py")]:
        text = path.read_text()
        assert "build-images" not in text and "build_images" not in text, path
    assert "build-images" in (REPO / "src/subagent/cli.py").read_text()
    assert IMAGES.is_dir()
