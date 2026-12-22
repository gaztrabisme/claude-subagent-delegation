"""Redact provider credentials before they reach logs or runtime records."""

from __future__ import annotations

import json
import os
import re

_SECRET_PATTERNS = (
    (re.compile(r"(?i)(\bBearer\s+)[^\s,;\"']+(?:\r?\n[ \t]*[^\s,;\"']+)*"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-(?:[A-Za-z0-9_-]\s*){11,}[A-Za-z0-9_-]\b"), "[REDACTED]"),
    (re.compile(r"\bAIza(?:[0-9A-Za-z_-]\s*){19,}[0-9A-Za-z_-]\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_(?:[A-Za-z0-9]\s*){19,}[A-Za-z0-9]\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-(?:[A-Za-z0-9-]\s*){9,}[A-Za-z0-9-]\b"), "[REDACTED]"),
    (re.compile(r"\bAKIA(?:[0-9A-Z]\s*){15,}[0-9A-Z]\b"), "[REDACTED]"),
    # Google OAuth access and offline refresh tokens (v2.1 agy token-copy lane).
    (re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}"), "[REDACTED]"),
    (re.compile(r"(?<![0-9A-Za-z_-])1//0[0-9A-Za-z_-]{30,}"), "[REDACTED]"),
)


MIN_SECRET = 4  # shorter values are placeholders; replacing them would corrupt unrelated text


def secret_variants(values) -> list[str]:
    """What to replace for each secret value, longest first: the stripped value, its
    JSON-escaped form and each non-empty line of a multi-line value. Values (and lines)
    shorter than MIN_SECRET after stripping are ignored."""
    out: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        stripped = value.strip()
        if len(stripped) >= MIN_SECRET:
            out.add(stripped)
            out.add(json.dumps(stripped)[1:-1])
        for line in value.splitlines():
            if len(line.strip()) >= MIN_SECRET:
                out.add(line.strip())
                out.add(json.dumps(line.strip())[1:-1])
    return sorted(out, key=len, reverse=True)


class KeyNames(tuple):
    """Env variable names whose values are secret, plus literal secret values.

    A plain tuple of names works everywhere; `literals` carries `api_key = "..."`
    values from config, which no environment variable holds.
    """

    literals: tuple[str, ...] = ()

    def __new__(cls, names=(), literals=()):
        self = super().__new__(cls, names)
        self.literals = tuple(literals)
        return self


def redact_secrets(value: str, env_names=()) -> str:
    """Remove configured key values and common bearer/key formats from text."""
    text = str(value)
    found = {
        value.strip()
        for name in env_names
        if (value := os.environ.get(name)) and len(value.strip()) >= 4
    }
    found |= {v.strip() for v in getattr(env_names, "literals", ()) if len(v.strip()) >= 4}
    values = sorted(found, key=len, reverse=True)
    for secret in values:
        wrapped = re.compile(r"\s*".join(re.escape(char) for char in secret))
        text = wrapped.sub("[REDACTED]", text)
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text
