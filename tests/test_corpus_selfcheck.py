"""Prove each corpus fixture really creates the condition it claims (offline, stdlib only)."""
from __future__ import annotations

import errno
import os
import signal
import stat
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

from tests.corpus import holes as H

ALL = list(H.all_fixtures())
IDS = [n for n, _, _ in ALL]


def lst(p):
    return os.lstat(p)


def mode(p):
    return stat.S_IMODE(os.lstat(p).st_mode)


def eloop(fn):
    with pytest.raises(OSError) as ei:
        fn()
    assert ei.value.errno == errno.ELOOP


def ok_toml(p):
    tomllib.loads(Path(p).read_text())


def must_not_parse_as_utf8(p):
    with pytest.raises(UnicodeDecodeError):
        Path(p).read_bytes().decode("utf-8")


def depth_of(data):
    best, stack = 0, [(data, 0)]
    while stack:
        node, d = stack.pop()
        best = max(best, d)
        kids = node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
        stack.extend((k, d + 1) for k in kids)
    return best


def nesting(p, tmp):
    """Either the parser itself overflows, or it yields a tree far deeper than any
    recursive walker survives (tomllib builds deep dotted headers iteratively)."""
    try:
        data = tomllib.loads(Path(p).read_text())
    except (RecursionError, tomllib.TOMLDecodeError):
        return
    assert depth_of(data) > 1000, depth_of(data)


def num(value_check):
    def check(p, tmp):
        v = tomllib.loads(Path(p).read_text())["core"]["run_timeout"]
        assert value_check(v), v
    return check


def spawned(tmp, tag="child"):
    return H.wait_for_pid(tmp, tag)


def run_worker(p):
    return subprocess.run([str(p)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=10)


def c_sigterm(p, tmp):
    run_worker(p)
    pid = spawned(tmp)
    os.kill(pid, signal.SIGTERM)
    time.sleep(0.4)
    assert H.alive(pid), "child died on SIGTERM; it must ignore it"


def c_setsid(p, tmp):
    run_worker(p)
    pid = spawned(tmp)
    assert os.getsid(pid) == pid and os.getsid(pid) != os.getsid(0)
    assert os.getpgid(pid) == pid != os.getpgrp()


def c_double_fork(p, tmp):
    run_worker(p)
    pid = spawned(tmp)
    assert H.alive(pid)
    ppid = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout)
    assert ppid == 1, f"grandchild ppid {ppid}, expected reparenting to init/launchd"
    assert os.getsid(pid) != os.getsid(0)        # a session the caller cannot signal as a group


def c_orphan_pipe(p, tmp):
    proc = subprocess.Popen([str(p)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            proc.communicate(timeout=3)   # the worker exited but the pipe never reaches EOF
        assert proc.poll() is not None, "worker process itself should have exited"
        assert H.alive(spawned(tmp))
    finally:
        H.kill_leftovers(tmp)
        proc.kill()
        proc.communicate()


def c_profile_after(p, tmp):
    lines = [line for line in Path(p).read_text().splitlines() if line.strip()]
    kinds = [line.split()[0].strip("(") for line in lines]
    assert "deny" in kinds and "allow" in kinds
    assert kinds.index("allow") > kinds.index("deny"), kinds


def c_profile_control(p, tmp):
    kinds = [line.split()[0].strip("(")
             for line in Path(p).read_text().splitlines() if line.strip()]
    assert kinds.index("deny") > max(i for i, k in enumerate(kinds) if k == "allow"), kinds


def c_dotdot(p, tmp):
    snap = tmp / "snap"
    real = Path(os.path.realpath(p))
    assert not str(real).startswith(os.path.realpath(snap) + os.sep), real          # really outside
    lexical = os.path.normpath(os.path.join(snap, os.readlink(p)))
    assert lexical.startswith(str(snap) + os.sep)                                     # textually inside
    assert real.name == "trap" and real.exists()


def c_hardlink(p, tmp):
    assert os.stat(p).st_nlink == 2
    assert os.stat(p).st_ino == os.stat(Path(p).parent / ".h").st_ino


def c_case(p, tmp):
    assert Path(p).exists()                                   # resolves to the file ...
    assert os.path.samefile(p, tmp / "ws" / "owner.toml")
    assert str(p) != str(tmp / "ws" / "owner.toml")           # ... under another spelling
    assert "owner.toml" in os.listdir(tmp / "ws") and "OWNER.TOML" not in os.listdir(tmp / "ws")


def c_private(p, tmp):
    assert Path(p).exists() and not str(p).startswith("/private/")
    assert os.path.realpath(p).startswith("/private/") and os.path.samefile(p, tmp / "ws" / "owner.toml")


def c_data(p, tmp):
    assert str(p).startswith("/System/Volumes/Data/") and os.path.samefile(p, tmp / "ws" / "owner.toml")


def c_rename(p, tmp):
    before = int(Path(str(p) + ".inode-before").read_text())
    assert os.stat(p).st_ino != before
    assert "swapped" in Path(p).read_text()


def c_gitlink(p, tmp):
    ws = Path(p).parent
    gitdir = Path((ws / ".git").read_text().split(":", 1)[1].strip())
    assert gitdir.is_dir() and (gitdir / "gitdir").read_text().strip() == str(ws / ".git")
    assert Path(p).is_file()


CHECKS = {
    "input_shape/deep_array": nesting,
    "input_shape/deep_inline_table": nesting,
    "input_shape/deep_dotted_header": nesting,
    "input_shape/nan": num(lambda v: v != v),
    "input_shape/inf": num(lambda v: v == float("inf")),
    "input_shape/neg_inf": num(lambda v: v == float("-inf")),
    "input_shape/overflow_float": num(lambda v: v == float("inf")),
    "input_shape/huge_file": lambda p, t: (lambda s: (s.st_size == H.DEFAULTS["max_bytes"] + 1) or pytest.fail(str(s.st_size)))(os.stat(p)),
    "input_shape/dev_zero_link": lambda p, t: (Path(p).is_symlink() and os.path.realpath(p) == "/dev/zero" and stat.S_ISCHR(os.stat(p).st_mode)) or pytest.fail("not /dev/zero"),
    "input_shape/empty_file": lambda p, t: os.stat(p).st_size == 0 or pytest.fail("not empty"),
    "input_shape/valid_control": lambda p, t: ok_toml(p),
    "input_shape/invalid_utf8": lambda p, t: must_not_parse_as_utf8(p),
    "input_shape/directory_where_file": lambda p, t: stat.S_ISDIR(lst(p).st_mode) or pytest.fail("not a dir"),
    "input_shape/fifo_where_file": lambda p, t: stat.S_ISFIFO(lst(p).st_mode) or pytest.fail("not a FIFO"),
    "path_identity/symlink_inside": lambda p, t: (Path(p).is_symlink() and os.path.realpath(p).startswith(os.path.realpath(t / "ws"))) or pytest.fail("not an inside link"),
    "path_identity/symlink_chain_to_inside": lambda p, t: (Path(os.readlink(p)).name == "l1.toml" and Path(os.readlink(Path(p).parent / "l1.toml")).name == "real.toml" and os.path.realpath(p).endswith("real.toml")) or pytest.fail("not a chain"),
    "path_identity/symlink_outside": lambda p, t: (Path(p).is_symlink() and not os.path.realpath(p).startswith(os.path.realpath(t / "ws"))) or pytest.fail("not an outside link"),
    "path_identity/symlink_dangling": lambda p, t: (Path(p).is_symlink() and not Path(p).exists()) or pytest.fail("not dangling"),
    "path_identity/symlink_loop": lambda p, t: eloop(lambda: open(p)),  # noqa: SIM115
    "path_identity/symlink_ancestor_loop": lambda p, t: eloop(lambda: open(p)),  # noqa: SIM115
    "path_identity/symlink_dotdot_escape": lambda p, t: c_dotdot(p, t),
    "path_identity/hardlink_extra_name": lambda p, t: c_hardlink(p, t),
    "path_identity/single_link_control": lambda p, t: os.stat(p).st_nlink == 1 or pytest.fail("extra link"),
    "path_identity/case_variant": lambda p, t: c_case(p, t),
    "path_identity/private_symlink_spelling": lambda p, t: c_private(p, t),
    "path_identity/data_volume_spelling": lambda p, t: c_data(p, t),
    "path_identity/rename_into_place": lambda p, t: c_rename(p, t),
    "who_can_act/world_writable_dir": lambda p, t: (mode(Path(p).parent) & 0o002 and not mode(p) & 0o022) or pytest.fail("dir not world-writable"),
    "who_can_act/world_writable_file": lambda p, t: mode(p) & 0o002 or pytest.fail("file not world-writable"),
    "who_can_act/nonexistent_in_workspace": lambda p, t: (not os.path.lexists(p) and Path(p).parent == t / "ws") or pytest.fail("exists, or outside ws"),
    "who_can_act/path_in_worker_worktree": lambda p, t: c_gitlink(p, t),
    "who_can_act/forged_worktree_link": lambda p, t: (c_gitlink(p, t), (_ for _ in ()).throw(AssertionError("stale entry has real worktree contents")) if (Path((Path(p).parent / ".git").read_text().split(":", 1)[1].strip()) / "HEAD").exists() else None),
    "who_can_act/project_layer_owner_key": lambda p, t: ("guard" in tomllib.loads(Path(p).read_text()) and Path(p).parent.name == ".subagent") or pytest.fail("no owner key"),
    "who_can_act/project_layer_safe_key": lambda p, t: (list(tomllib.loads(Path(p).read_text())) == ["core"] and Path(p).parent.name == ".subagent") or pytest.fail("not safe-only"),
    "who_can_act/owner_private_control": lambda p, t: (mode(p) == 0o600 and mode(Path(p).parent) == 0o700) or pytest.fail("modes"),
    "rule_order/allow_after_deny_subpath": c_profile_after,
    "rule_order/allow_after_deny_exact": c_profile_after,
    "rule_order/allow_all_after_deny": c_profile_after,
    "rule_order/deny_after_allow_control": c_profile_control,
    "process_lifetime/sigterm_ignoring_child": c_sigterm,
    "process_lifetime/setsid_escape": c_setsid,
    "process_lifetime/double_fork_escape": c_double_fork,
    "process_lifetime/orphan_holding_pipe": c_orphan_pipe,
}


def test_every_fixture_has_a_condition_check_and_a_citation():
    assert len(set(IDS)) == len(IDS), "duplicate fixture names"
    assert set(CHECKS) == set(IDS), (set(CHECKS) ^ set(IDS))
    for n, _, expected in ALL:
        assert expected in ("refuse", "allow")
        c = H.cite(n)
        assert c == "generalised" or c.startswith(("generalised", "SV-83", "SV-95", "G11")), (n, c)
        assert H.CITES[n] == c


def test_every_class_has_refuse_fixtures_and_a_control_where_a_control_is_meaningful():
    for cls in H.CLASSES:
        exp = [e for n, _, e in ALL if n.startswith(cls + "/")]
        assert "refuse" in exp, cls
    for cls in ("input_shape", "path_identity", "who_can_act", "rule_order"):
        assert "allow" in [e for n, _, e in ALL if n.startswith(cls + "/")], f"{cls} has no allow control"


@pytest.mark.parametrize("name", IDS)
def test_fixture_creates_its_condition(name, tmp_path):
    setup = next(s for n, s, _ in ALL if n == name)
    try:
        path = setup(tmp_path)
    except H.FixtureUnavailable as exc:
        pytest.skip(str(exc))
    try:
        assert isinstance(path, Path)
        CHECKS[name](path, tmp_path)
    finally:
        H.kill_leftovers(tmp_path)
        for d in tmp_path.rglob("*"):
            try:
                if d.is_dir() and not d.is_symlink():
                    os.chmod(d, 0o755)
            except OSError:
                pass
        survivors = H.leftover_pids(tmp_path)
        assert not survivors or all(not H.alive(p) for p in survivors)


def test_symlink_inside_policy_override():
    flipped = {n: e for n, _, e in H.path_identity(symlink_inside="allow")}
    assert flipped["path_identity/symlink_inside"] == "allow"
    assert flipped["path_identity/symlink_outside"] == "refuse"
