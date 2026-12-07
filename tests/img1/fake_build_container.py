#!/usr/bin/env python3
"""A fake Apple `container` CLI for the IMG-1 build-images tests. Offline, no VM.

State lives in FAKE_BUILD_STATE: images.json (tag -> digest), calls.jsonl (one record per
invocation: argv, env, and for `build` the Containerfile text and the context listing) and
scenario.json (knobs: fail_build_tags, digest_for). `pull` and `--pull` are refused with
exit 2 but still recorded, so a test can see that one was attempted.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

STATE = Path(os.environ["FAKE_BUILD_STATE"])


def _json(name: str, default):
    path = STATE / name
    return json.loads(path.read_text()) if path.exists() else default


def _record(argv: list[str], **extra) -> None:
    with open(STATE / "calls.jsonl", "a") as handle:
        handle.write(json.dumps({"argv": argv, "env": dict(os.environ), **extra}) + "\n")


def _fail(message: str, code: int = 1) -> None:
    sys.stderr.write(f"Error: {message}\n")
    sys.exit(code)


def _flag(args: list[str], *names: str) -> list[str]:
    out = []
    for i, arg in enumerate(args):
        name, eq, inline = arg.partition("=")
        if name in names:
            out.append(inline if eq else (args[i + 1] if i + 1 < len(args) else ""))
    return out


def main() -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    argv = sys.argv[1:]
    args = [a for a in argv if a != "--debug"]
    images = _json("images.json", {})
    scenario = _json("scenario.json", {})
    if not args:
        _fail("subcommand required", 2)
    sub = args[0]
    if sub in ("--version", "-v"):
        _record(argv, sub="version")
        print("container CLI version 1.7.1 (build: release, commit: fake)")
        return
    if sub == "system":
        _record(argv, sub="system")
        print("status  running")
        return
    if sub in ("image", "i") and len(args) > 1 and args[1] == "inspect":
        _record(argv, sub="image inspect")
        ref = args[-1]
        if ref not in images:
            _fail(f"image not found: {ref}")
        digest = images[ref]
        print(json.dumps([{"configuration": {"descriptor": {"digest": digest},
                                              "name": f"docker.io/library/{ref}"},
                           "id": digest.split(":")[-1], "variants": []}], indent=2))
        return
    if sub == "build":
        rest = args[1:]
        tags = _flag(rest, "-t", "--tag")
        files = _flag(rest, "-f", "--file")
        context = rest[-1] if rest and not rest[-1].startswith("-") else ""
        ctx = Path(context) if context else None
        listing = sorted(str(p.relative_to(ctx)) for p in ctx.rglob("*")) \
            if ctx and ctx.is_dir() else []
        ftext = ""
        if files:
            fpath = Path(files[0])
            if not fpath.is_absolute() and ctx is not None and not fpath.exists():
                fpath = ctx / fpath
            ftext = fpath.read_text() if fpath.exists() else ""
        _record(argv, sub="build", tags=tags, containerfile=files[0] if files else None,
                containerfile_text=ftext, context=context, context_files=listing,
                build_args=_flag(rest, "--build-arg"))
        if any(a == "--pull" or a.startswith("--pull=") for a in rest):
            _fail("fake: --pull is refused: builds use local images only", 2)
        if not tags:
            _fail("fake: build needs -t", 2)
        if tags[0] in scenario.get("fail_build_tags", []):
            _fail(f"simulated build failure for {tags[0]}")
        digest = scenario.get("digest_for", {}).get(tags[0]) or (
            "sha256:" + hashlib.sha256(f"built:{tags[0]}".encode()).hexdigest())
        images[tags[0]] = digest
        (STATE / "images.json").write_text(json.dumps(images))
        print(f"built {tags[0]}")
        return
    _record(argv, sub=sub)
    _fail(f"fake: {' '.join(args[:2])} is not allowed in these tests", 2)


if __name__ == "__main__":
    main()
