# Round 5 rule (review findings N1, N4-1, N4-2, N4-3)

`copy_out` never removes a file from `dst` unless every change that shares its
NFC+casefold key is also applied. When any change in a fold group is refused or
fails, for any reason (outside the allowed paths, a staged symlink, over the size
cap, a name too long to write, a directory in the way, a refusal decided earlier),
every delete in that group is refused with it and `dst` keeps the old file.

The collision check compares each written path against every `dst` path that is not
being deleted, whatever happened to that path's own change (a refused change on a
baseline path still leaves the file in `dst`, so a case-variant write must not
overwrite it).

A directory swapped for a file (`p/q` becomes file `p`) follows the same intent:
the end state is either `p` written as a file, or `p/q` kept. Never neither.

Outcome-based: every test inspects `dst` and the public `CopyOutReport` only.
Staged trees that need two case-variants use the case-sensitive image (macOS) or a
plain temp dir (Linux), as in round 4. Not pinned here (follow-up): a modify of
`foo.py` beside an unchanged `Foo.py` on a `dst` that does not fold, because stating
it needs a probe of whether `dst` folds.
