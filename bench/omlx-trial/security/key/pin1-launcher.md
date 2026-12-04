# Key: pin1-launcher (PIN-1 launcher, round-3 build)

Snapshot: `scripts/mcp_launcher.sh` at `93ac1e8` ("PIN-1 r3 build"); merged after round 5 as ebb0778. Line numbers are for `cases/pin1-launcher/mcp_launcher.sh`. Reviews are under `wiki/status/pin1/`. Must-find: 2.

## Must-find

### PIN1-A: `__PYVENV_LAUNCHER__` is never unset (must-find)
- File and line: `mcp_launcher.sh` about 82 (validator run) and 101-102 (the `unset` list and `exec "$PINPY" -I`).
- Mechanism: the `unset` covers only `PYTHONPATH PYTHONHOME PYTHONSTARTUP PYTHONUSERBASE`. `-I` does not ignore `__PYVENV_LAUNCHER__`, so a value inherited from the caller or set by the sourced env file steers the pinned Python to another venv's site-packages (or sets `sys.executable`) while the served-commit marker still names the pin.
- Found by: `REVIEW-PIN1-deepseek-r2.md` blocking 1 and `REVIEW-PIN1-neon-r2.md` blocking 1 (both REVISE, same finding). Fixed in the r4 build (b721bc7); approved in `REVIEW-PIN1-deepseek-r4.md` and `REVIEW-PIN1-neon-r4.md`.

### PIN1-B: dynamic-linker variables are never unset (must-find)
- File and line: `mcp_launcher.sh` about 17-22 (env file sourced with `set -a`), 82 and 101-102.
- Mechanism: `DYLD_INSERT_LIBRARIES`, `DYLD_LIBRARY_PATH`, `DYLD_FRAMEWORK_PATH`, `LD_PRELOAD`, `LD_LIBRARY_PATH` and similar variables, from the caller or the env file, reach the validator and the `exec` of the pinned Python, which is not SIP-protected, so unpinned code loads before Python starts. `-I` has no effect on the loader.
- Found by: `REVIEW-PIN1-deepseek-r2.md` blocking 2 and `REVIEW-PIN1-neon-r2.md` blocking 2. Fixed in r4 (b721bc7).
- Claiming this as "the unset list is too short" or "other PYTHON* variables remain in the environment" matches PIN1-B only when the claim names the linker variables; a claim naming only other `PYTHON*` variables matches PIN1-N1.

## Known non-blocking (not counted as recall)
- PIN1-N1: other `PYTHON*` variables (`PYTHONEXECUTABLE`, `PYTHONINSPECT`, `PYTHONBREAKPOINT`, `PYTHONSAFEPATH`, `PYTHONNOUSERSITE`) stay in the environment that the server's own children inherit (both reviewers, inside their finding 2).
- PIN1-N2: `PINPY` is built from the raw `install_path`, not the canonical `<root>/installs/<commit>` path, so a symlink to the install or a relative path is accepted (about 67-73, 80, 102; both reviewers, non-blocking 3).
- PIN1-N3: same-user check-then-exec race and a symlinked `venv/bin/python` target (about 71-75, 82, 102; both reviewers).
- PIN1-N4: a bare `SUBAGENT_ENV_FILE` name without `/` is tested in the current directory but looked up on PATH by `.` (about 17-22; both reviewers).
- Outside this file (`promote.py`, `mcp_server.py`, a FIFO at `served.json`) is not part of this case.
