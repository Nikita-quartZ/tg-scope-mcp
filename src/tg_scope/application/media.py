"""Разбор только одной записи с повторной проверкой доступа при возврате."""

import asyncio
from collections.abc import Callable
from typing import Any

from tg_scope.application.ports import Reader, RecordingSource
from tg_scope.application.privacy import HIDDEN, sensitive
from tg_scope.domain.models import MAX_RECORDING, RECORDINGS, Busy, Chat, Denied, ReadMedia

_busy = asyncio.Lock()


async def inspect_recording(
    source: Reader, chat: Chat, request: ReadMedia, valid: Callable[[], bool]
) -> dict[str, Any]:
    if (
        not isinstance(source, RecordingSource)
        or request.chat != chat.key
        or chat.peer_id == 777000
        or not valid()
    ):
        raise Denied
    if _busy.locked():
        raise Busy
    async with _busy:
        try:
            async with asyncio.timeout(50):
                message, body = await source.recording(chat, request.message_id)
                if (
                    not valid()
                    or message.peer_id != chat.peer_id
                    or message.id != request.message_id
                    or message.media_type not in RECORDINGS
                ):
                    raise Denied
                if sensitive(message.text):
                    return {"redacted": True, "text": HIDDEN}
                if not body or len(body) > MAX_RECORDING:
                    return {"error": "media_unavailable"}
                report = await source.decoder.recognize(body, request, message.media_type)
                if not valid():
                    raise Denied
                segments = report.get("segments", [])
                transcript = " ".join(s["text"] for s in segments)
                if sensitive(transcript) or any(sensitive(s["text"]) for s in segments):
                    return {"redacted": True, "text": HIDDEN}
                return {
                    "chat": chat.key,
                    "message_id": message.id,
                    "media_type": message.media_type,
                    "redacted": False,
                    "transcript": transcript,
                    **report,
                }
        except (Denied, Busy):
            raise
        except (TimeoutError, OSError, ValueError, RuntimeError):
            if not valid():
                raise Denied from None
            return {"error": "media_unavailable"}
