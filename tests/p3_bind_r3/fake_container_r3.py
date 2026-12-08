#!/usr/bin/env python3
"""The P2 fake `container` CLI (tests/fakes/fake_container, loaded unchanged) with two
additions for the P3-BIND r3 tests:

- `run` / `create` keep every `--label` / `-l` / `--label=` value of the call and store them
  on the container as a dict (`key=value`; a bare `key` maps to "");
- `inspect <container>` prints the real Apple `container` 1.7.1 shape: a one-element list with
  top-level `id`, `configuration` (`id`, `labels`, `image.reference`, `networks`, `readOnly`,
  `capDrop`, `capAdd`, `initProcess.arguments`) and `status` as an object whose run state is
  `status.state` (wiki/status/p2-canary/P3-BIND-LIVE.md).

Every other subcommand (kill, stop, rm, network, volume, list, ...) is the shared fake's own
code, so calls are still recorded in calls.jsonl. The shared fake file is not edited.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import signal
import sys
from pathlib import Path

_BASE_PATH = Path(__file__).resolve().parents[1] / "fakes" / "fake_container"
_loader = importlib.machinery.SourceFileLoader("_p3r3_fake_container_base", str(_BASE_PATH))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
base = importlib.util.module_from_spec(_spec)
_loader.exec_module(base)


def _labels_and_name(args: list[str]) -> tuple[dict[str, str], str | None]:
    labels: dict[str, str] = {}
    name: str | None = None
    i = 0
    while i < len(args):
        arg = args[i]
        if not arg.startswith("-") or arg == "-":
            break
        flag, eq, inline = arg.partition("=")
        if flag in base.VALUE_FLAGS:
            if eq:
                value = inline
            else:
                i += 1
                if i >= len(args):
                    break
                value = args[i]
            if flag in ("--label", "-l"):
                key, _, val = value.partition("=")
                labels[key] = val
            elif flag == "--name":
                name = value
        i += 1
    return labels, name


def _run(sub: str, args: list[str]) -> None:
    labels, name = _labels_and_name(args[1:])
    existed = name is not None and name in base.load()["containers"]
    code: object = 0
    try:
        base.main()
    except SystemExit as exc:
        code = exc.code
    if name is not None and not existed:
        state = base.load()
        cont = state["containers"].get(name)
        if cont is not None:
            parsed, _rest = base.split_flags(args[1:])
            cont["labels"] = labels
            cont["readOnly"] = "--read-only" in parsed["bools"]
            cont["capDrop"] = parsed["cap_drop"]
            cont["capAdd"] = parsed["cap_add"]
            cont["command"] = _rest[1:] if _rest else []
            base.save(state)
    sys.exit(code)


def _inspect(argv: list[str], args: list[str]) -> None:
    base.record_call(argv, {"sub": "inspect"})
    names = [a for a in args[1:] if not a.startswith("-")]
    if not names:
        base.fail("inspect needs a name", 2)
    name = names[-1]
    cont = base.load()["containers"].get(name)
    if cont is None:
        base.fail(f'notFound: "container with ID {name} not found"')
    row = {
        "configuration": {
            "id": name,
            "labels": dict(cont.get("labels") or {}),
            "image": {"reference": cont.get("image", "")},
            "networks": [{"network": cont.get("network", "default"),
                          "options": {"hostname": name}}],
            "readOnly": bool(cont.get("readOnly", False)),
            "capDrop": list(cont.get("capDrop") or []),
            "capAdd": list(cont.get("capAdd") or []),
            "initProcess": {"arguments": list(cont.get("command") or [])},
        },
        "id": name,
        "status": {
            "networks": [],
            "startedDate": "2000-01-01T00:00:00Z",
            "state": cont.get("state", "stopped"),
        },
    }
    print(json.dumps([row]))


def main() -> None:
    argv = sys.argv[1:]
    args = [a for a in argv if a != "--debug"]
    if args and args[0] in ("run", "create"):
        _run(args[0], args)
    elif args and args[0] == "inspect":
        _inspect(argv, args)
    else:
        base.main()


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    main()
