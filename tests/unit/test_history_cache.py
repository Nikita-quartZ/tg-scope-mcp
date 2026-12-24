import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from tg_scope.application import history
from tg_scope.application.ports import HistoryWindow
from tg_scope.application.privacy import HIDDEN
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Denied, History, Message, Packet, Policy

LARGE = History(chat="product", limit=100)


def fake_source():
    source = AsyncMock()
    source.check_identity = AsyncMock()
    source.by_ids = AsyncMock(return_value=[])
    return source


def rows(count=150, *, text="Переписка", peer=-11):
    return [
        Message(
            peer_id=peer,
            id=i,
            text=text,
            sender="Тест",
            date="2026-12-12T12:00:00Z",
            mine=False,
            reply_to=i - 1 if i > 1 else None,
        )
        for i in range(1, count + 1)
    ]


@pytest.mark.parametrize(
    "fields",
    [
        {"limit": 501},
        {"limit": 0},
        {"limit": True},
        {"refresh": "false"},
        {"op": "search", "query": "текст", "limit": 26},
        {"op": "updates", "limit": 26},
    ],
)
def test_only_history_can_use_large_batches(fields):
    with pytest.raises(ValidationError):
        Packet.model_validate({"op": "history", "chat": "product", **fields})


async def test_compact_history_is_shared_only_within_a_profile_and_cursor(policies):
    source = fake_source()
    source.fetch.return_value = rows(610)
    reader = Reading(source, policies)
    query = History(chat="product", limit=500)
    a, b = await asyncio.gather(reader.run(query), reader.run(query))
    assert [m["id"] for m in a["messages"]] == list(range(610, 110, -1))
    assert a["messages"] == b["messages"] and not a["cached"] and b["cached"]
    assert a["next_before_id"] == 111 and a["history_status"] == "more"
    assert a["messages"][0]["reply_to"] == 609 and "reply" not in a["messages"][0]
    source.by_ids.assert_not_awaited()
    source.fetch.assert_awaited_once()
    source.check_identity.assert_awaited_once()
    sub = await reader.run(History(chat="product", before_id=505, limit=100))
    assert sub["cached"] and sub["messages"][0]["id"] == 504
    outside = await reader.run(History(chat="product", before_id=111, limit=100))
    assert not outside["cached"] and outside["messages"][0]["id"] == 110
    source.fetch.return_value = rows(610, text="Другой профиль")
    other = await Reading(source, policies).run(query)
    assert not other["cached"] and other["messages"][0]["text"] == "Другой профиль"
    source.fetch.return_value = rows(610, text="Другой чат", peer=-12)
    other = await reader.run(History(chat="engineering", limit=500))
    assert not other["cached"] and other["messages"][0]["text"] == "Другой чат"


async def test_refresh_expiry_and_short_reads(policies, monkeypatch):
    source = fake_source()
    source.fetch.return_value = rows()
    reader = Reading(source, policies)
    await reader.run(LARGE)
    source.fetch.return_value = rows(text="Правка")
    latest = await reader.run(History(chat="product", limit=25))
    assert latest["messages"][0]["text"] == "Правка" and "cached" not in latest
    validated = await reader.run(LARGE)
    assert not validated["cached"] and validated["messages"][0]["text"] == "Правка"
    monkeypatch.setattr(history, "TTL", 0.02)
    fresh = await reader.run(History(chat="product", limit=100, refresh=True))
    assert not fresh["cached"] and fresh["messages"][0]["text"] == "Правка"
    await asyncio.sleep(0.04)
    assert reader.history._size == 0
    assert not (await reader.run(LARGE))["cached"]


async def test_no_secrets_in_cached_data(policies):
    source = fake_source()
    messages = rows()
    messages[-1] = messages[-1].model_copy(update={"text": "password=PRIVATE-CODE"})
    messages[-2] = messages[-2].model_copy(
        update={"sender": "password=PRIVATE-CODE", "media_label": "password=PRIVATE-CODE"}
    )
    source.fetch.return_value = messages
    reader = Reading(source, policies)
    for cached in (False, True):
        page = await reader.run(LARGE)
        assert page["cached"] == cached
        assert page["messages"][0] == {"id": 150, "text": HIDDEN, "redacted": True}
        assert "PRIVATE-CODE" not in str(page)
        assert b"PRIVATE-CODE" not in b"".join(raw for _, raw in reader.history.get(LARGE).items)
        page["messages"][0]["text"] = "Подмена"


@pytest.mark.parametrize("event", ["revoke", "regrant", "identity", "during_check"])
async def test_cache_never_bypasses_rights(policies, event):
    source = fake_source()
    source.fetch.return_value = rows()
    reader = Reading(source, policies)
    await reader.run(LARGE)
    original = policies.load()
    if event == "identity":
        source.check_identity.side_effect = Denied
    elif event == "during_check":
        source.check_identity.side_effect = lambda: policies.save(Policy(account=0, revision=1))
    else:
        policies.save(Policy(account=0, revision=1))
    if event == "regrant":
        policies.save(original.model_copy(update={"revision": 2}))
        assert not (await reader.run(LARGE))["cached"]
        assert source.fetch.await_count == 2
    else:
        with pytest.raises(Denied):
            await reader.run(LARGE)
        source.fetch.assert_awaited_once()


async def test_window_limit_does_not_stick(policies):
    source = fake_source()
    source.fetch.side_effect = [
        HistoryWindow(rows()[90:]),
        HistoryWindow(rows()),
        HistoryWindow(rows()),
    ]
    reader = Reading(source, policies)
    first = await reader.run(LARGE)
    assert first["history_status"] == "window_limit" and first["next_before_id"] == 91
    second = await reader.run(LARGE)
    assert not second["cached"] and len(second["messages"]) == 100
    assert (await reader.run(LARGE))["cached"]


async def test_long_multibyte_rows_resume_without_loss(policies):
    source = fake_source()
    source.fetch.return_value = rows(110, text="🙂" * 1600)
    reader = Reading(source, policies)
    cursor = None
    seen = []
    while True:
        result = await reader.run(History(chat="product", before_id=cursor, limit=500))
        assert len(json.dumps(result, ensure_ascii=False).encode()) < 512 * 1024
        ids = [m["id"] for m in result["messages"]]
        seen.extend(ids)
        cursor = result["next_before_id"]
        if cursor is None:
            break
        assert cursor == ids[-1] and result["history_status"] == "size_limit"
        assert len(seen) < 110
    assert seen == list(range(110, 0, -1))
    assert source.fetch.await_count == 4
    assert source.fetch.await_args_list[0].args[1].before_id is None


async def test_memory_limit_evicts_old_pages(policies, monkeypatch):
    source = fake_source()
    source.fetch.return_value = rows(240)
    reader = Reading(source, policies)
    await reader.run(LARGE)
    limit = reader.history._size + 100
    monkeypatch.setattr(history, "MAX_BYTES", limit)
    await reader.run(History(chat="product", limit=100, before_id=141))
    assert reader.history._size <= limit
    assert not (await reader.run(LARGE))["cached"]
