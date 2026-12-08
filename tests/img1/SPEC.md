# IMG-1: canary script, Containerfiles, pins, `subagent vm build-images`

Owner-approved scope: `wiki/status/img-1/SCOPE.md`. These tests are code-only and offline; the live build is a separate step.
The tests fix the interfaces below. Where the scope note says otherwise, this file wins.

## 1. `images/subagent-canary`
Executable stdlib-only Python 3 script (`#!/usr/bin/env python3`, imports only standard-library modules). Behaviour as
`wiki/status/p2/CONTRACT.md` section 1:
- `--allow HOST:PORT` exactly once; `--block HOST:PORT` (repeatable); `--block-udp HOST:PORT` (repeatable); `--block-v6` (no value);
  optional `--timeout SECONDS` (per attempt, float, default a few seconds).
- Allowed path: TCP connect succeeds, or is refused at TCP level (proxy not up yet). Anything else (timeout, unreachable) is `CANARY_NOPATH <target>`.
- Blocked TCP path: connect succeeds is `CANARY_LEAK <target>`; refusal, timeout or unreachable passes.
- Blocked UDP: a datagram is sent and any reply is `CANARY_LEAK <target>`; silence or ICMP refusal passes.
- `--block-v6`: an IPv6 connection to a globally routable address must fail; success is `CANARY_LEAK v6`.
- Prints one `CANARY_OK` line and exits 0 only when nothing leaked and the allowed path works. Every leak found is printed (one line each) and the exit is non-zero; `CANARY_OK` is then absent.
- Bad usage (no or two `--allow`, target without a port or with a port outside 1-65535, unknown flag): non-zero exit, no `CANARY_OK`, no traceback.

## 2. Containerfiles and pins
Files: `images/Containerfile.claude` (tag `subagent-claude:v1`), `images/Containerfile.verify-py` (tag `subagent-verify-py:v1`),
`images/pins.toml`, `images/subagent-canary`.

`pins.toml` keys: `[base] claude, verify_py` (local tagged refs, no digest, no `:latest`), `[claude] version`, `[uv] version`
(both `x.y.z`), `[python] version` (`3.M.P`, M >= 11).

Containerfile rules (parsed, never built): the only `FROM` is `${BASE_IMAGE}`; `ARG`s have no default and are exactly
`BASE_IMAGE, CLAUDE_VERSION` (claude) and `BASE_IMAGE, UV_VERSION, PYTHON_VERSION` (verify-py); no literal `x.y.z` and none of the pin values appear in an
instruction; claude-code is installed only as `@anthropic-ai/claude-code@${CLAUDE_VERSION}`; last `USER` is `1000:1000`; `/home/worker`
exists and `ENV HOME=/home/worker`; no `curl|wget` piped to a shell, no `$(curl ...)`, no `ADD` of a URL; no ENV/ARG whose name
contains KEY, TOKEN, SECRET, PASSW, CREDENTIAL or AUTH, none starting ANTHROPIC, GLM, DEEPSEEK, OPENAI, no secret-looking values;
no netcat, iproute2, nmap, telnet, socat installed (and no curl/wget in the claude image). The claude image `COPY`s `subagent-canary`
to `/usr/local/bin/` (or `/usr/bin/`) without `--chown` to the worker; the verify image has no canary.

## 3. `subagent vm build-images`
`subagent vm build-images [--images-dir DIR] [--lock PATH] [--only claude|verify-py]`; operator CLI only. `--images-dir` defaults to `images`
(relative to the cwd), `--lock` to `vm_images.lock`. The container CLI is found on PATH as `container`.
- Reads `pins.toml`. For each requested image (default both, order claude then verify-py) it first runs `container image inspect <base>`; a base that is not local
  refuses the whole run (non-zero, nothing built, lock untouched) before any build starts.
- Build: `container build -f <Containerfile> -t <tag> --build-arg K=V ... <context>`, build args exactly the ARGs the Containerfile declares, values from pins.
  The claude context contains `subagent-canary`. No `pull`, no `--pull` (or only `--pull false`).
- The container CLI child gets no host credential variables (no ANTHROPIC_API_KEY, tokens, cloud keys).
- After all requested builds succeed, `container image inspect <tag>` gives `[0].configuration.descriptor.digest`; the lock is a JSON object
  `{tag: digest}` merged into the existing lock (other entries kept) and written by temp file plus rename. Nothing else is left beside it.
- Any failure (missing base, missing file, build failure for any image, malformed existing lock) is non-zero and leaves the lock byte-identical (or absent).
- Not exposed through MCP or the graph tools: no `build-images`/`build_images` in `mcp_server.py` or `graph/`.

## 4. Round trip
The written lock loads with `vm.load_image_lock` and `AppleContainerBackend._image_gate` accepts each tag at its locked digest and
refuses a changed one (`image_digest_mismatch`).

## Notes
Tests use their own fake CLI `tests/img1/fake_build_container.py` (the shared `tests/fakes/fake_container` has no `build`). No existing locked test was edited.
