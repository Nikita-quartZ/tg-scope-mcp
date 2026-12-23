"""Доступ через интерфейс официального Telegram Web A в отдельном профиле Chrome."""

import asyncio
import os
import secrets
import shutil
import sys
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit
from uuid import NAMESPACE_OID, uuid5

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright
from pydantic import Field

from tg_scope.adapters.storage import private_directory, read_private, write_private
from tg_scope.application.owner import Owner
from tg_scope.application.profiles import Profile, Profiles
from tg_scope.application.reading import Reading, clean
from tg_scope.domain.models import Chat, Denied, Message, Model, Policy, Read, Search, Updates

URL = "https://web.telegram.org/a/"
DIALOGS = "#LeftColumn .chat-list:visible"
QR = "#auth-qr-form .qr-inner.shown .qr-container svg"
LOGIN = "#auth-qr-form:visible, #auth-phone-number-form:visible, #auth-password-form:visible, #auth-code-form:visible, .auth-form:visible"
BUBBLES = "#MiddleColumn .MessageList .Message[data-message-id]"


class WebError(Exception):
    pass


class WebLink(Model):
    key: str = Field(pattern="^[a-f0-9]{24}$")
    label: str = Field(min_length=1, max_length=38)


class LiveRights:
    """При каждом старте владелец видит диалоги и подтверждает доступ заново."""

    def __init__(self, link: WebLink) -> None:
        self.policy = Policy(account=int(link.key, 16))
        self.enabled = True

    def load(self) -> Policy:
        return self.policy if self.enabled else Policy(account=self.policy.account)

    def save(self, policy: Policy) -> None:
        if not self.enabled or self.policy.account != policy.account:
            raise Denied
        self.policy = policy


def safe_page(page: Page) -> bool:
    parsed = urlsplit(page.url)
    return (
        parsed.scheme == "https"
        and parsed.netloc == "web.telegram.org"
        and parsed.path == "/a/"
        and not parsed.query
    )


async def browser(engine: Playwright, folder: Path, visible: bool) -> BrowserContext:
    private_directory(folder)
    channel = (
        "chrome"
        if sys.platform == "darwin" or os.environ.get("BROWSER_CHANNEL") == "chrome"
        else None
    )
    context = await engine.chromium.launch_persistent_context(
        folder,
        channel=channel,
        headless=not visible,
        chromium_sandbox=True,
        accept_downloads=False,
        viewport={"width": 1180, "height": 850},
        args=["--disable-notifications", "--no-default-browser-check"],
    )
    try:
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto(URL, wait_until="domcontentloaded", timeout=30000)
        if not safe_page(page):
            raise WebError("origin")
        return context
    except BaseException:
        await context.close()
        raise


class WebSource:
    def __init__(self, page: Page, link: WebLink, rights: LiveRights) -> None:
        self.page = page
        self.link = link
        self.rights = rights
        self.interrupted = False
        self.lock = asyncio.Lock()
        page.on("close", lambda _: self.disable())

    def disable(self) -> None:
        self.rights.enabled = False

    def key(self, peer: int) -> str:
        return uuid5(NAMESPACE_OID, f"web-{self.link.key}-{peer}").hex

    async def ensure(self) -> None:
        if self.interrupted and self.rights.enabled and not self.page.is_closed():
            if self.page.url == "about:blank":
                await self.page.goto(URL, wait_until="domcontentloaded", timeout=8000)
            self.interrupted = False
        if (
            not self.rights.enabled
            or self.page.is_closed()
            or not safe_page(self.page)
            or await self.page.locator(LOGIN).first.is_visible()
        ):
            self.disable()
            raise Denied

    async def dialogs(self) -> list[Chat]:
        async with self.lock:
            await self.ensure()
            listing = self.page.locator(DIALOGS).first
            await listing.wait_for(state="visible", timeout=15000)
            found: dict[int, Chat] = {}
            positions: dict[int, float] = {}
            # Telegram использует виртуальный список. Читаем только подписи, не превью
            await listing.evaluate("(n)=>n.scrollTop=0")
            stable = 0
            try:
                for _ in range(70):
                    await asyncio.sleep(0.17)
                    snapshot = await listing.evaluate("""list=>{
                      const results=[];
                      for (const node of list.querySelectorAll('.Chat')) {
                        const marker=(node.dataset.testid||'').match(/^chat-item-(-?[0-9]+)$/);
                        const href=node.querySelector('a.ListItem-button')?.getAttribute('href')||'';
                        const route=href.match(/^#(-?[0-9]+)(?:$|_)/);
                        const id=marker?.[1]||route?.[1];
                        if (!id || (route && route[1]!==id) || node.classList.contains('community')) continue;
                        const title=node.querySelector('.info-row .fullName')?.innerText;
                        const time=node.querySelector('.LastMessageMeta .time')?.innerText||'';
                        const top=node.getBoundingClientRect().top-list.getBoundingClientRect().top+list.scrollTop;
                        if(title && node.getClientRects().length) results.push({id,title,time,top});
                      }
                      const end=list.scrollTop+list.clientHeight>=list.scrollHeight-3;
                      if (!end) list.scrollTop+=Math.max(1,Math.floor(list.clientHeight*0.8));
                      return {results,end};
                    }""")
                    before = len(found)
                    for item in snapshot["results"]:
                        ident = int(item["id"])
                        if ident in (0, 777000) or abs(ident) > 2**53 - 1:
                            continue
                        positions[ident] = item["top"]
                        found[ident] = Chat(
                            activity=clean(item["time"], 48),
                            key=self.key(ident),
                            peer_id=ident,
                            title=clean(item["title"], 100),
                            kind="group" if ident < 0 else "user",
                        )
                    stable = stable + 1 if snapshot["end"] and len(found) == before else 0
                    if stable >= 3:
                        break
            finally:
                await listing.evaluate("(n)=>n.scrollTop=0")
            await self.ensure()
            # Для виртуального списка порядок элементов DOM не совпадает с визуальным
            return [found[key] for key in sorted(found, key=lambda k: positions[k])]

    async def latest(self, chat: Chat) -> int:
        # Позицию последнего сообщения нельзя гарантировать по окну браузера
        raise Denied

    async def fetch(self, chat: Chat, request: Read) -> list[Message]:
        if (
            chat.key != self.key(chat.peer_id)
            or request.chat != chat.key
            or chat.peer_id in (0, 777000)
            or isinstance(request, Updates)
        ):
            raise Denied
        async with self.lock:
            await self.ensure()
            page = self.page
            # Новый документ исключает сообщения предыдущего чата во время анимации перехода
            self.interrupted = True
            await page.goto("about:blank", timeout=2500)
            await page.goto(f"{URL}#{chat.peer_id}", wait_until="domcontentloaded", timeout=12500)
            self.interrupted = False
            await self.ensure()
            proof = (
                f'#MiddleColumn .MiddleHeader .chat-info-wrapper [data-peer-id="{chat.peer_id}"]'
            )
            await page.locator(proof).first.wait_for(state="visible", timeout=6500)
            await page.locator(BUBBLES + ", #MiddleColumn .MessageList .empty").first.wait_for(
                state="attached", timeout=3500
            )
            await self.ensure()
            data = await page.evaluate(
                """({peer,selector,proof})=>{
              if(location.origin!=='https://web.telegram.org' || location.pathname!=='/a/' || location.search ||
                 location.hash!=='#'+peer || document.querySelectorAll(proof).length!==1 ||
                 !document.querySelector(proof).getClientRects().length)return null;
              const visible = [...document.querySelectorAll('#MiddleColumn .MessageList')].filter(n=>n.getClientRects().length);
              if(visible.length!==1)return null;
              const result=[];
              for (const node of document.querySelectorAll(selector)) {
                if (!visible[0].contains(node) || !node.getClientRects().length || node.classList.contains('is-protected')) continue;
                const id=Number(node.dataset.messageId);
                if(!Number.isSafeInteger(id)||id<=0||id>2147483647)continue;
                const body=node.querySelector('.text-content');
                const clone=body?.cloneNode(true);
                clone?.querySelectorAll('.MessageMeta,.message-meta,[data-testid="message-meta"],.Reactions,.spoiler,script,style').forEach(x=>x.remove());
                const mine=node.classList.contains('own');
                const sender=node.querySelector('.message-title-name')?.innerText||'';
                result.push({id,mine,sender,date:node.querySelector('.message-time')?.innerText||'',
                  text:clone?.textContent||'', attachment:Boolean(node.querySelector('.media-inner,.Document,.Audio'))});
              }
              return result;
            }""",
                {"peer": str(chat.peer_id), "selector": BUBBLES, "proof": proof},
            )
            await self.ensure()
            if data is None:
                raise Denied
            results = []
            for item in data:
                if (
                    isinstance(request, Search)
                    and request.query.casefold() not in item["text"].casefold()
                ):
                    continue
                if not item["sender"]:
                    item["sender"] = (
                        "Я" if item["mine"] else chat.title if chat.kind == "user" else "Без имени"
                    )
                results.append(Message(peer_id=chat.peer_id, **item))
            return results


class WebAccounts:
    """Все операции входа сериализуются в Accounts.auth под общей блокировкой"""

    def __init__(self, folder: Path, profiles: Profiles) -> None:
        self.root = folder / "web"
        self.profiles = profiles
        self.engine: Playwright | None = None
        self.contexts: dict[str, BrowserContext] = {}
        self.pending: tuple[WebLink, BrowserContext] | None = None
        self.failed: list[str] = []
        self.ready = folder / "qr.ready"

    async def driver(self) -> Playwright:
        if not self.engine:
            self.engine = await async_playwright().start()
        return self.engine

    async def begin(self, label: str) -> None:
        label = clean(label, 38).strip()
        if not label or any(
            p.label.casefold() == label.casefold() for p in self.profiles.items.values()
        ):
            raise WebError("label")
        if self.pending:
            raise WebError("pending")
        private_directory(self.root)
        link = WebLink(key=secrets.token_hex(12), label=label)
        folder = self.root / link.key
        folder.mkdir(mode=0o700)
        self.ready.unlink(missing_ok=True)
        try:
            active = await browser(await self.driver(), folder / "browser", True)
        except Exception:
            await asyncio.to_thread(shutil.rmtree, folder, True)
            raise WebError("browser") from None
        self.pending = (link, active)

    async def attach(self, link: WebLink) -> None:
        folder = self.root / link.key
        private_directory(folder)
        context = await browser(await self.driver(), folder / "browser", False)
        try:
            page = context.pages[0]
            await page.locator(DIALOGS).first.wait_for(state="visible", timeout=30000)
            if not safe_page(page) or await page.locator(LOGIN).first.is_visible():
                raise WebError("expired")
            rights = LiveRights(link)
            source = WebSource(page, link, rights)
            self.profiles.register(
                Profile(
                    link.key,
                    link.label,
                    "Telegram Web",
                    Owner(source, rights, False, web=True),
                    Reading(source, rights),
                )
            )
            self.contexts[link.key] = context
        except BaseException:
            await context.close()
            raise

    async def restore(self) -> None:
        if not self.root.is_dir():
            return
        private_directory(self.root)
        for path in sorted(self.root.glob("*/link.json")):
            try:
                link = WebLink.model_validate_json(read_private(path))
                if path.parent.name != link.key:
                    raise Denied
                await self.attach(link)
            except Exception:
                self.failed.append("Telegram Web")

    async def poll(self) -> str | None:
        if not self.pending:
            raise WebError("closed")
        link, context = self.pending
        if not context.pages or context.pages[0].is_closed():
            await self.cancel()
            raise WebError("closed")
        page = context.pages[0]
        if not safe_page(page):
            await self.cancel()
            raise WebError("origin")
        if not await page.locator(DIALOGS).first.is_visible():
            if await page.locator(QR).first.is_visible() and not self.ready.exists():
                self.ready.touch(mode=0o600)
            return None
        # После входа окно закрывается. Дальнейшее чтение идёт в том же профиле без видимого окна
        await self.cancel(keep=True)
        write_private(self.root / link.key / "link.json", link)
        try:
            await self.attach(link)
        except Exception:
            self.failed.append(link.label)
            raise WebError("reconnect") from None
        return link.key

    async def cancel(self, *, keep: bool = False) -> None:
        self.ready.unlink(missing_ok=True)
        if self.pending:
            link, context = self.pending
            self.pending = None
            with suppress(Exception):
                await context.close()
            if not keep:
                await asyncio.to_thread(shutil.rmtree, self.root / link.key, True)

    async def close(self) -> None:
        await self.cancel()
        for context in self.contexts.values():
            with suppress(Exception):
                await context.close()
        if self.engine:
            await self.engine.stop()
