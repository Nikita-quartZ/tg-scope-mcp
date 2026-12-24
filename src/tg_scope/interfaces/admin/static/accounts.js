"use strict"
let webMode = true,
  activeProfile = "",
  accountState,
  timer,
  generation = 0
const errors = {
  browser:
    "Не удалось открыть Telegram Web. Проверь, установлен ли Google Chrome, и повтори попытку",
  closed: "Окно Telegram закрыто. Нажми «Назад», чтобы повторить вход",
  pending: "Вход уже начат. Подтверди его в Chrome",
  expired: "Не удалось восстановить вход в Telegram Web. Подключи аккаунт заново",
  origin: "Ожидалось официальное окно Telegram Web",
  label: "Выбери другое название аккаунта",
  api: "Telegram отклонил ключи. Проверь API ID и API hash",
  unlock: "Неверный пароль хранилища или повреждён файл",
  password: "Проверь облачный пароль Telegram",
  duplicate: "Этот аккаунт уже подключён",
  identity: "Не удалось проверить владельца Telegram. Проверь аккаунт и войди заново",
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
    report("Нет связи с панелью. Запусти TG Scope заново или открой панель из строки меню Mac", true)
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
function setup(useWeb = true) {
  resetThread()
  generation++
  clearTimeout(timer)
  errorText()
  const locked = accountState.locked,
    known = accountState.known
  $(".logo").title = "Telegram"
  $("#auth").hidden = false
  $("main").hidden = $("#profiles").hidden = $("#add").hidden = true
  $("#entry").hidden = false
  $("#factor").hidden = $("#scan").hidden = true
  $("#qr").removeAttribute("src")
  $("#entry").reset()
  webMode = useWeb
  $("#webWait").hidden = true
  $("#webHelp").hidden = !webMode
  $("#switchMode").hidden = false
  $("#switchMode").textContent = webMode ? "Войти через Telegram API" : "Войти по QR без ключей"
  $("#authTitle").textContent = webMode
    ? accountState.profiles.length
      ? "Добавь аккаунт"
      : "Подключи Telegram"
    : locked
      ? "Открой хранилище"
      : "Вход через Telegram API"
  $("#intro").textContent = webMode
    ? "Каждый аккаунт откроется в отдельном профиле Chrome"
    : locked
      ? "Введи пароль хранилища для аккаунтов Telegram API"
      : known
        ? "Подтверди вход с телефона"
        : "Для этого способа нужны ключи приложения"
  $("#cancel").hidden = !accountState.profiles?.length
  fields(webMode || !locked, "#aliasLabel")
  fields(!webMode && !known && !locked, "#keys")
  fields(!webMode && !known, "#vaultFields")
  fields(!webMode && !locked && !known, "#repeatLabel")
  $("#passLabel").textContent = locked
    ? "Пароль хранилища TG Scope"
    : "Создай пароль хранилища TG Scope"
  $("#begin").textContent = webMode
    ? "Открыть QR-код в Telegram"
    : locked
      ? "Открыть аккаунты"
      : "Показать QR-код"
  $("#alias").value = accountState.profiles.length ? "" : "Основной"
  $("#securityText").textContent = webMode
    ? "Сессия останется в отдельном профиле Chrome на этом Mac. Все чаты закрыты для ИИ до твоего разрешения"
    : "Сессия Telegram API хранится в зашифрованном файле. Все чаты изначально закрыты"
}
$("#switchMode").onclick = () => setup(!webMode)
function waitForWeb() {
  $("#auth").hidden = false
  $("main").hidden =
    $("#entry").hidden =
    $("#factor").hidden =
    $("#scan").hidden =
    $("#switchMode").hidden =
      true
  $("#profiles").hidden = $("#add").hidden = true
  $(".logo").title = "Telegram Web"
  $("#webWait").hidden = $("#cancel").hidden = false
  $("#securityText").textContent =
    "Для входа используй только окно Telegram Web. Не пересылай QR-код другим людям"
  $("#authTitle").textContent = "Отсканируй QR-код"
  $("#intro").textContent =
    "На телефоне выбери аккаунт Telegram и открой Настройки → Устройства → Подключить устройство"
  $("#waiting").textContent = "Ждём подтверждения в Telegram…"
  timer = setTimeout(() => step("web-poll"), 1400)
}
async function choose(key) {
  activeProfile = key
  $("#profiles").value = key
  $("#filter").value = ""
  onlyAllowed = false
  state = draft = selected = undefined
  resetThread()
  $("#webNotice").hidden = true
  $("#all span").textContent = $("#allowed span").textContent = ""
  $("#all").setAttribute("aria-pressed", "true")
  $("#allowed").setAttribute("aria-pressed", "false")
  $("#list").replaceChildren(element("p", "loading", "Загружаем чаты…"))
  $("#details").replaceChildren(element("p", "loading", "Получаем список диалогов из Telegram…"))
  $(".workspace").classList.remove("detail", "rights")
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
  if (data.clientsOnly) {
    document.title = "TG Scope · Клиенты MCP"
    $(".account").hidden = true
    $(".logo").title = "Настройки MCP"
    $("#clientClose").hidden = true
    $("#preferences").classList.add("standalone")
    $("#preferences").show()
    await selectClient("codex")
    return
  }
  if (data.webPending) {
    waitForWeb()
    return
  }
  if (!data.demo && !data.profiles?.length) {
    setup(!data.locked)
    if (data.openWeb && !data.failed?.length) $("#entry").requestSubmit()
    if (data.failed?.length)
      errorText(
        "Не удалось подтвердить сеанс Telegram. Выбор чатов сохранён, чтение приостановлено. Проверь сеть и перезапусти панель. Для другого аккаунта добавь новый профиль",
      )
    return
  }
  $("#qr").removeAttribute("src")
  $("#auth").hidden = true
  $("main").hidden = false
  $("#profiles").hidden = $("#add").hidden = Boolean(data.demo)
  $("#profiles").replaceChildren(
    ...(data.profiles || []).map(
      (p) =>
        new Option(p.identity === "Telegram Web" ? p.label : p.label + " · " + p.identity, p.key),
    ),
  )
  await choose(data.active || activeProfile || data.profiles?.[0]?.key || "")
}
async function step(route, payload = {}) {
  const current = generation
  errorText()
  $("#switchMode").disabled = true
  $("#entry").inert = $("#factor").inert = true
  try {
    const data = await local(route, payload)
    if (generation !== current) return
    if (data.phase === "web") {
      waitForWeb()
      return
    }
    if (data.phase === "scan" || data.phase === "waiting") {
      $("#switchMode").hidden = true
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
    if (generation !== current) return
    if (route === "web-poll") {
      $("#webWait").hidden = true
      $("#intro").textContent = "Нажми «Назад», чтобы повторить вход"
    }
    if (route === "poll") {
      $("#qr").removeAttribute("src")
      $("#scan").hidden = true
      $("#authTitle").textContent = "Подключение прервано"
      $("#intro").textContent = "Вернись назад, чтобы повторить вход"
    }
    errorText(e.message)
  } finally {
    $("#switchMode").disabled = false
    $("#entry").inert = $("#factor").inert = false
  }
}
$("#entry").onsubmit = (e) => {
  e.preventDefault()
  if (webMode) {
    $("#begin").textContent = "Открываем Telegram…"
    step("web-start", { label: $("#alias").value.trim() }).finally(() => {
      $("#begin").textContent = "Открыть QR-код в Telegram"
    })
    return
  }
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
async function showSample(key) {
  const profile = activeProfile
  const btn = $(".sample")
  btn.disabled = true
  btn.textContent = "Загружаем сообщения…"
  try {
    const data = await local("sample", { chat: key })
    if (
      selected !== key ||
      activeProfile !== profile ||
      dirtyCount() ||
      $("main").hidden ||
      $("#modal").open
    )
      return
    $("#viewModes").hidden = true
    $("#title").textContent = "Проверка чтения"
    $("#subtitle").textContent =
      "Так ИИ получит до пяти сообщений после проверки на пароли и коды. Этот просмотр доступен только тебе"
    const root = $("#content")
    root.replaceChildren()
    for (const item of data.messages) {
      const row = element("div")
      row.append(
        element("strong", "", item.redacted ? "Защита данных" : item.sender),
        element("p", "", item.text || (item.attachment ? "Вложение" : "Без текста")),
      )
      root.append(row)
    }
    if (!data.messages.length)
      root.append(element("p", "", "Доступ открыт, подходящих сообщений пока нет"))
    $("#confirm").hidden = true
    $("#modal").showModal()
  } catch (e) {
    if (selected === key && profile === activeProfile) notify(e.message, true)
  } finally {
    btn.disabled = false
    btn.textContent = "Проверить чтение"
  }
}
document.addEventListener("DOMContentLoaded", () =>
  local("status")
    .then(showAccounts)
    .catch((e) => {
      $("#refreshPanel").hidden = false
      $("#auth").hidden = false
      $("#entry").hidden = true
      $("#intro").textContent = "Не удалось открыть локальную панель"
      errorText(e.message)
    }),
)
