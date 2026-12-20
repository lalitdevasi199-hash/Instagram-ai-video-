"""Voice-over: Edge TTS (free) with word timings; gTTS and espeak-ng as fallbacks."""
from __future__ import annotations

import asyncio
import random
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config
from .ffutil import duration
from .util import FatalError, RetryableError, log, retry, run


@dataclass
class Speech:
    path: Path
    duration: float
    words: list[tuple[str, float, float]] = field(default_factory=list)  # (token, start, end) per narration token
    engine: str = "edge-tts"
    voice: str = ""


def estimate_words(tokens: list[str], t0: float, t1: float) -> list[tuple[str, float, float]]:
    """Spread tokens over [t0, t1] proportionally to their length (used when the engine gives no timings)."""
    if not tokens:
        return []
    weights = [len(t) + 1 for t in tokens]
    total = sum(weights)
    out, cur = [], t0
    for tok, w in zip(tokens, weights):
        dur = (t1 - t0) * w / total
        out.append((tok, cur, cur + dur))
        cur += dur
    return out


def align_words(tokens: list[str], boundaries: list[tuple[str, float, float]], total: float) -> list[tuple[str, float, float]]:
    """Map our narration tokens to engine word boundaries; fall back to proportional if counts differ."""
    if boundaries and len(boundaries) == len(tokens):
        return [(tok, b[1], b[2]) for tok, b in zip(tokens, boundaries)]
    if boundaries:
        return estimate_words(tokens, boundaries[0][1], max(boundaries[-1][2], boundaries[0][1] + 0.5))
    return estimate_words(tokens, 0.1, max(total - 0.1, 0.5))


async def _edge(text: str, voice: str, rate: str, out: Path) -> list[tuple[str, float, float]]:
    import edge_tts  # imported lazily so unit tests do not need network libs

    comm = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary")
    words: list[tuple[str, float, float]] = []
    with open(out, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 1e7
                words.append((chunk["text"], start, start + chunk["duration"] / 1e7))
    return words


def _edge_sync(text: str, voice: str, rate: str, out: Path) -> list[tuple[str, float, float]]:
    try:
        words = asyncio.run(asyncio.wait_for(_edge(text, voice, rate, out), timeout=120))
    except Exception as e:  # noqa: BLE001 - edge-tts raises many types
        raise RetryableError(f"edge-tts: {type(e).__name__}: {str(e)[:150]}") from e
    if not out.exists() or out.stat().st_size < 2000:
        raise RetryableError("edge-tts produced no audio")
    return words


def _gtts(text: str, lang: str, out: Path) -> None:
    from gtts import gTTS

    try:
        gTTS(text=text, lang=lang).save(str(out))
    except Exception as e:  # noqa: BLE001
        raise RetryableError(f"gTTS: {type(e).__name__}: {str(e)[:150]}") from e


def _espeak(text: str, lang: str, out: Path) -> None:
    if not shutil.which("espeak-ng"):
        raise FatalError("espeak-ng not installed")
    run(["espeak-ng", "-v", lang, "-s", "155", "-w", str(out), text])


def synthesize(cfg: Config, text: str, language: str, workdir: Path, rng: random.Random | None = None) -> Speech:
    rng = rng or random.Random()
    voices = cfg["voices"].get(language) or cfg["voices"]["en"]
    voice = rng.choice(voices)
    tokens = text.split()
    errors: list[str] = []

    # 1) Edge TTS (best quality, gives word timings). Try the chosen voice, then the others.
    for v in [voice] + [x for x in voices if x != voice]:
        out = workdir / "voice.mp3"
        try:
            words = retry(lambda: _edge_sync(text, v, cfg["tts_rate"], out), attempts=3, base=3.0, what=f"edge-tts {v}")
            d = duration(out)
            log.info("TTS: edge-tts voice=%s duration=%.1fs boundaries=%d tokens=%d", v, d, len(words), len(tokens))
            return Speech(out, d, align_words(tokens, words, d), "edge-tts", v)
        except RetryableError as e:
            errors.append(str(e)[:120])

    # 2) gTTS (unofficial Google Translate voice; no timings)
    try:
        out = workdir / "voice_gtts.mp3"
        retry(lambda: _gtts(text, language, out), attempts=2, base=3.0, what="gTTS")
        d = duration(out)
        log.warning("TTS fallback: gTTS (Edge TTS failed: %s)", errors[-1] if errors else "?")
        return Speech(out, d, align_words(tokens, [], d), "gtts", language)
    except RetryableError as e:
        errors.append(str(e)[:120])

    # 3) espeak-ng (offline, robotic, last resort)
    try:
        out = workdir / "voice_espeak.wav"
        _espeak(text, language, out)
        d = duration(out)
        log.warning("TTS fallback: espeak-ng")
        return Speech(out, d, align_words(tokens, [], d), "espeak-ng", language)
    except FatalError as e:
        errors.append(str(e)[:120])
    raise FatalError("All TTS engines failed: " + " | ".join(errors))
