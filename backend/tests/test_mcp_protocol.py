"""Bounded MCP tool listing against real SDK result models."""

import asyncio

from mcp import types as mcp_types

import chainlit.mcp_protocol as mcp_protocol


def tool_page(count, offset=0):
    return [
        mcp_types.Tool(name=f"tool-{offset + i}", inputSchema={"type": "object"})
        for i in range(count)
    ]


class FakeMcpSession:
    """Returns actual SDK ListToolsResult pages (``nextCursor`` field)."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = 0
        self.cursors_seen = []

    async def list_tools(self, params=None):
        self.cursors_seen.append(params.cursor if params else None)
        page = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        tools, cursor = page
        return mcp_types.ListToolsResult(tools=tools, nextCursor=cursor)


async def test_mcp_listing_collects_all_pages_via_next_cursor():
    session = FakeMcpSession([(tool_page(2, 0), "a"), (tool_page(2, 2), None)])
    tools = await mcp_protocol.list_all_tools(session)
    assert [t.name for t in tools] == ["tool-0", "tool-1", "tool-2", "tool-3"]
    assert session.cursors_seen == [None, "a"]


async def test_mcp_listing_truncates_at_item_cap():
    session = FakeMcpSession([(tool_page(600), "a"), (tool_page(600), None)])
    tools = await mcp_protocol.list_all_tools(session)
    assert len(tools) == mcp_protocol.MCP_MAX_LIST_ITEMS


async def test_mcp_listing_truncates_cursor_loops_at_page_cap():
    session = FakeMcpSession([(tool_page(1), "x")])
    tools = await mcp_protocol.list_all_tools(session)
    assert len(tools) == mcp_protocol.MCP_MAX_LIST_PAGES


async def test_mcp_listing_times_out_with_empty_list(monkeypatch):
    monkeypatch.setattr(mcp_protocol, "MCP_REQUEST_TIMEOUT_SECONDS", 0.05)

    class SlowSession:
        async def list_tools(self, params=None):
            await asyncio.sleep(10)
            return mcp_types.ListToolsResult(tools=[])  # pragma: no cover

    tools = await mcp_protocol.list_tools_bounded(SlowSession(), "slow")
    assert tools == []
