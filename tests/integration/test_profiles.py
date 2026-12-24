import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import errors

from tg_scope.adapters.accounts import Accounts, LoginIssue, Start
from tg_scope.adapters.demo import Demo
from tg_scope.application.owner import Change
from tg_scope.domain.models import Chat, Denied, History, ListChats

FIRST = Start(label="Работа", api_id=1, api_hash="a" * 32, password="test passphrase")
SECOND = Start(label="Личный")


class FakeTelegram(Demo):
    def __init__(self, account):
        self.account = account
        self.client = AsyncMock()
        self.client.get_me.return_value = SimpleNamespace(
            id=account.owner, first_name="Пользователь", last_name=None, username="name"
        )

    async def dialogs(self):
        return [Chat(key=self.account.namespace, title="Общие", kind="group", peer_id=-11)]


@pytest.fixture
def fake_telegram(monkeypatch):
    clients = []

    def login_client(account, *, login_updates):
        assert login_updates
        client = AsyncMock()
        client.session = SimpleNamespace(save=lambda: "artificial_session")
        client.get_me.return_value = SimpleNamespace(id=len(clients) + 1, bot=False)
        client.qr_login.return_value = SimpleNamespace(
            url="tg://login?token=fiction", wait=AsyncMock()
        )
        clients.append(client)
        return client

    @asynccontextmanager
    async def fake_connection(account):
        yield FakeTelegram(account)

    monkeypatch.setattr("tg_scope.adapters.accounts.client_for", login_client)
    monkeypatch.setattr("tg_scope.adapters.accounts.connected", fake_connection)
    return clients


async def sign_in(accounts, form):
    first = await accounts.start(form)
    assert first["phase"] == "scan" and first["image"].startswith("data:image/png")
    await asyncio.sleep(0)
    result = await accounts.poll()
    assert result["phase"] == "done"
    return accounts.profiles.get(result["active"])


async def test_profiles_switch_and_restart(tmp_path, fake_telegram):
    auth = Accounts(tmp_path)
    first = await sign_in(auth, FIRST)
    second = await sign_in(auth, SECOND)
    assert len(auth.status()["profiles"]) == 2
    assert first.key != second.key
    assert (await auth.profiles.run(ListChats()))["chats"] == []
    assert "artificial_session" not in str(auth.status())
    assert "api_hash" not in str(auth.status())
    assert (await first.owner.view())["chats"][0]["title"] == (await second.owner.view())["chats"][
        0
    ]["title"]
    with pytest.raises(Denied):
        await second.owner.change(Change(revision=0, grants={first.key: "read"}, confirmed=True))
    await first.owner.change(Change(revision=0, grants={first.key: "read"}, confirmed=True))
    assert (await auth.profiles.run(History(chat=first.key)))["profile"] == "Работа"
    with pytest.raises(Denied):
        await auth.profiles.run(History(chat=second.key))
    assert "Личный" not in str(await auth.profiles.run(ListChats()))
    await auth.close()
    other = Accounts(tmp_path)
    assert other.status()["locked"]
    with pytest.raises(LoginIssue):
        await other.unlock("wrong")
    await other.unlock(FIRST.password)
    assert len(other.profiles.items) == 2
    assert (await other.profiles.run(History(chat=first.key)))["profile"] == "Работа"
    await other.close()


async def test_reject_duplicate(tmp_path, fake_telegram):
    auth = Accounts(tmp_path)
    await sign_in(auth, FIRST)
    with pytest.raises(LoginIssue, match="label"):
        await auth.start(FIRST)
    await auth.start(SECOND)
    fake_telegram[1].get_me.return_value.id = 1
    await asyncio.sleep(0)
    with pytest.raises(LoginIssue, match="duplicate"):
        await auth.poll()
    assert len(auth.vaults) == 1
    assert not auth.pending and not auth.password
    await auth.close()


async def test_two_factor(tmp_path, fake_telegram):
    auth = Accounts(tmp_path)
    await auth.start(FIRST)
    qr = fake_telegram[0].qr_login.return_value
    qr.wait.side_effect = errors.SessionPasswordNeededError(request=None)
    await asyncio.sleep(0)
    assert (await auth.poll())["phase"] == "two_factor"
    fake_telegram[0].sign_in.side_effect = [errors.PasswordHashInvalidError(request=None), True]
    with pytest.raises(LoginIssue, match="password"):
        await auth.second_factor("wrong")
    assert (await auth.second_factor("test"))["phase"] == "done"
    assert not auth.password
    await auth.close()


async def test_expiry_and_cancel(tmp_path, fake_telegram):
    auth = Accounts(tmp_path)
    await auth.start(FIRST)
    qr = fake_telegram[0].qr_login.return_value
    qr.wait.side_effect = TimeoutError
    await asyncio.sleep(0)
    assert (await auth.poll())["phase"] == "scan"
    assert fake_telegram[0].qr_login.await_count == 2
    await auth.cancel()
    assert not auth.pending and not auth.password and not auth.task
    assert not auth.primary.exists()
    with pytest.raises(Denied):
        await auth.poll()


async def test_failed_poll_releases_session(tmp_path, fake_telegram):
    auth = Accounts(tmp_path)
    await auth.start(FIRST)
    fake_telegram[0].qr_login.return_value.wait.side_effect = OSError("network")
    await asyncio.sleep(0)
    with pytest.raises(OSError):
        await auth.poll()
    assert auth.pending is auth.password is auth.fields is auth.task is None
    fake_telegram[0].disconnect.assert_awaited_once()
    await auth.close()


async def test_cancel_while_opening(tmp_path, monkeypatch):
    client = AsyncMock()
    entered = asyncio.Event()

    async def stall():
        entered.set()
        await asyncio.Event().wait()

    client.connect.side_effect = stall
    monkeypatch.setattr("tg_scope.adapters.accounts.client_for", lambda *args, **kwargs: client)
    auth = Accounts(tmp_path)
    async with asyncio.timeout(2):
        attempt = asyncio.create_task(
            auth.auth("start", bytearray(FIRST.model_dump_json(), "utf-8"))
        )
        await entered.wait()
        assert (await auth.auth("status", bytearray()))["profiles"] == []
        await auth.auth("cancel", bytearray())
        with pytest.raises(LoginIssue, match="cancelled"):
            await attempt
    client.disconnect.assert_awaited_once()
    assert not auth.password and not auth.pending
    await auth.close()
    with pytest.raises(Denied):
        await auth.auth("status", bytearray())


async def test_attaching_wrong_user_disconnects_now(tmp_path, fake_telegram, monkeypatch):
    disconnected = asyncio.Event()

    @asynccontextmanager
    async def mismatched(account):
        source = FakeTelegram(account)
        source.client.get_me.return_value.id = 1234
        try:
            yield source
        finally:
            disconnected.set()

    monkeypatch.setattr("tg_scope.adapters.accounts.connected", mismatched)
    auth = Accounts(tmp_path)
    with pytest.raises(LoginIssue, match="reconnect"):
        await sign_in(auth, FIRST)
    assert disconnected.is_set() and not auth.profiles.items
    await auth.close()


async def test_expired_login_clears_only_its_own_state(tmp_path, fake_telegram):
    auth = Accounts(tmp_path)
    await auth.start(FIRST)
    old = auth.pending
    await auth.start(FIRST)
    await auth._expire(old, 0)
    assert auth.pending is fake_telegram[1]
    await auth._expire(auth.pending, 0)
    assert not auth.pending and not auth.password
    await auth.close()


async def test_missing_profile_and_colliding_keys(tmp_path, fake_telegram):
    auth = Accounts(tmp_path)
    first = await sign_in(auth, FIRST)
    second = await sign_in(auth, SECOND)
    await first.owner.view()
    await second.owner.view()
    with pytest.raises(Denied):
        auth.profiles.get("absent")
    shared = first.owner.chats
    second.owner.chats = shared
    for profile in (first, second):
        await profile.owner.change(Change(revision=0, grants={first.key: "read"}, confirmed=True))
    assert (await auth.profiles.run(ListChats()))["chats"] == []
    with pytest.raises(Denied):
        await auth.profiles.run(History(chat=first.key))
    await auth.close()


async def test_admin_preview_is_scoped(tmp_path, fake_telegram):
    import httpx

    from tg_scope.interfaces.admin.http import application

    auth = Accounts(tmp_path)
    first = await sign_in(auth, FIRST)
    second = await sign_in(auth, SECOND)
    await first.owner.view()
    await first.owner.change(Change(revision=0, grants={first.key: "read"}, confirmed=True))
    origin = "http://127.0.0.1:9012"
    headers = {"origin": origin, "authorization": "Bearer mock"}
    content = {"chat": first.key}
    app = application(auth, "127.0.0.1:9012", "mock")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
        for key in ["", "unknown", second.key]:
            response = await client.post(
                "/api/sample", headers={**headers, "x-profile": key}, json=content
            )
            assert response.status_code == 400 and not response.content
        allowed = {**headers, "x-profile": first.key}
        response = await client.post("/api/sample", headers=allowed, json=content)
        assert len(response.json()["messages"]) == 5
        denied = await client.post(
            "/api/sample", headers=allowed, json={**content, "right": "updates"}
        )
        assert denied.status_code == 400
        denied = await client.post("/api/status", headers={"origin": origin}, json={})
        assert denied.status_code == 403
    await auth.close()


async def test_revoked_first_profile_while_listing_second(tmp_path, fake_telegram):
    auth = Accounts(tmp_path)
    first = await sign_in(auth, FIRST)
    second = await sign_in(auth, SECOND)
    await first.owner.view()
    await first.owner.change(Change(revision=0, grants={first.key: "read"}, confirmed=True))

    async def revoke(action):
        await first.owner.change(Change(revision=1, grants={}))
        return {"chats": []}

    second.reading.run = AsyncMock(side_effect=revoke)
    with pytest.raises(Denied):
        await auth.profiles.run(ListChats())
    await auth.close()


async def test_collision_while_reading_history(tmp_path, fake_telegram):
    auth = Accounts(tmp_path)
    try:
        first = await sign_in(auth, FIRST)
        second = await sign_in(auth, SECOND)
        await first.owner.view()
        grant = Change(revision=0, grants={first.key: "read"}, confirmed=True)
        await first.owner.change(grant)

        async def change(action, **kwargs):
            second.owner.chats = first.owner.chats
            await second.owner.change(grant)
            return {"messages": [{"id": 1}]}

        first.reading.run = change
        with pytest.raises(Denied):
            await auth.profiles.run(History(chat=first.key, limit=100))
    finally:
        await auth.close()
