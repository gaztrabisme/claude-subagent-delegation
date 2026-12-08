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
