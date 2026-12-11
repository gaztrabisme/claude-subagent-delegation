import copy
import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "owner_conditions.py"

GOOD = {
    "id": "KIT-FIRST",
    "owner_words": "After we properly setup the kit then we resume.",
    "recorded": "2026-12-11",
    "blocks": ["v2"],
    "checks": ["true"],
    "lifted_by": None,
}


def cond(**kw):
    c = copy.deepcopy(GOOD)
    c.update(kw)
    return c


def reg(conditions, schema=1):
    return {"schema": schema, "conditions": conditions}
