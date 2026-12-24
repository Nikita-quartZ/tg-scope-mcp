import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from tg_scope.adapters.demo import Demo
from tg_scope.application.reading import Reading
from tg_scope.domain.models import (
    Context,
    Denied,
    History,
    ListChats,
    Message,
    Packet,
    Policy,
    Search,
    Updates,
)


@pytest.mark.parametrize(
    "payload",
    [
        {"op": "send", "chat": "product", "text": "test"},
        {"op": "mark_read", "chat": "product"},
        {"op": "history", "chat": "product", "limit": 1000},
        {"op": "history", "chat": "product", "limit": False},
        {"op": "search", "chat": "product", "query": "   "},
        {"op": "search", "query": "test"},
        {"op": "updates", "chat": "product", "after_id": -1},
        {"op": "context", "chat": "product", "message_id": 1, "radius": 11},
        {"op": "list_chats", "include_private": True},
        {"op": "history", "chat": "../account.json"},
        {"op": "history", "chat": "product", "peer_id": 13},
    ],
)
def test_strict_contract(payload):
    with pytest.raises(ValidationError):
        Packet.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize(
    "request_type",
    [
        History(chat="anna"),
        History(chat="coffee"),
        History(chat="777000"),
        Search(chat="events", query="DEMO"),
        Context(chat="support", message_id=35),
        Updates(chat="anna"),
        History(chat="-11"),
    ],
)
async def test_denied_before_fetch(policies, request_type):
    source = AsyncMock()
    with pytest.raises(Denied):
        await Reading(source, policies).run(request_type)
    source.fetch.assert_not_awaited()


async def test_list(policies):
    result = await Reading(Demo(), policies).run(ListChats())
    assert [r["chat"] for r in result["chats"]] == ["product", "engineering", "releases"]
    assert not any(secret in str(result) for secret in ("access_hash", "peer_id", "anna"))


async def test_history_and_search(policies):
    reader = Reading(Demo(), policies)
    cursor = None
    ids = []
    while True:
        page = await reader.run(History(chat="product", before_id=cursor, limit=7))
        ids.extend(m["id"] for m in page["messages"])
        cursor = page["next_before_id"]
        if cursor is None:
            break
    assert ids == list(range(40, 0, -1))
    hits = await reader.run(Search(chat="engineering", query="demo-42", limit=2, before_id=37))
    assert [m["id"] for m in hits["messages"]] == [32, 27]


async def test_context_and_missing(policies):
    reader = Reading(Demo(), policies)
    page = await reader.run(Context(chat="product", message_id=2, radius=2))
    assert [m["id"] for m in page["messages"]] == [1, 2, 3, 4]
    missing = await reader.run(Context(chat="product", message_id=41))
    assert not missing["messages"]


async def test_updates_cannot_rewind(policies):
    reader = Reading(Demo(), policies)
    for cursor, want in [(0, [39]), (39, [40]), (40, [])]:
        page = await reader.run(Updates(chat="engineering", after_id=cursor, limit=1))
        assert [m["id"] for m in page["messages"]] == want
        assert page["next_after_id"] == (want[0] if want else cursor)


async def test_defend_against_mixed_rows(policies):
    fake = AsyncMock()
    fake.fetch.return_value = await Demo().fetch(
        (await Demo().dialogs())[3], History(chat="product")
    )
    with pytest.raises(Denied):
        await Reading(fake, policies).run(History(chat="product"))


async def test_untrusted_text(policies):
    fake = AsyncMock()
    fake.fetch.return_value = [
        Message(
            peer_id=-11, id=1, date="", sender="\u202eS", mine=True, text="\x00данные" + "a" * 5000
        )
    ]
    result = await Reading(fake, policies).run(History(chat="product"))
    msg = result["messages"][0]
    assert msg["sender"] == "S" and msg["text"].startswith("данные")
    assert msg["truncated"] and len(msg["text"]) <= 1600
    assert "peer_id" not in msg


async def test_revocation_during_read(policies):
    async def revoke(chat, action):
        policies.save(Policy(account=0, revision=1))
        return await Demo().fetch(chat, action)

    fake = AsyncMock()
    fake.fetch.side_effect = revoke
    with pytest.raises(Denied):
        await Reading(fake, policies).run(History(chat="product"))


async def test_search_fills_page_without_leaking_hidden_cursor(policies):
    fake = AsyncMock()
    fake.by_ids = AsyncMock(return_value=[])
    rows = [
        Message(peer_id=-11, id=i, date="", sender="", mine=False, text=text)
        for i, text in [(7, "Демо"), (6, "Демо password=private"), (5, "Демо"), (4, "Демо")]
    ]
    fake.fetch.side_effect = [rows[:2], rows[2:]]
    page = await Reading(fake, policies).run(Search(chat="product", query="Демо", limit=2))
    assert [m["id"] for m in page["messages"]] == [7, 5]
    assert page["next_before_id"] == 5 and "private" not in str(page)
    assert fake.fetch.await_args_list[-1].args[1].before_id == 6
