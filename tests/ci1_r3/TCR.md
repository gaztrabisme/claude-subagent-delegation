# TCR-CI1-R3-1: narrow the r2 restore_protected lost+found test to the exact directory (not applied)

**Test:** `tests/ci1_r2/test_r2.py::test_restore_protected_never_removes_the_volume_root_lost_found`,
all 6 parametrisations (`protected0`/`protected1` × `lost+found`/`Lost+Found`/`LOST+FOUND`),
lines 171-186.

**Conflict.** That test, written from Qwen4's round-1 ask, requires restore_protected never
to remove anything under any root that folds to `lost+found`. With `**` (or patterns naming
it) it asserts that the worker file `<spelling>/w.txt` survives, that the case-variant root
survives, and that no `rm` argv names any lost+found-folding path. Neon's round-2 MEDIUM
shows this is the fail-open: worker files kept there reach verification. `tests/ci1_r3`
requires the opposite for everything except the exact lowercase directory entry itself.
I measured this with a candidate carrying Neon's one-line narrowing. It passes all 16 r3
tests, all of `tests/ci1`, all of `tests/ci1_r2b` and the rest of `tests/ci1_r2`. It fails
exactly these 6 parametrisations, and nothing else.

**Minimal change.** Keep the setup and the `tests/test_a.py` restore assertion (lines
171-183). Replace lines 184-186

```python
    assert (vol / spelling / "w.txt").read_text() == "w\n"
    assert [p.name for p in vol.iterdir() if fold(p.name) == LF] == [spelling]
    assert not [t for t in _rm_targets(fake) if root_is_lf(t[len("/workspace/"):])]
```

with

```python
    assert not (vol / spelling / "w.txt").exists()
    if spelling == LF:
        assert (vol / LF).is_dir() and not (vol / LF).is_symlink()
        assert "/workspace/lost+found" not in _rm_targets(fake)
    else:
        assert [p.name for p in vol.iterdir() if fold(p.name) == LF] == []
```

Both protected lists match `<spelling>/w.txt` (fold-aware `**` and `*/**` globs), so every
parametrisation now demands that the worker file is removed. The exact lowercase directory
must still exist and must never be an `rm` target. A case-variant root must be gone. The
test's name stays as it is (renaming it is not needed and would only churn the lock).

**Class: fail-closed.**
- What the old test protected and still matters: "the root helper never removes the file
  system's own `lost+found` directory". The new assertions keep that for the exact entry:
  it must exist, be a real directory, and never appear in an `rm` argv.
- What the old test also demanded, and is dropped, was that worker files under any
  lost+found-folding root, and case-variant roots, are kept through verification. That
  was the unsafe behaviour (Neon MEDIUM, verification integrity), not a protection. The new
  assertions demand the safer behaviour: those paths are removed.
- No assertion is deleted or skipped. Each parametrisation still runs and now asserts more
  (removal), not less. The worst case is a false failure: for example, an implementation
  that restores rather than removes a case variant would fail, and a run exposes that at
  once.

**Compensating check.**
- `tests/ci1_r3/test_restore_lost_found.py` (16 tests): protected worker files below the
  exact directory are removed and the directory is kept, case-variant roots are ordinary,
  non-directory roots are removed, and host baseline files under a lost+found root are
  restored, with no write-through.
- The unchanged r2 test `test_restore_protected_keeps_an_empty_exact_lost_found` keeps the
  empty exact directory under `**`.
- The copy_out rules of r2 items 1, 2 and 4 are untouched.
