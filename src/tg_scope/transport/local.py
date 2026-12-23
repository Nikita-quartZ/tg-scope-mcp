"""Один ограниченный JSON-запрос на соединение. Только локальный Unix-сокет."""

import asyncio
import ctypes
import json
import os
import socket
import stat
import struct
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from tg_scope.application.profiles import Profiles
from tg_scope.application.reading import Reading
from tg_scope.application.review import Reviews
from tg_scope.domain.models import (
    AccessRequest,
    Busy,
    Denied,
    ModeRequest,
    Packet,
    ReadMedia,
    WireRequest,
)


def peer_uid(fd: int) -> int:
    if sys.platform == "darwin":
        user, group = ctypes.c_uint(), ctypes.c_uint()
        if ctypes.CDLL(None).getpeereid(fd, ctypes.byref(user), ctypes.byref(group)) != 0:
            raise Denied
        return user.value
    if sys.platform == "linux":
        with socket.fromfd(fd, socket.AF_UNIX, socket.SOCK_STREAM) as copy:
            creds = copy.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            return int(struct.unpack("iII", creds)[1])
    raise Denied


def prepare(path: Path) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    meta = path.parent.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o022:
        raise Denied
    if path.is_symlink() or (path.exists() and not path.is_socket()):
        raise Denied
    if path.is_socket():
        with socket.socket(socket.AF_UNIX) as probe:
            probe.settimeout(1)
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise Denied


@asynccontextmanager
async def listen(
    path: Path, reading: Reading | Profiles, uid: int, *, reviews: Reviews | None = None
) -> AsyncIterator[None]:
    prepare(path)
    gate = asyncio.Semaphore(3)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        output: dict[str, Any] | None = None
        try:
            if peer_uid(writer.get_extra_info("socket").fileno()) != uid:
                return
            async with asyncio.timeout(4):
                raw = await reader.readline()
                if not raw:
                    return
                request = Packet.model_validate_json(raw).root
            if isinstance(request, (AccessRequest, ModeRequest)):
                if reviews is None:
                    raise Denied
                # Прерываем запрос, когда клиент закрыл соединение или прислал второй пакет
                async with asyncio.timeout(56), asyncio.TaskGroup() as group:
                    reply = group.create_task(reviews.request(request))
                    closed = group.create_task(reader.read(1))
                    await asyncio.wait([reply, closed], return_when=asyncio.FIRST_COMPLETED)
                    if reply.done():
                        closed.cancel()
                        output = reply.result()
                    else:
                        reply.cancel()
            else:
                async with asyncio.timeout(52 if isinstance(request, ReadMedia) else 25), gate:
                    output = await reading.run(request)
        except (Denied, ValidationError, ValueError):
            output = {"error": "access_denied"}
        except Busy:
            output = {"error": "rate_limited"}
        except Exception:
            output = {"error": "unavailable"}
        finally:
            if output is not None:
                writer.write(json.dumps(output, ensure_ascii=False).encode() + b"\n")
                with suppress(ConnectionError, TimeoutError):
                    async with asyncio.timeout(2):
                        await writer.drain()
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()

    # Явный bind исключает замену активного сокета средствами asyncio
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.bind(str(path))
    except OSError:
        sock.close()
        raise
    try:
        os.chmod(path, 0o600 if uid == os.getuid() else 0o666)
        server = await asyncio.start_unix_server(handle, sock=sock, limit=4096)
        async with server:
            yield
    finally:
        sock.close()
        await asyncio.to_thread(path.unlink, missing_ok=True)


async def call(path: Path, action: WireRequest) -> dict[str, Any]:
    try:
        async with asyncio.timeout(
            59 if isinstance(action, (AccessRequest, ModeRequest, ReadMedia)) else 30
        ):
            reader, writer = await asyncio.open_unix_connection(path, limit=512 * 1024)
            try:
                writer.write(action.model_dump_json().encode() + b"\n")
                await writer.drain()
                result = json.loads(await reader.readline())
                if isinstance(result, dict):
                    return result
            finally:
                writer.close()
                await writer.wait_closed()
    except (OSError, ValueError, TimeoutError):
        pass
    return {"error": "unavailable"}
