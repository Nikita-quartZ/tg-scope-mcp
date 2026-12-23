import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from tg_scope.adapters.demo import Demo
from tg_scope.application.owner import Change, Owner
from tg_scope.application.profiles import Profile, Profiles
from tg_scope.application.reading import Reading
from tg_scope.application.review import Decision, Reviews
from tg_scope.domain.models import AccessRequest, Conflict, Denied, History, ModeRequest, Packet
from tg_scope.interfaces.admin.http import application

GRANT = AccessRequest(action="grant", chat="Анна Волкова")
REVOKE = GRANT.model_copy(update={"action": "revoke"})


async def launch(owner, request=GRANT, *, settings=None, **kwargs):
    reviews = Reviews(owner, cooldown=0, **kwargs)
    key = asyncio.get_running_loop().create_future()

    async def capture(token):
        key.set_result(token)
        return True

    if settings:
        reviews.plan_mode = settings.plan
    reviews.open = capture
    result = asyncio.create_task(reviews.request(request))
    return reviews, result, ("Bearer " + await asyncio.wait_for(key, 2)).encode()


async def test_one_use_review_bound_to_exact_chat(policies):
    owner = Owner(Demo(), policies, True)
    reader = Reading(owner.catalogue, policies)
    for request in (GRANT, REVOKE):
        before = policies.load()
        reviews, result, token = await launch(owner, request)
        assert reviews.info(token)["chat"] == "Анна Волкова"
        assert "token" not in json.dumps(reviews.info(token))
        assert await reviews.request(GRANT) == {"status": "not_approved"}
        with pytest.raises(Denied):
            await reviews.decide(b"Bearer fake", Decision(approve=True))
        assert policies.load() == before and not result.done()
        assert await reviews.decide(token, Decision(approve=True))
        assert (await result) == {"status": "approved", "action": request.action}
        with pytest.raises(Denied):
            await reviews.decide(token, Decision(approve=True))
        if request.action == "grant":
            assert (await reader.run(History(chat="anna")))["messages"]
        else:
            with pytest.raises(Denied):
                await reader.run(History(chat="anna"))
        assert policies.load().grants["product"] == before.grants["product"]


async def test_timeout_decline_cancellation_and_conflict(policies):
    owner = Owner(Demo(), policies, True)
    reviews, result, token = await launch(owner, lifetime=0.04)
    assert (await result)["status"] == "not_approved"
    with pytest.raises(Denied):
        await reviews.decide(token, Decision(approve=True))
    reviews, result, token = await launch(owner)
    assert not await reviews.decide(token, Decision(approve=False))
    assert (await result)["status"] == "not_approved"
    reviews, result, token = await launch(owner)
    result.cancel()
    with pytest.raises(asyncio.CancelledError):
        await result
    with pytest.raises(Denied):
        await reviews.decide(token, Decision(approve=True))
    reviews, result, token = await launch(owner)
    await owner.change(Change(revision=0, grants={}))
    with pytest.raises(Denied):
        await reviews.decide(token, Decision(approve=True))
    assert (await result)["status"] == "not_approved"
    assert not policies.load().grants


async def test_unknown_ambiguous_and_forged_requests(policies):
    owner = Owner(Demo(), policies, True)
    await owner.view()
    owner.chats["other"] = owner.chats["anna"].model_copy(update={"key": "other"})
    reviews = Reviews(owner, cooldown=0)
    reviews.open = AsyncMock()
    for spec in [
        GRANT,
        AccessRequest(action="grant", chat="unknown"),
        AccessRequest(action="grant", chat="777000"),
    ]:
        assert await reviews.request(spec) == {"status": "not_approved"}
    reviews.open.assert_not_called()
    for extra in [
        {"approve": True},
        {"confirmed": True},
        {"token": "fake"},
        {"op": "decide"},
        {"op": "client-save"},
        {"action": "allow_all"},
    ]:
        with pytest.raises(ValidationError):
            Packet.model_validate(GRANT.model_dump() | extra)


async def test_only_bound_profile_changes(tmp_path, policies):
    from tg_scope.adapters.demo import example
    from tg_scope.adapters.storage import FilePolicies

    profiles = Profiles()
    another = FilePolicies(tmp_path / "second", 0)
    another.save(example())
    for key, store in [("One", policies), ("Two", another)]:
        owner = Owner(Demo(), store, False)
        profiles.register(Profile(key, key, "", owner, Reading(owner.catalogue, store)))
    with pytest.raises(Denied):
        Reviews(profiles).resolve(GRANT)
    reviews, result, token = await launch(profiles, GRANT.model_copy(update={"profile": "Two"}))
    assert reviews.info(token)["profile"] == "Two"
    assert await reviews.decide(token, Decision(approve=True))
    assert (await result)["status"] == "approved"
    assert "anna" in another.load().grants and "anna" not in policies.load().grants


async def test_separate_tokens_and_origin(policies):
    owner = Owner(Demo(), policies, True)
    reviews, result, token = await launch(owner)
    origin = "http://127.0.0.1:9123"
    app = application(owner, "127.0.0.1:9123", "admin", reviews=reviews)
    headers = {"Origin": origin, "Authorization": token.decode()}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as http:
        for path in ("status", "view", "save", "conversation", "client-save"):
            assert (await http.post("/api/" + path, json={}, headers=headers)).status_code == 403
        for extra in [
            {"Authorization": "Bearer admin"},
            {"Origin": "https://example.org"},
            {"Authorization": ""},
        ]:
            assert (
                await http.post("/api/decide", headers=headers | extra, json={"approve": True})
            ).status_code >= 400
        for data in [{"approve": True, "chat": "product"}, {"approve": 1}, {"confirmed": True}]:
            assert (await http.post("/api/decide", headers=headers, json=data)).status_code == 400
        assert not result.done()
        assert (await http.post("/api/decide", json={"approve": True}, headers=headers)).json() == {
            "approved": True
        }
        assert (await result)["status"] == "approved"


async def test_open_failure_even_with_early_decision(policies):
    reviews = Reviews(Owner(Demo(), policies, True))
    early = []

    async def fail(token):
        early.append(
            asyncio.create_task(
                reviews.decide(("Bearer " + token).encode(), Decision(approve=True))
            )
        )
        await asyncio.sleep(0)
        return False

    reviews.open = fail
    assert await reviews.request(GRANT) == {"status": "not_approved"}
    with pytest.raises(Denied):
        await early[0]
    assert "anna" not in policies.load().grants


async def test_mode_cannot_approve_itself_or_write_while_stale(tmp_path, policies):
    from tests.integration.test_clients import setup_file

    settings, path = setup_file(tmp_path)
    owner = Owner(Demo(), policies, True)
    spec = ModeRequest(client="codex", group="reading", mode="allow")
    for invalid in [
        {"group": "changes"},
        {"confirmed": True},
        {"client": "other"},
        {"mode": "approve"},
        {"path": "file"},
        {"approve": True},
    ]:
        with pytest.raises(ValidationError):
            Packet.model_validate(spec.model_dump() | invalid)
    before = path.read_text()
    reviews, result, token = await launch(owner, spec, settings=settings)
    details = reviews.info(token)
    assert details["previous"] == "inherit" and details["mode"] == "allow"
    assert details["group"] == "reading" and details["client"] == "codex"
    assert path.read_text() == before and not result.done()
    path.write_text(before + "# changed\n")
    with pytest.raises(Conflict):
        await reviews.decide(token, Decision(approve=True))
    assert (await result) == {"status": "not_approved"}
    assert path.read_text() == before + "# changed\n"
    with pytest.raises(Denied):
        await reviews.decide(token, Decision(approve=True))


async def test_mode_refused_when_session_ended_or_unavailable(tmp_path, policies):
    from tests.integration.test_clients import setup_file

    settings, path = setup_file(tmp_path)
    owner = Owner(Demo(), policies, True)
    spec = ModeRequest(client="codex", group="reading", mode="ask")
    reviews = Reviews(owner, cooldown=0)
    reviews.open = AsyncMock()
    assert await reviews.request(spec) == {"status": "not_approved"}
    reviews.plan_mode = settings.plan
    assert await reviews.request(spec.model_copy(update={"client": "claude"})) == {
        "status": "not_approved"
    }
    reviews.open.assert_not_called()
    before = path.read_text()
    reviews, result, token = await launch(owner, spec, settings=settings)
    async with settings.lock:
        decision = asyncio.create_task(reviews.decide(token, Decision(approve=True)))
        await asyncio.sleep(0)
        result.cancel()
        with pytest.raises(asyncio.CancelledError):
            await result
    with pytest.raises(Denied):
        await decision
    assert before == path.read_text()


async def test_replaced_chat_is_never_approved_by_old_name(policies):
    owner = Owner(Demo(), policies, False)
    profiles = Profiles()
    profiles.register(Profile("one", "Один", "", owner, Reading(owner.catalogue, policies)))
    await owner.view()
    chat = owner.chats["anna"]
    owner.catalogue.dialogs = AsyncMock(
        return_value=[chat.model_copy(update={"peer_id": 9201, "key": "renamed"})]
    )
    reviews = Reviews(profiles, cooldown=0)
    reviews.open = AsyncMock()
    assert await reviews.request(GRANT) == {"status": "not_approved"}
    reviews.open.assert_not_called()
    assert not policies.load().grants.get("renamed")


async def test_browser_failure_does_not_print_secret(monkeypatch, capsys):
    from tg_scope.interfaces.admin.http import panel

    monkeypatch.setattr("tg_scope.interfaces.admin.http.webbrowser.open", lambda url: False)
    async with asyncio.timeout(3):
        await panel(None)
    output = capsys.readouterr()
    assert "Не удалось открыть панель" in output.out
    assert "http://" not in output.out + output.err and "/#" not in output.out + output.err
