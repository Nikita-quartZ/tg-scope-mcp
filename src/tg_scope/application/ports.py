from collections.abc import Awaitable, Callable
from typing import Any, Protocol, runtime_checkable

from tg_scope.domain.models import Chat, Message, Policy, Read, ReadMedia

type FrameCheck = Callable[[ReadMedia, Chat, Callable[[], bool]], Awaitable[bool]]


@runtime_checkable
class BoundAccount(Protocol):
    async def check_identity(self) -> None: ...


@runtime_checkable
class ChatProtection(Protocol):
    async def check_chat(self, chat: Chat) -> None: ...


class HistoryWindow(list[Message]):
    """Ограниченная выборка. Короткая страница не доказывает, что история закончилась."""

    gap: bool = False
    oldest: int | None = None


class Reader(Protocol):
    async def fetch(self, chat: Chat, request: Read) -> list[Message]: ...


@runtime_checkable
class MessageLookup(Protocol):
    async def by_ids(self, chat: Chat, ids: list[int]) -> list[Message]: ...


@runtime_checkable
class FileSource(Protocol):
    async def document(self, chat: Chat, message_id: int) -> tuple[Message, bytes]: ...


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


@runtime_checkable
class DeferredSelection(Protocol):
    pending: set[str]

    def save_selection(self, policy: Policy, pending: set[str]) -> None: ...
