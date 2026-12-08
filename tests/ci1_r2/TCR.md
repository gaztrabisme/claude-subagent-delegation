# TCR-CI1-R2-1: let the P2 chown assertion accept `-h` before `-R` (not applied)

**Test:** `tests/p2_isolation/test_staging_hookup.py::test_copy_in_hands_ownership_to_the_worker_user_after_extracting`, line 49.

**Why.** CI-1 r2 item 4 (Neon LOW) requires the root helper's `chown` to pass `-h` before the
owner operand, as in `chown -h -R 1000:1000 /workspace`. The locked line requires the
argv to start with exactly `["-R", "1000:1000"]`. Both forms that keep `-R` first were
checked:

- `chown -R 1000:1000 -h /workspace`: valid only through GNU getopt permutation. The locked
  `tests/ci1` fake does not permute and fails it (`chown: '-h': No such file or directory`,
  measured with a candidate patch), and it is not portable to BusyBox/musl or POSIX `chown`,
  which is the reason for `-h` in the first place.
- `chown -R -h 1000:1000 /workspace`: puts `-h` at index 1, so `args[:2]` fails.

No argv satisfies both locked suites and item 4, so one line of the P2 test must change.

**Change (minimal).** Replace line 49

```python
    assert chown and chown[-1]["args"][:2] == ["-R", "1000:1000"]
```

with

```python
    assert chown
    args = chown[-1]["args"]
    owner_at = next(i for i, a in enumerate(args) if not a.startswith("-"))
    opts = args[:owner_at]
    letters = "".join(a[1:] for a in opts if not a.startswith("--"))
    assert opts and set(letters) <= {"R", "h"} and "R" in letters, args
    assert all(a == "--no-dereference" for a in opts if a.startswith("--")), args
    assert args[owner_at] == "1000:1000", args
```

Line 50 (`args[-1] == "/workspace"`) is unchanged.

**Class: fail-closed.** The new assertion still demands recursion (`R`), owner `1000:1000`
and the last argument `/workspace`. The only new thing it allows is `-h`/`--no-dereference`,
which make `chown` safer. Every other option, including `--dereference`, `-L`, `-H` and
`-f`, is still rejected. Worst case is a false failure.

**Compensating check.** `tests/ci1_r2/test_r2.py::test_copy_in_chown_never_dereferences_symlinks`
and `::test_restore_protected_chown_never_dereferences_symlinks` require `-h` and `-R` before
the owner on every chown exec. A live re-check of check 3 on Apple `container` runs the real
GNU `chown -h -R`.

**Rejected alternative.** Teaching the locked `tests/ci1` fake to permute GNU-style would
let `chown -R 1000:1000 -h /workspace` pass, but that form stays non-portable and the change
would touch a fake rather than one assertion.
