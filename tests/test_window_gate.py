from datetime import datetime
from zoneinfo import ZoneInfo

from autoreels.config import Config, DEFAULTS, _merge
from autoreels.pipeline import window_gate

IST = ZoneInfo("Asia/Kolkata")


def _cfg(**pub):
    data = _merge(DEFAULTS, {"timezone": "Asia/Kolkata", "publishing": {"post_time": "19:30", **pub}})
    return Config(data=data)


def at(h, m=0, d=26):
    return datetime(2026, 12, d, h, m, tzinfo=IST)


def test_inside_window_posts_now():
    assert window_gate(_cfg(), at(19, 30)) == ("now", 0.0)
    assert window_gate(_cfg(), at(22, 30)) == ("now", 0.0)


def test_before_window_sleeps_when_close():
    action, secs = window_gate(_cfg(), at(16, 30))
    assert action == "sleep" and secs == 3 * 3600


def test_before_window_defers_when_far():
    action, _ = window_gate(_cfg(), at(9, 37))
    assert action == "defer"


def test_after_window_defers_to_next_day():
    action, secs = window_gate(_cfg(), at(23, 0))
    assert action == "defer" and secs == (20 * 3600 + 30 * 60)


def test_no_post_time_means_always_now():
    assert window_gate(_cfg(post_time=None), at(3, 0)) == ("now", 0.0)
