"""Burned-in subtitles (ASS): word-by-word highlight + title card for the first seconds."""
from __future__ import annotations

import re
from pathlib import Path

from .util import strip_emoji

PUNCT_BREAK = re.compile(r"[.,!?;:।…]$")


def ass_time(t: float) -> str:
    t = max(t, 0.0)
    cs = int(round(t * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def esc(text: str) -> str:
    text = strip_emoji(text).replace("\\", "").replace("{", "(").replace("}", ")")
    return text.replace("\n", " ").strip()


def chunk_words(words: list[tuple[str, float, float]], max_words: int = 3, max_chars: int = 24) -> list[list[tuple[str, float, float]]]:
    chunks: list[list[tuple[str, float, float]]] = []
    cur: list[tuple[str, float, float]] = []
    for w in words:
        if cur and (len(cur) >= max_words or sum(len(x[0]) + 1 for x in cur) + len(w[0]) > max_chars):
            chunks.append(cur)
            cur = []
        cur.append(w)
        if PUNCT_BREAK.search(w[0]):
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def build_ass(words: list[tuple[str, float, float]], title: str, font: str, total: float,
              width: int = 1080, height: int = 1920) -> str:
    hi, base = r"{\1c&H00E5FF&}", r"{\1c&HFFFFFF&}"
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},80,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,2,70,70,520,1
Style: Title,{font},60,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,8,80,80,260,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines: list[str] = []
    title = esc(title)
    if title:
        lines.append(f"Dialogue: 1,{ass_time(0)},{ass_time(min(3.2, total))},Title,,0,0,0,,{{\\fad(200,300)}}{title}")
    chunks = chunk_words(words)
    for ci, chunk in enumerate(chunks):
        chunk_end = chunk[-1][2] + 0.12
        if ci + 1 < len(chunks):
            chunk_end = min(chunk_end, chunks[ci + 1][0][1])
        for wi, (_, start, end) in enumerate(chunk):
            nxt = chunk[wi + 1][1] if wi + 1 < len(chunk) else chunk_end
            nxt = max(nxt, start + 0.05)
            text = " ".join((hi + esc(w) + base) if j == wi else esc(w) for j, (w, _, _) in enumerate(chunk))
            lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(nxt)},Default,,0,0,0,,{text}")
    return header + "\n".join(lines) + "\n"


def write_ass(path: Path, *args, **kw) -> Path:
    path.write_text(build_ass(*args, **kw), encoding="utf-8")
    return path
