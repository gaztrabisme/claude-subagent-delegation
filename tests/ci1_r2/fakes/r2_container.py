#!/usr/bin/env python3
"""CI-1 r2 fake `container`: tests/ci1/fakes/ci1_container.py (locked, used unchanged) plus
two knobs the ext4 volume needs and a case-insensitive host cannot hold on disk.

- Scenario `r2_extra_members`: a list of {"name", "type": "dir"|"file"|"symlink", "data",
  "linkname"} appended to the archive every `exec ... tar -c...` writes. Real ext4 is
  case-sensitive, so a worker can hold `lost+found/` and `LOST+FOUND/pwn.py` side by side;
  the macOS volume directory cannot, so the twin is injected here.
- Root `tar -x` mode semantics. GNU tar run by root defaults to `--same-permissions`, so
  set-id and sticky bits in the archive land on disk. The host sandbox silently strips
  set-id bits, so the volume directory cannot show them; instead, every member of an
  incoming archive whose mode has any of 0o7000 is appended to `<state>/r2_setid.jsonl`
  as {"name", "mode"} ("would land"). When the exec argv carries `--no-same-permissions`
  (or `--no-preserve-permissions`) the modes are masked to 0o777 first and nothing is
  recorded, modelling that option.

Every other subcommand, and every exec, is otherwise passed to the ci1 fake unchanged.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CI1 = HERE.parents[1] / "ci1" / "fakes" / "ci1_container.py"
STATE = Path(os.environ["FAKE_CONTAINER_STATE"])
NO_SAME_PERMS = ("--no-same-permissions", "--no-preserve-permissions")


def scenario() -> dict:
    path = STATE / "scenario.json"
    return json.loads(path.read_text()) if path.exists() else {}


def exec_command(args: list[str]) -> tuple[list[str], list[str]]:
    """(exec flags, command) for `exec [flags] NAME cmd...` with the shared fake's flags."""
    value_flags = {"-u", "--user", "--uid", "--gid", "-e", "--env", "-w", "--workdir",
                   "--cwd", "--env-file"}
    i = 1
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        name = args[i].partition("=")[0]
        i += 2 if name in value_flags and "=" not in args[i] else 1
    return args[1:i], args[i + 1:]


def tar_mode(command: list[str]) -> str | None:
    if not command or os.path.basename(command[0]) != "tar":
        return None
    for arg in command[1:]:
        if arg in ("--create",):
            return "c"
        if arg in ("--extract", "--get"):
            return "x"
        if arg.startswith("-") and not arg.startswith("--"):
            if "c" in arg[1:]:
                return "c"
            if "x" in arg[1:]:
                return "x"
    return None


def mask_modes(data: bytes) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as src, \
            tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as dst:
        for member in src:
            member.mode &= 0o777
            dst.addfile(member, src.extractfile(member) if member.isreg() else None)
    return out.getvalue()


def record_setid(data: bytes) -> None:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as src:
        hits = [{"name": m.name, "mode": m.mode} for m in src if m.mode & 0o7000]
    if hits:
        with open(STATE / "r2_setid.jsonl", "a") as handle:
            for hit in hits:
                handle.write(json.dumps(hit) + "\n")


def add_members(data: bytes, extra: list[dict]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as src, \
            tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as dst:
        for member in src:
            dst.addfile(member, src.extractfile(member) if member.isreg() else None)
        for item in extra:
            info = tarfile.TarInfo(item["name"])
            kind = item.get("type", "file")
            if kind == "dir":
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                dst.addfile(info)
            elif kind == "symlink":
                info.type, info.linkname = tarfile.SYMTYPE, item.get("linkname", "x")
                dst.addfile(info)
            else:
                body = item.get("data", "x").encode()
                info.size, info.mode = len(body), 0o644
                dst.addfile(info, io.BytesIO(body))
    return out.getvalue()


def main() -> None:
    argv = sys.argv[1:]
    args = [a for a in argv if a != "--debug"]
    base = [sys.executable, str(CI1)]
    if args[:1] != ["exec"]:
        os.execv(sys.executable, [*base, *argv])
    flags, command = exec_command(args)
    mode = tar_mode(command)
    stdin = sys.stdin.buffer.read() if "-i" in flags else b""
    if mode == "x" and stdin:
        if any(a in NO_SAME_PERMS for a in command):
            stdin = mask_modes(stdin)
        else:
            record_setid(stdin)
    done = subprocess.run([*base, *argv], input=stdin, capture_output=True)
    out = done.stdout
    extra = scenario().get("r2_extra_members")
    if mode == "c" and extra and out:
        out = add_members(out, extra)
    sys.stdout.buffer.write(out)
    sys.stdout.buffer.flush()
    sys.stderr.buffer.write(done.stderr)
    sys.exit(done.returncode)


if __name__ == "__main__":
    main()
