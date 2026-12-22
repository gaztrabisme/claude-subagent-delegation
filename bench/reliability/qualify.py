"""Run a release wheel against all frozen contracts without changing the served pin."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tomllib
import zipfile
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from audit import accepted, read
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from run import PIN, ROOT, call, digest, fixture, git, worker
from schedule import schedule
from tasks import TASKS

PATTERN = ["deepseek", "gpubox", "omlx", "deepseek"]
GUIDANCE = (
    " Inspect the public test before editing. Check return types, invalid and empty "
    "inputs, and edge cases against the contract. Avoid writing any files other than "
    "the implementation, including bytecode. Public tests are examples, not exhaustive."
)
VERSION = "2.2.0"
LIMIT = 3
GAP = 10
TIMEOUT = 240


def wheel_check(wheel, env):
    (site,) = (env / "lib").glob("python*/site-packages")
    with zipfile.ZipFile(wheel) as z:
        items = [
            name for name in z.namelist() if name.startswith("subagent/") and not name.endswith("/")
        ]
        if not items:
            raise ValueError("Empty package")
        for name in items:
            rel = name.removeprefix("subagent/")
            source = (
                ROOT / rel
                if rel.startswith(("images/", "examples/", "integrations/"))
                else ROOT / "src" / name
            )
            if (site / name).read_bytes() != z.read(name) or source.read_bytes() != z.read(name):
                raise ValueError(f"Wheel mismatch in {name}")
    return {
        "wheel": wheel.name,
        "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "package_files": len(items),
        "version": VERSION,
    }


def settings(out):
    owner = tomllib.loads((Path.home() / ".config/subagent/config.toml").read_text())
    cfg = out / "config/subagent/config.toml"
    cfg.parent.mkdir(parents=True)
    lines = [
        "[core]",
        'default_provider = "deepseek"',
        "lane_status_ttl_seconds = 0",
        f"session_root = {json.dumps(str(out / 'sessions'))}",
        "max_agents = 3",
        "[vm]",
        "canary_timeout = 45",
        f"package_repos = {json.dumps([str(ROOT)])}",
        f"lock_path = {json.dumps(str(ROOT / 'vm_images.lock'))}",
    ]
    for provider in dict.fromkeys(PATTERN):
        data = owner["providers"][provider]
        lines.extend([f"[providers.{provider}]", 'isolation = "container"', "max_agents = 1"])
        for name in (
            "driver",
            "base_url",
            "model",
            "network_allow",
            "api_key_env",
            "vendor",
            "adapter",
            "compact_window",
            "max_steps",
            "local",
            "experimental",
        ):
            if name in data:
                if name == "base_url":
                    parsed = urlsplit(data[name])
                    if parsed.username or parsed.password or parsed.query or parsed.fragment:
                        raise ValueError("Expected a credential-free endpoint")
                lines.append(f"{name} = {json.dumps(data[name])}")
        if provider != "deepseek":
            lines.extend(
                [
                    f"[providers.{provider}.health]",
                    f"kind = {json.dumps(data['health']['kind'])}",
                    "require_model = true",
                ]
            )
        lines.append(f"[providers.{provider}.pricing]")
        for k in ("kind", "usd", "input", "output", "cache_read", "offpeak_multiplier"):
            if k in data["pricing"]:
                lines.append(f"{k} = {json.dumps(data['pricing'][k])}")
    cfg.write_text("\n".join(lines) + "\n")


def prepare(args):
    out = args.output.resolve()
    if out.is_relative_to(ROOT) or (out / "plan.json").exists() or (out / "plans.json").exists():
        raise ValueError("Use a new private external directory")
    frozen = read(args.baseline)
    controls = read(out / "controls.json")
    for n in TASKS:
        original = frozen["attempts"][n - 1]
        prompt, stub, ref, public, suite = fixture(n)
        assert original["task"] == n and original["fixture"] == digest(stub)
        assert original["checks"] == digest(suite)
        assert controls[n - 1] == frozen["controls"][n - 1]
    env = out / "venv"
    subprocess.run(
        ["uv", "venv", "--offline", "--python", sys.executable, env], cwd=out, check=True
    )
    subprocess.run(
        ["uv", "pip", "install", "--offline", "--python", env / "bin/python", args.wheel.resolve()],
        cwd=out,
        check=True,
        stderr=subprocess.DEVNULL,
    )
    plan = wheel_check(args.wheel, env)
    plan.update(
        source_revision=PIN,
        pattern=PATTERN,
        order=sorted(TASKS),
        gap=GAP,
        timeout=TIMEOUT,
        max_attempts=LIMIT,
        canary_timeout=45,
        controls=controls,
        guidance=GUIDANCE,
        acceptance_minimum=19,
        manual_task_limit=1,
    )
    settings(out)
    (out / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    return out, plan


async def qualify(args):
    out, plan = prepare(args)
    server = StdioServerParameters(
        command=str(args.launcher.resolve(strict=True)),
        args=[str(out / "config"), str(out / "venv/bin/subagent-mcp")],
        cwd=ROOT,
    )
    events = out / "attempts.jsonl"
    ledger = []

    def log(row):
        with events.open("a") as f:
            f.write(json.dumps(row) + "\n")
        print(row["job"], row["provider"], row["number"], row.get("result", "started"), flush=True)

    with open(os.devnull, "w") as sink:
        async with Client(stdio_client(server, errlog=sink), read_timeout_seconds=300) as client:
            view = await call(client, "list")
            assert client.server_info.version == VERSION
            assert Path(view["trace"]).expanduser() == out / "sessions/trace.jsonl"
            assert {p["name"] for p in view["providers"]} == set(PATTERN)

            async def dispatch(item):
                event = asdict(item)
                log(event)
                folder = out / f"{item.job}-{item.number}"
                event["manual"] = False
                try:
                    result = await worker(
                        client,
                        folder,
                        item.provider,
                        item.job,
                        out / "sessions/trace.jsonl",
                        item.number > 1,
                        timeout=TIMEOUT,
                        guidance=GUIDANCE,
                    )
                    result["fixture_revision"] = result.pop("pin")
                    done = read(out / "sessions/done" / (result["run_id"] + ".json"))
                    assert result["state"] == done["state"] and result["verified"] == done.get(
                        "verified", False
                    )
                    assert done["fallback"] == "none"
                    event["record"] = result
                    if accepted(result):
                        event["result"] = "accepted"
                    elif "canary" in str(done.get("error")):
                        event["result"] = "canary"
                    elif not result["scope"]:
                        event["result"] = "no_eligible_patch"
                    elif not result["verified"]:
                        event["result"] = "public_check"
                    else:
                        event["result"] = "independent_check"
                except (
                    TimeoutError,
                    FileNotFoundError,
                    RuntimeError,
                    AssertionError,
                    ValueError,
                ) as exc:
                    event["result"] = "runner_" + type(exc).__name__
                    if (folder / "worktree").exists():
                        git("worktree", "remove", "--force", folder / "worktree")
                log(event)
                ledger.append(event)
                return event["result"] == "accepted"

            answers = await schedule(sorted(TASKS), PATTERN, dispatch, max_attempts=LIMIT, gap=GAP)
    assert wheel_check(args.wheel, out / "venv")["sha256"] == plan["sha256"]
    summary = {
        "tasks": len(answers),
        "accepted": sum(answers.values()),
        "attempts": len(ledger),
        "retried": len({r["job"] for r in ledger if r["number"] > 1}),
        "manual": len({r["job"] for r in ledger if r["manual"]}),
    }
    (out / "result.json").write_text(
        json.dumps({"protocol": plan, "attempts": ledger, "summary": summary}, indent=2) + "\n"
    )
    print(summary)
    return summary["accepted"] >= 19 and summary["manual"] <= 1


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("wheel", type=Path)
    cli.add_argument("launcher", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("baseline", type=Path)
    if not asyncio.run(qualify(cli.parse_args())):
        raise SystemExit(1)
