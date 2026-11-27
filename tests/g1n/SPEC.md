# G1n: owner dashboard guards from the G1m reviews (coordinator go-ahead)

Reader: the non-builder test writer and the builder. Every item is fail-closed. Only `scripts/owner_dashboard.py`.

1. **Trip-wire guard.** If an `--overhead` report has `tripwire.tripped` false (or true) while its `tripwire.current` or
   `tripwire.previous` is null, the t12trip row gives no reading: value null, display and note
   "no reading: trip-wire evaluated on a null window share", and one dashboard warning saying so. Do not trust the bool.
2. **`--now`.** An empty `--now` (`--now ""`) exits 2 with a message, like any unreadable value. A `--now` whose UTC
   conversion overflows (year 1 or 9999 with an offset) exits 2 with a message, never a traceback.
3. **Ragged hold row.** A row in the Holds table that is skipped because its cell count is wrong makes t8 "no reading",
   with a scorecard warning naming the row (its first cell), instead of a clean count.

Existing rows and keys otherwise keep their meaning.
