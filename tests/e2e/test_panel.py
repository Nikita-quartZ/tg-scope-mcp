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
        if os.getenv("PANEL_SCREENSHOT"):
            await page.screenshot(path=os.environ["PANEL_SCREENSHOT"], full_page=True)
        await page.locator("#allowed").click()
        await expect(page.locator(".chat")).to_have_count(3)
        await page.locator("#all").click()
        await page.locator("#filter").fill("Анна")
        await expect(page.locator(".chat")).to_have_count(1)
        await page.locator(".chat").click()
        await page.locator("#right-updates").click()
        await page.locator("#preview").click()
        await expect(page.locator("#content")).to_contain_text("Анна Волкова")
        await page.locator("#close").click()
        await page.locator("#save").click()
        await expect(page.locator("#notice")).to_contain_text("сохранены")
        assert policies.load().grants["anna"].start_after == 40
        await page.set_viewport_size({"width": 390, "height": 844})
        if os.getenv("MOBILE_SCREENSHOT"):
            await page.screenshot(path=os.environ["MOBILE_SCREENSHOT"], full_page=True)
        assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        await page.locator(".clear").click()
        await page.locator("#save").click()
        await expect(page.locator("#notice")).to_contain_text("сохранены")
        assert "anna" not in policies.load().grants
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
        await expect(page.locator("#appHash")).to_be_visible()
        await page.reload()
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
        await page.locator("#right-history").click()
        await page.locator("#save").click()
        await page.locator("#confirm").click()
        await page.locator(".sample").click()
        await expect(page.locator("#content")).to_contain_text("DEMO-42")
        await page.locator("#close").click()
        await page.locator("#add").click()
        await page.locator("#alias").fill("Дополнительный")
        await expect(page.locator("#appHash")).to_be_hidden()
        await page.locator("#begin").click()
        await expect(page.locator("#profiles option")).to_have_count(2)
        await expect(page.locator("#right-history")).not_to_be_checked()
        await page.locator("#profiles").select_option(index=0)
        await expect(page.locator("#right-history")).to_be_checked()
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
        await expect(new.locator("#appHash")).to_be_visible()
        await new.reload()
        await expect(new.locator("#appHash")).to_be_visible()
        await browser.close()
    await accounts.close()
