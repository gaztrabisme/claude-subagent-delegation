# P3: overhead_meter counts the owner-ruling forms the decisions use (M-G, wave review 2026-11-27 P3)

`scripts/overhead_meter.py` `_owner_questions` counts `owner_answers`: the decision sections (an `## S<n>` heading added in
the window) whose text holds an owner ruling. Today its pattern (`owner_RE`, line 27) matches only
"the owner, <YYYY-MM-DD> … <quote>", and it found 0 of the 5 rulings in S96–S149.

A section counts once (at most 1 per section) when any of its lines has one of these forms:
1. "the owner, <YYYY-MM-DD>" followed later on the same line by a straight or curly double quote. This is the current form,
   unchanged.
2. "(the owner and coordinator, <YYYY-MM-DD>)", or any "(the owner and <role>, <YYYY-MM-DD>)": a decision attributed to the
   owner jointly.
3. "the owner:" or "**the owner:**" followed later on the same line by a straight or curly double quote: the owner's words quoted.

These do not count:
- "the owner may reopen …", "Waiting on the owner", "goes to the owner", "the owner's word", or "the owner" with no date and no "the owner:" form;
- a quote that comes only before "the owner, <date>" on the line (the existing locked T12 case);
- a ruling line in a section whose heading was not added in the window (existing rule).

The locked T12 tests (tests/t12, tests/rr12_t12_noread) keep passing.

The verification reading: run on this repo over S96–S149, using the window that the wave review's C1 command used
(wiki/review-wave-2026-11-27/README.md). `owner_answers` must equal the rulings found there by hand: 5. A test pins this
against a fixture copy of those five sections' ruling lines, not against the live repo.
