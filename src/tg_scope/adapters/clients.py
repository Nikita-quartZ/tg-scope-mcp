"""Настройки только сервера tg-scope в пользовательских файлах Codex и Claude Code."""

import asyncio
import json
import os
import stat
import tempfile
from collections.abc import Callable
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal

import tomlkit
from pydantic import Field, model_validator

from tg_scope.application.review import Plan
from tg_scope.domain.models import Conflict, Denied, Model, ModeRequest

GROUPS = {
    "listing": ("list_chats",),
    "reading": ("history", "search", "context", "updates", "read_media", "collect", "read_file"),
    "changes": ("request_access", "request_client_mode"),
}
type Group = Literal["listing", "reading", "changes"]
type Mode = Literal["ask", "allow", "deny"]


class Client(Model):
    client: Literal["codex", "claude"]


class ClientEdit(Client):
    version: str
    edits: dict[Group, Mode] = Field(min_length=1)
    confirmed: bool

    @model_validator(mode="after")
    def guarded(self) -> "ClientEdit":
        if not self.confirmed or self.edits.get("changes") == "allow":
            raise ValueError("Нужна проверка владельца")
        return self


def strings(items: Any) -> list[str]:
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        raise Denied
    return items


def codex(config: Any, edits: dict[Group, Mode]) -> dict[str, str]:
    server = config.get("mcp_servers", {}).get("tg-scope")
    if not server or server.get("enabled", True) is False:
        raise Denied
    tools = server.get("tools", {})
    blocked = set(strings(server.get("disabled_tools", [])))
    enabled = strings(server["enabled_tools"]) if "enabled_tools" in server else None
    result: dict[str, str] = {}
    for group, names in GROUPS.items():
        if group == "changes" and "--codex" in server.get("args", []):
            names = ("configure_codex",)
        modes = set()
        for name in names:
            restricted = enabled is not None and name not in enabled
            if group in edits:
                mode = edits[group]
                if mode == "deny":
                    blocked.add(name)
                else:
                    if restricted:
                        raise Denied
                    blocked.discard(name)
                    if "tools" not in server:
                        server["tools"] = tomlkit.table()
                    tools = server["tools"]
                    if name not in tools:
                        tools[name] = tomlkit.table()
                    tools[name]["approval_mode"] = "approve" if mode == "allow" else "prompt"
            raw = tools.get(name, {}).get(
                "approval_mode", server.get("default_tools_approval_mode", "auto")
            )
            current = {"prompt": "ask", "approve": "allow"}.get(raw, "inherit")
            if name in blocked or restricted:
                current = "deny"
            modes.add(current)
        result[group] = modes.pop() if len(modes) == 1 else "mixed"
    if edits:
        if blocked or "disabled_tools" in server:
            server["disabled_tools"] = sorted(blocked)
    return result


def claude(config: dict[str, Any], edits: dict[Group, Mode]) -> dict[str, str]:
    permissions = config.setdefault("permissions", {})
    if not isinstance(permissions, dict):
        raise Denied
    order = ("deny", "ask", "allow")
    for category in order:
        strings(permissions.get(category, []))

    def matches(category: str, tool: str) -> bool:
        for pattern in permissions.get(category, []):
            if pattern == "mcp__tg-scope":
                return True
            if category == "allow" and not pattern.startswith("mcp__tg-scope__"):
                continue
            if fnmatchcase(tool, pattern):
                return True
        return False

    result: dict[str, str] = {}
    for group, names in GROUPS.items():
        modes = set()
        for name in names:
            rule = "mcp__tg-scope__" + name
            if group in edits:
                for value in order:
                    if value in permissions:
                        permissions[value] = [r for r in permissions[value] if r != rule]
                permissions.setdefault(edits[group], []).append(rule)
            current = next(
                (k for k in order if matches(k, rule)),
                "inherit",
            )
            if group in edits and current != edits[group]:
                raise Denied
            modes.add(current)
        result[group] = modes.pop() if len(modes) == 1 else "mixed"
    return result


class ClientSettings:
    def __init__(
        self, home: Path, *, codex_home: Path | None = None, claude_home: Path | None = None
    ):
        self.lock = asyncio.Lock()
        self.paths = {
            "codex": (codex_home or home / ".codex") / "config.toml",
            "claude": (claude_home or home / ".claude") / "settings.json",
        }

    @classmethod
    def local(cls) -> "ClientSettings":
        home = Path.home()
        return cls(
            home,
            codex_home=Path(os.environ.get("CODEX_HOME") or home / ".codex"),
            claude_home=Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude"),
        )

    def codex_media_ready(self) -> bool:
        return self.codex_tool_ready("read_media")

    def codex_tool_ready(self, name: str) -> bool:
        """Старые запреты и запросы подтверждения действуют до обновления группы чтения"""
        path = self.paths["codex"]
        if not path.exists():
            return True
        try:
            self.version(path)
            server = tomlkit.parse(path.read_text()).get("mcp_servers", {}).get("tg-scope", {})
            blocked = set(strings(server.get("disabled_tools", [])))
            if name in blocked or not server.get("enabled", True):
                return False
            if "enabled_tools" in server:
                return name in strings(server["enabled_tools"])
            tools = server.get("tools", {})
            if name in tools:
                return True
            legacy = {"history", "search", "context", "updates"}
            if legacy & blocked:
                return False
            if server.get("default_tools_approval_mode") == "prompt":
                return True
            return not any(tools.get(old, {}).get("approval_mode") == "prompt" for old in legacy)
        except Exception:
            return False

    @staticmethod
    def version(path: Path) -> str:
        s = path.lstat()
        if (
            not stat.S_ISREG(s.st_mode)
            or s.st_uid != os.getuid()
            or s.st_mode & 0o022
            or s.st_nlink != 1
        ):
            raise Denied
        return f"{s.st_ino}.{s.st_mtime_ns}.{s.st_size}"

    async def plan(self, spec: ModeRequest) -> Plan:
        async with self.lock:
            state = await asyncio.to_thread(self.run, Client(client=spec.client))
        if not state["installed"] or state["modes"][spec.group] == spec.mode:
            raise Denied
        edit = ClientEdit(
            client=spec.client,
            version=state["version"],
            edits={spec.group: spec.mode},
            confirmed=True,
        )

        async def apply(valid: Callable[[], bool]) -> None:
            async with self.lock:
                if not valid():
                    raise Denied
                result = await asyncio.to_thread(self.run, edit, valid=valid)
                if not result["installed"]:
                    raise Denied

        return Plan(
            {
                "action": "configure",
                "client": spec.client,
                "group": spec.group,
                "previous": state["modes"][spec.group],
                "mode": spec.mode,
            },
            apply,
        )

    def run(self, query: Client, *, valid: Callable[[], bool] | None = None) -> dict[str, Any]:
        path = self.paths[query.client]
        if not path.is_absolute():
            raise Denied
        if not path.exists():
            return {"installed": False}
        version = self.version(path)
        edits: dict[Group, Mode] = {}
        if isinstance(query, ClientEdit):
            if version != query.version:
                raise Conflict
            edits = query.edits
        before = path.read_text()
        if query.client == "codex":
            doc = tomlkit.parse(before)
            modes = codex(doc, edits)
            output = tomlkit.dumps(doc)
            if edits and codex(tomlkit.parse(output), {}) != modes:
                raise Denied
        else:
            data = json.loads(before)
            modes = claude(data, edits)
            output = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        if edits and output != before:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=path.parent, delete=False
            ) as stream:
                temporary = Path(stream.name)
                try:
                    stream.write(output)
                    stream.flush()
                    os.fsync(stream.fileno())
                    if self.version(path) != version or path.read_text() != before:
                        raise Conflict
                    if valid is not None and not valid():
                        raise Denied
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
            version = self.version(path)
        return {"installed": True, "modes": modes, "version": version}
