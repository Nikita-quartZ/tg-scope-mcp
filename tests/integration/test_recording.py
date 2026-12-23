from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from tg_scope.adapters import recognition
from tg_scope.adapters.demo import Demo
from tg_scope.adapters.telegram import Telegram
from tg_scope.adapters.vault import Account
from tg_scope.application.reading import Reading
from tg_scope.domain.models import MAX_RECORDING, Denied, Grant, Message, Packet, Policy, ReadMedia

REQ = ReadMedia(chat="product", message_id=7)
MSG = Message(
    peer_id=-11,
    id=7,
    date="",
    sender="Тест",
    mine=False,
    text="",
    attachment=True,
    media_type="voice",
)


class Source(Demo):
    decoder = recognition

    def __init__(self):
        self.recording = AsyncMock(return_value=(MSG, b"example"))


@pytest.mark.parametrize(
    "extra",
    [
        {"path": "test"},
        {"url": "https://example.com"},
        {"include_frames": 1},
        {"message_id": 0},
        {"start_seconds": -1},
        {"start_seconds": 3601},
    ],
)
def test_media_only_by_id(extra):
    with pytest.raises(ValidationError):
        Packet.model_validate(REQ.model_dump() | extra)


async def test_grants_before_recording_and_after_recognition(policies, monkeypatch):
    source = Source()
    reader = Reading(source, policies)
    with pytest.raises(Denied):
        await reader.run(ReadMedia(chat="anna", message_id=7))
    source.recording.assert_not_called()
    state = policies.load()
    policies.save(
        Policy(
            account=0,
            grants={"product": Grant(chat=state.grants["product"].chat, rights=["history"])},
        )
    )
    with pytest.raises(Denied):
        await reader.run(REQ)
    source.recording.assert_not_called()
    policies.save(state)

    async def revoke(*args):
        policies.save(Policy(account=0, revision=4))
        return {"segments": [{"text": "скрыть"}], "frames": ["данные"]}

    monkeypatch.setattr(recognition, "recognize", revoke)
    with pytest.raises(Denied):
        await reader.run(REQ)


@pytest.mark.parametrize("change", [{"id": 8}, {"peer_id": 15}, {"media_type": "photo"}])
async def test_no_other_attachments(change, policies, monkeypatch):
    source = Source()
    source.recording.return_value = MSG.model_copy(update=change), b"test"
    detect = AsyncMock()
    monkeypatch.setattr(recognition, "recognize", detect)
    with pytest.raises(Denied):
        await Reading(source, policies).run(REQ)
    detect.assert_not_awaited()


async def test_private_caption_and_sensitive_speech_hide_frames(policies, monkeypatch):
    source = Source()
    detect = AsyncMock(
        return_value={
            "segments": [{"text": "Код для"}, {"text": "входа 123456"}],
            "frames": ["не показывать"],
        }
    )
    monkeypatch.setattr(recognition, "recognize", detect)
    reader = Reading(source, policies)
    query = REQ.model_copy(update={"include_frames": True})
    result = await reader.run(query)
    assert result["redacted"] and "123456" not in str(result) and "frames" not in result
    source.recording.return_value = MSG.model_copy(update={"text": "Пароль для входа"}), b""
    assert (await reader.run(query))["redacted"]
    detect.assert_awaited_once()


async def test_telegram_documents_and_protected_content(policies):
    client = AsyncMock()
    tg = Telegram(client, Account(api_id=1, api_hash="", session="", owner=1, namespace="test"))
    row = SimpleNamespace(
        chat_id=-11,
        id=7,
        voice=True,
        media=SimpleNamespace(),
        file=SimpleNamespace(duration=3),
        document=SimpleNamespace(size=8),
        message="",
        date=datetime.now(UTC),
        sender=None,
        out=False,
    )
    client.get_messages.return_value = row
    entity = SimpleNamespace(noforwards=False)
    client.get_entity.return_value = entity

    async def chunks(doc):
        assert doc is row.document
        yield b"file"
        yield b"data"

    client.iter_download = chunks
    chat = policies.load().grants["product"].chat
    msg, data = await tg.recording(chat, 7)
    assert msg.media_type == "voice" and msg.duration == 3 and data == b"filedata"
    for field in ("ttl_period", "noforwards"):
        setattr(row, field, True)
        with pytest.raises(Denied):
            await tg.recording(chat, 7)
        setattr(row, field, False)
    entity.noforwards = True
    with pytest.raises(Denied):
        await tg.recording(chat, 7)
    entity.noforwards = False
    row.document.size = MAX_RECORDING + 1
    with pytest.raises(ValueError):
        await tg.recording(chat, 7)
    row.media.ttl_seconds = 2
    with pytest.raises(Denied):
        await tg.recording(chat, 7)


async def test_late_download_is_deleted_even_if_cancel_fails():
    from unittest.mock import MagicMock

    from tg_scope.adapters.web import LiveRights, WebLink, WebSource

    link = WebLink(key="c" * 24, label="Демо")
    source = WebSource(MagicMock(), link, LiveRights(link))
    late = AsyncMock()
    late.cancel.side_effect = RuntimeError("already finished")
    await source.on_download(late)
    late.delete.assert_awaited_once()


async def test_reject_oversized_browser_download_in_progress(tmp_path):
    import asyncio

    from tg_scope.adapters.web import checked_path

    async def pending():
        await asyncio.sleep(120)

    with (tmp_path / "download.crdownload").open("wb") as stream:
        stream.truncate(MAX_RECORDING + 1)
    download = SimpleNamespace(path=pending)
    async with asyncio.timeout(1):
        with pytest.raises(ValueError, match="media_too_large"):
            await checked_path(download, tmp_path)


@pytest.mark.parametrize(
    "choice", ["missing", "decline", "false", "wrong_type", "timeout", "accept"]
)
async def test_video_frames_require_an_explicit_form(choice, monkeypatch, tmp_path):
    from tg_scope.interfaces.mcp import server

    forms = SimpleNamespace(form={}, url=None) if choice != "missing" else None
    client = SimpleNamespace(capabilities=SimpleNamespace(elicitation=forms))
    prompt = AsyncMock(
        return_value=SimpleNamespace(
            action="decline" if choice == "decline" else "accept",
            content={"share": 1 if choice == "wrong_type" else choice != "false"},
        )
    )
    if choice == "timeout":
        prompt.side_effect = TimeoutError
    ctx = SimpleNamespace(
        request_id=2,
        session=SimpleNamespace(client_params=client, elicit_form=prompt),
    )
    monkeypatch.setattr(
        server,
        "call",
        AsyncMock(
            return_value={"chats": [{"chat": "product", "title": "Тест", "can_read_media": True}]}
        ),
    )
    assert (await server.allow_frames(ctx, tmp_path, REQ)) == (choice == "accept")
    assert prompt.await_count == (0 if choice == "missing" else 1)


async def test_silent_video_can_continue_without_repeating_or_sharing_frames(monkeypatch):
    import json

    async def run(*cmd, data=None):
        if cmd[0] == "ffprobe":
            return json.dumps(
                {
                    "streams": [{"codec_type": "video", "width": 600, "height": 400}],
                    "format": {"duration": "79.6"},
                }
            ).encode()
        assert cmd[0] == "ffmpeg" and "image2pipe" in cmd
        return b"\xff\xd8\xff\xd9"

    monkeypatch.setattr(recognition.shutil, "which", lambda name: name)
    monkeypatch.setattr(recognition, "run", run)
    first = await recognition.recognize(b"recording", REQ, "round")
    assert "frames" not in first and first["next_start_seconds"] == 60
    assert not first["has_audio"] and first["segments"] == []
    query = REQ.model_copy(update={"start_seconds": 60, "include_frames": True})
    more = await recognition.recognize(b"recording", query, "round")
    assert more["next_start_seconds"] is None
    assert len(more["frames"]) == len(more["frame_seconds"]) == 4
    assert all(60 <= t < 79.6 for t in more["frame_seconds"])
    out = await recognition.recognize(
        b"recording", query.model_copy(update={"start_seconds": 80}), "video"
    )
    assert out == {"error": "invalid_media_range"}
