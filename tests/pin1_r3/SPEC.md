# PIN-1 round 3 (REVIEW-PIN1-deepseek-r1)

1. The launcher ends with `exec "<install>/venv/bin/python" -I "<install>/venv/bin/subagent-mcp" "$@"`: the pinned python,
   isolated mode, the entry point as a script argument. It never execs the entry point directly. Before that it unsets
   `PYTHONPATH`, `PYTHONHOME`, `PYTHONSTARTUP` and `PYTHONUSERBASE` (whether they came from the parent or the env file);
   other env-file values still pass. A pinned python that is not executable is refused (78, one line naming python).
2. The default root is `Settings.session_root` with no override, which is where `subagent promote` writes
   (`$HOME/.subagent/sessions`); the launcher text holds no `.subagent-mcp`. A pin left under the old folder is never used.
3. `<install>/venv/bin/subagent-mcp` must be a regular file whose realpath equals itself; a symlinked entry point (inside or
   outside the install), `venv` or `bin` is refused (78) and nothing runs. (The `python` file is exempt: real venvs link it.)
4. The validator python is `/usr/bin/python3` only; the launcher never looks a python up on PATH (no `command -v`, no `which`).
5. `subagent.promote.running_commit(environ=None)` returns `SUBAGENT_SERVED_COMMIT` when it is 40 lowercase hex, else None.
   `subagent.promote.served_status(settings, environ=None)` returns `{"served", "running", "stale"}`; `stale` is True when
   the running marker is missing or differs from the served commit. `mcp_server.py` uses `served_status(`.
6. Spec files carry no author home paths. Locked-test edits for items 1 and 2 are in wiki/status/tcr/TCR-PIN1-r3.md.
