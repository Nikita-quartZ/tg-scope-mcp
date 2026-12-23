"""Закрытые рабочие каталоги одной службы. Очистка только под блокировкой владельца."""

import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from tg_scope.adapters.storage import private_directory

_root: ContextVar[Path] = ContextVar("media_root")
_job: ContextVar[Path] = ContextVar("media_job")


@contextmanager
def workspace(folder: Path) -> Iterator[None]:
    root = folder / "media-work"
    private_directory(root)
    for job in root.iterdir():
        if not re.fullmatch(r"(decode|download)-[a-z0-9_]{8}", job.name):
            continue
        if job.is_symlink() or not job.is_dir():
            continue
        private_directory(job)
        shutil.rmtree(job)
    token = _root.set(root.resolve())
    try:
        yield
    finally:
        _root.reset(token)


def downloads() -> tempfile.TemporaryDirectory[str]:
    return tempfile.TemporaryDirectory(prefix="download-", dir=_root.get())


@contextmanager
def decoding() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="decode-", dir=_root.get()) as folder:
        directory = Path(folder).resolve()
        token = _job.set(directory)
        try:
            yield directory
        finally:
            _job.reset(token)


def locations() -> tuple[Path, Path]:
    return _job.get(), _root.get().parent
