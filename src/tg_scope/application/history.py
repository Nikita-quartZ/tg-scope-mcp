"""Короткий кеш больших страниц после фильтрации, отдельно для каждого Reading."""

import asyncio
import json
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from tg_scope.domain.models import History, Policy

TTL = 120
MAX_BYTES = 4 * 1024 * 1024
PAGE_BYTES = 192 * 1024
type Cursor = tuple[str, int | None]


@dataclass(frozen=True)
class Batch:
    created: float
    items: tuple[tuple[int, bytes], ...]
    size: int
    status: str


def encode(rows: list[dict[str, Any]], status: str) -> Batch:
    items = tuple(
        (row["id"], json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode())
        for row in rows
    )
    return Batch(asyncio.get_running_loop().time(), items, sum(len(b) for _, b in items), status)


def page(batch: Batch, request: History, *, cached: bool) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    used = 0
    status = batch.status
    for ident, raw in batch.items:
        if request.before_id is not None and ident >= request.before_id:
            continue
        if len(messages) == request.limit:
            status = "more"
            break
        used += len(raw) + 1
        if messages and used > PAGE_BYTES:
            status = "size_limit"
            break
        messages.append(json.loads(raw))
    cursor = messages[-1]["id"] if messages and status not in {"start", "end"} else None
    return {
        "chat": request.chat,
        "messages": messages,
        "next_before_id": cursor,
        "history_status": status,
        "cached": cached,
        "age_seconds": int(asyncio.get_running_loop().time() - batch.created),
    }


class HistoryCache:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self._policy: Policy | None = None
        self._entries: OrderedDict[Cursor, tuple[Batch, asyncio.TimerHandle]] = OrderedDict()
        self._size = 0

    def _drop(self, key: Cursor) -> None:
        batch, timer = self._entries.pop(key)
        timer.cancel()
        self._size -= batch.size

    def invalidate(self, chat: str | None = None) -> None:
        for key in list(self._entries):
            if chat is None or key[0] == chat:
                self._drop(key)

    def sync(self, policy: Policy) -> None:
        if self._policy != policy:
            self.invalidate()
            self._policy = policy

    def put(self, request: History, batch: Batch) -> None:
        if not batch.items or batch.size > MAX_BYTES:
            return
        key = (request.chat, request.before_id)
        if key in self._entries:
            self._drop(key)
        while self._size + batch.size > MAX_BYTES or len(self._entries) >= 8:
            self._drop(next(iter(self._entries)))
        expiry = asyncio.get_running_loop().call_at(batch.created + TTL, self._drop, key)
        self._entries[key] = (batch, expiry)
        self._size += batch.size

    def get(self, request: History) -> Batch | None:
        now = asyncio.get_running_loop().time()
        for key in reversed(self._entries):
            batch, _ = self._entries[key]
            if key[0] != request.chat or now >= batch.created + TTL:
                continue
            ids = [ident for ident, _ in batch.items]
            if request.before_id == key[1]:
                offset = 0
            elif request.before_id is not None and ids[-1] <= request.before_id <= ids[0]:
                offset = sum(ident >= request.before_id for ident in ids)
            else:
                continue
            # Неполная выборка не должна мешать следующей попытке дозагрузки
            if (
                len(ids) - offset >= request.limit
                or batch.status in {"start", "end"}
                or sum(len(row) + 1 for _, row in batch.items[offset:]) > PAGE_BYTES
            ):
                self._entries.move_to_end(key)
                return batch
        return None
