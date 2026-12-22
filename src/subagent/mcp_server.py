"""MCP server exposing coding subagents on the configured providers."""

from __future__ import annotations

import sys
import threading
import time
from contextlib import asynccontextmanager, suppress
from functools import partial, wraps
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from . import __version__, config
from .config import ConfigError, configure_logging, log
from .goal import GoalError, parse_goal
from .goal_runtime import goal_error_messages
from .guard.supervisor import Supervisor
from .lane_features import features
from .lane_status import probe_stale_lanes
from .promote import served, served_status
from .roles import (
    LanePick,
    ProfileError,
    RouteError,
    check_explicit,
    lane_family,
    lane_profile,
    lane_roles,
    prefix_brief,
    profile_block,
    role_coverage,
    role_order,
)
from .router import FALLBACK_MODES
from .runs import TERMINAL_STATES, Agent, Registry, RegistryError, Run, done_file_path
from .secrets import redact_secrets

SERVER_INSTRUCTIONS = """\
Delegate self-contained engineering work to a subagent running in its own
process, on one of the backends this server is configured with ("providers";
`list` names them). delegate takes `provider` to pick one. The child reads and
edits files and runs shell commands in the workspace you name, so give it a
task with a clear definition of done.

Typical loop: delegate -> await -> (continue to iterate) ->
cancel when finished. Runs are asynchronous; await polls.

A run lives inside this server, not as a process on the machine, so nothing
notifies the caller when it ends. Every delegate, continue and await response
carries `done_file`: when the run reaches a final state the server writes its
result there. Where the client supports background shell jobs, start
`subagent wait-run <run_id>` (or a shell wait on `done_file`) in the background
right after delegate: it exits 0 when the run completed, 1 for any other final
state and 124 on --timeout, and the client notifies you when it exits. Otherwise
call await with a short wait_seconds and poll; never block a whole turn on one
long await.

Give `verification` a command the server can run independently after the worker
finishes. Check `verified` in the final result before accepting a change.
`completed` by itself can mean a turn with no check (`true`). Inspect
`verification` for the primary check, `uat` for goal rows and `applied_files`
for files copied back. A failed or pending required check prevents acceptance.

Container workers require a registered linked git worktree. Their executable
checks run in a separate offline container. Use command goal rows on these
lanes because prose rows stay pending. Check list for capabilities. Container
sessions cannot resume. Start a new delegation with context. After reconnecting,
await can recover evidence for a run ID without restarting a worker.

Autoresearch is a separate MCP server that drives experiment loops and uses this
server only as a dispatcher through InProcessServer with deny_read set to its
session folder; children never call autoresearch.
"""


def _provider_instructions(settings) -> str:
    """The configured providers, named with their driver and local flag."""
    lines = ["Configured providers (`delegate` picks one by `provider`):"]
    for cfg in settings.providers.values():
        local = ", local" if cfg.local else ""
        lines.append(f"- {cfg.name} (driver {cfg.driver}{local})")
    if not settings.providers:
        lines.append("- (none configured)")
    return "\n".join(lines)


def _instructions() -> str:
    parts = [SERVER_INSTRUCTIONS, _provider_instructions(settings)]
    extra = (settings.instructions or "").strip()
    if extra:
        parts.append(extra)
    return "\n\n".join(parts) + "\n"


settings = config.load(Path.cwd())
registry = Registry.from_settings(settings)
supervisor = Supervisor(settings, registry, trace=registry.trace)


@asynccontextmanager
async def _lifespan(_app):
    """Run the approval socket for as long as the server is up."""
    probe_stop = threading.Event()
    probe_thread = None
    if settings.lane_status_ttl_seconds > 0:
        probe_thread = threading.Thread(
            target=_lane_probe_loop,
            args=(probe_stop,),
            name="sam-lane-probe",
            daemon=True,
        )
        probe_thread.start()
    try:
        async with anyio.create_task_group() as tg:
            try:
                await tg.start(supervisor.serve)
                yield {}
            finally:
                tg.cancel_scope.cancel()
                supervisor.cleanup()
    finally:
        probe_stop.set()
        if probe_thread is not None:
            probe_thread.join(timeout=8.0)


def _lane_probe_loop(stop: threading.Event) -> None:
    """Refresh stale statuses off the MCP request path."""
    interval = settings.lane_status_ttl_seconds
    while not stop.wait(interval):
        try:
            from .cli import _prompt_turn

            live_by_lane: dict[str, int] = {}
            for agent in registry.agents():
                if not agent.closed:
                    live_by_lane[agent.cfg.name] = live_by_lane.get(agent.cfg.name, 0) + 1
            probe_stale_lanes(
                settings, registry.lane_status, _prompt_turn,
                live_by_lane=live_by_lane, stop=stop, trace=registry.trace,
            )
        except Exception:  # noqa: BLE001 - an observation must not stop the server
            log.warning("background lane probe failed", exc_info=True)


app = MCPServer(
    "subagent",
    version=__version__,
    instructions=_instructions(),
    lifespan=_lifespan,
)

# How often a wait reports progress back to the client while it blocks.
PROGRESS_INTERVAL = 3.0

LANE_DEPRECATED = "`lane` is deprecated; use `provider`"


def _registry_errors_as_tool_errors(fn):
    """Re-raise `RegistryError` from a tool body as `ToolError`.

    The MCP framework turns any other exception into the bare
    "Error executing tool <name>", which hides the reason from the caller.
    Applied under `@app.tool` on every tool that can raise `RegistryError`.
    """
    @wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except RegistryError as exc:
            raise ToolError(str(exc)) from None

    return wrapper


def _bind_supervisor(ctx: Context | None) -> None:
    """Bind the caller's MCP session for escalations when there is one.

    `app.call_tool` invoked in-process has no request context, and `ctx.session`
    raises there. Binding is decoration, not a requirement, so skip it rather
    than failing the tool call before it reaches the real work.
    """
    if ctx is None:
        return
    try:
        session = ctx.session
    except ValueError:
        # mcp 2.x `Context.request_context` raises ValueError ("Context is not
        # available outside of a request") when the tool runs without one.
        return
    supervisor.bind(session)


def _parent_context(ctx: Context | None) -> dict[str, Any] | None:
    """The caller's request `_meta` (Claude Code sends its tool-use id there),
    scalars only, for the trace's run record. None when the caller sent none."""
    if ctx is None:
        return None
    try:
        meta = ctx.request_context.meta
        if meta is None:
            return None
        if hasattr(meta, "model_dump"):
            data = meta.model_dump(exclude_none=True, by_alias=True)
        elif isinstance(meta, dict):
            data = dict(meta)
        else:
            return None
    except Exception:  # noqa: BLE001 - context is a nicety, never a failure
        return None
    out = {
        str(k): (v[:200] if isinstance(v, str) else v)
        for k, v in data.items()
        if k != "progressToken" and isinstance(v, (str, int, float, bool))
    }
    return out or None


def _goal_guard_hooks(agent):
    """Create per-run hooks that lock and verify this agent's goal file."""
    goal = getattr(agent, "goal", None)
    if goal is None or not goal.path:
        return None, None

    from .loop.testguard import TestGuard

    active = {}

    def lock_goal():
        guard = TestGuard(agent.workspace, (), protected_paths=(goal.path,))
        guard.lock()
        active["guard"] = guard
        agent.guard_context["protected"] = list(guard.protected)
        # A goal agent has no report file to write: drop the delegate default grant.
        agent.guard_context["state_allow"] = []

    def release_goal():
        guard = active.pop("guard", None)
        if guard is None:
            return {"violations": [], "changed_files": []}
        violations, changed = guard.release()
        return {"violations": violations, "changed_files": changed}

    return lock_goal, release_goal


async def _wait_for(run: Run, seconds: float, ctx: Context | None = None) -> None:
    """Block for up to `seconds`, reporting progress while we wait.

    run.await_ready.wait is a blocking call, so it crosses to a thread.
    Chunking it is what makes progress reporting possible at all.
    """
    if seconds <= 0:
        return
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        finished = await anyio.to_thread.run_sync(
            run.await_ready.wait, min(PROGRESS_INTERVAL, remaining)
        )
        if finished:
            return
        if ctx is not None:
            await _report(ctx, run, seconds, seconds - (deadline - time.monotonic()))


async def _report(ctx: Context, run: Run, total: float, elapsed: float) -> None:
    message = run.transcript[-1] if run.transcript else run.phase
    try:
        await ctx.report_progress(round(elapsed, 1), total=total, message=f"{run.phase}: {message}")
    except Exception:  # noqa: BLE001 - the client may not have asked for progress
        log.debug("progress report failed for %s", run.run_id, exc_info=True)


def _result(run: Run) -> dict[str, Any]:
    out = run.live_view(detail=True)
    out["done_file"] = str(done_file_path(settings.session_root, run.run_id))
    agent = registry.find_agent(run.agent_id)
    out["resumable"] = bool(
        agent and not agent.closed and agent.session_id and "resume" in features(agent.cfg)
    )
    if out["state"] not in TERMINAL_STATES and run.needs_human:
        out["hint"] = "Waiting for a human. Follow human_action outside MCP, then call await again."
    elif out["state"] not in TERMINAL_STATES:
        out["hint"] = (
            f"Still working. Call await(run_id='{run.run_id}') to keep waiting, "
            f"or transcript(run_id='{run.run_id}') to see what it is doing."
        )
    elif out["state"] == "completed" and out.get("verified") is True:
        out["hint"] = (
            "Done and verified. Inspect the check results and returned changes, "
            "then cancel to release the runtime."
        )
    elif out["state"] == "completed":
        out["hint"] = (
            "Turn completed without verified acceptance. Run an independent check "
            "before accepting the changes."
        )
    elif out["state"] == "completed_unverified":
        retry = (f"Continue agent {run.agent_id} with feedback." if out["resumable"]
                 else "Start a new delegation with context if needed.")
        out["hint"] = f"Check failed or pending. Inspect verification and uat. {retry}"
    return out


@app.tool(name="delegate")
@_registry_errors_as_tool_errors
async def delegate(
    task: str,
    verification: str,
    workspace: str | None = None,
    instructions: str | None = None,
    model: str | None = None,
    name: str | None = None,
    wait_seconds: float = 0,
    provider: str | None = None,
    lane: str | None = None,
    role: str | None = None,
    exclude_family: str | None = None,
    fallback: str | None = None,
    goal: str | None = None,
    timeout: float | None = None,
    max_steps: int | None = None,
    override_envelope: str | None = None,
    require: list[str] | None = None,
    prefer: str = "configured",
    ctx: Context = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """Start a new subagent on a task.

    Returns immediately with an agent_id and run_id unless wait_seconds is set.
    Each call creates a fresh agent with its own runtime process and session;
    use continue to give more work to an agent that already exists.

    Args:
        task: What to do, with a clear definition of done. The child cannot ask
            you clarifying questions, so state the acceptance criteria.
        verification: The shell command that proves the task is done, run by
            this server in the workspace after the child finishes — e.g.
            "python -m pytest -q". Require verified=true before accepting a change.
            Pass "true" only for a turn that needs no check. It cannot establish
            verification by itself. Leading NAME=value
            assignments are allowed when safe (e.g. "PYTHONPATH=src pytest -q");
            command substitution "$(...)" or backticks is not allowed, so put
            such a check in a script file in the workspace and run that.
        workspace: Directory the child reads and writes. Relative paths resolve
            against the server's configured workspace. Defaults to that workspace.
        instructions: Optional standing guidance prepended to the task, e.g.
            coding conventions or files to leave alone.
        model: Model id on the chosen provider. Defaults to its model.
        name: Human label for this agent, shown in list.
        wait_seconds: Block up to this long for the run to finish. 0 returns at once.
        provider: Backend to run on, by its configured name (`list` reports
            them). Defaults to the server's default provider.
        lane: Deprecated alias for `provider`.
        role: Lane role (for example "builder" or "reviewer"). With no provider,
            picks an open, contained lane that declares the role and prefixes the
            brief with that lane's profile block. Role routing never falls back.
        exclude_family: Family no candidate lane may belong to.
        require: Capabilities from list, e.g. ["offline_verify", "max_steps"].
            With no provider, consider open contained lanes in configured order.
        prefer: "configured" or "cost". Cost orders eligible lanes by configured
            rates, breaking ties in configured order. Cannot override a named provider.
        fallback: Which other providers may take the work if this one refuses
            before doing any work (quota spent, balance empty, usage limit,
            local server down): "full" tries the configured fallback chain,
            "local" only the local providers in it, "none" no other provider.
            A failure after work started is never moved. The result's `lane`
            names the provider that ran and `hops` lists every one tried.
            continue always stays on that provider.
        goal: Optional inline goal block or workspace-relative GOAL.md path.
            All rows must pass. Container lanes run commands offline and leave
            prose pending. Host lanes can use a configured reviewer for prose.
        timeout: Optional cap on this run in seconds. Clamped to the provider's
            own run_timeout; a value of zero or less is refused. The result's
            `caps` reports the request and the effective limit.
        max_steps: Optional positive turn cap, supported by the claude driver
            via --max-turns. Other drivers reject this option. Use timeout instead.
        override_envelope: Optional non-empty reason to let a run proceed on a
            lane whose usage envelope would refuse it. The override and the
            decision are recorded in the trace; the worker never sees it.
    """
    wanted = provider or lane
    deprecated = provider is None and lane is not None

    def rejected(error: str, *, lane_name: str | None = None,
                 provider_name: str | None = None,
                 provider_hints: bool = False) -> dict[str, Any]:
        label = wanted or settings.default_provider
        result = {
            "state": "rejected",
            "error": error,
            "role": role,
            "exclude_family": exclude_family,
            "lane": lane_name if lane_name is not None else label,
            "provider": provider_name if provider_name is not None else label,
            "fallback": fallback or "full",
        }
        if provider_hints:
            result["known_providers"] = list(settings.providers)
            result["fallback_modes"] = list(FALLBACK_MODES)
        if deprecated:
            result["warning"] = LANE_DEPRECATED
        return result

    if override_envelope is not None and not override_envelope.strip():
        return rejected("override_envelope requires a non-empty reason")
    # A role or an excluded family pins the run to the lane checked here: the
    # fallback chain could otherwise move it to another role or the excluded family.
    if prefer not in ("configured", "cost"):
        return rejected("prefer must be 'configured' or 'cost'")
    if wanted and prefer == "cost":
        return rejected("prefer='cost' cannot be combined with a named provider")
    policy = bool(require) or prefer == "cost"
    required = list(require or [])
    if max_steps is not None and "max_steps" not in required:
        required.append("max_steps")
    pinned = role is not None or exclude_family is not None or policy
    effective_fallback = "none" if pinned else fallback
    if pinned and fallback not in (None, "none"):
        return rejected(
            f"fallback {fallback!r} cannot be combined with role, exclude_family or policy; "
            "a pinned lane never falls back"
        )
    if exclude_family is not None and not wanted and role is None and not policy:
        return rejected("exclude_family requires a role or a provider")
    explicit_pick = None
    if (role is not None or policy) and wanted is None:
        try:
            options = {"require": required, "prefer": prefer}
            if policy:
                options["workspace"] = settings.resolve_workspace(workspace)
            explicit_pick = await anyio.to_thread.run_sync(
                partial(registry.pick_lane, role, exclude_family, **options)
            )
        except (RegistryError, RouteError, OSError) as exc:
            return rejected(str(exc))
    elif wanted is not None and (role is not None or exclude_family is not None):
        cfg = settings.providers.get(wanted)
        if cfg is not None:
            refusal = check_explicit(cfg, role, exclude_family)
            if refusal is not None:
                return rejected(refusal)
    wanted_name = explicit_pick.provider if explicit_pick is not None else wanted
    try:
        chosen = registry.select_provider(wanted_name, effective_fallback)
    except RegistryError as exc:
        # Refused before anything is spawned.
        return rejected(
            str(exc), provider_hints=True,
            lane_name=wanted_name, provider_name=wanted_name,
        )
    lane_pick = None
    if require:
        missing = sorted(set(require) - set(features(chosen)))
        if missing:
            return rejected(f"provider {chosen.name!r} lacks: " + ", ".join(missing))
    if role is not None or explicit_pick is not None:
        if explicit_pick is not None:
            lane_pick = explicit_pick.as_dict()
        else:
            lane_pick = LanePick(
                role=role,
                provider=chosen.name,
                family=lane_family(chosen),
                exclude_family=exclude_family,
                reason=f"explicit provider {chosen.name} declares role {role!r}",
                skipped=[],
                order=role_order(settings, role),
            ).as_dict()
        if policy:
            lane_pick.update(require=required, prefer=prefer)
    profile_path = lane_profile(chosen)
    profile_text = None
    if profile_path is not None:
        try:
            profile_text = profile_block(profile_path)
        except ProfileError as exc:
            return rejected(str(exc), lane_name=chosen.name, provider_name=chosen.name)
    _bind_supervisor(ctx)
    # Refuse a bad cap before an agent is created: releasing an idle agent for
    # a request that can never run would cancel the slot for nothing.
    Agent.validate_caps(timeout, max_steps, driver=chosen.driver)
    try:
        resolved = settings.resolve_workspace(workspace)
    except OSError as exc:
        raise RegistryError(f"cannot resolve workspace {workspace!r}: {exc}") from exc
    if not resolved.is_dir():
        raise RegistryError(f"workspace is not an existing directory: {resolved}")
    parsed_goal = None
    if goal is not None:
        try:
            parsed_goal = parse_goal(goal, resolved)
        except GoalError as exc:
            raise RegistryError("\n".join(goal_error_messages(exc))) from None
    if not (verification or "").strip():
        raise RegistryError(
            "verification is required: give the command that proves the task is done, "
            'or "true" if there is genuinely nothing to check.'
        )

    from .guard.classify import ALLOW, classify_verification, provider_guard_context

    verdict = classify_verification(
        verification, resolved, context=provider_guard_context(settings)
    )
    if verdict.action != ALLOW:
        raise RegistryError(
            f"verification refused ({verdict.action}): {verdict.reason}. "
            "No run was started. Use a command inside the workspace, e.g. `test -s FILE`."
        )

    goal_review = None
    if parsed_goal is not None and any(row.kind == "prose" for row in parsed_goal.rows):
        from .loop.loop import goal_reviewer

        goal_review = goal_reviewer(
            resolved, SimpleNamespace(settings=settings, registry=registry)
        )

    agent = None

    def submit():
        nonlocal agent
        agent = registry.create_agent(
            name=name, workspace=resolved, model=model, provider=chosen.name,
            fallback=effective_fallback, goal=parsed_goal, goal_reviewer=goal_review,
            task=task, instructions=instructions,
            provider_explicit=wanted is not None,
            override_envelope=override_envelope, lane_pick=lane_pick,
        )
        if parsed_goal is None:
            agent.grant_report_files()
        pre_run = pre_verify = None
        try:
            pre_run, pre_verify = _goal_guard_hooks(agent)
            start_error = agent.wait_ready(60.0)
            if start_error is not None:
                raise RegistryError(f"Claude Code runtime failed to start: {start_error}")
            prompt = f"{instructions.strip()}\n\n---\n\n{task}" if instructions else task
            if profile_text is not None:
                prompt = prefix_brief(chosen.name, profile_text, prompt)
            return agent.delegate(prompt, verification, parent=_parent_context(ctx),
                                  pre_run=pre_run, pre_verify=pre_verify,
                                  timeout=timeout, max_steps=max_steps)
        except Exception:
            if pre_verify is not None:
                pre_verify()
            # The new agent owns a slot; a failed submit must not leak it.
            # Keep the submit error even if the close itself fails.
            with suppress(Exception):
                agent.close("delegate failed before the run was accepted")
            raise

    run = await anyio.to_thread.run_sync(submit)
    await _wait_for(run, wait_seconds, ctx)
    out = _result(run)
    out["workspace"] = str(resolved)
    out["model"] = agent.model if agent is not None else (model or chosen.model)
    out["lane"] = run.lane or chosen.name
    out["fallback"] = agent.fallback if agent is not None else run.fallback
    if lane_pick is not None:
        out["lane_pick"] = lane_pick
    if deprecated:
        run_warning = out.get("warning")
        out["warning"] = (
            f"{LANE_DEPRECATED}; {run_warning}" if run_warning else LANE_DEPRECATED
        )
    return out


@app.tool(name="await")
@_registry_errors_as_tool_errors
async def await_run(
    run_id: str,
    wait_seconds: float = 120,
    ctx: Context = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """Wait for a run to finish and return its result.

    Safe to call repeatedly. If the run is still going when wait_seconds
    elapses, this returns the current state rather than an error. Runs whose
    agent has since been reaped are still readable — their results are archived.
    After reconnecting, returns a read-only snapshot if local evidence exists.
    Inspect interrupted and unknown results before deciding whether to retry.

    Args:
        run_id: The run to wait on, from delegate or continue.
        wait_seconds: Maximum time to block. Use a longer value for big tasks.
    """
    try:
        run = registry.find_run(run_id)
    except RegistryError:
        from .recovery import recover_run

        evidence = await anyio.to_thread.run_sync(
            recover_run, settings.session_root, registry.trace.path, run_id,
        )
        if evidence is None:
            raise
        evidence = _sanitize_mcp_output(evidence)
        evidence["done_file"] = str(done_file_path(settings.session_root, run_id))
        return evidence
    await _wait_for(run, wait_seconds, ctx)
    return _result(run)


@app.tool(name="continue")
@_registry_errors_as_tool_errors
async def continue_agent(
    agent_id: str,
    message: str,
    verification: str | None = None,
    wait_seconds: float = 0,
    ctx: Context = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """Send follow-up work to an existing subagent on the same provider.

    Requires a live agent with the resume capability. Container sessions cannot
    resume. Use a new delegate call with context instead.

    Args:
        agent_id: Agent to continue, from delegate or list.
        message: The follow-up instruction.
        verification: Command proving this follow-up is done. Omit it to reuse
            the command this agent's delegate was given (the result's
            `verification_note` says so). Pass "" to skip verification; the run
            then reports completed_unverified. The same rules as delegate apply:
            leading NAME=value assignments are allowed, "$(...)" is not.
        wait_seconds: Block up to this long for the run to finish. 0 returns at once.
    """
    _bind_supervisor(ctx)
    agent = registry.agent(agent_id)
    if ("resume" not in features(agent.cfg)
            or (not agent.session_id and not agent.busy)):
        raise RegistryError(
            f"provider {agent.cfg.name!r} cannot resume this session. "
            "Start a new delegation with the necessary context."
        )
    pre_run, pre_verify = _goal_guard_hooks(agent)
    run = await anyio.to_thread.run_sync(partial(
        agent.follow_up, message, verification, parent=_parent_context(ctx),
        pre_run=pre_run, pre_verify=pre_verify,
    ))
    await _wait_for(run, wait_seconds, ctx)
    return _result(run)


@app.tool(name="review")
async def review(run_id: str, provider: str, timeout: float = 180) -> dict[str, Any]:
    """Independently review a completed container delivery in this server session.

    Select a configured reviewer from a different family. No fallback, no host
    edits. Waits up to the worker timeout (maximum 600 seconds) plus cleanup.
    evidence_verified checks source citations, not the correctness of the opinion.
    approved additionally requires a passing review and verified source run.
    """
    from .direct_review import review as review_delivery

    result = await anyio.to_thread.run_sync(review_delivery, registry, run_id, provider, timeout)
    return _sanitize_mcp_output(result)


@app.tool(name="list")
@_registry_errors_as_tool_errors
async def list_agents(ctx: Context = None) -> dict[str, Any]:  # type: ignore[assignment]
    """List every subagent this server owns, with its state, cost, and run history."""
    from .readiness import container_setup

    # Bind here too, so the reported supervisor tier is the real one on the
    # first call rather than a placeholder that reads like a resolved answer.
    _bind_supervisor(ctx)
    live_agents = await anyio.to_thread.run_sync(registry.agents)
    agents = await anyio.to_thread.run_sync(lambda: [a.info() for a in live_agents])
    spent = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "total": 0, "steps": 0}
    for info in agents:
        for key in spent:
            spent[key] += info["usage"][key]
    provider_views = []
    live_by_lane: dict[str, int] = {}
    for agent in live_agents:
        if not agent.closed:
            live_by_lane[agent.cfg.name] = live_by_lane.get(agent.cfg.name, 0) + 1
    statuses = await anyio.to_thread.run_sync(
        partial(
            registry.lane_status.snapshot, settings, live_by_lane=live_by_lane,
            count_runs=settings.envelope_lane_plan is not None,
        )
    )
    setup = await anyio.to_thread.run_sync(
        container_setup, settings, settings.workspace, registry.worktrees
    )
    for cfg in settings.providers.values():
        view = cfg.as_dict()
        view["capabilities"] = features(cfg)
        view.update(setup.get(cfg.name, {}))
        view["status"] = statuses[cfg.name]
        provider_views.append(view)
    result = {
        "agents": agents,
        "live": sum(1 for a in agents if a["state"] != "closed"),
        "limit": settings.max_agents,
        "default_provider": settings.default_provider,
        "providers": provider_views,
        "default_workspace": str(settings.workspace),
        "served_commit": (served(settings) or {}).get("commit"),
        "served_status": served_status(settings),
        "tokens_spent": spent,
        "archived_runs": len(registry.archived_runs()),
        "trace": str(registry.trace.path) if registry.trace.enabled else None,
        "limits": {
            "run_timeout_seconds": settings.provider().run_timeout,
            "idle_timeout_seconds": settings.provider().idle_timeout,
            "max_steps": settings.provider().max_steps,
            "turn_token_budget": settings.turn_token_budget,
            "result_cap_chars": settings.result_cap_chars,
        },
        "supervisor": {
            "tier": supervisor.tier,
            "recent_decisions": supervisor.decisions[-10:],
        },
    }
    if any(lane_roles(cfg) for cfg in settings.providers.values()):
        result["role_coverage"] = role_coverage(settings, statuses)
    return _sanitize_mcp_output(result)


def _sanitize_mcp_output(value: Any) -> Any:
    """Scrub credentials and replace the caller home prefix in list output."""
    if isinstance(value, str):
        text = redact_secrets(value, settings.leaked_keys)
        home = str(Path.home())
        if home and home != "/":
            text = text.replace(home, "~")
        return text
    if isinstance(value, list):
        return [_sanitize_mcp_output(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_mcp_output(item) for item in value]
    if isinstance(value, dict):
        return {key: _sanitize_mcp_output(item) for key, item in value.items()}
    return value


@app.tool(name="cancel")
@_registry_errors_as_tool_errors
async def cancel(agent_id: str) -> dict[str, Any]:
    """Stop a subagent and release its runtime process.

    Providers with a cancel hook cancel their service job before this kills
    the child process. Any in-flight run is reported as cancelled, and file edits it
    already made stay on disk. Cancelling ends the session: its context cannot
    be resumed, so start a new agent rather than continuing this one.

    Args:
        agent_id: Agent to stop.
    """
    agent = registry.agent(agent_id)
    was_busy = agent.busy
    await anyio.to_thread.run_sync(agent.close)
    return {
        "agent_id": agent_id,
        "closed": agent.closed,
        "cleanup_pending": agent.cleanup_pending,
        "interrupted_running_work": was_busy,
        "usage": agent.usage().as_dict(),
        "runs": [r.summary() for r in agent.runs()],
    }


@app.tool(name="transcript")
@_registry_errors_as_tool_errors
async def transcript(run_id: str, limit: int = 60, raw: bool = False) -> dict[str, Any]:
    """Show what a subagent actually did during a run.

    Returns the tail of its activity log — tool calls, assistant messages, turn
    endings. Use this to check progress on a long run, or to understand a
    failure. Returns live data while the run is still going.

    Args:
        run_id: The run to inspect.
        limit: How many of the most recent activity lines to return.
        raw: Also return the child's full uncapped response. delegate
            returns a distilled version when the answer is large; this is where
            the original text lives.
    """
    run = registry.find_run(run_id)
    view = run.live_view()
    lines = list(run.transcript)
    tail = lines[-limit:] if limit > 0 else lines
    out = {
        "run_id": run_id,
        "agent_id": run.agent_id,
        "state": view["state"],
        "phase": view["phase"],
        "usage": run.usage.as_dict(),
        "activity_count": run.event_count,
        "showing": len(tail),
        "truncated": len(tail) < len(lines),
        "activity": tail,
    }
    if raw:
        out["raw_response"] = run.final_response
    return out


def main() -> int:
    configure_logging(settings.log_level)
    try:
        settings.require_providers()
    except ConfigError as exc:
        log.error("%s", exc)
        return 1
    log.info(
        "starting: default_provider=%s workspace=%s max_agents=%d supervisor=%s",
        settings.default_provider,
        settings.workspace,
        settings.max_agents,
        settings.supervisor,
    )
    if registry.trace.enabled:
        log.info("tracing decisions and runs to %s", registry.trace.path)
    for cfg in settings.providers.values():
        reason = cfg.unavailable()
        if reason is not None:
            log.info("provider %s: %s", cfg.name, reason)
    # Names the variables only; key values are never logged.
    for warning in settings.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    try:
        app.run()
    finally:
        registry.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
