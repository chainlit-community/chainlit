"""Bounded MCP tool listing for the connect endpoint.

A slow or hostile (but allowlisted) MCP server can otherwise stall the
connect request indefinitely or return unbounded pages/items. Listing is
capped in time, pages, and items; on timeout the caller connects with an
empty tool list instead of hanging.
"""

import asyncio
import logging
from typing import Any, List, Optional

from mcp import types as mcp_types

logger = logging.getLogger(__name__)

# A well-behaved server pages a handful of times. The cap keeps a malicious
# or broken server (a cursor loop, or one item per page forever) from pinning
# a connect request; when it trips the listing is truncated and logged.
MCP_MAX_LIST_PAGES = 100

# Pages are also capped in total items: a hostile server can put an arbitrary
# number of entries in one page, and every entry is forwarded to the UI.
MCP_MAX_LIST_ITEMS = 1000

# The SDK has no read timeout unless the session sets one, and a server that
# never answers must not pin the HTTP request that invoked it.
MCP_REQUEST_TIMEOUT_SECONDS = 30.0


async def _paginate(fetch, attribute: str, label: str) -> List[Any]:
    """Collect every page of one MCP listing.

    ``fetch`` takes the SDK's ``params=`` keyword, so a fake session in tests
    only has to implement the same shape as ``ClientSession.list_*``.
    """
    items: List[Any] = []
    cursor: Optional[str] = None
    for _ in range(MCP_MAX_LIST_PAGES):
        params = mcp_types.PaginatedRequestParams(cursor=cursor) if cursor else None
        result = await fetch(params=params)
        items.extend(getattr(result, attribute))
        if len(items) > MCP_MAX_LIST_ITEMS:
            del items[MCP_MAX_LIST_ITEMS:]
            logger.warning(
                "MCP %s listing stopped at %d items; the rest was truncated.",
                label,
                MCP_MAX_LIST_ITEMS,
            )
            return items
        cursor = getattr(result, "next_cursor", None)
        if not cursor:
            return items
    logger.warning(
        "MCP %s listing stopped after %d pages; the server has more items "
        "and the list was truncated.",
        label,
        MCP_MAX_LIST_PAGES,
    )
    return items


async def list_all_tools(session) -> List[Any]:
    return await _paginate(session.list_tools, "tools", "tools")


async def list_tools_bounded(session, name: Optional[str] = None) -> List[Any]:
    """List tools under one request budget.

    On timeout the server stays connected with an empty tool list instead
    of failing (or hanging) the connection.
    """
    try:
        return await asyncio.wait_for(
            list_all_tools(session), timeout=MCP_REQUEST_TIMEOUT_SECONDS
        )
    except TimeoutError:
        logger.warning(
            "MCP %r tool listing timed out after %.0fs; connecting with an empty list.",
            name or "server",
            MCP_REQUEST_TIMEOUT_SECONDS,
        )
        return []
