# TCR-CI1-R2-2: pin the P2 chown argv exactly (replaces TCR-CI1-R2-1, not applied)

**Test:** `tests/p2_isolation/test_staging_hookup.py::test_copy_in_hands_ownership_to_the_worker_user_after_extracting`, lines 49-50.

**Why.** CI-1 r2 item 4 (Neon LOW) requires the root helper's chown not to follow symlinks,
written portably with the options before the owner. Builder commit 1512e96 emits exactly
`chown -h -R 1000:1000 /workspace` (`src/subagent/vm.py`, copy_in and restore_protected).
The shared fake records `args == ["-h", "-R", "1000:1000", "/workspace"]`, and the locked
line 49 (`args[:2] == ["-R", "1000:1000"]`) fails on it. TCR-CI1-R2-1 replaced line 49
with an option-letter parser. Neon classed that fail-open: it accepted a bare `-` before the
owner, and it never checked the arguments between the owner and the last argument, so
`-L`, `--dereference`, `--reference=...` and extra paths there would pass. It was not
applied.

**Change.** Replace lines 49-50

```python
    assert chown and chown[-1]["args"][:2] == ["-R", "1000:1000"]
    assert chown[-1]["args"][-1] == "/workspace"
```

with

```python
    assert chown and chown[-1]["args"] == ["-h", "-R", "1000:1000", "/workspace"]
```

Nothing else in the test changes.

**Class: fail-closed.**
- The old check accepted an unbounded set of argv: anything starting `-R 1000:1000` and
  ending `/workspace`, with any arguments between them. That included
  `-R 1000:1000 -L /workspace`, `-R 1000:1000 --dereference /workspace`,
  `-R 1000:1000 --reference=/etc/passwd /workspace` and `-R 1000:1000 /etc /workspace`.
  Under GNU permutation each of those dereferences, takes root's ownership or touches a
  path outside the volume.
- The new check accepts exactly one argv. Every argv the old check accepted is now
  rejected. Its single accepted argv keeps everything the old canonical form
  `-R 1000:1000 /workspace` had (recursive, owner `1000:1000`, path `/workspace`) and adds
  `-h`, which only removes behaviour (no symlink dereference).
- Neon's fail-open shapes are rejected by plain list equality. That covers a bare `-`,
  options or operands after the owner, and an extra path.
- Worst case is a false failure, if the product later spells the same safe command
  differently (`--no-dereference`, `-hR`). A run exposes that at once.

Strictly, the new accepted set is not a subset of the old one, because the old check
rejected the safe `-h` form, which is why a change request is needed at all. It is narrower
in what it accepts (one argv instead of unboundedly many), and no unsafe argv is newly
accepted.

**Compensating check.** `tests/ci1_r2b/test_chown_argv.py` pins the same exact argv on every
chown exec of copy_in and of restore_protected, through the ci1 fake, which really runs the
chown, and pins that the owner operand is the configured `[vm].user`. All 3 pass on
1512e96. The `tests/ci1_r2` chown checks share the parser gap Neon found and stay as they
are (locked); the r2b tests are the strict ones. A live check-3 rerun runs the real GNU
`chown -h -R`.
