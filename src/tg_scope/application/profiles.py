"""Маршрутизация по ключу чата, независимо от выбранной вкладки владельца."""

from collections import Counter
from dataclasses import dataclass
from typing import Any

from tg_scope.application.owner import Owner
from tg_scope.application.privacy import safe_label
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Denied, ListChats, Request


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
        self.items: dict[str, Profile] = {}

    def register(self, profile: Profile) -> None:
        if profile.key in self.items or any(
            p.label.casefold() == profile.label.casefold() for p in self.items.values()
        ):
            raise Denied
        self.items[profile.key] = profile

    def get(self, key: str) -> Profile:
        if key not in self.items:
            raise Denied
        return self.items[key]

    async def run(self, action: Request) -> dict[str, Any]:
        if isinstance(action, ListChats):
            rows: list[dict[str, Any]] = []
            for profile in self.items.values():
                listing = await profile.reading.run(action)
                rows.extend({**row, **profile.metadata()} for row in listing["chats"])
            occurrences = Counter(row["chat"] for row in rows)
            return {"chats": [row for row in rows if occurrences[row["chat"]] == 1]}
        matches = [
            p for p in self.items.values() if action.chat in p.reading.policies.load().grants
        ]
        if len(matches) != 1:
            raise Denied
        profile = matches[0]
        result = await profile.reading.run(action)
        if self.items.get(profile.key) is not profile:
            raise Denied
        return {**result, **profile.metadata()}
