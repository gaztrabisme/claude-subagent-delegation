"""P3b spec: form 3 question-context refusal, form 2 unchanged, section listing, 19 historical rulings (tests/p3b_owner/SPEC.md)."""

from __future__ import annotations

import json
import os

import pytest

from tests.t12._helpers import CUR, PREV, commit, entry, make_repo, out, repos_file, run

DEC = "wiki/decisions.md"
SECTION_ORDER = ["S96", "S100", "S109", "S122", "S135"]


def _repo_file(tmp_path, text: str, prior: str | None = None):
    repo = make_repo(tmp_path, "a")
    if prior is not None:
        commit(repo, {DEC: prior}, "earlier", PREV)
    commit(repo, {DEC: text}, "decisions", CUR)
    return repos_file(tmp_path, [entry("a", repo)])


def count(tmp_path, text: str, prior: str | None = None) -> int:
    return out(tmp_path, repos=_repo_file(tmp_path, text, prior))["owner_questions"]["owner_answers"]


def section(body: str, heading: str = "## S90 neutral heading") -> str:
    return f"# Decisions\n\n{heading}\n\n{body}\n"


# ---- item 1: form 3 refuses a question context -------------------------------------------------------------------

ANCHORED_POSITIVE = [
    ("line-start-plain", 'the owner: "Keep DS."'),
    ("line-start-plain-curly", "the owner: “Keep DS.”"),
    ("line-start-bold", '**the owner:** "You have full permission."'),
    ("line-start-bold-curly", "**the owner:** “You have full permission.”"),
    ("leading-spaces", '   the owner: "Keep DS."'),
    ("leading-spaces-bold", '  **the owner:** "Keep DS."'),
    ("dash-marker", '- the owner: "Sure"'),
    ("dash-marker-bold", '- **the owner:** "Sure"'),
    ("star-marker", '* the owner: "Sure"'),
    ("star-marker-bold", '* **the owner:** "Sure"'),
    ("numbered-marker", '1. the owner: "Sure" to the S52 recommendation.'),
    ("numbered-marker-bold", '2. **the owner:** "Sure"'),
    ("indented-dash", '  - the owner: "Sure"'),
    ("after-open-paren", 'Public repo (the owner: "Keep public").'),
    ("after-open-paren-bold-wrapper", '**1. Public repo (the owner: "Keep public").**'),
    ("after-open-paren-bold-the owner", 'Public repo (**the owner:** "Keep public").'),
    ("after-open-paren-curly", "Public repo (the owner: “Keep public”)."),
    ("after-sentence-s70-form", 'S47 layer 3 (event hooks) needs a one-week trial before it goes global. the owner: "Keep the trial. And'),
    ("after-sentence-plain", 'The owner said the owner: "keep it"'),
    ("after-sentence-bold", 'The owner said **the owner:** "keep it"'),
    ("after-other-word", 'Decided by the owner: "keep it"'),
]


@pytest.mark.parametrize("name,line", ANCHORED_POSITIVE, ids=[p[0] for p in ANCHORED_POSITIVE])
def test_form3_in_non_question_position_in_body_counts(tmp_path, name, line):
    assert count(tmp_path, section(f"Context.\n\n{line}\n\nMore.")) == 1


# inside a heading, only the "after (" position (or line start of the heading is impossible: it starts "## ")
HEADING_POSITIVE = [
    ("heading-after-paren", '## S90 title (the owner: "Run them")'),
    ("heading-after-paren-curly", "## S90 title (the owner: “Run them”)"),
    ("heading-after-paren-bold", '## S90 title (**the owner:** "Run them")'),
    ("heading-after-paren-mid", '## S90 title (the owner: "Run them") and more'),
    ("heading-after-title-plain", '## S90 title the owner: "Keep DS."'),
    ("heading-after-title-bold", '## S90 title **the owner:** "Keep DS."'),
    ("heading-after-title-curly", "## S90 title the owner: “Keep DS.”"),
]


@pytest.mark.parametrize("name,heading", HEADING_POSITIVE, ids=[p[0] for p in HEADING_POSITIVE])
def test_form3_inside_heading_counts(tmp_path, name, heading):
    assert count(tmp_path, section("plain body", heading=heading)) == 1


UNANCHORED_NEGATIVE = [
    ("waiting-on-the owner-colon", 'Waiting on the owner: "x"'),
    ("for-the owner-bold", '**For the owner:** "x"'),
    ("question-for-the owner", 'Question for the owner: "keep?"'),
    ("ask-the owner", 'Ask the owner: is "x" ok'),
    ("asks-the owner", 'The tool asks the owner: is "x" ok'),
    ("asked-the owner", 'We asked the owner: is "x" ok'),
    ("to-the owner", 'Passed to the owner: "x"'),
    ("on-the owner-lower", 'waiting on the owner: "x"'),
    ("on-the owner-bold", 'Waiting on **the owner:** "x"'),
    ("for-the owner-upper", 'FOR the owner: "x"'),
    ("after-list-marker-and-word", '- Waiting on the owner: "x"'),
    ("after-numbered-and-word", '1. Question for the owner: "keep?"'),
    ("no-quote-after-anchored", "the owner: keep it as it is."),
    ("no-quote-after-anchored-bold", "**the owner:** keep it as it is."),
    ("no-quote-after-paren", "Public repo (the owner: keep it)."),
    ("quote-only-before", '"quoted" then the owner: and no quote after'),
]


@pytest.mark.parametrize("name,line", UNANCHORED_NEGATIVE, ids=[n[0] for n in UNANCHORED_NEGATIVE])
def test_question_context_or_quoteless_form3_does_not_count(tmp_path, name, line):
    assert count(tmp_path, section(f"Context.\n\n{line}\n")) == 0


@pytest.mark.parametrize("line", [
    '## S90 Waiting on the owner: "x"',
    '## S90 Question for the owner: "keep?"',
    '## S90 For the owner: "x"',
])
def test_question_context_form3_in_heading_does_not_count(tmp_path, line):
    assert count(tmp_path, section("plain body", heading=line)) == 0


def test_quote_may_come_later_on_the_line_not_adjacent(tmp_path):
    assert count(tmp_path, section('the owner: words first, then a quote "x" at the end')) == 1


def test_form1_is_unchanged_anywhere_on_the_line(tmp_path):
    assert count(tmp_path, section('Waiting. Then the owner, 2026-11-26 answered "go ahead".')) == 1


def test_question_line_does_not_hide_a_later_ruling_line(tmp_path):
    body = 'Ask the owner: is "x" ok\n\n**the owner:** "yes"\n'
    assert count(tmp_path, section(body)) == 1


# ---- item 2: form 2 only on the heading line ---------------------------------------------------

@pytest.mark.parametrize("heading", [
    "## S90 title (the owner and coordinator, 2026-11-26)",
    "## S90 title (the owner and manager, 2026-11-26)",
    "## S90 title (the owner and M-G, 2026-11-27)",
])
def test_form2_on_heading_counts(tmp_path, heading):
    assert count(tmp_path, section("plain body", heading=heading)) == 1


@pytest.mark.parametrize("line", [
    "Decided together (the owner and coordinator, 2026-11-26).",
    "As ruled earlier (the owner and coordinator, 2026-11-26), the order stays.",
    "- see S90 (the owner and manager, 2026-11-26)",
    "(the owner and M-G, 2026-11-27)",
])
def test_form2_in_body_prose_still_counts_as_in_p3(tmp_path, line):
    assert count(tmp_path, section(f"Context.\n\n{line}\n\nMore.")) == 1


def test_form2_body_citation_counts_and_is_listed(tmp_path):
    text = (
        "# D\n\n## S95 neutral (M-D, 2026-11-26)\n\n"
        "Follows S90 (the owner and coordinator, 2026-11-26).\n\n"
        '## S96 ruled (the owner and coordinator, 2026-11-26)\n\nplain\n'
    )
    target = tmp_path / "sections.json"
    d = out(tmp_path, "--owner-sections-out", str(target), repos=_repo_file(tmp_path, text))
    assert d["owner_questions"]["owner_answers"] == 2
    assert json.loads(target.read_text(encoding="utf-8")) == ["S95", "S96"]


def test_form2_heading_in_section_not_added_in_window_does_not_count(tmp_path):
    prior = "# D\n\n## S80 old\n\ntext\n"
    now = "# D\n\n## S80 old (the owner and coordinator, 2026-11-26)\n\ntext\n"
    assert count(tmp_path, now, prior=prior) == 0


# ---- item 3: --owner-sections-out ---------------------------------------------------------------

LISTING_TEXT = (
    "# Decisions\n\n"
    '## S93 first\n\n**the owner:** "one"\n\n**the owner:** "two"\n\n'
    "## S94 none\n\nno ruling here. the owner may reopen it. Waiting on the owner.\n\n"
    "## S95 heading ruling (the owner and coordinator, 2026-11-26)\n\nbody\n\n"
    "## S96 body form2 only\n\nsee (the owner and coordinator, 2026-11-26)\n\n"
    '## S97 question context\n\nAsk the owner: is "x" ok\n\n'
    '## S98 form1\n\nthe owner, 2026-11-27 said "ok"\n'
)
LISTING_EXPECTED = ["S93", "S95", "S96", "S98"]


def test_flag_writes_exactly_the_counted_ids_in_order(tmp_path):
    rf = _repo_file(tmp_path, LISTING_TEXT)
    target = tmp_path / "sections.json"
    d = out(tmp_path, "--owner-sections-out", str(target), repos=rf)
    assert d["owner_questions"]["owner_answers"] == 4
    assert json.loads(target.read_text(encoding="utf-8")) == LISTING_EXPECTED


def test_flag_listing_length_equals_owner_answers(tmp_path):
    rf = _repo_file(tmp_path, LISTING_TEXT)
    target = tmp_path / "sections.json"
    d = out(tmp_path, "--owner-sections-out", str(target), repos=rf)
    assert len(json.loads(target.read_text(encoding="utf-8"))) == d["owner_questions"]["owner_answers"]


def test_flag_listing_is_empty_list_when_nothing_counts(tmp_path):
    rf = _repo_file(tmp_path, section("No ruling here. Waiting on the owner."))
    target = tmp_path / "sections.json"
    out(tmp_path, "--owner-sections-out", str(target), repos=rf)
    assert json.loads(target.read_text(encoding="utf-8")) == []


def test_flag_listing_order_is_appearance_order_not_sorted(tmp_path):
    text = (
        "# D\n\n"
        '## S120 a\n\n**the owner:** "x"\n\n'
        '## S9 b\n\n**the owner:** "y"\n\n'
        '## S100 c\n\n**the owner:** "z"\n'
    )
    target = tmp_path / "sections.json"
    out(tmp_path, "--owner-sections-out", str(target), repos=_repo_file(tmp_path, text))
    assert json.loads(target.read_text(encoding="utf-8")) == ["S120", "S9", "S100"]


def test_s90_and_s90b_headings_each_list_their_own_id(tmp_path):
    text = (
        "# D\n\n"
        '## S90 first\n\n**the owner:** "x"\n\n'
        '## S90b second\n\n**the owner:** "y"\n\n'
        "## S91 none\n\nnothing\n"
    )
    target = tmp_path / "sections.json"
    d = out(tmp_path, "--owner-sections-out", str(target), repos=_repo_file(tmp_path, text))
    listing = json.loads(target.read_text(encoding="utf-8"))
    assert d["owner_questions"]["owner_answers"] == 2
    assert listing == ["S90", "S90b"]
    assert listing.count("S90") == 1


def test_without_flag_no_extra_file_appears(tmp_path):
    rf = _repo_file(tmp_path, LISTING_TEXT)
    before = set(os.listdir(tmp_path))
    out(tmp_path, repos=rf)
    assert set(os.listdir(tmp_path)) == before


def test_flag_adds_only_the_named_file(tmp_path):
    rf = _repo_file(tmp_path, LISTING_TEXT)
    before = set(os.listdir(tmp_path))
    out(tmp_path, "--owner-sections-out", str(tmp_path / "sections.json"), repos=rf)
    assert set(os.listdir(tmp_path)) - before == {"sections.json"}


def test_main_json_key_order_is_unchanged_by_the_flag(tmp_path):
    rf = _repo_file(tmp_path, LISTING_TEXT)
    plain = run(tmp_path, repos=rf)
    flagged = run(tmp_path, "--owner-sections-out", str(tmp_path / "s.json"), repos=rf)
    assert plain.returncode == 0 and flagged.returncode == 0
    a, b = json.loads(plain.stdout), json.loads(flagged.stdout)
    assert list(a) == list(b)
    assert list(a["owner_questions"]) == ["waiting_rows_added", "owner_answers", "total"]
    assert list(b["owner_questions"]) == ["waiting_rows_added", "owner_answers", "total"]
    assert a == b


def test_stdout_is_identical_with_and_without_the_flag(tmp_path):
    rf = _repo_file(tmp_path, LISTING_TEXT)
    plain = run(tmp_path, repos=rf)
    flagged = run(tmp_path, "--owner-sections-out", str(tmp_path / "s.json"), repos=rf)
    assert plain.stdout == flagged.stdout


# ---- item 4: the verification reading ------------------------------------------------------------


# Ruling lines copied verbatim from wiki/decisions.md: for each of the 19 sections P3's reviewers found,
# its heading line and every line the P3 pattern matched. (S70 is a mid-line "the owner:" after a sentence.)
REAL_RULINGS = {
    'S43': ('## S43 — Improvement becomes a third standing function; playbook pilot approved (the owner, 2026-11-25)', [
        'the owner: "Yes" to adding Improvement to Weave\'s mandatory functions (beside Quality Assurance and Resource',
    ]),
    'S46': ('## S46 — DeepSeek sign-in kept (the owner, 2026-11-25)', [
        'the owner: "Keep DS." No rotation after the S44 bypass sweep, which saw a listing of `~/.dsh` (names and modes) and',
    ]),
    'S47': ('## S47 — Weave goes global as a modular playbook, quality first (the owner, 2026-11-25)', [
        'the owner: "Let\'s do it with quality as paramount". Scope added to the pilot (S43), in three layers:',
    ]),
    'S48': ('## S48 — Lesson from the owner: cause versus root cause (the owner, 2026-11-25)', [
        'the owner: "Cause vs root cause. One is a hypothesis, another is verified and with cost. They get fed back into the loop."',
    ]),
    'S55': ('## S55 — Codex held to the reset; MoSCoW into Weave (the owner, 2026-11-25)', [
        '1. the owner: "Sure" to the S52 recommendation. Codex stays held until its window resets on 2026-12-24, including R1a\'s A15',
        '2. the owner: MoSCoW "sure, as a way to prioritise items". It goes into Weave as a prioritisation method (wave scope:',
    ]),
    'S56': ("## S56 — G3 decided by the coordinator on the owner's delegation; $100 and dashboard approved (the owner, 2026-11-25)", [
        'the owner: "Ok to 2 and 3. And I delegate 1 to you."',
    ]),
    'S59': ('## S59 — Target-state design commissioned (the owner, 2026-11-25)', [
        'the owner: "Ok" to commissioning a target-state design for the operating system as a whole: the end goal as setpoints, three',
    ]),
    'S63': ('## S63 — AIND kit skipped for now (the owner, 2026-11-25)', [
        'the owner: "let\'s skip it and focus on building up the system first." Not evaluated. It can be reopened if the owner provides the bundle.',
    ]),
    'S64': ('## S64 — Pre-dispatch envelope check approved (the owner, 2026-11-25)', [
        'the owner: "Yes". New package **E1**: before a run starts, the tool checks whether it would cross the lane\'s usage envelope or',
    ]),
    'S70': ("## S70 — S47's one-week hook trial is kept; the plan to tomorrow afternoon (the owner, 2026-11-25 22:10)", [
        'S47 layer 3 (event hooks) needs a one-week trial on a second project before it goes global. the owner: "Keep the trial. And',
    ]),
    'S71': ('## S71 — the owner delegates everything while he is away; what the coordinator takes and what it holds back (the owner, 2026-11-25 22:20)', [
        'the owner: "I delegate to you all." The coordinator takes every decision except these four, and records each call here:',
    ]),
    'S72': ('## S72 — The heart is 真 善 忍; the loop lines and the target state approved by delegation (the owner, 2026-11-25 22:25)', [
        'the owner: "The heart would just be Zhen - Shan - Ren in Chinese please. The rest for you to decide."',
    ]),
    'S90': ('## S90 — Test changes are settled by the system, not by the owner; W5 applied (the owner and coordinator, 2026-11-26)', [
        '**the owner, 2026-11-26**, on being asked W5: "moving forward you shouldn\'t ask me this type of question. Instead you should',
    ]),
    'S92': ('## S92 — The owner talks at the highest level only; reserved items get the safe default (the owner and coordinator, 2026-11-26)', [
        'the owner, 2026-11-26: "Like I said reference the charter, I would just discuss highest level with you. On Toyota Kata I',
    ]),
    'S96': ('## S96 — Owner go-ahead to close the open items; three managers (the owner and coordinator, 2026-11-26)', [
        '**the owner:** "You have full permission to run and develop as you see fit, like before, to close all the items if necessary." This also settles the order question: the durable graph is built now, beside the refactor, instead of after it (changes S33 decision 1).',
    ]),
    'S100': ('## S100 — Gemini (Neon or Hydrogen) reopened as the second reviewer family (the owner and coordinator, 2026-11-26)', [
        '**the owner:** "Use Gemini Neon or Hydrogen", in answer to S99\'s hold on merges for want of a second calibrated family.',
    ]),
    'S109': ('## S109 — When lanes run short, use Claude; RR-A split around the classifier refusal (the owner and coordinator, 2026-11-27)', [
        '**the owner:** "If limited in lane choice due to out of usage then use your own."',
    ]),
    'S122': ("## S122 — 2026-11-27: the owner's rulings on the public repo and on Fable reviews", [
        '**1. Public repo (the owner: "Keep public, keep everything sensitive out" and "Stop adding and wipe").**',
        '**2. Reviews (the owner: "Run Fable 5.2 to review").** This loosens the two-family review rule, by his decision. For',
    ]),
    'S135': ('## S135 — 2026-11-27: public repo deleted and recreated; the wipe is complete (the owner: "Run them")', [
    ]),
}


def build(ids: list[str], extra: dict[str, str] | None = None) -> str:
    parts = ["# Decisions\n"]
    for s in ids:
        heading, lines = REAL_RULINGS[s]
        parts.append(heading + "\n\n" + "\n\n".join(lines) + "\n")
    for heading, body in (extra or {}).items():
        parts.append(f"{heading}\n\n{body}\n")
    return "\n".join(parts)


NEUTRAL = {
    "## S97 — Scale gate passes on real lanes (M-D, 2026-11-26)": "No owner ruling in this section.",
    "## S130 — a section with no ruling": "the owner may reopen this with one word. Waiting on the owner. This goes to the owner.",
    "## S149 — G1t merged (M-G, 2026-11-27)": "No owner ruling in this section.",
}


def test_wave_window_fixture_counts_five(tmp_path):
    assert count(tmp_path, build(SECTION_ORDER, NEUTRAL)) == 5


def test_wave_window_fixture_lists_the_five_sections(tmp_path):
    target = tmp_path / "sections.json"
    rf = _repo_file(tmp_path, build(SECTION_ORDER, NEUTRAL))
    d = out(tmp_path, "--owner-sections-out", str(target), repos=rf)
    assert d["owner_questions"]["owner_answers"] == 5
    assert json.loads(target.read_text(encoding="utf-8")) == SECTION_ORDER


def test_wave_window_fixture_neutral_sections_interleaved_keep_the_order(tmp_path):
    text = "# Decisions\n"
    for i, s in enumerate(SECTION_ORDER):
        h, ls = REAL_RULINGS[s]
        text += "\n" + h + "\n\n" + "\n\n".join(ls) + "\n"
        text += f"\n## S{300 + i} filler\n\nNothing here. Waiting on the owner.\n"
    target = tmp_path / "sections.json"
    out(tmp_path, "--owner-sections-out", str(target), repos=_repo_file(tmp_path, text))
    assert json.loads(target.read_text(encoding="utf-8")) == SECTION_ORDER


HISTORICAL = list(REAL_RULINGS)


def test_historical_fixture_has_the_19_sections():
    assert HISTORICAL == ["S43", "S46", "S47", "S48", "S55", "S56", "S59", "S63", "S64", "S70", "S71", "S72",
                          "S90", "S92", "S96", "S100", "S109", "S122", "S135"]


@pytest.mark.parametrize("sid", HISTORICAL)
def test_each_historical_section_still_matches(tmp_path, sid):
    assert count(tmp_path, build([sid])) == 1, f"{sid} no longer counts"


def test_all_19_historical_sections_count_nineteen_and_list_in_order(tmp_path):
    target = tmp_path / "sections.json"
    rf = _repo_file(tmp_path, build(HISTORICAL))
    d = out(tmp_path, "--owner-sections-out", str(target), repos=rf)
    assert d["owner_questions"]["owner_answers"] == 19
    assert json.loads(target.read_text(encoding="utf-8")) == HISTORICAL
