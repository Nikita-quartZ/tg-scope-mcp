"""Связи между сообщениями в пределах одного проверенного диалога."""

from collections.abc import Callable
from typing import Any

from tg_scope.application.ports import MessageLookup, Reader
from tg_scope.application.privacy import safe_label, sensitive
from tg_scope.domain.models import Chat, Context, Denied, Message


def parent_id(row: Message) -> int | None:
    return row.reply_to if row.reply_to and row.reply_to < row.id else None


def index_rows(chat: Chat, rows: list[Message]) -> dict[int, Message]:
    result: dict[int, Message] = {}
    for row in rows:
        if row.peer_id != chat.peer_id or (row.id in result and row != result[row.id]):
            raise Denied
        result[row.id] = row
    return result


async def supplement(
    source: Reader, chat: Chat, index: dict[int, Message], ids: set[int], valid: Callable[[], bool]
) -> None:
    missing = ids.difference(index)
    if not missing or not isinstance(source, MessageLookup):
        return
    if not valid():
        raise Denied
    found = index_rows(chat, await source.by_ids(chat, sorted(missing)))
    if not valid() or not found.keys() <= missing:
        raise Denied
    index.update(found)


def preview(row: Message, index: dict[int, Message]) -> dict[str, Any] | None:
    ident = parent_id(row)
    if ident is None:
        return {"status": "unavailable"} if row.has_reply or row.reply_to else None
    original = index.get(ident)
    link: dict[str, Any] = {"id": ident, "match": row.reply_match}
    if not original or original.truncated:
        return {**link, "status": "unavailable"}
    if sensitive(original.text) or sensitive(row.quote):
        return {**link, "status": "redacted"}
    # Не публикуем самостоятельный текст цитаты из Telegram. Берём только найденный оригинал
    excerpt = row.quote if row.quote and row.quote in original.text else ""
    return {
        **link,
        "status": "available",
        "sender": safe_label(original.sender, 96),
        "mine": original.mine,
        "text": safe_label(" ".join((excerpt or original.text).split()), 240),
        "excerpt": bool(excerpt),
        "media_type": original.media_type,
        "duration": original.duration,
    }


async def thread(
    source: Reader, chat: Chat, query: Context, index: dict[int, Message], valid: Callable[[], bool]
) -> tuple[list[Message], dict[str, Any]]:
    target = index.get(query.message_id)
    info: dict[str, Any] = {
        "mode": "thread",
        "message_id": query.message_id,
        "next_after_id": None,
        "next_parent_id": None,
        "ancestry": "unavailable",
    }
    if not target or target.truncated:
        return [], info
    # Reading.run заменяет чувствительные узлы целиком до формирования ответа MCP.
    # Здесь останавливаем обход, чтобы не раскрывать продолжение скрытой ветки
    if sensitive(target.text):
        return [target], {**info, "ancestry": "redacted"}
    path = [target]
    current = target
    while True:
        ident = parent_id(current)
        if not ident:
            if not current.has_reply and not current.reply_to:
                info["ancestry"] = "root"
            break
        if len(path) > query.radius:
            if ident in index or isinstance(source, MessageLookup):
                info.update(ancestry="depth_limit", next_parent_id=ident)
            break
        await supplement(source, chat, index, {ident}, valid)
        parent = index.get(ident)
        if not parent or parent.truncated:
            break
        path.append(parent)
        if sensitive(parent.text):
            info["ancestry"] = "redacted"
            break
        current = parent
    # Ограничиваем и число просматриваемых строк, и размер ответа. Курсор не пропускает
    # другие ответы, даже если в группе между ними много посторонних сообщений
    after = max(target.id, query.after_id)
    following = sorted(k for k in index if k > after)
    direct: list[Message] = []
    for position, ident in enumerate(following[:100], 1):
        row = index[ident]
        if parent_id(row) == target.id and not row.truncated and not sensitive(row.text):
            direct.append(row)
        if len(direct) >= query.radius or position == 100:
            if position < len(following):
                info["next_after_id"] = ident
            break
    return [*reversed(path), *direct], info
