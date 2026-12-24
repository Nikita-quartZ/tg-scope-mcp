"""Проверяем, что открытие Web разрешается отдельно для каждого чата и переживает перезапуск."""

import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from tg_scope.adapters.web import LiveRights, WebLink
from tg_scope.application.owner import Change, Owner
from tg_scope.application.reading import Reading
from tg_scope.domain.models import (
    Chat,
    Collect,
    Context,
    Denied,
    History,
    ListChats,
    ReadFile,
    ReadMedia,
    Search,
    WebOpeningBlocked,
)


def setup(tmp_path):
    link = WebLink(key="1" * 24, label="Учёба")
    store = LiveRights(link, tmp_path)
    chats = [
        Chat(key=store.key(i), peer_id=i, title=f"Группа {i}", kind="group")
        for i in [-42, -43, -44]
    ]
    source = AsyncMock()
    source.fetch.return_value = []
    owner = Owner(source, store, False, web=True)
    owner.chats = {chat.key: chat for chat in chats}
    return owner, store, link, source, chats


async def test_web_open_scope_survives_restart_and_revoke(tmp_path):
    owner, store, link, source, chats = setup(tmp_path)
    a, b, c = [x.key for x in chats]
    selected = {a: "read", b: "read"}
    await owner.change(Change(revision=0, grants=selected, confirmed=True))
    for openings, confirmed in (([a], False), ([c], True), ([a, a], True)):
        with pytest.raises(Denied):
            await owner.change(
                Change(revision=1, grants=selected, web_open_keys=openings, confirmed=confirmed)
            )
    with pytest.raises(ValidationError):
        Change.model_validate(
            {"revision": 1, "grants": selected, "allow_web_open": True, "confirmed": True}
        )
    await owner.change(Change(revision=1, grants=selected, web_open_keys=[a], confirmed=True))
    rights = LiveRights(link, tmp_path)
    rights.restore(chats)
    r = Reading(source, rights, web=True)
    result = await r.run(ListChats())
    assert {i["chat"]: i["web_open_allowed"] for i in result["chats"]} == {a: True, b: False}
    for action in (
        History(chat=b),
        Search(chat=b, query="тест"),
        Context(chat=b, message_id=5),
        ReadMedia(chat=b, message_id=5),
        ReadFile(chat=b, message_id=5),
    ):
        with pytest.raises(WebOpeningBlocked):
            await r.run(action)
    source.fetch.assert_not_awaited()
    batch = await r.run(Collect(chats=[a, b, c]))
    assert "messages" in batch["chats"][0]
    assert (
        batch["chats"][1]["error"] == "web_open_blocked"
        and batch["chats"][2]["error"] == "access_denied"
    )
    assert source.fetch.await_count == 1 and source.fetch.await_args.args[0].key == a
    await owner.change(Change(revision=2, grants={b: "read"}))
    await owner.change(Change(revision=3, grants=selected, confirmed=True))
    assert not store.load().web_open_keys


@pytest.mark.parametrize("prior", [True, False])
async def test_old_setting_migrates_only_existing_grants(tmp_path, prior):
    owner, _, link, _source, chats = setup(tmp_path)
    a, b, c = [x.key for x in chats]
    path = tmp_path / "selection.json"
    path.write_text(
        json.dumps({"profile": link.key, "revision": 5, "allow_web_open": prior, "keys": [a, b]})
    )
    path.chmod(0o600)
    rights = LiveRights(link, tmp_path)
    rights.restore([chats[0], chats[2]])
    owner.policies = rights
    await owner.change(Change(revision=6, confirmed=True, grants={a: "read", b: "read", c: "read"}))
    saved = json.loads(path.read_text())
    assert "allow_web_open" not in saved
    restored = LiveRights(link, tmp_path)
    restored.restore(chats)
    assert restored.load().web_open_keys == ({a, b} if prior else set())
