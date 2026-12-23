"""Форма в самом Codex. У инструмента нет параметров, которые могла бы заполнить модель."""

import asyncio
import logging
from typing import Any

from mcp.server.fastmcp import Context
from mcp.server.session import ServerSession

from tg_scope.adapters.clients import Client, ClientEdit, ClientSettings, Group, Mode

OPTIONS: dict[str, Mode] = {"Разрешить сразу": "allow", "Спрашивать": "ask", "Блокировать": "deny"}
KEEP = "Без изменений"
LABELS: dict[str, str] = {
    **{mode: label for label, mode in OPTIONS.items()},
    "inherit": "Как в Codex",
    "mixed": "Разные правила",
}
FIELDS: dict[Group, str] = {"listing": "Список разрешённых чатов", "reading": "Чтение сообщений"}


async def preferences(
    context: Context[ServerSession, Any, Any], settings: ClientSettings
) -> dict[str, Any]:
    client = context.session.client_params
    if client is None or client.clientInfo.name != "codex-mcp-client":
        return {"status": "unavailable"}
    forms = client.capabilities.elicitation
    if forms is None or (forms.form is None and forms.url is not None):
        return {"status": "form_unavailable"}
    try:
        state = await asyncio.to_thread(settings.run, Client(client="codex"))
        if not state["installed"] or state["modes"]["changes"] == "deny":
            return {"status": "unavailable"}
        props = {
            group: {
                "type": "string",
                "title": title + " · сейчас «" + LABELS[state["modes"][group]] + "»",
                "enum": [KEEP, *OPTIONS],
            }
            for group, title in FIELDS.items()
        }
        async with asyncio.timeout(50):
            choice = await context.session.elicit_form(
                "Настроить TG Scope для Codex? Выбери правила и подтверди сохранение. "
                "Чтение включает историю, поиск, контекст, обновления и разбор записей. "
                "Правила применятся во всех проектах после перезапуска Codex. "
                "Аккаунты и чаты выбираются в TG Scope и останутся без изменений",
                {"type": "object", "properties": props, "required": list(FIELDS)},
                context.request_id,
            )
        values = choice.content or {}
        if choice.action != "accept" or set(values) != set(FIELDS):
            return {"status": "not_approved"}
        edits: dict[Group, Mode] = {}
        for group in FIELDS:
            value = values[group]
            if value == KEEP:
                continue
            if not isinstance(value, str) or value not in OPTIONS:
                return {"status": "not_approved"}
            if OPTIONS[value] != state["modes"][group]:
                edits[group] = OPTIONS[value]
        if not edits:
            return {"status": "unchanged"}
        query = ClientEdit(client="codex", edits=edits, version=state["version"], confirmed=True)
        async with settings.lock:
            result = await asyncio.to_thread(settings.run, query)
        if result["installed"]:
            return {"status": "saved", "restart_codex": True, "changes": edits}
    except TimeoutError:
        return {"status": "not_approved"}
    except Exception as exc:
        logging.getLogger(__name__).debug("Сбой настройки Codex (%s)", type(exc).__name__)
    return {"status": "unavailable"}
