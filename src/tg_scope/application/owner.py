import asyncio
from collections.abc import Callable
from typing import Any, Literal

from pydantic import Field

from tg_scope.application.ports import Catalogue, Policies
from tg_scope.application.reading import clean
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
        rows = sorted({m.id: m for m in messages}.values(), key=lambda m: m.id)[-query.limit :]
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
                    "duration": m.duration,
                    "id": m.id,
                    "reply": m.reply_to,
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

    def snapshot(self) -> dict[str, Any]:
        policy = self.policies.load()
        # Недоступные диалоги тоже можно отозвать
        cards: dict[str, Card] = getattr(self.catalogue, "cards", {})
        all_chats = self.chats | {
            k: g.chat for k, g in policy.grants.items() if k not in self.chats
        }
        return {
            "demo": self.demo,
            "web": self.web,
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
            ],
            "grants": {
                k: "read" if g.rights == "read" else "legacy" for k, g in policy.grants.items()
            },
            "legacy": {k: g.operations for k, g in policy.grants.items() if g.rights != "read"},
        }

    async def change(
        self, change: Change, *, valid: Callable[[], bool] | None = None
    ) -> dict[str, Any]:
        async with self.lock:
            current = self.policies.load()
            if current.revision != change.revision:
                raise Conflict
            allowed: dict[str, Grant] = {}
            for key, access in change.grants.items():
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
            if self.policies.load() != current:
                raise Conflict
            if valid is not None and not valid():
                raise Denied
            self.policies.save(
                Policy(account=current.account, revision=current.revision + 1, grants=allowed)
            )
            return self.snapshot()
