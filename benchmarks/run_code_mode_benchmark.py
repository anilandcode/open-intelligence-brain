"""Compare model-visible JSON in two offline, equivalent MCP workflows.

Counts estimate tokens as UTF-8 bytes / 4; no model or provider is contacted.
"""

import asyncio
import json
from time import monotonic

from brain.code_mode.sandbox import QuickJSSandbox
from brain.code_mode.truncate import json_text
from brain.config import Settings
from brain.mcp_hosted import _COMPACT_TOOLS, build_hosted_mcp

TOOL = "DEMO_LIST_TICKETS"
CONNECTION = "con_demo"
DISCOVERY = [
    {"name": TOOL, "connection_id": CONNECTION, "description": "List tickets by page"}
]
SCHEMA = {"type": "object", "properties": {"cursor": {"type": "integer"}}}


def page(cursor=0):
    return {
        "tickets": [
            {
                "id": f"T-{cursor * 25 + i}",
                "urgent": i == 0,
                "notes": "Synthetic provider detail, not needed in the result. " * 20,
            }
            for i in range(25)
        ],
        "next": cursor + 1 if cursor < 2 else None,
    }


def dispatch(method, args):
    if method == "tools.find":
        return DISCOVERY
    if method == "tools.schema":
        return SCHEMA
    assert method == "tools.call" and args[:2] == [TOOL, CONNECTION]
    return page(**args[2])


CODE = """
async () => {
  const [tool] = await brain.tools.find({query: "list tickets"});
  await brain.tools.schema(tool.name);
  const ids = [];
  let cursor = 0;
  do {
    const p = await brain.tools.call(tool.name, tool.connection_id, {cursor});
    ids.push(...p.tickets.filter(t => t.urgent).map(t => t.id));
    cursor = p.next;
  } while (cursor !== null);
  return ids;
}
""".strip()


def tokens(value):
    return (len(json_text(value)) + 3) // 4


async def main():
    tools = [
        tool.model_dump(by_alias=True, exclude_none=True)
        for tool in await build_hosted_mcp(
            Settings(code_mode_enabled=True)
        ).list_tools()
    ]
    standard_tools = [tool for tool in tools if tool["name"] != "execute_code"]
    compact_tools = [tool for tool in tools if tool["name"] in _COMPACT_TOOLS]
    pages = [page(i) for i in range(3)]
    plain = [
        ["find_tools", {"query": "list tickets"}, DISCOVERY],
        ["get_tool_schema", {"tool_name": TOOL}, SCHEMA],
        *[
            [
                "run_tool",
                {
                    "tool_name": TOOL,
                    "connection_id": CONNECTION,
                    "arguments": {"cursor": i},
                },
                {"data": p, "untrusted": True},
            ]
            for i, p in enumerate(pages)
        ],
    ]
    expected = [t["id"] for p in pages for t in p["tickets"] if t["urgent"]]
    result = QuickJSSandbox().run(
        CODE, dispatch, deadline=monotonic() + 5, memory_mb=64
    )
    assert result == expected
    coded = [["execute_code", {"code": CODE}, {"data": result, "untrusted": True}]]
    print("Estimated tokens (1 token ≈ 4 JSON bytes; synthetic provider, no model)")
    measurements = {}
    for name, upfront, workflow in (
        ("Standard", standard_tools, plain),
        ("Code Mode (full)", tools, coded),
        ("Code Mode (compact)", compact_tools, coded),
    ):
        counts = tokens(upfront), tokens(workflow)
        measurements[name] = sum(counts)
        print(
            f"{name}: upfront {counts[0]:,}, workflow {counts[1]:,}, total {sum(counts):,}"
        )
    reduction = 1 - measurements["Code Mode (compact)"] / measurements["Standard"]
    print(f"Compact reduction: {reduction:.1%}; matching results: {json.dumps(result)}")


if __name__ == "__main__":
    asyncio.run(main())
