"""Free owner notifications. Never raises: a broken notifier must not break the pipeline.

Channels (use any):
  * ntfy.sh   - free push notifications to the ntfy Android app. Set NTFY_TOPIC (a long random name).
  * Telegram  - set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.
Plus, automatically: GitHub emails you about failed workflow runs and the workflow opens an Issue
(visible in the GitHub mobile app).
"""
from __future__ import annotations

import requests

from .util import log, redact


def notify(cfg, title: str, message: str, *, priority: str = "default", tags: list[str] | None = None) -> list[str]:
    sent: list[str] = []
    topic = cfg.secret("NTFY_TOPIC")
    if topic:
        server = (cfg.secret("NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
        prio = {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5}.get(priority, 3)
        try:
            r = requests.post(server, json={"topic": topic, "title": title[:120], "message": message[:3500],
                                            "priority": prio, "tags": tags or []}, timeout=20)
            if r.status_code < 300:
                sent.append("ntfy")
            else:
                log.warning("ntfy HTTP %s", r.status_code)
        except requests.RequestException as e:
            log.warning("ntfy failed: %s", redact(str(e))[:120])
    tg_token, tg_chat = cfg.secret("TELEGRAM_BOT_TOKEN"), cfg.secret("TELEGRAM_CHAT_ID")
    if tg_token and tg_chat:
        try:
            r = requests.post(f"https://api.telegram.org/bot{tg_token}/sendMessage",
                              json={"chat_id": tg_chat, "text": f"{title}\n\n{message}"[:3900]}, timeout=20)
            if r.status_code < 300:
                sent.append("telegram")
            else:
                log.warning("telegram HTTP %s", r.status_code)
        except requests.RequestException as e:
            log.warning("telegram failed: %s", redact(str(e))[:120])
    if not sent:
        log.info("No notification channel configured or delivered (set NTFY_TOPIC to get phone alerts)")
    return sent
