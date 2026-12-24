import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

import pytest
from telethon import types

from tests.integration.test_collect import Source, row
from tg_scope.adapters import web_history as wh
from tg_scope.adapters.telegram import Telegram, message
from tg_scope.adapters.vault import Account
from tg_scope.application.ports import HistoryWindow
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Context, Denied, History, Policy, ReadFile, Search


async def test_same_id_edit_deletion_new_message_and_outage(policies):
    source = Source(100)
    source.fetch = AsyncMock(return_value=[row(i) for i in range(1, 101)])
    r = Reading(source, policies)
    query = History(chat="product", limit=80)
    await r.run(query)
    source.fetch.return_value[50] = row(51, body="Правка")
    edited = await r.run(query)
    assert not edited["cached"] and edited["messages"][49]["text"] == "Правка"
    source.fetch.return_value.pop(50)
    source.fetch.return_value.append(row(101))
    current = await r.run(query)
    assert current["messages"][0]["id"] == 101 and 51 not in [m["id"] for m in current["messages"]]
    source.fetch.side_effect = OSError
    with pytest.raises(OSError):
        await r.run(query)


async def test_slow_page_never_replaces_refresh(policies):
    entered = asyncio.Event()
    release = asyncio.Event()

    class Race(Source):
        async def fetch(self, chat, action):
            if not entered.is_set():
                entered.set()
                await release.wait()
                return [row(i) for i in range(1, 101)]
            return [row(i) for i in range(1, 102)]

    reader = Reading(Race(), policies)
    q = History(chat="product", limit=50)
    slow = asyncio.create_task(reader.run(q))
    await entered.wait()
    fast = await reader.run(History(chat="product", limit=10, refresh=True))
    release.set()
    for part in (fast, await slow, await reader.run(q)):
        assert part["messages"][0]["id"] == 101


async def test_concurrent_bulk_requests_across_chats(policies):
    src = Source(60)
    reader = Reading(src, policies)
    out = await asyncio.gather(
        *(reader.run(History(chat=c, limit=50)) for c in ("product", "engineering", "releases"))
    )
    assert src.peak == 3 and all(len(a["messages"]) == 50 for a in out)


async def test_opaque_cursor_after_fully_hidden_results(policies):
    class Hidden(Source):
        async def by_ids(self, *args):
            return []

        async def fetch(self, chat, q):
            top = (q.before_id or 101) - 1
            return [
                row(i, body="план password=DEMO" if i > 92 else "план")
                for i in range(top, top - 2, -1)
            ]

    reader = Reading(Hidden(), policies)
    q = Search(chat="product", query="план", limit=2)
    first = await reader.run(q)
    assert first["next_before_id"] is None and not first["messages"]
    assert first["search_status"] == "window_limit"
    more = q.model_copy(update={"cursor": first["next_cursor"]})
    assert [m["id"] for m in (await reader.run(more))["messages"]] == [92, 91]
    for change in ({"query": "другое"}, {"chat": "engineering"}):
        with pytest.raises(Denied):
            await reader.run(more.model_copy(update=change))
    policies.save(policies.load().model_copy(update={"revision": 2}))
    with pytest.raises(Denied):
        await reader.run(more)


async def test_hit_centred_preview_and_complete_message(policies):
    src = Source()
    text = "А" * 1900 + " решение " + "Б" * 2000
    src.fetch = AsyncMock(return_value=[row(30, body=text)])
    reader = Reading(src, policies)
    result = await reader.run(Search(chat="product", query="РЕШЕНИЕ"))
    hit = result["messages"][0]
    assert "решение" in hit["text"] and hit["text_offset"] > 0
    part = ""
    offset = 0
    while True:
        obj = (await reader.run(Context(chat="product", message_id=30, text_offset=offset)))[
            "messages"
        ][0]
        part += obj["text"]
        offset = obj.get("next_text_offset")
        if offset is None:
            break
    assert part == text
    src.fetch.return_value = [row(30, body=text + " password=hidden")]
    assert (await reader.run(Context(chat="product", message_id=30, text_offset=2000)))["messages"][
        0
    ]["redacted"]


class Windows:
    viewport_size = None

    def __init__(self, disjoint):
        self.t = 0.0
        self.disjoint = disjoint

    async def sleep(self, d):
        self.t += d

    async def evaluate(self, fn, args):
        if fn == wh.POSITION:
            return "ready"
        if fn == wh.SCROLL:
            return True
        assert fn == wh.EXTRACT
        ids = range(20, 36)
        if self.disjoint:
            ids = range(780, 811) if self.t else range(981, 1001)
        return dict(
            zone="UTC",
            trigger=False,
            scrollable=self.disjoint,
            rows=[
                dict(
                    id=i,
                    date="",
                    stamp="",
                    day="",
                    reply_to=29 if i == 30 and self.t >= 1.25 else None,
                )
                for i in ids
            ],
        )

    async def fetch(self, chat, q):
        rows = await wh.collect_window(self, chat, q, "proof", "sel")
        data = HistoryWindow(
            row(m["id"]).model_copy(update={"reply_to": m["reply_to"]}) for m in rows
        )
        data.gap = rows.gap
        return data


@pytest.mark.parametrize("disjoint", [False, True])
async def test_delayed_parent_and_disjoint_windows(policies, disjoint):
    src = Windows(disjoint)
    reader = Reading(src, policies)
    with (
        patch.object(wh, "monotonic", lambda: src.t),
        patch.object(wh, "asyncio", Obj(sleep=src.sleep)),
    ):
        if disjoint:
            query = History(chat="product", limit=50)
            result = await reader.run(query)
            assert result["history_status"] == "window_limit" and result["next_before_id"] == 981
            assert len(result["messages"]) == 20 and reader.history.get(query) is None
        else:
            result = await reader.run(Context(chat="product", message_id=30, mode="thread"))
            assert [m["id"] for m in result["messages"]] == [29, 30]


def client_for_file(data):
    client = AsyncMock()
    raw = Obj(
        chat_id=-11,
        id=10,
        sender=None,
        out=False,
        message="",
        date=datetime.now(UTC),
        media=Obj(),
        file=Obj(name="report.txt", mime_type="text/plain", size=len(data)),
        document=Obj(size=len(data)),
    )
    client.get_messages.return_value = raw
    client.get_me.return_value = Obj(id=1, bot=False)
    client.get_entity.return_value = Obj(noforwards=False)

    async def body(doc):
        assert doc is raw.document
        yield data

    client.iter_download = body
    return Telegram(
        client, Account(owner=1, namespace="test", api_id=1, api_hash="", session="")
    ), raw


async def test_spoiler_does_not_download(policies):
    tg, raw = client_for_file(b"data")
    raw.entities = [types.MessageEntitySpoiler(0, 3)]
    raw.video = True

    def forbidden(_):
        pytest.fail("Нельзя скачивать скрытое вложение")

    tg.client.iter_download = forbidden
    chat = policies.load().grants["product"].chat
    for fetch in (tg.document, tg.recording):
        with pytest.raises(Denied):
            await fetch(chat, 10)


@pytest.mark.parametrize(
    ("attr", "kind"), [("contact", "contact"), ("poll", "poll"), ("geo", "location")]
)
def test_media_types(policies, attr, kind):
    _, raw = client_for_file(b"data")
    setattr(raw, attr, True)
    assert message(raw, policies.load().grants["product"].chat).media_type == kind


async def test_file_limits_and_secret_on_later_page(policies):
    q = ReadFile(chat="product", message_id=10)
    body = "данные" * 2000 + "Конец"
    tg, raw = client_for_file(body.encode())
    reader = Reading(tg, policies)
    part = await reader.run(q)
    last = await reader.run(q.model_copy(update={"offset": part["next_offset"]}))
    assert part["text"] + last["text"] == body and last["next_offset"] is None
    for field, value in (("name", "app.exe"), ("mime_type", "application/octet-stream")):
        old = getattr(raw.file, field)
        setattr(raw.file, field, value)
        with pytest.raises(Denied):
            await reader.run(q)
        setattr(raw.file, field, old)
    secret, _ = client_for_file((body + " password=demo").encode())
    hidden = await Reading(secret, policies).run(q)
    assert hidden["redacted"] and "данные" not in str(hidden)
    tg.client.get_me.return_value.id = 42
    with pytest.raises(Denied):
        await reader.run(q)
    policies.save(Policy(account=0))
    with pytest.raises(Denied):
        await reader.run(q)
