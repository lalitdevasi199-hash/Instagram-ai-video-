"""`python -m autoreels doctor`: checks every dependency WITHOUT publishing anything."""
from __future__ import annotations

import asyncio
import shutil
import tempfile
from pathlib import Path

import requests

from .config import Config
from .ffutil import has_filter, probe
from .instagram import InstagramClient
from .llm import LLM
from .util import FatalError, http, run


def _check(results: list, name: str, fn) -> None:
    try:
        detail = fn()
        results.append((name, True, str(detail or "ok")[:160]))
    except Exception as e:  # noqa: BLE001
        results.append((name, False, f"{type(e).__name__}: {str(e)[:200]}"))


def run_doctor(cfg: Config) -> list[tuple[str, bool, str]]:
    res: list[tuple[str, bool, str]] = []

    def ffmpeg_ok():
        if not shutil.which("ffmpeg"):
            raise FatalError("ffmpeg missing")
        if not has_filter("ass"):
            raise FatalError("ffmpeg lacks the libass 'ass' filter (subtitles cannot be burned in)")
        return run(["ffmpeg", "-version"]).stdout.splitlines()[0][:60]
    _check(res, "FFmpeg + subtitles filter", ffmpeg_ok)

    def fonts_ok():
        p = run(["fc-list", ":lang=hi"], check=False)
        if "Devanagari" not in p.stdout:
            raise FatalError("no Devanagari font; Hindi subtitles may show boxes (the workflows install fonts-noto-core)")
        return "Devanagari font present"
    _check(res, "Fonts for Hindi", fonts_ok)

    def llm_ok():
        out = LLM(cfg).generate_json("Answer with JSON.", 'Return {"ok": true}', temperature=0)
        return f"LLM answered: {out}"
    _check(res, "Gemini/Groq LLM", llm_ok)

    def footage_ok():
        pexels, pixabay = cfg.secret("PEXELS_API_KEY"), cfg.secret("PIXABAY_API_KEY")
        if not (pexels or pixabay):
            raise FatalError("no footage key: set PIXABAY_API_KEY (or PEXELS_API_KEY)")
        found = []
        if pexels:
            r = http("GET", "https://api.pexels.com/videos/search", headers={"Authorization": pexels},
                     params={"query": "ocean", "per_page": 1, "orientation": "portrait"})
            found.append(f"Pexels: {len(r.json().get('videos', []))} video found")
        if pixabay:
            r = http("GET", "https://pixabay.com/api/videos/",
                     params={"key": pixabay, "q": "ocean", "per_page": 3})
            found.append(f"Pixabay: {len(r.json().get('hits', []))} video found")
        return "; ".join(found)
    _check(res, "Stock footage (Pexels/Pixabay)", footage_ok)

    def edge_ok():
        import edge_tts

        async def go():
            n = 0
            async for ch in edge_tts.Communicate("Hello from AutoReels", "en-US-AndrewNeural").stream():
                if ch["type"] == "audio":
                    n += len(ch["data"])
            return n
        n = asyncio.run(asyncio.wait_for(go(), 60))
        if n < 2000:
            raise FatalError("no audio returned")
        return f"{n} bytes of audio"
    _check(res, "Edge TTS voice", edge_ok)

    def ig_ok():
        ig = InstagramClient(cfg.secret("IG_USER_ID"), cfg.secret("IG_ACCESS_TOKEN"), base=cfg.ig_graph_base, version=cfg.ig_api_version)
        acc = ig.account()
        lim = ig.publishing_limit()
        return f"@{acc.get('username')}; publishing quota used: {lim.get('quota_usage', '?')}"
    _check(res, "Instagram login + publishing quota", ig_ok)

    def repo_public():
        repo = cfg.repo
        if not repo:
            return "skipped (not running inside GitHub Actions)"
        r = requests.get(f"https://api.github.com/repos/{repo}", timeout=20,
                         headers={"Authorization": f"Bearer {cfg.secret('GITHUB_TOKEN')}"} if cfg.secret("GITHUB_TOKEN") else {})
        if r.status_code != 200:
            raise FatalError(f"cannot read repo (HTTP {r.status_code})")
        if r.json().get("private"):
            raise FatalError("repository is PRIVATE: Instagram cannot download the video from it. Make the repo public.")
        return "repository is public"
    _check(res, "Repo public (video hosting)", repo_public)

    def render_test():
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "t.mp4"
            run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:d=1:r=30",
                 "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "1", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(out)])
            return f"test render ok ({probe(out)['video']['width']}x{probe(out)['video']['height']})"
    _check(res, "FFmpeg test render", render_test)
    return res


def format_results(results: list[tuple[str, bool, str]]) -> str:
    lines = []
    for name, ok, detail in results:
        lines.append(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
    return "\n".join(lines)
