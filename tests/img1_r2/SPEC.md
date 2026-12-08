# IMG-1 r2: digest-pinned offline image build

Source: Neon's review of 32b2d82 (`wiki/status/p2-canary/REVIEW-IMG1-neon.md`) checked against the code, and the
finish line, check 2: images are built offline by operator command, digest-pinned, SHA-256 verified, never auto-pulled.
These tests add to `tests/img1/`; where they disagree with it, `TCR.md` in this folder names the change and this file wins.
All tests are offline: the build uses the IMG-1 fake `container` CLI (`tests/img1/fake_build_container.py`, reused, not
edited) and the canary runs with every socket call stubbed (`canary_stub.py`).

## 1. Bases are pinned by digest (`test_base_pinning.py`)
- Every value in `images/pins.toml` `[base]` is a string `NAME[:TAG]@sha256:<64 lower-case hex>`; the part before `@`
  does not start with `-` and has no whitespace.
- `subagent vm build-images` refuses (non-zero, `BuildError` from `vm_build.build_images`, no `container build`, lock
  absent or unchanged) when a base is given by tag only, has a malformed digest (short, upper-case, not sha256, no
  algorithm, no name), or when the local image's `[0].configuration.descriptor.digest` differs from the pinned digest.
  All bases are checked before the first build starts.
- On success `BASE_IMAGE` is passed to `container build` as the full pinned `NAME@sha256:...` ref.

## 2. Never pulls (`test_base_pinning.py`)
Apple `container` 1.7.1 `build` has only a boolean `--pull` ("Pull latest image") and no offline or no-pull flag
(checked with `container build --help` on this machine). So: no `--pull` token in any argv, no `pull` subcommand, only
`image inspect`, `build` (and `--version`/`system`) are invoked, and the build refuses unless the pinned digest is
already in the local store.

## 3. Containerfile checks (`test_containerfile_checks.py`)
The build parses its Containerfile (instruction keywords case-insensitive, backslash continuations joined) and refuses
with `BuildError`, before any build, when:
- any `FROM` (any stage, with or without `--platform`) names a source other than `${BASE_IMAGE}`, `$BASE_IMAGE`, or an
  alias defined by an earlier `FROM ... AS alias`; `${BASE_IMAGE}-suffix` is not the pinned base;
- any `COPY --from=` names something other than an earlier stage alias;
- an `ARG` of any keyword case declares a name not in the pins;
- `ARG BASE_IMAGE` is missing (a `BuildError`, not a `KeyError`).
A lower-case `arg BASE_IMAGE` / `from ${BASE_IMAGE}` is accepted and `BASE_IMAGE` is still supplied; multi-stage files
using only internal aliases are accepted.

## 4. No flag or shell injection (`test_injection.py`)
- `BASE_IMAGE` must be a string of the form in 1; a ref starting with `-` or containing whitespace (space, tab, newline)
  is refused before the container CLI sees it (the value appears in no argv). Non-strings are a `BuildError`.
- `CLAUDE_VERSION`, `UV_VERSION`, `PYTHON_VERSION` must be strings matching a strict version pattern (for example
  `[0-9A-Za-z][0-9A-Za-z._+-]*`). Empty values, a leading `-`, whitespace, shell metacharacters (`; & | $ \` ' "`),
  `/`, `:` and non-strings are refused; `2.1.332`, `0.6.11`, `3.12.8` are accepted.
- `container image inspect` argv has `--` after its options and only refs after it; `container build` argv has `--`
  with the context directory as the one and only argument after it.
- In both repository Containerfiles every variable expansion in a `RUN` line is inside double quotes, so
  `"${CLAUDE_VERSION}"`, `"${UV_VERSION}"`, `"${PYTHON_VERSION}"` cannot split into extra words.

## 5. Canary: a refused blocked path is a leak (`test_canary_refused.py`)
`--block HOST:PORT` and `--block-v6` pass only when the TCP probe has no path (timeout, unreachable). A TCP refusal
(RST) or an accepted connection is `CANARY_LEAK <target>` / `CANARY_LEAK v6`, non-zero exit, no `CANARY_OK`. Every
leaking target is named; a no-path target beside it is not. The allowed path keeps the IMG-1 rule: open or refused passes.

## Not covered here
`RUN --mount=...,from=<image>` also names an image source; it is outside Neon's findings and these tests. The live build
against the real store (does `container image inspect NAME@sha256:...` resolve, does BuildKit use the local content)
is a separate live check.
