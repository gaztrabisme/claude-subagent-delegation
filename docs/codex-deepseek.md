# Delegate from Codex to DeepSeek on macOS

This example lets Codex hand a small Python change to DeepSeek Harness. You supply the
acceptance tests before dispatch. The worker sees the implementation files, then a separate
offline container receives the original tests. One delegation uses the DeepSeek API and can
incur charges.

## Prepare the Mac

Install Python 3.11 or newer, uv, Codex and Apple `container`. From the subagent source checkout,
build and install a wheel. Use the wheel path printed by the build command.

```sh
uv build --wheel
uv tool install /absolute/path/to/subagent-version-py3-none-any.whl
container system start
```

Ensure `subagent` and `subagent-mcp` are on the PATH used to start Codex. If an operator
already provisioned the firewall, worker image and verifier image, use their trusted lockfile
and skip the rest of this section.

For a new setup, the Mac administrator can run `subagent vm install-pf --out DIR` and review
the generated packet filter rules and installation commands before applying them. The image
builder requires the matching Node base images from [the version pins](../images/pins.toml)
in the local Apple container store. The build checks the local base digests and downloads
the pinned tools. Keep the lockfile outside any project the worker can edit.

```sh
subagent vm build-images --only dsh --lock "$HOME/.config/subagent/vm_images.lock"
subagent vm build-images --only verify-py --lock "$HOME/.config/subagent/vm_images.lock"
```

## Create a test project and a linked worktree

Use a fresh shell with Git author details configured. This example creates a temporary Git
repository, a sibling worktree for the change, and a separate configuration directory.

```sh
demo="$(mktemp -d)"
cd "$demo"
demo="$(pwd -P)"
git init -q -b main sample
cd sample
mkdir tests
cat > dates.py <<'PY'
def is_leap_year(year):
    raise NotImplementedError
PY
cat > tests/test_acceptance.py <<'PY'
from dates import is_leap_year

def test_leap_years():
    assert is_leap_year(2024)
    assert is_leap_year(2000)

def test_common_years():
    assert not is_leap_year(2023)
    assert not is_leap_year(1900)
PY
printf '[pytest]\naddopts = -p no:cacheprovider\n' > pytest.ini
git add dates.py tests/test_acceptance.py pytest.ini
git commit -qm "Add leap year contract"
git worktree add -b leap-year ../worker
cd ../worker
```

## Configure the worker and Codex

Set `DEEPSEEK_API_KEY` in the environment that launches Codex using your credential manager.
Keep its value out of configuration files and shell history. The following commands use a
fresh owner config for the example. Change the lockfile path if your operator supplied one.
If you already set `SUBAGENT_CONFIG`, unset it in this shell first to avoid an extra config layer.

```sh
export XDG_CONFIG_HOME="$demo/config"
subagent init --from deepseek-container --yes
cat >> "$XDG_CONFIG_HOME/subagent/config.toml" <<TOML

[vm]
package_repos = ["$demo/sample"]
lock_path = "$HOME/.config/subagent/vm_images.lock"
verify_only = ["tests/test_acceptance.py", "pytest.ini"]
TOML

subagent install --for codex --env-var DEEPSEEK_API_KEY --env-var XDG_CONFIG_HOME
subagent doctor --provider deepseek --no-probe --json
```

Check that `ok`, `workspace.accepted` and `providers[0].setup_ready` are true. Otherwise read
`setup_reason` on the provider. This local check does not contact DeepSeek or verify the live
container service. The installer writes only the variable names to `.codex/config.toml`.

The `[vm]` settings apply to every container run using this config. Each `verify_only` entry
must name an exact tracked regular file relative to the worktree. Missing files, globs and
symlinks are refused. The server checks the test's original digest on restore. A copy of the
same test elsewhere in the project or a prompt can still reveal it. Test failures can
include private source text. Keep diagnostic output out of retry prompts. The bundled verifier
includes pytest and Python. Other project dependencies must already be in the verifier image.

## Delegate and inspect

Start Codex in the linked worktree from the same shell. Enable its project configuration
for this trusted example. Approve the requested MCP tool calls when prompted after checking
the workspace, task and provider. Ask Codex to use the `subagent` MCP server directly.

> Call list and confirm the deepseek provider is ready. Use delegate with provider
> `deepseek`, fallback `none`, and this linked worktree as workspace. Tell the worker to
> implement `is_leap_year(year)` in dates.py for Gregorian calendar years and change only that
> file. Set verification to `PYTHONDONTWRITEBYTECODE=1 python -m pytest -q tests/test_acceptance.py`.
> Wait for the run using await and show me the provider, verification output, verified flag,
> changed files and cost. If dispatch fails, report the reason and leave the code unchanged.

Check for `provider="deepseek"`, `driver="dsh"`, `verified=true`, a zero exit code and two
passing tests. Check for any refused files and inspect the actual worktree changes.

```sh
git status --short
git diff -- dates.py tests/test_acceptance.py
```

An explicit `true` as the only verification command leaves the result unchecked. Passing
tests prove only those checks. Direct MCP delegation skips automatic model review.
Contained DSH cannot resume a session. For a retry use a fresh delegation with the full
task and feedback.

## Reproduce the clean-install check

From the source checkout, use [the Codex smoke script](../scripts/smoke_codex_deepseek.py)
with a signed-in Codex CLI, `DEEPSEEK_API_KEY` in the shell, a populated uv cache and local
images matching the checkout's `vm_images.lock`. The first command builds and installs the
wheel offline and confirms the initial fixture fails all six tests. The second repeats setup
and spends one Codex session and one DeepSeek delegation.

```sh
uv run --offline --no-sync python scripts/smoke_codex_deepseek.py
uv run --offline --no-sync python scripts/smoke_codex_deepseek.py --live
```

This check uses a separate integer-range fixture. It starts the new MCP executable by
absolute path and authorizes only `list`, `delegate` and `await` on this server for that
noninteractive Codex invocation. Your normal approval settings stay unchanged. Inspect
`proof.json` in the printed temporary directory. A successful run passes the verifier,
the required goal and an independent replay in a fresh network-disabled container with
only the returned Python module and the original private checks. The worker cost uses
the preset rates and excludes Codex usage.
