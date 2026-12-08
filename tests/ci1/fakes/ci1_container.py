#!/usr/bin/env python3
"""CI-1 fake `container`: the shared tests/fakes/fake_container plus a real ext4 volume root.

Every subcommand except `exec` and `volume create` is handed to the shared fake unchanged.

`volume create` also makes `<volume>/lost+found` and records it as root-owned, as `mkfs.ext4`
leaves it on a fresh Apple `container` volume (live CI-1, 2026-12-08). Scenario knob
`ci1_no_lost_found: true` skips that.

`exec` runs the command for real on the host, with `/workspace` rewritten to the volume
directory (and rewritten back in the output), the volume as working directory, an
environment of PATH only, and `tar`, `find` and `chown` taken from ci1_tools.py (GNU
behaviour). It runs under `sandbox-exec` with a profile that:
  - denies every write outside the volume directory (and /dev), so nothing a command does
    can reach the host;
  - for a path locked "rootowned" (the volume-root lost+found by default): denies listing
    its contents and any write to it or below it (unlink, rmdir, chmod, chown), as a
    root-owned 0700 directory behaves for uid 1000. An exec as root (`-u 0`, `-u root`,
    `--user 0:0`, `--uid 0`) is not bound by it, as root is not.
  - for a path locked "immutable": denies any write to it or below it, for root too (an
    undeletable ordinary path, e.g. chattr +i).
Locks live in `<state>/ci1.json` as {"locks": {volume: {relpath: mode}}}.
The exec is recorded in calls.jsonl exactly as the shared fake records it.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHARED = HERE.parents[1] / "fakes" / "fake_container"
TOOLS = HERE / "ci1_tools.py"
SANDBOX = "/usr/bin/sandbox-exec"
STATE = Path(os.environ["FAKE_CONTAINER_STATE"])
SHIMMED = ("tar", "find", "chown")


def shared():
    loader = SourceFileLoader("ci1_shared_fake_container", str(SHARED))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def ci1_state() -> dict:
    path = STATE / "ci1.json"
    return json.loads(path.read_text()) if path.exists() else {"locks": {}}


def save_ci1(data: dict) -> None:
    (STATE / "ci1.json").write_text(json.dumps(data, indent=1))


def sbpl(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def profile(vdir: str, locks: dict, root: bool) -> str:
    rules = [
        "(version 1)",
        "(allow default)",
        f'(deny file-write* (require-not (require-any (subpath {sbpl(vdir)}) '
        '(subpath "/dev"))))',
    ]
    for rel, mode in sorted(locks.items()):
        target = os.path.join(vdir, rel)
        if mode == "rootowned" and root:
            continue
        rules.append(f"(deny file-write* (subpath {sbpl(target)}))")
        if mode == "rootowned":
            rules.append(f"(deny file-read-data (subpath {sbpl(target)}))")
    return "\n".join(rules)


def shim_dir() -> Path:
    path = STATE / "ci1-bin"
    path.mkdir(exist_ok=True)
    for tool in SHIMMED:
        shim = path / tool
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I -B "{TOOLS}" {tool} "$@"\n')
        shim.chmod(0o755)
    return path


def volume_create(argv: list[str], args: list[str]) -> None:
    done = subprocess.run([sys.executable, str(SHARED), *argv])
    if done.returncode != 0:
        sys.exit(done.returncode)
    rest, positional, i = args[2:], [], 0
    while i < len(rest):
        if rest[i] in ("-s", "--label", "--opt"):
            i += 2
        else:
            positional.append(rest[i])
            i += 1
    name = positional[0]
    fk = shared()
    if not fk.scenario().get("ci1_no_lost_found"):
        lf = fk.volume_dir(name) / "lost+found"
        lf.mkdir(mode=0o700, exist_ok=True)
        data = ci1_state()
        data["locks"].setdefault(name, {})["lost+found"] = "rootowned"
        save_ci1(data)
    sys.exit(0)


def is_root(parsed: dict) -> bool:
    user = parsed["other"].get("user")
    uid = parsed["other"].get("uid")
    if uid is not None and str(uid) == "0":
        return True
    if user is None:
        return False
    return str(user).split(":")[0] in ("0", "root")


def do_exec(args: list[str], argv: list[str]) -> None:
    fk = shared()
    state = fk.load()
    parsed, rest = fk.split_flags(args)
    if not rest:
        fk.fail("container id required", 2)
    cname, command = rest[0], rest[1:]
    stdin = sys.stdin.buffer.read() if "-i" in parsed["bools"] else b""
    fk.record_call(argv, {"sub": "exec", "parsed": parsed, "container": cname,
                          "command": command, "stdin_bytes": len(stdin)})
    cont = state["containers"].get(cname)
    if cont is None:
        fk.fail(f'notFound: "container with ID {cname} not found"')
    if cont["state"] != "running":
        fk.fail(f'invalidState: "container {cname} is not running"')
    if not command:
        fk.fail("command required", 2)
    mounts = [(v, d) for v, d in cont.get("volumes", []) if not v.startswith("HOST:")]
    if len(mounts) != 1:
        fk.fail("fake ci1: exec needs exactly one named volume mounted", 127)
    vol, dest = mounts[0]
    vdir = os.path.realpath(fk.volume_dir(vol))
    locks = ci1_state()["locks"].get(vol, {})
    root = is_root(parsed)
    cmd = [arg.replace(dest, vdir) for arg in command]
    shims = shim_dir()
    if os.path.basename(cmd[0]) in SHIMMED:
        cmd[0] = str(shims / os.path.basename(cmd[0]))
    env = {"PATH": f"{shims}:/usr/bin:/bin", "LC_ALL": "C"}
    try:
        proc = subprocess.run([SANDBOX, "-p", profile(vdir, locks, root), *cmd],
                              input=stdin, cwd=vdir, env=env, capture_output=True)
    except OSError as exc:
        fk.fail(f"fake ci1: cannot start {command[0]}: {exc}", 127)
    out, err = proc.stdout, proc.stderr
    if os.path.basename(command[0]) != "tar":
        out = out.replace(vdir.encode(), dest.encode())
    err = err.replace(vdir.encode(), dest.encode())
    sys.stdout.buffer.write(out)
    sys.stdout.buffer.flush()
    sys.stderr.buffer.write(err)
    sys.exit(proc.returncode)


def main() -> None:
    argv = sys.argv[1:]
    args = [a for a in argv if a != "--debug"]
    STATE.mkdir(parents=True, exist_ok=True)
    if args[:1] == ["exec"]:
        do_exec(args[1:], argv)
    if args[:2] in (["volume", "create"], ["v", "create"]):
        volume_create(argv, args)
    os.execv(sys.executable, [sys.executable, str(SHARED), *argv])


if __name__ == "__main__":
    main()
