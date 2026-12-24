async function readMessages({ peer, selector, proof }) {
  const current = () => {
    if (
      location.origin !== "https://web.telegram.org" ||
      location.pathname !== "/a/" ||
      location.search ||
      location.hash !== "#" + peer ||
      document.querySelectorAll(proof).length !== 1 ||
      !document.querySelector(proof).getClientRects().length
    )
      return null
    const visible = [...document.querySelectorAll("#MiddleColumn .MessageList")].filter(
      (n) => n.getClientRects().length,
    )
    if (visible.length !== 1) return null
    return visible[0]
  }
  const list = current()
  if (!list) return null
  const isPublic = (node) =>
    list.contains(node) &&
    node.getClientRects().length &&
    !node.closest(".is-protected,.is-ephemeral,.media-spoiler,.protector") &&
    !node.querySelector(".ephemeral-header,.one-time-media,.protector,.media-spoiler,.spoiler")
  // Telegram формирует подсказку с датой создания при наведении мыши
  let changed = false
  for (const node of list.querySelectorAll(".Message[data-message-id]")) {
    if (!isPublic(node)) continue
    for (const el of node.querySelectorAll(".message-time:not([title])")) {
      if (el.closest('.EmbeddedMessage,[data-testid="embedded-message"]')) continue
      el.dispatchEvent(new MouseEvent("mouseenter"))
      el.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }))
      changed = true
    }
  }
  if (changed) await new Promise((resolve) => setTimeout(resolve, 120))
  if (current() !== list) return null
  const result = []
  for (const node of document.querySelectorAll(selector)) {
    if (!isPublic(node)) continue
    const id = Number(node.dataset.messageId)
    if (!Number.isSafeInteger(id) || id <= 0 || id > 2147483647) continue
    const embedded = '.EmbeddedMessage,[data-testid="embedded-message"]'
    const replies = node.querySelectorAll(embedded)
    const quoted = replies.length === 1 ? replies[0] : null
    const ownPart = (sel) => [...node.querySelectorAll(sel)].find((n) => !n.closest(embedded))
    const has_reply =
      !!replies.length || node.classList.contains("has-reply") || !!node.dataset.replyToMessageId
    const sourcePeer = node.dataset.replyToPeerId || quoted?.dataset.replyToPeerId
    const local =
      (!sourcePeer || sourcePeer === peer) &&
      replies.length <= 1 &&
      !quoted?.querySelector(
        ".embedded-sender-chat,.embedded-chat-icon,.embedded-origin-icon,.embedded-forward-sender-wrapper,.spoiler",
      )
    const original = local
      ? node.dataset.replyToMessageId || quoted?.dataset.replyToMessageId
      : null
    const reply_to =
      original && /^[1-9][0-9]*$/.test(original) && Number(original) < id ? Number(original) : null
    const citation = local ? quoted?.querySelector(".embedded-text-wrapper") : null
    const hint = citation?.innerText?.trim().slice(0, 1024) || ""
    const author = local ? quoted?.querySelector(".embedded-sender")?.innerText?.trim() || "" : ""
    const body =
      ownPart(".text-content") || ownPart('.message-text,.MessageText,[data-testid="message-text"]')
    const clone = body?.cloneNode(true)
    clone
      ?.querySelectorAll(
        '.EmbeddedMessage,[data-testid="embedded-message"],.MessageMeta,.message-meta,[data-testid="message-meta"],.Reactions,.spoiler,script,style',
      )
      .forEach((x) => x.remove())
    clone?.querySelectorAll("br").forEach((x) => x.replaceWith(String.fromCharCode(10)))
    clone?.querySelectorAll("img.emoji,img.custom-emoji").forEach((x) => x.replaceWith(x.alt || ""))
    const mine = node.classList.contains("own")
    const group = node.closest(".sender-group-container")
    const sender =
      ownPart(".message-title-name,.sender-title,.message-title .fullName")?.innerText ||
      group?.querySelector(".message-title-name,.sender-title")?.innerText ||
      ""
    const meta = ownPart(".message-time,.MessageMeta .time,time")
    const date = meta?.innerText || ""
    const stamp = meta?.getAttribute("datetime") || meta?.title || ""
    const edited = /edited|измен|редакт/i.test(date + " " + stamp)

    const day =
      node
        .closest(
          ".MessageList .message-date-group,.MessageList .MessageListItem-group,.MessageList .message-group-date",
        )
        ?.querySelector(".sticky-date-text,.sticky-date,.date,.message-date")?.innerText || ""
    const part = (sel) =>
      [...node.querySelectorAll(sel)].find(
        (n) =>
          !n.closest(
            embedded +
              ",.Reactions,.MessageMeta,.message-meta,.sender-title,.message-title,.Avatar,.custom-emoji,.emoji,.spoiler,.text-content,.message-text,.MessageText",
          ),
      )
    const media = [
      [".RoundVideo,.round-video-host", "round"],
      [".voice-duration,.waveform-wrapper,.Voice,.voice-message", "voice"],
      [".Poll,.poll-question", "poll"],
      [".Document,.File,.file-info,.file-title", "document"],
      [".Audio,.audio-player,.audio-title", "audio"],
      [".Gif,.GIF,.gif-media,.media-inner.gif,.is-gif", "gif"],
      [
        ".Video,.media-inner video,.media-inner .message-media-duration,.media-inner.dark .icon-play",
        "video",
      ],
      [".Photo,.media-inner img,.media-inner canvas", "photo"],
      [".Sticker,.sticker-media,.sticker", "sticker"],
      [".Contact,.contact-card", "contact"],
      [".Location,.location-map", "location"],
      [".Album,.media-inner,.media,.attachment,.message-media", "other"],
    ].find(([selector]) => part(selector))
    const kind = media?.[1] || null
    const label =
      kind === "document"
        ? part(".file-title,.document-name,.file-name")?.textContent
        : kind === "audio"
          ? part(".audio-title,.track-title")?.textContent
          : kind === "sticker"
            ? part(".Sticker img[alt],.sticker-media[alt],.sticker img[alt]")?.getAttribute("alt")
            : ""
    const media_label = label?.trim() || ""
    const time =
      ownPart(".voice-duration,.message-media-duration,.Audio .duration")?.innerText || ""
    const parts = time
      .match(/[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?/g)
      ?.pop()
      ?.split(":")
    const duration = parts?.reduce((t, n) => t * 60 + Number(n), 0)
    result.push({
      id,
      mine,
      sender,
      date,
      stamp,
      edited,
      day,
      has_reply,
      reply_to,
      media_label,
      hint: !original && !sourcePeer ? hint : "",
      author,
      quote: quoted?.classList.contains("is-quote") ? hint : "",
      text: clone?.textContent?.trim() || "",
      duration: duration && duration < 86400 ? duration : null,
      media_type: kind,
      attachment: !!media,
    })
  }
  return {
    rows: result,
    zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    scrollable: list.scrollHeight > list.clientHeight + 1,
    trigger: !!list.querySelector(".backwards-trigger"),
  }
}
