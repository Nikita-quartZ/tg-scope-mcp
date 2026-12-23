import asyncio
import secrets
import socket
import webbrowser
from pathlib import Path
from time import monotonic

import uvicorn
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from tg_scope.adapters.accounts import Accounts, LoginIssue
from tg_scope.application.owner import Change, Conversation, Owner
from tg_scope.domain.models import Conflict, Denied, History, Updates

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


def application(
    owner: Owner | Accounts, host: str, token: str, ready: asyncio.Event | None = None
) -> Starlette:
    keys = {token: monotonic() + 1800}
    next_open = 0.0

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
                "app.js",
                "accounts.js",
                "accounts.css",
                "style.css",
                "icons.svg",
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
        if expiry is None:
            return reject(403)
        if monotonic() >= expiry:
            return reject(410)
        try:
            data = bytearray()
            async for part in request.stream():
                if len(data) + len(part) > 100_000:
                    return reject(413)
                data.extend(part)
            async with asyncio.timeout(120):
                route = request.path_params["operation"]
                if (
                    route == "status"
                    and ready is not None
                    and (not isinstance(owner, Accounts) or not owner.profiles.items)
                ):
                    ready.set()
                if route not in ("view", "save", "sample", "conversation"):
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


async def panel(owner: Owner | Accounts) -> None:
    token = secrets.token_urlsafe(32)
    ready = asyncio.Event()
    if isinstance(owner, Accounts):
        await asyncio.to_thread((owner.folder / "panel.ready").unlink, missing_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host = f"127.0.0.1:{sock.getsockname()[1]}"
        config = uvicorn.Config(
            application(owner, host, token, ready),
            access_log=False,
            log_level="critical",
            proxy_headers=False,
            ws="none",
        )
        server = uvicorn.Server(config)

        async def launch() -> None:
            while not server.started:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
            url = f"http://{host}/#{token}"
            print("Панель доступна 30 минут. Для остановки нажми Ctrl+C", flush=True)
            if not await asyncio.to_thread(webbrowser.open, url):
                print("Открой локально и не передавай ссылку другим", url, flush=True)
            await ready.wait()
            print("Вкладка панели авторизована", flush=True)
            if isinstance(owner, Accounts):
                await asyncio.to_thread((owner.folder / "panel.ready").touch, mode=0o600)

        async with asyncio.TaskGroup() as group:
            opening = group.create_task(launch())
            try:
                await server.serve(sockets=[sock])
            finally:
                opening.cancel()
                if isinstance(owner, Accounts):
                    await asyncio.to_thread((owner.folder / "panel.ready").unlink, missing_ok=True)
