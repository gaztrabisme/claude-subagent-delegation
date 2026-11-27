# G1m: RR-12 re-review mediums for G7, G5 and G1f (S138; coordinator go-ahead)

Reader: the non-builder test writer and the builder. Every item is fail-closed (it can only turn a reading into "no
reading" or a smaller count, never a better one).

1. **t8 UTC date (G7).** `scripts/owner_dashboard.py` takes the UTC date of `--now`, converting any offset
   (`2026-12-03T05:00:00+09:00` is UTC date 2026-12-02). A `--now` that cannot be read is an error: exit 2 with a message,
   not a silent fallback to today.
2. **Undated hold (G7).** A hold row whose `review by` cell is empty or not an ISO date makes t8 "no reading", with a
   scorecard warning naming the hold. Today it is counted as not overdue and t8 reads a clean number.
3. **T4 trailers (G5).** `scripts/post_merge_defects.py` reads `Fixes-pkg` and `Defect-id` trailers wherever git reports
   them in the message (`git interpret-trailers --parse` semantics on the whole message, or a parse of every paragraph),
   not only the last paragraph. Every `Defect-id` on a commit counts, not only the first. A duplicate register id gives a
   warning.
4. **T5 malformed map (G5).** In `scripts/harm3_coverage.py`, a mechanism whose `paths` is missing, not a list or empty,
   or whose `covers` is not "full" or "part", or whose `merge` is missing, is never merged. It shows a `failed` entry
   naming the problem and a warning.
5. **Trip-wire with a null share (G1f, T12).** In `scripts/overhead_meter.py`, when the current or previous window's
   machinery share is null (for example, no commits), the trip-wire gives no reading: `tripped` is null, `cut_list` is [],
   and `tripwire.reason` names the cause. The owner dashboard's t12trip row shows that reason. A locked g1f test,
   `tests/g1f/test_rows.py::test_t12trip_previous_null`, pins "not tripped" for that case and changes through a
   fail-closed TCR.

Records (not code, written by M-G, reviewed with G1m's passes): the T10 calibration record re-parses the dropped Swift
finding (`tests/r6/REPORT.md:5`), has it QA-judged by Opus, rescores, and extends the README limits, so that Sonnet's P7
described 30 lines from its key is disclosed.
