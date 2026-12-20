"""Public hosting of the rendered video.

Instagram's API (Instagram Login) downloads the Reel from a public URL ("video_url"), so the file must be
reachable from the internet for a few minutes. We push it to a throw-away orphan branch named `media`
of your own (public) repo and hand Instagram the raw.githubusercontent.com URL. The branch is overwritten
(force-pushed) on every run, so the repo does not grow.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Protocol

import requests

from .util import FatalError, log, redact, run


class MediaHost(Protocol):
    def upload(self, path: Path, job_id: str) -> str: ...


class GitHubRawHost:
    def __init__(self, repo: str, token: str, branch: str = "media"):
        if not repo or not token:
            raise FatalError("GITHUB_REPOSITORY / GITHUB_TOKEN missing (they exist automatically inside GitHub Actions)")
        self.repo, self.token, self.branch = repo, token, branch

    def url_for(self, name: str) -> str:
        return f"https://raw.githubusercontent.com/{self.repo}/{self.branch}/{name}"

    def upload(self, path: Path, job_id: str) -> str:
        name = f"{job_id}.mp4"
        tmp = Path(tempfile.mkdtemp(prefix="media-"))
        try:
            shutil.copy(path, tmp / name)
            env_cmd = ["git", "-c", "user.name=autoreels-bot", "-c", "user.email=autoreels-bot@users.noreply.github.com"]
            run(["git", "init", "-q"], cwd=tmp)
            run(["git", "checkout", "-q", "-b", self.branch], cwd=tmp)
            run([*env_cmd, "add", name], cwd=tmp)
            run([*env_cmd, "commit", "-q", "-m", f"media for {job_id}"], cwd=tmp)
            remote = f"https://x-access-token:{self.token}@github.com/{self.repo}.git"
            os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")
            run(["git", "push", "-q", "--force", remote, f"HEAD:refs/heads/{self.branch}"], cwd=tmp, timeout=300)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        url = self.url_for(name)
        self.wait_until_reachable(url, path.stat().st_size)
        return url

    @staticmethod
    def wait_until_reachable(url: str, size: int, timeout: float = 120) -> None:
        deadline = time.time() + timeout
        last = "no response"
        while time.time() < deadline:
            try:
                r = requests.get(url, headers={"Range": "bytes=0-1023"}, timeout=20)
                if r.status_code in (200, 206):
                    ctype = r.headers.get("Content-Type", "")
                    total = r.headers.get("Content-Range", "").rpartition("/")[2] or r.headers.get("Content-Length", "")
                    if total.isdigit() and int(total) != size and r.status_code == 206:
                        last = f"size mismatch ({total} vs {size})"
                    else:
                        if not (ctype.startswith("video/") or ctype == "application/octet-stream"):
                            log.warning("Hosted file has Content-Type '%s' - Instagram may reject it", ctype)
                        log.info("Hosted video reachable: %s (%s)", url.rsplit('/', 1)[-1], ctype or "no content-type")
                        return
                else:
                    last = f"HTTP {r.status_code}"
                    if r.status_code == 404 and time.time() + 20 > deadline:
                        last += " - is the repository public? raw URLs of private repos are not reachable by Instagram"
            except requests.RequestException as e:
                last = type(e).__name__
            time.sleep(5)
        raise FatalError(f"Hosted video never became reachable at {redact(url)}: {last}")


def make_host(cfg) -> MediaHost:
    kind = cfg["publishing"].get("media_host", "raw")
    if kind != "raw":
        raise FatalError(f"Unknown publishing.media_host '{kind}' (supported: raw)")
    return GitHubRawHost(cfg.repo, cfg.secret("GITHUB_TOKEN"))
