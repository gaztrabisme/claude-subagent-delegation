# Round 4 rule (review finding C1)

`copy_out` must never lose or misreport a change when two paths differ only by
case or Unicode normalisation (compare with `unicodedata.normalize("NFC", p).casefold()`),
as happens on a case-insensitive, normalisation-insensitive host (APFS default).

1. A case-only rename (`foo.py` -> `Foo.py`) leaves the file in `dst` under the new name, with its content.
2. An NFC <-> NFD rename leaves the file in `dst` with its content.
3. Two staged paths that fold to the same name (both created, or one created next to
   a changed baseline path) are never both reported applied. Either `copy_out` raises
   `StagingError` with `dst` untouched, or every colliding path is in `report.refused`
   and none is in `report.applied`. (Both are accepted: the existing API reports per-path
   refusals, so refusal is the natural fit; a raise is the stricter alternative.)
4. Deletes are applied before creates and modifies: in `report.applied`, every delete precedes every write.

Collision tests need a case-sensitive staged tree (a Linux worker's), so they mount a
small case-sensitive APFS image with `hdiutil` and skip if that is unavailable.
All tests skip when the temp filesystem is case-sensitive. Public API only.
