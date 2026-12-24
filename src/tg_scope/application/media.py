"""Разбор только одной записи с повторной проверкой доступа при возврате."""

import asyncio
from collections.abc import Callable
from typing import Any

from tg_scope.application.ports import FileSource, Reader, RecordingSource
from tg_scope.application.privacy import HIDDEN, sensitive
from tg_scope.domain.models import (
    MAX_DOCUMENT,
    MAX_RECORDING,
    RECORDINGS,
    TEXT_SUFFIXES,
    Busy,
    Chat,
    Denied,
    ReadFile,
    ReadMedia,
)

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
    try:
        async with asyncio.timeout(3):
            await _busy.acquire()
    except TimeoutError:
        raise Busy from None
    try:
        if not valid():
            raise Denied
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
    finally:
        _busy.release()


async def inspect_document(source: FileSource, chat: Chat, request: ReadFile) -> dict[str, Any]:
    from tg_scope.application.privacy import safe_label
    from tg_scope.application.reading import clean

    try:
        msg, data = await source.document(chat, request.message_id)
        if (
            msg.id != request.message_id
            or msg.peer_id != chat.peer_id
            or msg.media_type != "document"
            or msg.truncated
            or len(data) > MAX_DOCUMENT
            or not msg.media_label.casefold().endswith(TEXT_SUFFIXES)
        ):
            raise Denied
        if sensitive(msg.text) or sensitive(msg.media_label):
            return {"redacted": True, "text": HIDDEN}
        if not data or b"\x00" in data:
            return {"error": "unsupported_file"}
        content = data.decode("utf-8-sig")
        if await asyncio.to_thread(sensitive, content):
            return {"redacted": True, "text": HIDDEN}
        end = request.offset + 12000
        return {
            "chat": chat.key,
            "message_id": msg.id,
            "name": safe_label(msg.media_label, 160),
            "mime_type": safe_label(msg.mime_type, 90),
            "size": len(data),
            "offset": request.offset,
            "next_offset": end if len(content) > end else None,
            "text": clean(content[request.offset : end].replace("\t", "    "), 48000),
        }
    except (ValueError, OSError):
        return {"error": "unsupported_file"}
