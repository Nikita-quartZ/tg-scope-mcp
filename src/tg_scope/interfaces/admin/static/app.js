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
const permissions = {
  history: ["История сообщений", "Читать переписку с самого начала, до 25 сообщений за раз"],
  search: ["Поиск по тексту", "Находить сообщения за всё время по словам и фразам"],
  context: ["Контекст сообщения", "Читать до 10 сообщений до и после выбранного"],
  updates: ["Новые сообщения", "Получать сообщения с момента выдачи этого права"],
}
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
  return Object.keys(permissions).some(
    (right) => Boolean(draft[key]?.includes(right)) !== Boolean(state.grants[key]?.includes(right)),
  )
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
      notify(state.demo ? "Права сохранены для демо-чатов" : "Права сохранены и уже действуют")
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
function identity(chat, target, large = false) {
  const words = chat.title.trim().split(/\s+/)
  const initials =
    words
      .filter((w) => w.length > 1)
      .slice(0, 2)
      .map((w) => Array.from(w)[0])
      .join("")
      .toUpperCase() ||
    Array.from(chat.title)[0] ||
    "#"
  const name = element("span", "name")
  const title = element("strong", "", chat.title)
  title.dir = "auto"
  title.title = chat.title
  const saved = state.grants[chat.key]?.length
  const kind = chat.missing
    ? "Чат недоступен"
    : state.web && chat.kind === "group"
      ? "Чат"
      : kinds[chat.kind]
  const sub = element("small", "", kind)
  if (large || isChanged(chat.key) || saved) {
    const status = isChanged(chat.key) ? "Не сохранено" : saved ? "Доступ открыт" : "Доступ закрыт"
    const statusClass = isChanged(chat.key) ? "changed" : saved ? "granted" : ""
    sub.append(element("span", "sep", "·"), element("span", statusClass, status))
  }
  name.append(title, sub)
  const avatar = element("span", "avatar c" + (state.chats.indexOf(chat) % 7), initials)
  avatar.setAttribute("aria-hidden", "true")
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
    else if (state.grants[chat.key]) {
      flag.classList.add("enabled")
      flag.append(icon("check"))
    } else flag.append(icon("lock"))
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
function changeRights(key, rights) {
  notify()
  if (rights.length) draft[key] = rights
  else delete draft[key]
  render()
}
const webDescriptions = {
  history: "Читать сообщения, которые загрузил Telegram Web",
  search: "Находить сообщения по словам и фразам",
  context: "Читать сообщения до и после выбранного",
}
function option(chat, id, rights) {
  const [name, desc] = permissions[id]
  const label = element("label", "option " + id)
  const glyph = element("span", "glyph")
  const words = element("span", "words")
  glyph.append(icon(id))
  words.append(
    element("b", "", name),
    element("span", "explain", state.web ? webDescriptions[id] : desc),
  )
  const toggle = element("input", "switch")
  toggle.type = "checkbox"
  toggle.id = "right-" + id
  toggle.setAttribute("role", "switch")
  toggle.setAttribute("aria-label", name)
  toggle.checked = rights.includes(id)
  toggle.disabled = chat.missing
  toggle.onchange = () => {
    changeRights(chat.key, toggle.checked ? [...rights, id] : rights.filter((x) => x !== id))
    $("#right-" + id).focus({ preventScroll: true })
  }
  label.append(glyph, words, toggle)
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
    rights = draft[key] || [],
    saved = state.grants[key] || []
  const card = element("div", "permissions")
  const heading = element("div", "row summary")
  heading.append(element("h2", "", "Доступ для ИИ"))
  if (rights.length) {
    const clear = element("button", "link clear", "Отключить всё")
    clear.onclick = () => changeRights(key, [])
    heading.append(clear)
  }
  const info = element("div", "permissionsStatus")
  info.append(
    element(
      "span",
      isChanged(key) ? "changed" : saved.length ? "granted" : "",
      isChanged(key) ? "Изменения не сохранены" : saved.length ? "Доступ открыт" : "Доступ закрыт",
    ),
  )
  const caption = element("p", "settingsName", chat.title)
  card.append(heading, caption, info)
  for (const id of Object.keys(permissions)) {
    if (state.web && id === "updates") continue
    card.append(option(chat, id, rights))
  }
  panel.append(card)
  if (chat.missing)
    panel.append(element("p", "advice", "Чат недоступен. Можно отключить все права"))
  else if (!state.web)
    panel.append(
      element(
        "p",
        "advice",
        !rights.length
          ? "Включи нужные права и сохрани изменения"
          : rights.some((r) => r !== "updates")
            ? "Чтобы скрыть прошлую переписку, оставь только «Новые сообщения»"
            : "ИИ сможет читать только сообщения, которые появятся после сохранения",
      ),
    )
  if (!state.demo && (saved.includes("history") || saved.includes("updates")) && !dirtyCount()) {
    const sample = element("button", "sample", "Проверить чтение")
    sample.prepend(icon("eye"))
    sample.onclick = () => showSample(key, saved.includes("history") ? "history" : "updates")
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
      : "Действующие права в этом аккаунте"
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
      element(
        "p",
        "",
        grants[chat.key]?.map((p) => permissions[p][0]).join(" · ") || "Доступ будет закрыт",
      ),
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
  const expanded = Object.entries(draft).some(([key, rights]) =>
    rights.some((p) => !state.grants[key]?.includes(p)),
  )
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
    else $("#messages").append(emptyState(text, "Показать переписку", loadThread))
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
    for (const m of result.messages) {
      const bubble = element("div", "bubble" + (m.mine ? " own" : ""))
      const author = m.mine ? "Вы" : m.sender
      if (author && author !== "Без имени") bubble.append(element("b", "author", author))
      const body = element(
        "p",
        "",
        m.text ||
          (m.attachment ? "Вложение" : m.truncated ? "Содержимое недоступно" : "Без текста"),
      )
      body.dir = "auto"
      bubble.append(body)
      if (m.text && m.truncated) bubble.append(element("small", "", "Сообщение сокращено"))
      bubble.append(element("time", "", formatTime(m.date)))
      rows.append(bubble)
    }
    if (!rows.children.length)
      rows.append(emptyState("Нет доступных сообщений", "Обновить", loadThread))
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
