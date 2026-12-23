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

from tg_scope.application.owner import Change, Owner
from tg_scope.domain.models import Conflict, Denied

STATIC = Path(__file__).parent / "static"
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    ),
}


def application(owner: Owner, host: str, token: str) -> Starlette:
    expiry = monotonic() + 1800

    async def endpoint(request: Request) -> Response:
        def reject(code: int) -> Response:
            return Response(status_code=code, headers=HEADERS)

        if request.headers.get("host") != host:
            return reject(403)
        if request.method in ("GET", "HEAD"):
            name = request.url.path[1:] or "index.html"
            if name not in ("index.html", "app.js", "style.css", "icons.svg"):
                return reject(404)
            return FileResponse(STATIC / name, headers=HEADERS)

        if (
            request.headers.get("origin") != "http://" + host
            or monotonic() >= expiry
            or not secrets.compare_digest(
                request.headers.get("authorization", "").encode(), ("Bearer " + token).encode()
            )
        ):
            return reject(403)
        if request.headers.get("content-type") != "application/json":
            return reject(415)
        try:
            data = bytearray()
            async for part in request.stream():
                if len(data) + len(part) > 100_000:
                    return reject(413)
                data.extend(part)
            async with asyncio.timeout(120):
                if request.url.path == "/api/view":
                    result = await owner.view()
                else:
                    result = await owner.change(Change.model_validate_json(data))
            return JSONResponse(result, headers=HEADERS)
        except Conflict:
            return reject(409)
        except (Denied, ValidationError):
            return reject(400)
        except Exception:
            return reject(503)

    return Starlette(
        routes=[
            Route("/api/view", endpoint, methods=["POST"]),
            Route("/api/save", endpoint, methods=["POST"]),
            Route("/{path:path}", endpoint),
        ]
    )


async def panel(owner: Owner) -> None:
    token = secrets.token_urlsafe(32)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host = f"127.0.0.1:{sock.getsockname()[1]}"
        config = uvicorn.Config(
            application(owner, host, token),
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

        async with asyncio.TaskGroup() as group:
            opening = group.create_task(launch())
            try:
                await server.serve(sockets=[sock])
            finally:
                opening.cancel()
