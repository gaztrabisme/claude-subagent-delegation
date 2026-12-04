# PIN-1 round 4 (REVIEW-PIN1-deepseek-r2, REVIEW-PIN1-neon-r2)

Contract for `scripts/mcp_launcher.sh`, on top of round 3:

1. Before the validator python runs, and again before the final exec, the launcher has removed every variable whose
   name starts with `PYTHON`, every `DYLD_*` and `LD_*` variable, and `__PYVENV_LAUNCHER__`. This holds whether the
   variable came from the caller or from the env file (the file is sourced with `set -a`). Neither the validator python
   nor the pinned python sees any of them, and neither does the server's own children.
2. Other env-file values still pass through (for example `PIN1_FROM_ENVFILE`). Names that merely contain `PYTHON` or
   start with `LD` without an underscore (`MY_PYTHON_FLAG`, `LDFLAGS`) are not touched.
3. The pinned python that is exec'd is the canonical (realpath) pinned path, even when `install_path` in
   `served.json` is a symlink to `<root>/installs/<commit>`.
4. The launcher keeps the validator interpreter in one line, `PY=/usr/bin/python3`. The tests copy the launcher, replace
   that line with a recording wrapper that execs the real `/usr/bin/python3`, and so observe the validator's environment.
5. The stubs are Python scripts run by the test interpreter in isolated mode (`#!<python> -I`), not `/bin/sh`: macOS strips
   `DYLD_*` from the environment of system binaries, so a shell stub could not see them. For the same reason a variable set
   by the caller may never reach `/bin/sh` itself; the env-file route is the one that always reaches the launcher.
6. Tests copy every `env_override` dict, isolate HOME under the test folder, and write nothing outside it.
