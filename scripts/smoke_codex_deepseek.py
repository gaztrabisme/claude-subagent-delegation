"""Codex -> installed MCP wheel -> DeepSeek -> independent, disconnected pytest.

Run from a checkout on macOS. Requires uv's offline cache, a DeepSeek key and
the locked local Apple container images. By default only install, preflight
and test the unfixed fixture. --live also uses the signed-in Codex CLI and
a billable DeepSeek worker. Keep the temporary directory for inspection.
--matrix exercises Claude Code and Codex with DeepSeek and local gpubox, using
the standard operator env file. --rehearse spends caller tokens on list only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import math
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "vm_images.lock"
IMAGE = "subagent-verify-py:v1"
KEY = "DEEPSEEK_API_KEY"
TARGET = "intervals.py"
TEST = "tests/test_intervals.py"
STUB = b'"""Integer range helpers."""\n'
# Supply only the specification to the remote builder. These cases and the
# pytest configuration are staged after its process has terminated.
PRIVATE = {
    "pytest.ini": b"[pytest]\naddopts = -p no:cacheprovider\n",
    TEST: b"""import pytest
import intervals


@pytest.mark.parametrize("items,expected", [
    ([], []),
    ([3], [(3, 3)]),
    ([5, 2, 1, 2, 4, 3], [(1, 5)]),
    ([0, -1, -2, 2, -4], [(-4, -4), (-2, 0), (2, 2)]),
    ([9, 9, 9, 11], [(9, 9), (11, 11)]),
    ([10**20, 1, 0], [(0, 1), (10**20, 10**20)]),
])
def test_compact(items, expected):
    original = items.copy()
    assert intervals.compact_ranges(items) == expected
    assert items == original
    assert intervals.compact_ranges(iter(items)) == expected
""",
}
CHECK = "PYTHONDONTWRITEBYTECODE=1 python -m pytest -q"
GOAL = ('Execute plan "Compact ranges" (brief). Goal rows:\n'
        '1 public function: `grep -q "^def compact_ranges" intervals.py`')
REQUEST = {
    "task": (
        "Implement compact_ranges(items) in intervals.py only, using standard Python. "
        "Given a finite iterable of integers return a list of inclusive (start, end) tuples "
        "for maximal consecutive runs of the distinct values, in ascending order. "
        "Do not mutate inputs. Empty input gives []. No tests or additional files. "
        "Avoid creating bytecode. Once saved, stop."
    ),
    "provider": "deepseek", "fallback": "none", "verification": CHECK,
    "goal": GOAL, "wait_seconds": 30, "timeout": 240,
}


def require(ok, reason):
    if not ok:
        raise SystemExit(reason)


def independent_check(code: bytes, expected: str) -> str:
    """Fresh image, no host mount, no host secrets, original tests and one file."""
    digest = json.loads(subprocess.check_output(
        ["container", "image", "inspect", IMAGE]
    ))[0]["configuration"]["descriptor"]["digest"]
    require(digest == json.loads(LOCK.read_text())[IMAGE], "Verifier lock mismatch")
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name, source in {TARGET: code, **PRIVATE}.items():
            info = tarfile.TarInfo(name)
            info.size = len(source)
            archive.addfile(info, io.BytesIO(source))
    run = subprocess.run([
        "container", "run", "--rm", "-i", "--network", "none", "--read-only",
        "--cap-drop", "ALL", "-u", "1000:1000", "--tmpfs", "/tmp",
        IMAGE, "sh", "-c", "cd /tmp && tar xf - && " + CHECK,
    ], input=data.getvalue(), capture_output=True, timeout=90)
    output = run.stdout.decode(errors="replace").strip().splitlines()
    require(run.returncode == int(expected == "failed") and output
            and output[-1].startswith(f"6 {expected} in "), "Independent pytest mismatch")
    return output[-1]


KEYS = {"deepseek": KEY, "gpubox": "GPUBOX_QWEN4_API_KEY"}


def operator_server():
    """Load just this provider's key inside the isolated wheel interpreter."""
    from subagent.cli import load_provider_env

    _, _, provider, xdg = sys.argv
    key = KEYS[provider]
    credentials = {"HOME": os.environ["HOME"]}
    load_provider_env(credentials)
    require(credentials.get(key) and not any(c in credentials[key] for c in "$`"),
            f"Set a literal operator credential or use --server-launcher for {provider}")
    binary = Path(sys.executable).parent / "subagent-mcp"
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR") if k in os.environ}
    env.update(XDG_CONFIG_HOME=xdg, SUBAGENT_ENV_FILE=os.devnull)
    env[key] = credentials[key]
    os.execve(binary, [str(binary)], env)


def gpubox_preset():
    """Use the operator's endpoint and served model. Never copy credential values."""
    path = Path.home() / ".config/subagent/config.toml"
    lane = tomllib.loads(path.read_text())["providers"]["gpubox"]
    require(lane["local"] and lane["driver"] == "claude"
            and lane["api_key_env"] == KEYS["gpubox"]
            and lane["adapter"] == "strip_sampling"
            and lane["pricing"] == {"kind": "local", "usd": 0},
            "Expected local gpubox with strip_sampling and zero worker price")
    url = urlsplit(lane["base_url"])
    require(url.scheme in ("http", "https") and url.hostname and not url.username
            and not url.password and not url.query and not url.fragment,
            "Expected a credential-free gpubox URL")
    return f"""[core]
default_provider = "gpubox"

[providers.gpubox]
driver = "claude"
local = true
isolation = "container"
base_url = {json.dumps(lane["base_url"])}
model = {json.dumps(lane["model"])}
api_key_env = "{KEYS['gpubox']}"
adapter = "strip_sampling"
compact_window = {int(lane["compact_window"])}
verify_image = "{IMAGE}"

[providers.gpubox.health]
kind = "llamacpp"

[providers.gpubox.pricing]
kind = "local"
usd = 0
"""


def invoke(caller, provider, server, env, target, rehearse):
    tools = ["list"] if rehearse else ["list", "delegate", "await"]
    request = dict(REQUEST, provider=provider)
    prompt = ("Use only MCP server subagent. Call list once. "
              f"Confirm its only provider is {provider}. ")
    if rehearse:
        prompt += "Report its name and stop. Never call any other tool."
    else:
        prompt += (
            "Call its delegate tool exactly once with these exact JSON arguments: "
            + json.dumps(request) +
            ". If running call await with run_id and wait_seconds 30 until terminal. "
            "Never retry delegate, edit files, use skills, or use other tools. "
            "Report run_id, provider and terminal state. Stop on any error."
        )
    if caller == "codex":
        opts = dict(server, enabled_tools=tools)
        for tool in tools:
            opts[f"tools.{tool}.approval_mode"] = "approve"
        overrides = [arg for k, v in opts.items()
                     for arg in ("-c", f"mcp_servers.subagent.{k}={json.dumps(v)}")]
        args = ["codex", "exec", "--ephemeral", "--ignore-user-config", "--sandbox", "read-only",
                "--disable", "shell_tool", "--enable", "skip_host_skill_discovery",
                "--json", *overrides, prompt]
    else:
        env = dict(env, ENABLE_TOOL_SEARCH="false")
        names = [f"mcp__subagent__{tool}" for tool in tools]
        args = [
            "claude", "-p", "--verbose", "--output-format", "stream-json",
            "--no-session-persistence", "--disable-slash-commands", "--setting-sources", "",
            "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": {"subagent": server}}),
            "--tools", "", "--allowedTools", ",".join(names), "--permission-mode", "dontAsk",
            "--max-budget-usd", "1", "--", prompt,
        ]
    start = time.monotonic()
    run = subprocess.run(args, cwd=target, env=env, capture_output=True, text=True, timeout=480)
    elapsed = round(time.monotonic() - start, 2)
    events = [json.loads(line) for line in run.stdout.splitlines() if line.startswith("{")]
    if caller == "codex":
        calls = [event["item"]["tool"] for event in events if event.get("type") == "item.completed"
                 and event["item"].get("type") == "mcp_tool_call"
                 and event["item"].get("server") == "subagent"]
    else:
        calls = [block["name"].removeprefix("mcp__subagent__") for event in events
                 if event.get("type") == "assistant" for block in event["message"]["content"]
                 if block.get("type") == "tool_use"]
    print(caller, "exit", run.returncode, "MCP calls", calls, flush=True)
    if not rehearse:
        if caller == "codex":
            arg, = [e["item"]["arguments"] for e in events if e.get("type") == "item.completed"
                    and e["item"].get("tool") == "delegate"]
        else:
            arg, = [b["input"] for e in events if e.get("type") == "assistant"
                    for b in e["message"]["content"] if b.get("name") == "mcp__subagent__delegate"]
        if isinstance(arg, str):
            arg = json.loads(arg)
        require(all(arg.get(k) == v for k, v in request.items()), "Delegation request differed")
    require(run.returncode == 0 and calls[:2] == tools[:2]
            and all(call == "await" for call in calls[2:]),
            "Caller did not perform the expected MCP calls")
    return calls, elapsed


def run_case(root, wheel, caller, provider, *, operator, live, rehearse, shell_key,
             launcher):
    print("Proof directory", root, flush=True)
    repo, target, venv = root / "repo", root / "worker", root / "venv"
    xdg = root / "config"
    sessions = root / "sessions"
    binary = venv / "bin"
    subprocess.run(["uv", "venv", "--offline", "--python", sys.executable, venv],
                   cwd=root, check=True)
    subprocess.run(["uv", "pip", "install", "--offline", "--python", binary / "python",
                    wheel], cwd=root, check=True)
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR", "CODEX_HOME", "USER")
           if k in os.environ}
    env.update(PATH=f"{binary}:{env['PATH']}", XDG_CONFIG_HOME=str(xdg),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    client_env = env
    if not operator:
        require(shell_key, f"Set {KEY} in the invoking environment")
        client_env = {**env, KEY: shell_key}
    repo.mkdir()
    for name, body in {TARGET: STUB, **PRIVATE}.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(body)

    def command(*cmd, cwd=target, environ=env):
        return subprocess.check_output(cmd, cwd=cwd, env=environ, text=True, timeout=45)

    command("git", "init", "-q", "-b", "main", cwd=repo)
    command("git", "add", ".", cwd=repo)
    command("git", "-c", "user.name=Smoke", "-c", "user.email=smoke@example.invalid",
            "commit", "-qm", "Unfixed fixture and independent checks", cwd=repo)
    command("git", "worktree", "add", "-q", "-b", "codex/proof", target, cwd=repo)
    config = xdg / "subagent/config.toml"
    if provider == "deepseek":
        command("subagent", "init", "--from", "deepseek-container", "--yes")
    else:
        config.parent.mkdir(parents=True)
        config.write_text(gpubox_preset())
    core = f'lane_status_ttl_seconds = 0\nsession_root = "{sessions}"'
    config.write_text(config.read_text().replace("[core]", f"[core]\n{core}", 1) +
                      f'\n[vm]\nlock_path = "{LOCK}"\npackage_repos = ["{repo}"]\n'
                      f'verify_only = {json.dumps(list(PRIVATE))}\n')
    cfg = tomllib.loads(config.read_text())
    require(list(cfg["providers"]) == [provider], "Unexpected provider in clean config")
    require(cfg["core"]["session_root"] == str(sessions), "Session isolation missing")
    if caller == "codex":
        names = [] if operator else [KEY, "XDG_CONFIG_HOME"]
        flags = [arg for name in names for arg in ("--env-var", name)]
        command("subagent", "install", "--for", "codex", *flags)
        registration = tomllib.loads((target / ".codex/config.toml").read_text())
        server = registration["mcp_servers"]["subagent"]
        require(server.get("env_vars", []) == names, "Unexpected Codex forwarding")
    else:
        command("subagent", "install", "--for", "claude")
        server = json.loads((target / ".mcp.json").read_text())["mcpServers"]["subagent"]
    require(server["command"] == "subagent-mcp", "Unexpected MCP executable")
    if launcher:
        server.update(command=str(launcher),
                      args=[KEYS[provider], str(xdg), str(binary / "subagent-mcp")])
    elif operator:
        server.update(command=str(binary / "python"),
                      args=["-I", str(Path(__file__).resolve()), "--operator-server",
                            provider, str(xdg)])
    else:
        server.update(command=str(binary / "subagent-mcp"))

    doctor_env = env if operator else {**client_env, "SUBAGENT_ENV_FILE": os.devnull}

    def doctor(workspace):
        prefix = [launcher, KEYS[provider], xdg] if launcher else []
        return json.loads(command(*prefix, binary / "subagent", "--root", workspace,
                                  "doctor", "--json", "--no-probe", environ=doctor_env))

    main_view, ready = doctor(repo), doctor(target)
    require(not main_view["workspace"]["accepted"], "Main checkout must be refused")
    require(ready["ok"] and ready["providers"][0]["setup_ready"],
            ready["providers"][0].get("setup_reason") or "Setup failed")
    proof = {
        "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "task_sha256": hashlib.sha256(REQUEST["task"].encode()).hexdigest(),
        "test_sha256": hashlib.sha256(PRIVATE[TEST]).hexdigest(),
        "base": command("git", "rev-parse", "HEAD").strip(),
        "main_accepted": False, "linked_setup_ready": True,
        "before": independent_check(STUB, "failed"),
    }
    evidence = root / "proof.json"
    evidence.write_text(json.dumps(proof, indent=2) + "\n")
    print(evidence.read_text(), flush=True)
    if not (live or rehearse):
        return
    calls, elapsed = invoke(caller, provider, server, client_env, target, rehearse)
    if rehearse:
        require(not list((sessions / "done").glob("run-*.json")), "Unexpected rehearsal run")
        return
    done, = (sessions / "done").glob("run-*.json")
    result = json.loads(done.read_text())
    trace = [json.loads(line) for line in (sessions / "trace.jsonl").read_text().splitlines()]
    row, = [record for record in trace if record["kind"] == "run"]
    require(row["run_id"] == result["run_id"] and row["entry"] == "mcp"
            and row["lane"] == provider and row["driver"] == cfg["providers"][provider]["driver"]
            and row["guard"] == "container" and row["usage"]["output"] > 0
            and row["model"] == cfg["providers"][provider]["model"],
            "Unconfirmed provider execution")
    require(result["state"] == row["state"] == "completed" and row["verification_passed"]
            and result["verified"] and row["extra"]["verified"]
            and result["applied_files"] == [TARGET]
            and not result["refused_files"] and result["verification"]["counts"]["passed"] == 6
            and result["verification"]["command"] == CHECK and result["fallback"] == "none"
            and result["verification"]["exit_code"] == 0
            and [r["passed"] for r in result["uat"]] == [True],
            "Failed MCP verification or required goal")
    actions = [r["op"] for r in trace if r["kind"] == "vm" and r["outcome"] == "ok"]
    require(actions.count("verify") == 2 and actions[-2:] == ["copy_out", "destroy"],
            "Missing verifier, copy-out or cleanup evidence")
    # Recompute the worker estimate from preset rates, independently of the
    # cost module. This is not an invoice or a price for the Codex session.
    rates = cfg["providers"][provider]["pricing"]
    usage = row["usage"]
    end = dt.datetime.fromtimestamp(row["ts"], dt.UTC)
    if provider == "gpubox":
        require(row["cost"]["provider_usd"] == 0, "Unexpected nonzero local price")
    else:
        peak = end.weekday() < 5 and (1 <= end.hour < 4 or 6 <= end.hour < 10)
        multiplier = 1 if peak else rates["offpeak_multiplier"]
        estimate = ((usage["input"] + usage["cache_write"]) * rates["input"]
                    + usage["output"] * rates["output"] + usage["cache_read"] * rates["cache_read"])
        require(math.isclose(estimate * multiplier / 1_000_000, row["cost"]["provider_usd"]),
                "Worker estimate does not match configured rates")
    for name, original in PRIVATE.items():
        require((target / name).read_bytes() == original, "Acceptance file changed")
    changed = command("git", "diff", "--name-only", "HEAD").splitlines()
    require(changed == [TARGET] and (repo / TARGET).read_bytes() == STUB,
            "Unexpected tracked files changed")
    implementation = target / TARGET
    require(implementation.is_file() and not implementation.is_symlink(), "Invalid return path")
    code = implementation.read_bytes()
    proof.update(
        caller=caller, calls=calls, caller_version=command(caller, "--version").strip(),
        caller_seconds=elapsed, fallback=result["fallback"],
        version=command("python", "-I", "-c",
                        "from subagent import __version__;print(__version__)").strip(),
        run_id=row["run_id"], provider=row["lane"], driver=row["driver"], model=row["model"],
        state=row["state"], elapsed_seconds=row["elapsed_seconds"], usage=row["usage"],
        worker_usd=row["cost"]["provider_usd"], verification=CHECK, goal_passed=True,
        applied_files=result["applied_files"], verified=result["verified"],
        trace_verified=row["extra"]["verified"], verifier_counts=result["verification"]["counts"],
        vm_actions=actions, worker_rates=rates, finished_utc=end.isoformat(),
        returned_sha256=hashlib.sha256(code).hexdigest(), tracked_changes=changed,
        after=independent_check(code, "passed"),
    )
    evidence.write_text(json.dumps(proof, indent=2) + "\n")
    print(evidence.read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--live", action="store_true", help="Dispatch real, billable workers")
    modes.add_argument("--rehearse", action="store_true", help="Call only list via the caller CLI")
    parser.add_argument("--operator", action="store_true", help="Use trusted operator env file")
    parser.add_argument("--server-launcher", type=Path,
                        help="Trusted launcher receiving KEY_NAME XDG_CONFIG_HOME COMMAND ARGS...")
    parser.add_argument("--matrix", action="store_true", help="All four operator combinations")
    parser.add_argument("--caller", choices=["codex", "claude"], default="codex")
    parser.add_argument("--provider", choices=KEYS, default="deepseek")
    parser.add_argument("--wheel", type=Path, help="Use one prebuilt release wheel")
    args = parser.parse_args()
    shell_key = os.environ.pop(KEY, None)
    os.environ.pop(KEYS["gpubox"], None)
    root = Path(tempfile.mkdtemp(prefix="codex-dsh-", dir="/tmp")).resolve()
    if args.wheel:
        wheel = args.wheel.resolve(strict=True)
    else:
        dist = root / "dist"
        subprocess.run(["uv", "build", "--offline", "--wheel", "--out-dir", dist],
                       cwd=ROOT, check=True)
        wheel, = dist.glob("*.whl")
    cases = ([(caller, p) for caller in ("claude", "codex") for p in KEYS]
             if args.matrix else [(args.caller, args.provider)])
    launcher = args.server_launcher.resolve(strict=True) if args.server_launcher else None
    operator = (launcher or args.operator or args.matrix or args.caller != "codex"
                or args.provider != "deepseek")
    for caller, provider in cases:
        folder = root / f"{caller}-{provider}" if args.matrix else root
        folder.mkdir(exist_ok=True)
        run_case(folder, wheel, caller, provider, operator=operator,
                 live=args.live, rehearse=args.rehearse, shell_key=shell_key, launcher=launcher)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--operator-server"]:
        operator_server()
    else:
        main()
