"""Постраничное чтение виртуального списка только в подтверждённом чате."""

import asyncio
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


def need_older(rows: dict[int, dict[str, Any]], request: Read) -> bool:
    if not rows or min(rows) == 1:
        return False
    if isinstance(request, History):
        return (
            sum(request.before_id is None or key < request.before_id for key in rows)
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
    original = page.viewport_size
    resized = False
    try:
        for _ in range(18):
            snapshot = await page.evaluate(EXTRACT, args)
            if snapshot is None:
                raise Denied
            previous = min(gathered, default=2**31)
            for item in snapshot["rows"]:
                item["date"] = sent_at(
                    item.pop("stamp"), item["day"], item["date"], snapshot["zone"]
                )
                gathered[item["id"]] = item
            if not need_older(gathered, request):
                break
            trigger = snapshot["trigger"]
            if not snapshot["scrollable"] and not trigger:
                break
            stalled = stalled + 1 if min(gathered) >= previous else 0
            if stalled >= (8 if trigger else 4) or monotonic() >= deadline or len(gathered) >= 500:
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
