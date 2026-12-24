"""Доступ через интерфейс официального Telegram Web A в отдельном профиле Chrome."""

import asyncio
import os
import secrets
import shutil
import sys
from contextlib import suppress
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit
from uuid import NAMESPACE_OID, uuid5

from playwright.async_api import BrowserContext, Download, Page, Playwright, async_playwright
from playwright.async_api import Error as BrowserError
from pydantic import Field

from tg_scope.adapters import recognition
from tg_scope.adapters import scratch as media_work
from tg_scope.adapters.storage import private_directory, read_private, write_private
from tg_scope.adapters.web_history import collect_window, missing_target
from tg_scope.adapters.web_identity import DIALOGS, Binding, identify, verify_binding
from tg_scope.application.owner import Owner
from tg_scope.application.ports import HistoryWindow
from tg_scope.application.privacy import sensitive
from tg_scope.application.profiles import Profile, Profiles
from tg_scope.application.reading import Reading, clean
from tg_scope.domain.models import (
    MAX_DOCUMENT,
    MAX_RECORDING,
    RECORDINGS,
    TEXT_SUFFIXES,
    Card,
    Chat,
    Conflict,
    Context,
    Denied,
    Grant,
    Message,
    Model,
    Policy,
    Read,
    Search,
    Updates,
)

URL = "https://web.telegram.org/a/"
QR = "#auth-qr-form .qr-inner.shown .qr-container svg"
LOGIN = "#auth-qr-form:visible, #auth-phone-number-form:visible, #auth-password-form:visible, #auth-code-form:visible, .auth-form:visible"
BUBBLES = "#MiddleColumn .MessageList .Message[data-message-id]"


class WebError(Exception):
    pass


class WebLink(Model):
    key: str = Field(pattern="^[a-f0-9]{24}$")
    label: str = Field(min_length=1, max_length=38)


class Selection(Model):
    # Старое разрешение переводим в список только ранее выбранных чатов
    allow_web_open: bool = Field(default=False, exclude=True)
    web_open_keys: list[Annotated[str, Field(pattern="^[a-f0-9]{32}$")]] = Field(
        default_factory=list, max_length=500
    )
    profile: str = Field(pattern="^[a-f0-9]{24}$")
    revision: int = Field(ge=0)
    keys: list[Annotated[str, Field(pattern="^[a-f0-9]{32}$")]] = Field(max_length=500)


class LiveRights:
    """Храним ключи выбора, восстанавливаем права только по каталогу того же веб-профиля."""

    def __init__(self, link: WebLink, folder: Path | None = None) -> None:
        self.path = folder / "selection.json" if folder is not None else None
        self.profile = link.key
        self.saved = self.read()
        self.pending = set(self.saved.keys)
        self.policy = Policy(
            account=int(link.key, 16),
            revision=self.saved.revision,
            web_open_keys=frozenset(
                self.saved.keys if self.saved.allow_web_open else self.saved.web_open_keys
            ),
        )
        self.enabled = True

    def read(self) -> Selection:
        if self.path is not None:
            try:
                data = Selection.model_validate_json(read_private(self.path))
            except FileNotFoundError:
                pass
            else:
                if (
                    data.profile != self.profile
                    or len(set(data.keys)) != len(data.keys)
                    or not set(data.web_open_keys) <= set(data.keys)
                    or len(set(data.web_open_keys)) != len(data.web_open_keys)
                    or (data.allow_web_open and data.web_open_keys)
                ):
                    raise Denied
                return data
        return Selection(profile=self.profile, revision=0, keys=[])

    def key(self, peer: int) -> str:
        return uuid5(NAMESPACE_OID, f"web-{self.profile}-{peer}").hex

    def restore(self, chats: list[Chat]) -> None:
        if not self.enabled:
            return
        if self.read() != self.saved:
            raise Conflict
        selected = self.pending.union(self.policy.grants)
        active = {
            c.key: Grant(chat=c, rights="read")
            for c in chats
            if c.key in selected and c.peer_id not in (0, 777000) and c.key == self.key(c.peer_id)
        }
        if active != self.policy.grants:
            self.policy = Policy(
                account=self.policy.account,
                web_open_keys=self.policy.web_open_keys,
                revision=self.policy.revision + 1,
                grants=active,
            )
            self.pending = selected.difference(active)

    def load(self) -> Policy:
        if self.enabled and self.path is not None and self.read() != self.saved:
            raise Denied
        return self.policy if self.enabled else Policy(account=self.policy.account)

    def save(self, policy: Policy) -> None:
        self.save_selection(policy, set())

    def save_selection(self, policy: Policy, pending: set[str]) -> None:
        if not policy.web_open_keys <= pending.union(policy.grants):
            raise Denied
        if not pending <= self.pending or len(pending) + len(policy.grants) > 500:
            raise Denied
        if not self.enabled or self.policy.account != policy.account:
            raise Denied
        if self.path is not None and self.read() != self.saved:
            raise Conflict
        if policy.revision != self.policy.revision + 1 or any(
            g.rights != "read"
            or g.start_after is not None
            or g.chat.peer_id in (0, 777000)
            or self.key(g.chat.peer_id) != k
            for k, g in policy.grants.items()
        ):
            raise Denied
        if self.path is not None:
            updated = Selection(
                profile=self.profile,
                revision=policy.revision,
                web_open_keys=sorted(policy.web_open_keys),
                keys=sorted(pending.union(policy.grants)),
            )
            write_private(self.path, updated)
            self.saved = updated
        self.pending = set(pending)
        self.policy = policy


def safe_page(page: Page) -> bool:
    parsed = urlsplit(page.url)
    return (
        parsed.scheme == "https"
        and parsed.netloc == "web.telegram.org"
        and parsed.path == "/a/"
        and not parsed.query
    )


async def browser(
    engine: Playwright, folder: Path, visible: bool, downloads: Path | None = None
) -> BrowserContext:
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
        accept_downloads=not visible and downloads is not None,
        downloads_path=downloads,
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


async def remove_download(download: Download) -> None:
    with suppress(Exception):
        await download.cancel()
    with suppress(Exception):
        await download.delete()


def check_download_size(directory: Path, maximum: int = MAX_RECORDING) -> None:
    for entry in directory.iterdir():
        with suppress(FileNotFoundError):
            if entry.stat().st_size > maximum:
                raise ValueError("media_too_large")


def validate_file(path: Path, directory: Path | None, maximum: int = MAX_RECORDING) -> Path:
    if directory is not None and path.resolve().parent != directory.resolve():
        raise Denied
    if not 0 < path.stat().st_size <= maximum:
        raise ValueError("media_too_large")
    return path


async def checked_path(
    download: Download, directory: Path | None, maximum: int = MAX_RECORDING
) -> Path:
    # Chrome пишет под случайным именем. Проверяем весь временный каталог этого профиля
    task = asyncio.create_task(download.path())
    try:
        while not task.done():
            if directory is not None:
                await asyncio.to_thread(check_download_size, directory, maximum)
            await asyncio.wait([task], timeout=0.08)
        return await asyncio.to_thread(validate_file, task.result(), directory, maximum)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class WebSource:
    decoder = recognition

    def __init__(
        self,
        page: Page,
        link: WebLink,
        rights: LiveRights,
        downloads: Path | None = None,
        *,
        binding: Binding | None = None,
    ) -> None:
        if rights.path is not None:
            if binding is None or binding.profile != link.key:
                raise Denied
            verify_binding(rights.path.parent, binding)
        self.cards: dict[str, Card] = {}
        self.page = page
        self.link = link
        self.rights = rights
        self.binding = binding
        self.interrupted = False
        self.reset_needed = False
        self.lock = asyncio.Lock()
        self.downloads = downloads
        self.pending_file: asyncio.Future[Download] | None = None
        page.on("close", lambda _: self.disable())
        page.on("download", self.on_download)

    async def on_download(self, item: Download) -> None:
        waiting = self.pending_file
        if waiting is None or waiting.done():
            # Запоздавшая или незапрошенная загрузка
            await remove_download(item)
        else:
            waiting.set_result(item)

    def disable(self) -> None:
        self.rights.enabled = False

    def key(self, peer: int) -> str:
        return self.rights.key(peer)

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

    async def verify_owner(self) -> None:
        if self.binding is None:
            return
        try:
            await self.ensure()
            if await identify(self.page, self.link.key) != self.binding or self.rights.path is None:
                raise Denied
            verify_binding(self.rights.path.parent, self.binding)
            await self.ensure()
        except (BrowserError, TimeoutError, asyncio.CancelledError):
            # Потерянное событие интерфейса или отмена не доказывают смену владельца
            self.reset_needed = True
            raise
        except (Denied, OSError, ValueError):
            self.disable()
            raise

    async def start_verified(self) -> None:
        await self.ensure()
        if self.reset_needed:
            await self.open_document(URL)
        await self.verify_owner()

    async def check_identity(self) -> None:
        async with self.lock:
            try:
                await self.start_verified()
            except (BrowserError, TimeoutError):
                self.reset_needed = True
                await self.start_verified()

    async def open_document(self, url: str) -> None:
        # Меняем документ целиком. Смена одного фрагмента URL не всегда открывает чат
        self.interrupted = True
        await self.page.goto("about:blank", timeout=2500)
        await self.page.goto(url, wait_until="domcontentloaded", timeout=12500)
        self.interrupted = False
        await self.ensure()
        self.reset_needed = False

    async def dialogs(self) -> list[Chat]:
        async with self.lock:
            try:
                return await self._dialogs()
            except (BrowserError, TimeoutError):
                self.reset_needed = True
                return await self._dialogs()

    async def _dialogs(self) -> list[Chat]:
        await self.ensure()
        if self.binding is not None and (self.reset_needed or self.cards or self.page.url != URL):
            # После прокрутки Telegram может оставить в DOM только конец списка даже при scrollTop=0
            await self.open_document(URL)
        await self.verify_owner()
        listing = self.page.locator(DIALOGS).first
        await listing.wait_for(state="visible", timeout=15000)
        found: dict[int, Chat] = {}
        positions: dict[int, float] = {}
        cards: dict[str, Card] = {}
        # Telegram использует виртуальный список. Читаем подписи и превью для панели
        await listing.evaluate("(n)=>n.scrollTop=0")
        stable = 0
        try:
            for _ in range(70):
                await asyncio.sleep(0.17)
                snapshot = await listing.evaluate("""list=>{
                  const results=[];
                  const canvas=document.createElement('canvas');
                  canvas.width=canvas.height=92;
                  const paint=canvas.getContext('2d');
                  const avatar=node=>{
                    const img=node.querySelector('.Avatar img.avatar-photo,.Avatar img:not(.emoji),img.avatar-photo,.Avatar canvas');
                    if (!img || img.tagName==='IMG' && (!img.complete || !img.naturalWidth)) return '';
                    try {
                      paint.clearRect(0,0,92,92);
                      paint.drawImage(img,0,0,92,92);
                      const encoded=canvas.toDataURL('image/webp',.82);
                      return encoded.startsWith('data:image/webp;base64,') && encoded.length<24576 ? encoded:'';
                    } catch {return ''}
                  };
                  for (const node of list.querySelectorAll('.Chat')) {
                    const marker=(node.dataset.testid||'').match(/^chat-item-(-?[0-9]+)$/);
                    const href=node.querySelector('a.ListItem-button')?.getAttribute('href')||'';
                    const route=href.match(/^#(-?[0-9]+)(?:$|_)/);
                    const id=marker?.[1]||route?.[1];
                    if (!id || (route && route[1]!==id) || node.classList.contains('community')) continue;
                    const title=node.querySelector('.info-row .fullName')?.innerText;
                    const time=node.querySelector('.LastMessageMeta .time')?.innerText||'';
                    const top=node.getBoundingClientRect().top-list.getBoundingClientRect().top+list.scrollTop;
                    if(!title || !node.getClientRects().length || id==='777000')continue;
                    const brief=node.querySelector('.last-message,.LastMessage,.subtitle .message,.info .subtitle-text');
                    const cloned=brief?.cloneNode(true);
                    cloned?.querySelectorAll('.draft,.spoiler,.sender-name .emoji').forEach(n=>n.remove());
                    cloned?.querySelectorAll('img.emoji').forEach(n=>n.replaceWith(n.alt||''));
                    const preview=brief?.querySelector('.draft')?'Черновик':(cloned?.textContent?.slice(0,160)||'');
                    const unread=node.querySelector('.chat-badge-transition,.ChatBadge,.Badge,.unread-count,.UnreadBadge')?.innerText?.trim()||'';
                    results.push({id,title,time,top,avatar:avatar(node),preview,unread,
                      pinned:!!node.querySelector('.icon-pin,.icon-pinned')});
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
                    key = self.key(ident)
                    avatar = item["avatar"] or (cards[key].avatar if key in cards else "")
                    unread = item["unread"][:8]
                    cards[key] = Card(
                        avatar=avatar,
                        preview=" ".join(clean(item["preview"], 160).split()),
                        unread=int(unread) if unread.isdecimal() else 0,
                        pinned=item["pinned"],
                    )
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
        result = [found[key] for key in sorted(found, key=lambda k: positions[k])]
        await self.verify_owner()
        self.rights.restore(result)
        self.cards = cards
        return result

    async def latest(self, chat: Chat) -> int:
        # Позицию последнего сообщения нельзя гарантировать по окну браузера
        raise Denied

    async def fetch(self, chat: Chat, request: Read) -> list[Message]:
        policy = self.rights.load()
        async with self.lock:
            if self.rights.load() != policy:
                raise Denied
            try:
                rows = await self._messages(chat, request)
                if not missing_target({row.id for row in rows}, request):
                    return rows
                self.reset_needed = True
            except (BrowserError, TimeoutError):
                if self.binding is None:
                    raise
                self.reset_needed = True
            # Одна общая повторная попытка для сбоя браузера или незагруженной цели.
            # Новый документ проходит полную проверку. Результаты двух чтений не смешиваем
            if not self.rights.enabled or self.rights.load() != policy:
                raise Denied
            return await self._messages(chat, request)

    async def recording(self, chat: Chat, message_id: int) -> tuple[Message, bytes]:
        return await self._download(chat, message_id, recording=True)

    async def document(self, chat: Chat, message_id: int) -> tuple[Message, bytes]:
        return await self._download(chat, message_id, recording=False)

    async def _download(
        self, chat: Chat, message_id: int, *, recording: bool
    ) -> tuple[Message, bytes]:
        policy = self.rights.load()
        async with self.lock:
            if self.rights.load() != policy:
                raise Denied
            rows = await self._messages(
                chat, Context(chat=chat.key, message_id=message_id, radius=1)
            )
            matches = [row for row in rows if row.id == message_id and row.peer_id == chat.peer_id]
            if len(matches) != 1 or matches[0].truncated:
                raise Denied
            msg = matches[0]
            if recording:
                if msg.media_type not in RECORDINGS:
                    raise Denied
            elif msg.media_type != "document" or not msg.media_label.casefold().endswith(
                TEXT_SUFFIXES
            ):
                raise Denied
            if sensitive(msg.text) or sensitive(msg.media_label):
                return msg, b""
            page = self.page
            row = page.locator(
                f'#MiddleColumn .MessageList:visible .Message[data-message-id="{message_id}"]:visible'
            )
            menu = page.locator(".MenuItem:visible:has(.icon-download)")

            async def verify() -> None:
                await self.ensure()
                proof = page.locator(
                    f'#MiddleColumn .MiddleHeader .chat-info-wrapper [data-peer-id="{chat.peer_id}"]:visible'
                )
                if (
                    self.rights.load() != policy
                    or page.url != f"{URL}#{chat.peer_id}"
                    or await proof.count() != 1
                    or await row.count() != 1
                    or await page.locator("#MiddleColumn .MessageList:visible").count() != 1
                    or await row.evaluate(
                        "node=>!!node.closest('.is-protected,.is-ephemeral,.media-spoiler,.protector') || !!node.querySelector('.spoiler,.protector,.media-spoiler,.ephemeral-header,.Album,.message-album,.one-time-media')"
                    )
                ):
                    raise Denied

            await verify()
            if await menu.count():
                raise Denied
            target = row.locator(".message-content").first
            if not await target.count():
                target = row
            future = asyncio.get_running_loop().create_future()
            try:
                await target.click(button="right", timeout=2400)
                await menu.wait_for(state="visible", timeout=2200)
                await verify()
                self.pending_file = future
                await menu.click(timeout=2200)
                download = await asyncio.wait_for(future, 12)
                if not download.url.startswith(
                    ("blob:https://web.telegram.org/", "https://web.telegram.org/a/")
                ):
                    raise Denied
                if not recording and download.suggested_filename != msg.media_label:
                    raise Denied
                path = await checked_path(
                    download, self.downloads, MAX_RECORDING if recording else MAX_DOCUMENT
                )
                await verify()
                body = await asyncio.to_thread(path.read_bytes)
                await verify()
                await self.verify_owner()
                return msg, body
            except Denied:
                raise
            except Exception:
                raise ValueError("media_unavailable") from None
            finally:
                self.pending_file = None
                if future.done() and not future.cancelled():
                    await remove_download(future.result())
                with suppress(Exception):
                    if await menu.count():
                        await page.keyboard.press("Escape")

    async def _messages(self, chat: Chat, request: Read) -> list[Message]:
        if (
            chat.key != self.key(chat.peer_id)
            or request.chat != chat.key
            or chat.peer_id in (0, 777000)
            or isinstance(request, Updates)
        ):
            raise Denied
        await self.start_verified()
        page = self.page
        url = f"{URL}#{chat.peer_id}"
        # При повторном чтении в проверенном профиле сохраняем живой список.
        # После перезагрузки Telegram может склеить последние строки со старым окном
        if self.binding is None or page.url != url:
            await self.open_document(url)
        proof = f'#MiddleColumn .MiddleHeader .chat-info-wrapper [data-peer-id="{chat.peer_id}"]'
        await page.locator(proof).first.wait_for(state="visible", timeout=6500)
        await page.locator(BUBBLES + ", #MiddleColumn .MessageList .empty").first.wait_for(
            state="attached", timeout=3500
        )
        # Telegram сначала рисует одно сообщение из кеша, затем добавляет остальную ленту
        previous: list[str] | None = None
        stable = 0
        for step in range(13):
            await asyncio.sleep(0.2)
            ids = await page.locator(BUBBLES).evaluate_all(
                "nodes=>nodes.map(n=>n.dataset.messageId)"
            )
            stable = stable + 1 if ids == previous else 0
            if stable >= 2 and (len(ids) >= 12 or step >= 5):
                break
            previous = ids
        await self.ensure()
        data = await collect_window(page, chat, request, proof, BUBBLES)
        await self.ensure()
        await self.verify_owner()
        # В Telegram Web часто есть только фрагмент текста. Не переходим по ссылке
        # из цитаты и не загружаем другие диалоги. Учитываем весь текущий список до поиска
        for item in data:
            if not item["sender"]:
                item["sender"] = (
                    "Я" if item["mine"] else chat.title if chat.kind == "user" else "Без имени"
                )
        results = HistoryWindow()
        results.gap = getattr(data, "gap", False)
        results.oldest = min((m["id"] for m in data), default=None)
        for item in data:
            author = item.pop("author")
            hint = " ".join(item.pop("hint").split())
            if (
                isinstance(request, Search)
                and request.query.casefold() not in item["text"].casefold()
            ):
                continue
            if (
                item["has_reply"]
                and not item["reply_to"]
                and author
                and len(hint) >= 4
                and not sensitive(hint)
            ):
                candidates = []
                for other in data:
                    if (
                        other["id"] >= item["id"]
                        or author != other["sender"]
                        or author == "Без имени"
                    ):
                        continue
                    text = " ".join(other["text"].split())
                    if text == hint or (item["quote"] and len(hint) >= 8 and hint in text):
                        candidates.append(other)
                if len(candidates) == 1 and not sensitive(candidates[0]["text"]):
                    item["reply_to"] = candidates[0]["id"]
                    item["reply_match"] = "preview"
            if item["reply_to"] is None:
                item["quote"] = ""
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

    async def attach(self, link: WebLink, expected: Binding | None = None) -> None:
        folder = self.root / link.key
        private_directory(folder)
        scratch = media_work.downloads()
        downloads = Path(scratch.name)
        try:
            context = await browser(await self.driver(), folder / "browser", False, downloads)
        except BaseException:
            scratch.cleanup()
            raise
        context.on("close", lambda _: scratch.cleanup())
        try:
            page = context.pages[0]
            await page.locator(DIALOGS).first.wait_for(state="visible", timeout=30000)
            if not safe_page(page) or await page.locator(LOGIN).first.is_visible():
                raise WebError("expired")
            try:
                current = await identify(page, link.key)
            except (BrowserError, TimeoutError):
                if not safe_page(page) or await page.locator(LOGIN).first.is_visible():
                    raise Denied from None
                await page.reload(wait_until="domcontentloaded", timeout=12000)
                if not safe_page(page):
                    raise Denied from None
                current = await identify(page, link.key)
            if expected is not None and current != expected:
                raise Denied
            verify_binding(folder, current, enroll=expected is not None)
            rights = LiveRights(link, folder)
            source = WebSource(page, link, rights, downloads, binding=current)
            owner = Owner(source, rights, False, web=True)
            if rights.pending:
                await owner.view()
            self.profiles.register(
                Profile(
                    link.key,
                    link.label,
                    "Telegram Web",
                    owner,
                    Reading(source, rights, web=True),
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
        try:
            expected = await identify(page, link.key)
        except Exception:
            await self.cancel()
            raise WebError("identity") from None
        await self.cancel(keep=True)
        write_private(self.root / link.key / "link.json", link)
        try:
            await self.attach(link, expected)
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
