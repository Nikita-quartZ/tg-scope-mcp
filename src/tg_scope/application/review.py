"""MCP может только запросить изменение. Решение принимает владелец в отдельной вкладке."""

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Literal

from tg_scope.application.owner import Change, Owner
from tg_scope.application.privacy import safe_label
from tg_scope.application.profiles import Profiles
from tg_scope.domain.models import AccessRequest, Chat, Denied, Model, ModeRequest, ReadMedia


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
        previous = self.target(owner, spec) if owner.chats else None
        if not owner.demo or previous is None:
            async with asyncio.timeout(12):
                await owner.view()
        chat = self.target(owner, spec)
        if previous and (previous.key, previous.peer_id) != (chat.key, chat.peer_id):
            raise Denied
        if spec.action == "grant" and chat.key not in owner.chats:
            raise Denied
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
            grants.update(dict.fromkeys(owner.deferred(), "read"))
            if spec.action == "grant":
                grants[chat.key] = "read"
            else:
                del grants[chat.key]
            await owner.change(
                Change(revision=revision, grants=grants, confirmed=True),
                valid=lambda: valid() and unchanged(),
            )

        return Plan(
            {
                "chat": safe_label(chat.title, 100),
                "profile": safe_label(profile, 38),
                "action": spec.action,
                "web": owner.web,
                "kind": chat.kind,
                "peer_id": str(chat.peer_id),
            },
            apply,
        )

    async def approve_frames(self, query: ReadMedia, chat: Chat, valid: Callable[[], bool]) -> bool:
        # План формируется в службе для одного уже загруженного отрезка и не входит в Packet
        if not query.include_frames or not valid() or query.chat != chat.key:
            return False
        profiles = self.source
        if isinstance(profiles, Owner):
            if not profiles.demo:
                return False
            owner, label = profiles, "Демо"

            def attached() -> bool:
                return True
        else:
            matches = [
                p for p in profiles.items.values() if chat.key in p.reading.policies.load().grants
            ]
            if len(matches) != 1:
                return False
            profile = matches[0]
            owner, label = profile.owner, profile.label

            def attached() -> bool:
                return profiles.items.get(profile.key) is profile

        policy = owner.policies.load()
        grant = policy.grants.get(chat.key)
        if not grant or grant.chat != chat or grant.rights != "read":
            return False

        async def apply(current: Callable[[], bool]) -> None:
            if not current() or not attached() or not valid() or owner.policies.load() != policy:
                raise Denied

        details = {
            "action": "frames",
            "web": owner.web,
            "profile": safe_label(label, 38),
            "chat": safe_label(chat.title, 100),
            "kind": chat.kind,
            "peer_id": str(chat.peer_id),
            "message_id": query.message_id,
            "start_seconds": query.start_seconds,
            "revision": policy.revision,
        }
        return bool((await self.request(Plan(details, apply)))["status"] == "approved")

    async def request(self, spec: AccessRequest | ModeRequest | Plan) -> dict[str, Any]:
        denied = {"status": "not_approved"}
        if self.open is None or self.lock.locked() or monotonic() < self.next:
            return denied
        async with self.lock:
            self.next = monotonic() + self.cooldown
            try:
                lifetime = self.lifetime
                if isinstance(spec, Plan):
                    plan = spec
                    lifetime = min(lifetime, 30)
                elif isinstance(spec, ModeRequest):
                    if self.plan_mode is None:
                        return denied
                    plan = await self.plan_mode(spec)
                else:
                    plan = await self.plan_chat(spec)
                task = Pending(
                    plan,
                    monotonic() + lifetime,
                    asyncio.get_running_loop().create_future(),
                )
                self.pending = task
                async with asyncio.timeout(lifetime):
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
                self.next = monotonic() + self.cooldown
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
