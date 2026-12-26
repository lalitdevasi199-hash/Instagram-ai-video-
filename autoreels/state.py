"""Persistent state kept in the GitHub repo: topic history, post log, jobs.

data/history.json   every topic ever selected (never repeated, even if its job failed)
data/posts.jsonl    append-only log of every generated / published / failed Reel
data/jobs/<id>.json full job (script, caption, media plan, instagram ids) so failed jobs can resume
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .util import atomic_write_text, now_in, read_json, similarity, slugify, write_json

SIMILARITY_LIMIT = 0.6


class State:
    def __init__(self, data_dir: Path, tz: str = "UTC"):
        self.dir = Path(data_dir)
        self.tz = tz
        self.history_path = self.dir / "history.json"
        self.posts_path = self.dir / "posts.jsonl"
        self.jobs_dir = self.dir / "jobs"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

    # ---------------- topics ----------------
    def topics(self) -> list[dict]:
        return read_json(self.history_path, {"topics": []})["topics"]

    def recent_topic_titles(self, n: int = 150) -> list[str]:
        return [t["topic"] for t in self.topics()][-n:]

    def find_duplicate(self, topic: str) -> str | None:
        """Return the earlier topic that `topic` duplicates, else None."""
        slug = slugify(topic)
        for t in self.topics():
            if t["slug"] == slug or similarity(topic, t["topic"]) >= SIMILARITY_LIMIT:
                return t["topic"]
        return None

    def reserve_topic(self, topic: str, job_id: str, language: str, source: str) -> None:
        """Record the topic immediately so it can never be picked twice, even if the job later fails."""
        hist = read_json(self.history_path, {"topics": []})
        if any(t["job_id"] == job_id for t in hist["topics"]):
            return
        hist["topics"].append({
            "topic": topic, "slug": slugify(topic), "job_id": job_id, "language": language,
            "source": source, "reserved_at": _utcnow(), "status": "reserved",
        })
        write_json(self.history_path, hist)

    def set_topic_status(self, job_id: str, status: str, **extra: Any) -> None:
        hist = read_json(self.history_path, {"topics": []})
        for t in hist["topics"]:
            if t["job_id"] == job_id:
                t["status"] = status
                t.update(extra)
        write_json(self.history_path, hist)

    # ---------------- jobs ----------------
    @staticmethod
    def new_job_id() -> str:
        return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]

    def save_job(self, job: dict) -> None:
        job["updated_at"] = _utcnow()
        write_json(self.jobs_dir / f"{job['id']}.json", job)

    def load_job(self, job_id: str) -> dict | None:
        return read_json(self.jobs_dir / f"{job_id}.json", None)

    def list_jobs(self, statuses: tuple[str, ...] | None = None) -> list[dict]:
        jobs = []
        for p in sorted(self.jobs_dir.glob("*.json")):
            j = read_json(p, None)
            if j and (statuses is None or j.get("status") in statuses):
                jobs.append(j)
        return jobs

    def pending_job(self, max_attempts: int) -> dict | None:
        """Oldest unfinished job that still has attempts left."""
        for j in self.list_jobs(("new", "failed", "in_progress", "waiting")):
            if j.get("attempts", 0) < max_attempts:
                return j
        return None

    # ---------------- post log ----------------
    def log_event(self, event: dict) -> None:
        event = {"ts": _utcnow(), **event}
        line = json.dumps(event, ensure_ascii=False)
        existing = self.posts_path.read_text(encoding="utf-8") if self.posts_path.exists() else ""
        atomic_write_text(self.posts_path, existing + line + "\n")

    def events(self) -> list[dict]:
        if not self.posts_path.exists():
            return []
        out = []
        for line in self.posts_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out

    def published_today_count(self) -> int:
        today = now_in(self.tz).date()
        n = 0
        for e in self.events():
            if e.get("event") != "published":
                continue
            ts = datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).astimezone(now_in(self.tz).tzinfo)
            if ts.date() == today:
                n += 1
        return n


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
