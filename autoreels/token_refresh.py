"""Keep the Instagram long-lived token alive (it expires after 60 days unless refreshed).

Refresh: GET graph.instagram.com/refresh_access_token?grant_type=ig_refresh_token
Persist: if GH_PAT (fine-grained token with "Secrets: read and write" on this repo) is set, the new token is
encrypted with the repo's public key (libsodium sealed box) and stored back as the IG_ACCESS_TOKEN secret.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .util import FatalError, RetryableError, http, log, read_json, redact, retry, write_json

GITHUB_API = "https://api.github.com"


def encrypt_secret(public_key_b64: str, value: str) -> str:
    from nacl import encoding, public

    pk = public.PublicKey(public_key_b64.encode("utf-8"), encoding.Base64Encoder())
    sealed = public.SealedBox(pk).encrypt(value.encode("utf-8"))
    return base64.b64encode(sealed).decode("utf-8")


def update_repo_secret(repo: str, pat: str, name: str, value: str, api: str = GITHUB_API) -> None:
    h = {"Authorization": f"Bearer {pat}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    key = http("GET", f"{api}/repos/{repo}/actions/secrets/public-key", headers=h, timeout=20).json()
    enc = encrypt_secret(key["key"], value)
    r = requests.put(f"{api}/repos/{repo}/actions/secrets/{name}", headers=h,
                     json={"encrypted_value": enc, "key_id": key["key_id"]}, timeout=20)
    if r.status_code not in (201, 204):
        raise FatalError(f"Could not update secret {name}: HTTP {r.status_code} {redact(r.text[:200])}")


def refresh_ig_token(token: str, base: str = "https://graph.instagram.com") -> tuple[str, int]:
    def go() -> dict:
        try:
            r = requests.get(f"{base}/refresh_access_token",
                             params={"grant_type": "ig_refresh_token", "access_token": token}, timeout=30)
        except (requests.ConnectionError, requests.Timeout) as e:
            raise RetryableError(f"refresh: {type(e).__name__}") from None
        if r.status_code >= 500:
            raise RetryableError(f"refresh HTTP {r.status_code}")
        body = r.json() if r.headers.get("content-type", "").startswith(("application/json", "text/javascript")) else {}
        if r.status_code >= 400 or "error" in body:
            msg = redact(str((body.get("error") or {}).get("message", r.text[:200])))
            raise FatalError(f"Instagram refused the token refresh: {msg}")
        return body

    body = retry(go, attempts=3, what="instagram token refresh")
    return body["access_token"], int(body.get("expires_in", 5184000))


def run_refresh(cfg) -> dict:
    """Refresh the token, persist it if possible, and record the expiry date in data/token_status.json."""
    token = cfg.secret("IG_ACCESS_TOKEN")
    if not token:
        raise FatalError("IG_ACCESS_TOKEN secret is missing")
    status_path: Path = cfg.data_dir / "token_status.json"
    if cfg.ig_token_never_expires:
        status = {"refreshed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "expires_at": None, "never_expires": True, "persisted": True}
        write_json(status_path, status)
        log.info("Unified Login system-user token never expires: nothing to refresh")
        return status
    new, ttl = refresh_ig_token(token, cfg.ig_graph_base)
    expires = datetime.now(timezone.utc) + timedelta(seconds=ttl)
    persisted = new == token  # same string: the refresh simply extended its lifetime
    pat, repo = cfg.secret("GH_PAT"), cfg.repo
    if new != token:
        if pat and repo:
            update_repo_secret(repo, pat, "IG_ACCESS_TOKEN", new)
            persisted = True
            log.info("New Instagram token stored in the IG_ACCESS_TOKEN secret")
        else:
            log.warning("Instagram returned a NEW token but GH_PAT is not set, so it could not be saved. "
                        "The old token keeps working until its original expiry. Add GH_PAT (see docs/SECRETS.md).")
    status = {"refreshed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ"), "persisted": persisted}
    write_json(status_path, status)
    return status


def days_until_expiry(cfg) -> float | None:
    st = read_json(cfg.data_dir / "token_status.json", None)
    if not st or not st.get("expires_at"):  # never-expiring system-user token: no expiry date to count down to
        return None
    exp = datetime.strptime(st["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (exp - datetime.now(timezone.utc)).total_seconds() / 86400
