import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from tg_scope.adapters.accounts import Accounts, LoginIssue
from tg_scope.adapters.web import URL, LiveRights, WebLink, WebSource, safe_page
from tg_scope.application.owner import Change, Owner
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Chat, Denied, History, ListChats, Updates

LINK = WebLink(key="a" * 24, label="Личный")
LABEL = bytearray(b'{"label":"One"}')


@pytest.mark.parametrize(
    "url",
    [
        "https://web.telegram.org.example.com/a/",
        "http://web.telegram.org/a/",
        "https://web.telegram.org@other.example/a/",
        "https://web.telegram.org/k/",
        "https://web.telegram.org/a/?account=2",
        "file:///a/",
    ],
)
def test_disallow_unexpected_location(url):
    assert not safe_page(SimpleNamespace(url=url))
    assert safe_page(SimpleNamespace(url=URL + "#-555"))


def stub_page():
    page = MagicMock(url=URL)
    page.is_closed.return_value = False
    page.locator.return_value.first.is_visible = AsyncMock(return_value=False)
    return page


async def test_grants_scoped_to_session():
    rights = LiveRights(LINK)
    page = stub_page()
    src = WebSource(page, LINK, rights)
    key = src.key(55)
    another = WebLink(key="b" * 24, label="Рабочий")
    assert WebSource(page, another, LiveRights(another)).key(55) != key
    chat = Chat(key=key, title="Группа", kind="user", peer_id=55)
    src.dialogs = AsyncMock(return_value=[chat])
    src.fetch = AsyncMock(return_value=[])
    owner = Owner(src, rights, False, web=True)
    reading = Reading(src, rights)
    assert (await owner.view())["web"]
    assert await reading.run(ListChats()) == {"chats": []}
    with pytest.raises(Denied):
        await reading.run(History(chat=key))
    for confirmed, kind in [(False, "read"), (True, "legacy")]:
        with pytest.raises(Denied):
            await owner.change(Change(revision=0, grants={key: kind}, confirmed=confirmed))
    src.fetch.assert_not_awaited()
    await owner.change(Change(revision=0, grants={key: "read"}, confirmed=True))
    assert (await reading.run(History(chat=key)))["messages"] == []
    with pytest.raises(Denied):
        await reading.run(Updates(chat=key))
    assert not LiveRights(LINK).load().grants
    src.disable()
    assert await reading.run(ListChats()) == {"chats": []}
    with pytest.raises(Denied):
        await rights.save(rights.policy)


async def test_recover_when_navigation_failed():
    page = stub_page()
    rights = LiveRights(LINK)
    source = WebSource(page, LINK, rights)
    chat = Chat(key=source.key(1), title="Личный", kind="user", peer_id=1)

    async def navigate(url, **kwargs):
        if "#" in url:
            raise TimeoutError
        page.url = url

    page.goto = AsyncMock(side_effect=navigate)
    with pytest.raises(TimeoutError):
        await source.fetch(chat, History(chat=chat.key))
    assert page.url == "about:blank"
    await source.ensure()
    assert page.url == URL and rights.enabled
    page.url = "about:blank"
    with pytest.raises(Denied):
        await source.ensure()
    assert not rights.enabled


async def test_cancel_closed_browser(tmp_path, monkeypatch):
    auth = Accounts(tmp_path, open_web=True)
    monkeypatch.setattr(auth.web, "driver", AsyncMock())
    context = SimpleNamespace(pages=[], close=AsyncMock())
    launch = AsyncMock(return_value=context)
    monkeypatch.setattr("tg_scope.adapters.web.browser", launch)
    try:
        assert (await auth.auth("status", bytearray()))["openWeb"]
        assert not (await auth.auth("status", bytearray())).get("openWeb")
        reports = await asyncio.gather(
            auth.auth("web-start", LABEL),
            auth.auth("web-start", LABEL),
            return_exceptions=True,
        )
        assert reports[0] == {"phase": "web"}
        assert isinstance(reports[1], LoginIssue)
        launch.assert_awaited_once()
        assert auth.status()["webPending"]
        with pytest.raises(LoginIssue, match="closed"):
            await auth.auth("web-poll", bytearray())
        assert not auth.status()["webPending"]
        assert not list(auth.web.root.iterdir())
        context.close.assert_awaited_once()
    finally:
        await auth.close()


async def test_invalid_location_cancels_pending(tmp_path, monkeypatch):
    auth = Accounts(tmp_path)
    monkeypatch.setattr(auth.web, "driver", AsyncMock())
    page = stub_page()
    page.url = "https://example.com/"
    context = SimpleNamespace(pages=[page], close=AsyncMock())
    monkeypatch.setattr("tg_scope.adapters.web.browser", AsyncMock(return_value=context))
    await auth.auth("web-start", LABEL)
    with pytest.raises(LoginIssue, match="origin"):
        await auth.auth("web-poll", bytearray())
    assert not auth.web.pending
    assert not auth.profiles.items
    context.close.assert_awaited_once()
    await auth.close()


async def test_web_flow_accepts_only_label(tmp_path, monkeypatch):
    auth = Accounts(tmp_path)
    opened = AsyncMock()
    monkeypatch.setattr(auth.web, "begin", opened)
    with pytest.raises(ValidationError):
        await auth.auth("web-start", bytearray(b'{"label":"profile","password":"dummy password"}'))
    opened.assert_not_awaited()
    await auth.close()


def test_only_selected_profile_keys_survive_reload(tmp_path):
    from tg_scope.domain.models import Conflict, Grant, Policy

    rights = LiveRights(LINK, tmp_path)

    def chat(n):
        return Chat(key=rights.key(n), peer_id=n, title="Временное название", kind="user")

    one, two = chat(45), chat(46)

    def allow(store, *chats):
        store.save(
            Policy(
                account=store.policy.account,
                revision=store.policy.revision + 1,
                grants={c.key: Grant(chat=c, rights="read") for c in chats},
            )
        )

    allow(rights, one, two)
    file = tmp_path / "selection.json"
    assert "название" not in file.read_text() and "peer_id" not in file.read_text()
    assert file.stat().st_mode & 0o077 == 0
    restored = LiveRights(LINK, tmp_path)
    assert not restored.load().grants
    restored.restore([chat(47), one.model_copy(update={"peer_id": 999})])
    assert not restored.load().grants
    renamed = one.model_copy(update={"title": "Новое название"})
    restored.restore([renamed])
    assert restored.load().grants[one.key].chat.title == "Новое название"
    allow(restored)
    with pytest.raises(Conflict):
        allow(rights, one)
    with pytest.raises(Denied):
        LiveRights(WebLink(key="c" * 24, label="Личный"), tmp_path)
    restored = LiveRights(LINK, tmp_path)
    restored.restore([one, two, chat(47)])
    assert set(restored.load().grants) == {two.key}
    allow(restored)
    restored = LiveRights(LINK, tmp_path)
    restored.restore([one, two])
    assert not restored.load().grants


def test_failed_persistent_write_keeps_old_policy(tmp_path, monkeypatch):
    from tg_scope.domain.models import Grant, Policy

    rights = LiveRights(LINK, tmp_path)
    chat = Chat(key=rights.key(17), peer_id=17, title="Тест", kind="user")

    def fail(*args):
        raise OSError

    monkeypatch.setattr("tg_scope.adapters.web.write_private", fail)
    with pytest.raises(OSError):
        rights.save(
            Policy(
                account=rights.policy.account,
                revision=1,
                grants={chat.key: Grant(chat=chat, rights="read")},
            )
        )
    assert not rights.load().grants


def test_in_memory_web_rejects_mismatched_grants():
    from tg_scope.domain.models import Grant, Policy

    store = LiveRights(LINK)
    forged = Chat(key=store.key(22), peer_id=99, title="Тест", kind="user")
    with pytest.raises(Denied):
        store.save(
            Policy(
                account=store.policy.account,
                revision=1,
                grants={forged.key: Grant(chat=forged, rights="read")},
            )
        )
    assert not store.load().grants
