import asyncio
import os
import secrets
import socket
import webbrowser
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import monotonic

import uvicorn
from pydantic import Field, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from tg_scope.adapters.accounts import Accounts, LoginIssue
from tg_scope.adapters.clients import Client, ClientEdit, ClientSettings
from tg_scope.adapters.storage import read_private, write_private
from tg_scope.application.owner import Change, Conversation, Owner
from tg_scope.application.review import Decision, Reviews
from tg_scope.domain.models import Conflict, Denied, History, Model, ReadMedia, Updates

STATIC = Path(__file__).parent / "static"
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    ),
}


class PanelAddress(Model):
    port: int = Field(ge=1024, le=65535)


def reopen_panel(folder: Path) -> bool:
    """Повторное открытие через тот же маршрут, что и кнопка обновления, без передачи ключа"""
    try:
        port = PanelAddress.model_validate_json(read_private(folder / "panel.ready")).port
    except (OSError, ValidationError):
        return False
    return _reopen_port(port)


def _reopen_port(port: int) -> bool:
    try:
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request(
                "POST",
                "/api/refresh",
                body=b"{}",
                headers={
                    "Origin": f"http://127.0.0.1:{port}",
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            if response.status == 429:
                print(
                    "Панель уже открывалась. Проверь вкладки браузера или повтори через 10 секунд"
                )
                return True
            if response.status == 204:
                print("Панель TG Scope открыта в браузере")
                return True
        finally:
            connection.close()
    except (OSError, HTTPException):
        return False
    return False


def application(
    owner: Owner | Accounts | None,
    host: str,
    token: str,
    ready: asyncio.Event | None = None,
    *,
    reviews: Reviews | None = None,
    clients: ClientSettings | None = None,
) -> Starlette:
    keys = {token: monotonic() + 1800}
    next_open = 0.0

    async def review_tab(secret: str) -> bool:
        return await asyncio.to_thread(webbrowser.open, f"http://{host}/review.html#{secret}")

    if reviews:
        reviews.open = review_tab
        reviews.plan_mode = clients.plan if clients else None

    async def reopen() -> Response:
        # Секрет получает только системный браузер владельца, никогда сам запрос
        nonlocal next_open
        now = monotonic()
        if now < next_open:
            return Response(status_code=429, headers=HEADERS)
        next_open = now + 10
        key = secrets.token_urlsafe(32)
        for old, deadline in list(keys.items()):
            if deadline <= now:
                del keys[old]
        keys[key] = now + 1800
        try:
            if await asyncio.to_thread(webbrowser.open, f"http://{host}/#{key}"):
                return Response(status_code=204, headers=HEADERS)
        except OSError:
            pass
        keys.pop(key, None)
        return Response(status_code=503, headers=HEADERS)

    async def endpoint(request: Request) -> Response:
        def reject(code: int) -> Response:
            return Response(status_code=code, headers=HEADERS)

        if request.headers.get("host") != host:
            return reject(403)
        if request.method in ("GET", "HEAD"):
            name = request.url.path[1:] or "index.html"
            if name not in (
                "index.html",
                "review.html",
                "review.js",
                "clients.js",
                "clients.css",
                "app.js",
                "accounts.js",
                "accounts.css",
                "style.css",
                "icons.svg",
                "wallpaper.svg",
            ):
                return reject(404)
            return FileResponse(STATIC / name, headers=HEADERS)

        if request.headers.get("origin") != "http://" + host:
            return reject(403)
        if request.headers.get("content-type") != "application/json":
            return reject(415)
        header = request.headers.get("authorization", "").encode()
        expiry = next(
            (
                deadline
                for key, deadline in keys.items()
                if secrets.compare_digest(header, ("Bearer " + key).encode())
            ),
            None,
        )
        if request.path_params["operation"] == "refresh":
            if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
                return reject(403)
            if expiry is not None and monotonic() < expiry:
                return JSONResponse({"reload": True}, headers=HEADERS)
            return await reopen()
        route = request.path_params["operation"]
        review_route = route in ("review", "decide")
        if not review_route:
            if expiry is None:
                return reject(403)
            if monotonic() >= expiry:
                return reject(410)
        elif reviews is None:
            return reject(404)
        try:
            data = bytearray()
            async for part in request.stream():
                if len(data) + len(part) > 100_000:
                    return reject(413)
                data.extend(part)
            async with asyncio.timeout(120):
                if review_route:
                    if reviews is None:
                        return reject(404)
                    if route == "review":
                        return JSONResponse(reviews.info(header), headers=HEADERS)
                    approved = await reviews.decide(header, Decision.model_validate_json(data))
                    return JSONResponse({"approved": approved}, headers=HEADERS)
                if route in ("client-config", "client-save"):
                    if clients is None:
                        return reject(404)
                    query = (
                        Client.model_validate_json(data)
                        if route == "client-config"
                        else ClientEdit.model_validate_json(data)
                    )
                    async with clients.lock:
                        status = await asyncio.to_thread(clients.run, query)
                    return JSONResponse(status, headers=HEADERS)
                if owner is None:
                    if route != "status":
                        return reject(404)
                    if ready:
                        ready.set()
                    return JSONResponse({"clientsOnly": True}, headers=HEADERS)
                if (
                    route == "status"
                    and ready is not None
                    and (not isinstance(owner, Accounts) or not owner.profiles.items)
                ):
                    ready.set()
                if route not in ("view", "save", "sample", "conversation", "recording"):
                    if isinstance(owner, Accounts):
                        return JSONResponse(await owner.auth(route, data), headers=HEADERS)
                    if route == "status":
                        return JSONResponse({"demo": True}, headers=HEADERS)
                    return reject(404)
                if isinstance(owner, Accounts):
                    profile = owner.profiles.get(request.headers.get("x-profile", ""))
                    current = profile.owner
                    reader = profile.reading
                else:
                    current = owner
                    reader = None
                if route == "view":
                    result = await current.view()
                    if ready is not None:
                        ready.set()
                elif route == "recording":
                    result = await current.recording(ReadMedia.model_validate_json(data))
                elif route == "conversation":
                    result = await current.conversation(Conversation.model_validate_json(data))
                elif route == "save":
                    result = await current.change(Change.model_validate_json(data))
                else:
                    if reader is None:
                        return reject(404)
                    key = Conversation.model_validate_json(data).chat
                    grant = reader.policies.load().grants.get(key)
                    if not grant:
                        raise Denied
                    if "history" in grant.operations:
                        result = await reader.run(History(chat=key, limit=5))
                    elif "updates" in grant.operations:
                        result = await reader.run(Updates(chat=key, limit=5))
                    else:
                        raise Denied
            return JSONResponse(result, headers=HEADERS)
        except LoginIssue as exc:
            return JSONResponse({"error": str(exc)}, status_code=422, headers=HEADERS)
        except Conflict:
            return reject(409)
        except (Denied, ValidationError):
            return reject(400)
        except Exception:
            return reject(503)

    return Starlette(
        routes=[
            Route("/api/{operation}", endpoint, methods=["POST"]),
            Route("/{path:path}", endpoint),
        ]
    )


async def menu_commands(fd: int, server: uvicorn.Server, port: int) -> None:
    """Закрытие канала при выходе или сбое приложения останавливает и службу"""
    loop = asyncio.get_running_loop()
    pending = asyncio.Event()
    while True:
        loop.add_reader(fd, pending.set)
        try:
            await pending.wait()
        finally:
            loop.remove_reader(fd)
        pending.clear()
        commands = os.read(fd, 4096)
        if not commands:
            server.should_exit = True
            return
        if not commands.strip(b"O") and server.started:
            await asyncio.to_thread(_reopen_port, port)


async def panel(
    owner: Owner | Accounts | None,
    *,
    reviews: Reviews | None = None,
    control_fd: int | None = None,
) -> None:
    token = secrets.token_urlsafe(32)
    ready = asyncio.Event()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host = f"127.0.0.1:{sock.getsockname()[1]}"
        config = uvicorn.Config(
            application(
                owner,
                host,
                token,
                ready,
                reviews=reviews,
                clients=None if isinstance(owner, Owner) else ClientSettings.local(),
            ),
            access_log=False,
            log_level="critical",
            proxy_headers=False,
            ws="none",
        )
        server = uvicorn.Server(config)

        async def launch() -> None:
            while not server.started:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
            if server.should_exit:
                return
            url = f"http://{host}/#{token}"
            if control_fd is None:
                print("Панель доступна 30 минут. Для остановки нажми Ctrl+C", flush=True)
            if not await asyncio.to_thread(webbrowser.open, url):
                print(
                    "Не удалось открыть панель. Проверь браузер по умолчанию и перезапусти TG Scope",
                    flush=True,
                )
                if control_fd is not None:
                    raise OSError("Не удалось открыть панель")
                server.should_exit = True
                return
            await ready.wait()
            print("Вкладка панели авторизована", flush=True)
            if isinstance(owner, Accounts):
                await asyncio.to_thread(
                    write_private,
                    owner.folder / "panel.ready",
                    PanelAddress(port=sock.getsockname()[1]),
                )
            elif owner is None:
                await asyncio.sleep(1800)
                server.should_exit = True

        async with asyncio.TaskGroup() as group:
            opening = group.create_task(launch())
            controls = None
            if control_fd is not None:
                controls = group.create_task(
                    menu_commands(control_fd, server, sock.getsockname()[1])
                )
            try:
                await server.serve(sockets=[sock])
            finally:
                opening.cancel()
                if controls:
                    controls.cancel()
                if isinstance(owner, Accounts):
                    await asyncio.to_thread((owner.folder / "panel.ready").unlink, missing_ok=True)
