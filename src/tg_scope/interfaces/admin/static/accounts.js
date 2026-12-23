"use strict"
let activeProfile = "",
  accountState,
  timer,
  generation = 0
const errors = {
  label: "Выбери другое название аккаунта",
  api: "Telegram отклонил ключи. Проверь API ID и API hash",
  unlock: "Неверный пароль хранилища или повреждён файл",
  password: "Проверь облачный пароль Telegram",
  duplicate: "Этот аккаунт уже подключён",
  reconnect: "Вход сохранён. Перезапусти панель для повторного подключения",
  limit: "Telegram временно ограничил запросы. Повтори позже",
}
function checkSession(response) {
  if (![403, 410].includes(response.status)) return
  const button = $("#refreshPanel")
  const notice = $("main").hidden ? $("#authError") : $("#notice")
  notice.after(button)
  button.hidden = false
  throw Error(
    response.status === 410 ? "Срок действия вкладки истёк" : "Эта вкладка не авторизована",
  )
}
$("#refreshPanel").onclick = async () => {
  const button = $("#refreshPanel")
  const report = (message, error = false) =>
    $("main").hidden ? errorText(message) : notify(message, error)
  button.disabled = true
  try {
    const reply = await fetch("/api/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
      credentials: "omit",
      redirect: "error",
      body: "{}",
    })
    if (reply.status === 204) {
      report("Открыли новую вкладку. Эту можно закрыть")
      button.hidden = true
    } else if (reply.status === 200) {
      location.reload()
    } else if (reply.status === 429) {
      report("Подожди 10 секунд и повтори попытку", true)
    } else throw Error()
  } catch {
    report("Нет связи с панелью. Запусти TG Scope.command на Mac", true)
  } finally {
    button.disabled = false
  }
}
async function local(route, payload = {}) {
  const response = await fetch("/api/" + route, {
    method: "POST",
    headers: {
      "X-Profile": activeProfile,
      Authorization: "Bearer " + token,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
    credentials: "omit",
    redirect: "error",
  })
  checkSession(response)
  if (response.status === 422)
    throw Error(errors[(await response.json()).error] || "Не удалось войти")
  if (response.status === 400) throw Error("Проверь заполненные поля и настройки доступа")
  if (!response.ok) throw Error("Нет ответа от Telegram. Проверь сеть и повтори попытку")
  return response.json()
}
function errorText(s = "") {
  $("#authError").textContent = s
  $("#authError").hidden = !s
}
function fields(show, id) {
  const group = $(id)
  group.hidden = !show
  for (const input of group.querySelectorAll("input")) input.disabled = !show
}
function setup() {
  generation++
  clearTimeout(timer)
  errorText()
  const locked = accountState.locked,
    known = accountState.known
  $("#mode").textContent = "Telegram"
  $("#auth").hidden = false
  $("main").hidden = $("#profiles").hidden = $("#add").hidden = true
  $("#entry").hidden = false
  $("#factor").hidden = $("#scan").hidden = true
  $("#qr").removeAttribute("src")
  $("#entry").reset()
  $("#authTitle").textContent = locked
    ? "Открой хранилище"
    : known
      ? "Добавь аккаунт"
      : "Подключи Telegram"
  $("#intro").textContent = locked
    ? "Один пароль откроет настроенные аккаунты и их права"
    : known
      ? "Выбери в Telegram на телефоне нужный аккаунт и подтверди вход по QR-коду"
      : "Ключи приложения нужны один раз. Каждый аккаунт подключается отдельно по QR-коду"
  $("#cancel").hidden = !accountState.profiles?.length
  fields(!locked, "#aliasLabel")
  fields(!known && !locked, "#keys")
  fields(!known, "#vaultFields")
  fields(!locked && !known, "#repeatLabel")
  $("#passLabel").textContent = locked
    ? "Пароль хранилища TG Scope"
    : "Создай пароль хранилища TG Scope"
  $("#begin").textContent = locked ? "Открыть аккаунты" : "Показать QR-код"
  $("#alias").value = known ? "" : "Основной"
}
async function choose(key) {
  activeProfile = key
  $("#profiles").value = key
  $("#filter").value = ""
  onlyAllowed = false
  state = draft = selected = undefined
  $("#list").replaceChildren(element("p", "", "Загружаем чаты…"))
  $("#details").replaceChildren()
  $(".workspace").classList.remove("detail")
  await api("view")
  if (accountState.failed?.length)
    notify(
      "Не подключились аккаунты " +
        accountState.failed.join(", ") +
        ". Проверь сеть и активные сеансы в Telegram",
      true,
    )
}
async function showAccounts(data) {
  accountState = data
  if (!data.demo && !data.profiles?.length) {
    setup()
    if (data.failed?.length)
      errorText("Не удалось открыть сеансы. Проверь сеть и перезапусти панель")
    return
  }
  $("#qr").removeAttribute("src")
  $("#auth").hidden = true
  $("main").hidden = false
  $("#profiles").hidden = $("#add").hidden = Boolean(data.demo)
  $("#profiles").replaceChildren(
    ...(data.profiles || []).map((p) => new Option(p.label + " · " + p.identity, p.key)),
  )
  await choose(data.active || activeProfile || data.profiles?.[0]?.key || "")
}
async function step(route, payload = {}) {
  const current = generation
  errorText()
  $("#entry").inert = $("#factor").inert = true
  try {
    const data = await local(route, payload)
    if (generation !== current) return
    if (data.phase === "scan" || data.phase === "waiting") {
      $("#entry").hidden = $("#factor").hidden = true
      $("#scan").hidden = $("#cancel").hidden = false
      $("#authTitle").textContent = "Подтверди вход по QR"
      $("#intro").textContent =
        "На телефоне выбери нужный аккаунт Telegram. Открой Настройки → Устройства → Подключить устройство"
      if (data.image) $("#qr").src = data.image
      timer = setTimeout(() => step("poll"), 1200)
    } else if (data.phase === "two_factor") {
      $("#scan").hidden = true
      $("#qr").removeAttribute("src")
      $("#factor").hidden = false
      $("#authTitle").textContent = "Двухэтапная проверка"
      $("#intro").textContent = "Введи пароль этого аккаунта Telegram. TG Scope не сохраняет его"
    } else {
      await showAccounts(data)
    }
  } catch (e) {
    if (route === "poll") {
      $("#qr").removeAttribute("src")
      $("#scan").hidden = true
      $("#authTitle").textContent = "Подключение прервано"
      $("#intro").textContent = "Вернись назад, чтобы повторить вход"
    }
    errorText(e.message)
  } finally {
    $("#entry").inert = $("#factor").inert = false
  }
}
$("#entry").onsubmit = (e) => {
  e.preventDefault()
  const locked = accountState.locked
  const values = locked ? {} : { label: $("#alias").value.trim() }
  if (!accountState.known) {
    values.password = $("#vaultPass").value
    if (!locked) {
      if (values.password !== $("#repeatPass").value)
        return errorText("Пароли хранилища не совпадают")
      values.api_id = Number($("#appId").value)
      values.api_hash = $("#appHash").value.trim()
    }
  }
  $("#vaultPass").value = $("#repeatPass").value = $("#appHash").value = $("#appId").value = ""
  step(locked ? "unlock" : "start", values)
}
$("#factor").onsubmit = (e) => {
  e.preventDefault()
  const password = $("#twoFactor").value
  $("#twoFactor").value = ""
  step("password", { password })
}
$("#cancel").onclick = async () => {
  generation++
  clearTimeout(timer)
  try {
    await showAccounts(await local("cancel"))
  } catch (e) {
    errorText(e.message)
  }
}
$("#profiles").onchange = (e) => {
  if (dirtyCount() && !confirm("Отменить несохранённые изменения?")) {
    e.target.value = activeProfile
    return
  }
  choose(e.target.value)
}
$("#add").onclick = () => {
  if (!dirtyCount() || confirm("Отменить несохранённые изменения?")) setup()
}
async function showSample(key, right) {
  try {
    const data = await local("sample", { chat: key, right })
    if (selected !== key) return
    $("#title").textContent = "Проверка чтения"
    $("#subtitle").textContent =
      "До пяти сообщений через сохранённые права. Они показаны только в этой панели"
    const root = $("#content")
    root.replaceChildren()
    for (const item of data.messages) {
      const row = element("div")
      row.append(
        element("strong", "", item.sender),
        element("p", "", item.text || (item.attachment ? "Вложение" : "Без текста")),
      )
      root.append(row)
    }
    if (!data.messages.length)
      root.append(element("p", "", "Доступ открыт, подходящих сообщений пока нет"))
    $("#confirm").hidden = true
    $("#modal").showModal()
  } catch (e) {
    notify(e.message, true)
  }
}
local("status")
  .then(showAccounts)
  .catch((e) => {
    $("#refreshPanel").hidden = false
    $("#auth").hidden = false
    $("#entry").hidden = true
    $("#intro").textContent = "Не удалось открыть локальную панель"
    errorText(e.message)
  })
