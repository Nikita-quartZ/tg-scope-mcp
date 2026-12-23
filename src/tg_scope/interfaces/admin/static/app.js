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
  history: ["История сообщений", "Читать переписку с самого начала, по 25 сообщений за запрос"],
  search: ["Поиск по тексту", "Находить сообщения за всё время по словам и фразам"],
  context: ["Контекст сообщения", "Читать выбранное сообщение и до 10 соседних с каждой стороны"],
  updates: ["Новые сообщения", "Получать сообщения, появившиеся после выдачи этого права"],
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
function notify(text = "", error = false) {
  $("#notice").hidden = !text
  $("#notice").classList.toggle("error", error)
  $("#notice").textContent = text
}
function dirtyCount() {
  if (!state) return 0
  return state.chats.filter((c) =>
    Object.keys(permissions).some(
      (p) => Boolean(draft[c.key]?.includes(p)) !== Boolean(state.grants[c.key]?.includes(p)),
    ),
  ).length
}
function updateActions() {
  const changes = dirtyCount()
  $("#save").disabled = busy || !changes
  $("#save span").textContent = busy ? "Подожди…" : changes ? "Сохранить · " + changes : "Сохранить"
  $("#preview").disabled = !state || busy
  $("#reload").disabled = busy
  $("#profiles").disabled = busy
  $("#add").disabled = busy
  $(".workspace").inert = busy
}
async function api(method, data = {}) {
  if (busy) return
  busy = true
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
    if (!state.chats.some((c) => c.key === selected)) selected = state.chats[0]?.key
    $("#mode").textContent = state.demo ? "Демо-режим" : state.web ? "Telegram Web" : "Telegram API"
    $("#webNotice").hidden = !state.web
    render()
    if (method === "save")
      notify(state.demo ? "Права сохранены для демо-чатов" : "Права сохранены и уже действуют")
  } catch (e) {
    if (!state) $("#list").replaceChildren()
    notify(
      e instanceof TypeError ? "Панель недоступна. Проверь, запущена ли служба" : e.message,
      true,
    )
  } finally {
    busy = false
    updateActions()
  }
}
function identity(chat, target) {
  const index = state.chats.indexOf(chat)
  const letters = chat.title
    .split(/\s+/)
    .filter((w) => w.length > 1)
    .slice(0, 2)
    .map((w) => Array.from(w)[0])
    .join("")
    .toUpperCase()
  const name = element("span", "name")
  name.append(
    element("strong", "", chat.title),
    element("small", "", chat.missing ? "Недоступен" : kinds[chat.kind]),
  )
  target.append(element("span", "avatar c" + (index % 7), letters || "#"), name)
}
function list() {
  if (!state) return
  $("#all span").textContent = state.chats.length
  $("#allowed span").textContent = Object.keys(draft).length
  $("#all").setAttribute("aria-pressed", String(!onlyAllowed))
  $("#allowed").setAttribute("aria-pressed", String(onlyAllowed))
  const filter = $("#filter").value.toLowerCase().trim()
  const target = $("#list")
  const scroll = target.scrollTop
  const fragment = document.createDocumentFragment()
  for (const chat of state.chats) {
    const rights = draft[chat.key] || []
    if ((onlyAllowed && !rights.length) || !chat.title.toLowerCase().includes(filter)) continue
    const btn = element("button", "chat")
    btn.setAttribute("aria-current", String(selected === chat.key))
    identity(chat, btn)
    if (rights.length) {
      const count = element("span", "count", rights.length + (state.web ? " из 3" : " из 4"))
      count.prepend(element("i", "dot"))
      btn.append(count)
    } else {
      btn.append(icon("lock"))
    }
    btn.onclick = () => {
      selected = chat.key
      $(".workspace").classList.add("detail")
      render()
      if (matchMedia("(max-width:760px)").matches) $("#back").focus()
    }
    fragment.append(btn)
  }
  if (!fragment.children.length)
    fragment.append(element("p", "", filter ? "Чаты не найдены" : "Нет доступных чатов"))
  target.replaceChildren(fragment)
  target.scrollTop = scroll
}
function changeRights(key, rights) {
  notify()
  if (rights.length) draft[key] = rights
  else delete draft[key]
  render()
}
function render() {
  list()
  updateActions()
  const panel = $("#details")
  panel.replaceChildren()
  const chat = state.chats.find((c) => c.key === selected)
  if (!chat) {
    panel.append(element("p", "", "Нет чатов для настройки"))
    return
  }
  const key = chat.key,
    rights = draft[key] || []
  const back = element("button", "", "Все чаты")
  back.id = "back"
  back.prepend(icon("arrow"))
  back.onclick = () => $(".workspace").classList.remove("detail")
  const top = element("div", "row")
  const info = element("div", "identity")
  identity(chat, info)
  const clear = element("button", "link clear", "Отозвать всё")
  clear.disabled = !rights.length
  clear.onclick = () => changeRights(key, [])
  top.append(info, clear)
  const summary = element("div", "row summary")
  summary.append(
    element("h3", "", "Права доступа"),
    element("span", "", rights.length + (state.web ? " из 3" : " из 4")),
  )
  panel.append(back, top, summary)
  for (const [id, [name, desc]] of Object.entries(permissions)) {
    if (state.web && id === "updates") continue
    const webDescriptions = {
      history: "Показать сообщения, загруженные в окне чата",
      search: "Искать по тексту среди загруженных сообщений",
      context: "Показать соседние сообщения в загруженной части чата",
    }
    const label = element("label", "option"),
      glyph = element("span", "glyph"),
      words = element("span")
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
      const next = toggle.checked ? [...rights, id] : rights.filter((x) => x !== id)
      changeRights(key, next)
      $("#right-" + id).focus({ preventScroll: true })
    }
    label.append(glyph, words, toggle)
    panel.append(label)
  }
  const tip = element(
    "div",
    "tip",
    chat.missing
      ? "Чат больше недоступен. Можно отозвать все права"
      : rights.some((r) => r !== "updates")
        ? "Если нужна только новая переписка, оставь включённым одно право «Новые сообщения»"
        : rights.length
          ? "История до сохранения этого права останется закрытой"
          : "ИИ не увидит этот чат. Включи нужные права и сохрани изменения",
  )
  if (state.web && rights.length)
    tip.textContent =
      "Telegram Web может отметить сообщения прочитанными. Медиафайлы не передаются модели"
  tip.prepend(icon("lock"))
  panel.append(tip)
  const saved = state.grants[key] || []
  if (!state.demo && (saved.includes("history") || saved.includes("updates"))) {
    const sample = element("button", "sample", "Проверить чтение")
    sample.onclick = () => showSample(key, saved.includes("history") ? "history" : "updates")
    sample.disabled = Boolean(dirtyCount())
    panel.append(sample)
  }
}
function preview(confirming = false) {
  $("#title").textContent = confirming ? "Подтверди доступ" : "Что видит ИИ"
  $("#subtitle").textContent = confirming
    ? "Тексты попадут в контекст модели. Подтверди, что у тебя есть необходимые разрешения и согласия участников этих чатов"
    : dirtyCount()
      ? "Так будет выглядеть доступ после сохранения изменений"
      : "Доступ к чатам выбранного аккаунта"
  if (confirming && state.web)
    $("#subtitle").textContent += ". Telegram Web может отметить сообщения прочитанными"
  const content = $("#content")
  content.replaceChildren()
  for (const chat of state.chats) {
    if (!draft[chat.key]) continue
    const entry = element("div")
    entry.append(
      element("strong", "", chat.title),
      element("p", "", draft[chat.key].map((p) => permissions[p][0]).join(" · ")),
    )
    content.append(entry)
  }
  if (!content.children.length) content.append(element("p", "", "Все чаты закрыты"))
  $("#confirm").hidden = !confirming
  $("#modal").showModal()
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
$("#filter").oninput = list
$("#all").onclick = () => {
  onlyAllowed = false
  list()
}
$("#allowed").onclick = () => {
  onlyAllowed = true
  list()
}
$("#reload").onclick = () => {
  if (!dirtyCount() || confirm("Отменить несохранённые изменения?")) api("view")
}
window.addEventListener("beforeunload", (e) => {
  if (dirtyCount()) {
    e.preventDefault()
    e.returnValue = true
  }
})
