import asyncio
import secrets
import time
from collections import OrderedDict
from copy import deepcopy
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tg_scope.application.collect import SearchIndex
from unicodedata import category

from tg_scope.application import history
from tg_scope.application.ports import (
    BoundAccount,
    ChatProtection,
    FileSource,
    FrameCheck,
    HistoryWindow,
    MessageLookup,
    Policies,
    Reader,
    RecordingSource,
)
from tg_scope.application.privacy import HIDDEN, safe_label, sensitive
from tg_scope.application.replies import index_rows, parent_id, preview, supplement, thread
from tg_scope.domain.models import (
    Collect,
    Context,
    Denied,
    History,
    ListChats,
    Policy,
    ReadFile,
    ReadMedia,
    Request,
    Search,
    Updates,
    WebOpeningBlocked,
)


def clean(value: str, size: int) -> str:
    return "".join(c for c in value[:size] if c == "\n" or category(c) not in {"Cf", "Cc", "Cs"})


def excerpt(text: str, action: Request | None, ident: int) -> dict[str, Any]:
    offset = 0
    if isinstance(action, Context) and ident == action.message_id:
        offset = action.text_offset
    elif isinstance(action, Search) and len(text) > 1600:
        import re

        match = re.search(re.escape(action.query), text, flags=re.IGNORECASE)
        if match:
            offset = max(0, min(len(text) - 1600, match.start() - 500))
    return {
        "text": clean(text[offset:], 1600),
        **({"text_offset": offset} if offset else {}),
        **({"next_text_offset": offset + 1600} if len(text) > offset + 1600 else {}),
    }


class Reading:
    def __init__(self, source: Reader, policies: Policies, *, web: bool = False) -> None:
        self.source = source
        self.policies = policies
        self.history = history.HistoryCache()
        self.web = web
        self._active: dict[tuple[History, int, int], asyncio.Future[dict[str, Any]]] = {}
        self._positions: OrderedDict[str, tuple[float, str, str, int, int, int]] = OrderedDict()
        self.db: SearchIndex | None = None
        self._instance = secrets.token_hex(16)
        self.slots = asyncio.Semaphore(1 if web else 3)

    def invalidate(self) -> None:
        self._positions.clear()
        self._active.clear()
        self.history.invalidate()

    def scope(self, key: str, policy: Policy) -> str:
        return f"{self._instance}/{policy.revision}/{key}"

    def _resume(self, action: Search, policy: Policy) -> Search:
        if action.cursor is None:
            return action
        position = self._positions.get(action.cursor)
        if (
            position is None
            or time.monotonic() >= position[0]
            or position[1:5] != (action.chat, action.query, policy.account, policy.revision)
        ):
            raise Denied
        return action.model_copy(update={"before_id": position[-1], "cursor": None})

    def _cursor(self, action: Search, policy: Policy, oldest: int) -> str:
        token = secrets.token_urlsafe(18)
        self._positions[token] = (
            time.monotonic() + 300,
            action.chat,
            action.query,
            policy.account,
            policy.revision,
            oldest,
        )
        while len(self._positions) > 128:
            self._positions.popitem(last=False)
        return token

    async def run(
        self, action: Request, *, confirm_frames: FrameCheck | None = None
    ) -> dict[str, Any]:
        if isinstance(action, Collect):
            from tg_scope.application.collect import collect

            return await collect(action, lambda _key: (self, {}), self.db)
        policy = self.policies.load()
        if not isinstance(action, History) or not action.bulk or action.refresh:
            async with self.slots:
                if self.policies.load() != policy:
                    raise Denied
                return await self._read(action, confirm_frames)
        key = (action, policy.account, policy.revision)
        # Объединяем только совпадающие запросы, уже ожидающие одну загрузку
        if pending := self._active.get(key):
            shared = await asyncio.shield(pending)
            if isinstance(self.source, BoundAccount):
                await self.source.check_identity()
            if self.policies.load() != policy:
                raise Denied
            return {**deepcopy(shared), "cached": True, "shared": True}
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._active[key] = future
        try:
            await asyncio.sleep(0)
            async with self.slots:
                if self.policies.load() != policy:
                    raise Denied
                result = await self._read(action, confirm_frames)
            future.set_result(deepcopy(result))
            return result
        except BaseException as exc:
            future.set_exception(exc if isinstance(exc, Exception) else TimeoutError())
            future.exception()
            raise
        finally:
            if self._active.get(key) is future:
                self._active.pop(key)

    async def _read(self, action: Request, confirm_frames: FrameCheck | None) -> dict[str, Any]:
        policy = self.policies.load()
        self.history.sync(policy)
        if isinstance(action, ListChats):
            if policy.grants and isinstance(self.source, BoundAccount):
                await self.source.check_identity()
                if self.policies.load() != policy:
                    raise Denied
            return {
                "chats": [
                    {
                        "chat": key,
                        "title": safe_label(g.chat.title, 100),
                        "rights": g.operations,
                        "can_read_media": g.rights == "read"
                        and isinstance(self.source, RecordingSource),
                        "start_after": g.start_after,
                        "can_read_file": g.rights == "read" and isinstance(self.source, FileSource),
                        **(
                            {"web_open_allowed": key in policy.web_open_keys, "may_mark_read": True}
                            if self.web
                            else {}
                        ),
                    }
                    for key, g in policy.grants.items()
                ]
            }

        if isinstance(action, Collect):
            raise Denied
        grant = policy.grants.get(action.chat)
        if not grant:
            raise Denied
        if self.web and action.chat not in policy.web_open_keys:
            raise WebOpeningBlocked
        if isinstance(action, (ReadMedia, ReadFile)):
            if grant.rights != "read":
                raise Denied
            if isinstance(self.source, BoundAccount):
                await self.source.check_identity()
                if self.policies.load() != policy:
                    raise Denied
        if isinstance(action, ReadFile):
            if not isinstance(self.source, FileSource):
                return {"error": "unsupported_file"}
            from tg_scope.application.media import inspect_document

            file = await inspect_document(self.source, grant.chat, action)
            if isinstance(self.source, BoundAccount):
                await self.source.check_identity()
            if self.policies.load() != policy:
                raise Denied
            return file
        if isinstance(action, ReadMedia):
            from tg_scope.application.media import inspect_recording

            def valid() -> bool:
                return self.policies.load() == policy

            query = (
                action if confirm_frames else action.model_copy(update={"include_frames": False})
            )
            result = await inspect_recording(self.source, grant.chat, query, valid)
            video = result.get("media_type") in ("video", "round")
            requested = video and action.include_frames
            approved = False
            if requested and result.get("frames") and confirm_frames is not None:
                approved = await confirm_frames(action, grant.chat, valid) is True
            if not approved:
                frames = result.pop("frames", None)
                result.pop("frame_seconds", None)
                if requested:
                    result["frames_status"] = (
                        "not_approved" if frames or confirm_frames is None else "unavailable"
                    )
            if isinstance(self.source, BoundAccount):
                await self.source.check_identity()
            if not valid():
                raise Denied
            return result
        if not grant or action.op not in grant.operations:
            raise Denied
        if isinstance(self.source, ChatProtection):
            await self.source.check_chat(grant.chat)
            if self.policies.load() != policy:
                raise Denied
        version = None
        if isinstance(action, Search):
            action = self._resume(action, policy)
        if isinstance(action, History):
            if action.refresh:
                self.history.invalidate(action.chat)
                for key in list(self._active):
                    if key[0].chat == action.chat:
                        self._active.pop(key)
            version = self.history.versions.setdefault(action.chat, object())
            if (
                action.bulk
                and self.history.get(action) is not None
                and isinstance(self.source, BoundAccount)
            ):
                await self.source.check_identity()
                if self.policies.load() != policy:
                    raise Denied
        if isinstance(action, Context) and action.mode == "thread" and grant.rights != "read":
            raise Denied
        if isinstance(action, Updates):
            action = action.model_copy(
                update={"after_id": max(action.after_id, grant.start_after or 0)}
            )
        rows = await self.source.fetch(grant.chat, action)
        # Отзыв применяется даже к запросам, которые уже ждут ответа Telegram
        if self.policies.load() != policy:
            raise Denied

        if isinstance(action, History) and self.history.versions.get(action.chat) is not version:
            # За время чтения владелец или другой клиент уже обновил страницу
            version = self.history.versions.get(action.chat)
            rows = await self.source.fetch(grant.chat, action)
            if (
                self.policies.load() != policy
                or self.history.versions.get(action.chat) is not version
            ):
                raise Denied
        index = index_rows(grant.chat, rows)
        items = sorted(index.values(), key=lambda m: m.id)
        signature: tuple[bytes, ...] = ()
        if isinstance(action, History) and action.bulk:
            ordered = [
                m for m in reversed(items) if action.before_id is None or m.id < action.before_id
            ][: action.limit]
            signature = self.history.signature(ordered)
            status = "more" if len(ordered) == action.limit else "end"
            if isinstance(rows, HistoryWindow):
                status = (
                    "start"
                    if ordered and ordered[-1].id == 1
                    else "more"
                    if len(ordered) == action.limit
                    else "window_limit"
                )
            if (
                not (isinstance(rows, HistoryWindow) and rows.gap)
                and not action.refresh
                and (batch := self.history.verified(action, signature, status))
            ):
                return history.page(batch, action, cached=True)
        hidden = {m.id for m in items if sensitive(m.text)}
        # В API скрытое совпадение занимает место на странице. Не отдаём его номер
        # в курсоре и по возможности добираем доступные результаты со следующих страниц
        incomplete_search = False
        if isinstance(action, Search):
            visible_hits = [m for m in items if not m.truncated and m.id not in hidden]
            if isinstance(self.source, MessageLookup):
                cursor = action.before_id
                for _ in range(3):
                    if len(visible_hits) >= action.limit or len(items) < action.limit:
                        break
                    search_oldest = items[0].id
                    if search_oldest <= 1 or (cursor is not None and search_oldest >= cursor):
                        break
                    cursor = search_oldest
                    search_page = action.model_copy(update={"before_id": cursor})
                    extra = index_rows(grant.chat, await self.source.fetch(grant.chat, search_page))
                    if self.policies.load() != policy or any(k >= cursor for k in extra):
                        raise Denied
                    items = sorted(extra.values(), key=lambda m: m.id)
                    index.update(extra)
                    visible_hits = [
                        m for m in items if not m.truncated and not sensitive(m.text)
                    ] + visible_hits
                incomplete_search = len(visible_hits) < action.limit and len(items) == action.limit
            items = visible_hits
        result = {"chat": action.chat}
        if (
            isinstance(rows, HistoryWindow)
            and isinstance(action, Context)
            and action.message_id not in index
        ):
            result["context_status"] = "window_limit"
        if isinstance(action, Updates):
            items = [m for m in items if m.id > action.after_id][: action.limit]
            result["next_after_id"] = items[-1].id if items else action.after_id
        elif isinstance(action, Context) and action.mode == "thread":
            items, meta = await thread(
                self.source, grant.chat, action, index, lambda: self.policies.load() == policy
            )
            if isinstance(rows, HistoryWindow):
                result["context_status"] = "window_limit"
                if meta["ancestry"] == "root" and not any(m.id < action.message_id for m in items):
                    meta["ancestry"] = "unconfirmed"
            result.update(meta)
            hidden = {m.id for m in items if sensitive(m.text)}
        elif isinstance(action, Context):
            target = [m for m in items if m.id == action.message_id]
            left = [m for m in items if m.id < action.message_id][-action.radius :]
            right = [m for m in items if m.id > action.message_id][: action.radius]
            items = left + target + right if target else []
        else:
            items = [m for m in items if action.before_id is None or m.id < action.before_id]
            items = items[-action.limit :][::-1]
            result["next_before_id"] = items[-1].id if len(items) == action.limit else None
            if isinstance(action, Search):
                if incomplete_search or isinstance(rows, HistoryWindow):
                    result["search_status"] = "window_limit"
                    if items:
                        result["next_before_id"] = items[-1].id
                    elif (
                        isinstance(rows, HistoryWindow)
                        and rows.oldest
                        and rows.oldest > 1
                        and (action.before_id is None or rows.oldest < action.before_id)
                    ):
                        result["next_cursor"] = self._cursor(action, policy, rows.oldest)
                    elif incomplete_search and index and min(index) > 1:
                        result["next_cursor"] = self._cursor(action, policy, min(index))
            elif isinstance(rows, HistoryWindow):
                oldest = items[-1].id if items else None
                result["next_before_id"] = oldest if oldest and oldest > 1 else None
                result["history_status"] = (
                    "start"
                    if oldest == 1
                    else "more"
                    if len(items) == action.limit
                    else "window_limit"
                )

        bulk = isinstance(action, History) and action.bulk
        visible = {m.id: m for m in items}
        if (
            grant.rights == "read"
            and not bulk
            and not isinstance(action, Updates)
            and not (isinstance(action, Context) and action.mode == "thread")
        ):
            # Загружаем оригиналы одной пачкой. Для обновлений не раскрываем содержимое
            # до выданной границы, для цепочки соблюдаем выбранную глубину
            originals = {ident for m in items if m.id not in hidden and (ident := parent_id(m))}
            await supplement(
                self.source, grant.chat, index, originals, lambda: self.policies.load() == policy
            )
            visible = index
        if self.policies.load() != policy:
            raise Denied
        result["messages"] = [
            {"id": m.id, "text": HIDDEN, "redacted": True}
            if m.id in hidden
            else {
                "id": m.id,
                "date": safe_label(m.date, 64),
                **({"edited": True} if m.edited else {}),
                **({"date_status": "unknown"} if not m.date else {}),
                "sender": safe_label(m.sender, 96),
                "mine": m.mine,
                **excerpt(m.text, action, m.id),
                **({"file_size": m.file_size} if m.file_size else {}),
                **({"mime_type": safe_label(m.mime_type, 90)} if m.mime_type else {}),
                **({"album_id": safe_label(m.album_id, 28)} if m.album_id else {}),
                "redacted": False,
                "truncated": m.truncated or len(m.text) > 1600,
                "reply_to": parent_id(m),
                **(
                    {"reply_match": m.reply_match}
                    if bulk and parent_id(m) and m.reply_match == "preview"
                    else {"reply": peek}
                    if not bulk and grant.rights == "read" and (peek := preview(m, visible))
                    else {}
                ),
                "attachment": m.attachment,
                **({"media_label": safe_label(m.media_label, 160)} if m.media_label else {}),
                **({"content_status": "unavailable"} if not m.text and not m.attachment else {}),
                **({"media_type": m.media_type, "duration": m.duration} if m.media_type else {}),
            }
            for m in items
        ]
        if isinstance(rows, HistoryWindow) and rows.gap:
            result["coverage"] = "partial"
            if isinstance(action, History):
                result["history_status"] = "window_limit"
        if isinstance(action, History) and action.bulk:
            compact = [
                {k: v for k, v in obj.items() if v is not None and v is not False}
                for obj in result["messages"]
            ]
            status = result.get("history_status", "more" if result["next_before_id"] else "end")
            batch = history.encode(compact, status, signature)
            if isinstance(rows, HistoryWindow) and rows.gap:
                return {**history.page(batch, action, cached=False), "coverage": "partial"}
            self.history.put(action, batch)
            return history.page(batch, action, cached=False)
        if isinstance(action, Context) and action.mode == "thread":
            for obj in result["messages"]:
                if not obj["redacted"]:
                    ident = obj["id"]
                    obj["role"] = (
                        "target"
                        if ident == action.message_id
                        else "ancestor"
                        if ident < action.message_id
                        else "reply"
                    )
        return result
