# P4a2 acceptance tests: Gemini JSON metering, repeated auth headers

Source: the two P4a reviews, `wiki/status/p4/REVIEW-P4A-qwen4.md` (LOW-1, INFO-1) and
`wiki/status/p4/REVIEW-P4A-neon.md` (findings 1 and 5), on top of `tests/p4a/SPEC.md`.

Writer: Claude Opus (tests only). These files are locked by `gates/P4A2.LOCK.txt`; a builder changes
them only through a test change request. The fixtures are the P4a ones (`tests/p4a/conftest.py`):
every socket is on 127.0.0.1 and the upstream keys are obvious fakes. No network, no secret.

No new public API. Both changes are behaviour of `BridgeProxy` in `src/subagent/bridge_proxy.py`.

## 1. JSON (non-SSE) responses meter Gemini usage (test_json_metering.py)

The Gemini route allows the query key `alt` with any value, so a worker can ask for `?alt=json` or
leave `alt` out. The upstream then answers one JSON body, and before P4a2 that body's
`usageMetadata.totalTokenCount` was never read: the request settled at its declared reservation
(`maxOutputTokens`, which the worker picks, e.g. 1) and slipped past the token cap.

- **Object body** (`{..., "usageMetadata": {"totalTokenCount": N}}`): the request settles to `N`.
- **Array body** (what `:streamGenerateContent` without `alt=sse` returns: a JSON array of chunks,
  each carrying the cumulative `usageMetadata`): the request settles to the LAST valid
  `totalTokenCount` in the array, as on the SSE path (9142, 9150, 9163 → 9163, not the sum).
  Elements without usage, or with an invalid total, after a valid one do not change it.
- **Bounds**, identical to the SSE path: a total counts only if it is an `int`, not a `bool`, and
  `0 <= N <= 10**9` (both ends inclusive). A string, bool, negative, `10**9 + 1`, `10**12`, `null`,
  float or list total is ignored; so is a `usageMetadata` that is not an object. With nothing valid
  the reservation stands (2048 in the tests).
- **The cap sees it**: after a JSON response reports 50000 for a request that reserved 1, a following
  request reserving 20000 under a 60000 cap gets 429 and reaches nothing.
- Each request adds its own total (120 + 260 = 380).
- **Anthropic JSON usage is unchanged** (`usage.input_tokens + usage.output_tokens`, 30 + 25 = 55),
  on the Anthropic route with the option off or `x-api-key`, and on the Gemini route.

### Pinned choice: both shapes in one object add

If one JSON object carries both a valid Anthropic `usage` and a valid `usageMetadata.totalTokenCount`,
the request settles to their SUM (55 + 9163). This is the stricter reading (it never counts less than
either alone, so it cannot under-meter) and the consistent one (the SSE path already returns
`sse_usage + gemini_last`). If only one of the two is valid, that one counts; if neither is, the
reservation stands. No real provider sends both shapes; the overcount is a false 429 at worst.

### Not pinned

- An array whose valid totals go down (non-monotonic); real Gemini totals only rise.
- Anthropic `usage` inside array elements, or both shapes in an array.
- A `usageMetadata` without `totalTokenCount` but with part counts (no fallback arithmetic, as on SSE).
- Whether a sum of two in-bound shapes above `10**9` is clamped.
- Refusing `alt` values other than `sse` at the route (the allowlist has no value matching); metering
  closes the evasion instead.

## 2. Repeated X-Slot-Token or Authorization is 403 (test_repeated_headers.py)

Before P4a2 both headers were read with `.get()`, which returns the first copy, so a repeat was
accepted. The api-key header branch already refused a repeat (`len(values) != 1`); the other two now
match it. Header names are matched case-insensitively, so `X-Slot-Token` + `x-slot-token` is a repeat.

- `X-Slot-Token` appearing more than once → 403, nothing forwarded, no token counted, even when every
  copy is the right token; also right + wrong, right + empty, three copies. This holds with the
  api-key option off, `x-goog-api-key` or `x-api-key`, and with `bearer_auth` on or off.
- `Authorization` appearing more than once when `bearer_auth` is on → 403 in the same way (right twice,
  right + wrong, right + empty, mixed-case names), on the Gemini route with every option value and on
  the Claude path (`/v1/messages`).
- A repeated header is not rescued by a right credential later in the P4a order: repeated
  `X-Slot-Token` + right Bearer → 403; repeated `X-Slot-Token` or repeated `Authorization` + right
  api-key header → 403.
- Each case also shows the same proxy still accepts one copy (200). One `X-Slot-Token` plus one
  `Authorization` is not a repeat and still works (X-Slot-Token decides, as in P4a).

### Not pinned

- A repeated `Authorization` when `bearer_auth` is off (that header is not a credential then).
- Duplicate copies of other headers.

## Test change requests against older suites

None needed. The locked bridge suites (`tests/p1b_bridge_proxy*`, `tests/p2_isolation*`,
`tests/bridge1`, `tests/p4a`, `tests/p3_bind*`) were searched and run against a prototype of this
change; none sends a repeated `X-Slot-Token` or `Authorization` and expects success.

## Running

```sh
uv run pytest -q tests/p4a2
```
