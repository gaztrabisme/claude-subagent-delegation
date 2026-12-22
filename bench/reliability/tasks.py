"""Contracts and independent input samples for the frozen-function benchmark."""

SCRIBE = "bench/tasks/meeting-scribe/reference/scribe/"
SRC = "src/subagent/"

# Only the first input is public. Compare each remaining input with the frozen
# implementation, including exception class and return type.
TASKS = {}


def task(number, path, function, contract, inputs, support=""):
    TASKS[number] = (path, function, contract, inputs, support)


task(
    1,
    SCRIBE + "langs.py",
    "find_due",
    "Extract the first valid ISO due date using ISO_PATTERN, skipping invalid dates. "
    "Only if none is valid and meeting_date is given, resolve the first relative "
    "weekday in the selected language, including today. Return (ISO string, full "
    "matched span) or (None, None).",
    [
        '"by Friday",date(2024,2,28),"en"',
        '"by 2024-02-30 by Monday",None,"en"',
        '"月曜日まで",date(2025,4,21),"ja"',
        '"x đến thứ tư",date(2024,5,17),"vi"',
        '"By TUESDAY or by 2028-02-29",date.today(),"en"',
        '"2024-02-31, by 2026-01-01",None,"en"',
        '"by Friday",None,"en"',
    ],
    "re date timedelta MONTHS_EN WEEKDAYS RELATIVE_PATTERNS ISO_PATTERN format_date",
)
task(
    2,
    SRC + "adapter.py",
    "parse_model_limits",
    "Read the /v1/models data array or return None on malformed top-level input. "
    "Map string ids to positive integer max_model_len or fallback meta.n_ctx; "
    "use None when neither is valid. Reject bool and skip malformed entries.",
    [
        '{"data":[{"id":"a","max_model_len":32}]}',
        "{}",
        "None",
        '{"data":[{"id":"x","max_model_len":True,"meta":{"n_ctx":17}}]}',
        '{"data":[None,{"id":3},{"id":"a","meta":{"n_ctx_train":9}}]}',
        '{"data":[{"id":"a","max_model_len":8,"meta":{"n_ctx":200}},{"id":"b","meta":7}]}',
    ],
)
task(
    3,
    SRC + "amounts.py",
    "checked_sum",
    "Sum usage values through read_amount as a float; return None for any rejected "
    "part, non-finite total or iteration error. Support generators.",
    [
        '["1.5",2]',
        "[]",
        'iter([0,"4",5])',
        "[1e308,1e308]",
        "[True]",
        "None",
        '["null",1]',
        '[float("nan")]',
        "(1/i for i in [1,0])",
    ],
    "math _UNKNOWN_WORDS read_amount",
)
task(
    4,
    SRC + "config.py",
    "_merge",
    "Overlay configuration dictionaries recursively only where both values are "
    "Mappings; otherwise replace. Return a new dictionary, preserving unrelated keys.",
    [
        '{"a":1},{"b":2}',
        '{"x":{"a":[2],"b":7}},{"x":{"a":[1]}}',
        '{"a":1},{"a":{"b":2}}',
        '{"x":{"y":1}},{"x":None}',
        '{"x":{"y":{"p":1,"q":2}}},{"x":{"y":{"q":3}}}',
        "{},{}",
    ],
    "Mapping",
)

task(
    5,
    SRC + "commands/providers.py",
    "_comment_suffix",
    "Scan a TOML line returning (comment starting at # outside strings or None, "
    "still-open quote delimiter or None). Support single, double, and triple "
    "quotes spanning lines, backslash escapes only in double-quoted text. "
    "The supplied quote is the opening delimiter carried from a prior line.",
    [
        repr((line, quote))[1:-1]
        for line, quote in [
            ('name="x" # hello', None),
            ('a="#x"', None),
            ("a='it#s' # ok", None),
            ('a="""text # hi', None),
            ('more"""#done', '"""'),
            ("# after", "'''"),
            ('a="abc\\"#def"  # tail', None),
            ("just text", None),
        ]
    ],
)
task(
    6,
    SRC + "report.py",
    "_percentile",
    "Compute an interpolated numeric quantile at p in 0..1. Ignore None, convert "
    "to floats, use zero-based rank (n-1)*p. Return None if no data.",
    [
        "[1,2,3],0.5",
        "[],0.2",
        "[None,4,None],0.9",
        "[9,1,3,7],0.25",
        '["10","2"],0.75',
        "[2,8],1.0",
        "[3,1,5],0.0",
    ],
    "math",
)
task(
    7,
    SRC + "telemetry/sampler.py",
    "parse_nvidia",
    "Parse only the first nonblank nvidia-smi CSV line into GPU_FIELDS. Require "
    "the exact column count or raise ValueError. Strip whitespace, convert each "
    "cell to float, use None for nonnumeric samples.",
    [
        repr(v)
        for v in [
            "1,2,3,4,5",
            "",
            "1,2,3",
            "\n \n 0 , [N/A], ,4.5,7\n1,2,3,4,5",
            "1,2,3,4,5,6",
            "-5, 1e3, N/A,0,8",
        ]
    ],
    "GPU_FIELDS",
)
task(
    8,
    SRC + "bridge_proxy.py",
    "_usage_tokens",
    "Extract a token total from a dict. Explicit total_tokens overrides all else. "
    "Otherwise sum input_tokens and output_tokens, defaulting missing parts from "
    "prompt_tokens and completion_tokens then zero. At least one part required. "
    "Every part and total must be an integer in 0.._MAX_USAGE_TOKENS excluding bool. "
    "Invalid input returns None.",
    [
        '{"input_tokens":2,"output_tokens":9}',
        "None",
        "{}",
        '{"total_tokens":True}',
        '{"total_tokens":-5,"prompt_tokens":1}',
        '{"completion_tokens":10}',
        '{"input_tokens":0,"prompt_tokens":999,"output_tokens":19}',
        '{"prompt_tokens":1000000000,"completion_tokens":1}',
        '{"input_tokens":-1,"output_tokens":4}',
        '{"output_tokens":False}',
    ],
    "_MAX_USAGE_TOKENS",
)
task(
    9,
    SRC + "vm_build.py",
    "_logical_lines",
    "Turn a Containerfile into nonempty logical lines. Trim right-side whitespace "
    "first. Join a trailing backslash to the next physical line by replacing the "
    "backslash with a single space, preserving all other interior whitespace. "
    "Skip whole-line comments unless inside a continuation. Strip outer whitespace "
    "and keep an unterminated continuation.",
    [
        repr(v)
        for v in [
            "  FROM alpine\nRUN true\n",
            "\n # note\n",
            "RUN x\\\n   y",
            "A\\\n#continued\nEND",
            "RUN abc\\",
            " ENV a=#b ",
            "RUN a \\  \nb\\\nc",
        ]
    ],
)
task(
    10,
    SRC + "providers/codex.py",
    "_failure_messages",
    "Collect string messages, in order, from events of type error (message field) "
    "and turn.failed (error as a string or dict.message). Ignore other events and "
    "malformed fields, never infer failures from ordinary assistant text.",
    [
        '[{"type":"error","message":"wrong"}]',
        "[]",
        '[None,42,{"type":"error","message":0}]',
        '[{"type":"turn.failed","error":"a"},{"type":"turn.failed","error":{"message":"b"}}]',
        '[{"type":"turn.failed","message":"x"},{"type":"message","message":"denied"}]',
        'iter([{"type":"error","message":""},{"type":"turn.failed","error":3}])',
    ],
)
task(
    11,
    SRC + "adapter.py",
    "fold_system",
    "Remove role=system messages, normalizing their contents through _text_blocks. "
    "Move pending blocks to the next user turn, inserted after any leading tool_result "
    "blocks. Append leftover blocks to the last user turn, or to top-level system "
    "if there is no user. Normalize strings via _as_list. Preserve other entries, "
    "return the same object on no-op, otherwise work on a deep copy.",
    [
        repr({"messages": v})
        for v in [
            [{"role": "system", "content": "instructions"}, {"role": "user", "content": "hi"}],
            [],
            [None, {"role": "system", "content": "only"}],
            [{"role": "user", "content": "end"}, {"role": "system", "content": "tail"}],
            [
                {"role": "system", "content": ["a", "b"]},
                {"role": "assistant", "content": "x"},
                {
                    "role": "user",
                    "content": [{"type": "tool_result"}, {"type": "text", "text": "go"}],
                },
            ],
            [{"role": "system", "content": ""}, {"role": "assistant", "content": "text"}],
        ]
    ]
    + ['{"system":"old","messages":[{"role":"system","content":"more"}]}'],
    "copy json _text_blocks _as_list",
)
task(
    12,
    SRC + "telemetry/sampler.py",
    "parse_prometheus",
    "Decode UTF-8 metric bytes with replacement. Parse only lines starting "
    "llamacpp: split at the last space, convert value to float, remove prefix and "
    "optional labels beginning at {. Ignore malformed numbers. Last gauge wins.",
    [
        repr(v)
        for v in [
            b"llamacpp:busy 4",
            b"# comment\nother 1",
            b"llamacpp:name bad",
            b'llamacpp:a{n="3"} 1e-3\nllamacpp:b 9',
            b"llamacpp:a 4\nllamacpp:a 5",
            b"bad\xff\nllamacpp:temp -5",
        ]
    ],
)
task(
    13,
    SRC + "loop/detect.py",
    "_ini_section",
    "Extract full sections of an INI/TOML text matching header_regex via re.match "
    "on the stripped header. Any line beginning with [ after whitespace switches "
    "the state. Preserve original lines including newlines. Concatenate all matches.",
    [
        repr(v) + r',r"^\[tool\]"'
        for v in [
            "[tool]\nx=1\n[skip]\ny=1",
            "",
            "x=1\n   [tool]\n\nx=2",
            "[tool]\na\n[tool]\nb\n[other]",
            "x\n[other]\n[tool]\r\n# note\r\n",
        ]
    ],
    "re",
)
task(
    14,
    SRC + "report.py",
    "_round_passed",
    "Return a boolean verification status. A bool tests.passed wins. When missing "
    "or None, use tests.counts with strictly positive integer total and nonnegative "
    "integer failed, returning whether failed == 0. Exclude bool from counts. "
    "Any other input falls back to run_passed.",
    [
        '{"passed":True},False',
        '{"passed":False,"counts":{"total":2,"failed":0}},True',
        '{"counts":{"total":1,"failed":True}},True',
        '{"passed":None,"counts":{"total":4,"failed":2}},True',
        '{"passed":"yes","counts":{"total":4,"failed":0}},False',
        '{"counts":{"total":0,"failed":0}},False',
        "2,True",
        "None,False",
    ],
    "Mapping _ABSENT",
)
task(
    15,
    SRC + "bridge_proxy.py",
    "_extract_sse_line_usage",
    "Decode a single UTF-8 SSE line ignoring bad bytes, trim it, require "
    "case-insensitive data: prefix, then parse a JSON object. Call _usage_tokens "
    "on the first non-null usage object from top level, message, then response. "
    "Ignore invalid data by returning None.",
    [
        repr(v)
        for v in [
            b'data: {"usage":{"total_tokens":3}}',
            b"data: [DONE]",
            b'DATA: {"message":{"usage":{"input_tokens":7}}}',
            b'data: {"usage":null,"response":{"usage":{"completion_tokens":4}}}',
            b'event: {"usage":{"total_tokens":1}}',
            b"data: []",
            b'\xff data: {"usage":{"output_tokens":7}}',
        ]
    ],
    "json _usage_tokens _MAX_USAGE_TOKENS",
)
task(
    16,
    SRC + "vm.py",
    "_size_bytes",
    "Parse a positive integer count with uppercase M or G using _SIZE_RE. "
    "Return bytes using binary units, enforcing the optional inclusive maximum "
    "in bytes. Raise VmConfigError on invalid inputs.",
    [
        '"2G"',
        '"004M"',
        '"0M"',
        '"4m"',
        "None",
        "12",
        '"1G",maximum=2**30',
        '"1M",maximum=1024',
        '"1G "',
    ],
    "VmConfigError _SIZE_RE re",
)
task(
    17,
    SRC + "report.py",
    "_ts",
    'Read rec["ts"] as an epoch float from a number or timezone-aware ISO string '
    "(accept Z and offsets). Also accept aware datetime objects. Return None on "
    "missing, naive or unsupported timestamps.",
    [
        '{"ts":"2024-02-01T03:00:00Z"}',
        '{"ts":1}',
        "{}",
        '{"ts":"2020-02-30"}',
        '{"ts":"2020-01-01T20:00:00+05:30"}',
        '{"ts":"2024-12-31"}',
        '{"ts":-0.75}',
    ],
    "dt",
)
task(
    18,
    SRC + "commands/providers.py",
    "_table_path",
    "Parse one TOML table or array-table header using tomllib. Return a tuple of "
    "path components, preserving quoted dots. Descend to the first empty table "
    "including the first dict of an array. Return None for other lines or errors.",
    [
        repr(s)
        for s in [
            "[providers.cloud]",
            "x = 1",
            "[[jobs.setup]]",
            '  [providers."a.b".pricing]  # note',
            "[missing",
            "[a.b.c]",
            "",
        ]
    ],
    "tomllib",
)
task(
    19,
    SCRIBE + "timefmt.py",
    "format_timestamp",
    "Format nonnegative elapsed seconds by truncating toward zero. Output MM:SS "
    "below one hour, H:MM:SS above or equal to one hour. Do not wrap 24h.",
    ["75.9", "0", "3599.9", "3600", "60000", "86401.3", "8"],
    "format_duration",
)
task(
    20,
    SCRIBE + "merge.py",
    "merge_turns",
    "Sort segments by (start_s,end_s). Merge overlaps regardless of speaker using "
    "earlier speaker, maximum end and earlier text plus later text in square brackets "
    "separated by one space. Merge non-overlapping same_speaker turns within gap "
    "by space-concatenating text. Retain minimum confidence on merges.",
    [
        '[Segment(0,1,"a","one",1),Segment(1,2,"a","two",.7)]',
        "[]",
        '[Segment(2,3,"b","late",.5),Segment(0,4,"a","early",.9)]',
        '[Segment(0,1,None,"one",1),Segment(3,4," ","two",1)]',
        '[Segment(0,1,"a","x",1),Segment(2,3,"a","y",.8)],gap=0.5',
        '[Segment(0,1,"b","m",1),Segment(1,2,"a","n",.8)]',
    ],
    "is_unknown same_speaker",
)
