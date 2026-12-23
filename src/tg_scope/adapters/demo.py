from datetime import UTC, datetime, timedelta

from tg_scope.domain.models import (
    Card,
    Chat,
    Context,
    Grant,
    MediaType,
    Message,
    Policy,
    Read,
    Search,
    Updates,
)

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
    ("Михаил", "Соберём замечания к мобильной версии здесь?"),
    ("Анна", "Да, я начну с карточки проекта"),
    ("Я", "Проверю на старом телефоне"),
    ("Михаил", "У меня под рукой ещё планшет"),
    ("Анна", "На главном экране всё влезает?"),
    ("Я", "Да, кроме кнопок под фильтрами"),
    ("Я", "Если увеличить шрифт, они встают в две строки"),
    ("Анна", "Проверю отступы"),
    ("Михаил", "На планшете нормально"),
    ("Я", "А как выглядит пустой список?"),
    ("Анна", "Пока там только заголовок и поиск"),
    ("Я", "Добавим кнопку создания проекта?"),
    ("Анна", "Хорошая идея, сейчас нарисую"),
    ("Михаил", "Я за. И давайте скроем поиск, пока нечего искать"),
    ("Я", "Тогда нужен ещё экран для случая, когда ничего не найдено"),
    ("Анна", "Туда можно добавить сброс фильтров"),
    ("Я", "Отлично"),
    ("Михаил", "Макет уже можно посмотреть?"),
    ("Анна", "Да, в файле появилась страница «Мобильная версия»"),
    ("Анна", "Добавила оба состояния списка"),
    ("Я", "Вижу. Возьму в работу после обеда"),
    ("Михаил", "Скинул ссылку на тестовую сборку"),
    ("Я", "Уже скачиваю"),
    ("Анна", "Посмотрите ещё, пожалуйста, экран с длинным названием проекта"),
    ("Я", "Там заголовок уезжает под кнопку"),
    ("Михаил", "У меня то же самое"),
    ("Михаил", "Создал DEMO-42, прикрепил скриншот"),
    ("Анна", "На какой ширине это происходит?"),
    ("Я", "На 375 пикселях и меньше"),
    ("Анна", "А если переносить название на две строки?"),
    ("Я", "Попробую оба варианта и покажу"),
    ("Я", "Обновил DEMO-42, там два скриншота"),
    ("Михаил", "Мне больше нравится второй"),
    ("Анна", "Согласна, так сразу видно полное название"),
    ("Анна", "Только оставь небольшой отступ до кнопки"),
    ("Я", "Сделал. Теперь и с крупным шрифтом всё помещается"),
    ("Михаил", "Сборка с DEMO-42 уже готова"),
    ("Анна", "На телефоне выглядит хорошо 🙌"),
    ("Я", "Отлично! Завтра утром покажу на встрече"),
    ("Михаил", "Договорились, проверим ещё тёмную тему"),
]


EXAMPLES: dict[int, tuple[MediaType, int | None]] = {
    23: ("round", 8),
    27: ("sticker", None),
    32: ("photo", None),
    35: ("voice", 11),
    37: ("video", 34),
}


def example() -> Policy:
    return Policy(
        account=0,
        grants={
            "product": Grant(chat=CHATS[0], rights="read", start_after=40),
            "engineering": Grant(chat=CHATS[1], rights="read", start_after=38),
            "releases": Grant(chat=CHATS[3], rights="read", start_after=39),
        },
    )


class Demo:
    async def dialogs(self) -> list[Chat]:
        times = ["14:28", "14:19", "13:51", "12:02", "10:45", "09:12", "Вчера", "Вт", "Пн"]
        samples = [
            "Михаил · Договорились, проверим ещё тёмную тему",
            "Настя · Отправила сборку на проверку",
            "Встречаемся у входа?",
            "Версия 2.4 уже доступна",
            "Вы · Вынесу выводы в отдельный документ",
            "Спасибо за ссылку!",
            "Саша · Кто идёт в воскресенье?",
            "Регистрация открыта",
            "Андрей · Поправили, проверь",
        ]
        self.cards = {
            c.key: Card(preview=text, unread={1: 5, 2: 2, 6: 12}.get(i, 0), pinned=i == 0)
            for i, (c, text) in enumerate(zip(CHATS, samples, strict=True))
        }
        return [c.model_copy(update={"activity": t}) for c, t in zip(CHATS, times, strict=True)]

    async def latest(self, chat: Chat) -> int:
        return 40

    async def fetch(self, chat: Chat, request: Read) -> list[Message]:
        rows = []
        for i in range(1, 41):
            name, text = CONVERSATION[i - 1]
            when = datetime(2026, 1, 15, 9, tzinfo=UTC) + timedelta(minutes=10 * i)
            if isinstance(request, Search) and request.query.casefold() not in text.casefold():
                continue
            if isinstance(request, Updates) and i <= request.after_id:
                continue
            if (
                isinstance(request, Context)
                and request.mode == "nearby"
                and abs(i - request.message_id) > request.radius
            ):
                continue
            media = EXAMPLES.get(i)
            rows.append(
                Message(
                    peer_id=chat.peer_id,
                    id=i,
                    date=when.isoformat(),
                    sender=name,
                    mine=name == "Я",
                    text=text,
                    media_type=media[0] if media else None,
                    duration=media[1] if media else None,
                    attachment=bool(media),
                    reply_to={
                        12: 11,
                        20: 18,
                        29: 28,
                        32: 25,
                        34: 32,
                        36: 35,
                        38: 37,
                        39: 37,
                        40: 39,
                    }.get(i),
                    quote="два скриншота" if i == 34 else "",
                )
            )
        return rows
