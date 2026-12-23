from typing import Any, Protocol, runtime_checkable

from tg_scope.domain.models import Chat, Message, Policy, Read, ReadMedia


class Reader(Protocol):
    async def fetch(self, chat: Chat, request: Read) -> list[Message]: ...


@runtime_checkable
class MessageLookup(Protocol):
    async def by_ids(self, chat: Chat, ids: list[int]) -> list[Message]: ...


class Catalogue(Reader, Protocol):
    async def dialogs(self) -> list[Chat]: ...
    async def latest(self, chat: Chat) -> int: ...


class Decoder(Protocol):
    async def recognize(self, data: bytes, query: ReadMedia, kind: str) -> dict[str, Any]: ...


@runtime_checkable
class RecordingSource(Protocol):
    decoder: Decoder

    async def recording(self, chat: Chat, message_id: int) -> tuple[Message, bytes]: ...


class Policies(Protocol):
    def load(self) -> Policy: ...
    def save(self, policy: Policy) -> None: ...
