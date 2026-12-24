from typing import Any
from unicodedata import category

from tg_scope.application.ports import (
    BoundAccount,
    FrameCheck,
    HistoryWindow,
    Policies,
    Reader,
    RecordingSource,
)
from tg_scope.application.privacy import HIDDEN, safe_label, sensitive
from tg_scope.application.replies import index_rows, parent_id, preview, supplement, thread
from tg_scope.domain.models import Context, Denied, ListChats, ReadMedia, Request, Search, Updates


def clean(value: str, size: int) -> str:
    return "".join(c for c in value[:size] if c == "\n" or category(c) not in {"Cf", "Cc", "Cs"})


class Reading:
    def __init__(self, source: Reader, policies: Policies) -> None:
        self.source = source
        self.policies = policies

    async def run(
        self, action: Request, *, confirm_frames: FrameCheck | None = None
    ) -> dict[str, Any]:
        policy = self.policies.load()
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
                    }
                    for key, g in policy.grants.items()
                ]
            }

        grant = policy.grants.get(action.chat)
        if isinstance(action, ReadMedia):
            if not grant or grant.rights != "read":
                raise Denied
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

        index = index_rows(grant.chat, rows)
        items = sorted(index.values(), key=lambda m: m.id)
        hidden = {m.id for m in items if sensitive(m.text)}
        # Не подтверждаем совпадения внутри скрытого текста даже через результаты поиска
        if isinstance(action, Search):
            items = [m for m in items if m.id not in hidden]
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
            if isinstance(rows, HistoryWindow):
                oldest = items[-1].id if items else None
                result["next_before_id"] = oldest if oldest and oldest > 1 else None
                result["history_status"] = (
                    "start"
                    if oldest == 1
                    else "more"
                    if len(items) == action.limit
                    else "window_limit"
                )

        visible = {m.id: m for m in items}
        if (
            grant.rights == "read"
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
                "text": clean(m.text, 1600),
                "redacted": False,
                "truncated": m.truncated or len(m.text) > 1600,
                "reply_to": parent_id(m),
                **(
                    {"reply": peek}
                    if grant.rights == "read" and (peek := preview(m, visible))
                    else {}
                ),
                "attachment": m.attachment,
                **({"media_label": safe_label(m.media_label, 160)} if m.media_label else {}),
                **({"content_status": "unavailable"} if not m.text and not m.attachment else {}),
                **({"media_type": m.media_type, "duration": m.duration} if m.media_type else {}),
            }
            for m in items
        ]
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
