"use strict"
const $ = (selector) => document.querySelector(selector)
const token = (() => {
  const launchKey = location.hash.slice(1)
  try {
    if (launchKey) sessionStorage.setItem("tg-scope-tab", launchKey)
    const key = launchKey || sessionStorage.getItem("tg-scope-tab") || ""
    if (key) history.replaceState(null, "", "/")
    return key
  } catch {
    return launchKey
  }
})()
const kinds = { group: "Группа", user: "Личный чат", channel: "Канал" }
let state,
  draft,
  webDraft = new Set(),
  selected,
  onlyAllowed = false,
  busy = false
const element = (tag, cls = "", value = "") => {
  const item = document.createElement(tag)
  item.className = cls
  item.textContent = value
  return item
}
function icon(id) {
  const ns = "http://www.w3.org/2000/svg"
  const svg = document.createElementNS(ns, "svg")
  const use = document.createElementNS(ns, "use")
  use.setAttribute("href", "/icons.svg#" + id)
  svg.setAttribute("aria-hidden", "true")
  svg.append(use)
  return svg
}
let hideNotice
function notify(text = "", error = false) {
  clearTimeout(hideNotice)
  if (text && !error) hideNotice = setTimeout(() => notify(), 3800)
  $("#notice").hidden = !text
  $("#notice").classList.toggle("error", error)
  $("#notice").textContent = text
}
const narrow = matchMedia("(max-width:740px)")
function isChanged(key) {
  return draft[key] !== state.grants[key] || (state.web && webDraft.has(key) !== state.web_open_keys.includes(key))
}
const addsWebAccess = () => state.web && [...webDraft].some((key) => !state.web_open_keys.includes(key))
$("#webOpen").onchange = () => {
  if (!state?.web || !selected || !draft[selected]) return
  if ($("#webOpen").checked) webDraft.add(selected)
  else webDraft.delete(selected)
  render()
}
function dirtyCount() {
  return state ? state.chats.filter((c) => isChanged(c.key)).length : 0
}
function updateActions() {
  const changes = dirtyCount()
  $("#save").disabled = busy || !changes
  $("#reset").hidden = !changes
  $("#reset").disabled = Boolean(busy)
  $("#security").hidden = !!changes
  $(".workspace").setAttribute("aria-busy", String(Boolean(busy)))
  $("#save span").textContent =
    busy === "save" ? "Сохраняем…" : changes ? "Сохранить · " + changes : "Сохранить"
  $("#preview").disabled = !state || busy
  $("#reload").disabled = busy
  $("#profiles").disabled = busy
  $("#add").disabled = busy
  $(".workspace").inert = Boolean(busy)
}
async function api(method, data = {}) {
  if (busy) return
  busy = method
  updateActions()
  notify()
  try {
    const response = await fetch("/api/" + method, {
      method: "POST",
      headers: {
        "X-Profile": activeProfile,
        Authorization: "Bearer " + token,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(data),
      credentials: "omit",
      redirect: "error",
    })
    if (response.status === 409) throw Error("Права изменились в другом окне. Обнови чаты")
    checkSession(response)
    if (!response.ok)
      throw Error("Не удалось выполнить запрос. Проверь подключение и повтори попытку")
    state = await response.json()
    draft = structuredClone(state.grants)
    webDraft = new Set(state.web_open_keys)
    matchSelection()
    $(".logo").title = state.demo ? "Демо-режим" : state.web ? "Telegram Web" : "Telegram API"
    $("#webNotice").hidden = !state.web || !state.chats.length
    render()
    if (method === "view" && state.demo && selected) loadThread()
    if (method === "save")
      notify(
        state.demo ? "Изменения сохранены для демо-чатов" : "Изменения сохранены и уже действуют",
      )
  } catch (e) {
    if (!state) {
      $("#list").replaceChildren(element("p", "empty", "Попробуй обновить чаты"))
      $("#details").replaceChildren()
    }
    notify(
      e instanceof TypeError ? "Панель недоступна. Проверь, запущена ли служба" : e.message,
      true,
    )
  } finally {
    busy = false
    updateActions()
  }
}
function tone(text) {
  let n = 0
  for (const c of text) n = (n * 31 + c.codePointAt(0)) >>> 0
  return n % 7
}
function avatarFor(title, photo = "", key = title, kind = "user") {
  const initials =
    title
      .trim()
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((w) => Array.from(w)[0])
      .join("")
      .toUpperCase() || "#"
  const avatar = element("span", "avatar c" + tone(key))
  avatar.setAttribute("aria-hidden", "true")
  if (kind === "user") avatar.textContent = initials
  else avatar.append(icon(kind))
  if (photo && /^data:image\/(webp|jpeg);base64,/.test(photo)) {
    const img = element("img", "photo")
    img.alt = ""
    img.decoding = "async"
    img.onerror = () => img.remove()
    img.src = photo
    avatar.append(img)
  }
  return avatar
}
function identity(chat, target, large = false) {
  const name = element("span", "name")
  const title = element("strong", "", chat.title)
  title.dir = "auto"
  title.title = chat.title
  if (!large && chat.kind !== "user") title.prepend(icon(chat.kind))
  const canOpen = !state.web || state.web_open_keys.includes(chat.key)
  if (!large && !chat.deferred && state.grants[chat.key] && canOpen && !isChanged(chat.key)) {
    const indicator = icon("eye")
    indicator.classList.add("canRead")
    title.prepend(indicator)
  }
  const saved = Boolean(state.grants[chat.key])
  const kind = chat.missing
    ? "Чат недоступен"
    : state.web && chat.kind === "group"
      ? "Чат"
      : kinds[chat.kind]
  const sub = element("small", "", !large && chat.preview ? chat.preview : kind)
  if (!large && isChanged(chat.key)) {
    sub.textContent = draft[chat.key] && (!state.web || webDraft.has(chat.key)) ? "Открыть после сохранения" : "Закрыть после сохранения"
    sub.classList.add("changed")
  }
  if (large) {
    const status = isChanged(chat.key)
      ? "Не сохранено"
      : chat.deferred || (saved && !canOpen)
        ? "Чтение приостановлено"
        : saved
          ? "Доступ открыт"
          : "Доступ закрыт"
    const statusClass = isChanged(chat.key) ? "changed" : saved && !chat.deferred && canOpen ? "granted" : ""
    sub.append(element("span", "sep", "·"), element("span", statusClass, status))
  }
  name.append(title, sub)
  const avatar = avatarFor(chat.title, chat.avatar, chat.key, chat.kind)
  target.append(avatar, name)
  if (!large && chat.activity)
    target.append(element("time", "last", formatTime(chat.activity, true)))
}
function matches(chat) {
  const term = $("#filter").value.trim().toLowerCase().replaceAll("ё", "е")
  return (
    (!onlyAllowed || state.grants[chat.key]) &&
    chat.title.toLowerCase().replaceAll("ё", "е").includes(term)
  )
}
function sortedChats() {
  if ($("#order").value === "recent") return state.chats
  const collator = new Intl.Collator("ru", { numeric: true, sensitivity: "base" })
  return [...state.chats].sort((a, b) => collator.compare(a.title, b.title))
}
$("#order").onchange = () => filterChats(onlyAllowed)
function matchSelection() {
  if (!state.chats.some((c) => c.key === selected && matches(c)))
    selected = sortedChats().find(matches)?.key
}
function openChat(key) {
  selected = key
  $(".workspace").classList.add("detail")
  $(".workspace").classList.remove("rights")
  render()
  $("#scroll").scrollTop = 0
  if (!state.web || (state.web_open_keys.includes(key) && webDraft.has(key))) loadThread()
  if (narrow.matches) $("#back").focus({ preventScroll: true })
  else $('.chat[aria-current="true"]')?.focus({ preventScroll: true })
}
function emptyState(title, action, handle) {
  const root = element("div", "empty")
  const b = element("button", "link", action)
  b.onclick = handle
  root.append(icon("bubble"), element("p", "", title), b)
  return root
}
function list() {
  if (!state) return
  $("#all span").textContent = state.chats.length
  $("#allowed span").textContent = Object.keys(state.grants).length
  $("#all").setAttribute("aria-pressed", String(!onlyAllowed))
  $("#allowed").setAttribute("aria-pressed", String(onlyAllowed))
  const target = $("#list")
  const scroll = target.scrollTop
  const fragment = document.createDocumentFragment()
  for (const chat of sortedChats()) {
    if (!matches(chat)) continue
    const btn = element("button", "chat")
    btn.setAttribute("aria-current", String(selected === chat.key))
    btn.setAttribute("aria-controls", "details")
    btn.title = chat.title
    identity(chat, btn)
    const flag = element("span", "flag")
    if (isChanged(chat.key)) flag.classList.add("pending")
    else if (chat.unread) {
      flag.textContent = chat.unread > 999 ? "999+" : String(chat.unread)
      flag.classList.add("unread")
      flag.title = "Непрочитанных сообщений · " + chat.unread
    } else if (chat.pinned) flag.append(icon("pin"))
    btn.append(flag)
    btn.onclick = () => openChat(chat.key)
    fragment.append(btn)
  }
  if (!fragment.children.length) {
    const search = $("#filter").value.trim()
    if (search) fragment.append(emptyState("Чаты не найдены", "Сбросить поиск", clearFilter))
    else if (onlyAllowed)
      fragment.append(
        emptyState("ИИ пока не видит ни одного чата", "Показать все чаты", () =>
          filterChats(false),
        ),
      )
    else
      fragment.append(
        emptyState("Не удалось найти диалоги", "Обновить чаты", () => $("#reload").click()),
      )
  }
  target.replaceChildren(fragment)
  target.scrollTop = scroll
}
function accessText(key, access) {
  if (!access) return "Доступ будет закрыт"
  if (access === "read") return state.web ? "Чтение загруженных сообщений" : "Чтение переписки"
  const old = {
    history: "история",
    search: "поиск",
    context: "контекст",
    updates: "новые сообщения",
  }
  return "Прежний доступ · " + state.legacy[key].map((op) => old[op]).join(", ")
}
function readOption(chat) {
  const key = chat.key
  const saved = state.grants[key]
  const label = element("label", "option read")
  const words = element("span", "words")
  const toggle = element("input", "switch")
  toggle.type = "checkbox"
  toggle.id = "allow-read"
  toggle.setAttribute("role", "switch")
  toggle.setAttribute("aria-label", "Разрешить ИИ читать этот чат")
  toggle.setAttribute("aria-describedby", "readDescription")
  toggle.checked = Boolean(draft[key])
  toggle.disabled = chat.missing && !saved
  toggle.onchange = () => {
    notify()
    if (toggle.checked) draft[key] = saved || "read"
    else {
      delete draft[key]
      webDraft.delete(key)
    }
    render()
    $("#allow-read").focus({ preventScroll: true })
  }
  const description = element(
    "span",
    "explain",
    chat.deferred
      ? "Чтение приостановлено. Если оставить разрешение, оно снова заработает после загрузки чата"
      : saved === "legacy"
        ? accessText(key, saved)
        : "ИИ видит переписку, может искать по ней, расшифровывать голосовые и разбирать видео",
  )
  description.id = "readDescription"
  words.append(element("b", "", "Разрешить ИИ читать этот чат"), description)
  label.append(words, toggle)
  return label
}
function render() {
  list()
  updateActions()
  const panel = $("#details")
  panel.replaceChildren()
  const chat = state.chats.find((c) => c.key === selected)
  syncThread(chat)
  $("#webNotice").hidden = !state.web || !chat
  $("#webOpen").checked = webDraft.has(selected)
  $("#webOpen").disabled = !draft[selected] || (chat?.missing && !state.web_open_keys.includes(selected))
  $("#webStatus").textContent = $("#webOpen").checked
    ? "Telegram Web может отметить сообщения этого чата прочитанными"
    : !draft[selected] ? "Сначала разреши чтение этого чата" : "Открытие через MCP заблокировано. Настройка касается только этого чата"
  if (!chat) {
    $(".workspace").classList.remove("detail", "rights")
    panel.append(element("p", "placeholder", "Выбери чат в списке, чтобы настроить доступ для ИИ"))
    return
  }
  const key = chat.key,
    saved = state.grants[key]
  const card = element("div", "permissions")
  const heading = element("div", "row summary")
  heading.append(element("h2", "", "Доступ для ИИ"))
  const caption = element("p", "settingsName", chat.title)
  card.append(heading, caption, readOption(chat))
  if (isChanged(key))
    card.append(
      element(
        "p",
        "changeNote changed",
        !draft[key] ? "После сохранения ИИ перестанет видеть этот чат"
          : state.web && !webDraft.has(key) ? "После сохранения MCP не сможет открывать этот чат"
          : "ИИ получит доступ после сохранения",
      ),
    )
  if (chat.missing) card.append(element("p", "advice", "Чат недоступен. Можно закрыть доступ"))
  else if (saved === "legacy")
    card.append(
      element(
        "p",
        "advice",
        "Сохранены прежние ограничения. Для полного чтения отключи доступ, сохрани и выдай его заново",
      ),
    )
  panel.append(card)

  const protection = element("div", "protection")
  const title = element("b", "", "Защита данных")
  title.prepend(icon("shield"))
  protection.append(
    title,
    element(
      "p",
      "",
      "Сообщения с признаками паролей, кодов входа и токенов скрываются от ИИ. Фильтр может пропустить секрет",
    ),
    element(
      "p",
      "",
      "Передачу кадров ИИ нужно отдельно подтвердить в TG Scope. Текст на изображениях не скрывается",
    ),
  )
  panel.append(protection)
  const ops = state.legacy[key] || []
  if (
    !state.demo &&
    (!state.web || state.web_open_keys.includes(key)) &&
    !chat.missing &&
    (saved === "read" || ops.includes("history") || ops.includes("updates")) &&
    !dirtyCount()
  ) {
    const sample = element("button", "sample", "Проверить чтение")
    sample.prepend(icon("eye"))
    sample.onclick = () => showSample(key)
    panel.append(sample)
  }
}
function preview(confirming = false, planned = Boolean(dirtyCount())) {
  $("#title").textContent = confirming ? "Подтвердить доступ" : "Что видит ИИ"
  $("#viewModes").hidden = confirming || !dirtyCount()
  $("#planned").setAttribute("aria-pressed", String(planned))
  $("#existing").setAttribute("aria-pressed", String(!planned))
  $("#subtitle").textContent = confirming
    ? "Сообщения попадут в контекст модели. Подтверди, что участники этих чатов согласны на обработку"
    : planned
      ? "Доступ после сохранения изменений"
      : "Сейчас ИИ может читать эти чаты"
  const opening = planned ? webDraft : new Set(state.web_open_keys)
  if (state.web && !confirming)
    $("#subtitle").textContent = "Можно открывать через Telegram Web · " + opening.size
  if (confirming && addsWebAccess())
    $("#subtitle").textContent += ". Telegram Web может отметить сообщения прочитанными"
  const content = $("#content")
  content.replaceChildren()
  const grants = planned ? draft : state.grants
  for (const chat of state.chats) {
    if (confirming ? !isChanged(chat.key) : !grants[chat.key]) continue
    const entry = element("div")
    entry.append(
      element("strong", "", chat.title),
      element(
        "p",
        "",
        chat.deferred && grants[chat.key]
          ? "Приостановлено до загрузки чата"
          : state.web && grants[chat.key]
            ? opening.has(chat.key) ? "Разрешено открытие в Telegram Web" : "Открытие в Telegram Web заблокировано"
            : accessText(chat.key, grants[chat.key]),
      ),
    )
    content.append(entry)
  }
  if (!content.children.length) content.append(element("p", "", "Все чаты закрыты"))
  if (!confirming) {
    const suspended = state.deferred.filter((key) => grants[key]).length
    if (suspended)
      $("#subtitle").textContent =
        (planned ? "После сохранения" : "Сейчас") +
        " · доступно " +
        (Object.keys(grants).length - suspended) +
        " · приостановлено " +
        suspended
    const count = Object.keys(state.grants).length
    if (count) {
      const account = $("#profiles").selectedOptions[0]?.textContent || "Демо"
      const revision = state.revision
      const profile = activeProfile
      const revoke = element("button", "revokeAll", "Закрыть все чаты профиля")
      revoke.id = "revokeAll"
      revoke.onclick = () => {
        const warning = dirtyCount() ? " Несохранённые изменения будут отменены." : ""
        if (
          !confirm(
            "Закрыть ИИ все чаты профиля «" +
              account +
              "»? Разрешений к отзыву " +
              count +
              ", включая приостановленные." +
              warning,
          )
        )
          return
        if (profile !== activeProfile || revision !== state.revision || busy) return
        $("#modal").close()
        api("save", { revision, grants: {} })
      }
      content.prepend(revoke)
    }
  }
  $("#confirm").hidden = !confirming
  if (!$("#modal").open) $("#modal").showModal()
}
$("#existing").onclick = () => preview(false, false)
$("#planned").onclick = () => preview(false, true)
$("#reset").onclick = () => {
  draft = structuredClone(state.grants)
  webDraft = new Set(state.web_open_keys)
  notify()
  render()
}
$("#preview").onclick = () => preview()
$("#close").onclick = () => $("#modal").close()
function changes() {
  return { revision: state.revision, grants: draft,
    ...(state.web ? { web_open_keys: [...webDraft].sort() } : {}) }
}
$("#confirm").onclick = () => {
  $("#modal").close()
  api("save", { ...changes(), confirmed: true })
}
$("#save").onclick = () => {
  const expanded = Object.keys(draft).some((key) => !state.grants[key])
  if (!state.demo && (expanded || addsWebAccess())) preview(true)
  else api("save", changes())
}
function filterChats(allowed) {
  if (!state || busy) return
  onlyAllowed = allowed
  matchSelection()
  render()
  $("#scroll").scrollTop = $("#list").scrollTop = 0
  if (!narrow.matches) $('.chat[aria-current="true"]')?.scrollIntoView({ block: "nearest" })
}
function clearFilter() {
  $("#filter").value = ""
  filterChats(onlyAllowed)
  $("#filter").focus()
}
$("#filter").oninput = () => filterChats(onlyAllowed)
$("#filter").onkeydown = (e) => {
  if (e.key === "Escape") {
    e.preventDefault()
    clearFilter()
  }
  if (e.key === "Enter" || e.key === "ArrowDown") {
    e.preventDefault()
    if (e.key === "Enter") $("#list .chat")?.click()
    else $("#list .chat")?.focus()
  }
}
$("#all").onclick = () => filterChats(false)
$("#allowed").onclick = () => filterChats(true)
$("#list").onkeydown = (e) => {
  if (!e.target.matches(".chat")) return
  const next =
    e.key === "ArrowDown"
      ? e.target.nextElementSibling
      : e.key === "ArrowUp"
        ? e.target.previousElementSibling
        : null
  if (next) {
    e.preventDefault()
    next.focus()
    next.scrollIntoView({ block: "nearest" })
  }
}
function setScale(size) {
  for (const btn of document.querySelectorAll("[data-scale]"))
    btn.setAttribute("aria-pressed", String(btn.dataset.scale === size))
  document.documentElement.dataset.textSize = size
  try {
    localStorage.setItem("tg-scope-text-size", size)
  } catch {}
}
try {
  setScale(localStorage.getItem("tg-scope-text-size") || "default")
} catch {}
function sizes(open) {
  $("#sizes").hidden = !open
  $("#scale").setAttribute("aria-expanded", String(open))
}
$("#scale").onclick = () => sizes($("#sizes").hidden)
for (const btn of document.querySelectorAll("[data-scale]"))
  btn.onclick = () => {
    setScale(btn.dataset.scale)
    sizes(false)
    $("#scale").focus()
  }
document.addEventListener("click", (e) => {
  if (!e.target.closest(".sizing")) sizes(false)
})
document.addEventListener("keydown", (e) => {
  if ($("#modal").open) return
  if (e.key === "Escape" && !$("#sizes").hidden) {
    sizes(false)
    $("#scale").focus()
    return
  }
  if ($("main").hidden || busy) return
  if ((e.metaKey || e.ctrlKey) && e.code === "KeyK") {
    e.preventDefault()
    $(".workspace").classList.remove("detail", "rights")
    $("#filter").focus()
    $("#filter").select()
  }
  if ((e.metaKey || e.ctrlKey) && e.code === "KeyS") {
    e.preventDefault()
    $("#save").click()
  }
})
$("#reload").onclick = () => {
  if (!dirtyCount() || confirm("Отменить несохранённые изменения?")) api("view")
}
window.addEventListener("beforeunload", (e) => {
  if (dirtyCount()) {
    e.preventDefault()
    e.returnValue = true
  }
})

let threadKey,
  threadGeneration = 0
function resetThread() {
  threadKey = undefined
  threadGeneration++
  $("#returnReply").hidden = true
  $("#returnReply").onclick = null
  $("#peer").replaceChildren()
  $("#messages").replaceChildren()
  $("#refreshThread").hidden = true
  $("#refreshThread").disabled = false
}
function syncThread(chat) {
  if (!chat) {
    resetThread()
    return
  }
  if (threadKey !== chat.key) {
    resetThread()
    threadKey = chat.key
    const text = state.web
      ? "При открытии Telegram Web может отметить сообщения прочитанными"
      : "Здесь появятся последние сообщения из чата"
    if (chat.missing) $("#messages").append(element("p", "empty", "Чат недоступен"))
    else {
      const info = emptyState(text, "Показать переписку", loadThread)
      info.classList.add("introChat")
      info.firstElementChild.replaceWith(avatarFor(chat.title, chat.avatar, chat.key, chat.kind))
      const heading = element("b", "", chat.title)
      info.firstElementChild.after(heading)
      if (chat.preview) heading.after(element("span", "teaser", chat.preview))
      $("#messages").append(info)
    }
  }
  $("#peer").replaceChildren()
  identity(chat, $("#peer"), true)
}
function formatTime(value, compact = false) {
  if (!value || !/^\d{4}-\d\d-\d\dT/.test(value)) return value || ""
  const date = new Date(value)
  if (isNaN(date)) return ""
  const today = date.toDateString() === new Date().toDateString()
  const time = date.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })
  if (today) return time
  const day = date.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit" })
  return compact ? day : day + " · " + time
}
function messageClock(value) {
  if (!/^\d{4}-\d\d-\d\dT/.test(value)) return value || ""
  const date = new Date(value)
  return !isNaN(date)
    ? date.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })
    : ""
}
function messageDay(m) {
  if (m.day) return m.day
  if (!/^\d{4}-\d\d-\d\dT/.test(m.date)) return ""
  const d = new Date(m.date)
  if (isNaN(d)) return ""
  return d.toDateString() === new Date().toDateString()
    ? "Сегодня"
    : d.toLocaleDateString("ru-RU", { day: "numeric", month: "long" })
}
const mediaNames = {
  photo: ["Фото", "picture"],
  video: ["Видео", "movie"],
  round: ["Видеосообщение", "round"],
  voice: ["Голосовое сообщение", "mic"],
  audio: ["Аудио", "sound"],
  sticker: ["Стикер", "sticker"],
  document: ["Файл", "paperclip"],
  gif: ["GIF", "movie"],
  poll: ["Опрос", "paperclip"],
  location: ["Геопозиция", "paperclip"],
  contact: ["Контакт", "user"],
  other: ["Вложение", "paperclip"],
}
function mediaDuration(seconds) {
  if (!seconds) return ""
  return Math.floor(seconds / 60) + "∶" + String(seconds % 60).padStart(2, "0")
}
function mediaCard(m, chat, valid) {
  const kind = Object.hasOwn(mediaNames, m.media_type) ? m.media_type : "other"
  const [title, symbol] = mediaNames[kind]
  const voice = kind === "voice",
    footage = ["video", "round"].includes(kind)
  const box = element("section", "media " + kind)
  const cover = element("div", "mediaCover")
  const disc = element("span", "mediaIcon")
  disc.append(icon(symbol))
  const details = element("div", "mediaInfo")
  details.append(element("b", "", title))
  if (m.media_label) {
    const caption = element("span", "mediaLabel", m.media_label)
    caption.title = m.media_label
    details.append(caption)
  }
  const duration = mediaDuration(m.duration)
  if (voice) {
    const bars = element("span", "voiceBars")
    bars.setAttribute("aria-hidden", "true")
    for (let i = 0; i < 39; i++) bars.append(element("i"))
    details.append(bars)
  }
  if (duration) details.append(element("span", "length", duration))
  cover.append(disc, details)
  box.append(cover)
  if ((voice || footage) && m.id) {
    const button = element("button", "transcribe", voice ? "Расшифровать" : "Разобрать видео")
    button.prepend(icon("transcript"))
    const answer = element("div", "mediaAnswer")
    answer.setAttribute("role", "status")
    let start = 0
    button.onclick = async () => {
      if (button.disabled || !valid()) return
      button.disabled = true
      button.textContent = "Обрабатываю на устройстве…"
      try {
        const result = state.demo
          ? {
              chat,
              message_id: m.id,
              has_audio: true,
              transcript: voice
                ? "Демо · Можешь оставить чуть больше места между заголовком и кнопкой?"
                : "Демо · Видно, что теперь заголовок помещается. Когда покажем сборку команде?",
            }
          : await local("recording", {
              chat,
              message_id: m.id,
              start_seconds: start,
              include_frames: footage,
            })
        if (!valid() || !box.isConnected) return
        if (result.error) {
          const issues = {
            ffmpeg_missing: "Для расшифровки нужен FFmpeg",
            model_missing: "Запусти «Настроить медиа.command» для установки Whisper",
            media_too_large: "Запись слишком большая",
            invalid_media_range: "Не удалось прочитать длительность записи",
          }
          throw Error(issues[result.error] || "Запись недоступна или превышает лимит 32 МБ")
        }
        answer.querySelector(".mediaError")?.remove()
        if (result.redacted) {
          answer.append(element("p", "", result.text))
          button.hidden = true
          return
        }
        if (result.chat !== chat || result.message_id !== m.id)
          throw Error("Не удалось проверить запись")
        if (result.frames?.length) {
          const frames = element("div", "frames")
          for (const [i, jpeg] of result.frames.entries()) {
            const img = element("img")
            img.src = "data:image/jpeg;base64," + jpeg
            const moment = result.frame_seconds?.[i]
            img.title = img.alt = Number.isFinite(moment)
              ? "Кадр на " + moment + " с"
              : "Кадр " + (i + 1)
            frames.append(img)
          }
          answer.append(frames)
        }
        answer.append(
          element(
            "p",
            "",
            result.transcript || (result.has_audio ? "Речь не распознана" : "Видео без звука"),
          ),
        )
        if (result.next_start_seconds) {
          start = result.next_start_seconds
          button.textContent = "Продолжить с " + mediaDuration(start)
        } else button.hidden = true
      } catch (e) {
        if (!valid()) return
        answer.querySelector(".mediaError")?.remove()
        answer.append(
          element(
            "p",
            "mediaError",
            e.message === "Проверь заполненные поля и настройки доступа"
              ? "У Telegram нет доступной записи"
              : e.message,
          ),
        )
        button.textContent = "Повторить"
      } finally {
        button.disabled = false
        if (valid() && box.isConnected) box.scrollIntoView({ block: "nearest" })
      }
    }
    box.append(answer, button)
  }
  return box
}
function replyNavigation(all, valid) {
  const messages = new Map(all.map((m) => [m.id, m]))
  const children = new Map()
  const history = []
  const back = $("#returnReply")
  for (const row of all) {
    if (!row.reply || !messages.has(row.reply) || row.reply_preview?.status !== "available")
      continue
    if (!children.has(row.reply)) children.set(row.reply, [])
    children.get(row.reply).push(row)
  }
  const move = (target, origin) => {
    if (!valid()) return
    const bubble = $("#messages").querySelector('[data-mid="' + target + '"]')
    if (!bubble) return
    if (origin) history.push(origin)
    back.hidden = history.length === 0
    back.lastElementChild.textContent =
      history.length && history.at(-1) > target ? "К ответу" : "Назад"
    const feed = $("#messages")
    feed.querySelector(".highlighted")?.classList.remove("highlighted")
    bubble.focus({ preventScroll: true })
    bubble.scrollIntoView({
      block: "center",
      behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
    })
    bubble.classList.add("highlighted")
    setTimeout(() => bubble.classList.remove("highlighted"), 1900)
  }
  back.onclick = () => move(history.pop())
  const label = (m, media) => {
    if (!media) return m.text || "Вложение"
    const name = media[0] + (m.duration ? " · " + mediaDuration(m.duration) : "")
    return m.text ? name + "  ·  " + m.text : name
  }
  function quote(m) {
    const q = m.reply_preview
    if (!q) return null
    const available = q.status === "available"
    const linked = available && messages.has(q.id)
    const card = element(available ? "button" : "div", "quote")
    const media = Object.hasOwn(mediaNames, q.media_type) ? mediaNames[q.media_type] : null
    const title = available ? (q.mine ? "Вы" : q.sender) : "Ответ на сообщение"
    const brief = available
      ? label(q, media)
      : q.status === "redacted"
        ? "Цитата скрыта"
        : "Оригинал недоступен"
    const body = element("span", "quoteText")
    const name = element("b", "", title)
    if (q.match === "preview") name.append(element("small", "", "По тексту"))
    if (available && !linked) name.append(element("small", "", "Вне ленты"))
    body.append(name, element("span", "quoteLine", brief))
    if (media) card.append(icon(media[1]))
    card.append(body)
    if (!available) {
      card.classList.add("unavailable")
      return card
    }
    if (linked) {
      card.append(icon("reply"))
      card.title = "Перейти к сообщению"
      card.setAttribute("aria-label", "Перейти к сообщению · " + title + " · " + brief)
      card.onclick = () => move(q.id, m.id)
    } else {
      card.append(icon("down"))
      card.title = "Развернуть цитату"
      card.setAttribute("aria-expanded", "false")
      card.onclick = () =>
        card.setAttribute("aria-expanded", String(card.getAttribute("aria-expanded") !== "true"))
    }
    return card
  }
  function links(m, bubble) {
    const replies = children.get(m.id)
    if (!replies) return
    const n = replies.length
    const count =
      n +
      " " +
      (n > 10 && n < 15
        ? "ответов"
        : n % 10 === 1
          ? "ответ"
          : n % 10 >= 2 && n % 10 <= 4
            ? "ответа"
            : "ответов")
    const button = element("button", "replyCount", count)
    button.title = "Ответы в этой ленте"
    button.prepend(icon("bubble"))
    bubble.append(button)
    if (n === 1) {
      button.onclick = () => move(replies[0].id, m.id)
      return
    }
    button.append(icon("down"))
    button.setAttribute("aria-expanded", "false")
    const list = element("div", "replyList")
    list.hidden = true
    for (const child of replies) {
      const item = element("button", "")
      item.append(
        element("b", "", child.mine ? "Вы" : child.sender),
        element("span", "", label(child, mediaNames[child.media_type])),
        element("small", "", messageClock(child.date)),
      )
      item.onclick = () => move(child.id, m.id)
      list.append(item)
    }
    button.onclick = () => {
      list.hidden = !list.hidden
      button.setAttribute("aria-expanded", String(!list.hidden))
      if (!list.hidden) list.scrollIntoView({ block: "nearest" })
    }
    bubble.append(list)
  }
  return { quote, links }
}
async function loadThread() {
  const key = selected,
    profile = activeProfile,
    ticket = ++threadGeneration
  if (!state || !key || key !== threadKey || state.chats.find((c) => c.key === key)?.missing) return
  const valid = () =>
    threadGeneration === ticket &&
    profile === activeProfile &&
    selected === key &&
    !$("main").hidden
  const feed = $("#messages")
  $("#returnReply").hidden = true
  $("#returnReply").onclick = null
  $("#refreshThread").hidden = false
  $("#refreshThread").disabled = true
  feed.replaceChildren(element("p", "loading", "Загружаем сообщения…"))
  try {
    await new Promise((resolve) => setTimeout(resolve, 160))
    if (!valid()) return
    const result = await local("conversation", { chat: key })
    if (!valid()) return
    if (result.chat !== key) throw Error("Не удалось проверить чат")
    const rows = document.createDocumentFragment()
    const chat = state.chats.find((c) => c.key === key)
    const all = result.messages
    const replies = replyNavigation(all, valid)
    let day = ""
    for (const [index, m] of all.entries()) {
      const when = messageDay(m)
      if (when && when !== day) {
        rows.append(element("div", "day", when))
        day = when
      }
      const author = m.mine ? "Вы" : m.sender
      const group = chat.kind === "group" && !m.mine && author && author !== "Без имени"
      const joined = (neighbour) =>
        neighbour &&
        neighbour.mine === m.mine &&
        neighbour.sender === m.sender &&
        messageDay(neighbour) === when
      const previous = joined(all[index - 1]),
        next = joined(all[index + 1])
      const line = element(
        "div",
        "line" + (m.mine ? " outgoing" : "") + (previous ? " continued" : ""),
      )
      if (group) {
        if (next) line.append(element("span", "spacer"))
        else line.append(avatarFor(author))
      }
      const bubble = element(
        "article",
        "bubble" + (m.mine ? " own" : "") + (next ? " grouped" : ""),
      )
      if (group && !previous) bubble.append(element("b", "author t" + tone(author), author))
      bubble.dataset.mid = m.id
      bubble.tabIndex = -1
      const quote = replies.quote(m)
      if (quote) bubble.append(quote)
      if (m.attachment) bubble.append(mediaCard(m, key, valid))
      const body = element("p", "", m.text || (m.attachment ? "" : "Текст недоступен"))
      body.dir = "auto"
      if (m.truncated) body.append(element("small", "", "Сообщение сокращено"))
      const stamp = element("time", "", (m.edited ? "изм. " : "") + messageClock(m.date))
      if (/^\d{4}-\d\d-\d\dT/.test(m.date)) {
        stamp.dateTime = m.date
        stamp.title = new Date(m.date).toLocaleString("ru-RU")
      }
      body.append(stamp)
      bubble.append(body)
      replies.links(m, bubble)
      line.append(bubble)
      rows.append(line)
    }
    if (!all.length) rows.append(emptyState("Нет доступных сообщений", "Обновить", loadThread))
    feed.replaceChildren(rows)
    feed.scrollTop = feed.scrollHeight
  } catch (e) {
    if (!valid()) return
    if (!$("#refreshPanel").hidden) notify(e.message, true)
    feed.replaceChildren(
      emptyState("Не удалось загрузить переписку", "Попробовать снова", loadThread),
    )
  } finally {
    if (valid()) $("#refreshThread").disabled = false
  }
}
$("#refreshThread").onclick = loadThread
$("#back").onclick = () => {
  $(".workspace").classList.remove("detail", "rights")
  $('.chat[aria-current="true"]')?.focus()
}
$("#rightsTab").onclick = () => {
  $(".workspace").classList.add("rights")
  $("#messagesTab").focus()
}
$("#messagesTab").onclick = () => {
  $(".workspace").classList.remove("rights")
  $("#rightsTab").focus()
}
