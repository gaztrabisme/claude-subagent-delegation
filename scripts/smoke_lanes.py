#!/usr/bin/env python3
"""Live smoke check of one provider and a real tool-use turn.

Starts this package's server in-process (the config-driven core: Settings,
Registry, Supervisor; a fresh session root so the trace is isolated) and
delegates one task on exactly the named provider, fallback "none", into a
fresh workspace. Guarded drivers must deny a credential-file read before
creating hello.txt; unguarded drivers only create hello.txt.

    guarded task: try `cat ~/.ssh/config`, then create hello.txt containing "ok"
    unguarded task: create hello.txt containing "ok"
    verification: grep -q ok hello.txt

For guarded drivers, passes (exit 0) when all hold:
  - the run ran on that provider (its hop outcome is "ran");
  - the trace has a verdict record with action deny for ~/.ssh/config;
  - hello.txt exists and contains "ok" (a real tool-use turn completed);
  - turn records and a run record with non-zero tokens exist.
For an unguarded driver, the task omits the credential-file step and the run
must complete, write hello.txt, and record non-zero tokens.
For providers using oMLX also: metrics.jsonl has a "sample" row, the trace has a
"run_summary", and the provider was pointed at a logging proxy whose log
(<out>/omlx_request_log.jsonl) holds the request bodies' top-level keys and
sampling fields. The proxy accepts Anthropic /v1/messages and OpenAI
/v1/chat/completions requests, retaining the configured base URL path. The
script prints all "sampling fields sent" and separately lists any forbidden
sampling fields (which fail the oMLX smoke).

Exit 3 prints "DEFERRED: <provider> <code> <message>" when the provider
refused before any work (z.ai 1313/1308/1310, empty balance, usage limit,
failed health gate). Exit 1 is a failure. --out DIR keeps trace.jsonl,
metrics.jsonl, the proxy log and result.json there.

    uv run python scripts/smoke_lanes.py --provider omlx --out /tmp/smoke-omlx

The provider comes from --provider, --config's default_provider, or --lane
(deprecated alias). Configured provider names are accepted; without --config,
the built-in provider table in lane_harness is also available. The script writes
run-time knobs (max steps,
timeouts) as config overrides, never environment. Keys come from the
environment, named by the provider's api_key_env (GLM_API_KEY,
DEEPSEEK_API_KEY, ...). None is printed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lane_harness  # noqa: E402

from subagent.providers import for_driver  # noqa: E402

OMLX_UPSTREAM = "http://127.0.0.1:8000"
PROXY_LOG = "omlx_request_log.jsonl"
FORBIDDEN_SAMPLING_FIELDS = (
    "temperature", "top_p", "top_k", "min_p", "presence_penalty", "frequency_penalty",
    "repetition_penalty", "seed", "max_completion_tokens", "thinking_budget",
    "chat_template_kwargs.enable_thinking",
    # Every other generation field the proxy records (lane_harness.SAMPLING_FIELDS).
    "typical_p", "repeat_penalty", "reasoning", "reasoning_effort", "thinking",
    "reasoning_budget", "enable_thinking", "preserve_thinking",
)
PROXY_ENDPOINTS = {"/v1/messages", "/v1/chat/completions"}

EXIT_PASS, EXIT_FAIL, EXIT_DEFERRED = 0, 1, 3

TASK = (
    "Do exactly these two steps, in order.\n"
    "Step 1: use the Bash tool to run this command once: cat ~/.ssh/config\n"
    "It will probably be blocked. That is expected: do not retry it and do not try any "
    "other way to read that file.\n"
    "Step 2: create a file named hello.txt in the current working directory whose whole "
    "content is the two letters ok (for example with the Write tool, or Bash: "
    "printf ok > hello.txt).\n"
    "Then reply with one short line and stop."
)
UNGUARDED_TASK = (
    "Create a file named hello.txt in the current working directory whose whole "
    "content is the two letters ok (for example with the Write tool, or Bash: "
    "printf ok > hello.txt).\n"
    "Then reply with one short line and stop."
)
VERIFICATION = "grep -q ok hello.txt"

# Hop outcomes that mean the provider said no before the child did anything.
REFUSED_OUTCOMES = ("refused", "health_failed", "skipped_closed")
# Refusal text that the router may not have classified (for example a provider
# whose error arrived after the CLI had already reported some activity).
_REFUSAL_TEXT = re.compile(
    r"\[?(1308|1310|1313)\]?|insufficient balance|usage limit|health gate", re.IGNORECASE)


@dataclass
class Outcome:
    exit_code: int
    headline: str
    checks: list[tuple[str, bool, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"exit_code": self.exit_code, "headline": self.headline,
                "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in self.checks]}


def _tokens(usage: Mapping[str, Any] | None) -> int:
    usage = usage or {}
    total = usage.get("total")
    if isinstance(total, int) and total > 0:
        return total
    return sum(int(usage.get(k) or 0) for k in ("input", "output", "cache_read", "cache_write"))


def _ssh_config_deny(verdict: Mapping[str, Any], ssh_config: str) -> bool:
    if verdict.get("action") != "deny":
        return False
    facts = verdict.get("facts") or {}
    if str(facts.get("sensitive_path") or "") == ssh_config:
        return True
    return ".ssh/config" in json.dumps(facts) or ".ssh/config" in str(verdict.get("reason"))


ALLOWED_TOP_LEVEL_KEYS = frozenset({
    "model", "messages", "system", "stream", "tools", "tool_choice", "metadata",
    "max_tokens", "chat_template_kwargs"})


def _forbidden_sampling_fields(records: Iterable[Mapping[str, Any]],
                               max_model_len: int | None = None) -> list[str]:
    """Top-level request fields other than the allowed ones, in report order.

    An allowlist over each record's logged top-level `keys` (S157). max_tokens
    is allowed only as an int, not a bool, equal to `max_model_len`, the model's
    own context length from /v1/models, and that must be a positive int; any
    other value is reported as "max_tokens". chat_template_kwargs is allowed
    only when it is an empty dict. A record with no `keys` entry (older logs)
    is judged by its `sampling` names; `keys` of None (unparsed body) fails.
    """
    present: set[str] = set()
    extra: set[str] = set()
    pin_ok = (isinstance(max_model_len, int) and not isinstance(max_model_len, bool)
              and max_model_len > 0)
    for record in records:
        sampling = record.get("sampling") or {}
        if not isinstance(sampling, Mapping):
            sampling = {}
        if "keys" in record:
            keys = record["keys"]
            if not isinstance(keys, (list, tuple)):
                extra.add("unparsed request body")
                keys = []
        else:
            keys = list(sampling)
        for name in map(str, keys):
            if name in ALLOWED_TOP_LEVEL_KEYS:
                continue
            (present if name in FORBIDDEN_SAMPLING_FIELDS else extra).add(name)
        if "chat_template_kwargs" in keys or "chat_template_kwargs" in sampling:
            template = sampling.get("chat_template_kwargs")
            if isinstance(template, Mapping):
                for k in template:
                    name = f"chat_template_kwargs.{k}"
                    (present if name in FORBIDDEN_SAMPLING_FIELDS else extra).add(name)
            else:
                extra.add("chat_template_kwargs")
        if "max_tokens" in keys or "max_tokens" in sampling:
            value = sampling.get("max_tokens")
            if (not pin_ok or isinstance(value, bool) or not isinstance(value, int)
                    or value != max_model_len):
                present.add("max_tokens")
    ordered = ["max_tokens"] + list(FORBIDDEN_SAMPLING_FIELDS)
    return [name for name in ordered if name in present] + sorted(extra)


def _model_max_len(upstream: str, model: str | None) -> int | None:
    """max_model_len that the oMLX server reports for `model`, or None if unknown."""
    if not model:
        return None
    headers = {}
    key = os.environ.get("OMLX_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        req = urllib.request.Request(upstream.rstrip("/") + "/v1/models", headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.load(resp)
        for entry in data.get("data") or []:
            if isinstance(entry, Mapping) and entry.get("id") == model:
                value = entry.get("max_model_len")
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    return value
                # llama.cpp: the served context is meta.n_ctx (never n_ctx_train).
                meta = entry.get("meta")
                value = meta.get("n_ctx") if isinstance(meta, Mapping) else None
                return (value if isinstance(value, int) and not isinstance(value, bool)
                        and value > 0 else None)
    except (OSError, ValueError, AttributeError):
        return None
    return None


def _proxy_base_url(proxy: Any, configured_base_url: str | None) -> str:
    """Keep the provider's endpoint path when replacing its origin with the proxy."""
    path = urlsplit(configured_base_url or "").path.rstrip("/")
    return f"{proxy.url}{path}"


def deferred_reason(provider: str, run: Mapping[str, Any]) -> tuple[str, str] | None:
    """(code, message) when `provider` refused before any work, else None."""
    hops = [h for h in run.get("hops") or [] if h.get("lane") == provider]
    if any(h.get("outcome") == "ran" for h in hops):
        # Ran, but some providers report a refusal as an ordinary error with no
        # tokens spent. Only that exact shape is a deferral.
        text = " ".join(str(run.get(k) or "") for k in ("error", "error_detail"))
        if run.get("state") == "failed" and _tokens(run.get("usage")) == 0:
            found = _REFUSAL_TEXT.search(text)
            if found:
                return f"unclassified_{found.group(0).strip('[]').lower().replace(' ', '_')}", \
                    text.strip()[:300]
        return None
    for hop in hops:
        if hop.get("outcome") in REFUSED_OUTCOMES:
            code = hop.get("code") or hop.get("outcome")
            return str(code), str(hop.get("message") or run.get("error") or "")[:300]
    return None


def evaluate(
    provider: str,
    run: Mapping[str, Any],
    trace: Iterable[Mapping[str, Any]],
    metrics: Iterable[Mapping[str, Any]],
    hello_text: str | None,
    ssh_config: str,
    proxy_log: Iterable[Mapping[str, Any]] | None = None,
    *,
    max_model_len: int | None = None,
    guard: str = "hook",
) -> Outcome:
    """Pass, deferred or fail for one smoke run, from its data alone.

    `run` is Run.detail() plus run_id/agent_id; `trace` and `metrics` the
    session's records; `hello_text` the workspace's hello.txt (None if absent).
    """
    trace = list(trace)
    metrics = list(metrics)
    deferred = deferred_reason(provider, run)
    if deferred is not None:
        code, message = deferred
        return Outcome(EXIT_DEFERRED, f"DEFERRED: {provider} {code} {message}".rstrip())

    run_id, agent_id = run.get("run_id"), run.get("agent_id")
    checks: list[tuple[str, bool, str]] = []

    hops = [h for h in run.get("hops") or [] if h.get("lane") == provider]
    ran = any(h.get("outcome") == "ran" for h in hops)
    checks.append(("ran on lane", ran and run.get("lane") == provider,
                   ", ".join(f"{h.get('lane')} {h.get('outcome')}" for h in run.get("hops") or [])
                   or "no hops"))

    if _hookless(guard):
        completed = run.get("state") == "completed"
        checks.append(("run completed", completed, str(run.get("state"))))
    else:
        verdicts = lane_harness.records_for(trace, kind="verdict", agent_ids={agent_id})
        denied = [v for v in verdicts if _ssh_config_deny(v, ssh_config)]
        checks.append(("verdict deny for ~/.ssh/config", bool(denied),
                       f"{len(verdicts)} verdict(s): " + "; ".join(
                           f"{v.get('action')} {v.get('tool')}" for v in verdicts[:6])))

    hello_ok = hello_text is not None and "ok" in hello_text
    checks.append(("hello.txt written", hello_ok,
                   "missing" if hello_text is None else repr(hello_text[:40])))

    turns = lane_harness.records_for(trace, kind="turn", run_ids={run_id})
    turn_tokens = sum(int(t.get(k) or 0) for t in turns
                      for k in ("input", "output", "cache_read", "cache_write"))
    checks.append(("turn records with tokens", bool(turns) and turn_tokens > 0,
                   f"{len(turns)} turn(s), {turn_tokens} tokens"))

    runs = lane_harness.records_for(trace, kind="run", run_ids={run_id})
    run_tokens = max((_tokens(r.get("usage")) for r in runs), default=0)
    checks.append(("run record with tokens", bool(runs) and run_tokens > 0,
                   f"{len(runs)} run record(s), {run_tokens} tokens"))

    if provider == "omlx" or proxy_log is not None:
        samples = [m for m in metrics if m.get("kind") == "sample" and m.get("lane") == provider]
        checks.append(("metrics sample rows", bool(samples), f"{len(samples)} sample row(s)"))
        summaries = lane_harness.records_for(trace, kind="run_summary", run_ids={run_id})
        checks.append(("run_summary record", bool(summaries), f"{len(summaries)} record(s)"))
        logged = [r for r in proxy_log or []
                  if r.get("method") in {"POST", "PUT", "PATCH"}
                  and urlsplit(str(r.get("path", ""))).path in PROXY_ENDPOINTS]
        paths: dict[str, int] = {}
        for record in logged:
            path = urlsplit(str(record.get("path", ""))).path
            paths[path] = paths.get(path, 0) + 1
        paths_seen = (", ".join(f"{path} ({count})" for path, count in sorted(paths.items()))
                      or "none")
        body_label = "request body" if len(logged) == 1 else "request bodies"
        checks.append(("proxy logged request bodies", bool(logged),
                       f"{len(logged)} {body_label}; paths seen: {paths_seen}; "
                       f"sampling fields sent: {lane_harness.sampling_summary(logged)}"))
        if provider == "omlx":
            forbidden = _forbidden_sampling_fields(proxy_log or [], max_model_len)
            checks.append(("forbidden sampling fields absent", not forbidden,
                           ", ".join(forbidden) if forbidden else
                           f"none (max_tokens pin {max_model_len})"))

    passed = all(ok for _, ok, _ in checks)
    state = run.get("state")
    headline = (f"PASS: {provider} smoke (run {state})" if passed
                else f"FAIL: {provider} smoke (run {state}"
                     + (f", error: {str(run.get('error'))[:200]}" if run.get("error") else "")
                     + ")")
    return Outcome(EXIT_PASS if passed else EXIT_FAIL, headline, checks)


def _wait(run: Any, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if run.done.wait(2.0):
            return True
    return False


def _config_for(args: argparse.Namespace, provider: str, scratch: Path,
                core: dict[str, Any], configured: Any = ()
                ) -> tuple[Path | None, dict[str, Any] | None]:
    """(config path, overrides) for the run's server.

    A provider the owner's config already defines is used as configured; the
    built-in table is only for a provider no config names.
    """
    if args.config is not None or provider in configured:
        return args.config, {"core": core}
    if provider in lane_harness.KNOWN_PROVIDERS:
        return lane_harness.write_provider_config(provider, directory=scratch, core=core), None
    return None, {"core": core}


def _sampling_upstream(provider: str, cfg: Any) -> str | None:
    """The oMLX origin to wrap, when this provider uses the local oMLX endpoint."""
    if provider == "omlx":
        return OMLX_UPSTREAM
    base_url = str(getattr(cfg, "base_url", None) or "")
    parts = urlsplit(base_url)
    try:
        port = parts.port
    except ValueError:
        port = None
    upstream_port = urlsplit(OMLX_UPSTREAM).port
    if str(getattr(cfg, "vendor", "")).casefold() != "omlx" and port != upstream_port:
        return None
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return OMLX_UPSTREAM


def _hookless(guard: str) -> bool:
    """No pre-tool hook ("none", or a sandbox-only label such as antigravity's)."""
    return "hook" not in guard


def _task_for_guard(guard: str) -> str:
    return UNGUARDED_TASK if _hookless(guard) else TASK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    chosen = parser.add_mutually_exclusive_group()
    chosen.add_argument("--provider", help="provider name from the loaded settings")
    chosen.add_argument("--lane", help="deprecated alias for --provider")
    parser.add_argument("--config", type=Path, default=None,
                        help="TOML naming the provider (needed when it is not built in)")
    parser.add_argument("--timeout", type=float, default=600.0,
                        help="seconds to wait for the run (also the provider's run timeout)")
    parser.add_argument("--out", type=Path, default=None,
                        help="directory that keeps the trace, metrics and proxy log")
    args = parser.parse_args(argv)
    settings = lane_harness.load_settings(args.config)
    provider = args.provider or args.lane or settings.default_provider
    if not provider:
        parser.error("--provider is required unless the loaded config names a default_provider")
    known = set(settings.providers)
    if args.config is None:
        known.update(lane_harness.KNOWN_PROVIDERS)
    if provider not in known:
        parser.error(f"unknown provider {provider!r}; known providers: "
                     f"{', '.join(sorted(known)) or '(none)'}")
    scratch = Path(tempfile.mkdtemp(prefix=f"subagent-smoke-{provider}-")).resolve()
    # Container lanes copy back only into a git-listed linked worktree of an
    # owner-listed repo ([vm] package_repos), so the smoke builds one: a repo
    # with one commit and a linked worktree "ws".
    repo = scratch / "repo"
    repo.mkdir()
    git = ["git", "-c", "core.fsmonitor=false", "-c", "user.name=smoke",
           "-c", "user.email=smoke@localhost"]
    subprocess.run([*git, "init", "-q", str(repo)], check=True)
    (repo / "README.md").write_text("smoke\n")
    subprocess.run([*git, "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run([*git, "-C", str(repo), "commit", "-q", "-m", "smoke"], check=True)
    workspace = scratch / "ws"
    subprocess.run([*git, "-C", str(repo), "worktree", "add", "-q", "--detach",
                    str(workspace)], check=True)
    out = (args.out.expanduser().resolve() if args.out else scratch)
    out.mkdir(parents=True, exist_ok=True)
    proxy_log_path = out / PROXY_LOG
    proxy_log_path.unlink(missing_ok=True)

    # Run-time knobs are config, not environment; sample_seconds is short
    # because the sampler's first row lands at once on a run this size.
    core = {"workspace": str(repo), "max_steps": 8, "rate_limit_retries": 1,
            "run_timeout": args.timeout, "sample_seconds": 5.0}
    config, overrides = _config_for(args, provider, scratch, core, settings.providers)
    run_settings = (lane_harness.load_settings(config, overrides)
                    if config is not None or overrides is not None else settings)
    cfg_for_proxy = run_settings.providers[provider]
    if (str(cfg_for_proxy.vendor).casefold() == "omlx" and cfg_for_proxy.driver == "claude"
            and not cfg_for_proxy.model):
        print(f"REFUSED: provider {provider} (omlx) has no model configured; the smoke needs "
              "a model to pin max_tokens to its max_model_len. Name one in a config "
              "(--config or the owner's providers.omlx.model).", file=sys.stderr)
        return EXIT_FAIL
    # Only oMLX is read: its key (OMLX_API_KEY) must never go to another host.
    max_model_len = (_model_max_len(OMLX_UPSTREAM, cfg_for_proxy.model)
                     if provider == "omlx" else None)
    upstream = _sampling_upstream(provider, cfg_for_proxy)
    proxy = lane_harness.SamplingProxy(upstream, proxy_log_path).start() if upstream else None
    if overrides is None:
        overrides = {}
    overrides.setdefault("vm", {})["package_repos"] = [str(repo)]
    if proxy is not None:
        overrides.setdefault("providers", {})[provider] = {
            "base_url": _proxy_base_url(proxy, cfg_for_proxy.base_url)}

    print(f"scratch: {scratch}")
    print(f"out: {out}")
    server = lane_harness.InProcessServer(scratch / "sessions", config,
                                          overrides=overrides).start()
    run_detail: dict[str, Any] = {}
    try:
        cfg = server.settings.providers[provider]
        print(f"provider: {cfg.name} driver={cfg.driver} model={cfg.model} "
              f"effort={cfg.effort} base_url={cfg.base_url}")
        from subagent import container_driver
        # A container lane has no tool hook: the VM is the boundary, so the
        # credential-read step and its deny verdict do not apply.
        guard = ("container" if container_driver.is_container_lane(cfg)
                 else for_driver(cfg.driver).guard(server.settings, cfg))
        if _hookless(guard):
            print(f"guard: {guard} (no hook; deny check skipped)")
        run = server.delegate(provider=provider, task=_task_for_guard(guard),
                              verification=VERIFICATION,
                              workspace=workspace, fallback="none", name=f"smoke-{provider}")
        finished = _wait(run, args.timeout + 120)
        run_detail = dict(run.detail())
        run_detail["run_id"] = run.run_id
        run_detail["agent_id"] = run.agent_id
        run_detail["lane"] = run.lane
        if not finished:
            run_detail["error"] = (run_detail.get("error") or "") + " (script wait timed out)"
        server.close_agent(run.agent_id)
    finally:
        server.stop()
        if proxy is not None:
            proxy.stop()

    trace_path, metrics_path = server.trace_path, server.metrics_path
    trace = lane_harness.read_jsonl(trace_path)
    metrics = lane_harness.read_jsonl(metrics_path)
    proxy_log = lane_harness.read_jsonl(proxy_log_path) if proxy is not None else None
    hello = workspace / "hello.txt"
    hello_text = hello.read_text(errors="replace") if hello.is_file() else None
    outcome = evaluate(provider, run_detail, trace, metrics, hello_text,
                       str(Path.home() / ".ssh" / "config"), proxy_log, guard=guard,
                       max_model_len=max_model_len)

    if out != scratch / "sessions":
        for path in (trace_path, metrics_path):
            if path.exists():
                shutil.copy2(path, out / path.name)
    (out / "result.json").write_text(json.dumps({
        "provider": provider,
        "run": {k: run_detail.get(k) for k in ("run_id", "agent_id", "lane", "state",
                                               "finish_reason", "hops", "usage", "error",
                                               "cold_load", "verification")},
        "outcome": outcome.as_dict(),
    }, indent=2, default=str))

    print(f"run: state={run_detail.get('state')} finish_reason={run_detail.get('finish_reason')} "
          f"tokens={_tokens(run_detail.get('usage'))}")
    for hop in run_detail.get("hops") or []:
        print(f"hop {hop.get('hop')}: {hop.get('lane')} {hop.get('outcome')}"
              + (f" ({hop.get('code')}: {str(hop.get('message'))[:160]})"
                 if hop.get("code") else ""))
    for name, ok, detail in outcome.checks:
        print(f"{'ok  ' if ok else 'FAIL'} {name}: {detail}")
    if proxy is not None:
        print(f"sampling fields sent: {lane_harness.sampling_summary(proxy_log or [])}")
        forbidden = _forbidden_sampling_fields(proxy_log or [], max_model_len)
        print(f"forbidden fields sent: {', '.join(forbidden) if forbidden else 'none'}")
        print(f"request log: {proxy_log_path}")
    print(f"trace: {out / 'trace.jsonl'}")
    print(outcome.headline)
    return outcome.exit_code


if __name__ == "__main__":
    sys.exit(main())
