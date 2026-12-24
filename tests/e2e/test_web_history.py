import os

import pytest
from playwright.async_api import async_playwright

from tests.e2e.test_panel import WEB_PAGE
from tg_scope.adapters.web import URL, LiveRights, WebLink, WebSource
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Chat, Denied, Grant, History, Policy

pytestmark = pytest.mark.skipif(not os.getenv("BROWSER_TESTS"), reason="Проверка в браузере")
WINDOW = (
    WEB_PAGE
    + """
<script>
const list=document.querySelector(".MessageList")
list.style="height:130px;overflow-y:auto"
const attachments={
    60:'<div class="File"><span class="file-title">Brief.pdf</span></div>',
    59:'<span class="text-content">Привет<img class="custom-emoji sticker-media" alt="🙂"></span>',
    58:'<img class="sticker-media" alt="🎉">',
    57:'<div class="File"><span class="file-title">password=unsafe.txt</span></div>',
    56:'<span class="embedded"><span class="EmbeddedMessage"><img class="sticker-media"></span></span>',
    55:'<div class="Poll"></div>'
}
function render(start,end){
    const rows=[]
    for(let id=start;id<=end;id++) {
        rows.push('<div class="Message" data-message-id="'+id+'" style="height:48px">'+
          (attachments[id]||'<div class="text-content">Тест '+id+'</div>')+
          '<span class="MessageMeta"><span class="message-time">edited 08:22</span></span></div>')
    }
    list.innerHTML=rows.join("")
    list.querySelectorAll('.message-time').forEach(n=>n.addEventListener('mouseenter',()=>{
      n.title='Dec 23, 2026, 18:57:06\\nEdited: Dec 24, 2026, 08:22:21'
    }))
    list.scrollTop=list.scrollHeight
}
render(41,60)
let loaded=false
list.addEventListener("scroll",()=>{
    if(list.scrollTop!==0||loaded)return
    loaded=true
    setTimeout(()=>{render(1,44)},80)
})
</script>
"""
)


@pytest.mark.parametrize("mode", ["pages", "wrong_peer", "partial", "retry"])
async def test_web_history_scroll_and_attachment_metadata(mode):
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        tab = await browser.new_page(timezone_id="Europe/Moscow")
        html = WINDOW
        if mode == "retry":
            html = html.replace(
                "let loaded=false",
                """list.insertAdjacentHTML('afterbegin','<div class="backwards-trigger"></div>')
let loaded=false""",
            ).replace(
                "if(list.scrollTop!==0||loaded)return",
                "if(innerHeight>480||list.scrollTop!==0||loaded)return",
            )
        if mode == "wrong_peer":
            html = html.replace(
                "render(1,44)",
                'document.querySelector(".MiddleHeader [data-peer-id]").dataset.peerId="42"',
            )
        if mode == "partial":
            html = html.replace("let loaded=false", "let loaded=true")
        await tab.route(
            "**/*", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body=html)
        )
        await tab.goto(URL)
        link = WebLink(key="c" * 24, label="Пример")
        rights = LiveRights(link)
        source = WebSource(tab, link, rights)
        key = source.key(-42)
        chat = Chat(key=key, title="Проект", kind="group", peer_id=-42)
        rights.save(
            Policy(
                account=rights.policy.account,
                revision=1,
                grants={key: Grant(chat=chat, rights="read")},
            )
        )
        reader = Reading(source, rights)
        request = History(chat=key, limit=25)
        if mode == "wrong_peer":
            with pytest.raises(Denied):
                await reader.run(request)
        elif mode == "retry":
            viewport = tab.viewport_size
            page = await reader.run(request)
            assert len(page["messages"]) == 25 and page["next_before_id"] == 36
            assert tab.viewport_size == viewport
        elif mode == "partial":
            part = await reader.run(request)
            assert len(part["messages"]) == 20 and part["next_before_id"] == 41
            assert part["history_status"] == "window_limit"
            empty = await reader.run(History(chat=key, before_id=41))
            assert empty["messages"] == [] and empty["next_before_id"] is None
            assert empty["history_status"] == "window_limit"
        else:
            ids = []
            for expected in (36, 11, None):
                page = await reader.run(request)
                assert page["next_before_id"] == expected
                assert page["history_status"] == ("more" if expected else "start")
                ids.extend(m["id"] for m in page["messages"])
                if expected == 36:
                    pdf, emoji, sticker, hidden, unknown, poll = page["messages"][:6]
                    assert pdf["date"] == "2026-12-23T18:57:06+03:00" and pdf["edited"]
                    assert (
                        pdf["attachment"]
                        and pdf["media_type"] == "document"
                        and pdf["media_label"] == "Brief.pdf"
                    )
                    assert not emoji["attachment"] and emoji["text"] == "Привет🙂"
                    assert sticker["media_type"] == "sticker" and sticker["media_label"] == "🎉"
                    assert "unsafe" not in str(hidden)
                    assert not unknown["attachment"] and unknown["content_status"] == "unavailable"
                    assert poll["media_type"] == "poll"
                request = History(chat=key, limit=25, before_id=expected)
            assert ids == list(range(60, 0, -1))
        await browser.close()
