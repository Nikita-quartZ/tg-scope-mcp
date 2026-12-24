"""Маршрутизация по ключу чата, независимо от выбранной вкладки владельца."""

from collections import Counter
from dataclasses import dataclass
from typing import Any

from tg_scope.application.collect import SearchIndex, collect
from tg_scope.application.owner import Owner
from tg_scope.application.ports import FrameCheck
from tg_scope.application.privacy import safe_label
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Collect, Denied, ListChats, Request


@dataclass(frozen=True)
class Profile:
    key: str
    label: str
    identity: str
    owner: Owner
    reading: Reading

    def metadata(self) -> dict[str, str]:
        tags = {"profile": safe_label(self.label, 38)}
        if self.owner.web:
            tags["scope"] = "web_window"
        return tags


class Profiles:
    def __init__(self) -> None:
        self.db: SearchIndex | None = None
        self.items: dict[str, Profile] = {}

    def register(self, profile: Profile) -> None:
        if profile.key in self.items or any(
            p.label.casefold() == profile.label.casefold() for p in self.items.values()
        ):
            raise Denied

        async def invalidate() -> None:
            profile.reading.invalidate()
            if self.db:
                await self.db.discard()

        profile.owner.invalidate = invalidate
        self.items[profile.key] = profile

    def get(self, key: str) -> Profile:
        if key not in self.items:
            raise Denied
        return self.items[key]

    def resolve(self, chat: str) -> Profile:
        matches = [p for p in self.items.values() if chat in p.reading.policies.load().grants]
        if len(matches) != 1:
            raise Denied
        return matches[0]

    async def run(
        self, action: Request, *, confirm_frames: FrameCheck | None = None
    ) -> dict[str, Any]:
        if isinstance(action, Collect):

            def resolve(key: str) -> tuple[Reading, dict[str, str]]:
                target = self.resolve(key)
                return target.reading, target.metadata()

            return await collect(action, resolve, self.db)
        if isinstance(action, ListChats):
            rows: list[dict[str, Any]] = []
            snapshot = [(p, p.reading.policies.load()) for p in self.items.values()]
            for profile, _ in snapshot:
                listing = await profile.reading.run(action)
                rows.extend({**row, **profile.metadata()} for row in listing["chats"])
            if len(self.items) != len(snapshot) or any(
                self.items.get(p.key) is not p or p.reading.policies.load() != policy
                for p, policy in snapshot
            ):
                raise Denied
            occurrences = Counter(row["chat"] for row in rows)
            return {"chats": [row for row in rows if occurrences[row["chat"]] == 1]}
        profile = self.resolve(action.chat)
        result = await profile.reading.run(action, confirm_frames=confirm_frames)
        if self.resolve(action.chat) is not profile:
            raise Denied
        return {**result, **profile.metadata()}
