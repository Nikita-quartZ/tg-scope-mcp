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
                "read_media",
                "read_file",
                "collect",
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
            chain = await session.call_tool(
                "context", {"chat": "product", "mode": "thread", "message_id": 39}
            )
            assert [m["role"] for m in chain.structuredContent["messages"]] == [
                "ancestor",
                "target",
                "reply",
            ]
            assert chain.structuredContent["messages"][0]["media_type"] == "video"
            assert not (
                await session.call_tool(
                    "context", {"chat": "anna", "mode": "thread", "message_id": 39}
                )
            ).structuredContent.get("messages")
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
        assert path.stat().st_mode & 0o777 == 0o660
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


async def test_native_codex_form_without_chat_grant_tools(tmp_path):
    import tomllib

    from mcp.types import ElicitResult, Implementation

    from tests.integration.test_clients import setup_file

    _, file = setup_file(tmp_path)
    before = file.read_text()
    received = []
    choices = [
        ElicitResult(action="decline"),
        ElicitResult(action="cancel"),
        ElicitResult(
            action="accept",
            content={"listing": "Разрешить сразу", "reading": "Блокировать", "confirmed": True},
        ),
        ElicitResult(
            action="accept", content={"listing": "Без изменений", "reading": "Спрашивать"}
        ),
        ElicitResult(
            action="accept", content={"listing": "Разрешить сразу", "reading": "Блокировать"}
        ),
    ]

    async def form(ctx, params):
        received.append(params)
        return choices.pop(0)

    params = StdioServerParameters(
        command=str(Path(sys.executable).with_name("tg-scope")),
        args=["mcp", "--codex"],
        env={"CODEX_HOME": str(file.parent)},
    )
    async with (
        stdio_client(params) as (incoming, outgoing),
        ClientSession(
            incoming,
            outgoing,
            client_info=Implementation(name="codex-mcp-client", version="1.0"),
            elicitation_callback=form,
        ) as client,
    ):
        await client.initialize()
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert set(tools) == {
            "configure_codex",
            "read_media",
            "read_file",
            "collect",
            "list_chats",
            "history",
            "context",
            "updates",
            "search",
        }
        assert not tools["configure_codex"].inputSchema["properties"]
        # FastMCP игнорирует лишние аргументы. Они не заменяют ответ на нативную форму
        for params_in in [{"reading": "allow", "confirmed": True}, {}, {}]:
            result = await client.call_tool("configure_codex", params_in)
            assert result.structuredContent == {"status": "not_approved"}
            assert file.read_text() == before
        assert set(received[0].requestedSchema["properties"]) == {"reading", "listing"}
        assert "command" not in str(received)
        result = await client.call_tool("configure_codex", {})
        assert result.structuredContent["changes"] == {"reading": "ask"}
        assert (
            tomllib.loads(file.read_text())["mcp_servers"]["tg-scope"]["tools"]["history"][
                "approval_mode"
            ]
            == "prompt"
        )
        result = await client.call_tool("configure_codex", {})
        assert result.structuredContent["changes"] == {"reading": "deny", "listing": "allow"}
        updated = tomllib.loads(file.read_text())["mcp_servers"]["tg-scope"]
        assert updated["tools"]["list_chats"]["approval_mode"] == "approve"
        assert set(updated["disabled_tools"]) == {
            "history",
            "context",
            "search",
            "updates",
            "read_media",
            "read_file",
            "collect",
            "unrelated",
        }


async def test_native_form_missing_fails_closed(tmp_path):
    from mcp.types import Implementation

    from tests.integration.test_clients import setup_file

    _, file = setup_file(tmp_path)
    before = file.read_text()
    params = StdioServerParameters(
        command=str(Path(sys.executable).with_name("tg-scope")),
        args=["mcp", "--codex"],
        env={"CODEX_HOME": str(file.parent)},
    )
    async with (
        stdio_client(params) as (incoming, outgoing),
        ClientSession(
            incoming, outgoing, client_info=Implementation(name="codex-mcp-client", version="1.0")
        ) as client,
    ):
        await client.initialize()
        assert (await client.call_tool("configure_codex", {})).structuredContent == {
            "status": "form_unavailable"
        }
        assert file.read_text() == before


async def test_history_500_through_mcp(path, policies):
    from tg_scope.domain.models import Message

    source = AsyncMock()
    source.fetch.return_value = [
        Message(peer_id=-11, id=i, text="Данные", sender="Автор", date="", mine=False)
        for i in range(1, 601)
    ]
    async with listen(path, Reading(source, policies), os.getuid()):
        params = StdioServerParameters(
            command=str(Path(sys.executable).with_name("tg-scope")),
            args=["mcp", "--socket", str(path), "--codex"],
        )
        async with (
            stdio_client(params) as (incoming, outgoing),
            ClientSession(incoming, outgoing) as session,
        ):
            await session.initialize()
            schema = next(
                t.inputSchema for t in (await session.list_tools()).tools if t.name == "history"
            )
            assert schema["properties"]["limit"]["$ref"] == "#/$defs/HistoryCount"
            assert schema["$defs"]["HistoryCount"]["maximum"] == 500
            args = {"chat": "product", "limit": 500}
            for refresh, cached in [(False, False), (False, True), (True, False)]:
                data = (
                    await session.call_tool("history", {**args, "refresh": refresh})
                ).structuredContent
                assert data["cached"] is cached and data["next_before_id"] == 101
                assert [m["id"] for m in data["messages"]] == list(range(600, 100, -1))
            assert source.fetch.await_count == 3
            policies.save(Policy(account=0, revision=1))
            denied = await session.call_tool("history", args)
            assert denied.structuredContent == {"error": "access_denied"}
