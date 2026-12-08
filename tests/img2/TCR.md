# TCR: IMG-1 / IMG-1 r2 locked tests vs IMG-2 (draft, not applied)

IMG-2 adds `ARG PYTEST_VERSION` to `images/Containerfile.verify-py` and a `[pytest]` pin to `images/pins.toml`. Seven
locked tests cannot pass with any fix that does so. Checked in a scratch copy against two reference fixes (pytest pin
required for every build; pytest pin required only when a Containerfile declares it): without these changes, 7 fail
(11 with the first fix); with all three applied, `tests/img2`, `tests/img1` and `tests/img1_r2` pass together
(249 passed) under both fixes.

## TCR-1 `tests/img1/test_containerfiles.py::test_verify_image_pins_python_and_uv_and_declares_only_pinned_args`
Now: the verify-py ARG set must equal `{"BASE_IMAGE", "UV_VERSION", "PYTHON_VERSION"}`.
Change: add `"PYTEST_VERSION"` to that set.
Class: **fail-closed.** The set stays exact; it names one more pinned ARG. img2 checks the ARG has no default.

## TCR-2 `tests/img1/test_build_images.py::test_builds_both_images_from_the_pinned_local_bases`
Now: the verify build args must equal `{BASE_IMAGE, UV_VERSION, PYTHON_VERSION}` from pins.toml.
Change: add `"PYTEST_VERSION": data["pytest"]["version"]` to the expected dict.
Class: **fail-closed.** Still an exact dict equality, read from the repository pins.

## TCR-3 `tests/img1_r2/conftest.py`: the synthetic pins carry a `[pytest]` section
Now: `GOOD_VERSIONS` and `pins_text` write `[claude]`, `[uv]`, `[python]` only, so every build of the real verify-py
Containerfile is refused ("unpinned ARG PYTEST_VERSION" or a missing pin). Fails 5 tests:
`test_base_pinning.py::test_a_digest_pinned_base_that_is_local_builds_and_is_passed_by_digest`,
`test_base_pinning.py::test_the_build_never_asks_container_to_pull`,
`test_injection.py::test_ordinary_version_pins_are_accepted`,
`test_injection.py::test_image_inspect_ends_options_before_the_ref`,
`test_injection.py::test_build_ends_options_before_the_context_dir`
(and, with a fix that requires the pin for every build, the four `test_the_pinned_base_and_internal_stage_aliases_are_accepted`
cases too).
Change:
```python
GOOD_VERSIONS = {"claude": "2.1.332", "uv": "0.6.11", "python": "3.12.8", "pytest": "8.3.4"}
...
        f"[python]\nversion = {toml_value(v['python'])}\n\n"
        f"[pytest]\nversion = {toml_value(v['pytest'])}\n"
```
Class: **fail-closed.** No assertion changes; the fixture now holds a complete, valid pin set. Injection tests for the
pytest pin itself are in `tests/img2/test_pytest_pin.py` (compensating check).

## TCR-4 `scripts/smoke_verify_py.py` probe 3: compare resolved interpreters and prove the venv is active

Draft, not applied. Evidence (coordinator, round-2 image from 0d295ba, `ENV PATH` with `/opt/verify/bin` first):
probes 1, 2, 4 and 5 pass. Probe 3 fails because `python` reports `sys.executable` = `/opt/verify/bin/python`
and `python3` reports `/opt/verify/bin/python3`. In a uv venv, `bin/python3` is a symlink to `python`, and
`sys.executable` is the path that was invoked, not its target. The old check `lines[3] == lines[4]` therefore cannot
hold for any image that has both `python` and `python3` as commands, whatever they run. It is a defect in the probe,
not in the image.

Old (lines 69-78):
```python
    code, out = run(opts.image,
                    "id -u && python -c 'import sys; print(sys.version.split()[0])' && "
                    "python3 -c 'import sys; print(sys.version.split()[0])' && "
                    "python -c 'import sys; print(sys.executable)' && "
                    "python3 -c 'import sys; print(sys.executable)'",
                    flags=VERIFY_FLAGS)
    lines = out.splitlines()
    ok = (code == 0 and len(lines) >= 5 and lines[0] == "1000"
          and lines[1] == want_python and lines[2] == want_python and lines[3] == lines[4])
    results.append((f"python and python3 are Python {want_python}", ok, out))
```

New:
```python
    where = ("import os, sys; print(os.path.realpath(sys.executable), sys.prefix, "
             "sys.base_prefix, sep=chr(124))")
    code, out = run(opts.image,
                    "id -u && python -c 'import sys; print(sys.version.split()[0])' && "
                    "python3 -c 'import sys; print(sys.version.split()[0])' && "
                    f"python -c '{where}' && python3 -c '{where}'",
                    flags=VERIFY_FLAGS)
    lines = out.splitlines()
    py = lines[3].split("|") if len(lines) >= 5 else []
    py3 = lines[4].split("|") if len(lines) >= 5 else []
    ok = (code == 0 and len(lines) >= 5 and lines[0] == "1000"
          and lines[1] == want_python and lines[2] == want_python
          and len(py) == 3 and len(py3) == 3
          and py[0] == py3[0]
          and py[1] == "/opt/verify" and py3[1] == "/opt/verify"
          and py[2] != py[1] and py3[2] != py3[1])
    results.append((f"python and python3 are Python {want_python} in /opt/verify", ok, out))
```

Effect: `python` and `python3` must resolve (after symlinks) to the same interpreter file, both must report
`sys.prefix == "/opt/verify"`, and for both `sys.base_prefix` must differ from `sys.prefix`, which shows the venv is
active and not merely the base interpreter found on `PATH`. The uid 1000 and the version checks are unchanged.

Class: **fail-closed** in my view. Only one comparison gets looser: the invoked path becomes the resolved path. What
the old check meant was "both commands are the same interpreter", and the resolved path tests exactly that. The old
form can never pass, so as written it checked nothing. Any image the old check would have passed also passes the
new one, apart from the prefix conditions, which are new and only make the probe stricter. An image whose `python3`
is Debian's `/usr/bin/python3` still fails: its resolved path differs, its version differs, and its prefix is `/usr`.
An image whose `python3` is the bare uv interpreter outside the venv also fails: its `sys.prefix` equals
`sys.base_prefix` and is not `/opt/verify`.

Compensating check: the new prefix conditions (`sys.prefix == "/opt/verify"` and `sys.prefix != sys.base_prefix` for
both commands). They are stricter than anything the old probe asserted. In addition, the static tests in
`tests/img2/test_verify_containerfile.py` (the venv made from the pinned Python; links or PATH only to `/opt/verify`)
and probe 2 (pinned pytest under `python` as uid 1000) stay as they are.

Lock note: `scripts/smoke_verify_py.py` is not listed in `tests/img2/gates/IMG2.LOCK.txt`. This TCR text changes
`tests/img2/TCR.md`, so that file's sha256 line in IMG2.LOCK.txt needs a refresh when the coordinator unlocks it.
