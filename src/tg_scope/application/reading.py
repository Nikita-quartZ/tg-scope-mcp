from typing import Any
from unicodedata import category

from tg_scope.application.ports import Policies, Reader, RecordingSource
from tg_scope.application.privacy import HIDDEN, safe_label, sensitive
from tg_scope.domain.models import Context, Denied, ListChats, ReadMedia, Request, Search, Updates


def clean(value: str, size: int) -> str:
    return "".join(c for c in value[:size] if c == "\n" or category(c) not in {"Cf", "Cc", "Cs"})


class Reading:
    def __init__(self, source: Reader, policies: Policies) -> None:
        self.source = source
        self.policies = policies

    async def run(self, action: Request) -> dict[str, Any]:
        policy = self.policies.load()
        if isinstance(action, ListChats):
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

            return await inspect_recording(
                self.source, grant.chat, action, lambda: self.policies.load() == policy
            )
        if not grant or action.op not in grant.operations:
            raise Denied
        if isinstance(action, Updates):
            action = action.model_copy(
                update={"after_id": max(action.after_id, grant.start_after or 0)}
            )
        rows = await self.source.fetch(grant.chat, action)
        # Отзыв применяется даже к запросам, которые уже ждут ответа Telegram
        if self.policies.load() != policy or any(m.peer_id != grant.chat.peer_id for m in rows):
            raise Denied

        items = sorted({m.id: m for m in rows}.values(), key=lambda m: m.id)
        hidden = {m.id for m in items if sensitive(m.text)}
        # Не подтверждаем совпадения внутри скрытого текста даже через результаты поиска
        if isinstance(action, Search):
            items = [m for m in items if m.id not in hidden]
        result: dict[str, Any] = {"chat": action.chat}
        if isinstance(action, Updates):
            items = [m for m in items if m.id > action.after_id][: action.limit]
            result["next_after_id"] = items[-1].id if items else action.after_id
        elif isinstance(action, Context):
            target = [m for m in items if m.id == action.message_id]
            left = [m for m in items if m.id < action.message_id][-action.radius :]
            right = [m for m in items if m.id > action.message_id][: action.radius]
            items = left + target + right if target else []
        else:
            items = [m for m in items if action.before_id is None or m.id < action.before_id]
            items = items[-action.limit :][::-1]
            result["next_before_id"] = items[-1].id if len(items) == action.limit else None

        result["messages"] = [
            {"id": m.id, "text": HIDDEN, "redacted": True}
            if m.id in hidden
            else {
                "id": m.id,
                "date": safe_label(m.date, 64),
                "sender": safe_label(m.sender, 96),
                "mine": m.mine,
                "text": clean(m.text, 1600),
                "redacted": False,
                "truncated": m.truncated or len(m.text) > 1600,
                "reply_to": m.reply_to,
                "attachment": m.attachment,
                **({"media_type": m.media_type, "duration": m.duration} if m.media_type else {}),
            }
            for m in items
        ]
        return result
