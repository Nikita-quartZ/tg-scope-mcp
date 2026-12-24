"""Постраничное чтение виртуального списка только в подтверждённом чате."""

import asyncio
from collections.abc import Collection
from pathlib import Path
from time import monotonic
from typing import Any

from playwright.async_api import Page

from tg_scope.adapters.web_dates import sent_at
from tg_scope.domain.models import Chat, Context, Denied, History, Read, Search

EXTRACT = "(" + Path(__file__).with_name("web_messages.js").read_text(encoding="utf-8") + ")"
SCROLL = """({peer,proof,reset})=>{
    const lists = [...document.querySelectorAll('#MiddleColumn .MessageList')].filter(n=>n.getClientRects().length)
    const peers=document.querySelectorAll(proof)
    if(location.href!=='https://web.telegram.org/a/#'+peer || peers.length!==1 || !peers[0].getClientRects().length || lists.length!==1)return false
    lists[0].scrollTop=reset ? Math.min(lists[0].scrollHeight, 1400) : 0
    return true
}"""


def missing_target(ids: Collection[int], request: Read) -> bool:
    if isinstance(request, Context):
        return request.message_id not in ids
    if isinstance(request, History) and request.before_id is not None and request.before_id > 1:
        return not ids or min(ids) >= request.before_id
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
    if isinstance(request, Search) and request.before_id:
        return min(rows) >= request.before_id
    return False


async def collect_window(
    page: Page, chat: Chat, request: Read, proof: str, selector: str
) -> list[dict[str, Any]]:
    args = {"peer": str(chat.peer_id), "selector": selector, "proof": proof}
    gathered: dict[int, dict[str, Any]] = {}
    deadline = monotonic() + 8
    stalled = 0
    waiting_since: float | None = None
    target_seen: float | None = None
    original = page.viewport_size
    resized = False
    try:
        for _ in range(18):
            snapshot = await page.evaluate(EXTRACT, args)
            if snapshot is None:
                raise Denied
            previous = len(gathered)
            for item in snapshot["rows"]:
                item["date"] = sent_at(
                    item.pop("stamp"), item["day"], item["date"], snapshot["zone"]
                )
                gathered[item["id"]] = item
            now = monotonic()
            if now >= deadline or len(gathered) >= 500:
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
                settling = target_seen is not None and now - target_seen < 1
                partial = isinstance(request, History) and request.before_id is not None and older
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
            stall_limit = (8 if trigger else 4) + (4 if missing else 0)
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
    return list(gathered.values())
