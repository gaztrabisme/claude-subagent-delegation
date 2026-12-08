# TCR: IMG-1 locked tests vs IMG-1 r2 (draft, not applied)

The r2 rules (digest-pinned bases verified against the local store; a refused blocked path is a leak) cannot pass
together with four parts of `tests/img1/` (lock `tests/img1/gates/IMG1.LOCK.txt`). Each change below was checked in a
scratch copy against a reference fix: with all three applied, `tests/img1` and `tests/img1_r2` pass together (188 passed).

## TCR-1 `tests/img1/conftest.py` fixture `build`: register each base at its pinned digest

Now: the fixture registers `pins["base"]["claude"]` at `sha256:111...` and `pins["base"]["verify_py"]` at `sha256:222...`.
Once pins carry `@sha256:<real digest>`, a build that verifies the local digest against the pin must refuse, so every
success-path test in `test_build_images.py` fails (9 tests: builds_both_images, base_is_checked_locally, never_pulls,
writes_the_lock, lock_digest_is_the_descriptor_digest, written_lock_passes_the_existing_verifier, successful_run_leaves_only_the_lock,
only_builds_one_image, build_child_gets_no_host_credentials).

Change:
```python
    env.add_image(pins["base"]["claude"], pins["base"]["claude"].rpartition("@")[2])
    env.add_image(pins["base"]["verify_py"], pins["base"]["verify_py"].rpartition("@")[2])
```
Class: **fail-closed.** No assertion changes; the fake store now holds what an honest local store holds. A build that
skipped the digest check still passes these tests, which is why r2's `test_a_local_base_whose_digest_differs_from_the_pin_is_refused`
is the compensating check (it fails on 32b2d82).

## TCR-2 `tests/img1/test_containerfiles.py::test_pins_toml_pins_base_by_local_tag_and_exact_versions`

Now: `assert _safe_image_ref(ref)` and `"@" not in ref` — the base must be a tag with no digest. That is the opposite of
finding 1 and the finish line's "digest-pinned"; SPEC section 2 of IMG-1 ("local tagged refs, no digest") is superseded.

Change:
```python
        name, at, digest = ref.partition("@")
        assert at and re.fullmatch(r"sha256:[0-9a-f]{64}", digest), ref
        assert _safe_image_ref(name), ref
        assert not name.endswith(":latest")
```
Class: **fail-closed.** It demands strictly more (the tag rules still apply to the name part, plus a full digest).
Compensating check: r2 `test_every_base_in_the_repository_pins_is_a_full_sha256_digest_ref` and the build-side refusals.

## TCR-3 `tests/img1/test_canary.py`: blocked targets that have no path instead of a refused local port

Tests: `test_ok_when_allowed_path_connects_and_blocked_paths_fail` and `test_allowed_path_refused_at_tcp_level_still_passes`
use `--block closed_port()` (a refused 127.0.0.1 port) and expect `CANARY_OK`. Under finding 5 a refusal on a blocked
path is a leak, so both must fail against a correct canary. IMG-1 SPEC section 1 ("refusal, timeout or unreachable passes")
is superseded for `--block`/`--block-v6`: only no-path passes.

Change: replace each `--block closed_port()` in those two tests with a TEST-NET-1 target, already used by
`test_blocked_path_that_times_out_passes`:
```python
        proc = run("--allow", allow, "--block", f"{UNROUTABLE}:22", "--block", f"{UNROUTABLE}:443",
                   "--block-udp", closed_port())
...
    proc = run("--allow", closed_port(), "--block", f"{UNROUTABLE}:443")
```
Class: **fail-closed.** The assertions are unchanged; only the blocked input moves from "refused" (now a leak by rule)
to "no path" (still a pass). The old input encoded the unsafe behaviour; keeping it would force the canary to accept RST.
Compensating check: r2 `test_a_refused_blocked_tcp_target_is_a_leak` and `test_block_v6_reports_a_leak_unless_v6_has_no_path[refused]`
(both fail on 32b2d82). Note: the new inputs rely on 192.0.2.1 timing out, the same assumption the locked
`test_blocked_path_that_times_out_passes` already makes.

## No conflict
`test_never_pulls` allows `--pull false|never|no`; r2 forbids any `--pull` token (Apple's `--pull` is a boolean flag
with no false form). Stricter, compatible: both pass with no `--pull`. `test_every_version_comes_from_pins_toml` and the
`claude-code@${CLAUDE_VERSION}` regex still match quoted `"...@${CLAUDE_VERSION}"`.
