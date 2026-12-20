"""Topic discovery: gather free trend signals, let the LLM choose a fresh topic, enforce no-repeat.

Signals (all free, no key): Wikipedia most-read, Google Trends RSS, Hacker News front page.
If every source fails, the LLM brainstorms from the niche alone.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import timedelta
from typing import Any

from .config import Config
from .llm import LLM
from .state import State
from .util import FatalError, RetryableError, http, log, now_in, retry

_WIKI_SKIP = re.compile(r"^(Main[ _]Page|Special:|Wikipedia:|Portal:|Help:|File:|Category:|Talk:|Deaths[ _]in|List[ _]of)", re.I)


def _wikipedia_mostread(cfg: Config) -> list[dict]:
    day = now_in(cfg["timezone"]) - timedelta(days=2)  # newest complete day is usually 1-2 days back
    url = f"https://api.wikimedia.org/feed/v1/wikipedia/en/featured/{day:%Y/%m/%d}"
    data = retry(lambda: http("GET", url, timeout=25).json(), attempts=2, what="wikipedia feed")
    out = []
    for a in (data.get("mostread", {}).get("articles", []) or [])[:40]:
        title = (a.get("normalizedtitle") or a.get("title") or "").replace("_", " ")
        if not title or _WIKI_SKIP.match(title):
            continue
        out.append({"title": title, "source": "wikipedia_mostread", "hint": (a.get("description") or "")[:120]})
    tfa = data.get("tfa")
    if tfa and tfa.get("normalizedtitle"):
        out.append({"title": tfa["normalizedtitle"], "source": "wikipedia_featured", "hint": (tfa.get("description") or "")[:120]})
    return out


def _google_trends(cfg: Config) -> list[dict]:
    out: list[dict] = []
    for geo in cfg["trends_geo"]:
        url = f"https://trends.google.com/trending/rss?geo={geo}"
        try:
            xml = retry(lambda: http("GET", url, timeout=25).text, attempts=2, what=f"google trends {geo}")
            root = ET.fromstring(xml)
        except Exception as e:  # noqa: BLE001 - optional source
            log.warning("Google Trends %s unavailable: %s", geo, str(e)[:120])
            continue
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            news = [el.text for el in item.iter() if el.tag.endswith("news_item_title") and el.text]
            if title:
                out.append({"title": title, "source": f"google_trends_{geo}", "hint": (news[0] if news else "")[:120]})
    return out[:40]


def _hacker_news(cfg: Config) -> list[dict]:
    ids = retry(lambda: http("GET", "https://hacker-news.firebaseio.com/v0/topstories.json", timeout=20).json(),
                attempts=2, what="hacker news")[:15]
    out = []
    for i in ids:
        try:
            item = http("GET", f"https://hacker-news.firebaseio.com/v0/item/{i}.json", timeout=15).json()
        except Exception:  # noqa: BLE001
            continue
        if item and item.get("title") and item.get("type") == "story":
            out.append({"title": item["title"], "source": "hacker_news", "hint": ""})
    return out


SOURCES = {"wikipedia": _wikipedia_mostread, "google_trends": _google_trends, "hacker_news": _hacker_news}


def gather_candidates(cfg: Config) -> list[dict]:
    cands: list[dict] = []
    for name in cfg["topic_sources"]:
        fn = SOURCES.get(name)
        if not fn:
            log.warning("Unknown topic source '%s' ignored", name)
            continue
        try:
            got = fn(cfg)
            log.info("Topic source %s: %d candidates", name, len(got))
            cands.extend(got)
        except Exception as e:  # noqa: BLE001 - every source is optional
            log.warning("Topic source %s failed: %s", name, str(e)[:160])
    return cands


def wikipedia_context(query: str, max_chars: int = 1800) -> dict | None:
    """Fetch a short Wikipedia intro to ground the script in real text (reduces made-up facts)."""
    params = {
        "action": "query", "generator": "search", "gsrsearch": query, "gsrlimit": 1, "prop": "extracts|info",
        "inprop": "url", "exintro": 1, "explaintext": 1, "exchars": max_chars, "redirects": 1, "format": "json",
    }
    try:
        data = retry(lambda: http("GET", "https://en.wikipedia.org/w/api.php", params=params, timeout=20).json(),
                     attempts=2, what="wikipedia grounding")
    except Exception as e:  # noqa: BLE001
        log.warning("Grounding lookup failed: %s", str(e)[:120])
        return None
    pages = (data.get("query") or {}).get("pages") or {}
    for p in pages.values():
        if p.get("extract"):
            return {"title": p.get("title"), "text": p["extract"].strip(), "url": p.get("fullurl")}
    return None


SYSTEM = (
    "You are the head of content for a popular short-form video channel. You choose topics that make people "
    "stop scrolling: genuinely surprising, true, easy to explain in 20 seconds. You always answer with one JSON object."
)


def _prompt(cfg: Config, cands: list[dict], recent: list[str], rejected: list[str]) -> str:
    cand_lines = "\n".join(f"- {c['title']}" + (f" ({c['hint']})" if c["hint"] else "") + f" [{c['source']}]" for c in cands[:70])
    langs = ", ".join(cfg["languages"]) if cfg["language_mode"] == "auto" else cfg["language_mode"]
    return f"""Pick ONE topic for today's Instagram Reel (15-30 seconds).

Channel niche: {cfg['niche']}
Audience: {cfg['audience']}
Allowed languages: {langs} (choose the one that best fits the topic and audience)

Today's trend signals (inspiration only; you may use one, combine, or pick a related evergreen curiosity):
{cand_lines or '(none available - brainstorm from the niche)'}

STRICT RULES
- The topic must be factual and verifiable (no rumours, no unverified claims, no made-up statistics).
- Avoid: {'; '.join(cfg['avoid']) or 'nothing special'}.
- Do not choose anything similar to these already-published topics:
{chr(10).join('  * ' + t for t in recent[-80:]) or '  (none yet)'}
- Also rejected just now as duplicates: {', '.join(rejected) or 'none'}.
- Prefer a specific angle ("Why octopuses have three hearts") over a broad subject ("Octopuses").

Return JSON with exactly these keys:
{{"topic": "specific, curiosity-driven topic in English (max 90 chars)",
  "angle": "the surprising angle in one sentence",
  "language": "one of the allowed language codes",
  "search_terms": "2-5 English words to look the subject up on Wikipedia",
  "source": "which signal inspired it, or 'evergreen'"}}"""


def pick_topic(cfg: Config, llm: LLM, state: State, max_tries: int = 5) -> dict:
    cands = gather_candidates(cfg)
    recent = state.recent_topic_titles()
    rejected: list[str] = []
    for attempt in range(1, max_tries + 1):
        obj = llm.generate_json(SYSTEM, _prompt(cfg, cands, recent, rejected), temperature=1.0)
        topic = str(obj.get("topic", "")).strip()
        lang = str(obj.get("language", "en")).strip().lower()
        if cfg["language_mode"] != "auto":
            lang = cfg["language_mode"]
        if lang not in cfg["languages"] and cfg["language_mode"] == "auto":
            lang = cfg["languages"][0]
        if len(topic) < 8:
            rejected.append(topic or "(empty)")
            continue
        dup = state.find_duplicate(topic)
        if dup:
            log.info("Topic '%s' duplicates '%s' (try %d/%d)", topic, dup, attempt, max_tries)
            rejected.append(topic)
            continue
        ctx = wikipedia_context(str(obj.get("search_terms") or topic))
        return {
            "title": topic, "angle": str(obj.get("angle", "")), "language": lang,
            "source": str(obj.get("source", "unknown")), "context": ctx,
        }
    raise FatalError("Could not find a non-duplicate topic after several tries: " + "; ".join(rejected))
