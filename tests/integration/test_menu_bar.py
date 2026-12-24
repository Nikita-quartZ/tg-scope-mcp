import asyncio
import os
from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from tg_scope.interfaces.admin import http


@contextmanager
def control_pipe():
    read, write = os.pipe()
    with os.fdopen(read, "rb") as receiver, os.fdopen(write, "wb", buffering=0) as sender:
        yield receiver.fileno(), sender


async def test_menu_reopens_same_panel_and_exits_on_pipe_close(monkeypatch, capsys):
    loop = asyncio.get_running_loop()
    opened = asyncio.Queue()

    def browser(url):
        loop.call_soon_threadsafe(opened.put_nowait, url)
        return True

    monkeypatch.setattr(http.webbrowser, "open", browser)
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        with control_pipe() as (fd, menu):
            service = group.create_task(http.panel(None, control_fd=fd))
            first = await opened.get()
            menu.write(b"O")
            second = await opened.get()
            assert first.split("#")[0] == second.split("#")[0]
            assert first != second
            assert not service.done()
            menu.close()
            await service
            assert not loop.remove_reader(fd)
    output = capsys.readouterr()
    assert "http://" not in output.out + output.err


async def test_menu_does_not_interpret_unrecognised_input(monkeypatch):
    reopen = Mock()
    monkeypatch.setattr(http, "_reopen_port", reopen)
    server = Mock(started=True, should_exit=False)
    with control_pipe() as (fd, menu):
        menu.write(b"OPEN https://example.org")
        menu.close()
        async with asyncio.timeout(2):
            await http.menu_commands(fd, server, 12345)
    reopen.assert_not_called()
    assert server.should_exit is True


async def test_menu_reader_released_on_external_shutdown():
    with control_pipe() as (fd, _):
        task = asyncio.create_task(http.menu_commands(fd, Mock(), 12345))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not asyncio.get_running_loop().remove_reader(fd)


async def test_menu_reports_browser_failure(monkeypatch, capsys):
    monkeypatch.setattr(http.webbrowser, "open", lambda url: False)
    with control_pipe() as (fd, _):
        async with asyncio.timeout(3):
            with pytest.raises(ExceptionGroup) as caught:
                await http.panel(None, control_fd=fd)
        assert isinstance(caught.value.exceptions[0], OSError)
        assert not asyncio.get_running_loop().remove_reader(fd)
    output = capsys.readouterr()
    assert "http://" not in output.out + output.err


async def test_startup_clears_stale_marker_before_web_restore(tmp_path, monkeypatch):
    from argparse import Namespace

    from tg_scope import cli
    from tg_scope.adapters.web import WebAccounts

    marker = tmp_path / "panel.ready"
    marker.write_text("old")

    async def restore(self):
        assert not marker.exists()
        raise TimeoutError

    monkeypatch.setattr(WebAccounts, "restore", restore)
    with pytest.raises(TimeoutError):
        await cli.run(Namespace(command="panel", demo=False), tmp_path, tmp_path / "read.sock")


async def test_quitting_during_startup_does_not_open_another_tab(monkeypatch):
    browser = Mock()
    monkeypatch.setattr(http.webbrowser, "open", browser)
    with control_pipe() as (fd, sender):
        sender.close()
        async with asyncio.timeout(3):
            await http.panel(None, control_fd=fd)
    browser.assert_not_called()


def test_menu_requires_a_private_pipe(tmp_path, monkeypatch):
    import sys

    from tg_scope import cli

    monkeypatch.setattr(sys, "argv", ["tg-scope", "panel", "--menu-bar"])
    with (tmp_path / "not-a-pipe").open("w+") as file:
        monkeypatch.setattr(sys, "stdin", file)
        with pytest.raises(SystemExit) as error:
            cli.main()
    assert error.value.code == 2
