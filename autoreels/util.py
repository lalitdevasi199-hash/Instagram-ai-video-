"""Shared helpers: logging with secret redaction, retries, HTTP, JSON files, text similarity."""
from __future__ import annotations

import json
import logging
import os
import random
import re
import subprocess
import tempfile
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests

log = logging.getLogger("autoreels")

USER_AGENT = "AutoReelsAI/1.0 (open-source hobby project; contact: repo owner)"

SECRET_ENV_NAMES = (
    "GEMINI_API_KEY", "GROQ_API_KEY", "PEXELS_API_KEY", "PIXABAY_API_KEY",
    "IG_ACCESS_TOKEN", "GH_PAT", "GITHUB_TOKEN", "TELEGRAM_BOT_TOKEN",
)


class RetryableError(Exception):
    """Temporary failure (network, 429, 5xx). Safe to retry."""


class FatalError(Exception):
    """Permanent failure for this attempt. Retrying immediately will not help."""


def redact(text: str) -> str:
    """Replace any known secret value in text with ***."""
    for name in SECRET_ENV_NAMES:
        val = os.environ.get(name, "")
        if len(val) >= 8:
            text = text.replace(val, "***")
    text = re.sub(r"(access_token=|key=|Bearer |OAuth )[A-Za-z0-9_\-\.]{12,}", r"\1***", text)
    return text


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(str(record.getMessage()))
        record.args = ()
        return True


def setup_logging(verbose: bool = False) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
    handler.addFilter(_RedactFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def retry(fn: Callable[[], Any], *, attempts: int = 3, base: float = 2.0, what: str = "operation",
          sleep: Callable[[float], None] | None = None,
          retry_on: tuple = (RetryableError, requests.ConnectionError, requests.Timeout)) -> Any:
    """Call fn(); retry with exponential backoff + jitter on transient errors only."""
    last: Exception | None = None
    for i in range(1, attempts + 1):
        try:
            return fn()
        except retry_on as e:  # type: ignore[misc]
            last = e
            if i == attempts:
                break
            delay = base ** i + random.uniform(0, 1)
            log.warning("%s failed (%s). Retry %d/%d in %.1fs", what, redact(str(e))[:200], i, attempts - 1, delay)
            (sleep or time.sleep)(delay)
    assert last is not None
    if isinstance(last, RetryableError):
        raise last
    raise RetryableError(f"{what}: {last}") from last


def http(method: str, url: str, *, timeout: float = 30, **kw) -> requests.Response:
    """requests wrapper: maps 429/5xx to RetryableError, other 4xx to FatalError."""
    headers = {"User-Agent": USER_AGENT}
    headers.update(kw.pop("headers", {}) or {})
    try:
        r = requests.request(method, url, headers=headers, timeout=timeout, **kw)
    except (requests.ConnectionError, requests.Timeout) as e:
        raise RetryableError(f"{method} {url.split('?')[0]}: {type(e).__name__}") from e
    if r.status_code == 429 or r.status_code >= 500:
        raise RetryableError(f"{method} {url.split('?')[0]} -> HTTP {r.status_code}: {redact(r.text[:300])}")
    if r.status_code >= 400:
        raise FatalError(f"{method} {url.split('?')[0]} -> HTTP {r.status_code}: {redact(r.text[:300])}")
    return r


def now_in(tz_name: str) -> datetime:
    return datetime.now(ZoneInfo(tz_name))


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=False) + "\n")


def run(cmd: list[str], *, cwd: str | Path | None = None, timeout: int = 600, check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        tail = redact((p.stderr or p.stdout or "")[-1500:])
        raise FatalError(f"command failed ({cmd[0]} rc={p.returncode}): {tail}")
    return p


# ---------- text helpers ----------
_STOP = {
    "the", "a", "an", "of", "in", "on", "and", "or", "to", "for", "is", "are", "why", "how", "what", "that",
    "this", "with", "from", "by", "at", "as", "it", "its", "you", "your", "can", "do", "does", "did", "be",
    "was", "were", "has", "have", "had", "about", "into", "than", "then", "so", "but", "not", "no",
    "का", "की", "के", "में", "है", "और", "से", "को", "पर", "क्यों", "कैसे", "क्या", "यह", "एक",
}


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower().strip()
    text = re.sub(r"[^\w]+", "-", text, flags=re.UNICODE).strip("-_")
    return text[:80] or "topic"


def tokens(text: str) -> set[str]:
    text = unicodedata.normalize("NFKC", text).lower()
    words = re.findall(r"\w+", text, flags=re.UNICODE)
    out = set()
    for w in words:
        if w in _STOP or len(w) < 2:
            continue
        if len(w) > 4 and w.endswith("s") and w.isascii():
            w = w[:-1]
        out.add(w)
    return out


def similarity(a: str, b: str) -> float:
    """Max of Jaccard and containment of token sets (0..1)."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    jac = inter / len(ta | tb)
    small = min(len(ta), len(tb))
    cont = inter / small if small >= 2 else 0.0
    return max(jac, cont)


EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002B00-\U00002BFF\uFE0F\u200d]+"
)


def strip_emoji(text: str) -> str:
    return EMOJI_RE.sub("", text)
