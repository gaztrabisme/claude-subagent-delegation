# IMG-2: the verify-py image ships a pinned pytest and a `python` command

Source: check 3 rerun, `wiki/status/finish-line/evidence/check3-real-task-2026-12-08.md` (last section): verification
ran in `subagent-verify-py:v1` and failed with `sh: 1: python: not found`; `python3 -c "import pytest"` raised
ModuleNotFoundError. Design: `wiki/status/isolation-design/SIMPLE-SHAPE.md` item 6 (offline `--network none` Python/uv
verify image, digest-pinned bases, locked packages, built only by operator command).
These tests add to `tests/img1/` and `tests/img1_r2/` and weaken neither. Where a locked test there cannot pass together
with this spec, `TCR.md` in this folder names the change; it is a draft, not applied. All tests are offline: builds use
the IMG-1 fake `container` CLI (`tests/img1/fake_build_container.py`, reused, not edited); Containerfiles are parsed,
never built.

## 1. The pytest pin (`test_pytest_pin.py`)
- `images/pins.toml` has a `[pytest]` section with `version`, a string of exact form `X.Y.Z`, major 8 or later. It is
  the same pin source as `[uv]` and `[python]`.
- `subagent vm build-images` passes it to the verify-py build as exactly one `--build-arg PYTEST_VERSION=<pin>`. The
  claude image does not get `PYTEST_VERSION`.
- The pin key is `PYTEST_VERSION`. It is validated like `UV_VERSION` and `PYTHON_VERSION` (`vm_build._VERSION_KEYS`):
  a missing `[pytest]` section, a section without `version`, a non-string, an empty value, a leading `-`, whitespace,
  shell metacharacters (`; & | $ \` ' "`), `/`, `:`, `[`, `*`, `,`, `@`, and any specifier or range (`>=8.0`, `<9`,
  `~=8.3`, `!=8.3.4`, `==8.3.4`, `8.*`, `8.3.4,<9`) are refused with `BuildError` (non-zero from the CLI), before any
  `container build`, with no lock written, and the bad value appears in no argv. `8.3.4`, `8.4.1`, `9.0.0` are accepted.
- A missing pin refuses the whole run (no build of either image), as every other pin error does today.

## 2. The interpreter and the `python` command (`test_verify_containerfile.py`)
Choice pinned here: **`python` and `python3` both run the uv-installed `PYTHON_VERSION` interpreter**, through a
virtual environment at `/opt/verify`. So the interpreter that runs a task's tests is the pinned one, and a verification
command written as `python -m pytest` or `python3 -m pytest` works.
- `ARG PYTEST_VERSION` is declared with no default; the verify-py ARGs are exactly `BASE_IMAGE`, `UV_VERSION`,
  `PYTHON_VERSION`, `PYTEST_VERSION`.
- A RUN creates the venv with `uv venv --python "${PYTHON_VERSION}" /opt/verify` (no `--system-site-packages`).
- After it, a pip or uv install puts pytest into that venv: the command names `/opt/verify` (for example
  `uv pip install --python /opt/verify/bin/python "pytest==${PYTEST_VERSION}"`), and has no `--user`, `--system`,
  `--break-system-packages`, `--target` or `--prefix`.
- Every pytest token in an install command is exactly `"pytest==${PYTEST_VERSION}"` (double-quoted, `==`, no range,
  no extras); nowhere in a RUN line is pytest followed by another operator; no literal pytest version appears in the
  file; pytest does not come from apt.
- `ln -s /opt/verify/bin/python /usr/local/bin/python` and `ln -s /opt/verify/bin/python /usr/local/bin/python3`
  (other `ln` flags such as `-f` allowed). Nothing else names those two paths as an argument; no `python-is-python3`,
  no `update-alternatives`. An `ENV PATH`, if any, keeps `/usr/local/bin` and puts nothing ahead of it except
  `/usr/local/sbin` or `/opt/verify/bin`.

## 3. Readable by uid 1000, writable only by root (`test_verify_containerfile.py`)
- `chmod -R a+rX` (or `o+rX`, `go+rX`, `755`) covering `/opt/verify` comes after the last pytest install; the existing
  `chmod -R a+rX /opt/python` stays.
- No `chown` of `/opt/verify` or `/opt`; no chmod there that grants group/other write.
- All `/opt/verify` work runs as root, before the final `USER 1000:1000`.

## 4. Guarantees kept
`tests/img1` and `tests/img1_r2` keep the digest-pinned base, no `latest`, final `USER 1000:1000`, no canary in
verify-py, apt lists cleaned, quoted expansions in RUN lines, `--` before refs and the context. These tests do not
repeat them.

## 5. Live smoke (hand-run, not collected): `scripts/smoke_verify_py.py`
With `--network none`: `python -m pytest --version`; the same as `-u 1000:1000 --read-only --cap-drop ALL
--tmpfs /tmp` reporting the pinned pytest; `python` and `python3` report the pinned `PYTHON_VERSION` from the same
executable; an inline passing test passes and an inline failing test fails. Prints PASS/FAIL per probe and overall.

## Not covered here
- pytest's own dependencies (iniconfig, packaging, pluggy) are resolved at build time, not pinned. Full lock of the
  transitive set (a hashed requirements file or `--exclude-newer`) is a follow-up if the design's "locked packages"
  is read to cover them.
- Whether the built image really runs pytest offline as uid 1000 is the live smoke's job, not these tests'.
