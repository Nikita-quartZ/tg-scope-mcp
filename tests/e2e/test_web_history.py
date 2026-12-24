import os

import pytest
from playwright.async_api import async_playwright

from tests.e2e.test_panel import WEB_PAGE
from tg_scope.adapters.web import URL, LiveRights, WebLink, WebSource
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Chat, Context, Denied, Grant, History, Policy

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


def web_reader(tab):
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
    return reader, key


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
        reader, key = web_reader(tab)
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


DELAYED = (
    WEB_PAGE
    + """
<script>
if(location.hash==="#-42") {
    const count=Number(sessionStorage.attempts||0)+1
    sessionStorage.attempts=count
    const list=document.querySelector(".MessageList")
    function render(start,end) {
        const rows=[]
        for(let id=start;id<=end;id++){
            const reply=id===39?' data-reply-to-message-id="30"':id===40?' data-reply-to-message-id="39"':''
            rows.push('<div class="Message" data-message-id="'+id+'"'+reply+'><div class="text-content">Тест '+id+'</div></div>')
        }
        list.innerHTML=rows.join("")
    }
    INITIAL
    LOAD
}
</script>
"""
)


@pytest.mark.parametrize(
    ("mode", "initial", "load", "attempts"),
    [
        ("history", "render(41,60)", "setTimeout(()=>render(1,60),1400)", 1),
        ("history", "render(36,60)", "setTimeout(()=>render(1,60),1400)", 1),
        (
            "history",
            "render(41,60)",
            """setTimeout(()=>{
                list.style="height:130px;overflow-y:auto"
                list.scrollTop=list.scrollHeight
                list.onscroll=()=>{if(list.scrollTop===0)render(1,60)}
            },1800)""",
            1,
        ),
        (
            "thread",
            "render(60,60)",
            """setTimeout(()=>{
                render(41,60)
                list.style="height:130px;overflow-y:auto"
                list.scrollTop=list.scrollHeight
                list.onscroll=()=>{if(list.scrollTop===0)render(1,60)}
            },4800)""",
            1,
        ),
        (
            "thread",
            """render(41,60)
            list.insertAdjacentHTML("afterbegin",'<div class="backwards-trigger"></div>')
            list.style="height:130px;overflow-y:auto"
            list.scrollTop=list.scrollHeight""",
            """list.onscroll=()=>{
                if(list.scrollTop===0){
                    list.onscroll=null
                    setTimeout(()=>render(1,60),4900)
                }
            }""",
            1,
        ),
        ("thread", "render(41,60)", "setTimeout(()=>render(1,60),1400)", 1),
        ("thread", "render(1,20)", "setTimeout(()=>render(1,60),1400)", 1),
        ("thread", "render(31,60)", "setTimeout(()=>render(1,60),1400)", 1),
        (
            "thread",
            """render(1,60)
            list.querySelector('[data-message-id="39"]').remove()""",
            "setTimeout(()=>render(1,60),1400)",
            1,
        ),
        (
            "thread",
            """render(1,60)
            list.querySelector('[data-message-id="39"]').removeAttribute('data-reply-to-message-id')""",
            "setTimeout(()=>render(1,60),1400)",
            1,
        ),
        ("history", "render(41,60)", "if(count===2)render(1,60)", 2),
        ("thread", "render(41,60)", "if(count===2)render(1,60)", 2),
        (
            "missing",
            """render(1,60)
            list.querySelector('[data-message-id="39"]').classList.add('is-protected')""",
            "",
            2,
        ),
    ],
)
async def test_wait_for_requested_messages_within_one_call(mode, initial, load, attempts):
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
        tab = await browser.new_page()
        html = DELAYED.replace("INITIAL", initial).replace("LOAD", load)
        await tab.route(
            "**/*", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body=html)
        )
        await tab.goto(URL)
        reader, key = web_reader(tab)
        if mode == "history":
            result = await reader.run(History(chat=key, limit=25, before_id=41))
            assert [m["id"] for m in result["messages"]] == list(range(40, 15, -1))
            assert result["next_before_id"] == 16
        else:
            result = await reader.run(Context(chat=key, mode="thread", message_id=39))
            if mode == "missing":
                assert result["messages"] == []
                assert result["context_status"] == "window_limit"
            else:
                assert [m["id"] for m in result["messages"]] == [30, 39, 40]
                assert result["ancestry"] == "root"
        assert await tab.evaluate("Number(sessionStorage.attempts)") == attempts
        await browser.close()
