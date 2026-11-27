# G1o: dashboard follow-up from the G1n reviews (coordinator go-ahead)

Reader: the non-builder test writer and the builder. Both items are fail-closed. Only `scripts/owner_dashboard.py`.

1. **m7 with a ragged hold row.** When a Holds row is skipped for a wrong cell count, the m7 "Open holds" row gives no
   reading (value null, "no reading yet") with a scorecard warning naming the row's first cell, instead of a clean count.
   An empty first cell is named as `(blank)`.
2. **Non-numeric window share.** If an `--overhead` report's `tripwire.current` or `tripwire.previous` is present but
   not a number (a string, a bool, a list, a dict), the t12trip row gives the same no reading as a null share:
   "no reading: trip-wire evaluated on a null window share", with one warning. Numbers (int or float, not bool) are
   unchanged.

Existing rows and keys otherwise keep their meaning.
