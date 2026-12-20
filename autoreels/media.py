"""Free, legally usable stock footage: Pexels (primary) and Pixabay (fallback).

Both services allow free use of their videos without attribution under their own licences
(https://www.pexels.com/license/ and https://pixabay.com/service/license-summary/).
We still store the creator and page URL of every clip in the job log.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, asdict
from pathlib import Path

import requests

from .config import Config
from .util import FatalError, RetryableError, http, log, retry

MAX_DOWNLOAD = 80 * 1024 * 1024


@dataclass
class Clip:
    source: str
    id: str
    download_url: str
    page_url: str
    creator: str
    width: int
    height: int
    duration: float
    path: str | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("download_url", None)  # keep logs short; page_url identifies the clip
        return d


def _pick_pexels_file(video: dict) -> dict | None:
    files = [f for f in video.get("video_files", []) if f.get("file_type") == "video/mp4" and f.get("link")]
    if not files:
        return None
    portrait = [f for f in files if (f.get("height") or 0) >= (f.get("width") or 0)]
    pool = portrait or files
    # closest to 1080 wide, but at least 540 so it is not blurry
    good = [f for f in pool if (f.get("width") or 0) >= 540] or pool
    return min(good, key=lambda f: abs((f.get("width") or 0) - 1080))


def search_pexels(key: str, query: str, per_page: int = 15) -> list[Clip]:
    r = retry(lambda: http("GET", "https://api.pexels.com/videos/search", timeout=25, headers={"Authorization": key},
                           params={"query": query, "orientation": "portrait", "size": "medium", "per_page": per_page}),
              attempts=3, what=f"pexels '{query}'")
    out = []
    for v in r.json().get("videos", []):
        f = _pick_pexels_file(v)
        if f:
            out.append(Clip("pexels", str(v["id"]), f["link"], v.get("url", ""), (v.get("user") or {}).get("name", ""),
                            int(f.get("width") or 0), int(f.get("height") or 0), float(v.get("duration") or 0)))
    return out


def search_pixabay(key: str, query: str, per_page: int = 15) -> list[Clip]:
    r = retry(lambda: http("GET", "https://pixabay.com/api/videos/", timeout=25,
                           params={"key": key, "q": query, "per_page": per_page, "safesearch": "true", "video_type": "film"}),
              attempts=3, what=f"pixabay '{query}'")
    out = []
    for h in r.json().get("hits", []):
        vids = h.get("videos") or {}
        v = vids.get("medium") or vids.get("large") or vids.get("small")
        if v and v.get("url"):
            out.append(Clip("pixabay", str(h["id"]), v["url"], h.get("pageURL", ""), h.get("user", ""),
                            int(v.get("width") or 0), int(v.get("height") or 0), float(h.get("duration") or 0)))
    # prefer vertical clips; keep landscape (we centre-crop) at the end
    out.sort(key=lambda c: 0 if c.height >= c.width else 1)
    return out


def download(url: str, dest: Path) -> None:
    def go() -> None:
        try:
            with requests.get(url, stream=True, timeout=60, headers={"User-Agent": "AutoReelsAI/1.0"}) as r:
                if r.status_code == 429 or r.status_code >= 500:
                    raise RetryableError(f"download HTTP {r.status_code}")
                if r.status_code >= 400:
                    raise FatalError(f"download HTTP {r.status_code}")
                size = 0
                with open(dest, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        size += len(chunk)
                        if size > MAX_DOWNLOAD:
                            raise FatalError("clip larger than 80 MB, skipped")
                        f.write(chunk)
        except (requests.ConnectionError, requests.Timeout) as e:
            raise RetryableError(f"download: {type(e).__name__}") from e
    retry(go, attempts=3, base=2.0, what="clip download")
    if dest.stat().st_size < 10_000:
        raise FatalError("downloaded clip is too small")


def _queries(scene_query: str, topic_terms: str) -> list[str]:
    words = scene_query.split()
    qs = [scene_query]
    if len(words) > 2:
        qs.append(" ".join(words[:2]))
        qs.append(" ".join(words[-2:]))
    if topic_terms:
        qs.append(topic_terms)
    qs.append("abstract background")
    seen, out = set(), []
    for q in qs:
        if q and q not in seen:
            seen.add(q)
            out.append(q)
    return out


def fetch_clips(cfg: Config, scenes: list[dict], durations: list[float], workdir: Path, topic_terms: str,
                seed: int, used: set[str] | None = None) -> list[Clip | None]:
    """One clip per scene (None => renderer draws a gradient). Avoids reusing a clip within a video."""
    pexels, pixabay = cfg.secret("PEXELS_API_KEY"), cfg.secret("PIXABAY_API_KEY")
    if not (pexels or pixabay):
        log.warning("No PEXELS_API_KEY / PIXABAY_API_KEY: using gradient backgrounds (add a Pexels key for real footage)")
    rng = random.Random(seed)
    used = used if used is not None else set()
    result: list[Clip | None] = []
    for i, (scene, need) in enumerate(zip(scenes, durations)):
        chosen: Clip | None = None
        for q in _queries(scene["visual_query"], topic_terms):
            cands: list[Clip] = []
            for name, key, fn in (("pexels", pexels, search_pexels), ("pixabay", pixabay, search_pixabay)):
                if not key:
                    continue
                try:
                    cands.extend(fn(key, q))
                except (FatalError, RetryableError) as e:
                    log.warning("%s search '%s' failed: %s", name, q, str(e)[:120])
            cands = [c for c in cands if f"{c.source}:{c.id}" not in used]
            if not cands:
                continue
            long_enough = [c for c in cands if c.duration >= need - 0.5] or cands
            chosen = rng.choice(long_enough[:5])
            break
        if chosen:
            dest = workdir / f"clip_{i}.mp4"
            try:
                download(chosen.download_url, dest)
                chosen.path = str(dest)
                used.add(f"{chosen.source}:{chosen.id}")
                log.info("Scene %d: %s clip %s (%s)", i + 1, chosen.source, chosen.id, scene["visual_query"])
            except (FatalError, RetryableError) as e:
                log.warning("Scene %d download failed (%s) - gradient fallback", i + 1, str(e)[:100])
                chosen = None
        else:
            log.warning("Scene %d: no footage found for '%s' - gradient fallback", i + 1, scene["visual_query"])
        result.append(chosen)
    return result
