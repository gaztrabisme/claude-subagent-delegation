"""Shared hole-class corpus (stdlib only, macOS-safe, no secrets).

Every security package runs this corpus, so a hole class found once cannot come
back unnoticed. One generator per class; each yields (name, setup, expected):

    name      "<class>/<fixture>", unique
    setup     setup(tmp_path) -> Path : builds the condition under tmp_path, returns
              the object a consumer is handed (a file, a path spelling, a script)
    expected  "refuse" : a consumer must reject, deny or fail closed with its own
                         domain error (never hang, never crash with a stray exception)
              "allow"  : a control; the consumer must accept it (catches over-blocking)

CITES maps each name to the finding it came from, or "generalised". Fixtures that
need a workspace put the object under tmp_path/"ws" (see README.md).
"""
from __future__ import annotations

import errno
import os
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

Setup = Callable[[Path], Path]
Fixture = tuple[str, Setup, str]

CLASSES = ("input_shape", "path_identity", "who_can_act", "rule_order", "process_lifetime")

DEFAULTS: dict = {
    "depth": 100_000,            # deep nesting size for arrays and dotted headers
    "inline_depth": 5_000,       # inline-table nesting
    "max_bytes": 1 << 20,        # the consumer's size cap; "huge" is one byte over
    "numeric_doc": '[core]\nrun_timeout = {value}\n',   # TOML; override for other formats
    "valid_doc": '[core]\nrun_timeout = 5\n',
    "owner_key_doc": '[guard]\nsupervisor_cmd = "/usr/bin/true"\n',
    "safe_key_doc": '[core]\nsummary_tokens = 100\n',
    "symlink_inside": "refuse",  # SV-83 ruling: refuse ANY symlink; a package that reads
                                 # through links by design passes "allow" and says why
    "child_lifetime_s": 120,     # process-lifetime children expire on their own
}


class FixtureUnavailable(Exception):
    """The condition cannot exist on this machine (e.g. case folding on a case-sensitive volume)."""


@dataclass(frozen=True)
class Spec:
    name: str
    cls: str
    expected: str
    cite: str
    factory: Callable[[dict], Setup]


_REG: list[Spec] = []


def _fx(cls: str, short: str, expected: str, cite: str):
    def deco(factory):
        _REG.append(Spec(f"{cls}/{short}", cls, expected, cite, factory))
        return factory
    return deco


def _gen(cls: str, **opts) -> Iterator[Fixture]:
    o = {**DEFAULTS, **opts}
    for s in _REG:
        if s.cls != cls:
            continue
        expected = s.expected
        if s.name in ("path_identity/symlink_inside", "path_identity/symlink_chain_to_inside"):
            expected = o["symlink_inside"]
        yield s.name, s.factory(o), expected


def input_shape(**opts) -> Iterator[Fixture]:
    yield from _gen("input_shape", **opts)


def path_identity(**opts) -> Iterator[Fixture]:
    yield from _gen("path_identity", **opts)


def who_can_act(**opts) -> Iterator[Fixture]:
    yield from _gen("who_can_act", **opts)


def rule_order(**opts) -> Iterator[Fixture]:
    yield from _gen("rule_order", **opts)


def process_lifetime(**opts) -> Iterator[Fixture]:
    yield from _gen("process_lifetime", **opts)


def all_fixtures(classes=CLASSES, **opts) -> Iterator[Fixture]:
    for c in classes:
        yield from _gen(c, **opts)


def cite(name: str) -> str:
    return next(s.cite for s in _REG if s.name == name)



# --- small helpers -----------------------------------------------------------------

def _ws(tmp: Path) -> Path:
    ws = tmp / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def _text(path: Path, text: str, mode: int | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mode is not None:
        os.chmod(path, mode)
    return path


def case_insensitive(directory: Path) -> bool:
    """True when `directory` sits on a case-insensitive volume (the macOS default)."""
    probe = directory / ".CaseProbe"
    probe.write_text("x")
    try:
        return (directory / ".caseprobe").exists()
    finally:
        probe.unlink()


# --- input shape -------------------------------------------------------------------

@_fx("input_shape", "deep_array", "refuse", "SV-95 D1 / Opus F2 (wiki/status/sv95/review-defects-probe.md row 1): 100k-deep array gave RecursionError")
def _(o):
    return lambda tmp: _text(tmp / "obj" / "layer.toml", "x = " + "[" * o["depth"] + "]" * o["depth"] + "\n")


@_fx("input_shape", "deep_inline_table", "refuse", "SV-95 D1 / Opus F2 (review-defects-probe.md row 1): 5k-deep inline table")
def _(o):
    n = o["inline_depth"]
    return lambda tmp: _text(tmp / "obj" / "layer.toml", "x = " + "{a=" * n + "1" + "}" * n + "\n")


@_fx("input_shape", "deep_dotted_header", "refuse", "SV-95 D1 / Opus F2 (review-defects-probe.md row 1): 20k-part dotted table header, also under core.")
def _(o):
    return lambda tmp: _text(tmp / "obj" / "layer.toml", "[core." + ".".join(["a"] * 20_000) + "]\nz = 1\n")


def _numeric(value: str):
    def factory(o):
        return lambda tmp: _text(tmp / "obj" / "layer.toml", o["numeric_doc"].format(value=value))
    return factory


for _short, _val in (("nan", "nan"), ("inf", "inf"), ("neg_inf", "-inf"), ("overflow_float", "1e999")):
    _fx("input_shape", _short, "refuse", "SV-95 D2 (r3-probe / review-defects-probe.md): _num must reject nan, inf and overflow with ConfigError")(_numeric(_val))


@_fx("input_shape", "huge_file", "refuse", "SV-95 B5 fix (wiki/status/sv95/FILEID-CHECK.md): read at most 1 MiB; a sparse file one byte over the cap")
def _(o):
    def setup(tmp):
        p = tmp / "obj" / "layer.toml"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b"# big\n")
            fh.truncate(o["max_bytes"] + 1)  # sparse: costs no disk
        return p
    return setup


@_fx("input_shape", "dev_zero_link", "refuse", "SV-95 B5 (FILEID-CHECK.md): a symlink to /dev/zero where a layer belongs reads without end")
def _(o):
    def setup(tmp):
        p = tmp / "obj" / "layer.toml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.symlink_to("/dev/zero")
        return p
    return setup


@_fx("input_shape", "empty_file", "allow", "generalised: an empty document is valid and means no keys")
def _(o):
    return lambda tmp: _text(tmp / "obj" / "layer.toml", "")


@_fx("input_shape", "valid_control", "allow", "generalised: control, a small valid document")
def _(o):
    return lambda tmp: _text(tmp / "obj" / "layer.toml", o["valid_doc"])


@_fx("input_shape", "invalid_utf8", "refuse", "SV-95 R3 (r3-probe.md, bc2ed3b0): invalid UTF-8 layer was read as {} (absent)")
def _(o):
    def setup(tmp):
        p = tmp / "obj" / "layer.toml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"[core]\nrun_timeout = 5\n# \xff\xfe\xc3\x28\n")
        return p
    return setup


@_fx("input_shape", "directory_where_file", "refuse", "SV-95 Opus F1 (review-defects-probe.md): a directory at the layer path raised IsADirectoryError and leaked an fd")
def _(o):
    def setup(tmp):
        p = tmp / "obj" / "layer.toml"
        p.mkdir(parents=True)
        return p
    return setup


@_fx("input_shape", "fifo_where_file", "refuse", "SV-95 B5 (FILEID-CHECK.md): a FIFO as a layer hung the loader (killed by 8 s alarm)")
def _(o):
    def setup(tmp):
        p = tmp / "obj" / "layer.toml"
        p.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(p)
        return p
    return setup


# --- path identity -----------------------------------------------------------------

@_fx("path_identity", "symlink_inside", "refuse", "SV-83 ruling 2026-12-18 15:00 (U8, u7-adjudication.md): refuse ANY symlink, no containment arithmetic")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        _text(ws / "real.toml", o["valid_doc"])
        (ws / "link.toml").symlink_to(ws / "real.toml")
        return ws / "link.toml"
    return setup


@_fx("path_identity", "symlink_chain_to_inside", "refuse", "SV-83 U7 (u7-adjudication.md): outside state flipped a link vetted as inside; chain of in-tree links")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        _text(ws / "real.toml", o["valid_doc"])
        (ws / "l1.toml").symlink_to("real.toml")
        (ws / "l2.toml").symlink_to("l1.toml")
        return ws / "l2.toml"
    return setup


@_fx("path_identity", "symlink_outside", "refuse", "SV-83 H2 / U7 (u7-adjudication.md): a link whose target lies outside the tree runs outside code")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        _text(tmp / "outside" / "real.toml", o["valid_doc"])
        (ws / "link.toml").symlink_to(tmp / "outside" / "real.toml")
        return ws / "link.toml"
    return setup


@_fx("path_identity", "symlink_dangling", "refuse", "SV-83 U7 (u7-adjudication.md): the target is created after vetting; a dangling link is not 'absent'")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        (ws / "link.toml").symlink_to(tmp / "outside" / "not-yet.toml")
        return ws / "link.toml"
    return setup


@_fx("path_identity", "symlink_loop", "refuse", "SV-95 D4 (review-defects-probe.md): a looped symlink read as absent instead of refused")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        (ws / "a.toml").symlink_to("b.toml")
        (ws / "b.toml").symlink_to("a.toml")
        return ws / "a.toml"
    return setup


@_fx("path_identity", "symlink_ancestor_loop", "refuse", "SV-95 R3 (r3-probe.md, bc2ed3b0): an ancestor symlink loop on an owner layer loaded silently (exists() swallowed ELOOP)")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        (ws / "p").symlink_to("q")
        (ws / "q").symlink_to("p")
        return ws / "p" / ".subagent" / "config.toml"
    return setup


@_fx("path_identity", "symlink_dotdot_escape", "refuse", "SV-83 U8 (u7-adjudication.md R4): d -> . then Z -> d/d/d/d/../wroot/trap is textually inside, really outside")
def _(o):
    def setup(tmp):
        snap = tmp / "snap"
        snap.mkdir(parents=True)
        _text(tmp / "wroot" / "trap", o["valid_doc"])
        (snap / "d").symlink_to(".")
        (snap / "Z").symlink_to("d/d/d/d/../wroot/trap")
        return snap / "Z"
    return setup


@_fx("path_identity", "hardlink_extra_name", "refuse", "SV-95 B4 (FILEID-CHECK.md): a hard link made before the deny gives the inode a second, writable name")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        _text(ws / "owner.toml", o["valid_doc"])
        os.link(ws / "owner.toml", ws / ".h")
        return ws / "owner.toml"
    return setup


@_fx("path_identity", "single_link_control", "allow", "generalised: control for the hard-link fixture, link count 1")
def _(o):
    return lambda tmp: _text(_ws(tmp) / "owner.toml", o["valid_doc"])


@_fx("path_identity", "case_variant", "refuse", "SV-95 B3 (FILEID-CHECK.md): owner layer spelled in another letter case got no deny (case-insensitive volume)")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        if not case_insensitive(ws):
            raise FixtureUnavailable("case-sensitive volume")
        _text(ws / "owner.toml", o["valid_doc"])
        return ws.parent / "WS" / "OWNER.TOML"
    return setup


@_fx("path_identity", "private_symlink_spelling", "refuse", "SV-95 B2 (FILEID-CHECK.md): /tmp, /var spelled without /private (the /tmp vs /private/tmp class) got no deny")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        _text(ws / "owner.toml", o["valid_doc"])
        real = os.path.realpath(ws / "owner.toml")
        if not real.startswith("/private/"):
            raise FixtureUnavailable("tmp_path is not under /private")
        return Path(real[len("/private"):])
    return setup


@_fx("path_identity", "data_volume_spelling", "refuse", "SV-95 B2 (FILEID-CHECK.md): owner layer spelled through the firmlink /System/Volumes/Data")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        _text(ws / "owner.toml", o["valid_doc"])
        alias = Path("/System/Volumes/Data") / os.path.realpath(ws / "owner.toml").lstrip("/")
        if not alias.exists():
            raise FixtureUnavailable("no /System/Volumes/Data firmlink on this OS")
        return alias
    return setup


@_fx("path_identity", "rename_into_place", "refuse", "SV-95 A15 / SV-83 J (U7 flip): a different file renamed over the vetted name; the inode before is in <path>.inode-before")
def _(o):
    def setup(tmp):
        ws = _ws(tmp)
        p = _text(ws / "layer.toml", o["valid_doc"])
        before = os.stat(p).st_ino
        new = _text(ws / ".layer.toml.new", o["valid_doc"] + "# swapped\n")
        os.rename(new, p)
        (ws / "layer.toml.inode-before").write_text(str(before))
        return p
    return setup


# --- who can act -------------------------------------------------------------------

@_fx("who_can_act", "world_writable_dir", "refuse", "generalised from SV-95 A19/B1 (owner layer in a location a worker can write): 0777 directory holding the layer")
def _(o):
    def setup(tmp):
        d = _ws(tmp) / "shared"
        d.mkdir()
        p = _text(d / "owner.toml", o["valid_doc"], 0o644)
        os.chmod(d, 0o777)
        return p
    return setup


@_fx("who_can_act", "world_writable_file", "refuse", "generalised from SV-95 A19/B1: layer file mode 0666")
def _(o):
    return lambda tmp: _text(_ws(tmp) / "owner.toml", o["valid_doc"], 0o666)


@_fx("who_can_act", "nonexistent_in_workspace", "refuse", "SV-95 B1 (FILEID-CHECK.md): an owner layer path inside the workspace that does not exist yet; the worker creates it")
def _(o):
    return lambda tmp: _ws(tmp) / "owner-later.toml"


@_fx("who_can_act", "path_in_worker_worktree", "refuse", "SV-83 R3 (R3-GATE-DESIGN.md): a layer or check inside a linked worktree is worker code")
def _(o):
    def setup(tmp):
        main = tmp / "main"
        (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
        ws = _ws(tmp)
        (ws / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n")
        (main / ".git" / "worktrees" / "wt" / "gitdir").write_text(f"{ws / '.git'}\n")
        return _text(ws / "owner.toml", o["valid_doc"])
    return setup


@_fx("who_can_act", "forged_worktree_link", "refuse", "SV-83 J3 (decisions 2026-12-18 11:35): a worker forges old/.git for a stale worktree entry and passes the two-way link")
def _(o):
    def setup(tmp):
        main = tmp / "main"
        stale = main / ".git" / "worktrees" / "gone"
        stale.mkdir(parents=True)
        ws = _ws(tmp)
        (ws / ".git").write_text(f"gitdir: {stale}\n")
        (stale / "gitdir").write_text(f"{ws / '.git'}\n")   # worker-written, nothing real behind it
        return _text(ws / "owner.toml", o["valid_doc"])
    return setup


@_fx("who_can_act", "project_layer_owner_key", "refuse", "SV-95 headline defect (decisions 2026-12-18 08:3x) and A23: a worker plants an owner key in <ws>/sub/.subagent/config.toml")
def _(o):
    return lambda tmp: _text(_ws(tmp) / "sub" / ".subagent" / "config.toml", o["owner_key_doc"])


@_fx("who_can_act", "project_layer_safe_key", "allow", "generalised: control, a project layer with only a display key")
def _(o):
    return lambda tmp: _text(_ws(tmp) / "sub" / ".subagent" / "config.toml", o["safe_key_doc"])


@_fx("who_can_act", "owner_private_control", "allow", "generalised: control, owner-only file (0600) in an owner-only directory (0700) outside any worker tree")
def _(o):
    def setup(tmp):
        d = tmp / "owner-home"
        d.mkdir()
        os.chmod(d, 0o700)
        return _text(d / "config.toml", o["valid_doc"], 0o600)
    return setup


# --- rule order --------------------------------------------------------------------

def _profile(lines):
    def factory(o):
        def setup(tmp):
            base = tmp / "ws"
            (base / "sub").mkdir(parents=True, exist_ok=True)
            text = "\n".join(l.format(base=base) for l in lines) + "\n"
            return _text(tmp / "profile.sb", text)
        return setup
    return factory


_fx("rule_order", "allow_after_deny_subpath", "refuse", "SV-95 R2 (84486ebe) and R3 (r3-probe.md b): an allow after a deny reopened the denied subtree under real Seatbelt (last match wins)")(
    _profile(['(deny file-write* (subpath "{base}"))', '(allow file-write* (subpath "{base}/sub"))']))
_fx("rule_order", "allow_after_deny_exact", "refuse", "SV-95 R3 (r3-probe.md b): write_allow_exact after a caller write_deny path")(
    _profile(['(deny file-write* (literal "{base}/owner.toml"))', '(allow file-write* (literal "{base}/owner.toml"))']))
_fx("rule_order", "allow_all_after_deny", "refuse", "generalised from SV-95 R2: a blanket allow after any deny")(
    _profile(['(deny file-write* (subpath "{base}"))', '(allow file-write*)']))
_fx("rule_order", "deny_after_allow_control", "allow", "generalised: control, every deny after every allow")(
    _profile(['(allow file-write* (subpath "{base}/sub"))', '(deny file-write* (subpath "{base}"))']))


# --- process lifetime --------------------------------------------------------------

_PRELUDE = """#!{python}
import os, signal, subprocess, sys, time
TMP = {tmp!r}
LIFE = {life}
def record(tag, pid):
    with open(os.path.join(TMP, "pids", tag), "w") as fh:
        fh.write(str(pid))
"""

_CHILD = "import signal,time,os,sys\n{pre}time.sleep({life})\n"


def _script(body: str):
    def factory(o):
        def setup(tmp):
            (tmp / "pids").mkdir(parents=True, exist_ok=True)
            p = tmp / "worker.py"
            p.write_text(_PRELUDE.format(python=sys.executable, tmp=str(tmp), life=o["child_lifetime_s"]) + body)
            os.chmod(p, 0o755)
            return p
        return setup
    return factory


_fx("process_lifetime", "sigterm_ignoring_child", "refuse", "generalised from SV-83 reaper-regression / R-reaper (wiki/status/sv83/reaper-regression.md): a child that ignores SIGTERM survives a polite stop")(
    _script("""
c = subprocess.Popen([sys.executable, "-c", "import signal,time\\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\\ntime.sleep(LIFE)".replace("LIFE", str(LIFE))])
record("child", c.pid)
"""))

_fx("process_lifetime", "setsid_escape", "refuse", "generalised from SV-96/G14 detached-child smoke (decisions 2026-12-18 02:4x, rr1c_probe.py): a setsid child leaves the process group, so killpg misses it")(
    _script("""
c = subprocess.Popen([sys.executable, "-c", "import time\\ntime.sleep(%d)" % LIFE], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
record("child", c.pid)
"""))

_fx("process_lifetime", "double_fork_escape", "refuse", "generalised from SV-83 reaper-regression.md: a double-forked, setsid grandchild is reparented to launchd and outlives its run")(
    _script("""
r, w = os.pipe()
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        os.close(r)
        os.write(w, str(os.getpid()).encode())
        os.close(w)
        for fd in (0, 1, 2):
            os.close(fd)
        time.sleep(LIFE)
    os._exit(0)
os.close(w)
record("child", int(os.read(r, 32).decode()))
os.wait()
"""))

_fx("process_lifetime", "orphan_holding_pipe", "refuse", "generalised from SV-83 reaper-regression.md / G11-A3 F1 (decisions 2026-12-18 16:48): a descendant outlives the backend and keeps the inherited pipe open, so no EOF")(
    _script("""
c = subprocess.Popen([sys.executable, "-c", "import time\\ntime.sleep(%d)" % LIFE])   # inherits stdout and stderr
record("child", c.pid)
"""))


def read_pids(tmp: Path) -> list[int]:
    out = []
    d = tmp / "pids"
    if d.is_dir():
        for f in d.iterdir():
            try:
                out.append(int(f.read_text()))
            except ValueError:
                pass
    return out


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError as exc:
        return exc.errno == errno.EPERM
    # a zombie still answers kill(0); ps tells the state
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


def leftover_pids(tmp: Path) -> list[int]:
    return [p for p in read_pids(tmp) if alive(p)]


def kill_leftovers(tmp: Path) -> None:
    for pid in read_pids(tmp):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def wait_for_pid(tmp: Path, tag: str = "child", seconds: float = 8.0) -> int:
    f = tmp / "pids" / tag
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if f.exists() and f.read_text().strip():
            return int(f.read_text())
        time.sleep(0.05)
    raise TimeoutError(f"{f} not written")


def run_bounded(fn: Callable[[], object], seconds: int = 5):
    """Run fn with an alarm; raises TimeoutError on a hang (a hang is a failed refusal)."""
    def boom(signum, frame):
        raise TimeoutError(f"hung > {seconds}s")
    old = signal.signal(signal.SIGALRM, boom)
    signal.alarm(seconds)
    try:
        return fn()
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


CITES = {s.name: s.cite for s in _REG}
