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
        await owner.change(Change(revision=0, grants={"anna": ["history"]}))
    with pytest.raises(Denied):
        await owner.change(Change(revision=0, grants={"unknown": ["history"]}, confirmed=True))
    await owner.change(Change(revision=0, grants={"engineering": ["updates"]}))
    assert policies.load().grants["engineering"].start_after == 38
    with pytest.raises(Conflict):
        await owner.change(Change(revision=0, grants={}))
    await owner.change(Change(revision=1, grants={}))
    await owner.change(Change(revision=2, grants={"engineering": ["updates"]}, confirmed=True))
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
        data = {"revision": 0, "grants": {"anna": ["updates"]}}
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
