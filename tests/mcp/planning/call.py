"""One call of one tool of a held world (``docs/work/M10-9.md`` decision 4).

``python -m tests.mcp.planning.call DIR tools`` prints what the server says of itself and of its
tools. ``python -m tests.mcp.planning.call DIR search '{"query": "..."}'`` makes one call and
prints the answer. ``DIR`` is the directory of ``python -m tests.mcp.planning.hold``."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from tests.mcp.planning.client import client, connected


def held(directory: Path) -> tuple[str, str]:
    """The address and the token of the world held in ``directory``."""
    url, token = ((directory / name).read_text().strip() for name in ("url", "token"))
    return url, token


async def described(url: str, token: str) -> str:
    async with client(url, token) as mcp:
        tools = (await mcp.list_tools()).tools
        parts = [mcp.instructions or ""]
        for tool in tools:
            schema = json.dumps(tool.input_schema, ensure_ascii=False)
            parts.append(f"## {tool.name}\n\n{tool.description}\n\nArguments: {schema}")
    return "\n\n".join(parts)


async def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: call DIR tools | call DIR TOOL [JSON arguments]", file=sys.stderr)
        return 2
    url, token = held(Path(argv[0]))
    if argv[1] == "tools":
        print(await described(url, token))
        return 0
    arguments = json.loads(argv[2]) if len(argv) > 2 else {}
    async with connected(url, token) as call:
        error, text = await call(argv[1], arguments)
    print(text)
    return 1 if error else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
