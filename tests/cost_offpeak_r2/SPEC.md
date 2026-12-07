# COST-OFFPEAK round 2: fixes after the Fable and DeepSeek reviews

Round-1 contract (`tests/cost_offpeak/SPEC.md`) stays in force and is not edited. Where
this file is stricter, this file wins (coordinator ruling). No round-1 test conflicts
with any item below (round 1 never pins an unusable `ts`, a multiplier above 1, or a
recomputed recorded price).

1. **Multiplier range.** A valid `offpeak_multiplier` is a real number (int or float, not a
   bool) with 0 < m <= 1. Anything else (above 1, NaN, inf, 0, negative, bool, string,
   None) prices the run as `provider_usd = None`, in `price_run`, `provider_costs` and
   `report.build`. 1 and 1.0 are valid; a tiny positive value is valid.
2. **Spend cap fails closed.** `lane_status._has_price` returns False for a `per_token`
   provider whose `offpeak_multiplier` is present and invalid by item 1. Its month spend
   in the lane snapshot is then `None`, never `0.0`. A valid or absent key keeps the
   lane priced (valid: the sum of recorded prices).
3. **Recorded price kept.** A run row that already carries a recorded `cost.provider_usd`
   (a number `read_amount` accepts, including 0.0) keeps it unchanged through
   `provider_costs` (direct call) and `report.build`. A row whose recorded price is
   None, or that has no `cost`, is priced by the rule.
4. **Unusable end time is peak.** A run end `ts` that is missing, None, unparsable or
   naive (an ISO string or datetime with no zone) is never priced off-peak: the flat
   (peak) price applies and the note is `"peak"`. An aware datetime, or an ISO string with
   `Z` or an offset, is converted to UTC and decided by the UTC weekday and hour. This
   holds for `price_run`, `provider_costs` (ts None) and `report.build` (record `ts`
   missing, None, garbage, naive, `Z`, offset), independent of the host timezone. An
   unusable `ts` does not rescue an invalid multiplier: that stays None.
5. `tests/cost_offpeak` is untouched and keeps passing.

Not pinned (left to the builder): `ts` of 0, negative or True passed directly to
`price_run`; `provider_costs` rows whose `ts` is a string or non-finite.
