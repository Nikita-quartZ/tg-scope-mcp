import httpx
import pytest
from pydantic import ValidationError

from tg_scope.adapters.demo import Demo
from tg_scope.adapters.storage import FilePolicies
from tg_scope.application.owner import Change, Owner
from tg_scope.domain.models import Conflict, Denied
from tg_scope.interfaces.admin.http import application


async def test_grants_and_regrant(policies):
    owner = Owner(Demo(), policies, False)
    await owner.view()
    with pytest.raises(Denied):
        await owner.change(Change(revision=0, grants={"anna": "read"}))
    with pytest.raises(Denied):
        await owner.change(Change(revision=0, grants={"unknown": "read"}, confirmed=True))
    await owner.change(Change(revision=0, grants={"engineering": "read"}))
    assert policies.load().grants["engineering"].start_after == 38
    with pytest.raises(Conflict):
        await owner.change(Change(revision=0, grants={}))
    await owner.change(Change(revision=1, grants={}))
    await owner.change(Change(revision=2, grants={"engineering": "read"}, confirmed=True))
    assert policies.load().grants["engineering"].start_after == 40


def test_private_files(policies, tmp_path):
    assert policies.path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(Denied):
        FilePolicies(tmp_path, 1).load()
    policies.path.chmod(0o644)
    with pytest.raises(Denied):
        policies.load()
    policies.path.chmod(0o600)
    policies.path.write_text("garbage")
    with pytest.raises(ValidationError):
        policies.load()


async def test_local_only_owner(policies):
    app = application(Owner(Demo(), policies, False), "127.0.0.1:9001", "local")
    origin = "http://127.0.0.1:9001"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
        good = {"origin": origin, "authorization": "Bearer local"}
        for h in [
            {},
            good | {"origin": "https://example.org"},
            good | {"host": "untrusted"},
            good | {"authorization": "Bearer other"},
        ]:
            assert (await client.post("/api/view", headers=h, json={})).status_code == 403
        response = await client.post("/api/view", headers=good, json={})
        assert response.status_code == 200 and "access_hash" not in response.text
        assert response.headers["cache-control"] == "no-store"
        data = {"revision": 0, "grants": {"anna": "read"}}
        assert (await client.post("/api/save", headers=good, json=data)).status_code == 400
        data["confirmed"] = True
        assert (await client.post("/api/save", headers=good, json=data)).status_code == 200
        assert (await client.post("/api/save", headers=good, json=data)).status_code == 409


async def test_panel_recovery(policies, monkeypatch):
    from tg_scope.interfaces.admin import http

    clock = [0.0]
    monkeypatch.setattr(http, "monotonic", lambda: clock[0])
    urls = []

    def browser(url):
        urls.append(url)
        return True

    monkeypatch.setattr(http.webbrowser, "open", browser)
    app = application(Owner(Demo(), policies, True), "127.0.0.1:9002", "current")
    origin = "http://127.0.0.1:9002"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
        valid = {"origin": origin, "authorization": "Bearer current"}
        assert (await client.post("/api/refresh", headers=valid, json={})).json() == {
            "reload": True
        }
        clock[0] = 1801
        assert (await client.post("/api/status", headers=valid, json={})).status_code == 410
        for headers in [
            {},
            valid | {"origin": "https://example.org"},
            valid | {"sec-fetch-site": "cross-site"},
        ]:
            assert (await client.post("/api/refresh", headers=headers, json={})).status_code == 403
        assert not urls
        response = await client.post("/api/refresh", headers=valid, json={})
        assert response.status_code == 204 and not response.content
        fresh = urls[0].split("#")[1]
        assert fresh != "current" and fresh not in str(response.headers)
        assert (await client.post("/api/refresh", headers=valid, json={})).status_code == 429
        assert (await client.post("/api/view", headers=valid, json={})).status_code == 403
        new = valid | {"authorization": "Bearer " + fresh}
        assert (await client.post("/api/view", headers=new, json={})).status_code == 200


async def test_browser_launch_failure(policies, monkeypatch):
    monkeypatch.setattr("tg_scope.interfaces.admin.http.webbrowser.open", lambda url: False)
    app = application(Owner(Demo(), policies, True), "127.0.0.1:9002", "current")
    origin = "http://127.0.0.1:9002"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
        response = await client.post("/api/refresh", headers={"origin": origin}, json={})
        assert response.status_code == 503 and not response.content


async def test_owner_conversation_never_creates_a_grant(policies):
    from tg_scope.application.reading import Reading
    from tg_scope.domain.models import History, ListChats

    owner = Owner(Demo(), policies, False)
    reader = Reading(owner.catalogue, policies)
    origin = "http://127.0.0.1:9001"
    app = application(owner, "127.0.0.1:9001", "local")
    before = await reader.run(ListChats())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
        h = {"origin": origin, "authorization": "Bearer local"}
        path = "/api/conversation"
        req = {"chat": "anna"}
        assert (await client.post(path, headers=h, json=req)).status_code == 400
        await client.post("/api/view", headers=h, json={})
        for auth in [
            {},
            h | {"origin": "https://untrusted.example"},
            h | {"authorization": "Bearer bad"},
        ]:
            assert (await client.post(path, headers=auth, json=req)).status_code == 403
        for invalid in [
            {"chat": "777000"},
            {"chat": "unknown"},
            req | {"peer_id": 13},
            req | {"limit": 999},
        ]:
            assert (await client.post(path, headers=h, json=invalid)).status_code == 400
        response = await client.post(path, headers=h, json=req)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert len(response.json()["messages"]) == 25
        assert "DEMO-42" in response.text and "peer_id" not in response.text
    with pytest.raises(Denied):
        await reader.run(History(chat="anna"))
    assert await reader.run(ListChats()) == before


async def test_owner_discards_messages_from_other_chat(policies):
    from unittest.mock import AsyncMock

    from tg_scope.application.owner import Conversation
    from tg_scope.domain.models import Message

    source = Demo()
    owner = Owner(source, policies, False)
    await owner.view()
    source.fetch = AsyncMock(
        return_value=[Message(peer_id=999, id=1, date="", sender="", mine=False, text="Чужой чат")]
    )
    with pytest.raises(Denied):
        await owner.conversation(Conversation(chat="anna"))


async def test_one_permission_without_silent_legacy_expansion(policies):
    from tg_scope.application.reading import Reading
    from tg_scope.domain.models import Context, Grant, History, Policy, Search, Updates

    source = Demo()
    owner = Owner(source, policies, False)
    reader = Reading(source, policies)
    chat = (await source.dialogs())[0]
    old = Grant(chat=chat, rights=["updates"], start_after=38)
    policies.save(Policy(account=0, grants={chat.key: old}))
    view = await owner.view()
    assert view["grants"] == {chat.key: "legacy"}
    for right in ["search", "history", "context", "updates"]:
        with pytest.raises(ValidationError):
            Change(revision=0, grants={"anna": [right]}, confirmed=True)
    with pytest.raises(Denied):
        await owner.change(Change(revision=0, grants={chat.key: "read"}))
    await owner.change(
        Change(revision=0, grants={chat.key: "legacy", "anna": "read"}, confirmed=True)
    )
    assert policies.load().grants[chat.key].model_dump() == old.model_dump()
    for action in [
        History(chat="product"),
        Search(chat="product", query="DEMO"),
        Context(chat="product", message_id=39),
    ]:
        with pytest.raises(Denied):
            await reader.run(action)
    assert [m["id"] for m in (await reader.run(Updates(chat="product")))["messages"]] == [39, 40]
    for action in [
        History(chat="anna"),
        Search(chat="anna", query="DEMO"),
        Context(chat="anna", message_id=39),
    ]:
        assert (await reader.run(action))["messages"]
    await owner.change(Change(revision=1, grants={}))
    for action in [
        History(chat="anna"),
        Search(chat="anna", query="DEMO"),
        Context(chat="anna", message_id=39),
        Updates(chat="anna"),
    ]:
        with pytest.raises(Denied):
            await reader.run(action)


def test_repeat_launcher_respects_local_address_and_never_needs_token(
    tmp_path, monkeypatch, capsys
):
    from unittest.mock import MagicMock

    from tg_scope.adapters.storage import write_private
    from tg_scope.interfaces.admin import http

    mock = MagicMock()
    monkeypatch.setattr(http, "HTTPConnection", mock)
    assert not http.reopen_panel(tmp_path)
    write_private(tmp_path / "panel.ready", http.PanelAddress(port=45000))
    conn = mock.return_value
    conn.getresponse.return_value.status = 204
    assert http.reopen_panel(tmp_path)
    mock.assert_called_once_with("127.0.0.1", 45000, timeout=5)
    assert conn.request.call_args.args == ("POST", "/api/refresh")
    assert "Authorization" not in conn.request.call_args.kwargs["headers"]
    conn.close.assert_called_once()
    assert "http" not in capsys.readouterr().out
    (tmp_path / "panel.ready").write_text('{"port": 45000, "host":"example.org"}')
    assert not http.reopen_panel(tmp_path)
    mock.assert_called_once()
