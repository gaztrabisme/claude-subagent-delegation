# P3b: close P3's miscount residual (M-G, 2026-11-27; S153)

`tests/p3_owner/SPEC.md` still holds. P3b tightens two of its forms and makes the reading checkable.

1. **Form 3 is anchored.** "the owner:" or "**the owner:**" counts only in one of these positions:
   - at the start of the line, after optional spaces, an optional list marker (`-`, `*`, `1.`) and optional `**`;
   - right after an opening parenthesis `(`.

   A word directly before it does not count. These do not count:
   - `Waiting on the owner: "x"`
   - `**For the owner:** "x"`
   - `Question for the owner: "keep?"`
   - `Ask the owner: is "x" ok`

   A quote must still follow later on the line.
2. **Form 2 counts only on the section's heading line** (the `## S<n>` line). A "(the owner and <role>, <date>)" in body
   prose, such as a citation of an earlier ruling, does not count.
3. **Listing.** A new optional flag, `--owner-sections-out FILE`, writes a JSON list of the S ids counted in
   `owner_answers`, in the order they appear. The main report's JSON shape and key order are unchanged; the locked T12
   tests pin them. Without the flag, nothing new is written.
4. **The verification reading is unchanged.** Over the wave window (the command quoted in P3's spec) `owner_answers` is
   still 5, and the listed sections are S96, S100, S109, S122 and S135. Over all of S1–S152, the 19 sections P3's
   reviewers found (S43, S46, S47, S48, S55, S56, S59, S63, S64, S70, S71, S72, S90, S92, S96, S100, S109, S122, S135)
   all still match. Pin this with a fixture of those sections' ruling lines.

The locked tests in tests/t12, tests/rr12_t12_noread and tests/p3_owner keep passing. If one of them conflicts with
items 1 and 2, report it as a test change request; do not edit it.
