import argparse
import asyncio
import fcntl
import getpass
import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from tg_scope.adapters.demo import Demo, example
from tg_scope.adapters.storage import FilePolicies, private_directory
from tg_scope.application.owner import Owner
from tg_scope.application.ports import Policies
from tg_scope.application.reading import Reading
from tg_scope.domain.models import Denied
from tg_scope.transport.local import listen

BASE = Path.home() / ".local" / "share" / "tg-scope"


@asynccontextmanager
async def backend(folder: Path, demo: bool) -> AsyncIterator[tuple[Any, Policies]]:
    if demo:
        policies = FilePolicies(folder, 0)
        if not policies.path.exists():
            policies.save(example())
        yield Demo(), policies
    else:
        from tg_scope.adapters.telegram import connected
        from tg_scope.adapters.vault import Vault

        vault_path = folder / "account.vault"
        if not vault_path.is_file():
            raise FileNotFoundError
        if not sys.stdin.isatty():
            raise Denied
        vault = Vault.unlock(vault_path, getpass.getpass("Пароль хранилища TG Scope › "))
        async with connected(vault.account) as source:
            yield source, vault


async def run(args: argparse.Namespace, folder: Path, path: Path) -> None:
    private_directory(folder)
    with (folder / "owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == "login":
            from tg_scope.adapters.telegram import login

            await login(folder)
            return
        async with backend(folder, args.demo) as (source, policies):
            policies.load()
            async with listen(path, Reading(source, policies), args.reader_uid):
                if args.command == "serve":
                    print("Служба чтения запущена", flush=True)
                    await asyncio.Event().wait()
                else:
                    from tg_scope.interfaces.admin.http import panel

                    await panel(Owner(source, policies, args.demo))


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="tg-scope", description="Локальное чтение выбранных чатов"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="Войти в свой аккаунт из терминала")
    for cmd, help_text in [
        ("panel", "Панель и служба чтения"),
        ("serve", "Служба без панели"),
        ("mcp", "MCP через stdio"),
    ]:
        p = sub.add_parser(cmd, help=help_text)
        p.add_argument("--demo", action="store_true", help="Вымышленные диалоги без Telegram")
        p.add_argument("--socket", type=Path, help="Путь к Unix-сокету")
        if cmd != "mcp":
            p.add_argument(
                "--reader-uid", type=int, default=os.getuid(), help="UID пользователя MCP"
            )
    args = parser.parse_args()
    folder = BASE / ("demo" if getattr(args, "demo", False) else "live")
    path = getattr(args, "socket", None) or folder / "read.sock"
    if args.command == "mcp":
        from tg_scope.interfaces.mcp.server import server

        server(path).run(transport="stdio")
        return
    os.umask(0o077)
    logging.getLogger("telethon").disabled = True
    logging.getLogger("telethon").setLevel(logging.CRITICAL)
    try:
        asyncio.run(run(args, folder, path))
    except KeyboardInterrupt:
        return
    except BlockingIOError:
        sys.exit("Служба уже запущена. Останови другое окно через Ctrl+C")
    except FileNotFoundError:
        sys.exit("Не найдена сессия или настройки. Сначала выполни tg-scope login")
    except Denied:
        sys.exit("Доступ закрыт. Проверь пароль хранилища, владельца и права файлов")
    except Exception as exc:
        sys.exit(f"Ошибка запуска ({type(exc).__name__}). Проверь сеть, настройки и авторизацию")
