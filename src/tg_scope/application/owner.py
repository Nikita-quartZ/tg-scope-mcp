import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import Field

from tg_scope.application.ports import BoundAccount, Catalogue, DeferredSelection, Policies
from tg_scope.application.reading import clean
from tg_scope.application.replies import index_rows, parent_id, preview, supplement
from tg_scope.domain.models import (
    Card,
    Chat,
    Conflict,
    Denied,
    Grant,
    History,
    Key,
    Model,
    Policy,
    ReadMedia,
)


class Conversation(Model):
    chat: Key


class Change(Model):
    web_open_keys: list[Key] | None = Field(default=None, max_length=500)
    revision: int
    grants: dict[Key, Literal["read", "legacy"]] = Field(max_length=500)
    confirmed: bool = False


class Owner:
    def __init__(
        self, catalogue: Catalogue, policies: Policies, demo: bool, *, web: bool = False
    ) -> None:
        self.catalogue = catalogue
        self.policies = policies
        self.demo = demo
        self.web = web
        self.chats: dict[str, Chat] = {}
        self.lock = asyncio.Lock()
        self.invalidate: Callable[[], Awaitable[None]] | None = None

    async def view(self) -> dict[str, Any]:
        async with self.lock:
            chats = await self.catalogue.dialogs()
            self.chats = {c.key: c for c in chats if c.peer_id != 777000}
            return self.snapshot()

    async def conversation(self, request: Conversation) -> dict[str, Any]:
        """Лента в панели владельца. Не предоставляет прав через MCP"""
        chat = self.chats.get(request.chat)
        if chat is None or chat.peer_id == 777000:
            raise Denied
        query = History(chat=chat.key, limit=25)
        messages = await self.catalogue.fetch(chat, query)
        if self.chats.get(request.chat) != chat or any(m.peer_id != chat.peer_id for m in messages):
            raise Denied
        index = index_rows(chat, messages)
        rows = sorted(index.values(), key=lambda m: m.id)[-query.limit :]
        await supplement(
            self.catalogue,
            chat,
            index,
            {ident for m in rows if (ident := parent_id(m))},
            lambda: self.chats.get(request.chat) == chat,
        )

        return {
            "chat": chat.key,
            "messages": [
                {
                    "sender": clean(m.sender, 96),
                    "mine": m.mine,
                    "date": clean(m.date, 64),
                    "text": clean(m.text, 4096),
                    "attachment": m.attachment,
                    "media_type": m.media_type,
                    "media_label": clean(m.media_label, 160),
                    "edited": m.edited,
                    "duration": m.duration,
                    "id": m.id,
                    "reply": parent_id(m),
                    "reply_preview": preview(m, index),
                    "day": clean(m.day, 64),
                    "truncated": m.truncated or len(m.text) > 4096,
                }
                for m in rows
            ],
        }

    async def recording(self, request: ReadMedia) -> dict[str, Any]:
        from tg_scope.application.media import inspect_recording

        chat = self.chats.get(request.chat)
        if not chat or chat.peer_id == 777000:
            raise Denied
        return await inspect_recording(
            self.catalogue, chat, request, lambda: self.chats.get(chat.key) == chat
        )

    def deferred(self) -> set[str]:
        if self.web and isinstance(self.policies, DeferredSelection):
            return set(self.policies.pending)
        return set()

    def snapshot(self) -> dict[str, Any]:
        policy = self.policies.load()
        # Недоступные диалоги тоже можно отозвать
        cards: dict[str, Card] = getattr(self.catalogue, "cards", {})
        all_chats = self.chats | {
            k: g.chat for k, g in policy.grants.items() if k not in self.chats
        }
        pending = sorted(self.deferred())
        return {
            "deferred": pending,
            "demo": self.demo,
            "web": self.web,
            "web_open_keys": sorted(policy.web_open_keys),
            "revision": policy.revision,
            "chats": [
                {
                    "key": k,
                    "title": clean(c.title, 100),
                    "kind": c.kind,
                    "activity": clean(c.activity, 48),
                    **(cards[k].model_dump() if k in self.chats and k in cards else {}),
                    "missing": k not in self.chats,
                }
                for k, c in all_chats.items()
            ]
            + [
                {
                    "key": k,
                    "title": "Недоступный чат · " + k[-6:],
                    "kind": "group",
                    "activity": "",
                    "avatar": "",
                    "preview": "Выбор сохранён до загрузки чата",
                    "unread": 0,
                    "pinned": False,
                    "missing": True,
                    "deferred": True,
                }
                for k in pending
            ],
            "grants": {
                k: "read" if g.rights == "read" else "legacy" for k, g in policy.grants.items()
            }
            | dict.fromkeys(pending, "read"),
            "legacy": {k: g.operations for k, g in policy.grants.items() if g.rights != "read"},
        }

    async def change(
        self, change: Change, *, valid: Callable[[], bool] | None = None
    ) -> dict[str, Any]:
        async with self.lock:
            current = self.policies.load()
            if current.revision != change.revision:
                raise Conflict
            # Клиент, меняющий только список чатов, не расширяет разрешение на открытие
            opening = current.web_open_keys.intersection(change.grants)
            if change.web_open_keys is not None:
                opening = frozenset(change.web_open_keys)
                if (
                    not self.web
                    or len(opening) != len(change.web_open_keys)
                    or not opening <= change.grants.keys()
                ):
                    raise Denied
                added = opening - current.web_open_keys
                if added and (
                    not change.confirmed
                    or not added <= self.chats.keys()
                    or added & self.deferred()
                ):
                    raise Denied
            allowed: dict[str, Grant] = {}
            deferred = self.deferred()
            for key, access in change.grants.items():
                if key in deferred:
                    if access != "read":
                        raise Denied
                    continue
                old = current.grants.get(key)
                chat = self.chats.get(key)
                if old and chat and old.chat.peer_id != chat.peer_id:
                    raise Denied
                if access == "legacy":
                    if not old or old.rights == "read":
                        raise Denied
                    allowed[key] = old
                    continue
                if old and old.rights == "read":
                    allowed[key] = old if chat is None else old.model_copy(update={"chat": chat})
                    continue
                if chat is None or (not self.demo and not change.confirmed):
                    raise Denied
                start = None if self.web else await self.catalogue.latest(chat)
                allowed[key] = Grant(chat=chat, rights="read", start_after=start)
            if allowed and isinstance(self.catalogue, BoundAccount):
                await self.catalogue.check_identity()
            if self.policies.load() != current:
                raise Conflict
            if valid is not None and not valid():
                raise Denied
            updated = Policy(
                account=current.account,
                revision=current.revision + 1,
                grants=allowed,
                web_open_keys=opening,
            )
            if self.web and isinstance(self.policies, DeferredSelection):
                self.policies.save_selection(updated, deferred.intersection(change.grants))
            else:
                self.policies.save(updated)
            if self.invalidate:
                await self.invalidate()
            return self.snapshot()
