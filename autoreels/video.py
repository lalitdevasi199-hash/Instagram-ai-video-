"""FFmpeg video assembly: scene clips -> concat -> subtitles + voice + music -> 1080x1920 H.264/AAC MP4."""
from __future__ import annotations

import random
from pathlib import Path

from .config import Config
from .ffutil import ffmpeg, has_filter, probe
from .media import Clip
from .music import make_music
from .subtitles import write_ass
from .tts import Speech
from .util import FatalError, log

TAIL_SECONDS = 0.6
MIN_SCENE = 1.0

PALETTES = [("#0f2027", "#2c5364"), ("#1f1c2c", "#928dab"), ("#232526", "#414345"), ("#0f0c29", "#302b63"),
            ("#134e5e", "#71b280"), ("#2c3e50", "#fd746c")]


def scene_durations(scenes: list[dict], speech: Speech, total: float) -> list[float]:
    """Each scene lasts from the first word it speaks until the first word of the next scene."""
    counts = [len(s["narration"].split()) for s in scenes]
    starts: list[float] = []
    idx = 0
    for i, c in enumerate(counts):
        if i == 0:
            starts.append(0.0)
        else:
            starts.append(speech.words[idx][1] if idx < len(speech.words) else starts[-1] + 2.0)
        idx += c
    ends = starts[1:] + [total]
    durs = [max(e - s, MIN_SCENE) for s, e in zip(starts, ends)]
    # keep the sum equal to total (distribute rounding from MIN_SCENE enforcement on the longest scene)
    diff = sum(durs) - total
    if abs(diff) > 0.01:
        j = max(range(len(durs)), key=lambda k: durs[k])
        durs[j] = max(durs[j] - diff, MIN_SCENE)
    return durs


def _segment(clip: Clip | None, dur: float, out: Path, cfg: Config, seed: int) -> None:
    v = cfg["video"]
    w, h, fps = v["width"], v["height"], v["fps"]
    enc = ["-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(fps), str(out)]
    if clip and clip.path:
        vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps={fps},format=yuv420p"
        ffmpeg(["-stream_loop", "-1", "-i", clip.path, "-t", f"{dur:.3f}", "-vf", vf, *enc])
        return
    c0, c1 = random.Random(seed).choice(PALETTES)
    if has_filter("gradients"):
        src = f"gradients=s={w}x{h}:r={fps}:d={dur:.3f}:c0={c0}:c1={c1}:speed=0.02:seed={seed % 1000}"
    else:
        src = f"color=c={c0}:s={w}x{h}:r={fps}:d={dur:.3f}"
    ffmpeg(["-f", "lavfi", "-i", src, *enc])


def render_reel(cfg: Config, *, title: str, scenes: list[dict], speech: Speech, clips: list[Clip | None],
                workdir: Path, out_path: Path, language: str, seed: int) -> dict:
    """Render the final Reel. Returns the ffprobe summary of the output."""
    v = cfg["video"]
    w, h, fps = v["width"], v["height"], v["fps"]
    total = speech.duration + TAIL_SECONDS
    if total < v["min_seconds"]:
        extra = min(v["min_seconds"] - total, 4.0)
        total += extra
        log.info("Speech is short (%.1fs); holding the last frame %.1fs to reach the minimum length", speech.duration, extra)
    durs = scene_durations(scenes, speech, total)

    segs: list[Path] = []
    for i, (clip, d) in enumerate(zip(clips, durs)):
        seg = workdir / f"seg_{i}.mp4"
        _segment(clip, d, seg, cfg, seed + i)
        segs.append(seg)
    listing = workdir / "segments.txt"
    listing.write_text("".join(f"file '{s.name}'\n" for s in segs), encoding="utf-8")
    base = workdir / "base.mp4"
    ffmpeg(["-f", "concat", "-safe", "0", "-i", "segments.txt", "-c", "copy", base.name], cwd=workdir)

    font = cfg["fonts"].get(language) or cfg["fonts"]["en"]
    write_ass(workdir / "subs.ass", speech.words, title, font, total, w, h)

    music = make_music(cfg, workdir, total + 1, seed)
    vol = cfg["music"]["volume"]
    loud = "loudnorm=I=-16:TP=-1.5:LRA=11"
    vfilter = f"[0:v]ass=subs.ass,fade=t=in:st=0:d=0.3,fade=t=out:st={max(total - 0.4, 0):.2f}:d=0.4[v]"
    inputs = ["-i", base.name, "-i", str(speech.path)]
    if music:
        inputs += ["-i", str(music)]
        afilter = (f"[1:a]aresample=44100,apad=whole_dur={total:.2f}[vo];"
                   f"[2:a]aresample=44100,volume={vol}[bg];"
                   f"[vo][bg]amix=inputs=2:duration=longest:normalize=0,{loud}[a]")
    else:
        afilter = f"[1:a]aresample=44100,apad=whole_dur={total:.2f},{loud}[a]"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg([*inputs, "-filter_complex", f"{vfilter};{afilter}", "-map", "[v]", "-map", "[a]", "-t", f"{total:.2f}",
            "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-r", str(fps), "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-movflags", "+faststart", str(out_path)],
           cwd=workdir)
    info = validate_output(cfg, out_path)
    log.info("Rendered %s: %.1fs %dx%d %.1f MB", out_path.name, info["duration"], info["video"]["width"],
             info["video"]["height"], info["size"] / 1e6)
    return info


def validate_output(cfg: Config, path: Path) -> dict:
    """Fail loudly if the file would be rejected by Instagram or misses our own targets."""
    v = cfg["video"]
    info = probe(path)
    vs, au = info["video"], info["audio"]
    problems = []
    if not vs or vs["codec"] != "h264":
        problems.append("video is not H.264")
    elif (vs["width"], vs["height"]) != (v["width"], v["height"]):
        problems.append(f"size is {vs['width']}x{vs['height']}")
    elif vs["height"] * 9 != vs["width"] * 16:
        problems.append("not 9:16")
    if not au or au["codec"] != "aac":
        problems.append("audio is not AAC")
    if info["duration"] < 3 or info["duration"] > 90:
        problems.append(f"duration {info['duration']:.1f}s outside Instagram's 3-90s")
    if info["size"] > 250 * 1024 * 1024:
        problems.append("file larger than 250 MB")
    if problems:
        raise FatalError("Rendered video failed validation: " + "; ".join(problems))
    if not (v["min_seconds"] - 1 <= info["duration"] <= v["max_seconds"] + 2):
        log.warning("Video length %.1fs is outside the %d-%ds target", info["duration"], v["min_seconds"], v["max_seconds"])
    return info
