"""P3 spec: overhead_meter counts the owner-ruling forms the decisions use (tests/p3_owner/SPEC.md)."""

from __future__ import annotations

import pytest

from tests.t12._helpers import CUR, PREV, commit, entry, make_repo, out, repos_file

DEC = "wiki/decisions.md"


def count(tmp_path, text: str, prior: str | None = None) -> int:
    repo = make_repo(tmp_path, "a")
    if prior is not None:
        commit(repo, {DEC: prior}, "earlier", PREV)
    commit(repo, {DEC: text}, "decisions", CUR)
    d = out(tmp_path, repos=repos_file(tmp_path, [entry("a", repo)]))
    return d["owner_questions"]["owner_answers"]


def section(body: str, heading: str = "## S90 neutral heading") -> str:
    return f"# Decisions\n\n{heading}\n\n{body}\n"


# ---- positives -----------------------------------------------------------------------------

POSITIVE = [
    # form 1 (unchanged): "the owner, <date>" then a quote
    ("form1-straight", 'the owner, 2026-11-26 answered "go ahead"'),
    ("form1-curly", "the owner, 2026-11-26 answered “go ahead”"),
    # form 2: "(the owner and <role>, <date>)"
    ("form2-coordinator", "Decided together (the owner and coordinator, 2026-11-26)."),
    ("form2-other-role", "Decided together (the owner and manager, 2026-11-26)."),
    ("form2-role-with-hyphen", "Decided together (the owner and M-G, 2026-11-27)."),
    # form 3: "the owner:" / "**the owner:**" then a quote
    ("form3-plain-straight", 'the owner: "Keep DS."'),
    ("form3-plain-curly", "the owner: “Keep DS.”"),
    ("form3-bold-straight", '**the owner:** "You have full permission."'),
    ("form3-bold-curly", "**the owner:** “You have full permission.”"),
    ("form3-inline-parenthesis", '**1. Public repo (the owner: "Keep public").**'),
    ("form3-numbered-list", '1. the owner: "Sure" to the S52 recommendation.'),
]


@pytest.mark.parametrize("name,line", POSITIVE, ids=[p[0] for p in POSITIVE])
def test_ruling_line_in_body_counts(tmp_path, name, line):
    assert count(tmp_path, section(f"Context.\n\n{line}\n\nMore text.")) == 1


@pytest.mark.parametrize("name,line", POSITIVE, ids=[p[0] for p in POSITIVE])
def test_ruling_line_in_heading_counts(tmp_path, name, line):
    assert count(tmp_path, section("plain body", heading=f"## S90 title {line}")) == 1


# ---- one count per section ----------------------------------------------------------------

def test_several_ruling_lines_in_one_section_count_once(tmp_path):
    body = (
        'the owner, 2026-11-26 answered "go"\n\n'
        '**the owner:** "also this"\n\n'
        'the owner: "and this"\n\n'
        "(the owner and coordinator, 2026-11-26)\n"
    )
    assert count(tmp_path, section(body, heading="## S90 x (the owner and coordinator, 2026-11-26)")) == 1


def test_one_count_per_section_across_sections(tmp_path):
    text = (
        "# Decisions\n\n"
        '## S90 a\n\n**the owner:** "one"\n\n**the owner:** "two"\n\n'
        "## S91 b\n\nno ruling here\n\n"
        '## S92 c (the owner and coordinator, 2026-11-26)\n\nthe owner: "x"\n\n'
        "## S93 d\n\n"
        'the owner, 2026-11-27 said "ok"\n'
    )
    assert count(tmp_path, text) == 3


# ---- negatives ----------------------------------------------------------------------------

NEGATIVE = [
    ("may-reopen", "the owner may reopen this with one word."),
    ("may-reopen-quoted", 'the owner may reopen it with "one word".'),
    ("waiting-on-the owner", "Waiting on the owner"),
    ("waiting-on-the owner-quoted", 'Waiting on the owner for the "go".'),
    ("goes-to-the owner", "This goes to the owner."),
    ("goes-to-the owner-quoted", 'This goes to the owner as a "question".'),
    ("owners-word", "the owner's word on it is final."),
    ("owners-word-quoted", 'the owner\'s word: "final".'),
    ("bare-the owner", "the owner decided this earlier."),
    ("bare-the owner-quoted", 'the owner decided this "earlier".'),
    ("the owner-no-date-no-colon", 'the owner said "yes".'),
    ("quote-before-only", '"quoted" before, then the owner, 2026-11-25 and no quote after'),
    ("quote-before-only-curly", "“quoted” before, then the owner, 2026-11-25 and no quote after"),
    ("quote-before-the owner-colon", '"quoted" before, then the owner: and no quote after'),
    ("the owner-colon-no-quote", "the owner: keep it as it is."),
    ("bold-the owner-colon-no-quote", "**the owner:** keep it as it is."),
    ("the owner-and-no-date", "(the owner and coordinator)"),
    ("the owner-and-bad-date", "(the owner and coordinator, soon)"),
    ("the owner-and-no-parentheses-no-quote", "the owner and coordinator, 2026-11-26 agreed."),
]


@pytest.mark.parametrize("name,line", NEGATIVE, ids=[n[0] for n in NEGATIVE])
def test_non_ruling_lines_do_not_count(tmp_path, name, line):
    assert count(tmp_path, section(f"Context.\n\n{line}\n")) == 0


def test_locked_s92_case_quote_before_owner_date_is_not_a_ruling(tmp_path):
    text = "# Decisions\n\n## S92 third\n\n\"quoted\" before, then the owner, 2026-11-25 and no quote after\n\n"
    assert count(tmp_path, text) == 0


def test_ruling_line_in_section_whose_heading_was_not_added_in_window_does_not_count(tmp_path):
    prior = "# D\n\n## S80 old\n\ntext\n"
    now = ('# D\n\n## S80 old\n\ntext\n**the owner:** "added later"\n(the owner and coordinator, 2026-11-26)\n'
           'the owner, 2026-11-26 said "ok"\n')
    assert count(tmp_path, now, prior=prior) == 0


def test_ruling_line_in_non_s_heading_does_not_count(tmp_path):
    text = '# D\n\n## Notes\n\n**the owner:** "not an S heading"\n(the owner and coordinator, 2026-11-26)\n'
    assert count(tmp_path, text) == 0


# ---- fixture: the real rulings of S96-S149 ---------------------------------------------------
# Verbatim ruling lines from wiki/decisions.md (S96 to S149), each under its real heading, plus
# neighbouring sections without a ruling. The spec reading says owner_answers must be 5.

REAL_FIXTURE = '''# Decisions

## S96 — Owner go-ahead to close the open items; three managers (the owner and coordinator, 2026-11-26)

**the owner:** "You have full permission to run and develop as you see fit, like before, to close all the items if necessary." This also settles the order question: the durable graph is built now, beside the refactor, instead of after it (changes S33 decision 1).

## S97 — Scale gate passes on real lanes; Temporal stays the durable layer (M-D, 2026-11-26)

No owner ruling in this section.

## S100 — Gemini (Neon or Hydrogen) reopened as the second reviewer family (the owner and coordinator, 2026-11-26)

**the owner:** "Use Gemini Neon or Hydrogen", in answer to S99's hold on merges for want of a second calibrated family.

## S109 — When lanes run short, use Claude; RR-A split around the classifier refusal (the owner and coordinator, 2026-11-27)

**the owner:** "If limited in lane choice due to out of usage then use your own."

## S122 — 2026-11-27: the owner's rulings on the public repo and on Fable reviews

**1. Public repo (the owner: "Keep public, keep everything sensitive out" and "Stop adding and wipe").**

**2. Reviews (the owner: "Run Fable 5.2 to review").** This loosens the two-family review rule, by his decision.

## S130 — a section with no ruling

the owner may reopen this with one word. Waiting on the owner. This goes to the owner.

## S135 — 2026-11-27: public repo deleted and recreated; the wipe is complete (the owner: "Run them")

The wipe finished.

## S149 — G1t merged: one validated reader for cost numbers (countermeasure) (M-G, 2026-11-27)

No owner ruling in this section.
'''


def test_five_real_rulings_of_s96_to_s149_count_five(tmp_path):
    assert count(tmp_path, REAL_FIXTURE) == 5
