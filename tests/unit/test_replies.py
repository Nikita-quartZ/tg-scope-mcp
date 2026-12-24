from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from telethon import types

from tg_scope.adapters.demo import Demo
from tg_scope.adapters.telegram import Telegram
from tg_scope.adapters.vault import Account
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Context, Denied, Grant, History, Message, Policy

QUERY = Context(chat="product", message_id=37, mode="thread")


def row(mid, reply=None, **kwargs):
    return Message(
        peer_id=-11,
        id=mid,
        date="",
        mine=False,
        sender="Тест",
        text=kwargs.pop("text", f"Строка {mid}"),
        reply_to=reply,
        **kwargs,
    )


class Source:
    def __init__(self, *rows):
        self.fetch = AsyncMock(return_value=list(rows))
        self.by_ids = AsyncMock(return_value=[])


@pytest.mark.parametrize(
    "args",
    [
        {"mode": "unknown"},
        {"after_id": 12},
        {"after_id": -1},
        {"after_id": 40, "mode": "nearby"},
        {"radius": 11},
        {"radius": 0},
        {"depth": 12},
    ],
)
def test_thread_query_validation(args):
    with pytest.raises(ValidationError):
        Context.model_validate(QUERY.model_dump() | args)


async def test_ancestry_direct_replies_and_paging(policies):
    reader = Reading(Demo(), policies)
    first = await reader.run(QUERY.model_copy(update={"radius": 1}))
    assert [(m["id"], m["role"]) for m in first["messages"]] == [(37, "target"), (38, "reply")]
    assert first["next_after_id"] == 38 and first["messages"][1]["reply"]["media_type"] == "video"
    second = await reader.run(QUERY.model_copy(update={"after_id": 38}))
    assert [m["id"] for m in second["messages"]] == [37, 39]
    assert second["next_after_id"] is None
    chain = await reader.run(QUERY.model_copy(update={"message_id": 40, "radius": 1}))
    assert [m["id"] for m in chain["messages"]] == [39, 40]
    assert chain["ancestry"] == "depth_limit" and chain["next_parent_id"] == 37
    full = await reader.run(QUERY.model_copy(update={"message_id": 40}))
    assert [m["id"] for m in full["messages"]] == [37, 39, 40]
    assert full["ancestry"] == "root"


async def test_empty_reply_page_can_continue(policies):
    src = Source(row(37), *(row(i) for i in range(38, 138)), row(181, 37))
    reader = Reading(src, policies)
    first = await reader.run(QUERY)
    assert len(first["messages"]) == 1 and first["next_after_id"] == 137
    second = await reader.run(QUERY.model_copy(update={"after_id": 137}))
    assert [m["id"] for m in second["messages"]] == [37, 181]


async def test_missing_target_deleted_parent_and_cycles(policies):
    src = Source(row(50, 37))
    reader = Reading(src, policies)
    assert (await reader.run(QUERY))["messages"] == []
    for reply in [37, 38, 7]:
        src.fetch.return_value = [row(37, reply)]
        result = await reader.run(QUERY)
        assert result["ancestry"] == "unavailable"
        assert result["messages"][0]["reply"]["status"] == "unavailable"
    src.by_ids.assert_awaited_once()


async def test_reply_to_hidden_parent_does_not_restore_its_quote(policies):
    src = Source(
        row(10, text="Пароль для входа TEST-CREDENTIAL"),
        row(37, 10, quote="TEST-CREDENTIAL"),
        row(39, 37, text="Код для входа 112233"),
    )
    reader = Reading(src, policies)
    for query in [History(chat="product"), QUERY]:
        page = await reader.run(query)
        assert "TEST-CREDENTIAL" not in str(page) and "112233" not in str(page)
        selected = next(m for m in page["messages"] if m["id"] == 37)
        assert selected["reply"]["status"] == "redacted"
    assert page["ancestry"] == "redacted"
    assert [m["id"] for m in page["messages"]] == [10, 37]
    assert (await reader.run(QUERY.model_copy(update={"message_id": 10})))["ancestry"] == "redacted"


async def test_unverified_excerpt_replaced_by_original(policies):
    src = Source(row(10, text="Исходный текст"), row(37, 10, quote="Текст из другого диалога"))
    result = await Reading(src, policies).run(QUERY)
    assert "другого диалога" not in str(result)
    assert result["messages"][1]["reply"]["text"] == "Исходный текст"


@pytest.mark.parametrize("change", [{"peer_id": -90}, {"id": 9}])
async def test_parent_must_belong_to_same_chat_and_request(policies, change):
    src = Source(row(37, 10))
    src.by_ids.return_value = [row(10).model_copy(update=change)]
    with pytest.raises(Denied):
        await Reading(src, policies).run(QUERY)


async def test_revoked_during_lookup_and_legacy_denied(policies):
    src = Source(row(37, 10))
    reader = Reading(src, policies)

    async def revoke(*args):
        policies.save(Policy(account=0, revision=3))
        return [row(10)]

    src.by_ids.side_effect = revoke
    state = policies.load()
    with pytest.raises(Denied):
        await reader.run(QUERY)
    policies.save(
        Policy(
            account=0,
            revision=4,
            grants={"product": Grant(chat=state.grants["product"].chat, rights=["context"])},
        )
    )
    with pytest.raises(Denied):
        await reader.run(QUERY)
    assert src.fetch.await_count == 1


async def test_telethon_exact_parents_and_cross_chat(policies):
    client = AsyncMock()
    client.get_entity.return_value = SimpleNamespace(noforwards=False)
    source = Telegram(client, Account(api_id=1, api_hash="", session="", owner=1, namespace="test"))

    def raw(mid, reply=None, peer=None):
        header = (
            SimpleNamespace(reply_to_peer_id=peer, reply_to_msg_id=reply, quote_text="пример")
            if reply
            else None
        )
        return SimpleNamespace(
            chat_id=-11,
            id=mid,
            reply_to=header,
            date=datetime.now(UTC),
            sender=None,
            out=False,
            media=None,
            message="Вот пример",
        )

    client.get_messages.side_effect = [
        [raw(37, 10)],
        [raw(42, 37), raw(43, 37, types.PeerChat(999))],
        [raw(10)],
    ]
    data = await Reading(source, policies).run(QUERY)
    assert [m["id"] for m in data["messages"]] == [10, 37, 42]
    assert data["messages"][1]["reply"]["text"] == "пример"
    assert data["messages"][1]["reply"]["excerpt"]
    assert client.get_messages.await_args_list[-1].kwargs["ids"] == [10]
    assert all(c.args[0].chat_id == 11 for c in client.get_messages.await_args_list)


async def test_batched_reply_previews_without_crossing_updates_boundary(policies):
    from tg_scope.domain.models import Updates

    src = Source(row(41, 11), row(42, 12), row(43, 11))
    src.by_ids.return_value = [row(11), row(12)]
    service = Reading(src, policies)
    part = await service.run(History(chat="product"))
    assert [m["reply"]["text"] for m in part["messages"]] == ["Строка 11", "Строка 12", "Строка 11"]
    src.by_ids.assert_awaited_once_with(policies.load().grants["product"].chat, [11, 12])
    updates = await service.run(Updates(chat="product"))
    assert all(m["reply"]["status"] == "unavailable" for m in updates["messages"])
    src.by_ids.assert_awaited_once()


async def test_older_ancestor_gets_a_fresh_request_on_continuation(policies):
    client = AsyncMock()
    client.get_entity.return_value = SimpleNamespace(noforwards=False)
    source = Telegram(client, Account(api_id=1, api_hash="", session="", owner=1, namespace="test"))

    def message(mid, prev):
        return SimpleNamespace(
            chat_id=-11,
            id=mid,
            sender=None,
            out=True,
            date=datetime.now(UTC),
            message="Текст",
            media=None,
            reply_to=SimpleNamespace(reply_to_msg_id=prev) if prev else None,
        )

    client.get_messages.side_effect = [
        [message(37, 30)],
        [],
        [message(30, 11)],
        [message(11, None)],
        [],
    ]
    reader = Reading(source, policies)
    result = await reader.run(QUERY.model_copy(update={"radius": 1}))
    assert result["next_parent_id"] == 11
    next_page = await reader.run(QUERY.model_copy(update={"message_id": result["next_parent_id"]}))
    assert next_page["ancestry"] == "root" and next_page["messages"][0]["id"] == 11
    assert client.get_messages.await_args_list[3].kwargs["ids"] == [11]
