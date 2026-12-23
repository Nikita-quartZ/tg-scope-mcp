from datetime import UTC, datetime, timedelta

from tg_scope.domain.models import Chat, Context, Grant, Message, Policy, Read, Search, Updates

CHATS = [
    Chat(key="product", title="Продукт и дизайн", kind="group", peer_id=-11),
    Chat(key="engineering", title="Разработка", kind="group", peer_id=-12),
    Chat(key="anna", title="Анна Волкова", kind="user", peer_id=13),
    Chat(key="releases", title="Релизы", kind="channel", peer_id=-14),
    Chat(key="research", title="Исследования", kind="group", peer_id=-15),
    Chat(key="alex", title="Алексей Миронов", kind="user", peer_id=16),
    Chat(key="coffee", title="Кофе и книги", kind="group", peer_id=-17),
    Chat(key="events", title="События", kind="channel", peer_id=-18),
    Chat(key="support", title="Поддержка", kind="group", peer_id=-19),
]
CONVERSATION = [
    ("Анна", "В макете на маленьком экране обрезается заголовок"),
    ("Михаил", "Завёл задачу DEMO-42, приложил скриншот"),
    ("Анна", "Предлагаю переносить длинные названия на две строки"),
    ("Я", "Посмотрю в пятницу и принесу на ревью"),
    ("Михаил", "Договорились, проверим ещё тёмную тему"),
]


def example() -> Policy:
    return Policy(
        account=0,
        grants={
            "product": Grant(chat=CHATS[0], rights=["history", "search", "context"]),
            "engineering": Grant(chat=CHATS[1], rights=["search", "updates"], start_after=38),
            "releases": Grant(chat=CHATS[3], rights=["updates"], start_after=39),
        },
    )


class Demo:
    async def dialogs(self) -> list[Chat]:
        times = ["14:28", "14:19", "13:51", "12:02", "10:45", "09:12", "Вчера", "Вт", "Пн"]
        return [c.model_copy(update={"activity": t}) for c, t in zip(CHATS, times, strict=True)]

    async def latest(self, chat: Chat) -> int:
        return 40

    async def fetch(self, chat: Chat, request: Read) -> list[Message]:
        rows = []
        for i in range(1, 41):
            name, text = CONVERSATION[(i - 1) % len(CONVERSATION)]
            when = datetime(2026, 1, 15, 9, tzinfo=UTC) + timedelta(minutes=10 * i)
            if isinstance(request, Search) and request.query.casefold() not in text.casefold():
                continue
            if isinstance(request, Updates) and i <= request.after_id:
                continue
            if isinstance(request, Context) and abs(i - request.message_id) > request.radius:
                continue
            rows.append(
                Message(
                    peer_id=chat.peer_id,
                    id=i,
                    date=when.isoformat(),
                    sender=name,
                    mine=name == "Я",
                    text=text,
                    reply_to=i - 1 if i % 5 == 4 else None,
                )
            )
        return rows
