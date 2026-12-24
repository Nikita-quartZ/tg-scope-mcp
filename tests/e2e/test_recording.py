import asyncio
import base64
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from playwright.async_api import async_playwright, expect

from tests.e2e.test_panel import WEB_PAGE, website
from tg_scope.adapters import recognition
from tg_scope.adapters.accounts import Accounts
from tg_scope.adapters.web import URL, LiveRights, WebLink, WebSource
from tg_scope.application.owner import Change, Owner
from tg_scope.application.profiles import Profile
from tg_scope.application.reading import Reading
from tg_scope.application.review import Reviews
from tg_scope.domain.models import Denied
from tg_scope.transport.local import listen


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Проверка в браузере")
@pytest.mark.parametrize("kind", ["voice", "video", "document"])
async def test_media_browser_to_mcp(media_workspace, tmp_path, monkeypatch, kind):
    # Используем только вымышленные данные. Реальная модель подключается в отдельном локальном прогоне
    real = os.environ.get("TG_SCOPE_TEST_MEDIA")
    name = "voice.ogg" if kind == "voice" else "video.mp4"
    binary = (Path(real) / name).read_bytes() if real else b"synthetic recording"
    encoded = base64.b64encode(binary).decode()
    tag = "voice-duration" if kind == "voice" else "message-media-duration"
    markup = f'<div class="message-content"><div class="media-inner"><span class="{tag}">0:07</span></div></div>'
    if kind == "document":
        binary = "Макет готов в четверг".encode()
        encoded = base64.b64encode(binary).decode()
        markup = '<div class="message-content"><div class="File"><span class="file-title">test.txt</span></div></div>'
    html = WEB_PAGE.replace(
        '<span class="message-title-name">', markup + '<span class="message-title-name">'
    )
    html += """<script>
    document.querySelector('.message-content').oncontextmenu=e=>{
      e.preventDefault()
      let item=document.createElement('button')
      item.className="MenuItem"
      item.innerHTML='<span class="icon-download">Скачать</span>'
      item.onclick=()=>{
        const data=Uint8Array.from(atob('BASE64'),c=>c.charCodeAt(0))
        const a=document.createElement('a')
        a.href=URL.createObjectURL(new Blob([data]))
        a.download="test.txt"
        a.click()
        item.remove()
      }
      document.body.append(item)
    }</script>""".replace("BASE64", encoded)
    if not real:

        async def recognize(data, query, mode):
            assert data == binary and mode == kind
            return {
                "segments": [{"text": "Во сколько встреча?"}],
                "frames": ["/9j/2Q=="] if query.include_frames and kind == "video" else [],
            }

        monkeypatch.setattr(recognition, "recognize", AsyncMock(side_effect=recognize))
    async with async_playwright() as p:
        scratch = tmp_path / "downloads"
        scratch.mkdir()
        browser = await p.chromium.launch(
            channel=os.getenv("BROWSER_CHANNEL"), downloads_path=scratch
        )
        tab = await browser.new_page(accept_downloads=True)
        await tab.route(
            "**/*", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body=html)
        )
        await tab.goto(URL)
        link = WebLink(key="c" * 24, label="Профиль")
        rights = LiveRights(link, tmp_path)
        from tg_scope.adapters.web_identity import identify, verify_binding

        binding = await identify(tab, link.key)
        verify_binding(tmp_path, binding, enroll=True)
        src = WebSource(tab, link, rights, scratch, binding=binding)
        owner = Owner(src, rights, False, web=True)
        reader = Reading(src, rights, web=True)
        accounts = Accounts(tmp_path)
        accounts.profiles.register(Profile(link.key, link.label, "Telegram Web", owner, reader))
        key = src.key(-42)
        await owner.view()
        with tempfile.TemporaryDirectory(dir="/tmp") as d:
            sock = Path(d) / "s"
            params = StdioServerParameters(
                command=str(Path(sys.executable).with_name("tg-scope")),
                args=["mcp", "--codex", "--socket", str(sock)],
                env={"CODEX_HOME": str(tmp_path / "codex")},
            )
            reviews = Reviews(accounts.profiles, cooldown=0)
            tabs = asyncio.Queue()
            loop = asyncio.get_running_loop()

            def open_tab(link):
                loop.call_soon_threadsafe(tabs.put_nowait, link)
                return True

            monkeypatch.setattr("tg_scope.interfaces.admin.http.webbrowser.open", open_tab)

            async with (
                listen(sock, accounts.profiles, os.getuid(), reviews=reviews),
                stdio_client(params) as (a, b),
                ClientSession(a, b) as session,
                website(accounts, reviews=reviews) as url,
            ):
                await session.initialize()
                query = {"chat": key, "message_id": 110, "include_frames": kind == "video"}
                assert (await session.call_tool("read_media", query)).structuredContent == {
                    "error": "access_denied"
                }
                assert tabs.empty()
                await owner.change(Change(revision=0, grants={key: "read"}, confirmed=True))
                blocked = await session.call_tool("history", {"chat": key})
                assert blocked.structuredContent["error"] == "web_open_blocked"
                await owner.change(
                    Change(revision=1, grants={key: "read"}, confirmed=True, web_open_keys=[key])
                )
                history = (await session.call_tool("history", {"chat": key})).structuredContent
                if kind == "document":
                    assert history["messages"][-1]["media_type"] == "document"
                    result = await session.call_tool("read_file", {"chat": key, "message_id": 110})
                    assert result.structuredContent["text"] == "Макет готов в четверг"
                    assert not list(scratch.iterdir())
                else:
                    assert (
                        history["messages"][-1]["media_type"] == kind
                        and history["messages"][-1]["duration"] == 7
                    )
                    job = asyncio.create_task(session.call_tool("read_media", query))
                    if kind == "video":
                        review = await browser.new_page()
                        await review.goto(await asyncio.wait_for(tabs.get(), 40))
                        await expect(review.locator("#chat")).to_have_text("Проект")
                        await expect(review.locator("#identity")).to_contain_text("-42")
                        await expect(review.locator("#scope")).to_contain_text("№110")
                        await review.locator("#approve").click()
                        await expect(review.locator("#question")).to_contain_text("разрешена")
                        await review.close()
                    result = await job
                    assert not result.isError, result.structuredContent
                    assert tabs.empty()
                    assert "встреч" in result.structuredContent["transcript"].lower()
                    assert "frames" not in result.structuredContent
                    assert any(part.type == "image" for part in result.content) == (kind == "video")
                    assert len(result.content) > 1 if kind == "video" else len(result.content) == 1
                    await owner.change(Change(revision=2, grants={}))
                    page = await browser.new_page()
                    await page.goto(url)
                    await page.locator(".chat").first.click()
                    await expect(page.locator(".transcribe")).to_have_count(0)
                    await page.get_by_role("button", name="Показать переписку").click()
                    await page.locator(".transcribe").click()
                    await expect(page.locator(".mediaAnswer")).to_contain_text(
                        "встреч", timeout=22000
                    )
                    assert not rights.load().grants
                    assert not list(scratch.iterdir())
                    with pytest.raises(Denied):
                        await src.recording(owner.chats[key], 112)
        await browser.close()
        await accounts.close()
