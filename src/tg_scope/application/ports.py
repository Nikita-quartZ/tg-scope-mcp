from typing import Protocol

from tg_scope.domain.models import Chat, Message, Policy, Read


class Reader(Protocol):
    async def fetch(self, chat: Chat, request: Read) -> list[Message]: ...


class Catalogue(Reader, Protocol):
    async def dialogs(self) -> list[Chat]: ...
    async def latest(self, chat: Chat) -> int: ...


class Policies(Protocol):
    def load(self) -> Policy: ...
    def save(self, policy: Policy) -> None: ...
