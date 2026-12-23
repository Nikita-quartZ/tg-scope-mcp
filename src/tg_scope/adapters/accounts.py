"""Вход владельца. Методы управления не регистрируются в MCP."""

import asyncio
import secrets
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import Any

import segno
from pydantic import Field
from telethon import errors

from tg_scope.adapters.telegram import client_for, connected
from tg_scope.adapters.vault import Account, Vault
from tg_scope.adapters.web import WebAccounts, WebError
from tg_scope.application.owner import Owner
from tg_scope.application.profiles import Profile, Profiles
from tg_scope.application.reading import Reading, clean
from tg_scope.domain.models import Denied, Model


class ProfileName(Model):
    label: str = Field(min_length=1, max_length=38)


class Start(ProfileName):
    api_id: int | None = Field(default=None, gt=0, lt=2**31)
    api_hash: str | None = Field(default=None, pattern="^[a-fA-F0-9]{32}$", repr=False)
    password: str | None = Field(default=None, min_length=12, max_length=256, repr=False)


class Secret(Model):
    password: str = Field(min_length=1, max_length=512, repr=False)


class LoginIssue(Exception):
    pass


class Accounts:
    def __init__(self, folder: Path, *, open_web: bool = False) -> None:
        self.open_web = open_web
        self.folder = folder
        self.primary = folder / "account.vault"
        self.profiles = Profiles()
        self.web = WebAccounts(folder, self.profiles)
        self.vaults: list[Vault] = []
        self.stack = AsyncExitStack()
        self.lock = asyncio.Lock()
        self.pending: Any = None
        self.task: asyncio.Task[Any] | None = None
        self.fields: Account | None = None
        self.password: str | None = None
        self.need_password = False
        self.failed: list[str] = []
        self.closed = False
        self._opening: asyncio.Task[dict[str, Any]] | None = None
        self._expiry: asyncio.Task[None] | None = None

    def status(self) -> dict[str, Any]:
        return {
            "locked": self.primary.exists() and not self.vaults,
            "known": bool(self.vaults),
            "failed": self.failed + self.web.failed,
            "webPending": self.web.pending is not None,
            "profiles": [
                {"key": p.key, "label": p.label, "identity": p.identity}
                for p in self.profiles.items.values()
            ],
        }

    async def attach(self, vault: Vault) -> None:
        account = vault.account
        async with AsyncExitStack() as opening:
            source = await opening.enter_async_context(connected(account))
            me = await source.client.get_me()
            if not me or me.id != account.owner:
                raise Denied
            identity = " ".join(n for n in [me.first_name, me.last_name] if n)
            if me.username:
                identity += f" · @{me.username}"
            self.profiles.register(
                Profile(
                    account.namespace,
                    account.label,
                    clean(identity, 100),
                    Owner(source, vault, False),
                    Reading(source, vault),
                )
            )

            self.stack.push_async_callback(opening.pop_all().aclose)

    async def unlock(self, password: str) -> dict[str, Any]:
        if self.vaults or not self.primary.exists():
            raise Denied
        paths = [self.primary, *sorted(self.folder.glob("profile-*.vault"))]
        try:
            stores = [await asyncio.to_thread(Vault.unlock, p, password) for p in paths]
        except Denied:
            raise LoginIssue("unlock") from None
        if len({s.account.owner for s in stores}) != len(stores):
            raise Denied
        self.vaults = stores
        for store in stores:
            try:
                async with asyncio.timeout(25):
                    await self.attach(store)
            except Exception:
                self.failed.append(store.account.label)
        return self.status()

    async def _expire(self, client: Any, delay: float = 180) -> None:
        await asyncio.sleep(delay)
        async with self.lock:
            if self.pending is client:
                await self.cancel()

    async def cancel(self) -> None:
        if self._expiry and self._expiry is not asyncio.current_task():
            self._expiry.cancel()
        self._expiry = None
        if self.task:
            self.task.cancel()
            with suppress(Exception, asyncio.CancelledError):
                await self.task
        self.task = None
        self.fields = None
        self.password = None
        self.need_password = False
        if self.pending:
            pending, self.pending = self.pending, None
            with suppress(Exception):
                async with asyncio.timeout(5):
                    await pending.disconnect()

    async def close(self) -> None:
        self.closed = True
        if self._opening:
            self._opening.cancel()
        async with self.lock:
            try:
                await self.cancel()
            finally:
                self.profiles.items.clear()
                self.vaults.clear()
                await self.stack.aclose()
                await self.web.close()

    async def start(self, form: Start) -> dict[str, Any]:
        if self.status()["locked"]:
            raise Denied
        label = clean(form.label, 38).strip()
        if (
            not label
            or any(s.account.label.casefold() == label.casefold() for s in self.vaults)
            or any(p.label.casefold() == label.casefold() for p in self.profiles.items.values())
        ):
            raise LoginIssue("label")
        await self.cancel()
        if self.vaults:
            app = self.vaults[0].account
            api_id, api_hash = app.api_id, app.api_hash
        elif form.api_id and form.api_hash and form.password:
            api_id, api_hash = form.api_id, form.api_hash
            self.password = form.password
        else:
            raise Denied
        self.fields = Account(
            api_id=api_id,
            api_hash=api_hash,
            owner=0,
            session="",
            label=label,
            namespace=secrets.token_hex(10),
        )
        self.pending = client_for(self.fields, login_updates=True)
        try:
            await self.pending.connect()
            self._expiry = asyncio.create_task(self._expire(self.pending))
            return await self.qr()
        except BaseException:
            await self.cancel()
            raise

    async def qr(self) -> dict[str, Any]:
        if not self.pending or self.need_password or (self.task and not self.task.done()):
            raise Denied
        qr = await self.pending.qr_login(ignored_ids=[v.account.owner for v in self.vaults])
        self.task = asyncio.create_task(qr.wait())
        return {"phase": "scan", "image": segno.make_qr(qr.url).png_data_uri(scale=6, border=4)}

    async def poll(self) -> dict[str, Any]:
        if self.need_password:
            return {"phase": "two_factor"}
        if not self.task:
            raise Denied
        if not self.task.done():
            return {"phase": "waiting"}
        try:
            try:
                self.task.result()
            except TimeoutError:
                return await self.qr()
            except errors.SessionPasswordNeededError:
                self.need_password = True
                return {"phase": "two_factor"}
            return await self.finish()
        except BaseException:
            await self.cancel()
            raise

    async def second_factor(self, password: str) -> dict[str, Any]:
        if not self.need_password or not self.pending:
            raise Denied
        try:
            await self.pending.sign_in(password=password)
        except errors.PasswordHashInvalidError:
            raise LoginIssue("password") from None
        except BaseException:
            await self.cancel()
            raise
        return await self.finish()

    async def finish(self) -> dict[str, Any]:
        if not self.fields or not self.pending:
            raise Denied
        try:
            me = await self.pending.get_me()
            if not me or me.bot:
                raise Denied
            if any(v.account.owner == me.id for v in self.vaults):
                raise LoginIssue("duplicate")
            account = self.fields.model_copy(
                update={"session": self.pending.session.save(), "owner": me.id}
            )
            if self.vaults:
                store = self.vaults[0].create_profile(account)
            elif self.password:
                store = Vault.create(self.primary, self.password, account)
            else:
                raise Denied
            self.vaults.append(store)
        finally:
            await self.cancel()
        try:
            async with asyncio.timeout(25):
                await self.attach(store)
        except Exception:
            self.failed.append(account.label)
            raise LoginIssue("reconnect") from None
        return self.status() | {"phase": "done", "active": account.namespace}

    async def auth(self, route: str, raw: bytearray) -> dict[str, Any]:
        if self.closed:
            raise Denied
        if route == "status":
            launch, self.open_web = self.open_web, False
            if launch and not (
                self.primary.exists() or self.profiles.items or self.web.pending or self.web.failed
            ):
                return self.status() | {"openWeb": True}
            return self.status()
        if route == "cancel" and self._opening:
            self._opening.cancel()
        async with self.lock:
            if self.closed:
                raise Denied
            try:
                if route == "web-start":
                    if self.pending:
                        raise Denied
                    await self.web.begin(ProfileName.model_validate_json(raw).label)
                    return {"phase": "web"}
                if route == "web-poll":
                    key = await self.web.poll()
                    if key is None:
                        return {"phase": "web"}
                    return self.status() | {"active": key, "phase": "done"}
                if route == "unlock":
                    return await self.unlock(Secret.model_validate_json(raw).password)
                if route == "cancel":
                    await self.web.cancel()
                    await self.cancel()
                    return self.status()
                if route == "start":
                    if self.web.pending:
                        raise Denied
                    self._opening = asyncio.create_task(self.start(Start.model_validate_json(raw)))
                    try:
                        async with asyncio.timeout(25):
                            return await self._opening
                    except asyncio.CancelledError:
                        current = asyncio.current_task()
                        if current and current.cancelling():
                            raise
                        raise LoginIssue("cancelled") from None
                    finally:
                        self._opening = None
                async with asyncio.timeout(45):
                    if route == "poll":
                        return await self.poll()
                    if route == "password":
                        return await self.second_factor(Secret.model_validate_json(raw).password)
            except WebError as exc:
                raise LoginIssue(str(exc)) from None
            except errors.ApiIdInvalidError:
                raise LoginIssue("api") from None
            except errors.FloodWaitError:
                raise LoginIssue("limit") from None
            raise Denied
