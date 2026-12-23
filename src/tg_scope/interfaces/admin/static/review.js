"use strict"
const $ = (s) => document.querySelector(s)
const token = location.hash.slice(1)
history.replaceState(null, "", "/review.html")
let timer,
  frames = false,
  clientName,
  finished = false
async function request(route, data = {}) {
  const response = await fetch("/api/" + route, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
    body: JSON.stringify(data),
    credentials: "omit",
    redirect: "error",
  })
  if (!response.ok) throw Error()
  return response.json()
}
function end(text, detail = "Эту вкладку можно закрыть") {
  clearInterval(timer)
  finished = true
  $("#question").textContent = text
  $("#outcome").textContent = detail
  $("#request").hidden = true
  $("#profile").textContent = $("#chat").textContent = ""
}
function expired() {
  end(
    "Запрос недействителен",
    "Возможно, время вышло, клиент отключился или доступ уже изменился. Проверь настройки в TG Scope",
  )
}
async function decide(approve) {
  if (finished) return
  clearInterval(timer)
  $("#approve").disabled = $("#decline").disabled = true
  try {
    const result = await request("decide", { approve })
    if (result.approved) {
      if (frames) return end("Передача кадров разрешена", "Только для этого фрагмента и запроса")
      if (clientName)
        end("Правило сохранено", "Перезапусти " + clientName + ", чтобы применить его")
      else end("Доступ изменён")
      if ("BroadcastChannel" in window) {
        const channel = new BroadcastChannel("tg-scope-access")
        channel.postMessage(clientName ? "client-updated" : "updated")
        channel.close()
      }
    } else end("Запрос отклонён", "Права не изменились. Эту вкладку можно закрыть")
  } catch {
    expired()
  }
}
function showMode(data) {
  const labels = {
    inherit: "Как в клиенте",
    mixed: "Разные правила",
    allow: "Разрешить",
    ask: "Спрашивать",
    deny: "Блокировать",
  }
  const reading = data.group === "reading"
  clientName = data.client === "codex" ? "Codex" : "Claude Code"
  $("#question").textContent = "Изменить правило в " + clientName + "?"
  $("#firstLabel").textContent = "Действие"
  $("#secondLabel").textContent = "Режим"
  $("#profile").textContent = reading ? "Чтение сообщений" : "Список чатов"
  $("#chat").textContent = labels[data.previous] + " → " + labels[data.mode]
  const what = reading ? "историю, поиск, контекст и обновления" : "список разрешённых чатов"
  $("#scope").textContent = {
    allow: "Клиент сможет запрашивать " + what + " без подтверждения",
    ask: "Клиент будет запрашивать подтверждение на " + what + " с учётом его общих настроек",
    deny: "Клиент заблокирует запросы на " + what,
  }[data.mode]
  $("#effect").textContent =
    "Правило сохранится в " +
    (data.client === "codex" ? "config.toml" : "settings.json") +
    " для сервера tg-scope во всех проектах. Перезапусти клиент после сохранения. Права на чаты не изменятся"
  $("#consent").hidden = true
  $("#approve").textContent = "Сохранить в " + clientName
}
function identifyChat(data) {
  $("#profile").textContent = data.profile
  $("#chat").textContent = data.chat
  const label = {
    user: "Личный чат",
    group: data.web ? "Группа или канал" : "Группа",
    channel: "Канал",
  }
  $("#identity").hidden = false
  $("#identity").textContent = label[data.kind] + " · Telegram ID " + data.peer_id
}
function showFrames(data) {
  frames = true
  identifyChat(data)
  $("#question").textContent = "Передать ИИ кадры из видео?"
  $("#approve").textContent = "Передать один раз"
  $("#scope").textContent =
    "Сообщение №" + data.message_id + " · до 60 секунд с отметки " + data.start_seconds + " с"
  $("#effect").textContent =
    "До четырёх кадров могут попасть к провайдеру модели. Личные данные и надписи на изображениях не скрываются"
  $("#consent").textContent = "Если отклонить, ИИ получит только расшифровку и сведения о записи"
}
function showChat(data) {
  const grant = data.action === "grant"
  $("#question").textContent = grant ? "Разрешить ИИ читать чат?" : "Закрыть ИИ доступ к чату?"
  $("#approve").textContent = grant ? "Разрешить чтение" : "Закрыть доступ"
  identifyChat(data)
  $("#scope").textContent = grant
    ? data.web
      ? "ИИ сможет читать загруженные сообщения, искать по ним и смотреть контекст до отзыва доступа. Telegram Web может отметить чат прочитанным"
      : "ИИ сможет читать историю и новые сообщения, искать по ним и смотреть контекст до отзыва доступа"
    : "Новые запросы к чату будут заблокированы. Уже полученные сообщения останутся у клиентов"
  $("#effect").textContent = "Изменение затронет все клиенты, подключённые к этой службе TG Scope"
  $("#consent").hidden = !grant
}
async function show() {
  const data = await request("review")
  if (data.action === "configure") showMode(data)
  else if (data.action === "frames") showFrames(data)
  else if (["grant", "revoke"].includes(data.action)) showChat(data)
  else throw Error()
  const deadline = performance.now() + data.seconds * 1000
  const tick = () => {
    const left = Math.ceil((deadline - performance.now()) / 1000)
    if (left <= 0) {
      expired()
      return
    }
    $("#time").textContent = "Автоматический отказ через " + left + " с"
  }
  $("#approve").onclick = () => decide(true)
  $("#decline").onclick = () => decide(false)
  $("#request").hidden = false
  $("#decline").focus()
  timer = setInterval(tick, 300)
  tick()
}
show().catch(expired)
