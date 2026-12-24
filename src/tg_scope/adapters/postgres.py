"""Локальный индекс только проверенных страниц. Текст никогда не читается из базы для выдачи."""

import asyncio
import hashlib
import os
import secrets
import time
from pathlib import Path
from typing import Any

from tg_scope.domain.models import Denied

TTL = 120
MAX_BYTES = 16 * 1024 * 1024


class PostgresIndex:
    def __init__(
        self, socket: Path, port: int = 5432, *, user: str = "tg_scope", database: str = "tg_scope"
    ) -> None:
        self.socket = socket.resolve()
        self.port = port
        self.user = user
        self.database = database
        self.lock = asyncio.Lock()
        self._salt = secrets.token_bytes(32)
        self._pages: dict[str, tuple[bytes, float, int]] = {}
        self._conn: Any = None
        self._expiry: asyncio.Task[None] | None = None

    async def start(self) -> None:
        # Не оставляем проверочное соединение до первого запроса после долгого простоя
        async with self.lock:
            try:
                await self._open()
            finally:
                await self._reset()

    async def _open(self) -> None:
        if self._conn is not None and not self._conn.closed:
            return
        import psycopg

        path = self.socket
        if (
            "," in str(path)
            or path.stat().st_mode & 0o077
            or path.stat().st_uid != os.getuid()
            or not (path / f".s.PGSQL.{self.port}").is_socket()
            or os.getenv("PGHOSTADDR")
            or os.getenv("PGSERVICE")
        ):
            raise Denied
        self._pages.clear()
        self._conn = await psycopg.AsyncConnection.connect(
            host=str(path),
            port=self.port,
            dbname=self.database,
            user=self.user,
            connect_timeout=3,
            autocommit=True,
            options="-c search_path=pg_catalog,pg_temp -c statement_timeout=5000 -c idle_session_timeout=150000",
        )
        await self._conn.execute(
            "CREATE TEMP TABLE messages(room text, mid integer, body text, PRIMARY KEY(room,mid))"
        )
        await self._conn.execute(
            "CREATE INDEX fragments ON pg_temp.messages USING gin(body public.gin_trgm_ops)"
        )

    async def _reset(self) -> None:
        self._pages.clear()
        if self._conn is not None:
            conn, self._conn = self._conn, None
            await conn.close()

    async def _expire(self) -> None:
        while self._pages:
            deadline = min(row[1] for row in self._pages.values())
            await asyncio.sleep(max(0, deadline - time.monotonic()))
            async with self.lock:
                try:
                    for room, (_, end, _) in list(self._pages.items()):
                        if end <= time.monotonic():
                            await self._conn.execute(
                                "DELETE FROM pg_temp.messages WHERE room=%s", (room,)
                            )
                            self._pages.pop(room)
                    if not self._pages:
                        await self._reset()
                except Exception:
                    await self._reset()
                    return

    async def discard(self) -> None:
        async with self.lock:
            await self._reset()

    async def close(self) -> None:
        if self._expiry:
            self._expiry.cancel()
            await asyncio.gather(self._expiry, return_exceptions=True)
        async with self.lock:
            await self._reset()

    async def match(self, room: str, rows: dict[int, str], term: str) -> set[int]:
        # Номер страницы и ключ случайного экземпляра не содержат названия или номера аккаунта
        normalized = [(mid, text.casefold().replace("\x00", "")) for mid, text in rows.items()]
        check = hashlib.blake2b(key=self._salt)
        size = 0
        for mid, text in normalized:
            body = text.encode()
            size += len(body) + 12
            check.update(mid.to_bytes(4) + len(body).to_bytes(8) + body)
        version = check.digest()
        if size > MAX_BYTES:
            raise ValueError
        pattern = (
            "%" + term.casefold().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        )
        async with self.lock:
            try:
                await self._open()
                conn = self._conn
                previous = self._pages.get(room)
                if previous is None or previous[0] != version or previous[1] <= time.monotonic():
                    async with conn.transaction():
                        if size + sum(v[2] for v in self._pages.values()) > MAX_BYTES:
                            await conn.execute("TRUNCATE pg_temp.messages")
                            self._pages.clear()
                        await conn.execute("DELETE FROM pg_temp.messages WHERE room=%s", (room,))
                        async with conn.cursor().copy("COPY pg_temp.messages FROM STDIN") as cp:
                            for mid, text in normalized:
                                await cp.write_row((room, mid, text))
                    self._pages[room] = (version, time.monotonic() + TTL, size)
                    if not self._expiry or self._expiry.done():
                        self._expiry = asyncio.create_task(self._expire())
                cursor = await conn.execute(
                    "SELECT mid FROM pg_temp.messages WHERE room=%s AND body LIKE %s ESCAPE '!'",
                    (room, pattern),
                )
                return {mid for (mid,) in await cursor.fetchall() if mid in rows}
            except BaseException:
                await self._reset()
                raise
