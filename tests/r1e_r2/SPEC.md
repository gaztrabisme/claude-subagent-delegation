# R1e round 2 (REVIEW-R1e-deepseek, REVIEW-R1e-neon): refuse before any state is written

The hook drivers (claude, codex, dsh) refuse to run off macOS (RR-17). The refusal must come before the registry or a
driver creates anything, because an approval key written for a lane that never runs is exactly what a same-uid worker of
another driver could read. Tests patch `sys.platform` to linux and win32 and use a temp session root.

1. `Registry.create_agent` for a provider on a hook driver raises `RegistryError` naming RR-17. Nothing is created under the
   session root: no `agents/<id>/` directory, no `approval.key`, no `claude-home`. No idle agent of that provider is
   released or closed to make room (`Agent.try_release` and `Agent.close` are never called).
2. `Registry.adopt` of a stored record on a hook driver raises `RegistryError` naming RR-17 and writes nothing.
3. Provider selection: `Registry.select_provider` raises naming RR-17; `ProviderConfig.unavailable()` returns the RR-17
   reason and `as_dict()["available"]` is false; an agent created while macOS was in effect that is run after the platform
   changes skips the hook-driver hop with the RR-17 reason, spawns nothing and starts no proxy.
4. `ClaudeProvider.boot` off darwin refuses before it calls `settings.agent_home` (no `claude-home` is created).
5. No `EgressProxy` is started for a refused hook-driver agent.
6. Regression: on darwin the same calls succeed (agent created, approval key written, adopt works); antigravity and grok are
   unaffected off darwin by this rule (`create_agent` works, `unavailable()` is None).

No test names an author home path.
