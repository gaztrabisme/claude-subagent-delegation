# N3f: the last graph-gate package before real mode can be unbarred (finish-line check 15)

Tests only, written by a non-builder. Sources: wiki/status/graph/N3F-SOURCE-fable-n3e-notes.json (Fable's non-blocking notes 1-7 on
N3e; line numbers are stale) and wiki/status/graph/BUILD-N3-port-notes.md ("Not done"). Real mode stays barred: nothing here needs it
unbarred, and the gate objects are only constructed. Already fixed on fuse and not pinned again here: note 2 (secret_values fails
closed), note 6 (scrub_file O_NOFOLLOW and dir_fd), the JSON-escaped form in note 5 (secrets.secret_variants).

Rules (file: test_n3f.py):

1. **Demo XDG whitespace (note 1).** In registry mode, `run_demo.Demo` and the child it starts read the same user config file for any
   XDG_CONFIG_HOME value: whitespace only, padded with a config, padded without one, clean. The literal api_key in the file the child
   reads is in `Demo.secrets`. Tests: `test_demo_and_its_child_read_the_same_user_config[...]`.
2. **Config file drift (note 4).** `config.json` records the sha256 of each resolved config file (the test looks for the hex digest in
   the JSON, so the key name is the builder's); `RealDispatcher(cfg)` raises when a recorded file was appended to, gained a literal
   provider, or was removed, and accepts an unchanged one. The refusal is pinned at RealDispatcher construction (the worker builds it
   at start); the type of the exception and the key name are free, and the exception text must not hold a literal value. Tests:
   `test_config_json_records_a_sha256_of_each_resolved_file`, `test_dispatcher_accepts_unchanged_config_files`,
   `test_dispatcher_refuses_a_config_file_changed_after_resolution[...]`.
3. **Leak scan scope (note 5).** `Gate.report()` scans every regular file in the run dir, nested ones included, except
   `ledger.sqlite3` and `temporal.db`, for every secret variant (raw and JSON-escaped); a hit makes it return non-zero, and the file
   is repaired or named in the output; the value is never printed. A value only in the two databases does not fail and does not
   rewrite them. Tests: `test_report_fails_on_a_value_in_any_run_dir_file`, `test_report_does_not_scan_the_two_databases`.
4. **Short literals (note 7).** A literal api_key below the minimum length is not a secret (not in `Gate.secrets`); the gate names the
   provider whose key was skipped, in its printed output or its audit log or config.json, and never the value; a provider with a long
   literal is not named. Test: `test_skipped_short_literal_is_reported_by_provider_name_never_by_value` (3-character literal).
5. **Hooks do not discover config (note 3).** Pinned as true today: none of guard/approval_hook.py, guard/supervisor.py,
   guard/classify.py, runs.py, health.py, telemetry/trace.py, providers/{base,claude,codex,dsh}.py calls `config.load`, `load_paths`,
   `read_config` or `config_paths` (AST scan), and the hook imports no config module. The hook process therefore gets what it gets
   from its environment and the Settings the worker built from the resolved file list. Passes today. Review item for the builder:
   a hook that starts to import config must be given the resolved file list. Tests: `test_gate_started_code_never_discovers_config`,
   `test_the_guard_hook_imports_no_config_module`.
6. **Run-dir hardening (builder notes).** The run dir is 0700 (fake and real, under umask 022). `audit()` opens its file with
   O_NOFOLLOW: a symlinked audit.jsonl raises OSError and its target is not appended to. `Gate.log()` refuses a symlinked log, and the
   output pump (`_pump`) never appends through a symlinked worker.log. Tests: `test_run_dir_is_created_0700[...]`,
   `test_audit_append_refuses_a_symlinked_audit_log`, `test_log_open_refuses_a_symlinked_log`,
   `test_pump_never_appends_through_a_symlinked_worker_log`.
7. **e_crash orphans (S143).** A crash scenario on the e_crash cluster (two fake graph workers, one SIGKILLed, one restarted, then
   `Cluster.close()`) leaves no `graph worker` process whose command line names the test's directory; the fixture
   `no_graph_worker_survives` asserts it after the test and the test first asserts workers existed (not vacuous). Needs the temporal
   binary like the e_crash tests. Passes today. Test: `test_crash_scenario_leaves_no_graph_worker`.

Lock: gates/graph_n3f.LOCK.txt (sha256 and repo-relative path of each .py file).
