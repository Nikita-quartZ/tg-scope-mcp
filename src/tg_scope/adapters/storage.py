import os
import stat
import tempfile
from pathlib import Path

from tg_scope.domain.models import Denied, Model, Policy


def private_directory(folder: Path) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = folder.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & 0o077
    ):
        raise Denied


def write_private(path: Path, data: Model) -> None:
    private_directory(path.parent)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data.model_dump_json())
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def read_private(path: Path) -> bytes:
    private_directory(path.parent)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
        ):
            raise Denied
        return stream.read()


class FilePolicies:
    def __init__(self, folder: Path, account: int) -> None:
        self.path = folder / "grants.json"
        self.account = account

    def load(self) -> Policy:
        policy = Policy.model_validate_json(read_private(self.path))
        if policy.account != self.account:
            raise Denied
        return policy

    def save(self, policy: Policy) -> None:
        if policy.account != self.account:
            raise Denied
        write_private(self.path, policy)
