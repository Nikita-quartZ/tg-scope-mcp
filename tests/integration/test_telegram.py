from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import errors, types

from tg_scope.adapters.telegram import Telegram, peer
from tg_scope.adapters.vault import Account
from tg_scope.domain.models import Busy, Chat, Context, Denied, History, Message, Search, Updates


@pytest.fixture
def telegram():
    client = AsyncMock()
    client.get_entity.return_value = SimpleNamespace(noforwards=False)
    client.get_messages.return_value = []
    return Telegram(client, Account(api_id=1, api_hash="", session="", owner=1, namespace="test"))


@pytest.mark.parametrize(
    ("ident", "expected"),
    [
        (45, types.InputPeerUser),
        (-45, types.InputPeerChat),
        (-1000000000045, types.InputPeerChannel),
    ],
)
def test_id_namespaces(ident, expected):
    assert isinstance(peer(Chat(key="test", peer_id=ident, title="t", kind="group")), expected)


async def test_scoped_fetch(telegram, policies):
    chat = policies.load().grants["product"].chat
    for command in [
        History(chat="product"),
        Search(chat="product", query="x"),
        Updates(chat="product", after_id=10),
        Context(chat="product", message_id=20),
    ]:
        await telegram.fetch(chat, command)
    calls = telegram.client.get_messages.await_args_list
    assert len(calls) == 5
    assert all(c.args[0].chat_id == 11 and "ids" not in c.kwargs for c in calls)
    assert calls[1].kwargs["search"] == "x"
    assert calls[2].kwargs["min_id"] == 10 and calls[2].kwargs["reverse"]
    assert calls[3].kwargs["max_id"] == 21 and calls[4].kwargs["min_id"] == 20
    assert {c[0] for c in telegram.client.mock_calls} == {"get_messages"}


async def test_foreign_and_protected(telegram, policies):
    chat = policies.load().grants["product"].chat
    msg = SimpleNamespace(id=1, chat_id=999, message="private", noforwards=True)
    telegram.client.get_messages.return_value = [msg]
    with pytest.raises(Denied):
        await telegram.fetch(chat, History(chat="product"))
    msg.chat_id = chat.peer_id
    result = await telegram.fetch(chat, History(chat="product"))
    assert not result[0].text and result[0].truncated
    msg.noforwards = False
    msg.sender = SimpleNamespace(first_name="Ира", phone="secret")
    msg.date = datetime.now(UTC)
    msg.out = False
    msg.media = None
    result = await telegram.fetch(chat, History(chat="product"))
    assert result[0].sender == "Ира" and "secret" not in str(result)


async def test_flood(telegram, policies):
    telegram.client.get_messages.side_effect = errors.FloodWaitError(request=None, capture=60)
    with pytest.raises(Busy):
        await telegram.fetch(policies.load().grants["product"].chat, History(chat="product"))


async def test_dialog_keys_are_stable_and_per_account(telegram):
    async def dialogs(**kwargs):
        for number in (777000, 1234, 5678):
            yield SimpleNamespace(
                id=number,
                entity=SimpleNamespace(access_hash=42, deleted=number == 5678),
                name="Диалог",
                is_user=True,
                is_group=False,
            )

    telegram.client.iter_dialogs = dialogs
    first = await telegram.dialogs()
    assert first == await telegram.dialogs()
    assert len(first) == 1 and first[0].peer_id == 1234
    other = Telegram(telegram.client, telegram.account.model_copy(update={"namespace": "other"}))
    assert first[0].key != (await other.dialogs())[0].key


async def test_telegram_cache_rechecks_current_account(telegram, policies):
    from tg_scope.application.reading import Reading

    telegram.fetch = AsyncMock(
        return_value=[
            Message(peer_id=-11, id=i, sender="", text="Тест", mine=False, date="")
            for i in range(1, 51)
        ]
    )
    reader = Reading(telegram, policies)
    query = History(chat="product", limit=50)
    await reader.run(query)
    telegram.client.get_me.return_value = SimpleNamespace(bot=False, id=2)
    with pytest.raises(Denied):
        await reader.run(query)
    telegram.fetch.assert_awaited_once()


async def test_protected_chat_suspends_cached_history(telegram, policies):
    from tg_scope.application.reading import Reading

    telegram.client.get_me.return_value = SimpleNamespace(id=1, bot=False)
    telegram.fetch = AsyncMock(
        return_value=[
            Message(peer_id=-11, id=i, sender="", text="Тест", mine=False, date="")
            for i in range(1, 51)
        ]
    )
    reader = Reading(telegram, policies)
    query = History(chat="product", limit=50)
    await reader.run(query)
    telegram.client.get_entity.return_value = SimpleNamespace(noforwards=True)
    with pytest.raises(Denied):
        await reader.run(query)
    telegram.fetch.assert_awaited_once()


@pytest.mark.parametrize(
    "attrs",
    [
        {"entities": [types.MessageEntitySpoiler(0, 4)]},
        {"chat": SimpleNamespace(noforwards=True)},
        {"media": SimpleNamespace(spoiler=True)},
    ],
)
async def test_spoilers_hidden_from_history_and_parent_lookup(telegram, policies, attrs):
    chat = policies.load().grants["product"].chat
    msg = SimpleNamespace(id=34, chat_id=chat.peer_id, message="Скрытое", **attrs)
    telegram.client.get_messages.return_value = [msg]
    for part in [
        await telegram.fetch(chat, History(chat=chat.key)),
        await telegram.by_ids(chat, [34]),
    ]:
        assert len(part) == 1 and part[0].truncated and not part[0].text
