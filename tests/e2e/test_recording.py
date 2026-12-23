import base64
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ElicitResult
from playwright.async_api import async_playwright, expect

from tests.e2e.test_panel import WEB_PAGE, website
from tg_scope.adapters import recognition
from tg_scope.adapters.accounts import Accounts
from tg_scope.adapters.web import URL, LiveRights, WebLink, WebSource
from tg_scope.application.owner import Change, Owner
from tg_scope.application.profiles import Profile
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Denied
from tg_scope.transport.local import listen


@pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Проверка в браузере")
@pytest.mark.parametrize("kind", ["voice", "video"])
async def test_media_browser_to_mcp(tmp_path, monkeypatch, kind):
    # Используем только вымышленные данные. Реальная модель подключается в отдельном локальном прогоне
    real = os.environ.get("TG_SCOPE_TEST_MEDIA")
    name = "voice.ogg" if kind == "voice" else "video.mp4"
    binary = (Path(real) / name).read_bytes() if real else b"synthetic recording"
    encoded = base64.b64encode(binary).decode()
    tag = "voice-duration" if kind == "voice" else "message-media-duration"
    markup = f'<div class="message-content"><div class="media-inner"><span class="{tag}">0:07</span></div></div>'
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
        a.download="test"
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
        src = WebSource(tab, link, rights, scratch)
        owner = Owner(src, rights, False, web=True)
        reader = Reading(src, rights)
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
            confirmations = []

            async def authorize(ctx, params):
                confirmations.append(params)
                return ElicitResult(action="accept", content={"share": True})

            async with (
                listen(sock, accounts.profiles, os.getuid()),
                stdio_client(params) as (a, b),
                ClientSession(a, b, elicitation_callback=authorize) as session,
                website(accounts) as url,
            ):
                await session.initialize()
                query = {"chat": key, "message_id": 110, "include_frames": kind == "video"}
                assert (await session.call_tool("read_media", query)).structuredContent == {
                    "error": "access_denied"
                }
                assert not confirmations
                await owner.change(Change(revision=0, grants={key: "read"}, confirmed=True))
                history = (await session.call_tool("history", {"chat": key})).structuredContent
                assert (
                    history["messages"][-1]["media_type"] == kind
                    and history["messages"][-1]["duration"] == 7
                )
                result = await session.call_tool("read_media", query)
                assert not result.isError, result.structuredContent
                assert len(confirmations) == (1 if kind == "video" else 0)
                if kind == "video":
                    assert "Проект" in confirmations[0].message
                assert "встреч" in result.structuredContent["transcript"].lower()
                assert "frames" not in result.structuredContent
                assert any(part.type == "image" for part in result.content) == (kind == "video")
                assert len(result.content) > 1 if kind == "video" else len(result.content) == 1
                await owner.change(Change(revision=1, grants={}))
                page = await browser.new_page()
                await page.goto(url)
                await page.locator(".chat").first.click()
                await page.locator(".transcribe").click()
                await expect(page.locator(".mediaAnswer")).to_contain_text("встреч", timeout=22000)
                assert not rights.load().grants
                assert not list(scratch.iterdir())
                with pytest.raises(Denied):
                    await src.recording(owner.chats[key], 112)
        await browser.close()
        await accounts.close()
