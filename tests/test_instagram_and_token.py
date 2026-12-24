from __future__ import annotations

import base64
import json

import pytest
from nacl import encoding, public

from autoreels import instagram, token_refresh
from autoreels.hosting import GitHubRawHost
from autoreels.instagram import IGAuthError, IGMediaError, IGRateLimit, IGTransient
from autoreels.util import FatalError


def test_account_and_limit(mock_ig):
    c = mock_ig.client()
    assert c.account()["username"] == "tester"
    assert c.publishing_limit()["quota_usage"] == 1


def test_happy_path_publish(mock_ig, host, tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x" * 5000)
    url = host.upload(f, "job1")
    c = mock_ig.client()
    cid = c.create_reel_container(url, "My caption #a", True)
    c.wait_until_finished(cid)
    mid = c.publish(cid, "My caption #a")
    assert mid == "M1" and mock_ig.containers[cid]["video_bytes"] == 5000
    assert c.permalink(mid).endswith("/M1")
    # the token is sent in the body, never in a logged URL for POSTs
    method, path, params = [r for r in mock_ig.requests if r[1].endswith("/media")][-1]
    assert method == "POST" and params["share_to_feed"] == "true" and params["media_type"] == "REELS"


@pytest.mark.parametrize("body,exc", [
    ({"error": {"message": "Error validating access token: Session has expired", "code": 190}}, IGAuthError),
    ({"error": {"message": "Application request limit reached", "code": 4}}, IGRateLimit),
    ({"error": {"message": "limit", "code": 9, "error_subcode": 2207042}}, IGRateLimit),
    ({"error": {"message": "Unsupported video format", "code": 352, "error_subcode": 2207026}}, IGMediaError),
])
def test_error_classification(mock_ig, body, exc):
    mock_ig.fail_next.append(("/media", 400, body))
    with pytest.raises(exc):
        mock_ig.client().create_reel_container("http://127.0.0.1:1/x.mp4", "c")


def test_transient_error_is_retried(mock_ig, host, tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"y" * 3000)
    url = host.upload(f, "j")
    mock_ig.fail_next.append(("/media", 500, {"error": {"message": "oops", "code": 2, "is_transient": True}}))
    cid = mock_ig.client().create_reel_container(url, "c")
    assert cid == "C1"
    assert sum(1 for r in mock_ig.requests if r[0] == "POST" and r[1].endswith("/media")) == 2


def test_container_error_status_is_fatal(mock_ig, host, tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"z" * 3000)
    c = mock_ig.client()
    cid = c.create_reel_container(host.upload(f, "j"), "c")
    mock_ig.status_seq[cid] = ["ERROR"]
    with pytest.raises(IGMediaError):
        c.wait_until_finished(cid)


def test_wait_times_out_as_transient(mock_ig, host, tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"z" * 3000)
    c = mock_ig.client()
    cid = c.create_reel_container(host.upload(f, "j"), "c")
    mock_ig.status_seq[cid] = ["IN_PROGRESS"]
    with pytest.raises(IGTransient):
        c.wait_until_finished(cid, timeout=30, interval=10)


def test_publish_never_duplicates_after_lost_response(mock_ig, host, tmp_path):
    """Instagram publishes but the response is lost (HTTP 500). We must detect it and NOT publish again."""
    f = tmp_path / "v.mp4"
    f.write_bytes(b"q" * 3000)
    c = mock_ig.client()
    caption = "A unique caption for dedupe test #x"
    cid = c.create_reel_container(host.upload(f, "j"), caption)
    mock_ig.drop_publish_response = True
    mid = c.publish(cid, caption)
    assert mid == "M1"
    assert len(mock_ig.media) == 1
    assert sum(1 for r in mock_ig.requests if r[1].endswith("media_publish")) == 1


def test_bad_token_is_auth_error(mock_ig):
    c = instagram.InstagramClient(mock_ig.uid, "WRONGTOKEN-123456", base=mock_ig.base, sleep=lambda s: None)
    with pytest.raises(IGAuthError):
        c.account()


def test_missing_credentials():
    with pytest.raises(FatalError):
        instagram.InstagramClient("", "")


# ---------- token refresh ----------
def test_secret_encryption_roundtrip():
    sk = public.PrivateKey.generate()
    pk_b64 = base64.b64encode(bytes(sk.public_key)).decode()
    enc = token_refresh.encrypt_secret(pk_b64, "NEW-IG-TOKEN-VALUE")
    plain = public.SealedBox(sk).decrypt(base64.b64decode(enc))
    assert plain == b"NEW-IG-TOKEN-VALUE"


def test_refresh_stores_new_token_when_pat_available(cfg, mock_ig, monkeypatch):
    cfg.env.update(IG_ACCESS_TOKEN="OLDTOKEN123456", GH_PAT="ghp_xxxxxxxxxxxx", GITHUB_REPOSITORY="me/repo", IG_GRAPH_BASE=mock_ig.base)
    saved = {}
    monkeypatch.setattr(token_refresh, "update_repo_secret", lambda repo, pat, name, val, **k: saved.update(repo=repo, name=name, val=val))
    st = token_refresh.run_refresh(cfg)
    assert saved == {"repo": "me/repo", "name": "IG_ACCESS_TOKEN", "val": "REFRESHED_TOKEN_999"}
    assert st["persisted"] is True
    assert 59 < token_refresh.days_until_expiry(cfg) <= 60
    assert "REFRESHED_TOKEN_999" not in (cfg.data_dir / "token_status.json").read_text()


def test_refresh_without_pat_warns_but_works(cfg, mock_ig):
    cfg.env.update(IG_ACCESS_TOKEN="OLDTOKEN123456", IG_GRAPH_BASE=mock_ig.base)
    st = token_refresh.run_refresh(cfg)
    assert st["persisted"] is False


# ---------- hosting ----------
def test_host_reachability_check(host, tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"1" * 2048)
    url = host.upload(f, "abc")
    GitHubRawHost.wait_until_reachable(url, 2048, timeout=5)
    with pytest.raises(FatalError):
        GitHubRawHost.wait_until_reachable(host.base + "/missing.mp4", 10, timeout=1)


def test_unified_login_token_is_not_refreshed(tmp_path):
    from autoreels.config import load_config
    from autoreels.token_refresh import run_refresh
    cfg = load_config(env={"IG_ACCESS_TOKEN": "SUAT123456789", "AUTOREELS_DATA_DIR": str(tmp_path)})
    assert cfg.ig_graph_base == "https://graph.facebook.com" and cfg.ig_token_never_expires
    st = run_refresh(cfg)  # must not touch the network
    assert st["never_expires"] is True and st["expires_at"] is None
