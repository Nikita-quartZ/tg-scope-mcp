"""Ограниченная по длительности обработка локальной записи через FFmpeg и whisper.cpp."""

import asyncio
import base64
import json
import math
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from tg_scope.adapters.scratch import decoding, locations
from tg_scope.domain.models import ReadMedia

MODEL = "ggml-small-q5_1.bin"
FORMATS = [
    "-v",
    "error",
    "-protocol_whitelist",
    "file",
    "-format_whitelist",
    "ogg,mov,matroska,webm,mp3,wav,aac,flac",
]
CHUNK = 60


def model_path() -> Path:
    return Path(
        os.environ.get("TG_SCOPE_WHISPER_MODEL")
        or Path(sys.prefix).parent / ".cache" / "tg-scope" / MODEL
    )


def decoder_command(cmd: tuple[str, ...], directory: Path, private: Path) -> list[str]:
    binary = shutil.which(cmd[0])
    if not binary:
        raise ValueError("media_decode")
    command = [binary, *cmd[1:]]
    if sys.platform == "darwin":
        # Передаём пути параметрами, не вставляем их в текст профиля
        profile = """(version 1)
            (deny default)
            (allow process-exec file-map-executable sysctl-read mach-lookup file-read-metadata)
            (allow file-read*
                (literal "/") (subpath "/usr") (subpath "/bin") (subpath "/System") (subpath "/Library")
                (subpath "/private/etc") (subpath "/opt/homebrew")
                (subpath (param "RUNTIME")) (subpath (param "VENV"))
                (subpath (param "PACKAGE")) (literal (param "MODEL"))
                (literal "/dev/urandom") (literal "/dev/random") (literal "/dev/null"))
            (allow file-read* file-write* (subpath (param "JOB")) (literal "/dev/null"))
            (deny file-read* file-write*
                (require-all (subpath (param "PRIVATE")) (require-not (subpath (param "JOB")))))
        """
        command = [
            "/usr/bin/sandbox-exec",
            "-D",
            f"PRIVATE={private}",
            "-D",
            f"JOB={directory}",
            "-D",
            f"VENV={Path(sys.prefix).resolve()}",
            "-D",
            f"RUNTIME={Path(sys.base_prefix).resolve()}",
            "-D",
            f"PACKAGE={Path(__file__).resolve().parent.parent}",
            "-D",
            f"MODEL={model_path().resolve()}",
            "-p",
            profile,
            *command,
        ]
    return command


async def run(*cmd: str, data: bytes | None = None) -> bytes:
    directory, private = locations()
    command = decoder_command(cmd, directory, private)
    child = await asyncio.create_subprocess_exec(
        *command,
        env={
            "HOME": str(directory),
            "TMPDIR": str(directory),
            "PATH": os.defpath,
            "LANG": "en_US.UTF-8",
        },
        cwd=directory,
        stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await child.communicate(data)
        if child.returncode:
            raise ValueError("media_decode")
        return output
    finally:
        if child.returncode is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            await child.wait()


async def recognize(data: bytes, query: ReadMedia, kind: str) -> dict[str, Any]:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return {"error": "ffmpeg_missing"}
    with decoding() as folder:
        path = Path(folder) / "media"
        await asyncio.to_thread(path.write_bytes, data)
        probe = json.loads(
            await run(
                "ffprobe",
                *FORMATS,
                "-show_entries",
                "format=duration:stream=codec_type,width,height",
                "-of",
                "json",
                str(path),
            )
        )
        tracks = probe.get("streams", [])
        duration = float(probe["format"].get("duration", 0))
        start = query.start_seconds
        if (
            not math.isfinite(duration)
            or not 0 < duration <= 3600
            or start >= duration
            or len(tracks) > 12
        ):
            return {"error": "invalid_media_range"}
        video = any(t.get("codec_type") == "video" for t in tracks)
        audio = any(t.get("codec_type") == "audio" for t in tracks)
        if (kind == "voice" and (not audio or video)) or (kind != "voice" and not video):
            return {"error": "media_mismatch"}
        if any(t.get("width", 0) * t.get("height", 0) > 16777216 for t in tracks):
            return {"error": "media_too_large"}
        stop = min(duration, start + CHUNK)
        result: dict[str, Any] = {
            "duration": round(duration, 2),
            "start_seconds": start,
            "end_seconds": round(stop, 2),
            "next_start_seconds": start + CHUNK if stop < duration else None,
            "has_audio": audio,
            "segments": [],
        }
        args = ["ffmpeg", "-nostdin", *FORMATS, "-threads", "2"]
        if audio:
            model = model_path()
            if not model.is_file():
                return {"error": "model_missing"}
            pcm = await run(
                *args,
                "-ss",
                str(start),
                "-i",
                str(path),
                "-t",
                str(CHUNK),
                "-map",
                "0:a:0",
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "f32le",
                "pipe:1",
            )
            if pcm:
                text = await run(
                    sys.executable,
                    "-I",
                    str(Path(__file__).with_name("speech.py")),
                    str(model.resolve()),
                    data=pcm,
                )
                segments = json.loads(text)
                if len(text) > 48000:
                    return {"error": "transcript_too_long"}
                result["segments"] = [
                    {
                        "start": round(start + row["start"], 2),
                        "end": round(start + row["end"], 2),
                        "text": row["text"],
                    }
                    for row in segments
                ]
        if video and query.include_frames:
            frames = []
            times = []
            count = min(4, math.ceil((stop - start) / 3))
            for i in range(count):
                moment = round(start + (stop - start) * (i + 0.5) / count, 3)
                frame = await run(
                    *args,
                    "-ss",
                    str(moment),
                    "-i",
                    str(path),
                    "-map",
                    "0:v:0",
                    "-frames:v",
                    "1",
                    "-an",
                    "-vf",
                    "scale=640:480:force_original_aspect_ratio=decrease",
                    "-q:v",
                    "6",
                    "-f",
                    "image2pipe",
                    "-c:v",
                    "mjpeg",
                    "pipe:1",
                )
                if frame.startswith(b"\xff\xd8") and len(frame) < 70000:
                    frames.append(base64.b64encode(frame).decode("ascii"))
                    times.append(moment)
            result["frames"] = frames
            result["frame_seconds"] = times
        return result
