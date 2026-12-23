import os
import sys

import pytest

from tg_scope.adapters.recognition import run
from tg_scope.adapters.scratch import decoding, downloads, workspace
from tg_scope.domain.models import Denied


def test_cleanup_under_owner_lock_only_removes_owned_jobs(tmp_path):
    with workspace(tmp_path):
        with decoding() as job, downloads() as scratch:
            root = tmp_path.resolve() / "media-work"
            assert job.parent == root and os.path.dirname(scratch) == str(root)
            assert job.stat().st_mode & 0o077 == 0
        assert not list(root.iterdir())
    stale = root / "download-a1234_56"
    stale.mkdir(mode=0o700)
    (stale / "unfinished").write_bytes(b"sample")
    retained = root / "unknown"
    retained.mkdir()
    link = root / "decode-12345678"
    link.symlink_to(retained)
    with workspace(tmp_path):
        assert not stale.exists()
        assert retained.is_dir() and link.is_symlink()


def test_no_follow_media_folder(tmp_path):
    (tmp_path / "media-work").symlink_to(tmp_path)
    with pytest.raises(Denied), workspace(tmp_path):
        pytest.fail("unexpected workspace")


async def test_decoder_environment_and_session_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_SCOPE_TEST_SECRET", "secret")
    marker = tmp_path / "private"
    marker.write_text("synthetic")
    with workspace(tmp_path), decoding() as job:
        local = job / "media"
        local.write_bytes(b"synthetic")
        assert await run("/bin/cat", str(local)) == b"synthetic"
        assert b"TG_SCOPE_TEST_SECRET" not in await run("/usr/bin/env")
        if sys.platform == "darwin":
            with pytest.raises(ValueError, match="media_decode"):
                await run("/bin/cat", str(marker))


def test_no_fallback_to_global_temp_directory():
    with pytest.raises(LookupError):
        downloads()
    with pytest.raises(LookupError), decoding():
        pytest.fail("unexpected decode job")


@pytest.mark.skipif(sys.platform != "darwin", reason="Профиль sandbox-exec для macOS")
async def test_decoder_cannot_read_unrelated_file_or_write_outside_job(tmp_path):
    other = tmp_path / "elsewhere"
    other.write_text("test")
    private = tmp_path / "broker"
    with workspace(private), decoding():
        with pytest.raises(ValueError, match="media_decode"):
            await run("/bin/cat", str(other))
        with pytest.raises(ValueError, match="media_decode"):
            await run("/usr/bin/touch", str(tmp_path / "blocked"))
        assert not (tmp_path / "blocked").exists()
