"""Test fixtures. Everything here is LOCAL: fake LLM, fake voice, synthetic clips, a mock Instagram server.

What is real in these tests: FFmpeg rendering, subtitles, state files, the Instagram client's HTTP logic.
What is simulated: Gemini/Groq answers, Edge TTS audio, Pexels clips, the Instagram server itself.
"""
from __future__ import annotations

import json
import random
import shutil
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from autoreels import media, tts
from autoreels.config import Config, load_config
from autoreels.ffutil import ffmpeg
from autoreels.instagram import InstagramClient
from autoreels.state import State

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


# ---------------------------------------------------------------- config / state
@pytest.fixture
def cfg(tmp_path) -> Config:
    c = load_config()
    c.env = {"AUTOREELS_DATA_DIR": str(tmp_path / "data"), "AUTOREELS_OUT_DIR": str(tmp_path / "out"),
             "PEXELS_API_KEY": "", "PIXABAY_API_KEY": ""}
    c.data["music"]["volume"] = 0.1
    c.data["timezone"] = "Asia/Kolkata"
    return c


@pytest.fixture
def state(cfg) -> State:
    return State(cfg.data_dir, cfg["timezone"])


# ---------------------------------------------------------------- fake LLM
def make_script(lang: str = "en", words: int = 55, title: str = "Octopus hearts") -> dict:
    per = [8, words // 4, words // 4, words // 4]
    per.append(words - sum(per))
    scenes = []
    for i, n in enumerate(per):
        text = " ".join(f"w{i}x{j}" if lang == "en" else f"शब्द{i}{j}" for j in range(n))
        scenes.append({"narration": text + ".", "visual_query": f"ocean scene {i}"})
    return {"title": title, "language": lang, "style": "calm", "scenes": scenes}


class FakeLLM:
    def __init__(self, topics: list[dict] | None = None, script_lang: str = "en"):
        self.topics = list(topics or [{"topic": "Why octopuses have three hearts", "angle": "blue blood", "language": "en",
                                       "search_terms": "octopus", "source": "evergreen"}])
        self.calls = {"topic": 0, "script": 0, "caption": 0, "shorten": 0}
        self.script_lang = script_lang

    def generate_json(self, system, prompt, temperature=0.9):
        if "Pick ONE topic" in prompt:
            self.calls["topic"] += 1
            return self.topics.pop(0)
        if "Write the script" in prompt:
            self.calls["script"] += 1
            return make_script(self.script_lang)
        if "too long when spoken" in prompt:
            self.calls["shorten"] += 1
            return make_script(self.script_lang, words=45)
        if "Write the Instagram post text" in prompt:
            self.calls["caption"] += 1
            return {"caption_body": "Octopuses really do have three hearts.\nTwo feed the gills.\nWhich animal surprised you most?",
                    "hashtags": ["#octopus", "#ocean", "marinebiology", "#facts", "#nature", "#extra"], "keywords": ["octopus hearts"]}
        raise AssertionError("unexpected prompt: " + prompt[:80])


# ---------------------------------------------------------------- fake voice + footage (real files, made by ffmpeg)
def fake_synth(cfg, text, language, workdir, rng=None):
    words = text.split()
    dur = max(len(words) / 2.6, 2.0)
    out = Path(workdir) / "voice.m4a"
    ffmpeg(["-f", "lavfi", "-i", f"sine=frequency=180:duration={dur:.2f}", "-af", "tremolo=f=5:d=0.9,volume=0.4",
            "-c:a", "aac", str(out)])
    return tts.Speech(out, dur, tts.estimate_words(words, 0.2, dur - 0.1), "fake-tts", "fake")


def make_fake_clip(path: Path, seconds: float = 6) -> None:
    ffmpeg(["-f", "lavfi", "-i", f"testsrc2=size=720x1280:rate=30:duration={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)])


def fake_fetch_clips(cfg, scenes, durations, workdir, topic_terms, seed, used=None, gradient_for=()):
    clips = []
    for i, _ in enumerate(scenes):
        if i in gradient_for:
            clips.append(None)
            continue
        p = Path(workdir) / f"clip_{i}.mp4"
        make_fake_clip(p, 4)
        clips.append(media.Clip("fake", str(i), "", "https://example.test/clip", "tester", 720, 1280, 4, str(p)))
    return clips


# ---------------------------------------------------------------- local media host
class LocalHost:
    """Serves uploaded videos over local HTTP, like raw.githubusercontent.com would."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        root_s = str(root)

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                f = Path(root_s) / self.path.lstrip("/")
                if not f.exists():
                    self.send_response(404); self.end_headers(); return
                data = f.read_bytes()
                self.send_response(200); self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.uploads: list[str] = []

    def upload(self, path: Path, job_id: str) -> str:
        shutil.copy(path, self.root / f"{job_id}.mp4")
        self.uploads.append(job_id)
        return f"{self.base}/{job_id}.mp4"


@pytest.fixture
def host(tmp_path):
    h = LocalHost(tmp_path / "hosted")
    yield h
    h.srv.shutdown()


# ---------------------------------------------------------------- mock Instagram server
class MockIG:
    """Implements the handful of graph.instagram.com endpoints we use, with failure injection."""

    def __init__(self, uid: str = "1789"):
        self.uid = uid
        self.token = "TESTTOKEN123456"
        self.containers: dict[str, dict] = {}
        self.media: list[dict] = []
        self.status_seq: dict[str, list[str]] = {}
        self.fail_next: list[tuple[str, int, dict]] = []   # (path-endswith, http status, json body)
        self.drop_publish_response = False                 # publish succeeds server-side but client gets HTTP 500
        self.requests: list[tuple[str, str, dict]] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def _json(self, status, obj):
                b = json.dumps(obj).encode()
                self.send_response(status); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

            def _handle(self, method):
                u = urllib.parse.urlparse(self.path)
                q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
                body = {}
                if method == "POST":
                    n = int(self.headers.get("Content-Length", 0))
                    body = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode()).items()}
                params = {**q, **body}
                path = u.path
                outer.requests.append((method, path, params))
                if params.get("access_token") != outer.token and not path.endswith("refresh_access_token"):
                    return self._json(400, {"error": {"message": "Invalid OAuth access token.", "code": 190}})
                for i, (suffix, status, obj) in enumerate(outer.fail_next):
                    if path.endswith(suffix):
                        outer.fail_next.pop(i)
                        return self._json(status, obj)
                if method == "GET" and path.endswith("/me"):
                    return self._json(200, {"user_id": outer.uid, "username": "tester", "account_type": "CREATOR"})
                if method == "GET" and path.endswith("content_publishing_limit"):
                    return self._json(200, {"data": [{"quota_usage": 1, "config": {"quota_total": 50}}]})
                if method == "GET" and path.endswith("refresh_access_token"):
                    return self._json(200, {"access_token": "REFRESHED_TOKEN_999", "token_type": "bearer", "expires_in": 5184000})
                if method == "POST" and path.endswith(f"/{outer.uid}/media"):
                    assert params["media_type"] == "REELS" and params["video_url"].startswith("http")
                    with urllib.request.urlopen(params["video_url"], timeout=10) as r:  # Instagram "cURLs" the file
                        size = len(r.read())
                    cid = f"C{len(outer.containers) + 1}"
                    outer.containers[cid] = {"caption": params["caption"], "video_bytes": size}
                    outer.status_seq[cid] = ["IN_PROGRESS", "FINISHED"]
                    return self._json(200, {"id": cid})
                if method == "POST" and path.endswith(f"/{outer.uid}/media_publish"):
                    cid = params["creation_id"]
                    if cid not in outer.containers:
                        return self._json(400, {"error": {"message": "Media ID is not available", "code": 24, "error_subcode": 2207006}})
                    mid = f"M{len(outer.media) + 1}"
                    outer.media.append({"id": mid, "caption": outer.containers[cid]["caption"],
                                        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000"),
                                        "permalink": f"https://instagram.test/reel/{mid}", "media_product_type": "REELS"})
                    if outer.drop_publish_response:
                        outer.drop_publish_response = False
                        return self._json(500, {"error": {"message": "Internal error", "code": 2}})
                    return self._json(200, {"id": mid})
                if method == "GET" and path.endswith(f"/{outer.uid}/media"):
                    return self._json(200, {"data": list(reversed(outer.media))})
                if method == "GET" and "fields" in q:
                    key = path.rsplit("/", 1)[-1]
                    if key in outer.containers:
                        seq = outer.status_seq[key]
                        code = seq.pop(0) if len(seq) > 1 else seq[0]
                        return self._json(200, {"status_code": code, "status": f"Status: {code}"})
                    for m in outer.media:
                        if m["id"] == key:
                            return self._json(200, {"permalink": m["permalink"]})
                return self._json(404, {"error": {"message": f"no route {method} {path}", "code": 100}})

            def do_GET(self): self._handle("GET")      # noqa: N802
            def do_POST(self): self._handle("POST")    # noqa: N802
            def log_message(self, *a): pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def client(self, sleep=lambda s: None) -> InstagramClient:
        return InstagramClient(self.uid, self.token, base=self.base, version="v25.0", sleep=sleep)


@pytest.fixture
def mock_ig():
    m = MockIG()
    yield m
    m.srv.shutdown()


@pytest.fixture
def rng():
    return random.Random(1)
