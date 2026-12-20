"""Script writing: hook in the first 3 seconds, tight scenes, strong ending, stock-footage queries."""
from __future__ import annotations

import re

from .config import Config
from .llm import LLM
from .util import FatalError, log, strip_emoji

WORDS_PER_SEC = {"en": 2.6, "hi": 2.3}  # at tts_rate ~ +6%; the real duration is measured after TTS
SYSTEM = (
    "You write viral-quality but strictly truthful scripts for 15-30 second vertical videos. "
    "Voice: confident, conversational, zero filler. You always answer with one JSON object."
)


def word_budget(cfg: Config, lang: str) -> tuple[int, int]:
    wps = WORDS_PER_SEC.get(lang, 2.5)
    v = cfg["video"]
    # aim at ~85% of the max so TTS timing variance rarely overshoots; never below min
    lo = int((v["min_seconds"] + 2) * wps)
    hi = int((v["max_seconds"] - 3) * wps)
    return lo, max(hi, lo + 5)


def _prompt(cfg: Config, topic: dict, lo: int, hi: int, problems: list[str] | None = None) -> str:
    lang = topic["language"]
    lang_name = {"en": "English", "hi": "Hindi (Devanagari script)"}.get(lang, lang)
    ctx = topic.get("context")
    ground = (f"\nREFERENCE TEXT (use only facts supported by it or by very well-known common knowledge; "
              f"rewrite in your own words, never copy sentences):\n{ctx['text']}\n") if ctx else (
        "\nNo reference text is available: use ONLY facts you are highly certain about; if unsure, leave it out.\n")
    fix = ("\nYOUR PREVIOUS ATTEMPT WAS REJECTED FOR: " + "; ".join(problems) + ". Fix all of these.\n") if problems else ""
    return f"""Write the script for an Instagram Reel.

Topic: {topic['title']}
Angle: {topic['angle']}
Narration language: {lang_name}
Audience: {cfg['audience']}
{ground}{fix}
REQUIREMENTS
- Total narration: between {lo} and {hi} words (this decides the video length).
- Scene 1 is the HOOK: max 12 words, creates a curiosity gap or a surprising claim. No greetings, no "did you know".
- 4 to 7 scenes. The last scene is the ENDING: a satisfying payoff or a thought-provoking line that makes people want to replay or comment. No "like and subscribe".
- Plain spoken sentences. No emojis, hashtags, markdown, stage directions or numbering inside narration.
- Numbers and facts must be accurate. No medical/financial advice.
- "visual_query": 2-4 ENGLISH words describing concrete, filmable stock footage for that scene (e.g. "ocean waves aerial", "brain scan", "city timelapse night"). Never names of people, brands or abstract ideas.
- "style": 2-3 words for the mood (e.g. "mysterious, calm").

Return JSON:
{{"title": "catchy reel title, max 60 chars, in the narration language",
  "language": "{lang}",
  "style": "...",
  "scenes": [{{"narration": "...", "visual_query": "..."}}, ...]}}"""


def validate_script(cfg: Config, script: dict, lang: str) -> list[str]:
    problems: list[str] = []
    scenes = script.get("scenes")
    if not isinstance(scenes, list) or not 4 <= len(scenes) <= 8:
        return ["scenes must be a list of 4 to 7 items"]
    total = 0
    for i, s in enumerate(scenes, 1):
        if not isinstance(s, dict) or not str(s.get("narration", "")).strip():
            problems.append(f"scene {i} has no narration")
            continue
        if not str(s.get("visual_query", "")).strip():
            problems.append(f"scene {i} has no visual_query")
        total += len(str(s["narration"]).split())
    if problems:
        return problems
    first = len(str(scenes[0]["narration"]).split())
    if first > 14:
        problems.append(f"hook is {first} words; must be 12 or fewer")
    lo, hi = word_budget(cfg, lang)
    if total < lo - 4:
        problems.append(f"narration is {total} words; need at least {lo}")
    if total > hi + 4:
        problems.append(f"narration is {total} words; must be at most {hi}")
    blob = " ".join(str(s["narration"]) for s in scenes)
    if re.search(r"[#*_`\[\]{}<>]", blob):
        problems.append("narration contains markdown/hashtag symbols")
    if not str(script.get("title", "")).strip():
        problems.append("missing title")
    return problems


def clean_script(script: dict, lang: str) -> dict:
    scenes = []
    for s in script["scenes"]:
        narr = strip_emoji(str(s["narration"])).strip()
        narr = re.sub(r"\s+", " ", narr)
        scenes.append({"narration": narr, "visual_query": " ".join(re.sub(r"[^A-Za-z0-9 ]+", " ", str(s["visual_query"])).split())[:60]})
    title = re.sub(r"\s+", " ", strip_emoji(str(script["title"]))).strip()[:60]
    return {"title": title, "language": lang, "style": str(script.get("style", ""))[:60], "scenes": scenes}


def write_script(cfg: Config, llm: LLM, topic: dict, max_tries: int = 3) -> dict:
    lang = topic["language"]
    lo, hi = word_budget(cfg, lang)
    problems: list[str] | None = None
    for attempt in range(1, max_tries + 1):
        raw = llm.generate_json(SYSTEM, _prompt(cfg, topic, lo, hi, problems), temperature=0.8)
        problems = validate_script(cfg, raw, lang)
        if not problems:
            return clean_script(raw, lang)
        log.info("Script attempt %d rejected: %s", attempt, "; ".join(problems))
    raise FatalError("LLM could not produce a valid script: " + "; ".join(problems or []))


def shorten_script(cfg: Config, llm: LLM, script: dict, topic: dict, target_words: int) -> dict:
    """Ask the LLM to tighten a script that came out too long once voiced."""
    prompt = f"""This Reel script is too long when spoken. Rewrite it to about {target_words} words total,
keeping the same hook, facts, order of scenes and JSON shape.

{script}

Return the same JSON shape: {{"title","language","style","scenes":[{{"narration","visual_query"}}]}}"""
    raw = llm.generate_json(SYSTEM, prompt, temperature=0.4)
    cleaned = clean_script(raw, topic["language"])
    lo, hi = word_budget(cfg, topic["language"])
    if len(cleaned["scenes"]) < 3:
        raise FatalError("shortened script lost its scenes")
    return cleaned
