"""Пакетное чтение с ограничением времени, размера выдачи и числа одновременных запросов."""

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from tg_scope.application.ports import BoundAccount, ChatProtection, HistoryWindow
from tg_scope.application.privacy import safe_label, sensitive
from tg_scope.application.reading import Reading, excerpt
from tg_scope.application.replies import index_rows, parent_id
from tg_scope.domain.models import (
    Busy,
    Collect,
    Denied,
    History,
    Message,
    Policy,
    Search,
    WebOpeningBlocked,
)

type Resolve = Callable[[str], tuple[Reading, dict[str, str]]]
COLUMNS = ["id", "date", "sender", "text", "reply_to", "attributes"]
BUDGET = 320 * 1024


class Changed(Exception):
    """За время обхода источник изменил начало выборки."""


class SearchIndex(Protocol):
    async def discard(self) -> None: ...
    async def match(self, room: str, rows: dict[int, str], term: str) -> set[int]: ...


def compact(m: Message, search: Search | None) -> list[Any]:
    part = excerpt(m.text, search, m.id)
    text = part.pop("text")
    if m.mine:
        part["mine"] = True
    if m.edited:
        part["edited"] = True
    if m.truncated or len(m.text) > 1600:
        part["truncated"] = True
    if m.reply_match == "preview":
        part["reply_match"] = "preview"
    if m.attachment:
        part["media_type"] = m.media_type or "other"
        if m.media_label:
            part["media_label"] = safe_label(m.media_label, 160)
        if m.duration:
            part["duration"] = m.duration
        if m.album_id:
            part["album_id"] = safe_label(m.album_id, 28)
    return [m.id, safe_label(m.date, 64), safe_label(m.sender, 96), text, parent_id(m), part]


async def scan(
    reader: Reading, policy: Policy, key: str, action: Collect, budget: int, db: SearchIndex | None
) -> dict[str, Any]:
    grant = policy.grants.get(key)
    if not grant or grant.rights != "read":
        raise Denied
    if reader.web and key not in policy.web_open_keys:
        raise WebOpeningBlocked
    chat = grant.chat
    source = reader.source
    before = action.before_ids.get(key)
    since = datetime.fromisoformat(action.since) if action.since else None
    term = action.query
    query = Search(chat=key, query=term) if term else None
    output: list[list[Any]] = []
    scanned = 0
    used = 0
    unknown = False
    anchor: tuple[bytes, ...] = ()
    pages = 0
    reason = "limit"
    started = datetime.now(UTC).isoformat()

    def valid() -> None:
        if reader.policies.load() != policy:
            raise Denied

    async with reader.slots:
        valid()
        if isinstance(source, BoundAccount):
            await source.check_identity()
            valid()
        if isinstance(source, ChatProtection):
            await source.check_chat(chat)
            valid()
        while scanned < action.limit:
            take = min(500, action.limit - scanned)
            request = History(chat=key, before_id=before, limit=take)
            fetched = await source.fetch(chat, request)
            pages += 1
            valid()
            rows = sorted(index_rows(chat, fetched).values(), key=lambda m: m.id, reverse=True)
            rows = [m for m in rows if before is None or m.id < before][:take]
            window = isinstance(fetched, HistoryWindow)
            if not rows:
                reason = "window_limit" if window else "end"
                break
            if pages == 1 and not window:
                anchor = reader.history.signature(rows[:25])
            accessible = {m.id: m.text for m in rows if not m.truncated and not sensitive(m.text)}
            hits = set(accessible)
            if term:
                if db:
                    hits = await db.match(
                        reader.scope(key, policy) + f"/{before or 0}", accessible, term
                    )
                    valid()
                else:
                    needle = term.casefold()
                    hits = {i for i, text in accessible.items() if needle in text.casefold()}
            for m in rows:
                if since:
                    try:
                        sent = datetime.fromisoformat(m.date)
                        if sent.tzinfo is None:
                            raise ValueError
                        if sent < since:
                            reason = "since"
                            break
                    except ValueError:
                        unknown = True
                if m.id in accessible and m.id in hits:
                    line = compact(m, query)
                    size = len(json.dumps(line, ensure_ascii=False).encode()) + 2
                    if size > budget:
                        # Даже при 32 чатах самая длинная строка не блокирует продолжение
                        line[3] = line[3][:400]
                        line[5].update(
                            truncated=True, next_text_offset=line[5].get("text_offset", 0) + 400
                        )
                        size = len(json.dumps(line, ensure_ascii=False).encode()) + 2
                    if used + size > budget:
                        reason = "size_limit"
                        break
                    output.append(line)
                    used += size
                elif not term and m.id not in accessible:
                    line = [m.id, None, None, None, None, {"unavailable": True}]
                    if used + 90 > budget:
                        reason = "size_limit"
                        break
                    output.append(line)
                    used += 90
                scanned += 1
                before = m.id
            if reason != "limit":
                break
            if window and isinstance(fetched, HistoryWindow) and fetched.gap:
                reason = "window_limit"
                break
            if before == 1 or (not window and len(rows) < take):
                reason = "end"
                break
            if window and len(rows) < take:
                reason = "window_limit"
                break
        if pages > 1 and anchor:
            # Повторно проверяем начало длинного обхода. При изменении пересобираем страницу
            start = action.before_ids.get(key)
            check = await source.fetch(chat, History(chat=key, limit=25, before_id=start))
            valid()
            current = sorted(index_rows(chat, check).values(), key=lambda m: m.id, reverse=True)
            if (
                reader.history.signature([m for m in current if start is None or m.id < start][:25])
                != anchor
            ):
                raise Changed
        if isinstance(source, BoundAccount):
            await source.check_identity()
        valid()
    complete = reason in ("end", "since") and not unknown and not reader.web
    return {
        "chat": key,
        "messages": output,
        "scanned": scanned,
        "returned": len(output),
        "coverage": "complete" if complete else "partial",
        "status": reason,
        "freshness": "web_window" if reader.web else "source_read",
        "started_at": started,
        "checked_at": datetime.now(UTC).isoformat(),
        "next_before_id": before if reason not in ("end", "since") and scanned else None,
        **({"date_status": "unknown"} if unknown else {}),
    }


async def collect(
    action: Collect, resolve: Resolve, db: SearchIndex | None = None
) -> dict[str, Any]:
    gate = asyncio.Semaphore(4)
    snapshots: dict[str, tuple[Reading, Policy]] = {}

    def failure(key: str, reason: str) -> dict[str, Any]:
        return {"chat": key, "error": reason, "coverage": "partial", "freshness": "unconfirmed"}

    async def read(key: str) -> dict[str, Any]:
        try:
            reader, tags = resolve(key)
            policy = reader.policies.load()
            snapshots[key] = (reader, policy)
            async with asyncio.timeout(45), gate:
                try:
                    result = await scan(
                        reader, policy, key, action, BUDGET // len(action.chats), db
                    )
                except Changed:
                    result = await scan(
                        reader, policy, key, action, BUDGET // len(action.chats), db
                    )
                return {**result, **tags}
        except Changed:
            return failure(key, "source_changed")
        except WebOpeningBlocked:
            return failure(key, "web_open_blocked")
        except Denied:
            return failure(key, "access_denied")
        except Busy:
            return failure(key, "rate_limited")
        except Exception:
            return failure(key, "unavailable")

    groups = await asyncio.gather(*(read(key) for key in action.chats))
    # Повторная проверка сразу перед сборкой, в том числе для чатов, ответивших первыми
    for i, key in enumerate(action.chats):
        if "error" in groups[i]:
            continue
        reader, policy = snapshots[key]
        try:
            if resolve(key)[0] is not reader or reader.policies.load() != policy:
                raise Denied
        except Exception:
            groups[i] = failure(key, "access_denied")
    return {
        "columns": COLUMNS,
        "chats": groups,
        "complete": all(g["coverage"] == "complete" for g in groups),
    }
