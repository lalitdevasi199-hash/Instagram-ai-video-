"""Title, caption and hashtags optimised for Instagram discovery."""
from __future__ import annotations

import re

from .config import Config
from .llm import LLM
from .util import FatalError, log, strip_emoji

SYSTEM = (
    "You are an Instagram growth copywriter. You write captions that earn saves, shares and comments, "
    "never clickbait that the video does not deliver. You always answer with one JSON object."
)
MAX_CAPTION = 2200


def normalize_hashtag(tag: str) -> str | None:
    tag = strip_emoji(str(tag)).strip().lstrip("#")
    tag = re.sub(r"[^\w]", "", tag, flags=re.UNICODE)
    if not tag or tag.isdigit() or len(tag) > 40:
        return None
    return "#" + tag


def clean_hashtags(tags: list, count: int, always: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for t in list(always) + list(tags):
        n = normalize_hashtag(t)
        if n and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out[:count]


def build_caption(title: str, body: str, hashtags: list[str]) -> str:
    body = strip_emoji(body).strip()
    parts = [title.strip(), body, " ".join(hashtags)]
    caption = "\n\n".join(p for p in parts if p)
    if len(caption) > MAX_CAPTION:
        caption = caption[: MAX_CAPTION - 1].rsplit(" ", 1)[0]
    return caption


def write_caption(cfg: Config, llm: LLM, topic: dict, script: dict) -> dict:
    lang_name = {"en": "English", "hi": "Hindi (Devanagari) mixed with simple English where natural"}.get(topic["language"], topic["language"])
    narration = " ".join(s["narration"] for s in script["scenes"])
    count = cfg["hashtags"]["count"]
    prompt = f"""Write the Instagram post text for this Reel.

Reel title: {script['title']}
Topic: {topic['title']}
Narration (what the video says): {narration}
Language of the caption: {lang_name}
Audience: {cfg['audience']}

RULES
- "caption_body": 2-4 short lines. Line 1 expands the hook with a specific keyword people would search for.
  Then one line of value. Last line is a genuine question that invites comments. No emojis. Max 350 characters.
- "hashtags": exactly {count} relevant hashtags: a mix of 2 broad niche tags and the rest specific to the topic. No banned/spammy tags, no #fyp #viral #follow.
- "keywords": 5 search phrases people would type to find this (English).
- Do not promise anything the video does not show.

Return JSON: {{"caption_body": "...", "hashtags": ["#..."], "keywords": ["..."]}}"""
    for attempt in range(1, 3):
        raw = llm.generate_json(SYSTEM, prompt, temperature=0.7)
        body = str(raw.get("caption_body", "")).strip()
        tags = clean_hashtags(raw.get("hashtags") or [], count, cfg["hashtags"]["always_include"])
        if len(body) >= 20 and len(tags) >= min(3, count):
            return {
                "title": script["title"],
                "body": body[:600],
                "hashtags": tags,
                "keywords": [str(k)[:60] for k in (raw.get("keywords") or [])][:8],
                "text": build_caption(script["title"], body[:600], tags),
            }
        log.info("Caption attempt %d unusable (body=%d chars, tags=%d)", attempt, len(body), len(tags))
    raise FatalError("LLM could not produce a usable caption")
