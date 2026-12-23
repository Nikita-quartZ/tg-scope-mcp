"use strict"
const groups = {
  listing: ["list_chats"],
  reading: ["history", "search", "context", "updates"],
  changes: ["request_access", "request_client_mode"],
}
const labels = {
  inherit: "Как в клиенте",
  mixed: "Разные правила",
  allow: "Разрешить",
  ask: "Спрашивать",
  deny: "Блокировать",
}
let client = "codex",
  config,
  sequence = 0
const clientName = () => (client === "codex" ? "Codex" : "Claude Code")
function lockSettings(value) {
  for (const control of document.querySelectorAll("#preferences select,#preferences [data-client]"))
    control.disabled = value
  $("#clientApply").disabled = value
}
function edits() {
  return Object.fromEntries(
    Object.keys(groups)
      .filter((k) => $("#" + k).value !== config.modes[k])
      .map((k) => [k, $("#" + k).value]),
  )
}
function updateChoices() {
  if (!config) return
  if (config.installed) {
    $("#clientApply").disabled = !Object.keys(edits()).length
  } else {
    const permissions = { allow: [], ask: [], deny: [] }
    for (const [group, tools] of Object.entries(groups)) {
      for (const tool of tools) permissions[$("#" + group).value].push("mcp__tg-scope__" + tool)
    }
    $("#snippet").value = JSON.stringify({ permissions }, null, 2)
  }
}
async function selectClient(name) {
  const current = ++sequence
  client = name
  config = null
  $("#clientResult").textContent = "Загружаем настройки…"
  $("#rules").hidden = $("#snippet").hidden = $("#clientApply").hidden = true
  $("#nativeHint").textContent = ""
  for (const button of document.querySelectorAll("[data-client]"))
    button.setAttribute("aria-pressed", String(button.dataset.client === name))
  lockSettings(true)
  try {
    const data = await local("client-config", { client: name })
    if (current !== sequence) return
    if (!data.installed && name === "codex") {
      $("#clientResult").textContent = "Добавь сервер tg-scope в Codex и открой настройки снова"
      return
    }
    config = data.installed
      ? data
      : { installed: false, modes: { listing: "ask", reading: "ask", changes: "ask" } }
    for (const k of Object.keys(groups)) {
      const currentMode = config.modes[k]
      const select = $("#" + k)
      const modes = k === "changes" ? ["ask", "deny"] : ["allow", "ask", "deny"]
      if (!modes.includes(currentMode)) modes.unshift(currentMode)
      select.replaceChildren(
        ...modes.map((m) => {
          const option = new Option(
            k === "changes" && m === "allow" ? "Через TG Scope" : labels[m],
            m,
          )
          option.disabled = m === "mixed" || m === "inherit" || (k === "changes" && m === "allow")
          return option
        }),
      )
      select.value = currentMode
      select.onchange = () => {
        $("#clientResult").textContent = ""
        updateChoices()
      }
    }
    $("#clientResult").textContent = ""
    $("#rules").hidden = false
    $("#nativeHint").textContent = !data.installed
      ? "Claude Code пока не настроен. Скопируй нужные правила в раздел permissions файла ~/.claude/settings.json после подключения сервера tg-scope"
      : name === "codex"
        ? "Запись в ~/.codex/config.toml. Перезапусти Codex, чтобы применить правила. Показ запросов зависит от режима подтверждений в клиенте"
        : "Запись в ~/.claude/settings.json. Другие правила и режим запуска Claude Code могут влиять на подтверждения"
    $("#snippet").hidden = data.installed
    $("#clientApply").hidden = !data.installed
    $("#clientApply").textContent = "Сохранить в " + clientName()
  } catch (e) {
    if (current === sequence) {
      $("#clientResult").textContent = $("#preferences").classList.contains("standalone")
        ? "Проверь подключение сервера и доступ к файлу. Если окно открыто больше 30 минут, запусти настройки заново"
        : "Не удалось прочитать настройки. Проверь подключение сервера и доступ к файлу"
    }
  } finally {
    if (current === sequence) {
      lockSettings(false)
      updateChoices()
    }
  }
}
$("#clients").onclick = () => {
  $("#preferences").showModal()
  selectClient("codex")
}
$("#clientClose").onclick = () => $("#preferences").close()
for (const button of document.querySelectorAll("[data-client]"))
  button.onclick = () => selectClient(button.dataset.client)
$("#clientApply").onclick = async () => {
  if (!config?.installed || !Object.keys(edits()).length) return
  const current = sequence
  lockSettings(true)
  try {
    const value = await local("client-save", {
      client,
      version: config.version,
      confirmed: true,
      edits: edits(),
    })
    if (current !== sequence) return
    if (!value.installed) throw Error()
    config = value
    await selectClient(client)
    $("#clientResult").textContent = "Правила сохранены. Перезапусти " + clientName()
  } catch {
    if (current === sequence)
      $("#clientResult").textContent =
        "Не удалось сохранить. Проверь настройки клиента и открой это окно заново"
  } finally {
    if (current === sequence) {
      lockSettings(false)
      updateChoices()
    }
  }
}
if ("BroadcastChannel" in window) {
  const changesChannel = new BroadcastChannel("tg-scope-access")
  changesChannel.onmessage = ({ data }) => {
    if (data === "client-updated") {
      if ($("#preferences").open && config?.installed) {
        if (Object.keys(edits()).length) {
          $("#clientResult").textContent =
            "Правила изменились в другой вкладке. Открой настройки заново"
          $("#clientApply").disabled = true
        } else selectClient(client)
      }
      return
    }
    if ($("main").hidden) return
    if (dirtyCount() || busy || $("#modal").open)
      notify("Доступ изменён в другой вкладке. Обнови список чатов", true)
    else api("view")
  }
}
