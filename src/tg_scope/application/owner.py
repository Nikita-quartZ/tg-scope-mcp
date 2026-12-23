import asyncio
from typing import Any

from pydantic import Field

from tg_scope.application.ports import Catalogue, Policies
from tg_scope.application.reading import clean
from tg_scope.domain.models import Chat, Conflict, Denied, Grant, Key, Model, Policy, Right


class Change(Model):
    revision: int
    grants: dict[Key, list[Right]] = Field(max_length=500)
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

    def snapshot(self) -> dict[str, Any]:
        policy = self.policies.load()
        # Недоступные диалоги тоже можно отозвать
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
                    "missing": k not in self.chats,
                }
                for k, c in all_chats.items()
            ],
            "grants": {k: g.rights for k, g in policy.grants.items()},
        }

    async def change(self, change: Change) -> dict[str, Any]:
        async with self.lock:
            current = self.policies.load()
            if current.revision != change.revision:
                raise Conflict
            allowed: dict[str, Grant] = {}
            for key, rights in change.grants.items():
                old = current.grants.get(key)
                if self.web and "updates" in rights:
                    raise Denied
                if not rights or len(set(rights)) != len(rights):
                    raise Denied
                if (
                    not self.demo
                    and not change.confirmed
                    and (not old or set(rights) - set(old.rights))
                ):
                    raise Denied
                chat = self.chats.get(key)
                if chat is None:
                    if old and rights == old.rights:
                        allowed[key] = old
                        continue
                    raise Denied
                if old and old.chat.peer_id != chat.peer_id:
                    raise Denied
                start = None
                if "updates" in rights:
                    start = old.start_after if old else None
                    if start is None:
                        start = await self.catalogue.latest(chat)
                allowed[key] = Grant(chat=chat, rights=rights, start_after=start)
            if self.policies.load() != current:
                raise Conflict
            self.policies.save(
                Policy(account=current.account, revision=current.revision + 1, grants=allowed)
            )
            return self.snapshot()
