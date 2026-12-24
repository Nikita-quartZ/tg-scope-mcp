"""Контракт чтения. Здесь нет зависимостей от Telegram, MCP или панели."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

type Right = Literal["history", "search", "context", "updates"]
type Key = Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,48}$")]
type Position = Annotated[int, Field(ge=0, le=2**31 - 1)]
type Positive = Annotated[int, Field(gt=0, le=2**31 - 1)]
type HistoryCount = Annotated[int, Field(ge=1, le=500)]
type Count = Annotated[int, Field(ge=1, le=25)]
type Term = Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class ListChats(Model):
    op: Literal["list_chats"] = "list_chats"


class Page(Model):
    chat: Key
    limit: Count = 15
    before_id: Positive | None = None


class History(Page):
    op: Literal["history"] = "history"
    limit: HistoryCount = 15
    refresh: bool = False

    @property
    def bulk(self) -> bool:
        return self.limit > 25


class Search(Page):
    op: Literal["search"] = "search"
    query: Term
    cursor: Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{24}$")] | None = None

    @model_validator(mode="after")
    def single_position(self) -> "Search":
        if self.cursor and self.before_id is not None:
            raise ValueError("Укажи одну позицию поиска")
        return self


class Context(Model):
    op: Literal["context"] = "context"
    chat: Key
    message_id: Positive
    radius: Annotated[int, Field(ge=1, le=10)] = 4
    mode: Literal["nearby", "thread"] = "nearby"
    text_offset: Annotated[int, Field(ge=0, le=100000)] = 0
    after_id: Position = 0

    @model_validator(mode="after")
    def cursor_for_thread(self) -> "Context":
        if self.after_id and (self.mode != "thread" or self.after_id < self.message_id):
            raise ValueError("Курсор должен относиться к ответам после сообщения")
        return self


class Updates(Model):
    op: Literal["updates"] = "updates"
    chat: Key
    after_id: Position = 0
    limit: Count = 15


class ReadMedia(Model):
    op: Literal["read_media"] = "read_media"
    chat: Key
    message_id: Positive
    start_seconds: Annotated[int, Field(ge=0, le=3600)] = 0
    include_frames: bool = False


class ReadFile(Model):
    op: Literal["read_file"] = "read_file"
    chat: Key
    message_id: Positive
    offset: Annotated[int, Field(ge=0, le=1048576)] = 0


class Collect(Model):
    op: Literal["collect"] = "collect"
    chats: list[Key] = Field(min_length=1, max_length=32)
    before_ids: dict[Key, Positive] = Field(default_factory=dict, max_length=32)
    limit: Annotated[int, Field(ge=1, le=5000)] = 500
    query: Term | None = None
    since: Annotated[str, Field(max_length=40)] | None = None

    @model_validator(mode="after")
    def boundaries(self) -> "Collect":
        from datetime import datetime

        if len(set(self.chats)) != len(self.chats) or not self.before_ids.keys() <= set(self.chats):
            raise ValueError("Проверь ключи чатов")
        if self.since is not None and datetime.fromisoformat(self.since).tzinfo is None:
            raise ValueError("Нужен часовой пояс")
        return self


class AccessRequest(Model):
    op: Literal["request_access"] = "request_access"
    action: Literal["grant", "revoke"]
    chat: Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
    profile: Annotated[str, Field(min_length=1, max_length=38, pattern=r"\S")] | None = None


class ModeRequest(Model):
    op: Literal["request_client_mode"] = "request_client_mode"
    client: Literal["codex", "claude"]
    group: Literal["listing", "reading"]
    mode: Literal["ask", "allow", "deny"]


type Read = History | Search | Context | Updates
type Request = ListChats | Read | ReadMedia | ReadFile | Collect
type WireRequest = Annotated[Request | AccessRequest | ModeRequest, Field(discriminator="op")]


class Packet(RootModel[WireRequest]):
    """Входной пакет с обязательным указанием операции."""


class Card(Model):
    """Краткое представление диалога только для панели владельца."""

    avatar: str = Field(
        default="",
        max_length=24576,
        pattern=r"^(?:data:image/(?:webp|jpeg);base64,[a-zA-Z0-9+/=]+)?$",
    )
    preview: str = Field(default="", max_length=160)
    unread: int = Field(default=0, ge=0)
    pinned: bool = False


class Chat(Model):
    key: Key
    title: str
    kind: Literal["user", "group", "channel"]
    peer_id: int
    access_hash: int = 0
    activity: str = Field(default="", exclude=True)


class Grant(Model):
    chat: Chat
    # Списки встречаются только в старых хранилищах. Автоматически не расширяем их
    rights: Literal["read"] | Annotated[list[Right], Field(min_length=1, max_length=4)]
    start_after: Position | None = None

    @property
    def operations(self) -> list[Right]:
        if self.rights != "read":
            return self.rights
        ops: list[Right] = ["history", "search", "context"]
        if self.start_after is not None:
            ops.append("updates")
        return ops

    @model_validator(mode="after")
    def validate_grant(self) -> "Grant":
        if (self.start_after is not None) != ("updates" in self.operations):
            raise ValueError("Нужна граница новых сообщений")
        if len(set(self.operations)) != len(self.operations) or self.chat.peer_id == 777000:
            raise ValueError("Некорректные права")
        return self


class Policy(Model):
    account: int
    web_open_keys: frozenset[Key] = Field(default_factory=frozenset, max_length=500)
    revision: int = 0
    grants: dict[Key, Grant] = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique_peers(self) -> "Policy":
        if any(key != g.chat.key for key, g in self.grants.items()):
            raise ValueError("Неверный ключ")
        if len({g.chat.peer_id for g in self.grants.values()}) != len(self.grants):
            raise ValueError("Повтор чата")
        return self


type MediaType = Literal[
    "voice",
    "video",
    "round",
    "photo",
    "sticker",
    "audio",
    "document",
    "gif",
    "poll",
    "contact",
    "location",
    "other",
]
RECORDINGS = frozenset({"voice", "video", "round"})
MAX_RECORDING = 32 * 1024 * 1024
MAX_DOCUMENT = 1024 * 1024
TEXT_SUFFIXES = (".txt", ".csv", ".md", ".tsv", ".json")


class Message(Model):
    peer_id: int
    id: Positive
    date: str
    sender: str
    mine: bool
    text: str
    reply_to: Positive | None = None
    has_reply: bool = False
    reply_match: Literal["id", "preview"] = "id"
    quote: str = Field(default="", exclude=True)
    day: str = Field(default="", exclude=True)
    media_type: MediaType | None = None
    duration: Annotated[int, Field(ge=0, le=86400)] | None = None
    attachment: bool = False
    media_label: str = ""
    file_size: int | None = None
    mime_type: str = ""
    album_id: str = ""
    edited: bool = False
    truncated: bool = False


class Denied(Exception):
    """Клиенту не сообщаем, существует ли скрытый чат."""


class WebOpeningBlocked(Exception):
    """Владелец не разрешил открытие диалога веб-клиентом."""


class Conflict(Exception):
    """Настройки изменены другим владельцем панели."""


class Busy(Exception):
    """Источник временно ограничил запросы."""
