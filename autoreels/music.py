"""Background music that is legal by construction.

1. If you add your own royalty-free tracks to assets/music/ they are used (you must own the licence).
2. Otherwise an ambient pad is synthesised with FFmpeg (no copyrighted audio involved).
"""
from __future__ import annotations

import random
from pathlib import Path

from .config import Config
from .ffutil import ffmpeg

# (root Hz, chord ratios) - simple consonant pads
CHORDS = [
    (110.00, (1, 1.2599, 1.4983, 2.0)),    # A minor
    (130.81, (1, 1.2599, 1.4983, 2.0)),    # C minor
    (98.00, (1, 1.2599, 1.4983, 1.8877)),  # G minor 7
    (87.31, (1, 1.2599, 1.4983, 2.0)),     # F minor
    (116.54, (1, 1.2599, 1.4983, 1.8877)), # Bb minor 7
]


def synth_pad(path: Path, seconds: float, seed: int) -> Path:
    rng = random.Random(seed)
    root, ratios = rng.choice(CHORDS)
    d = f"{seconds:.2f}"
    inputs: list[str] = []
    for r in ratios:
        inputs += ["-f", "lavfi", "-i", f"sine=frequency={root * r:.2f}:duration={d}"]
    n = len(ratios)
    fc = (
        "".join(f"[{i}]" for i in range(n))
        + f"amix=inputs={n}:normalize=0,tremolo=f={rng.choice([0.2, 0.3, 0.4])}:d=0.35,"
        "lowpass=f=1400,aecho=0.8:0.6:600:0.35,"
        f"afade=t=in:d=1.5,afade=t=out:st={max(seconds - 2.0, 0):.2f}:d=2,volume=0.8"
    )
    ffmpeg([*inputs, "-filter_complex", fc, "-ac", "2", "-ar", "44100", "-c:a", "aac", "-b:a", "128k", str(path)])
    return path


def make_music(cfg: Config, workdir: Path, seconds: float, seed: int) -> Path | None:
    if cfg["music"]["volume"] <= 0:
        return None
    out = workdir / "music.m4a"
    tracks: list[Path] = []
    if cfg["music"]["use_user_tracks"] and cfg.music_dir.exists():
        tracks = [p for p in cfg.music_dir.iterdir() if p.suffix.lower() in (".mp3", ".m4a", ".wav", ".ogg", ".aac")]
    if tracks:
        track = random.Random(seed).choice(sorted(tracks))
        ffmpeg(["-stream_loop", "-1", "-i", str(track), "-t", f"{seconds:.2f}",
                "-af", f"afade=t=in:d=1,afade=t=out:st={max(seconds - 2, 0):.2f}:d=2",
                "-ac", "2", "-ar", "44100", "-c:a", "aac", "-b:a", "128k", str(out)])
        return out
    return synth_pad(out, seconds, seed)
