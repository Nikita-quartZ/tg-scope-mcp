import asyncio
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tg_scope.adapters.demo import Demo
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Busy, History, ListChats, Policy
from tg_scope.transport.local import call, listen


@pytest.fixture
def path():
    # На macOS системный временный каталог бывает длиннее лимита sockaddr_un
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        yield Path(folder) / "tg.sock"


async def test_tools(path, policies):
    async with listen(path, Reading(Demo(), policies), os.getuid()):
        params = StdioServerParameters(
            command=str(Path(sys.executable).with_name("tg-scope")),
            args=["mcp", "--socket", str(path)],
        )
        async with (
            stdio_client(params) as (incoming, outgoing),
            ClientSession(incoming, outgoing) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert {t.name for t in tools} == {
                "list_chats",
                "request_access",
                "request_client_mode",
                "history",
                "context",
                "updates",
                "search",
            }
            assert {t.name for t in tools if t.annotations.readOnlyHint} == {
                "list_chats",
                "updates",
            }
            assert all(t.annotations.destructiveHint is False for t in tools)
            result = await session.call_tool("list_chats", {})
            assert len(result.structuredContent["chats"]) == 3
            for tool, args in [
                ("history", {}),
                ("context", {"message_id": 5}),
                ("search", {"query": "DEMO"}),
            ]:
                result = await session.call_tool(tool, {"chat": "product", **args})
                assert result.structuredContent["messages"]
            result = await session.call_tool("updates", {"chat": "releases"})
            assert result.structuredContent["next_after_id"] == 40
            denied = await session.call_tool("history", {"chat": "anna"})
            assert denied.structuredContent == {"error": "access_denied"}
            policies.save(Policy(account=0, revision=2))
            result = await session.call_tool("history", {"chat": "product"})
            assert result.structuredContent == {"error": "access_denied"}
    assert not path.exists()


async def test_wrong_uid(path, policies):
    async with listen(path, Reading(Demo(), policies), os.getuid() + 1):
        assert await call(path, ListChats()) == {"error": "unavailable"}


async def test_bad_packet(path, policies):
    async with listen(path, Reading(Demo(), policies), os.getuid()):
        reader, writer = await asyncio.open_unix_connection(path)
        writer.write(b'{"op":"send","chat":"product"}\n')
        assert b"access_denied" in await reader.readline()
        writer.close()
        await writer.wait_closed()


@pytest.mark.parametrize(
    ("failure", "code"), [(Busy(), "rate_limited"), (RuntimeError("secret"), "unavailable")]
)
async def test_no_error_leak(path, policies, failure, code):
    fake = AsyncMock()
    fake.fetch.side_effect = failure
    async with listen(path, Reading(fake, policies), os.getuid()):
        assert await call(path, History(chat="product")) == {"error": code}


async def test_stdio_hides_credentials_before_delivery(path, policies):
    from tg_scope.application.privacy import HIDDEN
    from tg_scope.domain.models import Message

    source = AsyncMock()
    source.fetch.return_value = [
        Message(
            peer_id=-11,
            id=16,
            date="14:59",
            sender="Тест",
            mine=True,
            text="Пароль для теста DEMO-FAKE-410",
            attachment=True,
            reply_to=11,
        )
    ]
    async with listen(path, Reading(source, policies), os.getuid()):
        params = StdioServerParameters(
            command=str(Path(sys.executable).with_name("tg-scope")),
            args=["mcp", "--socket", str(path)],
        )
        async with (
            stdio_client(params) as (incoming, outgoing),
            ClientSession(incoming, outgoing) as session,
        ):
            await session.initialize()
            history = await session.call_tool("history", {"chat": "product"})
            assert history.structuredContent["messages"] == [
                {"id": 16, "text": HIDDEN, "redacted": True}
            ]
            assert "DEMO-FAKE" not in str(history.content)
            search = await session.call_tool("search", {"chat": "product", "query": "DEMO"})
            assert search.structuredContent["messages"] == []
            assert "DEMO-FAKE" not in str(search.content)
