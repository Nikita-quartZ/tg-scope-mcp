"""Контракт массового чтения в том числе с настоящим PostgreSQL по приватному сокету."""

import asyncio
import json
import os
import tempfile
from pathlib import Path

import pytest
from pydantic import ValidationError

from tg_scope.adapters.demo import Demo
from tg_scope.adapters.postgres import PostgresIndex
from tg_scope.application.ports import HistoryWindow
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Collect, Grant, Message, Policy
from tg_scope.interfaces.mcp.server import server
from tg_scope.transport.local import listen


def row(i, peer=-11, body=None):
    return Message(
        id=i,
        peer_id=peer,
        sender="Автор",
        date="2026-09-08T08:00:00+03:00",
        mine=False,
        text=body or f"План {i}",
    )


class Source:
    def __init__(self, count=1100):
        self.count = count
        self.peak = self.active = 0
        self.reads = []

    async def fetch(self, chat, action):
        self.reads.append((chat.key, action.before_id, action.limit))
        self.active += 1
        self.peak = max(self.active, self.peak)
        await asyncio.sleep(0.005)
        self.active -= 1
        top = (action.before_id or self.count + 1) - 1
        return [row(i, chat.peer_id) for i in range(top, max(0, top - action.limit), -1)]


@pytest.mark.parametrize(
    "fields",
    [
        {"chats": []},
        {"chats": ["product"] * 2},
        {"chats": ["a"] * 33},
        {"limit": 5001},
        {"since": "2026-01-03"},
        {"before_ids": {"other": 2}},
        {"limit": True},
        {"query": " "},
    ],
)
def test_invalid_collect(fields):
    with pytest.raises(ValidationError):
        Collect.model_validate({"chats": ["product"]} | fields)


async def test_large_scan_and_continuation(policies):
    src = Source()
    r = Reading(src, policies)
    a = await r.run(Collect(chats=["product"], limit=1000))
    page = a["chats"][0]
    assert len(page["messages"]) == 1000 and page["next_before_id"] == 101
    assert not a["complete"] and page["status"] == "limit"
    assert src.reads[:2] == [("product", None, 500), ("product", 601, 500)]
    b = await r.run(Collect(chats=["product"], before_ids={"product": 101}))
    assert b["complete"] and b["chats"][0]["next_before_id"] is None
    assert [m[0] for p in (page, b["chats"][0]) for m in p["messages"]] == list(range(1100, 0, -1))


async def test_parallel_partial_and_vanishing_permissions(policies):
    src = Source(10)
    r = Reading(src, policies)
    action = Collect(chats=["product", "engineering", "releases", "coffee"])
    a = await r.run(action)
    assert src.peak == 3 and not a["complete"]
    assert [v["chat"] for v in a["chats"]] == action.chats
    assert a["chats"][3]["error"] == "access_denied" and len(src.reads) == 3

    class Revoke(Source):
        async def fetch(self, chat, q):
            if chat.key == "releases":
                await asyncio.sleep(0.02)
                policies.save(Policy(account=0, revision=2))
            return [row(1, chat.peer_id)]

    out = await Reading(Revoke(), policies).run(action)
    assert all("messages" not in p and p["error"] == "access_denied" for p in out["chats"])


async def test_strict_web_and_legacy(policies):
    r = Reading(Source(), policies, web=True)
    action = Collect(chats=["product"])
    out = await r.run(action)
    assert out["chats"][0]["error"] == "web_open_blocked" and not r.source.reads
    grant = policies.load().grants["product"]
    policies.save(
        Policy(
            account=0, revision=2, grants={"product": Grant(chat=grant.chat, rights=["history"])}
        )
    )
    assert (await Reading(Source(), policies).run(action))["chats"][0]["error"] == "access_denied"


async def test_window_limit_and_long_text(policies):
    class Window:
        async def fetch(self, chat, action):
            return HistoryWindow(
                [row(9, body="ф" * 2100 + " РЕШЕНИЕ"), row(8, body="password=решение")]
            )

    out = await Reading(Window(), policies).run(Collect(chats=["product"], query="решение"))
    group = out["chats"][0]
    assert group["coverage"] == "partial" and group["status"] == "window_limit"
    assert group["returned"] == 1 and "РЕШЕНИЕ" in group["messages"][0][3]
    assert "password" not in str(out)


async def test_output_bound_and_date_filter(policies):
    class Long(Source):
        async def fetch(self, chat, request):
            return [row(m.id, body="т" * 1500) for m in await super().fetch(chat, request)]

    reader = Reading(Long(), policies)
    out = await reader.run(Collect(chats=["product"], limit=5000))
    assert len(json.dumps(out, ensure_ascii=False).encode()) < 512 * 1024
    p = out["chats"][0]
    assert p["status"] == "size_limit" and p["next_before_id"] == p["messages"][-1][0]
    after = await reader.run(Collect(chats=["product"], since="2026-09-08T05:01:00Z"))
    assert after["complete"] and not after["chats"][0]["messages"]


async def test_fastmcp_collect(policies):
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        sock = Path(folder) / "a"
        async with listen(sock, Reading(Demo(), policies), os.getuid()):
            result = await server(sock).call_tool(
                "collect", {"chats": ["product", "engineering"], "limit": 40}
            )
            assert not result.isError
            payload = json.loads(result.content[0].text)
            assert payload == result.structuredContent
            assert len(payload["chats"]) == 2 and payload["columns"][0] == "id"
            assert all(len(g["messages"]) == 40 for g in payload["chats"])


@pytest.mark.skipif(
    "TG_TEST_PG_SOCKET" not in os.environ, reason="Нужен отдельный тестовый PostgreSQL"
)
async def test_real_pg_private_index(policies, monkeypatch):
    import tg_scope.adapters.postgres as backend

    monkeypatch.setattr(backend, "TTL", 0.15)
    db = PostgresIndex(
        Path(os.environ["TG_TEST_PG_SOCKET"]), int(os.environ.get("TG_TEST_PG_PORT", "55439"))
    )
    try:
        await db.start()
        assert db._conn is None
        a = {1: "Проект", 2: "100%_! договор", 3: "100abc"}
        assert await db.match("a", a, "%_!") == {2}
        assert await db.match("a", a, "ПРОЕКТ") == {1}
        await db.discard()
        assert not db._pages and db._conn is None
        assert await db.match("b", {1: "другой"}, "проект") == set()
        assert await db.match("a", {1: "правка"}, "проект") == set()
        r = Reading(Source(1200), policies)
        r.db = db
        out = await r.run(Collect(chats=["product", "engineering"], query="план 1100", limit=1300))
        assert out["complete"]
        assert all([m[0] for m in part["messages"]] == [1100] for part in out["chats"])
        await asyncio.sleep(0.25)
        assert not db._pages
    finally:
        await db.close()


@pytest.mark.parametrize("stable", [True, False])
async def test_new_tail_arrives_while_scanning(policies, stable):
    class Moving(Source):
        async def fetch(self, chat, request):
            result = await super().fetch(chat, request)
            if request.before_id and (not stable or self.count == 600):
                self.count += 1
            return result

    results = await Reading(Moving(600), policies).run(Collect(chats=["product"], limit=1000))
    page = results["chats"][0]
    if stable:
        assert page["messages"][0][0] == 601 and page["returned"] == 601
    else:
        assert page["error"] == "source_changed" and "messages" not in page
