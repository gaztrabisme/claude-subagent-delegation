# P3b: close P3's miscount residual (M-G, 2026-11-27; S153; revised before lock after the test writer's findings)

`tests/p3_owner/SPEC.md` still holds, and its locked tests keep passing. P3b narrows one form and makes the reading
checkable.

1. **Form 3 refuses a question context.** "the owner:" or "**the owner:**" does not count when the word directly before it
   (ignoring `**` and one space, case-insensitive) is `on`, `for`, `to`, `ask`, `asks` or `asked`. These do not
   count:
   - `Waiting on the owner: "x"`
   - `**For the owner:** "x"`
   - `Question for the owner: "keep?"`
   - `Ask the owner: is "x" ok`

   Every other position counts as in P3:
   - start of line, or after a list marker;
   - after `(`;
   - after a sentence, as in S70's `… . the owner: "Keep the trial …"`;
   - after a heading title, as in the locked p3_owner heading cases.

   A quote must still follow later on the line.
2. **Form 2 is unchanged from P3.** It counts in a heading or in the body. A body citation of an earlier ruling is a
   known over-count. Item 3 makes it visible, and the wave review checks the listing.
3. **Listing.** A new optional flag, `--owner-sections-out FILE`, writes a JSON list of the S ids counted in
   `owner_answers`, one entry per counted heading, in the order they appear. The main report's JSON shape and key order
   are unchanged; the locked T12 tests pin them. Without the flag, nothing new is written.
4. **Verification reading.**
   - Over the wave window (the command quoted in P3's spec), `owner_answers` is 5 and the listing is S96, S100, S109,
     S122, S135.
   - All 19 historical sections P3's reviewers found still match (S43, S46, S47, S48, S55, S56, S59, S63, S64, S70,
     S71, S72, S90, S92, S96, S100, S109, S122, S135).

   A fixture of their ruling lines pins this.
5. **Suffixed ids (coordinator).** A heading such as `## S90b` has the id `S90b`, not `S90`.
   - It lists its own id in the listing.
   - It counts as its own section in `owner_answers`. When `S90` and `S90b` are both added in the window and both carry
     a ruling, the count is 2.
   - The listing holds `S90` once and `S90b` once, never `S90` twice.
