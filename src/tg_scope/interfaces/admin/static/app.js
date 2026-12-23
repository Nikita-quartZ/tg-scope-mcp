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
  return draft[key] !== state.grants[key]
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
    matchSelection()
    $("#mode").textContent = state.demo ? "Демо-режим" : state.web ? "Telegram Web" : "Telegram API"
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
  if (!large && state.grants[chat.key] && !isChanged(chat.key)) {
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
    sub.textContent = draft[chat.key] ? "Открыть после сохранения" : "Закрыть после сохранения"
    sub.classList.add("changed")
  }
  if (large) {
    const status = isChanged(chat.key) ? "Не сохранено" : saved ? "Доступ открыт" : "Доступ закрыт"
    const statusClass = isChanged(chat.key) ? "changed" : saved ? "granted" : ""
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
  loadThread()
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
    else delete draft[key]
    render()
    $("#allow-read").focus({ preventScroll: true })
  }
  const description = element(
    "span",
    "explain",
    saved === "legacy"
      ? accessText(key, saved)
      : "Чтение включает поиск по переписке и просмотр соседних сообщений",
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
        draft[key]
          ? "ИИ получит доступ после сохранения"
          : "После сохранения ИИ перестанет видеть этот чат",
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
    element("p", "", "Ключи и сессия Telegram не передаются через MCP"),
  )
  panel.append(protection)
  const ops = state.legacy[key] || []
  if (
    !state.demo &&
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
  if (confirming && state.web)
    $("#subtitle").textContent += ". Telegram Web может отметить сообщения прочитанными"
  const content = $("#content")
  content.replaceChildren()
  const grants = planned ? draft : state.grants
  for (const chat of state.chats) {
    if (confirming ? !isChanged(chat.key) : !grants[chat.key]) continue
    const entry = element("div")
    entry.append(
      element("strong", "", chat.title),
      element("p", "", accessText(chat.key, grants[chat.key])),
    )
    content.append(entry)
  }
  if (!content.children.length) content.append(element("p", "", "Все чаты закрыты"))
  $("#confirm").hidden = !confirming
  if (!$("#modal").open) $("#modal").showModal()
}
$("#existing").onclick = () => preview(false, false)
$("#planned").onclick = () => preview(false, true)
$("#reset").onclick = () => {
  draft = structuredClone(state.grants)
  notify()
  render()
}
$("#preview").onclick = () => preview()
$("#close").onclick = () => $("#modal").close()
$("#confirm").onclick = () => {
  $("#modal").close()
  api("save", { revision: state.revision, grants: draft, confirmed: true })
}
$("#save").onclick = () => {
  const expanded = Object.keys(draft).some((key) => !state.grants[key])
  if (!state.demo && expanded) preview(true)
  else api("save", { revision: state.revision, grants: draft })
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
    const byId = new Map(all.filter((x) => x.id).map((x) => [x.id, x]))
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
      const reply = byId.get(m.reply)
      if (reply) {
        const quote = element("div", "quote")
        quote.append(
          element("b", "", reply.mine ? "Вы" : reply.sender),
          element("span", "", reply.text || "Вложение"),
        )
        bubble.append(quote)
      }
      if (m.attachment) {
        const label = element("div", "mediaLabel", m.media || "Вложение")
        label.prepend(icon("paperclip"))
        bubble.append(label)
      }
      const body = element("p", "", m.text || (m.attachment ? "" : "Текст недоступен"))
      body.dir = "auto"
      if (m.truncated) body.append(element("small", "", "Сообщение сокращено"))
      const stamp = element("time", "", messageClock(m.date))
      body.append(stamp)
      bubble.append(body)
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
