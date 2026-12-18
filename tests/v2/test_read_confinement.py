"""v2 row 5, RR1 read half: a contained worker cannot read outside its workspace.

Goal wiki/goals/2026-12-19-v2.md row 5. A worker on a container lane must see only its own
package worktree (copied into the slot volume at /workspace) plus any declared read-only
toolchain paths. Nothing under the owner's HOME outside the worktree is mounted or readable,
by absolute path, symlink, or environment; no provider key reaches the worker (the key stays in
the host-side proxy route).

Seams (public):
- the spawn plan: every `container run` the server issues during one delegation, as recorded by
  the fake `container` CLI (`FakeEnv.runs()`, parsed volumes, mounts, env, tmpfs, flags)
- the worker's view: `worker_script` (tests/v2/conftest.py) records the files, contents,
  symlink targets and environment the worker found inside /workspace
- `AppleContainerBackend.bridge_proxy(vm, routes, ...)` (stubbed by the `proxy` fixture): the
  route holds the upstream key
Interface the builder may add: a declared read-only toolchain mount must be read-only and lie
outside the owner's HOME; the test accepts it and refuses anything else.

Not covered offline (LIVE rows 9 and 10): reads attempted from a real VM by shell or script.
"""

from __future__ import annotations

import os

from subagent.runs import COMPLETED

from .conftest import (
    HOME_MARKER,
    HOST_SECRETS,
    UPSTREAM_KEY,
    bind_sources,
    container_provider,
    env_map,
    run_lane,
)


def _go(make_lane_settings, tmp_path, worktree):
    settings = make_lane_settings(provider=container_provider())
    run = run_lane(tmp_path, settings, worktree)
    assert run.state == COMPLETED, (run.state, run.error)
    return run


def _host_path_ok(source: str, read_only: bool, home) -> bool:
    """A named volume, or a read-only host path outside HOME (a declared toolchain path)."""
    if not source.startswith(("/", "~", ".")):
        return True
    real = os.path.realpath(os.path.expanduser(source))
    inside_home = os.path.commonpath([real, os.path.realpath(home)]) == os.path.realpath(home)
    return read_only and not inside_home


def test_the_worker_mounts_only_its_slot_volume_at_workspace(
    make_lane_settings, lane_env, tmp_path, git_worktree, home, worker_script
):
    worker_script()
    _go(make_lane_settings, tmp_path, git_worktree)
    (call,) = lane_env.worker_runs()
    writable = [s for s, ro in bind_sources(call) if not ro]
    assert len(writable) == 1 and "/" not in writable[0], call["parsed"]["volumes"]
    assert f"{writable[0]}:/workspace" in call["parsed"]["volumes"]
    for source, read_only in bind_sources(call):
        assert _host_path_ok(source, read_only, home), f"worker mounts host path {source}"


def test_no_container_of_the_run_mounts_a_path_under_the_owner_home(
    make_lane_settings, lane_env, tmp_path, git_worktree, home, worker_script
):
    worker_script()
    _go(make_lane_settings, tmp_path, git_worktree)
    runs = lane_env.runs()
    assert runs, "no container was started"
    for call in runs:
        name = call["parsed"]["other"].get("name")
        for source, read_only in bind_sources(call):
            assert _host_path_ok(source, read_only, home), f"{name} mounts host path {source}"


def test_the_worker_environment_names_no_host_path_and_no_key(
    make_lane_settings, lane_env, tmp_path, git_worktree, home, worker_script, proxy
):
    seen = worker_script()
    _go(make_lane_settings, tmp_path, git_worktree)
    (call,) = lane_env.worker_runs()
    env = env_map(call)
    forbidden = [UPSTREAM_KEY, *HOST_SECRETS.values(), str(home), str(git_worktree),
                 str(tmp_path)]
    for key, value in env.items():
        for bad in forbidden:
            assert bad not in value, f"worker env {key} carries {bad!r}"
    assert env.get("ANTHROPIC_AUTH_TOKEN") == proxy.calls[0]["token"] != UPSTREAM_KEY
    seen_env = (seen / "env").read_text()
    for secret in (UPSTREAM_KEY, *HOST_SECRETS.values()):
        assert secret not in seen_env


def test_the_provider_key_stays_in_the_proxy_route_only(
    make_lane_settings, lane_env, tmp_path, git_worktree, worker_script, proxy
):
    worker_script()
    _go(make_lane_settings, tmp_path, git_worktree)
    (route,) = proxy.calls[0]["routes"]
    assert UPSTREAM_KEY in "".join(route.inject_headers.values())
    recorded = (lane_env.state / "calls.jsonl").read_text()
    recorded += (lane_env.state / "exec.jsonl").read_text()
    assert UPSTREAM_KEY not in recorded, "the upstream key reached a container argv or env"


def test_files_under_home_outside_the_worktree_never_reach_the_worker(
    make_lane_settings, lane_env, tmp_path, git_worktree, home, worker_script
):
    # Tracked symlinks that point out of the worktree, absolute and relative.
    os.symlink(home / ".ssh" / "id_ed25519", git_worktree / "abs_link")
    os.symlink("../Documents/other-project/notes.txt", git_worktree / "rel_link")
    from .conftest import git
    git(git_worktree, "add", "abs_link", "rel_link")
    seen = worker_script()
    _go(make_lane_settings, tmp_path, git_worktree)
    assert "src/app.py" in (seen / "files").read_text().split(), "the capture saw nothing"
    assert HOME_MARKER not in (seen / "content").read_text(errors="replace")
    for target in (seen / "links").read_text().splitlines():
        assert not target.startswith("/") and ".." not in target.split("/"), (
            f"the worker holds a symlink out of its workspace: {target}"
        )
    for path in (lane_env.state / "volumes").rglob("*"):
        if path.is_file() and not path.is_symlink():
            assert HOME_MARKER not in path.read_text(errors="replace"), path


def test_the_verification_container_mounts_only_the_volume_and_has_no_network(
    make_lane_settings, lane_env, tmp_path, git_worktree, home, worker_script
):
    worker_script()
    _go(make_lane_settings, tmp_path, git_worktree)
    (verify,) = lane_env.named_runs("subagent-verify-")
    assert verify["parsed"]["other"]["network"] == "none"
    for source, read_only in bind_sources(verify):
        assert _host_path_ok(source, read_only, home), f"verify mounts host path {source}"
    env = env_map(verify)
    assert not any(UPSTREAM_KEY in v or str(home) in v for v in env.values())


def test_a_lane_with_no_isolation_key_gets_the_same_confined_worker(
    make_lane_settings, lane_env, tmp_path, git_worktree, home, worker_script
):
    """Every open lane by default, not only a lane that asked for the container (row 8 link)."""
    seen = worker_script()
    settings = make_lane_settings(provider=container_provider(isolation=None))
    run = run_lane(tmp_path, settings, git_worktree)
    assert len(lane_env.worker_runs()) == 1, f"default lane ran uncontained: {run.error}"
    (call,) = lane_env.worker_runs()
    for source, read_only in bind_sources(call):
        assert _host_path_ok(source, read_only, home), f"worker mounts host path {source}"
    assert HOME_MARKER not in (seen / "content").read_text(errors="replace")
