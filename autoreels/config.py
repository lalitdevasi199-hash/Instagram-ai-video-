"""Configuration: config.yaml (editable) + environment variables (secrets)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict[str, Any] = {
    "niche": "surprising facts, science, technology, history",
    "audience": "curious viewers worldwide",
    "timezone": "UTC",
    "posts_per_day": 1,
    "languages": ["en"],
    "language_mode": "auto",
    "video": {"width": 1080, "height": 1920, "fps": 30, "min_seconds": 15, "max_seconds": 30},
    "voices": {"en": ["en-US-AndrewNeural"], "hi": ["hi-IN-MadhurNeural"]},
    "tts_rate": "+0%",
    "fonts": {"en": "DejaVu Sans", "hi": "Noto Sans Devanagari"},
    "hashtags": {"count": 5, "always_include": []},
    "music": {"volume": 0.10, "use_user_tracks": True},
    "topic_sources": ["wikipedia", "google_trends", "hacker_news"],
    "trends_geo": ["US"],
    "avoid": [],
    "publishing": {"share_to_feed": True, "max_attempts_per_job": 3, "media_host": "raw", "post_time": None,
                   "post_window_hours": 3, "max_wait_minutes": 300},
    "notify": {"on_success": False},
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


@dataclass
class Config:
    data: dict[str, Any]
    root: Path = ROOT
    env: dict[str, str] = field(default_factory=lambda: dict(os.environ))

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    # --- paths ---
    @property
    def data_dir(self) -> Path:
        return Path(self.env.get("AUTOREELS_DATA_DIR") or self.root / "data")

    @property
    def out_dir(self) -> Path:
        return Path(self.env.get("AUTOREELS_OUT_DIR") or self.root / "out")

    @property
    def music_dir(self) -> Path:
        return self.root / "assets" / "music"

    # --- secrets (env only) ---
    def secret(self, name: str) -> str:
        return (self.env.get(name) or "").strip()

    @property
    def ig_api_version(self) -> str:
        return self.secret("IG_API_VERSION") or "v27.0"

    @property
    def ig_graph_base(self) -> str:
        return self.secret("IG_GRAPH_BASE") or "https://graph.facebook.com"

    @property
    def ig_token_never_expires(self) -> bool:
        """Unified Login (graph.facebook.com) tokens are system-user tokens that never expire; the old
        Instagram Login tokens (graph.instagram.com) last 60 days and must be refreshed."""
        return "graph.facebook.com" in self.ig_graph_base

    @property
    def repo(self) -> str:
        return self.secret("GITHUB_REPOSITORY")


def load_config(path: Path | None = None, env: dict[str, str] | None = None) -> Config:
    path = path or ROOT / "config.yaml"
    user: dict = {}
    if path.exists():
        user = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data = _merge(DEFAULTS, user)
    v = data["video"]
    if v["min_seconds"] < 5 or v["max_seconds"] > 90 or v["min_seconds"] >= v["max_seconds"]:
        raise ValueError("config.yaml: video.min_seconds/max_seconds must satisfy 5 <= min < max <= 90")
    if data["language_mode"] not in ("auto", "en", "hi"):
        raise ValueError("config.yaml: language_mode must be auto, en or hi")
    pt = data["publishing"].get("post_time")
    if pt:
        import re as _re
        if not _re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", str(pt)):
            raise ValueError('config.yaml: publishing.post_time must look like "19:30"')
    cfg = Config(data=data)
    if env is not None:
        cfg.env = env
    return cfg
