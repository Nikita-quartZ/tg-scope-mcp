import asyncio
import os
import secrets
import socket
from contextlib import asynccontextmanager

import pytest
import uvicorn
from playwright.async_api import async_playwright, expect

from tests.integration.test_profiles import fake_telegram  # noqa: F401
from tg_scope.adapters.accounts import Accounts
from tg_scope.adapters.demo import Demo, example
from tg_scope.adapters.storage import FilePolicies
from tg_scope.application.owner import Owner
from tg_scope.interfaces.admin.http import application


@asynccontextmanager
async def website(policies):
    secret = secrets.token_urlsafe()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host = f"127.0.0.1:{sock.getsockname()[1]}"
        ui = policies if isinstance(policies, Accounts) else Owner(Demo(), policies, True)
        app = application(ui, host, secret)
        server = uvicorn.Server(uvicorn.Config(app, log_level="critical", ws="none"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
            yield f"http://{host}/#{secret}"
        finally:
            server.should_exit = True
            await task


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_browser(tmp_path):
    policies = FilePolicies(tmp_path, 0)
    policies.save(example())
    async with website(policies) as url, async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page = await browser.new_page(viewport={"width": 1320, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(url)
        await expect(page.locator(".chat")).to_have_count(9)
        assert "#" not in page.url
        await page.reload()
        await expect(page.locator(".chat")).to_have_count(9)
        empty = await browser.new_page()
        await empty.goto(page.url)
        await expect(empty.locator("#authError")).to_contain_text("не авторизована")
        await empty.close()
        await expect(page.locator("#messages .bubble")).to_have_count(25)
        await expect(page.locator("#messages")).to_contain_text("DEMO-42")
        if os.getenv("PANEL_SCREENSHOT"):
            await page.screenshot(path=os.environ["PANEL_SCREENSHOT"], full_page=True)
        await page.locator("#allowed").click()
        await expect(page.locator(".chat")).to_have_count(3)
        await page.locator("#all").click()
        await page.locator("#filter").fill("Анна")
        await expect(page.locator(".chat")).to_have_count(1)
        await page.locator(".chat").click()
        await page.locator("#allow-read").click()
        await page.locator("#preview").click()
        await expect(page.locator("#content")).to_contain_text("Анна Волкова")
        await page.locator("#existing").click()
        await expect(page.locator("#content")).not_to_contain_text("Анна Волкова")
        await page.locator("#planned").click()
        await expect(page.locator("#content")).to_contain_text("Анна Волкова")
        await page.locator("#close").click()
        await page.locator("#save").click()
        await expect(page.locator("#notice")).to_contain_text("сохранены")
        assert policies.load().grants["anna"].start_after == 40
        await page.set_viewport_size({"width": 390, "height": 844})
        if os.getenv("MOBILE_SCREENSHOT"):
            await page.screenshot(path=os.environ["MOBILE_SCREENSHOT"], full_page=True)
        assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        await page.locator("#rightsTab").click()
        await page.locator("#allow-read").click()
        await page.locator("#save").click()
        await expect(page.locator("#notice")).to_contain_text("сохранены")
        assert "anna" not in policies.load().grants
        await page.locator("#messagesTab").click()
        await page.locator("#back").click()
        await expect(page.locator("#list")).to_be_visible()
        await browser.close()
        assert not errors


@pytest.mark.usefixtures("fake_telegram")
@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_accounts_browser(tmp_path):
    accounts = Accounts(tmp_path)
    async with website(accounts) as url, async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page = await browser.new_page(viewport={"width": 1320, "height": 980})
        page.set_default_timeout(8000)
        await page.goto(url)
        await expect(page.locator("#begin")).to_have_text("Открыть QR-код в Telegram")
        await expect(page.locator("#appHash")).to_be_hidden()
        await page.locator("#switchMode").click()
        await expect(page.locator("#appHash")).to_be_visible()
        await page.reload()
        await expect(page.locator("#begin")).to_have_text("Открыть QR-код в Telegram")
        await expect(page.locator("#appHash")).to_be_hidden()
        await page.locator("#switchMode").click()
        await expect(page.locator("#appHash")).to_be_visible()
        if os.getenv("LOGIN_SCREENSHOT"):
            await page.screenshot(path=os.environ["LOGIN_SCREENSHOT"], full_page=True)
        await page.locator("#appId").fill("123")
        await page.locator("#appHash").fill("b" * 32)
        await page.locator("#vaultPass").fill("dummy phrase!")
        await page.locator("#repeatPass").fill("dummy phrase!")
        await page.locator("#begin").click()
        await expect(page.locator("#qr")).to_be_visible()
        await expect(page.locator(".chat")).to_have_count(1)
        await page.locator("#allow-read").click()
        await page.locator("#save").click()
        await page.locator("#confirm").click()
        await page.locator(".sample").click()
        await expect(page.locator("#content")).to_contain_text("DEMO-42")
        await page.locator("#close").click()
        await page.locator("#add").click()
        await page.locator("#switchMode").click()
        await page.locator("#alias").fill("Дополнительный")
        await expect(page.locator("#appHash")).to_be_hidden()
        await page.locator("#begin").click()
        await expect(page.locator("#profiles option")).to_have_count(2)
        await expect(page.locator("#allow-read")).not_to_be_checked()
        await page.locator("#profiles").select_option(index=0)
        await expect(page.locator("#allow-read")).to_be_checked()
        await browser.close()
    await accounts.close()


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_refresh_button(tmp_path, monkeypatch):
    urls = []

    def capture(url):
        urls.append(url)
        return True

    monkeypatch.setattr("tg_scope.interfaces.admin.http.webbrowser.open", capture)
    accounts = Accounts(tmp_path)
    async with website(accounts) as url, async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page = await browser.new_page()
        page.set_default_timeout(5000)
        await page.goto(url.split("#")[0])
        await expect(page.locator("#authError")).to_contain_text("не авторизована")
        await page.get_by_role("button", name="Обновить", exact=True).click()
        await expect(page.locator("#authError")).to_contain_text("Открыли новую вкладку")
        assert len(urls) == 1 and urls[0] != url
        new = await browser.new_page()
        await new.goto(urls[0])
        await expect(new.locator("#begin")).to_have_text("Открыть QR-код в Telegram")
        await new.reload()
        await expect(new.locator("#begin")).to_have_text("Открыть QR-код в Telegram")
        await browser.close()
    await accounts.close()


WEB_PAGE = """
<section id="LeftColumn"><div class="chat-list">
    <div class="Chat" data-testid="chat-item--42">
        <a class="ListItem-button" href="#-42"><div class="info-row"><span class="fullName">Проект</span></div></a>
        <span>Превью сообщения</span>
    </div>
    <div class="Chat"><a class="ListItem-button" href="#73"><div class="info-row">
        <span class="fullName">Личный</span></div></a></div>
    <div class="Chat" data-testid="chat-item-777000"><div class="info-row">
        <span class="fullName">Служебный</span></div></div>
    <div class="Chat" data-testid="chat-item-12"><a class="ListItem-button" href="#13">
        <div class="info-row"><span class="fullName">Подмена</span></div></a></div>
</div></section>
<section id="MiddleColumn">
    <div class="MiddleHeader"><div class="chat-info-wrapper"><div data-peer-id="-42">Проект</div></div></div>
    <div class="MessageList">
        <div class="Message" data-message-id="110">
          <span class="message-title-name">Тест</span><div class="text-content">Проверка<span class="MessageMeta"><span class="message-time">12.34</span></span></div>
        </div>
        <div class="Message own" data-message-id="111"><div class="text-content">Ответ</div></div>
        <div class="Message is-protected" data-message-id="112"><div class="text-content">Закрыто</div></div>
    </div>
    <div class="MessageList" hidden><div class="Message" data-message-id="113"><div class="text-content">Другой чат</div></div></div>
</section>
"""
WEB_QR = '<div id="auth-qr-form"><div class="qr-inner shown"><div class="qr-container"><svg width="30" height="30"></svg></div></div></div>'


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_web_login_permissions_read_and_reconnect(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from tg_scope.adapters.web import URL
    from tg_scope.domain.models import Context, Denied, History, ListChats, Search

    accounts = Accounts(tmp_path, open_web=True)
    async with website(accounts) as url, async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        login_windows = []
        paths = []

        async def simulated_browser(engine, folder, visible):
            ctx = await browser.new_context()
            paths.append((folder, visible))
            body = WEB_QR if visible else WEB_PAGE
            await ctx.route(
                "**/*", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body=body)
            )
            tab = await ctx.new_page()
            await tab.goto(URL)
            if visible:
                login_windows.append(tab)
            return ctx

        monkeypatch.setattr("tg_scope.adapters.web.browser", simulated_browser)
        monkeypatch.setattr("tg_scope.adapters.web.WebAccounts.driver", AsyncMock())
        page = await browser.new_page()
        page.set_default_timeout(7000)
        await page.goto(url)
        await expect(page.locator("#webWait")).to_be_visible()
        await expect(page.locator("#keys")).to_be_hidden()
        await expect(page.locator("#vaultFields")).to_be_hidden()
        await page.reload()
        await expect(page.locator("#webWait")).to_be_visible()
        async with asyncio.timeout(5):
            while not accounts.web.ready.is_file():  # noqa: ASYNC110
                await asyncio.sleep(0.05)
        assert len(login_windows) == 1
        await login_windows[0].set_content(WEB_PAGE)
        await expect(page.locator(".chat")).to_have_count(2, timeout=8000)
        assert login_windows[0].is_closed()
        assert paths[0] == (paths[1][0], True) and not paths[1][1]
        assert not accounts.web.ready.exists()
        assert "Превью" not in await page.locator("#list").inner_text()
        await expect(page.locator("#webNotice")).to_be_visible()
        await expect(page.locator("#messages .bubble")).to_have_count(0)
        await page.locator("#list .chat").first.click()
        await expect(page.locator("#messages .bubble")).to_have_count(2)
        await expect(page.locator("#messages .own")).to_contain_text("Ответ")
        assert not (await accounts.profiles.run(ListChats()))["chats"]
        assert not await page.locator("#allow-read").is_checked()
        if os.getenv("WEB_UI_SHOT"):
            await page.screenshot(path=os.environ["WEB_UI_SHOT"])
        await expect(page.locator("#right-updates")).to_have_count(0)
        assert not (await accounts.profiles.run(ListChats()))["chats"]
        await expect(page.get_by_role("switch")).to_have_count(1)
        await page.get_by_role("switch", name="Разрешить ИИ читать этот чат").click()
        await page.locator("#save").click()
        await expect(page.locator("#subtitle")).to_contain_text("прочитанными")
        assert not (await accounts.profiles.run(ListChats()))["chats"]
        await page.locator("#confirm").click()
        await page.locator(".sample").click()
        await expect(page.locator("#content")).to_contain_text("Проверка")
        await expect(page.locator("#content")).not_to_contain_text("Закрыто")
        await page.locator("#close").click()
        profiles = accounts.profiles
        rows = (await profiles.run(ListChats()))["chats"]
        assert len(rows) == 1 and rows[0]["title"] == "Проект"
        assert rows[0]["scope"] == "web_window"
        key = rows[0]["chat"]
        messages = (await profiles.run(History(chat=key)))["messages"]
        assert [m["text"] for m in messages] == ["Ответ", "Проверка"]
        assert messages[0]["mine"] and messages[1]["sender"] == "Тест"
        result = await profiles.run(Search(chat=key, query="ПРОВ"))
        assert [m["id"] for m in result["messages"]] == [110]
        result = await profiles.run(Context(chat=key, message_id=111))
        assert [m["id"] for m in result["messages"]] == [110, 111]
        await page.locator("#add").click()
        await page.locator("#alias").fill("Дополнительный")
        await page.locator("#begin").click()
        await expect(page.locator("#webWait")).to_be_visible()
        await login_windows[1].set_content(WEB_PAGE)
        await expect(page.locator("#profiles option")).to_have_count(2, timeout=8000)
        await expect(page.locator("#allow-read")).not_to_be_checked()
        assert paths[2][0] != paths[0][0]
        assert len((await profiles.run(ListChats()))["chats"]) == 1
        await accounts.close()
        restored = Accounts(tmp_path)
        await restored.web.restore()
        assert len(restored.profiles.items) == 2
        assert not (await restored.profiles.run(ListChats()))["chats"]
        with pytest.raises(Denied):
            await restored.profiles.run(History(chat=key))
        await restored.close()
        await browser.close()


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_web_rejects_ambiguous_chats_and_auth_forms():
    from tg_scope.adapters.web import URL, LiveRights, WebLink, WebSource
    from tg_scope.domain.models import Chat, Denied, History

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        tab = await browser.new_page()
        html = (
            WEB_PAGE
            + '<div id="MiddleColumn"><div class="MessageList">Другая переписка</div></div>'
        )
        await tab.route("**/*", lambda r: r.fulfill(content_type="text/html", body=html))
        await tab.goto(URL)
        link = WebLink(key="c" * 24, label="Первый")
        rights = LiveRights(link)
        src = WebSource(tab, link, rights)
        chat = Chat(key=src.key(-42), peer_id=-42, kind="group", title="Проект")
        with pytest.raises(Denied):
            await src.fetch(chat, History(chat=chat.key))
        await tab.set_content(
            '<div id="auth-qr-form" hidden></div><div id="auth-password-form">Пароль</div>'
        )
        with pytest.raises(Denied):
            await src.ensure()
        assert not rights.enabled
        await browser.close()


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_three_panes_sorting_filtering_and_scale(tmp_path):
    policies = FilePolicies(tmp_path, 0)
    policies.save(example())
    async with website(policies) as url, async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page = await browser.new_page(viewport={"width": 1512, "height": 780})
        page.set_default_timeout(4500)
        await page.goto(url)
        await expect(page.locator(".bubble")).to_have_count(25)
        await expect(page.locator("#order")).to_have_value("recent")
        await expect(page.locator(".chat strong").first).to_have_text("Продукт и дизайн")
        await page.locator("#order").select_option("name")
        await expect(page.locator(".chat strong").first).to_have_text("Алексей Миронов")
        await page.locator("#order").select_option("recent")
        await expect(page.locator(".chat strong").first).to_have_text("Продукт и дизайн")
        await page.keyboard.press("Control+k")
        await expect(page.locator("#filter")).to_be_focused()
        await page.keyboard.type("zzzzzz")
        await expect(page.locator("#messages")).to_be_empty()
        await page.locator("#list button").click()
        await page.locator(".chat").nth(2).click()
        await page.locator("#allow-read").click()
        await page.locator("#reset").click()
        await expect(page.locator("#allow-read")).not_to_be_checked()
        await expect(page.locator("#save")).to_be_disabled()
        for mode in ["default", "large", "xl"]:
            await page.locator("#scale").click()
            await page.locator('[data-scale="' + mode + '"]').click()
            for width, height in [(1512, 765), (2048, 750), (1100, 720), (900, 675), (390, 740)]:
                await page.set_viewport_size({"width": width, "height": height})
                assert await page.evaluate(
                    "document.documentElement.scrollWidth<=innerWidth && document.documentElement.scrollHeight<=innerHeight"
                ), (mode, width)
                if width > 1060:
                    assert await page.evaluate("""()=>{
                      const [left,middle,right]=['aside','#thread','.editor'].map(s=>document.querySelector(s).getBoundingClientRect())
                      return left.right<=middle.left+1 && middle.right<=right.left+1 && right.right<=innerWidth+1 && middle.width>340
                    }""")
        await page.reload()
        await expect(page.locator("html")).to_have_attribute("data-text-size", "xl")
        await browser.close()


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_web_recency_matches_visual_order():
    from tg_scope.adapters.web import URL, LiveRights, WebLink, WebSource

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page = await browser.new_page()
        fixture = WEB_PAGE.replace(
            'class="chat-list"', 'class="chat-list" style="display:flex; flex-direction:column"'
        ).replace(
            '<div class="Chat"><a',
            '<div class="Chat" style="order:-1"><div class="LastMessageMeta"><span class="time">14:36</span></div><a',
        )
        await page.route(
            "**/*", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body=fixture)
        )
        await page.goto(URL)
        link = WebLink(key="a" * 24, label="Рабочий")
        src = WebSource(page, link, LiveRights(link))
        chats = await src.dialogs()
        assert [c.title for c in chats] == ["Личный", "Проект"]
        assert chats[0].activity == "14:36"
        assert "activity" not in chats[0].model_dump()
        await browser.close()


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_slow_thread_cannot_replace_another_chat(tmp_path):
    policies = FilePolicies(tmp_path, 0)
    policies.save(example())
    first_sent = asyncio.Event()
    allow_slow = asyncio.Event()
    slow_done = asyncio.Event()

    async def respond(route):
        key = route.request.post_data_json["chat"]
        if key == "product":
            first_sent.set()
            await allow_slow.wait()
        await route.fulfill(
            json={
                "chat": key,
                "messages": [{"sender": "Тест", "mine": False, "text": key, "date": ""}],
            }
        )
        if key == "product":
            slow_done.set()

    async with website(policies) as url, async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page = await browser.new_page()
        await page.route("**/api/conversation", respond)
        await page.goto(url)
        await asyncio.wait_for(first_sent.wait(), 5)
        await page.locator(".chat").nth(1).click()
        await expect(page.locator(".bubble p")).to_have_text("engineering")
        allow_slow.set()
        await asyncio.wait_for(slow_done.wait(), 5)
        await page.wait_for_load_state("networkidle")
        await expect(page.locator(".bubble p")).to_have_text("engineering")
        await browser.close()
