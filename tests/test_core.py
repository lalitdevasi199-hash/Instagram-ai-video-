from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from autoreels import captions, llm, media, scriptwriter, subtitles, topics
from autoreels.util import FatalError, RetryableError, redact, retry, similarity, slugify
from conftest import FakeLLM, make_script


# ---------- util ----------
def test_similarity_and_slug():
    assert similarity("Why octopuses have three hearts", "Why do octopuses have 3 hearts") >= 0.6
    assert similarity("Why the sky is blue", "How black holes form") < 0.3
    assert similarity("समुद्र की गहराई का रहस्य", "समुद्र की गहराई के रहस्य") > 0.3
    assert slugify("Why Octopuses Have 3 Hearts!") == "why-octopuses-have-3-hearts"


def test_retry_only_transient():
    n = {"c": 0}

    def flaky():
        n["c"] += 1
        if n["c"] < 3:
            raise RetryableError("boom")
        return "ok"
    assert retry(flaky, attempts=3, sleep=lambda s: None) == "ok"

    def fatal():
        raise FatalError("no")
    with pytest.raises(FatalError):
        retry(fatal, attempts=3, sleep=lambda s: None)


def test_redact(monkeypatch):
    monkeypatch.setenv("IG_ACCESS_TOKEN", "SUPERSECRETTOKEN123")
    assert "SUPERSECRETTOKEN123" not in redact("error with SUPERSECRETTOKEN123 inside")
    assert "abcdefghijklmnop" not in redact("https://x?access_token=abcdefghijklmnop&a=1")


# ---------- state ----------
def test_topic_history_blocks_repeats_even_when_job_failed(state):
    assert state.find_duplicate("Why octopuses have three hearts") is None
    state.reserve_topic("Why octopuses have three hearts", "job1", "en", "evergreen")
    assert state.find_duplicate("Why do octopuses have 3 hearts?") == "Why octopuses have three hearts"
    assert state.find_duplicate("The speed of light is not constant in glass") is None
    state.reserve_topic("Why octopuses have three hearts", "job1", "en", "x")  # idempotent
    assert len(state.topics()) == 1


def test_published_today_uses_configured_timezone(state):
    state.log_event({"event": "published", "job_id": "a"})
    assert state.published_today_count() == 1
    old = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    state.posts_path.write_text(json.dumps({"ts": old, "event": "published"}) + "\n")
    assert state.published_today_count() == 0


def test_pending_job_respects_attempt_limit(state):
    state.save_job({"id": "j1", "status": "failed", "attempts": 3})
    state.save_job({"id": "j2", "status": "failed", "attempts": 1})
    state.save_job({"id": "j3", "status": "published", "attempts": 1})
    assert state.pending_job(3)["id"] == "j2"


# ---------- llm ----------
def test_parse_json_variants():
    assert llm.parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.parse_json('Sure! Here you go: {"a": {"b": 2}} hope it helps') == {"a": {"b": 2}}
    with pytest.raises(RetryableError):
        llm.parse_json("no json here")


def test_llm_falls_back_from_gemini_to_groq(cfg, monkeypatch):
    cfg.env.update(GEMINI_API_KEY="g" * 12, GROQ_API_KEY="q" * 12)
    monkeypatch.setattr("autoreels.util.time.sleep", lambda s: None)
    calls = []

    class R:
        def __init__(self, status, payload):
            self.status_code, self._p, self.text = status, payload, json.dumps(payload)

        def json(self):
            return self._p

    def fake_request(method, url, headers=None, timeout=None, **kw):
        calls.append(url)
        if "generativelanguage" in url:
            return R(429, {"error": "quota"})
        return R(200, {"choices": [{"message": {"content": '{"topic": "from groq"}'}}]})
    monkeypatch.setattr("requests.request", fake_request)
    out = llm.LLM(cfg).generate_json("s", "p")
    assert out == {"topic": "from groq"}
    assert any("generativelanguage" in c for c in calls) and any("groq.com" in c for c in calls)


def test_llm_requires_a_key(cfg):
    with pytest.raises(FatalError):
        llm.LLM(cfg)


# ---------- topics ----------
def test_pick_topic_skips_duplicates_then_accepts(cfg, state, monkeypatch):
    monkeypatch.setattr(topics, "gather_candidates", lambda c: [{"title": "Octopus", "source": "wikipedia_mostread", "hint": ""}])
    monkeypatch.setattr(topics, "wikipedia_context", lambda q, **k: {"title": "Octopus", "text": "Octopuses have three hearts.", "url": "u"})
    state.reserve_topic("Why octopuses have three hearts", "old", "en", "x")
    fake = FakeLLM(topics=[
        {"topic": "Why do octopuses have 3 hearts", "angle": "a", "language": "en", "search_terms": "octopus", "source": "s"},
        {"topic": "How tardigrades survive in space", "angle": "a", "language": "en", "search_terms": "tardigrade", "source": "s"},
    ])
    t = topics.pick_topic(cfg, fake, state)
    assert t["title"] == "How tardigrades survive in space" and fake.calls["topic"] == 2
    assert t["context"]["text"].startswith("Octopuses")


def test_pick_topic_gives_up_cleanly(cfg, state, monkeypatch):
    monkeypatch.setattr(topics, "gather_candidates", lambda c: [])
    monkeypatch.setattr(topics, "wikipedia_context", lambda *a, **k: None)
    state.reserve_topic("Why octopuses have three hearts", "old", "en", "x")
    dup = {"topic": "Why octopuses have three hearts", "angle": "a", "language": "en", "search_terms": "x", "source": "s"}
    with pytest.raises(FatalError):
        topics.pick_topic(cfg, FakeLLM(topics=[dict(dup) for _ in range(5)]), state, max_tries=5)


def test_google_trends_and_wikipedia_parsing(cfg, monkeypatch):
    rss = """<rss xmlns:ht="https://trends.google.com/trending/rss"><channel>
      <item><title>Solar eclipse</title><ht:news_item><ht:news_item_title>Eclipse seen across Asia</ht:news_item_title></ht:news_item></item>
    </channel></rss>"""
    wiki = {"mostread": {"articles": [{"normalizedtitle": "Main Page"}, {"normalizedtitle": "Aurora", "description": "light"},
                                      {"normalizedtitle": "Deaths in 2026"}]}}

    class R:
        def __init__(self, text=None, js=None):
            self.text, self._js, self.status_code = text or "", js, 200

        def json(self):
            return self._js
    monkeypatch.setattr(topics, "http", lambda m, url, **k: R(text=rss) if "trends" in url else R(js=wiki))
    cfg.data["trends_geo"] = ["IN"]
    gt = topics._google_trends(cfg)
    assert gt[0]["title"] == "Solar eclipse" and "Eclipse seen" in gt[0]["hint"]
    wk = topics._wikipedia_mostread(cfg)
    assert [w["title"] for w in wk] == ["Aurora"]


# ---------- script ----------
def test_script_validation(cfg):
    good = make_script("en", 55)
    assert scriptwriter.validate_script(cfg, good, "en") == []
    long_hook = make_script("en", 55)
    long_hook["scenes"][0]["narration"] = " ".join(["word"] * 20)
    assert any("hook" in p for p in scriptwriter.validate_script(cfg, long_hook, "en"))
    assert any("at least" in p for p in scriptwriter.validate_script(cfg, make_script("en", 20), "en"))
    assert any("at most" in p for p in scriptwriter.validate_script(cfg, make_script("en", 120), "en"))
    md = make_script("en", 55)
    md["scenes"][1]["narration"] += " **bold** #tag"
    assert any("markdown" in p for p in scriptwriter.validate_script(cfg, md, "en"))
    assert scriptwriter.validate_script(cfg, {"scenes": []}, "en")


def test_write_script_repairs_after_rejection(cfg):
    class L:
        n = 0

        def generate_json(self, system, prompt, temperature=0.9):
            L.n += 1
            return make_script("en", 20) if L.n == 1 else make_script("en", 55)
    out = scriptwriter.write_script(cfg, L(), {"title": "t", "angle": "a", "language": "en", "context": None})
    assert L.n == 2 and len(out["scenes"]) == 5


def test_clean_script_strips_emoji_and_symbols():
    raw = {"title": "Wow \U0001F419 title", "style": "x", "scenes": [{"narration": "Hello \U0001F600  world", "visual_query": "ocean, waves!!"}]}
    out = scriptwriter.clean_script(raw, "en")
    assert out["title"] == "Wow title" and out["scenes"][0]["narration"] == "Hello world" and out["scenes"][0]["visual_query"] == "ocean waves"


# ---------- captions ----------
def test_hashtag_cleaning():
    tags = captions.clean_hashtags(["#Octopus", "ocean life", "#octopus", "123", "#nature!", "#extra"], 4, ["#facts"])
    assert tags == ["#facts", "#Octopus", "#oceanlife", "#nature"]


def test_caption_assembly_and_cap():
    c = captions.build_caption("Title", "Body " * 800, ["#a"])
    assert len(c) <= 2200 and c.startswith("Title\n\n")


def test_write_caption(cfg):
    out = captions.write_caption(cfg, FakeLLM(), {"title": "t", "language": "en"}, make_script())
    assert len(out["hashtags"]) == 5 and out["text"].startswith("Octopus hearts\n\n") and out["text"].rstrip().endswith(out["hashtags"][-1])


# ---------- subtitles ----------
def test_ass_structure_and_highlight():
    words = [("Octopuses", 0.2, 0.7), ("have", 0.7, 0.9), ("three", 0.9, 1.2), ("hearts.", 1.2, 1.8), ("Two", 2.0, 2.2), ("pump", 2.2, 2.5)]
    ass = subtitles.build_ass(words, "Title {x}", "DejaVu Sans", 4.0)
    assert "PlayResX: 1080" in ass and "Style: Default,DejaVu Sans" in ass
    assert "Title (x)" in ass  # braces neutralised
    assert ass.count("Dialogue: 0,") == 6
    assert r"{\1c&H00E5FF&}Octopuses" in ass
    assert "0:00:00.20" in ass


def test_chunking_breaks_on_punctuation():
    words = [("a", 0, 1), ("b.", 1, 2), ("c", 2, 3)]
    assert [len(c) for c in subtitles.chunk_words(words)] == [2, 1]


# ---------- media ----------
def test_pexels_prefers_portrait_near_1080():
    v = {"video_files": [
        {"file_type": "video/mp4", "link": "a", "width": 3840, "height": 2160},
        {"file_type": "video/mp4", "link": "b", "width": 1080, "height": 1920},
        {"file_type": "video/mp4", "link": "c", "width": 540, "height": 960},
        {"file_type": "video/webm", "link": "d", "width": 1080, "height": 1920}]}
    assert media._pick_pexels_file(v)["link"] == "b"


def test_query_fallbacks():
    qs = media._queries("deep ocean waves aerial", "octopus hearts")
    assert qs[0] == "deep ocean waves aerial" and "octopus hearts" in qs and qs[-1] == "abstract background"


def test_fetch_clips_without_keys_returns_none_for_gradient(cfg, tmp_path):
    out = media.fetch_clips(cfg, make_script()["scenes"], [4] * 5, tmp_path, "octopus", 1)
    assert out == [None] * 5
