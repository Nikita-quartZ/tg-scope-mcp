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
    assert not restored.load().grants and not restored.pending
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


async def test_suspended_chat_can_be_kept_or_revoked_without_loading_it(tmp_path):
    from tg_scope.domain.models import Conflict

    rights = LiveRights(LINK, tmp_path)
    one, two = [Chat(key=rights.key(n), peer_id=n, kind="user", title=str(n)) for n in (45, 46)]
    source = SimpleNamespace(dialogs=AsyncMock(return_value=[one, two]))
    owner = Owner(source, rights, False, web=True)
    await owner.view()
    await owner.change(
        Change(revision=0, grants={one.key: "read", two.key: "read"}, confirmed=True)
    )
    source.dialogs.return_value = [one]
    rights = LiveRights(LINK, tmp_path)
    rights.restore([one])
    owner = Owner(source, rights, False, web=True)
    state = await owner.view()
    assert state["deferred"] == [two.key] and state["grants"][two.key] == "read"
    assert state["chats"][-1]["missing"] and state["chats"][-1]["deferred"]
    assert [row["chat"] for row in (await Reading(source, rights).run(ListChats()))["chats"]] == [
        one.key
    ]
    kept = await owner.change(Change(revision=state["revision"], grants={two.key: "read"}))
    assert kept["deferred"] == [two.key] and not rights.load().grants
    assert LiveRights(LINK, tmp_path).pending == {two.key}
    with pytest.raises(Conflict):
        await owner.change(Change(revision=state["revision"], grants={}))
    empty = await owner.change(Change(revision=kept["revision"], grants={}))
    assert not empty["deferred"] and not empty["grants"]
    restored = LiveRights(LINK, tmp_path)
    restored.restore([one, two])
    assert not restored.load().grants and not restored.pending


def test_binding_must_match_account_and_profile_and_never_autobinds_old_selection(tmp_path):
    from tg_scope.adapters.web_identity import Binding, verify_binding

    binding = Binding(profile=LINK.key, account="a" * 32)
    with pytest.raises(Denied):
        verify_binding(tmp_path, binding)
    (tmp_path / "selection.json").write_text("{}")
    with pytest.raises(Denied):
        verify_binding(tmp_path, binding, enroll=True)
    (tmp_path / "selection.json").unlink()
    verify_binding(tmp_path, binding, enroll=True)
    verify_binding(tmp_path, binding)
    assert (tmp_path / "owner.json").stat().st_mode & 0o077 == 0
    for update in ({"account": "b" * 32}, {"profile": "b" * 24}):
        with pytest.raises(Denied):
            verify_binding(tmp_path, binding.model_copy(update=update), enroll=True)
    verify_binding(tmp_path, binding)


async def test_owner_change_blocks_listing_and_keeps_selection(tmp_path, monkeypatch):
    from tg_scope.adapters.web_identity import Binding, verify_binding
    from tg_scope.domain.models import Grant, Policy

    binding = Binding(profile=LINK.key, account="a" * 32)
    verify_binding(tmp_path, binding, enroll=True)
    rights = LiveRights(LINK, tmp_path)
    chat = Chat(key=rights.key(45), peer_id=45, title="Группа", kind="group")
    rights.save(
        Policy(
            account=rights.policy.account,
            revision=1,
            grants={chat.key: Grant(chat=chat, rights="read")},
        )
    )
    with pytest.raises(Denied):
        WebSource(stub_page(), LINK, rights)
    source = WebSource(stub_page(), LINK, rights, binding=binding)
    monkeypatch.setattr(
        "tg_scope.adapters.web.identify",
        AsyncMock(return_value=binding.model_copy(update={"account": "c" * 32})),
    )
    with pytest.raises(Denied):
        await Reading(source, rights).run(ListChats())
    assert not rights.enabled and not rights.load().grants
    assert LiveRights(LINK, tmp_path).pending == {chat.key}


def test_refresh_suspends_missing_grant_with_no_restart(tmp_path):
    from tg_scope.domain.models import Grant, Policy

    rights = LiveRights(LINK, tmp_path)
    chat = Chat(key=rights.key(89), peer_id=89, title="Пример", kind="user")
    rights.save(
        Policy(
            account=rights.policy.account,
            revision=1,
            grants={chat.key: Grant(chat=chat, rights="read")},
        )
    )
    saved = rights.read()
    rights.restore([])
    assert rights.pending == {chat.key}
    assert rights.read() == saved and not rights.load().grants
    rights.restore([chat])
    assert set(rights.load().grants) == {chat.key}
    assert not rights.pending and rights.read() == saved
    stable = rights.load()
    rights.restore([chat])
    assert rights.load() == stable


@pytest.mark.parametrize("exception", [TimeoutError, asyncio.CancelledError])
async def test_settings_interruption_keeps_selection_and_requires_new_proof(
    exception, monkeypatch, tmp_path
):
    from tg_scope.adapters.web_identity import Binding, verify_binding
    from tg_scope.domain.models import Grant, Policy

    binding = Binding(profile=LINK.key, account="a" * 32)
    verify_binding(tmp_path, binding, enroll=True)
    rights = LiveRights(LINK, tmp_path)
    chat = Chat(key=rights.key(45), peer_id=45, title="Пример", kind="user")
    rights.save(
        Policy(
            account=rights.policy.account,
            revision=1,
            grants={chat.key: Grant(chat=chat, rights="read")},
        )
    )
    source = WebSource(stub_page(), LINK, rights, binding=binding)
    source.page.goto = AsyncMock()
    identify = AsyncMock(side_effect=[exception(), binding, binding])
    monkeypatch.setattr("tg_scope.adapters.web.identify", identify)
    reader = Reading(source, rights)
    if exception == asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            await reader.run(ListChats())
    result = await reader.run(ListChats())
    assert rights.enabled and result["chats"][0]["chat"] == chat.key
    assert not source.reset_needed and identify.await_count == 2
    assert source.page.goto.await_count == 2
    assert rights.read().keys == [chat.key]


async def test_persistent_timeout_does_not_release_anything(tmp_path, monkeypatch):
    from tg_scope.adapters.web_identity import Binding, verify_binding

    binding = Binding(profile=LINK.key, account="a" * 32)
    verify_binding(tmp_path, binding, enroll=True)
    rights = LiveRights(LINK, tmp_path)
    source = WebSource(stub_page(), LINK, rights, binding=binding)
    source.page.goto = AsyncMock()
    check = AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr("tg_scope.adapters.web.identify", check)
    with pytest.raises(TimeoutError):
        await source.check_identity()
    assert check.await_count == 2 and source.reset_needed and rights.enabled
    monkeypatch.setattr(
        "tg_scope.adapters.web.identify",
        AsyncMock(return_value=binding.model_copy(update={"account": "b" * 32})),
    )
    with pytest.raises(Denied):
        await source.check_identity()
    assert not rights.enabled


async def test_twenty_one_history_calls_after_temporary_failure(tmp_path, monkeypatch):
    import os
    import tempfile
    from pathlib import Path

    from tg_scope.adapters.web_identity import Binding, verify_binding
    from tg_scope.application.profiles import Profile, Profiles
    from tg_scope.domain.models import Grant, Message, Policy
    from tg_scope.transport.local import call, listen

    binding = Binding(profile=LINK.key, account="a" * 32)
    verify_binding(tmp_path, binding, enroll=True)
    rights = LiveRights(LINK, tmp_path)
    chats = [
        Chat(key=rights.key(n), peer_id=n, title=f"Пример {n}", kind="user") for n in range(1, 22)
    ]
    rights.save(
        Policy(
            account=rights.policy.account,
            revision=1,
            grants={chat.key: Grant(chat=chat, rights="read") for chat in chats},
        )
    )
    source = WebSource(stub_page(), LINK, rights, binding=binding)
    source.page.goto = AsyncMock()
    checks = 0

    async def check(page, key):
        nonlocal checks
        checks += 1
        if checks == 10:
            raise TimeoutError
        return binding

    monkeypatch.setattr("tg_scope.adapters.web.identify", check)

    async def collect(chat, request):
        await source.start_verified()
        await source.verify_owner()
        return [Message(peer_id=chat.peer_id, id=1, text="Пример", sender="", date="", mine=False)]

    source._messages = collect
    profiles = Profiles()
    profiles.register(
        Profile(
            LINK.key,
            LINK.label,
            "Telegram Web",
            Owner(source, rights, False, web=True),
            Reading(source, rights),
        )
    )
    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        sock = Path(d) / "s"
        async with listen(sock, profiles, os.getuid()):
            assert len((await call(sock, ListChats()))["chats"]) == 21
            for chat in chats:
                assert (await call(sock, History(chat=chat.key)))["messages"][0]["id"] == 1
            assert len((await call(sock, ListChats()))["chats"]) == 21
            assert (await call(sock, History(chat="another"))) == {"error": "access_denied"}
            assert checks == 45 and source.page.goto.await_count == 2


@pytest.mark.parametrize("event", ["revoke", "cancel", "mismatch", "timeout"])
async def test_web_window_retry_respects_identity_and_policy(event, tmp_path, monkeypatch):
    from tg_scope.adapters.web_identity import Binding, verify_binding
    from tg_scope.domain.models import Context, Grant, Policy

    binding = Binding(profile=LINK.key, account="a" * 32)
    verify_binding(tmp_path, binding, enroll=True)
    rights = LiveRights(LINK, tmp_path)
    chat = Chat(key=rights.key(45), peer_id=45, title="Пример", kind="user")
    rights.save(
        Policy(
            account=rights.policy.account,
            revision=1,
            grants={chat.key: Grant(chat=chat, rights="read")},
        )
    )
    source = WebSource(stub_page(), LINK, rights, binding=binding)
    source.page.goto = AsyncMock()
    changed = binding.model_copy(update={"account": "b" * 32})
    identify = AsyncMock(
        side_effect=[binding, binding, changed if event == "mismatch" else binding]
    )
    monkeypatch.setattr("tg_scope.adapters.web.identify", identify)

    async def fetch(chat, request):
        await source.start_verified()
        if event == "timeout" and identify.await_count == 1:
            raise TimeoutError
        await source.verify_owner()
        if event == "revoke":
            rights.save(Policy(account=rights.policy.account, revision=2))
        if event == "cancel":
            raise asyncio.CancelledError
        return []

    source._messages = AsyncMock(side_effect=fetch)
    reader = Reading(source, rights)
    request = Context(chat=chat.key, mode="thread", message_id=39)
    if event == "timeout":
        assert (await reader.run(request))["messages"] == []
    else:
        with pytest.raises(asyncio.CancelledError if event == "cancel" else Denied):
            await reader.run(request)
    assert source._messages.await_count == (2 if event in {"mismatch", "timeout"} else 1)
    assert rights.enabled == (event != "mismatch")


def test_selection_changed_externally_blocks_old_grants(tmp_path):
    from tg_scope.domain.models import Grant, Policy

    rights = LiveRights(LINK, tmp_path)
    chat = Chat(key=rights.key(17), peer_id=17, title="Тест", kind="user")
    rights.save(
        Policy(
            account=rights.policy.account,
            revision=1,
            grants={chat.key: Grant(chat=chat, rights="read")},
        )
    )
    another = LiveRights(LINK, tmp_path)
    another.save(Policy(account=rights.policy.account, revision=2))
    with pytest.raises(Denied):
        rights.load()


@pytest.mark.parametrize("recording", [False, True])
async def test_revoke_while_waiting_for_browser(recording):
    from tg_scope.domain.models import Grant, Policy

    rights = LiveRights(LINK)
    chat = Chat(key=rights.key(99), peer_id=99, title="Тест", kind="user")
    rights.save(
        Policy(
            account=rights.policy.account,
            revision=1,
            grants={chat.key: Grant(chat=chat, rights="read")},
        )
    )
    source = WebSource(stub_page(), LINK, rights)
    source._messages = AsyncMock(return_value=[])
    async with source.lock:
        operation = (
            source.recording(chat, 45)
            if recording
            else source.fetch(chat, History(chat=chat.key, limit=500))
        )
        queued = asyncio.create_task(operation)
        await asyncio.sleep(0)
        rights.save(Policy(account=rights.policy.account, revision=2))
    with pytest.raises(Denied):
        await queued
    source._messages.assert_not_awaited()
