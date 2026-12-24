"""Навигация только по сохранённым парам peer и access_hash."""

import base64
import getpass
import secrets
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC
from pathlib import Path
from typing import Any, cast
from uuid import NAMESPACE_OID, uuid5

from telethon import TelegramClient, errors, types, utils
from telethon.sessions import StringSession

from tg_scope.adapters import recognition
from tg_scope.adapters.vault import Account, Vault
from tg_scope.domain.models import (
    MAX_DOCUMENT,
    MAX_RECORDING,
    RECORDINGS,
    TEXT_SUFFIXES,
    Busy,
    Card,
    Chat,
    Context,
    Denied,
    MediaType,
    Message,
    Read,
    Search,
    Updates,
)


def client_for(account: Account, *, login_updates: bool = False) -> TelegramClient:
    return TelegramClient(
        StringSession(account.session),
        account.api_id,
        account.api_hash,
        device_model="TG Scope",
        receive_updates=login_updates,
        flood_sleep_threshold=0,
        request_retries=1,
        connection_retries=2,
    )


async def login(folder: Path) -> None:
    path = folder / "account.vault"
    if path.exists() or not sys.stdin.isatty():
        raise Denied
    print("Создай отдельный пароль для локального хранилища, минимум 12 символов")
    password = getpass.getpass("Новый пароль TG Scope › ")
    if len(password) < 12 or password != getpass.getpass("Повтори пароль › "):
        sys.exit("Пароли не совпадают или короче 12 символов")
    print("Вход только в локальном терминале. Ключи приложения выдаёт my.telegram.org/apps")
    fields = Account(
        api_id=int(getpass.getpass("API ID › ")),
        api_hash=getpass.getpass("API hash › ").strip(),
        session="",
        owner=0,
        namespace=secrets.token_hex(6),
    )
    client = client_for(fields)
    try:
        await client.start(
            phone=lambda: getpass.getpass("Телефон › "),
            code_callback=lambda: getpass.getpass("Код Telegram › "),
            password=lambda: getpass.getpass("Пароль 2FA › "),
        )
        me = await client.get_me()
        if not me or me.bot:
            raise Denied
        Vault.create(
            path,
            password,
            fields.model_copy(update={"session": client.session.save(), "owner": me.id}),
        )
        print("Готово. Все чаты закрыты")
    finally:
        await client.disconnect()


def peer(chat: Chat) -> Any:
    ident, cls = utils.resolve_id(chat.peer_id)
    if cls == types.PeerChannel:
        return types.InputPeerChannel(ident, chat.access_hash)
    if cls == types.PeerChat:
        return types.InputPeerChat(ident)
    if cls == types.PeerUser and ident != 777000:
        return types.InputPeerUser(ident, chat.access_hash)
    raise Denied


def restricted(row: Any) -> bool:
    return bool(
        getattr(row, "ttl_period", None)
        or getattr(row, "noforwards", False)
        or getattr(getattr(row, "chat", None), "noforwards", False)
        or getattr(row, "spoiler", False)
        or getattr(getattr(row, "media", None), "spoiler", False)
        or any(
            isinstance(e, types.MessageEntitySpoiler) for e in getattr(row, "entities", None) or []
        )
        or getattr(getattr(row, "media", None), "ttl_seconds", None)
    )


def message(row: Any, chat: Chat) -> Message:
    if row.chat_id != chat.peer_id:
        raise Denied
    sender = row.sender
    name = " ".join(
        str(v)
        for v in (getattr(sender, "first_name", None), getattr(sender, "last_name", None))
        if v
    )
    name = name or getattr(sender, "title", None) or "Без имени"
    reply = getattr(row, "reply_to", None)
    external = getattr(reply, "reply_to_peer_id", None)
    parent = getattr(reply, "reply_to_msg_id", None)
    local_reply = not external or utils.get_peer_id(external) == chat.peer_id
    linked = bool(local_reply and type(parent) is int and 0 < parent < row.id)
    text = row.message or ""
    media_type: MediaType | None = None
    if row.media:
        media_type = "other"
        for attr, label in (
            ("poll", "poll"),
            ("contact", "contact"),
            ("geo", "location"),
            ("video_note", "round"),
            ("voice", "voice"),
            ("sticker", "sticker"),
            ("gif", "gif"),
            ("video", "video"),
            ("photo", "photo"),
            ("audio", "audio"),
            ("document", "document"),
        ):
            if getattr(row, attr, None) or (
                attr in {"poll", "contact", "geo"} and getattr(row.media, attr, None)
            ):
                media_type = cast(MediaType, label)
                break
    file = getattr(row, "file", None)
    duration = getattr(file, "duration", None)
    size = getattr(file, "size", None)
    mime = getattr(file, "mime_type", None)
    group = getattr(row, "grouped_id", None)
    return Message(
        peer_id=chat.peer_id,
        id=row.id,
        sender=name,
        mine=bool(row.out),
        date=row.date.astimezone(UTC).isoformat(),
        edited=bool(getattr(row, "edit_date", None)),
        media_label=str(getattr(getattr(row, "file", None), "name", None) or "")
        if media_type == "document"
        else "",
        text=text,
        file_size=size if type(size) is int and size > 0 else None,
        mime_type=mime if isinstance(mime, str) else "",
        album_id=str(group) if type(group) is int else "",
        reply_to=parent if linked else None,
        has_reply=bool(reply),
        quote=(getattr(reply, "quote_text", None) or "") if linked else "",
        attachment=bool(row.media),
        media_type=media_type,
        duration=int(duration)
        if isinstance(duration, (int, float)) and 0 < duration < 86400
        else None,
    )


class Telegram:
    decoder = recognition

    def __init__(self, client: TelegramClient, account: Account) -> None:
        self.client = client
        self.account = account
        self.cards: dict[str, Card] = {}

    async def check_identity(self) -> None:
        try:
            me = await self.client.get_me()
        except errors.FloodWaitError:
            raise Busy from None
        if not me or me.bot or me.id != self.account.owner:
            raise Denied

    async def check_chat(self, chat: Chat) -> None:
        try:
            entity = await self.client.get_entity(peer(chat))
        except errors.FloodWaitError:
            raise Busy from None
        if entity is None or getattr(entity, "noforwards", False):
            raise Denied

    async def dialogs(self) -> list[Chat]:
        # Только панель владельца. Служба чтения этот метод не вызывает
        items = []
        cards: dict[str, Card] = {}
        async for dialog in self.client.iter_dialogs(ignore_migrated=True):
            if dialog.id == 777000 or getattr(dialog.entity, "deleted", False):
                continue
            items.append(
                Chat(
                    key=uuid5(NAMESPACE_OID, f"{self.account.namespace}_{dialog.id}").hex,
                    title=dialog.name or "Без названия",
                    activity=dialog.date.isoformat() if getattr(dialog, "date", None) else "",
                    peer_id=dialog.id,
                    kind="user" if dialog.is_user else "group" if dialog.is_group else "channel",
                    access_hash=getattr(dialog.entity, "access_hash", 0) or 0,
                )
            )
            avatar = ""
            photo = getattr(getattr(dialog.entity, "photo", None), "stripped_thumb", None)
            if isinstance(photo, bytes) and 3 < len(photo) < 4096 and photo[0] == 1:
                avatar = "data:image/jpeg;base64," + base64.b64encode(
                    utils.stripped_photo_to_jpg(photo)
                ).decode("ascii")
            text = getattr(getattr(dialog, "message", None), "message", None)
            unread = getattr(dialog, "unread_count", 0)
            cards[items[-1].key] = Card(
                avatar=avatar,
                preview=" ".join(text[:160].split()) if isinstance(text, str) else "",
                unread=unread if type(unread) is int and unread > 0 else 0,
                pinned=getattr(dialog, "pinned", False) is True,
            )
        self.cards = cards
        return items

    async def latest(self, chat: Chat) -> int:
        recent = await self.client.get_messages(peer(chat), limit=1)
        if recent and recent[0].chat_id != chat.peer_id:
            raise Denied
        return recent[0].id if recent else 0

    async def recording(self, chat: Chat, message_id: int) -> tuple[Message, bytes]:
        return await self._download(chat, message_id, recording=True)

    async def document(self, chat: Chat, message_id: int) -> tuple[Message, bytes]:
        return await self._download(chat, message_id, recording=False)

    async def _download(
        self, chat: Chat, message_id: int, *, recording: bool
    ) -> tuple[Message, bytes]:
        from tg_scope.application.privacy import sensitive

        entity = peer(chat)
        try:
            row = await self.client.get_messages(entity, ids=message_id)
            if not row or row.id != message_id or row.chat_id != chat.peer_id or restricted(row):
                raise Denied
            await self.check_chat(chat)
            msg = message(row, chat)
            if not getattr(row, "document", None):
                raise Denied
            if recording:
                if msg.media_type not in RECORDINGS:
                    raise Denied
            elif (
                msg.media_type != "document"
                or msg.mime_type.casefold()
                not in {
                    "text/plain",
                    "text/csv",
                    "text/markdown",
                    "text/tab-separated-values",
                    "application/json",
                }
                or not msg.media_label.casefold().endswith(TEXT_SUFFIXES)
            ):
                raise Denied
            if sensitive(msg.text) or sensitive(msg.media_label):
                return msg, b""
            size = row.document.size
            if type(size) is not int or not 0 < size <= (
                MAX_RECORDING if recording else MAX_DOCUMENT
            ):
                raise ValueError
            body = bytearray()
            async for chunk in self.client.iter_download(row.document):
                if len(body) + len(chunk) > size:
                    raise ValueError
                body.extend(chunk)
            if len(body) != size:
                raise ValueError
            return msg, bytes(body)
        except errors.FloodWaitError:
            raise Busy from None

    async def by_ids(self, chat: Chat, ids: list[int]) -> list[Message]:
        if not ids or len(ids) > 25 or any(i <= 0 for i in ids):
            raise Denied
        try:
            rows = await self.client.get_messages(peer(chat), ids=ids)
        except errors.FloodWaitError:
            raise Busy from None
        found = [row for row in rows if row is not None]
        if any(row.id not in ids for row in found):
            raise Denied
        return self._checked(chat, found)

    async def fetch(self, chat: Chat, request: Read) -> list[Message]:
        entity = peer(chat)
        try:
            if isinstance(request, Context) and request.mode == "thread":
                target = await self.by_ids(chat, [request.message_id])
                if not target or target[0].truncated:
                    return []
                # Читаем окно следующих сообщений даже в личных чатах без API обсуждений
                following = await self.client.get_messages(
                    entity,
                    min_id=max(request.message_id, request.after_id),
                    limit=101,
                    reverse=True,
                )
                return target + self._checked(chat, following)
            if isinstance(request, Context):
                # Запрашиваем обе стороны отдельно, даже когда в нумерации есть пропуски
                old = await self.client.get_messages(
                    entity, max_id=request.message_id + 1, limit=request.radius + 1
                )
                new = await self.client.get_messages(
                    entity, min_id=request.message_id, limit=request.radius, reverse=True
                )
                rows = [*old, *new]
            elif isinstance(request, Updates):
                rows = await self.client.get_messages(
                    entity, min_id=request.after_id, limit=request.limit, reverse=True
                )
            else:
                rows = await self.client.get_messages(
                    entity,
                    offset_id=request.before_id or 0,
                    limit=request.limit,
                    search=request.query if isinstance(request, Search) else None,
                )
        except errors.FloodWaitError:
            raise Busy from None
        return self._checked(chat, rows)

    @staticmethod
    def _checked(chat: Chat, rows: list[Any]) -> list[Message]:
        result = []
        for row in rows:
            if row.chat_id != chat.peer_id:
                raise Denied
            if restricted(row):
                # Сохраняем курсор, не выдавая содержимое защищённого сообщения
                result.append(
                    Message(
                        peer_id=chat.peer_id,
                        id=row.id,
                        sender="",
                        mine=False,
                        date="",
                        text="",
                        truncated=True,
                    )
                )
            else:
                result.append(message(row, chat))
        return result


@asynccontextmanager
async def connected(account: Account) -> AsyncIterator[Telegram]:
    client = client_for(account)
    try:
        await client.connect()
        me = await client.get_me()
        if not me or me.bot or me.id != account.owner:
            raise Denied
        yield Telegram(client, account)
    finally:
        await client.disconnect()
