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
async def website(policies, *, reviews=None, clients=None):
    secret = secrets.token_urlsafe()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host = f"127.0.0.1:{sock.getsockname()[1]}"
        ui = (
            policies
            if policies is None or isinstance(policies, Accounts)
            else Owner(Demo(), policies, True)
        )
        app = application(ui, host, secret, reviews=reviews, clients=clients)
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
        page = await browser.new_page(viewport={"width": 1320, "height": 1040})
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
        await expect(page.locator(".media.photo")).to_have_count(1)
        await expect(page.locator(".media.round")).to_have_count(1)
        await page.locator(".media.voice button").click()
        await expect(page.locator(".media.voice .mediaAnswer")).to_contain_text("заголовком")
        await page.locator(".media.video button").click()
        await expect(page.locator(".media.video .mediaAnswer")).to_contain_text("сборку")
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
<section id="LeftColumn">
 <button data-testid="main-menu-button" onclick="document.getElementById('settingsEntry').hidden=false">Меню</button>
 <button hidden data-testid="main-menu-settings" id="settingsEntry" onclick="document.getElementById('settings').hidden=false">Настройки</button>
 <div hidden class="settings-main-scroll" id="settings"><div class="ProfileInfo"><div class="Avatar" data-peer-id="12345">Я</div></div></div>
 <script>document.addEventListener("keydown",e=>{if(e.key==="Escape"){document.getElementById("settings").hidden=document.getElementById("settingsEntry").hidden=true}})</script>
 <div class="chat-list">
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
async def test_web_login_permissions_read_and_reconnect(media_workspace, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from tg_scope.adapters.web import URL
    from tg_scope.domain.models import Context, Denied, History, ListChats, Search

    accounts = Accounts(tmp_path, open_web=True)
    async with website(accounts) as url, async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        login_windows = []
        paths = []

        async def simulated_browser(engine, folder, visible, downloads=None):
            assert visible or downloads.is_dir()
            ctx = await browser.new_context()
            paths.append((folder, visible))
            # Открытие диалога происходит при загрузке документа с нужным фрагментом
            body = (
                WEB_QR
                if visible
                else WEB_PAGE
                + """<script>
              if (location.hash !== "#-42") document.getElementById("MiddleColumn").remove()
            </script>"""
            )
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
        # Telegram может оставить в виртуальном списке только нижнюю часть диалогов
        context = next(iter(accounts.web.contexts.values()))
        await context.pages[0].locator(".chat-list .Chat").first.evaluate("node=>node.remove()")
        await page.locator("#reload").click()
        await expect(page.locator("#reload")).to_be_enabled()
        await expect(page.locator(".chat")).to_have_count(2)
        assert "Превью" not in await page.locator("#list").inner_text()
        await expect(page.locator("#webNotice")).to_be_visible()
        await expect(page.locator("#messages .bubble")).to_have_count(0)
        await page.locator("#list .chat").first.click()
        await expect(page.locator("#messages .bubble")).to_have_count(0)
        await page.get_by_role("button", name="Показать переписку").click()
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
        await expect(page.locator("#webOpen")).not_to_be_checked()
        await page.locator("#webOpen").check()
        # Выбор другого чата не должен переносить в него разрешение Web
        await page.locator("#list .chat").last.click()
        await expect(page.locator("#webOpen")).not_to_be_checked()
        await expect(page.locator("#webOpen")).to_be_disabled()
        await page.locator("#list .chat").first.click()
        await expect(page.locator("#webOpen")).to_be_checked()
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
        assert rows[0]["web_open_allowed"] is True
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
        assert [r["chat"] for r in (await restored.profiles.run(ListChats()))["chats"]] == [key]
        assert len((await restored.profiles.run(History(chat=key)))["messages"]) == 2
        from tg_scope.application.owner import Change

        current = next(
            p.owner
            for p in restored.profiles.items.values()
            if key in p.owner.policies.load().grants
        )
        await current.change(Change(revision=current.policies.load().revision, grants={}))
        with pytest.raises(Denied):
            await restored.profiles.run(History(chat=key))
        await restored.close()
        restored = Accounts(tmp_path)
        await restored.web.restore()
        assert len(restored.profiles.items) == 2
        assert not (await restored.profiles.run(ListChats()))["chats"]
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


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_client_config_and_button_from_stdio(tmp_path, monkeypatch):
    import json
    import sys
    import tempfile
    import tomllib
    from pathlib import Path

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from tests.integration.test_clients import EXAMPLE
    from tg_scope.adapters.clients import ClientSettings
    from tg_scope.application.profiles import Profile
    from tg_scope.application.reading import Reading
    from tg_scope.application.review import Reviews
    from tg_scope.domain.models import AccessRequest, Policy
    from tg_scope.transport.local import listen

    accounts = Accounts(tmp_path)
    settings = ClientSettings(tmp_path)
    config = settings.paths["codex"]
    config.parent.mkdir()
    config.write_text(EXAMPLE)
    store = FilePolicies(tmp_path, 0)
    store.save(Policy(account=0))
    demo = Demo()
    accounts.profiles.register(
        Profile(
            "a", "Личный", "Telegram Web", Owner(demo, store, False, web=True), Reading(demo, store)
        )
    )
    reviews = Reviews(accounts.profiles, cooldown=0)
    tabs = []

    def open_tab(url):
        tabs.append(url)
        return True

    monkeypatch.setattr("tg_scope.interfaces.admin.http.webbrowser.open", open_tab)
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        sock = Path(folder) / "r.sock"
        params = StdioServerParameters(
            command=str(Path(sys.executable).with_name("tg-scope")),
            args=["mcp", "--socket", str(sock)],
        )
        async with (
            website(accounts, reviews=reviews, clients=settings) as url,
            website(None, clients=settings) as settings_url,
            listen(sock, accounts.profiles, os.getuid(), reviews=reviews),
            stdio_client(params) as (incoming, outgoing),
            ClientSession(incoming, outgoing) as session,
            async_playwright() as playwright,
        ):
            await session.initialize()
            browser = await playwright.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
            context = await browser.new_context(viewport={"width": 1440, "height": 780})
            page = await context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto(url)
            await expect(page.locator(".chat")).to_have_count(9)
            await expect(page.locator("#clients")).to_have_count(0)
            prefs = await context.new_page()
            await prefs.goto(settings_url)
            await expect(prefs.locator("#listing")).to_have_value("inherit")
            await prefs.locator("#listing").select_option("allow")
            await prefs.locator("#reading").select_option("ask")
            await prefs.locator("#changes").select_option("ask")
            await expect(prefs.locator("#changes option[value=allow]")).to_have_count(0)
            assert config.read_text() == EXAMPLE
            if os.getenv("CLIENT_SHOT"):
                await prefs.screenshot(path=os.environ["CLIENT_SHOT"])
            await prefs.locator("#clientApply").click()
            await expect(prefs.locator("#clientResult")).to_contain_text("сохранены")
            native = tomllib.loads(config.read_text())["mcp_servers"]["tg-scope"]["tools"]
            assert native["list_chats"]["approval_mode"] == "approve"
            assert all(
                native[name]["approval_mode"] == "prompt"
                for name in [
                    "history",
                    "context",
                    "search",
                    "updates",
                    "read_media",
                    "request_access",
                    "request_client_mode",
                ]
            )
            await prefs.locator('[data-client="claude"]').click()
            await expect(prefs.locator("#snippet")).to_be_visible()
            assert (
                "mcp__tg-scope__request_access"
                in json.loads(await prefs.locator("#snippet").input_value())["permissions"]["ask"]
            )

            assert not (await session.call_tool("list_chats", {})).structuredContent["chats"]
            for action, choice, expected in [
                ("grant", "decline", False),
                ("grant", "approve", True),
                ("revoke", "approve", False),
            ]:
                request = asyncio.create_task(
                    session.call_tool(
                        "request_access",
                        {"action": action, "chat": "Анна Волкова", "profile": "Личный"},
                    )
                )
                async with asyncio.timeout(5):
                    while not tabs:  # noqa: ASYNC110
                        await asyncio.sleep(0.03)
                review = await page.context.new_page()
                await review.set_viewport_size({"width": 850, "height": 760})
                await review.goto(tabs.pop())
                await expect(review.locator("#chat")).to_have_text("Анна Волкова")
                await expect(review.locator("#profile")).to_have_text("Личный")
                assert "#" not in review.url
                assert not request.done()
                assert ("anna" in store.load().grants) == (action == "revoke")
                if os.getenv("REVIEW_SHOT") and action == "grant":
                    await review.screenshot(path=os.environ["REVIEW_SHOT"])
                await review.locator("#" + choice).click()
                result = await asyncio.wait_for(request, 5)
                assert result.structuredContent["status"] == (
                    "approved" if choice == "approve" else "not_approved"
                )
                await expect(review.locator("#request")).to_be_hidden()
                await expect(page.locator("#allowed span")).to_have_text("1" if expected else "0")
                await review.close()
                assert (
                    bool((await session.call_tool("list_chats", {})).structuredContent["chats"])
                    == expected
                )
            before = config.read_text()
            for choice in ("decline", "approve"):
                request = asyncio.create_task(
                    session.call_tool(
                        "request_client_mode",
                        {"client": "codex", "group": "reading", "mode": "allow"},
                    )
                )
                async with asyncio.timeout(5):
                    while not tabs:  # noqa: ASYNC110
                        await asyncio.sleep(0.03)
                review = await page.context.new_page()
                await review.set_viewport_size({"width": 850, "height": 760})
                await review.goto(tabs.pop())
                await expect(review.locator("#question")).to_contain_text("Codex")
                await expect(review.locator("#chat")).to_have_text("Спрашивать → Разрешить")
                await expect(review.locator("#profile")).to_have_text("Чтение сообщений")
                assert not request.done() and config.read_text() == before
                if os.getenv("MODE_SHOT"):
                    await review.screenshot(path=os.environ["MODE_SHOT"])
                await review.locator("#" + choice).click()
                result = await asyncio.wait_for(request, 5)
                assert result.structuredContent["status"] == (
                    "approved" if choice == "approve" else "not_approved"
                )
                if choice == "decline":
                    assert config.read_text() == before
                else:
                    native = tomllib.loads(config.read_text())["mcp_servers"]["tg-scope"]["tools"]
                    assert native["history"]["approval_mode"] == "approve"
                    assert native["request_client_mode"]["approval_mode"] == "prompt"
                await expect(review.locator("#request")).to_be_hidden()
                await review.close()
            await prefs.reload()
            await expect(prefs.locator("#reading")).to_have_value("allow")
            await prefs.close()
            _, writer = await asyncio.open_unix_connection(sock)
            writer.write(
                AccessRequest(action="grant", chat="Анна Волкова").model_dump_json().encode()
                + b"\n"
            )
            await writer.drain()
            async with asyncio.timeout(3):
                while not tabs:  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
                writer.close()
                await writer.wait_closed()
                while reviews.pending:  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
            assert not store.load().grants and not errors
            await browser.close()
    await accounts.close()


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_standalone_preferences_without_telegram(tmp_path):
    import httpx

    from tests.integration.test_clients import setup_file

    clients, path = setup_file(tmp_path)
    before = path.read_text()
    async with website(None, clients=clients) as url, async_playwright() as p:
        origin, secret = url.split("/#")
        headers = {"Origin": origin, "Authorization": "Bearer " + secret}
        async with httpx.AsyncClient(base_url=origin, headers=headers) as http:
            for route in ("view", "save", "conversation", "sample", "review", "decide", "begin"):
                assert (await http.post("/api/" + route, json={})).status_code == 404
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page = await browser.new_page(viewport={"width": 1150, "height": 760})
        await page.goto(url)
        await expect(page.locator("#reading")).to_have_value("inherit")
        await expect(page.locator("#preferences")).to_be_visible()
        await expect(page.locator("#clientClose")).to_be_hidden()
        await expect(page.locator("main")).to_be_hidden()
        await expect(page.locator("#auth")).to_be_hidden()
        if os.getenv("STANDALONE_SHOT"):
            await page.screenshot(path=os.environ["STANDALONE_SHOT"])
        await page.locator("#reading").select_option("ask")
        assert path.read_text() == before
        await page.locator("#clientApply").click()
        await expect(page.locator("#clientResult")).to_contain_text("сохранены")
        await page.reload()
        await expect(page.locator("#reading")).to_have_value("ask")
        assert "approval_mode" in path.read_text()
        await browser.close()


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_web_late_messages_and_previews_stay_in_panel(tmp_path):
    from tg_scope.adapters.web import URL, LiveRights, WebLink, WebSource
    from tg_scope.application.owner import Change, Conversation
    from tg_scope.application.reading import Reading
    from tg_scope.domain.models import History, ListChats

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page = await browser.new_page()
        fixture = WEB_PAGE.replace(
            "<span>Превью сообщения</span>",
            """<span class="last-message">Превью сообщения</span>
            <span class="chat-badge-transition">3</span>
            <div class="Avatar"><canvas width="3" height="3"></canvas></div>""",
        )
        fixture += """
        <script>
        setTimeout(()=>{
          const row=document.createElement('div')
          row.className='Message'
          row.dataset.messageId='117'
          row.innerHTML='<div class="text-content">Вторая<br>строка<span class="MessageMeta">12.34</span></div>'
          document.querySelector('.MessageList').append(row)
        },720)
        </script>"""
        await page.route(
            "**/*",
            lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=fixture),
        )
        await page.goto(URL)
        link = WebLink(key="c" * 24, label="Профиль")
        from tg_scope.adapters.web_identity import identify, verify_binding

        rights = LiveRights(link, tmp_path)
        binding = await identify(page, link.key)
        verify_binding(tmp_path, binding, enroll=True)
        source = WebSource(page, link, rights, binding=binding)
        owner = Owner(source, rights, False, web=True)
        view = await owner.view()
        first = view["chats"][0]
        key = first["key"]
        assert first["avatar"].startswith("data:image/webp;base64,")
        assert first["preview"] == "Превью сообщения" and first["unread"] == 3
        result = await owner.conversation(Conversation(chat=key))
        assert [row["text"] for row in result["messages"]] == [
            "Проверка",
            "Ответ",
            "Вторая\nстрока",
        ]
        assert not rights.load().grants
        await owner.change(Change(revision=0, grants={key: "read"}, confirmed=True))
        reader = Reading(source, rights)
        for payload in (
            await reader.run(ListChats()),
            await reader.run(History(chat=key)),
            (tmp_path / "selection.json").read_text(),
        ):
            assert "Превью сообщения" not in str(payload) and "data:image" not in str(payload)
        await browser.close()


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Проверка навигации в браузере")
async def test_quote_nav_and_back(policies):
    async with website(policies) as url, async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page = await browser.new_page(
            viewport={"width": 1320, "height": 1040}, reduced_motion="reduce"
        )
        page.set_default_timeout(4500)
        await page.goto(url)
        await expect(page.locator('[data-mid="34"] .quoteLine')).to_have_text(
            "Фото  ·  два скриншота", use_inner_text=True
        )
        await page.locator('[data-mid="40"] .quote').click()
        await expect(page.locator('[data-mid="39"]')).to_be_focused()
        await page.locator('[data-mid="39"] .quote').press("Enter")
        await expect(page.locator('[data-mid="37"]')).to_be_focused()
        back = page.locator("#returnReply")
        await back.click()
        await expect(page.locator('[data-mid="39"]')).to_be_focused()
        await back.click()
        await expect(page.locator('[data-mid="40"]')).to_be_focused()
        await expect(back).to_be_hidden()
        await page.locator('[data-mid="37"] .replyCount').click()
        choices = page.locator('[data-mid="37"] .replyList button')
        await expect(choices).to_have_count(2)
        if os.getenv("REPLY_SCREENSHOT"):
            await expect(page.locator(".highlighted")).to_have_count(0)
            await page.locator("#messages").evaluate("e=>e.scrollTop=e.scrollHeight")
            await page.mouse.move(3, 3)
            await page.screenshot(path=os.environ["REPLY_SCREENSHOT"])
        await choices.first.click()
        await expect(page.locator('[data-mid="38"]')).to_be_focused()
        await page.locator(".chat").nth(1).click()
        await expect(back).to_be_hidden()
        await expect(page.locator('[data-mid="40"]')).to_have_count(1)
        await page.set_viewport_size({"width": 390, "height": 740})
        await page.locator('[data-mid="40"] .quote').click()
        await expect(back).to_be_visible()
        assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        await browser.close()


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Проверка разметки Telegram Web")
async def test_web_replies_never_treat_quoted_text_as_body():
    from tg_scope.adapters.web import URL, LiveRights, WebLink, WebSource
    from tg_scope.domain.models import Chat, History, Search

    def embedded(name, text, extra=""):
        return f'<div class="EmbeddedMessage" data-testid="embedded-message"><div class="message-text"><p class="embedded-text-wrapper">{text}</p><span class="embedded-sender">{name}</span>{extra}</div></div>'

    def entry(mid, body, reply="", attrs=""):
        return f'<div class="Message" data-message-id="{mid}" {attrs}><span class="message-title-name">Тест</span>{reply}<div class="text-content">{body}</div></div>'

    html = WEB_PAGE.replace(
        '<div class="MessageList">',
        '<div class="MessageList">'
        + entry(210, "Встреча в офисе")
        + entry(
            211,
            "Да",
            embedded("Тест", "Встреча в офисе", '<span class="voice-duration">0:22</span>'),
        )
        + entry(212, "Встреча в офисе")
        + entry(213, "Другой ответ", embedded("Тест", "Встреча в офисе"))
        + entry(
            214,
            "",
            embedded(
                "Тест", "Закрытый фрагмент", '<span class="embedded-sender-chat">Другой чат</span>'
            ),
            'data-reply-to-message-id="210"',
        )
        + entry(
            215,
            "Связанный ответ",
            embedded("Тест", "Встреча в офисе"),
            'data-reply-to-message-id="210"',
        )
        + entry(
            216,
            "Подмена",
            embedded("Тест", "Встреча в офисе"),
            'data-reply-to-message-id="210" data-reply-to-peer-id="-10"',
        ),
    )
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        tab = await browser.new_page()
        await tab.route(
            "**/*", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body=html)
        )
        await tab.goto(URL)
        link = WebLink(key="e" * 24, label="Демо")
        src = WebSource(tab, link, LiveRights(link))
        chat = Chat(key=src.key(-42), peer_id=-42, kind="group", title="Проект")
        rows = {r.id: r for r in await src.fetch(chat, History(chat=chat.key))}
        assert rows[211].reply_to == 210 and rows[211].reply_match == "preview"
        assert not rows[211].attachment and not rows[211].duration
        assert rows[213].has_reply and rows[213].reply_to is None
        assert rows[214].text == "" and not rows[214].reply_to
        assert rows[215].reply_to == 210 and rows[215].reply_match == "id"
        assert not rows[216].reply_to
        assert not await src.fetch(chat, Search(chat=chat.key, query="Закрытый"))
        await browser.close()


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Запусти с BROWSER_TESTS=1")
async def test_revoke_all_includes_invisible_chats(tmp_path):
    from unittest.mock import AsyncMock

    from tg_scope.adapters.web import LiveRights, WebLink
    from tg_scope.application.profiles import Profile
    from tg_scope.application.reading import Reading
    from tg_scope.domain.models import Chat, Grant, Policy

    link = WebLink(key="c" * 24, label="Профиль")
    rights = LiveRights(link, tmp_path)
    chat = Chat(key=rights.key(15), title="Пример", kind="user", peer_id=15)
    rights.save(
        Policy(
            account=rights.policy.account,
            revision=1,
            grants={chat.key: Grant(chat=chat, rights="read")},
        )
    )
    rights = LiveRights(link, tmp_path)
    catalogue = Demo()
    catalogue.dialogs = AsyncMock(return_value=[])
    owner = Owner(catalogue, rights, False, web=True)
    accounts = Accounts(tmp_path)
    accounts.profiles.register(
        Profile(link.key, link.label, "Telegram Web", owner, Reading(catalogue, rights))
    )
    async with website(accounts) as url, async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        page = await browser.new_page()
        page.set_default_timeout(5000)
        await page.goto(url)
        await expect(page.locator(".chat")).to_contain_text("Недоступный чат")
        await page.locator(".chat").click()
        await expect(page.locator("#readDescription")).to_contain_text("приостановлено")
        await expect(page.locator(".sample")).to_have_count(0)
        await page.locator("#preview").click()
        await expect(page.locator("#subtitle")).to_contain_text("приостановлено 1")
        page.once("dialog", lambda d: d.dismiss())
        await page.locator("#revokeAll").click()
        assert rights.pending == {chat.key}
        page.once("dialog", lambda d: d.accept())
        await page.locator("#revokeAll").click()
        await expect(page.locator("#notice")).to_contain_text("сохранены")
        assert not rights.pending and not LiveRights(link, tmp_path).pending
        await browser.close()
    await accounts.close()
