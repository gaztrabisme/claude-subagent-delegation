# Review a delivery

Use the MCP `review` tool after a container delegation finishes, in the
same running server. Add `family = "deepseek"` to the existing
`[providers.deepseek]` table and, for a reviewer running Qwen, set
`family = "qwen"` and `roles = ["reviewer"]` in its provider table.
Keep each provider's existing driver, endpoint, default model and credentials.
Use family labels for the models they actually serve. These labels come from
the owner's configuration and cannot attest to the identity of a remote endpoint.

For a reviewer named `omlx`, call `review` with these arguments.

```json
{"run_id": "run-id-from-delegate", "provider": "omlx", "timeout": 180}
```

The tool waits for a bounded review with fallback disabled. The reviewer's
container sees the staged workspace with private verifier files withheld.
The server checks the delivered file hashes before dispatch, on the staged
snapshot and when validating citations. It discards the reviewer's volume
without copying changes out. The reviewer reads the delivered files, so it
can also flag a pre-existing problem in a file the worker touched. Compare
the cited lines against the original version before attributing a defect to
the worker. The review does not establish who introduced it.

## Interpret the result

- `status="reviewed"` means the server validated structured findings, exact
  line numbers and quotes for every delivered file. `evidence_verified`
  checks those citations. You still need to judge the reviewer's reasoning.
- A finding with `kind="issue"` produces `verdict="changes_requested"`.
  `approved=true` requires both a passing verdict and a verified original run.
- `status="invalid"` means the response or its citations failed validation.
  `status="unavailable"` means the review could not run to completion or
  the input was ineligible. Inspect `reason`. Neither outcome grants approval.

Use default models with distinct configured families. A review requires
1–32 delivered regular UTF-8 text files totaling at most 512 KiB. Deletions,
renames involving a removed path, binary caches and files changed since
delivery are ineligible. Keep generated caches out of the delivery. For
pytest, use `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q` and put
`addopts = -p no:cacheprovider` under `[pytest]` in the project's `pytest.ini`.
Reviewing a recovered completion file after a server restart is unsupported.
