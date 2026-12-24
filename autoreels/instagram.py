"""Instagram API (Unified Login on graph.facebook.com by default; Instagram Login on graph.instagram.com via IG_GRAPH_BASE) - Reels publishing, no Facebook Page.

Flow (per Meta docs): POST /{ig-id}/media (REELS + public video_url) -> poll status_code until FINISHED
-> POST /{ig-id}/media_publish (creation_id). Limit: 50 API-published posts / 24h.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import requests

from .util import FatalError, RetryableError, log, redact

AUTH_CODES = {190, 102, 10, 459, 463, 467}          # invalid/expired token, permission denied
RATE_CODES = {4, 17, 32, 613, 80002, 80006}
TRANSIENT_CODES = {1, 2, 9007}
TRANSIENT_SUB = {2207001, 2207003, 2207027, 2207032, 2207053}  # server error, download timeout, not ready, retry
RATE_SUB = {2207042}                                 # daily publishing limit
BLOCK_SUB = {2207050, 2207051}                        # restricted account / action blocked
BLOCK_CODES = {368}


class IGAuthError(FatalError):
    """Token invalid/expired or permission missing. Needs the owner to renew the token."""


class IGRateLimit(FatalError):
    """Rate or daily publishing limit. The job is kept and retried on a later run."""


class IGBlocked(FatalError):
    """Instagram restricted the account or blocked the action."""


class IGMediaError(FatalError):
    """Instagram rejected or failed to process the video."""


class IGTransient(RetryableError):
    """Temporary Instagram/network problem; safe to retry."""


class IGAmbiguous(IGTransient):
    """Request may or may not have reached Instagram (timeout / connection reset / 5xx)."""


def classify(status: int, body: dict | None) -> Exception:
    err = (body or {}).get("error") or {}
    code, sub = err.get("code"), err.get("error_subcode")
    msg = redact(f"{err.get('message', 'unknown error')} (code={code}, subcode={sub}, http={status}, fbtrace={err.get('fbtrace_id', '-')})")
    if code in AUTH_CODES or status in (401, 403) and code is None:
        return IGAuthError(msg)
    if code in BLOCK_CODES or sub in BLOCK_SUB:
        return IGBlocked(msg)
    if code in RATE_CODES or sub in RATE_SUB:
        return IGRateLimit(msg)
    if err.get("is_transient") or code in TRANSIENT_CODES or sub in TRANSIENT_SUB or status >= 500:
        return IGTransient(msg)
    return IGMediaError(msg)


class InstagramClient:
    def __init__(self, user_id: str, token: str, *, base: str = "https://graph.facebook.com", version: str = "v27.0",
                 sleep: Callable[[float], None] = time.sleep, session: requests.Session | None = None):
        if not user_id or not token:
            raise FatalError("IG_USER_ID and IG_ACCESS_TOKEN are required")
        self.uid, self.token = user_id, token
        self.base, self.version = base.rstrip("/"), version
        self.sleep = sleep
        self.s = session or requests.Session()

    # ---------- low level ----------
    def _call(self, method: str, path: str, *, params: dict | None = None, data: dict | None = None,
              timeout: float = 60, ambiguous_on_failure: bool = False) -> dict:
        url = f"{self.base}/{self.version}/{path.lstrip('/')}" if self.version else f"{self.base}/{path.lstrip('/')}"
        params = dict(params or {})
        data = dict(data) if data else None
        if method == "GET":
            params["access_token"] = self.token
        else:
            data = data or {}
            data["access_token"] = self.token
        try:
            r = self.s.request(method, url, params=params or None, data=data, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout) as e:
            exc = IGAmbiguous if ambiguous_on_failure else IGTransient
            raise exc(f"{method} {path}: {type(e).__name__}") from None
        try:
            body = r.json()
        except ValueError:
            body = None
        if r.status_code >= 400 or (isinstance(body, dict) and "error" in body):
            ex = classify(r.status_code, body if isinstance(body, dict) else None)
            if ambiguous_on_failure and isinstance(ex, IGTransient) and r.status_code >= 500:
                ex = IGAmbiguous(str(ex))
            raise ex
        if not isinstance(body, dict):
            raise IGTransient(f"{method} {path}: non-JSON response (HTTP {r.status_code})")
        return body

    def _with_retry(self, fn: Callable[[], Any], what: str, attempts: int = 3) -> Any:
        for i in range(1, attempts + 1):
            try:
                return fn()
            except IGTransient as e:
                if isinstance(e, IGAmbiguous) or i == attempts:
                    raise
                delay = 5 * i
                log.warning("%s: %s - retry %d/%d in %ds", what, str(e)[:160], i, attempts - 1, delay)
                self.sleep(delay)

    # ---------- API ----------
    def account(self) -> dict:
        # Unified Login tokens are not tied to "me"; always address the Instagram account by its ID.
        return self._call("GET", f"{self.uid}", params={"fields": "id,username"})

    def publishing_limit(self) -> dict:
        data = self._call("GET", f"{self.uid}/content_publishing_limit", params={"fields": "quota_usage,config"})
        return (data.get("data") or [{}])[0]

    def create_reel_container(self, video_url: str, caption: str, share_to_feed: bool = True) -> str:
        data = {"media_type": "REELS", "video_url": video_url, "caption": caption,
                "share_to_feed": "true" if share_to_feed else "false"}
        body = self._with_retry(lambda: self._call("POST", f"{self.uid}/media", data=data), "create container")
        cid = body.get("id")
        if not cid:
            raise IGMediaError(f"container response had no id: {redact(str(body)[:200])}")
        return str(cid)

    def container_status(self, container_id: str) -> tuple[str, str]:
        body = self._with_retry(lambda: self._call("GET", container_id, params={"fields": "status_code,status"}),
                                "container status")
        return str(body.get("status_code", "UNKNOWN")), str(body.get("status", ""))

    def wait_until_finished(self, container_id: str, *, timeout: float = 420, interval: float = 10) -> None:
        waited = 0.0
        while True:
            code, detail = self.container_status(container_id)
            if code == "FINISHED":
                return
            if code in ("ERROR", "EXPIRED"):
                raise IGMediaError(f"Instagram could not process the video: {code} {redact(detail)[:300]}")
            if waited >= timeout:
                raise IGTransient(f"container {container_id} still {code} after {int(timeout)}s")
            self.sleep(interval)
            waited += interval

    def recent_media(self, limit: int = 15) -> list[dict]:
        body = self._with_retry(lambda: self._call(
            "GET", f"{self.uid}/media", params={"fields": "id,caption,timestamp,permalink,media_product_type", "limit": limit}),
            "recent media")
        return body.get("data", [])

    def find_published(self, caption: str, within_hours: float = 36) -> dict | None:
        """Return a recent media item whose caption starts like ours (idempotency check)."""
        prefix = caption.strip()[:60]
        cutoff = datetime.now(timezone.utc) - timedelta(hours=within_hours)
        for m in self.recent_media():
            cap = (m.get("caption") or "").strip()
            if not cap.startswith(prefix):
                continue
            try:
                ts = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
            except (KeyError, ValueError):
                ts = datetime.now(timezone.utc)
            if ts >= cutoff:
                return m
        return None

    def publish(self, container_id: str, caption: str) -> str:
        """Publish a finished container. After an ambiguous failure, check Instagram before retrying so a
        Reel is never posted twice."""
        last: Exception | None = None
        for i in range(1, 4):
            try:
                body = self._call("POST", f"{self.uid}/media_publish", data={"creation_id": container_id},
                                  ambiguous_on_failure=True)
                return str(body["id"])
            except IGTransient as e:
                last = e
                log.warning("publish attempt %d uncertain (%s); checking Instagram before retrying", i, str(e)[:160])
                self.sleep(15)
                try:
                    found = self.find_published(caption)
                except FatalError:
                    found = None
                if found:
                    log.info("Reel is already live (id %s) - not publishing again", found["id"])
                    return str(found["id"])
        assert last is not None
        raise last

    def permalink(self, media_id: str) -> str:
        try:
            return str(self._call("GET", media_id, params={"fields": "permalink"}).get("permalink", ""))
        except (FatalError, RetryableError):
            return ""
