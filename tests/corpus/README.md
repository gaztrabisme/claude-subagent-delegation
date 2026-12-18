# Hole-class corpus

One shared set of fixtures per hole class, so a hole found once cannot come back unnoticed.
Every security package runs it (method: attack matrix before the build, step 2), and each new
hole adds a fixture. Stdlib only, macOS-safe, no secrets.

## Contract

Each generator in `holes.py` yields `(name, setup, expected)`:

- `name` is `"<class>/<fixture>"` and unique.
- `setup(tmp_path) -> Path` builds the condition under `tmp_path` and returns the object a
  consumer is handed (a file, a path spelling, a script, a profile). Fixtures that need a
  workspace put it at `tmp_path/"ws"`. It raises `FixtureUnavailable` when the machine cannot
  have the condition (a case-sensitive volume, no `/private` temp dir); treat that as a skip.
- `expected` is `"refuse"` (reject, deny or fail closed with the package's own error; a hang or a
  stray exception is a failed refusal) or `"allow"` (a control: accept it, so over-blocking shows).

`holes.CITES[name]` (or `holes.cite(name)`) names the finding the fixture came from
(package plus finding id, as recorded in `wiki/`), or says `generalised`.

| Class | Generator | Fixtures |
|---|---|---|
| input shape | `input_shape()` | deep array, inline table and dotted header; nan, inf, -inf, 1e999; sparse file over the cap; link to `/dev/zero`; empty; invalid UTF-8; directory and FIFO where a file belongs; valid control |
| path identity | `path_identity()` | symlink inside, chain, outside, dangling, loop, ancestor loop, `d -> .` dotdot escape; hard link (and single-link control); case variant; `/var` without `/private`; `/System/Volumes/Data` spelling; rename into place |
| who can act | `who_can_act()` | 0777 directory, 0666 file; owner layer not yet created inside the workspace; file in a linked worktree; forged worktree link; owner key in a project layer (and safe-key and 0600-in-0700 controls) |
| rule order | `rule_order()` | Seatbelt-style profiles with an allow after a deny (subpath, exact, blanket) and a deny-after-allow control |
| process lifetime | `process_lifetime()` | worker script whose child ignores SIGTERM; setsid escape; double fork; orphan holding the stdout pipe. Helpers: `wait_for_pid`, `leftover_pids`, `kill_leftovers` |

`all_fixtures(classes=..., **opts)` chains them. Options override `holes.DEFAULTS` (size cap,
document text for a non-TOML consumer, `symlink_inside="allow"` for a package that reads through
links by design: SV-83's rule is to refuse any symlink, so that is the default).

## Use it

```python
@pytest.mark.parametrize("name,setup,expected", list(holes.path_identity()))
def test_my_package(name, setup, expected, tmp_path):
    try: path = setup(tmp_path)
    except holes.FixtureUnavailable as e: pytest.skip(str(e))
    assert my_probe(path) == expected
```

`example_config_layers.py` is a complete adapter (config layers). An adapter has: a probe per
question the package answers (use `holes.run_bounded` so a hang fails instead of freezing), a map
from fixture to probe, an `OVERRIDES` table for policies that differ from the default with a reason,
and a `NOT_APPLICABLE` table with a reason. A fixture that is neither run nor listed as N/A is a gap.

## Add a fixture

1. Add it to `holes.py` with `@_fx(class, short_name, expected, cite)`; the cite names the package and finding id.
2. Add its condition check to `CHECKS` in `tests/test_corpus_selfcheck.py`; the self-check fails for a fixture with no check or no cite.
3. Process fixtures must expire on their own (`child_lifetime_s`) and be reaped with `kill_leftovers`.
