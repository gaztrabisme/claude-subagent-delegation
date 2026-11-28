# state_allow4 acceptance spec

- SD1: Write to `<ws>/link/../.subagent/result.json` with `link` a symlink to a directory outside the workspace is DENY (the OS writes outside; a lexical normpath would call it the report file).
- SD1b: Write to `<ws>/.subagent/sub/../result.json` with `sub` a symlink (outside) is DENY.
- SD2: roles and their grants (guard context):
  - delegate worker: Registry.create_agent default (runs.py:1013): result.json, test_change_request.md.
  - loop worker: loop.py:245, same two. Prompt asks (loop.py:172-177).
  - test writer: loop.py:1186, test_writer_result.json only. Prompt asks.
  - reviewer: loop.py:1964, review/result.json, review/tests_result.json, review/goal_result.json. Prompts ask for their own review file only.
  - goal agent: mcp_server.py:224 only sets `protected`, so it keeps the default grant. No goal prompt asks for result.json.
  Assert: reviewer, test-writer and goal-agent contexts do NOT allow `.subagent/result.json` / `test_change_request.md`.
