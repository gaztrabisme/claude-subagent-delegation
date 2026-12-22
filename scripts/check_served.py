"""Start a fresh operator MCP launcher and verify its running and pinned commit."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
from pathlib import Path

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client


async def inspect_pin(launcher: Path):
    env = {name: os.environ[name] for name in ("SUBAGENT_ENV_FILE", "SUBAGENT_SESSION_ROOT")
           if name in os.environ}
    server = StdioServerParameters(command=str(launcher.resolve(strict=True)), env=env)
    with open(os.devnull, "w") as sink:
        transport = stdio_client(server, errlog=sink)
        async with Client(transport, read_timeout_seconds=30) as client:
            response = await client.call_tool("list", {})
            if response.is_error:
                raise ValueError("MCP list failed")
            view = response.structured_content or json.loads(response.content[0].text)
            return view["served_status"], client.server_info.version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("launcher", type=Path, help="Trusted production MCP launcher")
    parser.add_argument("commit", help="Expected full commit SHA")
    parser.add_argument("--version", help="Expected MCP server version")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit):
        parser.error("Supply a full lowercase commit SHA")
    try:
        status, version = asyncio.run(inspect_pin(args.launcher))
    except Exception as exc:
        raise SystemExit(f"Fresh MCP check failed ({type(exc).__name__})") from None
    if (status.get("served") != args.commit or status.get("running") != args.commit
            or status.get("stale") is not False):
        raise SystemExit("MCP reports an unexpected or stale commit")
    if args.version and version != args.version:
        raise SystemExit("Unexpected MCP version")
    print(json.dumps({"served": args.commit, "running": args.commit,
                      "stale": False, "version": version}))


if __name__ == "__main__":
    main()
