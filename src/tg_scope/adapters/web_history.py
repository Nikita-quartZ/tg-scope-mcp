"""Постраничное чтение виртуального списка только в подтверждённом чате."""

import asyncio
from collections.abc import Collection
from pathlib import Path
from time import monotonic
from typing import Any

from playwright.async_api import Page

from tg_scope.adapters.web_dates import sent_at
from tg_scope.application.privacy import sensitive
from tg_scope.domain.models import Chat, Context, Denied, History, Read, Search

EXTRACT = "(" + Path(__file__).with_name("web_messages.js").read_text(encoding="utf-8") + ")"
SCROLL = """({peer,proof,reset})=>{
    const lists = [...document.querySelectorAll('#MiddleColumn .MessageList')].filter(n=>n.getClientRects().length)
    const peers=document.querySelectorAll(proof)
    if(location.href!=='https://web.telegram.org/a/#'+peer || peers.length!==1 || !peers[0].getClientRects().length || lists.length!==1)return false
    lists[0].scrollTop=reset ? Math.min(lists[0].scrollHeight, 1400) : 0
    return true
}"""


POSITION = """({peer, proof, anchor, jump})=>{
    const lists = [...document.querySelectorAll('#MiddleColumn .MessageList')].filter(n=>n.getClientRects().length)
    const peers = document.querySelectorAll(proof)
    if(location.href!=='https://web.telegram.org/a/#'+peer || peers.length!==1 || !peers[0].getClientRects().length || lists.length!==1)return null
    const list=lists[0]
    const ids=[...list.querySelectorAll('.Message[data-message-id]')].map(n=>Number(n.dataset.messageId)).filter(Number.isSafeInteger)
    const newest = Math.max(0, ...ids)
    if(anchor && newest>=anchor)return 'ready'
    const gap=list.scrollHeight-list.clientHeight-list.scrollTop
    const controls=[...document.querySelectorAll('#MiddleColumn button.Button:has(> i.icon-arrow-down)')].filter(
        n=>!n.closest('.MessageList,.Composer,.MiddleHeader,form,a') &&
        n.getAttribute('aria-label')===n.title && ['Go to bottom','Вниз','Перейти вниз','К последним сообщениям'].includes(n.title) &&
        n.getClientRects().length && !n.disabled && getComputedStyle(n).pointerEvents!=='none'
    )
    if(controls.length>1)return null
    if(controls.length===1){
        if(jump)return 'jump'
        return 'moved'
    }
    if(gap<=2)return String(newest)
    list.scrollTop=list.scrollHeight
    return 'moved'
}"""


async def position_window(page: Page, request: Read, args: dict[str, str]) -> None:
    # Вкладка Telegram восстанавливает место прокрутки даже после полной навигации.
    # На продолжении можно остаться в окне, которое уже доходит до нужного номера
    anchor = (
        request.message_id if isinstance(request, Context) else getattr(request, "before_id", None)
    )
    previous = None
    stable = 0
    for step in range(36):
        state = await page.evaluate(
            POSITION, {**args, "anchor": anchor, "jump": step in (0, 10, 22)}
        )
        if state is None:
            raise Denied
        if state == "jump":
            await page.locator(
                "#MiddleColumn button.Button:visible:has(> i.icon-arrow-down)"
                ":not(.MessageList *,.Composer *,.MiddleHeader *,form *,a *)"
                ":is([aria-label='Go to bottom'],[aria-label='Вниз'],[aria-label='Перейти вниз'],[aria-label='К последним сообщениям'])"
            ).click(timeout=1800)
            state = "moved"
        if state == "ready" or (step == 0 and state != "moved"):
            return
        stable = stable + 1 if state != "moved" and state == previous else 0
        if stable >= 3:
            return
        previous = state
        await asyncio.sleep(0.25)
    raise TimeoutError("history_position")


def missing_target(ids: Collection[int], request: Read) -> bool:
    if isinstance(request, Context):
        return request.message_id not in ids
    if isinstance(request, History) and request.before_id != 1:
        if request.before_id and (not ids or min(ids) >= request.before_id):
            return True
        if request.bulk and 1 not in ids:
            # Telegram может надолго оставить на экране только стартовые 20 строк
            return sum(request.before_id is None or i < request.before_id for i in ids) <= 25
    return False


def missing_parent(rows: dict[int, dict[str, Any]], request: Read) -> int | None:
    if not isinstance(request, Context) or request.mode != "thread":
        return None
    row = rows.get(request.message_id)
    for _ in range(request.radius):
        if not row or not (parent := row["reply_to"]):
            return None
        row = rows.get(parent)
        if row is None:
            return int(parent)
    return None


def need_older(rows: dict[int, dict[str, Any]], request: Read) -> bool:
    if not rows or min(rows) == 1:
        return False
    if isinstance(request, History):
        return (
            request.before_id != 1
            and sum(request.before_id is None or key < request.before_id for key in rows)
            < request.limit
        )
    if isinstance(request, Context):
        return (
            request.message_id <= max(rows)
            and sum(key < request.message_id for key in rows) < request.radius
        )
    if isinstance(request, Search):
        query = request.query.casefold()
        return (
            sum(
                (request.before_id is None or ident < request.before_id)
                and query in item["text"].casefold()
                and not sensitive(item["text"])
                for ident, item in rows.items()
            )
            < request.limit
        )
    return False


class WindowRows(list[dict[str, Any]]):
    gap = False


async def collect_window(
    page: Page, chat: Chat, request: Read, proof: str, selector: str
) -> list[dict[str, Any]]:
    args = {"peer": str(chat.peer_id), "selector": selector, "proof": proof}
    await position_window(page, request, args)
    gathered: dict[int, dict[str, Any]] = {}
    gap = False
    bulk = isinstance(request, History) and request.bulk
    deadline = monotonic() + (18 if bulk else 8)
    stalled = 0
    waiting_since: float | None = None
    target_seen: float | None = None
    original = page.viewport_size
    resized = False
    try:
        for _ in range(50 if bulk else 18):
            snapshot = await page.evaluate(EXTRACT, args)
            if snapshot is None:
                raise Denied
            visible = {item["id"] for item in snapshot["rows"]}
            if visible and gathered and visible.isdisjoint(gathered):
                # Смена виртуального окна без перекрытия не даёт безопасного курсора за разрывом
                if len(gathered) > 1:
                    gap = True
                    break
                gathered.clear()
            previous = len(gathered)
            for item in snapshot["rows"]:
                item["date"] = sent_at(
                    item.pop("stamp"), item["day"], item["date"], snapshot["zone"]
                )
                gathered[item["id"]] = item
            now = monotonic()
            if now >= deadline or len(gathered) >= (2000 if bulk else 500):
                break
            trigger = snapshot["trigger"]
            parent = missing_parent(gathered, request)
            older = need_older(gathered, request) or (parent is not None and parent < min(gathered))
            missing = missing_target(gathered.keys(), request)
            if isinstance(request, Context) and request.mode == "thread" and not missing:
                # Блоки цитат появляются позже самих строк, иногда без изменения их номеров
                if target_seen is None:
                    target_seen = now
            if not older or not (snapshot["scrollable"] or trigger):
                # Стабильный кеш не означает, что Telegram уже показал нужную страницу.
                # В том числе ждём, если номер пропущен внутри окна или новее его конца
                settling = target_seen is not None and now - target_seen < 1.75
                partial = (
                    isinstance(request, History)
                    and (bulk or request.before_id is not None)
                    and older
                )
                # При смене диалога Telegram иногда несколько секунд показывает
                # лишь последнюю строку без маркера загрузки и без прокрутки
                initial = len(gathered) <= 1 and (
                    missing or (isinstance(request, History) and older)
                )
                if not (missing or parent is not None or settling or partial or initial):
                    break
                if waiting_since is None or len(gathered) > previous:
                    waiting_since = now
                if now - waiting_since >= (6 if initial else 2):
                    break
                await asyncio.sleep(0.5 if initial else 0.25)
                continue
            # Если прокрутка стала доступна с задержкой, даём ей полный набор попыток
            stalled = stalled + 1 if waiting_since is None and len(gathered) == previous else 0
            waiting_since = None
            # Сеть может ответить уже после второго срабатывания верхнего маркера
            stall_limit = (8 if trigger else 4) + (6 if bulk else 4 if missing else 0)
            if stalled >= stall_limit:
                break
            if trigger and stalled in (2, 5):
                # В коротком окне верхний маркер может всё время оставаться в области
                # предзагрузки. Возвращаем его в поле зрения после завершения анимации
                if original:
                    resized = True
                    await page.set_viewport_size(
                        {
                            "width": original["width"],
                            "height": min(original["height"], 480 if stalled == 2 else 360),
                        }
                    )
                if not await page.evaluate(SCROLL, {**args, "reset": True}):
                    raise Denied
                await asyncio.sleep(0.55)
            if not await page.evaluate(SCROLL, args):
                raise Denied
            await asyncio.sleep(0.4)
    finally:
        if resized and original and not page.is_closed():
            await page.set_viewport_size(original)
    result = WindowRows(gathered.values())
    result.gap = gap
    return result
