import argparse
import asyncio
import fcntl
import getpass
import logging
import os
import stat
import sys
from pathlib import Path

from tg_scope.adapters.demo import Demo, example
from tg_scope.adapters.scratch import workspace
from tg_scope.adapters.storage import FilePolicies, private_directory
from tg_scope.application.owner import Owner
from tg_scope.application.profiles import Profiles
from tg_scope.application.reading import Reading
from tg_scope.application.review import Reviews
from tg_scope.domain.models import Denied
from tg_scope.transport.local import listen

BASE = Path.home() / ".local" / "share" / "tg-scope"


async def run(args: argparse.Namespace, folder: Path, path: Path) -> None:
    private_directory(folder)
    with (folder / "owner.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if args.command == "panel" and not args.demo:
                from tg_scope.interfaces.admin.http import reopen_panel

                if await asyncio.to_thread(reopen_panel, folder):
                    return
            raise
        # Старая отметка не должна показывать готовность во время восстановления профилей
        if not getattr(args, "demo", False):
            await asyncio.to_thread((folder / "panel.ready").unlink, missing_ok=True)
        if args.command == "login":
            from tg_scope.adapters.telegram import login

            await login(folder)
            return
        from tg_scope.adapters.accounts import Accounts
        from tg_scope.interfaces.admin.http import panel

        with workspace(folder):
            accounts = Accounts(folder, open_web=getattr(args, "web_login", False))
            index = None
            try:
                if args.demo:
                    policies = FilePolicies(folder, 0)
                    if not policies.path.exists():
                        policies.save(example())
                    policies.load()
                    demo = Demo()
                    broker: Reading | Profiles = Reading(demo, policies)
                    ui: Owner | Accounts = Owner(demo, policies, True)
                else:
                    if args.command == "panel":
                        await accounts.web.restore()
                    if args.command == "serve":
                        if not sys.stdin.isatty():
                            raise Denied
                        await accounts.unlock(getpass.getpass("Пароль хранилища TG Scope › "))
                        if not accounts.profiles.items:
                            raise Denied
                    broker = accounts.profiles
                    ui = accounts
                if getattr(args, "pg_socket", None):
                    from tg_scope.adapters.postgres import PostgresIndex

                    index = PostgresIndex(args.pg_socket, args.pg_port)
                    await index.start()
                    broker.db = index
                reviews = (
                    None
                    if args.command == "serve"
                    else Reviews(ui if isinstance(ui, Owner) else ui.profiles)
                )
                async with listen(path, broker, args.reader_uid, reviews=reviews):
                    if args.command == "serve":
                        print("Служба чтения запущена", flush=True)
                        await asyncio.Event().wait()
                    else:
                        control = sys.stdin.fileno() if getattr(args, "menu_bar", False) else None
                        await panel(ui, reviews=reviews, control_fd=control)
            finally:
                if index:
                    await index.close()
                await accounts.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="tg-scope", description="Локальное чтение выбранных чатов"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("clients", help="Открыть настройки MCP без подключения к Telegram")
    sub.add_parser("login", help="Войти в свой аккаунт из терминала")
    for cmd, help_text in [
        ("panel", "Панель и служба чтения"),
        ("serve", "Служба без панели"),
        ("mcp", "MCP через stdio"),
    ]:
        p = sub.add_parser(cmd, help=help_text)
        p.add_argument("--demo", action="store_true", help="Вымышленные диалоги без Telegram")
        p.add_argument("--socket", type=Path, help="Путь к Unix-сокету")
        if cmd == "mcp":
            p.add_argument(
                "--codex", action="store_true", help="Настройки через встроенную форму Codex"
            )
        if cmd == "panel":
            p.add_argument("--menu-bar", action="store_true", help=argparse.SUPPRESS)
            p.add_argument("--web-login", action="store_true", help="Открыть QR при первом входе")
        if cmd != "mcp":
            p.add_argument(
                "--pg-socket",
                type=Path,
                help="Приватный каталог сокета локального PostgreSQL для временного поиска",
            )
            p.add_argument(
                "--pg-port", type=int, default=5432, help="Номер локального сокета PostgreSQL"
            )
            p.add_argument(
                "--reader-uid", type=int, default=os.getuid(), help="UID пользователя MCP"
            )
    args = parser.parse_args()
    if args.command == "panel" and args.menu_bar:
        if args.demo or not stat.S_ISFIFO(os.fstat(sys.stdin.fileno()).st_mode):
            parser.error("Управление из меню доступно только через канал приложения TG Scope")
    folder = BASE / ("demo" if getattr(args, "demo", False) else "live")
    path = getattr(args, "socket", None) or folder / "read.sock"
    if args.command == "mcp":
        from tg_scope.interfaces.mcp.server import server

        server(path, codex=args.codex).run(transport="stdio")
        return
    os.umask(0o077)
    logging.getLogger("telethon").disabled = True
    logging.getLogger("telethon").setLevel(logging.CRITICAL)
    try:
        if args.command == "clients":
            from tg_scope.interfaces.admin.http import panel

            asyncio.run(panel(None))
        else:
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
