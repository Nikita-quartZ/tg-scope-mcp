"""MCP может только запросить изменение. Решение принимает владелец в отдельной вкладке."""

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Literal

from tg_scope.application.owner import Change, Owner
from tg_scope.application.profiles import Profiles
from tg_scope.domain.models import AccessRequest, Chat, Denied, Model, ModeRequest


class Decision(Model):
    approve: bool


@dataclass(frozen=True)
class Plan:
    details: dict[str, Any]
    apply: Callable[[Callable[[], bool]], Awaitable[None]]


@dataclass
class Pending:
    plan: Plan
    deadline: float
    result: asyncio.Future[bool]
    opened: asyncio.Event = field(default_factory=asyncio.Event)
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)


class Reviews:
    def __init__(self, source: Owner | Profiles, *, lifetime: float = 45, cooldown: float = 5):
        self.source = source
        self.lifetime = lifetime
        self.cooldown = cooldown
        self.open: Callable[[str], Awaitable[bool]] | None = None
        self.plan_mode: Callable[[ModeRequest], Awaitable[Plan]] | None = None
        self.pending: Pending | None = None
        self.next = 0.0
        self.lock = asyncio.Lock()

    def resolve(self, spec: AccessRequest) -> tuple[str, Owner]:
        if isinstance(self.source, Owner):
            if not self.source.demo or spec.profile not in (None, "Демо"):
                raise Denied
            return "Демо", self.source
        matches = [
            p for p in self.source.items.values() if spec.profile is None or p.label == spec.profile
        ]
        if len(matches) != 1:
            raise Denied
        return matches[0].label, matches[0].owner

    def target(self, owner: Owner, spec: AccessRequest) -> Chat:
        policy = owner.policies.load()
        chats = dict(owner.chats)
        if spec.action == "revoke":
            for key, g in policy.grants.items():
                chats.setdefault(key, g.chat)
        matches = [c for c in chats.values() if c.title == spec.chat and c.peer_id != 777000]
        if len(matches) != 1:
            raise Denied
        chat = matches[0]
        old = policy.grants.get(chat.key)
        if (spec.action == "revoke" and not old) or (
            spec.action == "grant" and old and old.rights == "read"
        ):
            raise Denied
        return chat

    async def plan_chat(self, spec: AccessRequest) -> Plan:
        profile, owner = self.resolve(spec)
        if not owner.chats:
            async with asyncio.timeout(7):
                await owner.view()
        chat = self.target(owner, spec)
        revision = owner.policies.load().revision

        def unchanged() -> bool:
            label, current = self.resolve(spec)
            return current is owner and label == profile and self.target(owner, spec) == chat

        async def apply(valid: Callable[[], bool]) -> None:
            policy = owner.policies.load()
            if policy.revision != revision or not unchanged():
                raise Denied
            grants: dict[str, Literal["read", "legacy"]] = {
                k: "read" if g.rights == "read" else "legacy" for k, g in policy.grants.items()
            }
            if spec.action == "grant":
                grants[chat.key] = "read"
            else:
                del grants[chat.key]
            await owner.change(
                Change(revision=revision, grants=grants, confirmed=True),
                valid=lambda: valid() and unchanged(),
            )

        return Plan(
            {"chat": chat.title, "profile": profile, "action": spec.action, "web": owner.web},
            apply,
        )

    async def request(self, spec: AccessRequest | ModeRequest) -> dict[str, Any]:
        denied = {"status": "not_approved"}
        if self.open is None or self.lock.locked() or monotonic() < self.next:
            return denied
        async with self.lock:
            self.next = monotonic() + self.cooldown
            try:
                if isinstance(spec, ModeRequest):
                    if self.plan_mode is None:
                        return denied
                    plan = await self.plan_mode(spec)
                else:
                    plan = await self.plan_chat(spec)
                task = Pending(
                    plan,
                    monotonic() + self.lifetime,
                    asyncio.get_running_loop().create_future(),
                )
                self.pending = task
                async with asyncio.timeout(self.lifetime):
                    if not await self.open(task.token):
                        return denied
                    task.opened.set()
                    if await task.result:
                        return {"status": "approved", "action": plan.details["action"]}
            except Exception:
                return denied
            finally:
                if self.pending is not None:
                    self.pending.opened.set()
                self.pending = None
        return denied

    def verify(self, header: bytes) -> Pending:
        task = self.pending
        if (
            task is None
            or task.result.done()
            or monotonic() >= task.deadline
            or not secrets.compare_digest(header, ("Bearer " + task.token).encode())
        ):
            raise Denied
        return task

    def info(self, header: bytes) -> dict[str, Any]:
        task = self.verify(header)
        return {
            **task.plan.details,
            "seconds": max(0, int(task.deadline - monotonic())),
        }

    async def decide(self, header: bytes, decision: Decision) -> bool:
        await self.verify(header).opened.wait()
        task = self.verify(header)
        # Одноразовая ссылка. Ни её ключ, ни решение не приходят через MCP
        task.token = secrets.token_urlsafe(32)
        applied = False
        try:
            if decision.approve:

                def valid() -> bool:
                    return (
                        self.pending is task
                        and not task.result.done()
                        and monotonic() < task.deadline
                    )

                await task.plan.apply(valid)
                applied = True
            return applied
        finally:
            if not task.result.done():
                task.result.set_result(applied)
