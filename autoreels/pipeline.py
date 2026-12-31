"""End-to-end orchestration with resumable, idempotent stages.

Stages saved in the job file: topic -> script -> caption -> render -> host -> container -> published.
A failed job keeps everything it already produced and is resumed by the next run.
"""
from __future__ import annotations

import random
import shutil
import time
import traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import captions, instagram, media, notify as notify_mod, scriptwriter, topics, tts, video
from .config import Config
from .ffutil import require_binaries
from .instagram import IGAuthError, IGBlocked, IGRateLimit, InstagramClient
from .llm import LLM
from .state import State
from .token_refresh import days_until_expiry
from .util import FatalError, RetryableError, log, now_in, redact


@dataclass
class Services:
    """Everything the pipeline talks to. Tests replace these with local fakes."""
    llm: Any = None
    ig: InstagramClient | None = None
    host: Any = None
    pick_topic: Callable = topics.pick_topic
    write_script: Callable = scriptwriter.write_script
    shorten_script: Callable = scriptwriter.shorten_script
    write_caption: Callable = captions.write_caption
    synthesize: Callable = tts.synthesize
    fetch_clips: Callable = media.fetch_clips
    render: Callable = video.render_reel
    notify: Callable = notify_mod.notify


def _advice(exc: Exception) -> str:
    if isinstance(exc, IGAuthError):
        return "Instagram token is invalid or expired. Generate a new token in the Meta app dashboard and update the IG_ACCESS_TOKEN secret."
    if isinstance(exc, IGRateLimit):
        return "Instagram rate/daily limit reached. The job will be retried automatically."
    if isinstance(exc, IGBlocked):
        return "Instagram restricted the account or action. Open the Instagram app and check for notices."
    return "The job is saved and will be retried on the next scheduled run."


def window_gate(cfg: Config, now: datetime | None = None) -> tuple[str, float]:
    """Decide when a ready Reel may go live, so it posts when people are online.

    Returns ("now", 0) inside the posting window, ("sleep", seconds) when the window opens soon enough to wait
    inside this run, or ("defer", seconds) when it is too far away (the job is kept and a later run resumes it).
    """
    pub = cfg["publishing"]
    post_time = pub.get("post_time")
    if not post_time:
        return "now", 0.0
    hh, mm = (int(x) for x in str(post_time).split(":"))
    now = now or datetime.now(ZoneInfo(cfg["timezone"]))
    start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    end = start + timedelta(hours=float(pub.get("post_window_hours", 3)))
    if now < start:
        wait = (start - now).total_seconds()
        return ("sleep" if wait <= float(pub.get("max_wait_minutes", 300)) * 60 else "defer"), wait
    if now <= end:
        return "now", 0.0
    return "defer", (start + timedelta(days=1) - now).total_seconds()


def _new_job(cfg: Config, state: State, svc: Services, custom_topic: dict | None = None) -> dict:
    topic = custom_topic or svc.pick_topic(cfg, svc.llm, state)
    job = {"id": state.new_job_id(), "status": "new", "attempts": 0, "stage": "topic", "topic": topic, "errors": []}
    state.reserve_topic(topic["title"], job["id"], topic["language"], topic["source"])
    state.save_job(job)
    state.log_event({"event": "topic_selected", "job_id": job["id"], "topic": topic["title"], "language": topic["language"],
                     "source": topic["source"]})
    return job


def _render_job(cfg: Config, svc: Services, job: dict, workdir: Path) -> Path:
    topic, script = job["topic"], job["script"]
    seed = int(job["id"].replace("-", "")[-8:], 16) % 10_000_000
    rng = random.Random(seed)
    lang = topic["language"]
    narration = " ".join(s["narration"] for s in script["scenes"])
    speech = svc.synthesize(cfg, narration, lang, workdir, rng)
    max_s = cfg["video"]["max_seconds"]
    if speech.duration + video.TAIL_SECONDS > max_s + 1.0:
        wps = len(narration.split()) / max(speech.duration, 1)
        target = int((max_s - 2.5) * wps)
        log.info("Voice-over is %.1fs (max %ds): asking the LLM to shorten to ~%d words", speech.duration, max_s, target)
        script = svc.shorten_script(cfg, svc.llm, script, topic, target)
        job["script"] = script
        narration = " ".join(s["narration"] for s in script["scenes"])
        speech = svc.synthesize(cfg, narration, lang, workdir, rng)
    job["tts"] = {"engine": speech.engine, "voice": speech.voice, "seconds": round(speech.duration, 2)}
    total = speech.duration + video.TAIL_SECONDS
    durs = video.scene_durations(script["scenes"], speech, max(total, cfg["video"]["min_seconds"]))
    terms = " ".join(topic["title"].split()[:3])
    clips = svc.fetch_clips(cfg, script["scenes"], durs, workdir, terms, seed)
    out = workdir / "reel.mp4"
    info = svc.render(cfg, title=script["title"], scenes=script["scenes"], speech=speech, clips=clips,
                      workdir=workdir, out_path=out, language=lang, seed=seed)
    job["video"] = {"seconds": round(info["duration"], 2), "bytes": info["size"]}
    job["clips"] = [c.to_dict() if c else None for c in clips]
    return out


def _execute(cfg: Config, state: State, svc: Services, job: dict, *, publish: bool, respect_window: bool = False) -> str | None:
    workdir = cfg.out_dir / job["id"]
    workdir.mkdir(parents=True, exist_ok=True)
    topic = job["topic"]

    if "script" not in job:
        job["stage"] = "script"
        job["script"] = svc.write_script(cfg, svc.llm, topic)
        state.save_job(job)
    if "caption" not in job:
        job["stage"] = "caption"
        job["caption"] = svc.write_caption(cfg, svc.llm, topic, job["script"])
        state.save_job(job)
    caption = job["caption"]["text"]
    ig = svc.ig

    # Already published (e.g. run died after publishing)? Never publish twice.
    if job.get("media_id"):
        _finish(cfg, state, svc, job, job["media_id"], job.get("permalink", ""))
        return
    if publish and ig and job["attempts"] > 1:
        found = ig.find_published(caption)
        if found:
            log.info("Instagram already has this Reel (%s); marking the job as published", found["id"])
            _finish(cfg, state, svc, job, str(found["id"]), found.get("permalink", ""))
            return

    # Resume an existing container if it is still usable
    container_id = job.get("container_id")
    if container_id and publish and ig:
        code, _ = ig.container_status(container_id)
        if code in ("FINISHED", "IN_PROGRESS"):
            log.info("Resuming existing Instagram container %s (%s)", container_id, code)
        else:
            log.info("Container %s is %s; creating a new one", container_id, code)
            container_id = None
            job.pop("container_id", None)

    if not container_id:
        job["stage"] = "render"
        video_path = _render_job(cfg, svc, job, workdir)
        state.save_job(job)
        if not publish:
            job["status"] = "rendered"
            job["stage"] = "rendered"
            state.save_job(job)
            state.log_event({"event": "rendered", "job_id": job["id"], "topic": topic["title"], "title": job["script"]["title"],
                             "video": job["video"], "dry_run": True})
            log.info("Dry run finished. Video: %s", video_path)
            return
        job["stage"] = "host"
        job["video_url"] = svc.host.upload(video_path, job["id"])
        state.save_job(job)
        job["stage"] = "container"
        container_id = ig.create_reel_container(job["video_url"], caption, cfg["publishing"]["share_to_feed"])
        job["container_id"] = container_id
        job["status"] = "container_created"
        state.save_job(job)
        state.log_event({"event": "container_created", "job_id": job["id"], "container_id": container_id})

    job["stage"] = "wait"
    ig.wait_until_finished(container_id)
    if respect_window:
        action, secs = window_gate(cfg)
        if action == "defer":
            job["status"] = "waiting"
            job["stage"] = "waiting"
            job["attempts"] = max(0, job["attempts"] - 1)  # waiting is not a failure
            state.save_job(job)
            log.info("Reel is ready; the posting window opens in %.1f h. Saved; a later run will publish it.", secs / 3600)
            return "deferred"
        if action == "sleep":
            log.info("Reel is ready. Waiting %.0f min for the posting window (%s %s)...", secs / 60,
                     cfg["publishing"]["post_time"], cfg["timezone"])
            state.save_job(job)
            end = time.time() + secs
            while time.time() < end:
                time.sleep(min(300, max(1, end - time.time())))
    job["stage"] = "publish"
    media_id = ig.publish(container_id, caption)
    job["media_id"] = media_id
    state.save_job(job)
    _finish(cfg, state, svc, job, media_id, ig.permalink(media_id))


def _finish(cfg: Config, state: State, svc: Services, job: dict, media_id: str, permalink: str) -> None:
    job.update(status="published", stage="done", media_id=media_id, permalink=permalink)
    state.save_job(job)
    state.set_topic_status(job["id"], "published", media_id=media_id, permalink=permalink)
    state.log_event({
        "event": "published", "job_id": job["id"], "topic": job["topic"]["title"], "language": job["topic"]["language"],
        "title": job["script"]["title"], "caption": job["caption"]["text"], "hashtags": job["caption"]["hashtags"],
        "media_id": media_id, "permalink": permalink, "video": job.get("video"), "tts": job.get("tts"),
        "clips": job.get("clips"), "attempts": job["attempts"],
    })
    log.info("PUBLISHED %s %s", media_id, permalink)
    if cfg["notify"]["on_success"]:
        svc.notify(cfg, "Reel published", f"{job['script']['title']}\n{permalink}", tags=["white_check_mark"])
    shutil.rmtree(cfg.out_dir / job["id"], ignore_errors=True) if not cfg.env.get("AUTOREELS_KEEP_OUT") else None


def run_once(cfg: Config, state: State, svc: Services, *, dry_run: bool = False, force: bool = False,
             respect_window: bool = False, topic: str = "", angle: str = "") -> dict:
    """Run one pass. Returns {'status': 'published'|'rendered'|'skipped'|'failed', ...}."""
    require_binaries()
    max_attempts = cfg["publishing"]["max_attempts_per_job"]

    days = days_until_expiry(cfg)
    if days is not None and days < 7 and not dry_run:
        svc.notify(cfg, "Instagram token expires soon", f"Token expires in {days:.0f} days. Run the 'Refresh Instagram token' workflow.", priority="high")

    if not (dry_run or force) and state.published_today_count() >= cfg["posts_per_day"]:
        log.info("Already published %d Reel(s) today (limit %d). Nothing to do.", state.published_today_count(), cfg["posts_per_day"])
        return {"status": "skipped", "reason": "daily limit reached"}

    job = None if (dry_run or topic) else state.pending_job(max_attempts)  # a hand-picked topic always starts a fresh job
    try:
        if job:
            log.info("Resuming job %s (stage=%s, attempt %d/%d)", job["id"], job.get("stage"), job["attempts"] + 1, max_attempts)
        else:
            custom = None
            if topic:
                lang = cfg["language_mode"] if cfg["language_mode"] != "auto" else cfg["languages"][0]
                custom = {"title": topic, "angle": angle, "language": lang, "source": "manual", "context": None}
            job = _new_job(cfg, state, svc, custom)
        job["attempts"] += 1
        job["status"] = "in_progress"
        state.save_job(job)
        outcome = _execute(cfg, state, svc, job, publish=not dry_run, respect_window=respect_window and not force)
        if outcome == "deferred":
            return {"status": "waiting", "job_id": job["id"], "title": job.get("script", {}).get("title", ""),
                    "reason": "ready; waiting for the posting window"}
        return {"status": job["status"] if job["status"] in ("published", "rendered") else "rendered", "job_id": job["id"],
                "permalink": job.get("permalink", ""), "title": job.get("script", {}).get("title", ""),
                "video": str(cfg.out_dir / job["id"] / "reel.mp4") if dry_run else None}
    except Exception as e:  # noqa: BLE001 - last line of defence: record, notify, never lose the job
        return _handle_failure(cfg, state, svc, job, e, max_attempts)


def _handle_failure(cfg: Config, state: State, svc: Services, job: dict | None, exc: Exception, max_attempts: int) -> dict:
    msg = redact(f"{type(exc).__name__}: {exc}")[:700]
    log.error("Run failed: %s", msg)
    log.debug("traceback: %s", redact(traceback.format_exc()))
    if job is None:
        state.log_event({"event": "failed", "stage": "topic", "error": msg})
        svc.notify(cfg, "AutoReels: could not start a new Reel", f"{msg}\n\n{_advice(exc)}", priority="high", tags=["warning"])
        return {"status": "failed", "error": msg}
    job.setdefault("errors", []).append({"stage": job.get("stage"), "error": msg, "attempt": job["attempts"]})
    dead = job["attempts"] >= max_attempts and not isinstance(exc, (IGRateLimit,))
    job["status"] = "dead" if dead else "failed"
    state.save_job(job)
    if dead:
        state.set_topic_status(job["id"], "dead")
    state.log_event({"event": "failed", "job_id": job["id"], "stage": job.get("stage"), "error": msg,
                     "attempt": job["attempts"], "final": dead})
    title = "AutoReels: Reel permanently failed" if dead else "AutoReels: Reel failed (will retry)"
    svc.notify(cfg, title, f"Job {job['id']} at stage '{job.get('stage')}'.\n{msg}\n\n{_advice(exc)}", priority="high", tags=["x"])
    return {"status": "failed", "job_id": job["id"], "error": msg}
