from __future__ import annotations

import functools
import json
from pathlib import Path

import pytest

from autoreels import pipeline, video
from autoreels.ffutil import probe
from autoreels.instagram import IGMediaError
from autoreels.pipeline import Services, run_once
from conftest import FakeLLM, fake_fetch_clips, fake_synth, make_script, needs_ffmpeg

pytestmark = needs_ffmpeg


def services(cfg, mock_ig, host, llm=None, notes=None, **over):
    notes = notes if notes is not None else []
    svc = Services(llm=llm or FakeLLM(), ig=mock_ig.client(), host=host,
                   synthesize=fake_synth, fetch_clips=fake_fetch_clips,
                   notify=lambda cfg_, title, msg, **k: notes.append((title, msg)))
    # topic grounding makes a network call; replace it
    from autoreels import topics
    topics.wikipedia_context = lambda *a, **k: None
    topics.gather_candidates = lambda c: []
    for k, v in over.items():
        setattr(svc, k, v)
    return svc


# ---------------------------------------------------------------- video rendering (real FFmpeg)
@pytest.mark.parametrize("lang,font", [("en", "DejaVu Sans"), ("hi", "Noto Sans Devanagari")])
def test_render_produces_valid_instagram_reel(cfg, tmp_path, lang, font):
    script = make_script(lang, 55)
    narration = " ".join(s["narration"] for s in script["scenes"])
    wd = tmp_path / "w"
    wd.mkdir()
    speech = fake_synth(cfg, narration, lang, wd)
    clips = fake_fetch_clips(cfg, script["scenes"], [4] * 5, wd, "", 1, gradient_for=(2,))  # scene 3 uses gradient
    info = video.render_reel(cfg, title=script["title"], scenes=script["scenes"], speech=speech, clips=clips,
                             workdir=wd, out_path=tmp_path / "reel.mp4", language=lang, seed=7)
    assert (info["video"]["width"], info["video"]["height"]) == (1080, 1920)
    assert info["video"]["codec"] == "h264" and info["audio"]["codec"] == "aac"
    assert 15 <= info["duration"] <= 30
    assert abs(info["video"]["fps"] - 30) < 0.5
    assert info["size"] < 50 * 1024 * 1024
    # keep a frame for eyeballing (not asserted)
    from autoreels.ffutil import ffmpeg
    ffmpeg(["-ss", "5", "-i", str(tmp_path / "reel.mp4"), "-frames:v", "1", str(tmp_path / f"frame_{lang}.png")])
    out = Path("/tmp/autoreels_frames")
    out.mkdir(exist_ok=True)
    (out / f"frame_{lang}.png").write_bytes((tmp_path / f"frame_{lang}.png").read_bytes())


def test_short_speech_is_extended_to_minimum(cfg, tmp_path):
    script = make_script("en", 30)  # ~11s of speech
    wd = tmp_path / "w"
    wd.mkdir()
    speech = fake_synth(cfg, " ".join(s["narration"] for s in script["scenes"]), "en", wd)
    clips = fake_fetch_clips(cfg, script["scenes"], [3] * 5, wd, "", 1)
    info = video.render_reel(cfg, title="t", scenes=script["scenes"], speech=speech, clips=clips, workdir=wd,
                             out_path=tmp_path / "r.mp4", language="en", seed=1)
    assert info["duration"] >= 14.5


def test_scene_durations_follow_words(cfg, tmp_path):
    script = make_script("en", 55)
    wd = tmp_path
    speech = fake_synth(cfg, " ".join(s["narration"] for s in script["scenes"]), "en", wd)
    total = speech.duration + 0.6
    d = video.scene_durations(script["scenes"], speech, total)
    assert len(d) == 5 and abs(sum(d) - total) < 0.05 and all(x >= 1.0 for x in d)


def test_validation_rejects_wrong_size(cfg, tmp_path):
    from autoreels.ffutil import ffmpeg
    from autoreels.util import FatalError
    bad = tmp_path / "bad.mp4"
    ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=2", "-f", "lavfi", "-i", "sine=duration=2",
            "-c:v", "libx264", "-c:a", "aac", "-shortest", str(bad)])
    with pytest.raises(FatalError):
        video.validate_output(cfg, bad)


# ---------------------------------------------------------------- full pipeline against the mock Instagram
def test_full_run_publishes_and_logs(cfg, state, mock_ig, host):
    notes = []
    res = run_once(cfg, state, services(cfg, mock_ig, host, notes=notes))
    assert res["status"] == "published" and res["permalink"].startswith("https://instagram.test/reel/")
    # Instagram received a real, valid video
    assert len(mock_ig.media) == 1 and list(host.root.glob("*.mp4"))
    hosted = next(host.root.glob("*.mp4"))
    info = probe(hosted)
    assert (info["video"]["width"], info["video"]["height"]) == (1080, 1920) and 15 <= info["duration"] <= 30
    # caption has title, body and exactly 5 hashtags
    cap = mock_ig.media[0]["caption"]
    assert cap.startswith("Octopus hearts") and cap.count("#") == 5
    # state: topic recorded, post logged, job complete
    assert state.topics()[0]["status"] == "published"
    ev = [e["event"] for e in state.events()]
    assert ev == ["topic_selected", "container_created", "published"]
    assert state.list_jobs(("published",))[0]["media_id"] == "M1"
    assert notes == []


def test_second_run_same_day_does_nothing(cfg, state, mock_ig, host):
    run_once(cfg, state, services(cfg, mock_ig, host))
    res = run_once(cfg, state, services(cfg, mock_ig, host, llm=FakeLLM(topics=[])))
    assert res["status"] == "skipped" and len(mock_ig.media) == 1


def test_failed_job_is_saved_resumed_and_not_duplicated(cfg, state, mock_ig, host):
    notes = []
    llm = FakeLLM()
    # Instagram rejects the first container (permanent media error)
    mock_ig.fail_next.append(("/media", 400, {"error": {"message": "Unsupported format", "code": 352, "error_subcode": 2207026}}))
    r1 = run_once(cfg, state, services(cfg, mock_ig, host, llm=llm, notes=notes))
    assert r1["status"] == "failed" and len(mock_ig.media) == 0
    job = state.list_jobs(("failed",))[0]
    assert job["attempts"] == 1 and "script" in job and "caption" in job
    assert state.topics()[0]["status"] == "reserved"          # topic stays blocked
    assert notes and "will retry" in notes[0][0]
    calls_before = dict(llm.calls)

    # next run resumes the SAME job without new LLM calls and publishes once
    r2 = run_once(cfg, state, services(cfg, mock_ig, host, llm=llm, notes=notes))
    assert r2["status"] == "published" and r2["job_id"] == job["id"]
    assert llm.calls == calls_before
    assert len(mock_ig.media) == 1 and len(state.topics()) == 1


def test_job_dies_after_max_attempts_and_topic_stays_blocked(cfg, state, mock_ig, host):
    notes = []
    llm = FakeLLM()
    for _ in range(3):
        mock_ig.fail_next.append(("/media", 400, {"error": {"message": "bad", "code": 352, "error_subcode": 2207026}}))
        run_once(cfg, state, services(cfg, mock_ig, host, llm=llm, notes=notes))
    assert state.list_jobs(("dead",)) and state.topics()[0]["status"] == "dead"
    assert "permanently failed" in notes[-1][0]
    assert state.find_duplicate("Why octopuses have three hearts") is not None


def test_run_dies_after_publish_before_logging_is_recovered(cfg, state, mock_ig, host):
    """Simulates the runner dying right after Instagram accepted the post: the next run must not post again."""
    svc = services(cfg, mock_ig, host)
    # make _finish crash once, after publish succeeded
    real_finish = pipeline._finish
    boom = {"n": 0}

    def crashing(*a, **k):
        boom["n"] += 1
        if boom["n"] == 1:
            raise RuntimeError("runner died")
        return real_finish(*a, **k)
    pipeline._finish = crashing
    try:
        r1 = run_once(cfg, state, svc)
        assert r1["status"] == "failed" and len(mock_ig.media) == 1
        r2 = run_once(cfg, state, services(cfg, mock_ig, host, llm=FakeLLM(topics=[])))
    finally:
        pipeline._finish = real_finish
    assert r2["status"] == "published" and len(mock_ig.media) == 1  # still exactly one Reel on Instagram


def test_auth_failure_notifies_with_clear_advice(cfg, state, mock_ig, host):
    notes = []
    svc = services(cfg, mock_ig, host, notes=notes)
    mock_ig.token = "something-else-123456"  # token revoked on the server after the client was built => code 190
    r = run_once(cfg, state, svc)
    assert r["status"] == "failed" and "token" in notes[0][1].lower()


def test_dry_run_renders_but_publishes_nothing(cfg, state, mock_ig, host):
    r = run_once(cfg, state, services(cfg, mock_ig, host), dry_run=True)
    assert r["status"] == "rendered" and Path(r["video"]).exists()
    assert mock_ig.media == [] and host.uploads == []
    assert probe(r["video"])["video"]["height"] == 1920


def test_overlong_voiceover_triggers_shortening(cfg, state, mock_ig, host):
    llm = FakeLLM()
    svc = services(cfg, mock_ig, host, llm=llm,
                   write_script=lambda c, l, t: make_script("en", 100),
                   shorten_script=lambda c, l, s, t, n: make_script("en", 50))
    r = run_once(cfg, state, svc)
    assert r["status"] == "published"
    assert state.list_jobs(("published",))[0]["video"]["seconds"] <= 31


def test_hindi_topic_end_to_end(cfg, state, mock_ig, host):
    llm = FakeLLM(topics=[{"topic": "समुद्र के अंदर की रोशनी", "angle": "a", "language": "hi", "search_terms": "bioluminescence", "source": "evergreen"}],
                  script_lang="hi")
    r = run_once(cfg, state, services(cfg, mock_ig, host, llm=llm))
    assert r["status"] == "published"
    assert state.topics()[0]["language"] == "hi"
