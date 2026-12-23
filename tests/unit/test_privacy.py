from unittest.mock import AsyncMock

import pytest

from tg_scope.application.owner import Conversation, Owner
from tg_scope.application.privacy import HIDDEN, sensitive
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Context, History, ListChats, Message, Search, Updates


@pytest.mark.parametrize(
    "message",
    [
        "Пароль для стенда записан ниже\nпример",
        "Код входа в Telegram 12345",
        "Your login code is 12345",
        "Твой код подтверждения 12-34-56",
        "То\u200bкен: пример",
        "987654",
        "API_HASH=пример",
        "DB_PASSWORD=example",
        "Authorization: Bearer example",
        "https://example.test/?token=example",
        "https://demo:example@example.test",
        "-----BEGIN PRIVATE KEY-----\nEXAMPLE\n-----END PRIVATE KEY-----",
        "ghp_" + "x" * 28,
        "sk-proj-" + "x" * 36,
        "Тестовый бот 12345678:" + "x" * 35,
        "Cookie: session=example",
        "Паролем будет пример",
        "Код для входа в личный кабинет",
    ],
)
def test_sensitive_messages(message):
    assert sensitive(message)


@pytest.mark.parametrize(
    "message",
    [
        "Проверить код задачи DEMO-42",
        "Время релиза 14:30",
        "Контекст и поиск работают",
        "https://example.test/?page=3",
        "Заказ номер 123456 готов",
    ],
)
def test_ordinary_messages(message):
    assert not sensitive(message)


async def test_secret_hidden_across_tools_and_visible_only_to_owner(policies):
    chat = policies.load().grants["engineering"].chat
    raw = "Тестовое значение " + "а" * 1700 + " пароль для теста"
    source = AsyncMock()
    source.dialogs.return_value = [chat]
    source.fetch.return_value = [
        Message(peer_id=chat.peer_id, id=39, sender="Оля", text=raw, mine=False, date="10:45"),
        Message(
            peer_id=chat.peer_id,
            id=40,
            sender="token=пример",
            text="Итоги готовы",
            mine=True,
            date="11:00",
        ),
    ]
    gateway = Reading(source, policies)
    for action in (
        History(chat=chat.key),
        Context(chat=chat.key, message_id=39),
        Updates(chat=chat.key),
    ):
        result = await gateway.run(action)
        assert "Тестовое значение" not in str(result)
        assert "пример" not in str(result)
        rows = {r["id"]: r for r in result["messages"]}
        assert rows[39] == {"id": 39, "redacted": True, "text": HIDDEN}
        assert rows[40]["text"] == "Итоги готовы" and not rows[40]["redacted"]
    source.fetch.return_value = source.fetch.return_value[:1]
    assert (await gateway.run(Search(chat=chat.key, query="Тестовое")))["messages"] == []
    owner = Owner(source, policies, False)
    await owner.view()
    assert (await owner.conversation(Conversation(chat=chat.key)))["messages"][0]["text"] == raw
    policy = policies.load()
    grant = policy.grants[chat.key]
    policy.grants[chat.key] = grant.model_copy(
        update={"chat": chat.model_copy(update={"title": "token=пример"})}
    )
    policies.save(policy)
    assert "пример" not in str(await gateway.run(ListChats()))
