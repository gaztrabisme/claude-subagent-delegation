"""Run frozen implementation repairs through a pinned production MCP server."""

from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
import io
import json
import os
import subprocess
import tarfile
import time
from pathlib import Path

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from tasks import TASKS

PIN = "48abc0a61eb1f82cdcf1bd6db53ec1add0dc388a"
IMAGE = "subagent-verify-py:v1"
VERIFY = "PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -q test_public.py"
ROOT = Path(__file__).resolve().parents[2]


def git(*args, cwd=ROOT):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def digest(source):
    return hashlib.sha256(source.encode()).hexdigest()


def fixture(n):
    path, fn, spec, inputs, support = TASKS[n]
    source = git("show", f"{PIN}:{path}")
    nodes = ast.parse(source).body
    chosen = []
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            keys = [v.asname or v.name for v in node.names]
        elif isinstance(node, ast.Assign):
            keys = [getattr(v, "id", "") for v in node.targets]
        else:
            keys = [getattr(node, "name", "")]
        if fn in keys:
            target = node
        elif set(keys) & set(support.split()):
            chosen.append(ast.get_source_segment(source, node))
    head = "from __future__ import annotations\n" + "\n".join(chosen) + "\n\n"
    if n == 20:
        head += git("show", f"{PIN}:{path.replace('merge.py', 'models.py')}") + "\n"
    ref = head + ast.get_source_segment(source, target) + "\n"
    stub = (
        head + "def " + fn + "(" + ast.unparse(target.args) + "):\n    raise NotImplementedError\n"
    )
    # Evaluate only the selected trusted revision on the host, never model output.
    context = {}
    exec(ref, context)

    def suite(samples):
        text = (
            "import unittest\nfrom datetime import date, datetime, timezone, timedelta\n"
            f"from module import {fn}"
            + (", Segment" if n == 20 else "")
            + "\nclass Checks(unittest.TestCase):\n"
        )
        for i, args in enumerate(samples):
            expr = f"{fn}({args})"
            text += f"    def test_{i}(self):\n"
            try:
                value = eval(expr, context)
            except (ValueError, TypeError, KeyError) as exc:
                expected_error = "ValueError" if isinstance(exc, ValueError) else type(exc).__name__
                text += f"        with self.assertRaises({expected_error}):\n            {expr}\n"
            else:
                text += (
                    f"        result = {expr}\n        expected = {value!r}\n"
                    "        self.assertEqual(result, expected)\n"
                    "        self.assertIs(type(result), type(expected))\n"
                )
        return text

    prompt = (
        f"Restore {fn} in module.py. {spec} Change only module.py. Keep existing "
        "helpers, use Python standard library, no new files or bytecode. Stop after editing."
    )
    return prompt, stub, ref, suite(inputs[:1]), suite(inputs)


def check_image():
    locked = json.loads((ROOT / "vm_images.lock").read_text())[IMAGE]
    metadata = json.loads(subprocess.check_output(["container", "image", "inspect", IMAGE]))
    if metadata[0]["configuration"]["descriptor"]["digest"] != locked:
        raise ValueError("Verifier image digest differs from trusted lock")


def replay(code, suite):
    check_image()
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name, content in (("module.py", code), ("test_all.py", suite)):
            info = tarfile.TarInfo(name)
            raw = content.encode()
            info.size = len(raw)
            archive.addfile(info, io.BytesIO(raw))
    run = subprocess.run(
        [
            "container",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "-u",
            "1000:1000",
            "--tmpfs",
            "/tmp",
            IMAGE,
            "sh",
            "-c",
            "cd /tmp && tar xf - && python -B -m unittest -q test_all.py",
        ],
        input=data.getvalue(),
        capture_output=True,
        timeout=90,
    )
    count = suite.count("    def test_")
    output = run.stderr.decode(errors="replace")
    if f"Ran {count} tests" not in output:
        return "import_failed" if "Failed to import test module" in output else "infra"
    return "passed" if run.returncode == 0 and "OK" in output else "wrong_output"


async def call(client, tool, **kwargs):
    response = await client.call_tool(tool, kwargs)
    if response.is_error:
        raise RuntimeError(f"{tool} refused")
    return response.structured_content or json.loads(response.content[0].text)


async def worker(client, folder, provider, n, trace, retry, *, timeout=150, guidance=""):
    prompt, stub, ref, public, tests = fixture(n)
    plans = folder.parent / "plans.json"
    if plans.exists() and (plan := json.loads(plans.read_text()).get(str(n))):
        prompt += " Plan: " + plan
    if retry:
        prompt += " Read test_public.py before editing and check exact expected types and shapes."
    prompt += guidance
    folder.mkdir()
    if folder.resolve().is_relative_to(ROOT):
        raise ValueError("Use a separate private output directory")
    target = folder / "worktree"
    git("worktree", "add", "-q", "--detach", "--no-checkout", target, PIN)
    git("sparse-checkout", "set", "--no-cone", "/module.py", "/test_public.py", cwd=target)
    git("checkout", "-q", "--detach", PIN, cwd=target)
    code = target / "module.py"
    code.write_text(stub)
    (target / "test_public.py").write_text(public)
    git("add", "module.py", "test_public.py", cwd=target)
    assert {p.name for p in target.iterdir()} == {".git", "module.py", "test_public.py"}
    start = time.monotonic()
    print(n, provider, "dispatch", flush=True)
    r = await call(
        client,
        "delegate",
        task=prompt,
        workspace=str(target),
        provider=provider,
        fallback="none",
        verification=VERIFY,
        timeout=timeout,
        wait_seconds=20,
    )
    while r.get("state") not in {"completed", "failed", "cancelled", "completed_unverified"}:
        r = await call(client, "await", run_id=r["run_id"], wait_seconds=30)
    wall = round(time.monotonic() - start, 2)
    # On 2.1.0 a timed await can surface a provisional result during VM teardown.
    # A release before the durable record is written can cancel that result.
    done = trace.parent / "done" / f"{r['run_id']}.json"
    for _ in range(300):
        if done.is_file():
            break
        await asyncio.sleep(0.1)
    else:
        raise TimeoutError("No durable outcome, inspect the agent before release")
    await call(client, "cancel", agent_id=r["agent_id"])
    (row,) = [
        json.loads(line)
        for line in trace.open()
        if r["run_id"] in line and json.loads(line)["kind"] == "run"
    ]
    assert row["lane"] == provider and row["entry"] == "mcp" and r["fallback"] == "none"
    changed = git("diff", "--name-only", cwd=target).splitlines()
    scope = (
        changed == ["module.py"]
        and not code.is_symlink()
        and (target / "test_public.py").read_text() == public
        and not r.get("refused_files")
        and r.get("applied_files") == ["module.py"]
    )
    answer = code.read_text() if scope else ""
    (folder / "returned.py").write_text(answer)
    rec = dict(
        task=n,
        provider=provider,
        pin=PIN,
        prompt=digest(prompt),
        fixture=digest(stub),
        checks=digest(tests),
        cases=tests.count("    def test_"),
        wall=wall,
        returned=digest(answer),
        scope=scope,
        verified=r.get("verified", False),
        **{
            k: row[k]
            for k in (
                "driver",
                "run_id",
                "model",
                "state",
                "usage",
                "elapsed_seconds",
                "finish_reason",
                "verification_passed",
            )
        },
        usd=row["cost"]["provider_usd"],
    )
    out = folder / "result.json"
    out.write_text(json.dumps(rec, indent=2) + "\n")
    rec["independent"] = await asyncio.to_thread(replay, answer, tests) if scope else "no_patch"
    out.write_text(json.dumps(rec, indent=2) + "\n")
    print(n, rec["run_id"], rec["state"], rec["independent"], rec["usd"], flush=True)
    git("worktree", "remove", "--force", target)
    return rec


async def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--retry", action="store_true", help="Use a new worktree with public-check reminder"
    )
    cli.add_argument("launcher", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--deepseek", type=int, nargs="+", default=[])
    cli.add_argument("--gpubox", type=int, nargs="+", default=[])
    args = cli.parse_args()
    jobs = args.deepseek + args.gpubox
    if not jobs or len(jobs) != len(set(jobs)) or not set(jobs).issubset(TASKS):
        cli.error("Supply distinct valid task numbers")
    args.output = args.output.resolve()
    args.output.mkdir(exist_ok=True, mode=0o700)
    check_image()
    server = StdioServerParameters(command=str(args.launcher.resolve(strict=True)), cwd=ROOT)
    with open(os.devnull, "w") as sink:
        async with Client(stdio_client(server, errlog=sink), read_timeout_seconds=180) as client:
            view = await call(client, "list")
            assert view["served_status"] == {"served": PIN, "running": PIN, "stale": False}

            async def lane(name):
                for n in getattr(args, name):
                    key = f"retry-{n}" if args.retry else str(n)
                    await worker(
                        client,
                        args.output / key,
                        name,
                        n,
                        Path(view["trace"]).expanduser(),
                        args.retry,
                    )

            await asyncio.gather(lane("deepseek"), lane("gpubox"))


if __name__ == "__main__":
    asyncio.run(main())
