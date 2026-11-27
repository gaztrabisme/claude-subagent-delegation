
Red/green on the current head (19db29b): 2 red (F1; F2 pass case), 19 green. The F2
"fails" cases are green today because the old list still forbids max_tokens outright;
they guard against loosening the check too far once the fix lands. The `thinking` and
`reasoning_effort` variants are green today for the same reason, not because the check
knows those fields; after the fix they must fail on the field itself.
