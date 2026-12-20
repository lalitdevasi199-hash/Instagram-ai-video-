"""Small ffmpeg/ffprobe helpers."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from .util import FatalError, run


def require_binaries() -> None:
    for b in ("ffmpeg", "ffprobe"):
        if not shutil.which(b):
            raise FatalError(f"{b} not found. The workflow installs it with apt-get; locally install FFmpeg.")


def probe(path: str | Path) -> dict:
    """Return duration/size/streams summary of a media file."""
    p = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    info = json.loads(p.stdout)
    fmt = info.get("format", {})
    out: dict = {"duration": float(fmt.get("duration") or 0), "size": int(fmt.get("size") or 0), "video": None, "audio": None}
    for s in info.get("streams", []):
        if s.get("codec_type") == "video" and not out["video"]:
            num, _, den = (s.get("avg_frame_rate") or "0/1").partition("/")
            fps = float(num) / float(den or 1) if float(den or 1) else 0.0
            out["video"] = {"codec": s.get("codec_name"), "width": s.get("width"), "height": s.get("height"),
                            "fps": fps, "pix_fmt": s.get("pix_fmt")}
        elif s.get("codec_type") == "audio" and not out["audio"]:
            out["audio"] = {"codec": s.get("codec_name"), "rate": int(s.get("sample_rate") or 0)}
    return out


def duration(path: str | Path) -> float:
    return probe(path)["duration"]


def ffmpeg(args: list[str], *, cwd: str | Path | None = None, timeout: int = 900) -> None:
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], cwd=cwd, timeout=timeout)


def has_filter(name: str) -> bool:
    p = run(["ffmpeg", "-hide_banner", "-filters"], check=False)
    return any(line.split()[1:2] == [name] for line in p.stdout.splitlines() if len(line.split()) > 1)
