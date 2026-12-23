"""get_page retry rules, the 403 exit code, and the 'already refreshed today' gate. No network, no sleeping."""
import os, sys
from datetime import datetime, timezone

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import refresh as R
import refreshed_today as T


class Resp:
    def __init__(self, code, text="", js=None):
        self.status_code, self.text, self._js = code, text, js

    def json(self):
        return self._js


def seq(*items):
    it = iter(items)
    calls = []

    def get(url, **kw):
        calls.append(url)
        x = next(it)
        if isinstance(x, Exception):
            raise x
        return x
    get.calls = calls
    return get


def test_get_page_retries_5xx_and_connection_errors_then_succeeds():
    waits = []
    get = seq(Resp(503), requests.ConnectionError("reset"), Resp(200))
    assert R.get_page("u", get=get, sleep=waits.append).status_code == 200
    assert len(get.calls) == 3 and waits == [30, 60]


def test_get_page_never_retries_403_or_429():
    for code in (403, 429):
        get = seq(Resp(code), Resp(200))
        assert R.get_page("u", get=get, sleep=lambda s: None).status_code == code
        assert len(get.calls) == 1


def test_get_page_gives_up_after_three_tries():
    assert R.get_page("u", get=seq(Resp(500), Resp(502), Resp(504)), sleep=lambda s: None).status_code == 504
    with pytest.raises(requests.ConnectionError):
        R.get_page("u", get=seq(*[requests.ConnectionError("x")] * 3), sleep=lambda s: None)


def test_fetch_new_exits_with_the_refused_code_on_403(monkeypatch, capsys):
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    monkeypatch.setattr(R, "get_page", lambda url: Resp(403))
    with pytest.raises(SystemExit) as e:
        R.fetch_new("https://x/?page={}", lambda *_: ([], []))
    assert e.value.code == R.EXIT_REFUSED == 3
    assert "refused by flra.gov" in capsys.readouterr().out


def test_fetch_new_other_failures_exit_1(monkeypatch):
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    monkeypatch.setattr(R, "get_page", lambda url: Resp(500))
    with pytest.raises(SystemExit) as e:
        R.fetch_new("https://x/?page={}", lambda *_: ([], []))
    assert e.value.code not in (0, 3)


DAY = "2026-12-04"


def test_gate_ignores_github_runs_a_refused_slot_ends_success_too(monkeypatch):
    monkeypatch.setattr(T, "hf_commit_today", lambda day: None)
    monkeypatch.setattr(T, "marker_today", lambda day: None)
    assert not hasattr(T, "successful_run_today")
    assert T.evidence(DAY) is None
    monkeypatch.setattr(T, "hf_commit_today", lambda day: "Hugging Face commit abc")
    assert T.evidence(DAY) == "Hugging Face commit abc"

def test_gate_marker_file(tmp_path):
    assert T.marker_today(DAY, str(tmp_path)) is None
    (tmp_path / "last_success").write_text("2026-12-03T22:30:00Z")
    assert T.marker_today(DAY, str(tmp_path)) is None
    (tmp_path / "last_success").write_text("2026-12-04T22:30:00Z")
    assert T.marker_today(DAY, str(tmp_path))


def test_today_is_the_utc_date():
    assert T.today_utc(datetime(2026, 12, 4, 23, 59, tzinfo=timezone.utc)) == "2026-12-04"


class Commit:
    def __init__(self, title, when):
        self.title, self.created_at, self.commit_id = title, when, "abcdef123456"


def test_last_refresh_age_counts_heartbeat_and_data_commits_and_skips_others():
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    commits = [Commit("Update README", datetime(2026, 12, 6, 11, 0, tzinfo=timezone.utc)),
               Commit("Refresh: heartbeat, nothing new", datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)),
               Commit("Refresh: +3 authority_decisions", datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc))]
    hours, what = T.last_refresh_age_hours(now, commits)
    assert hours == 24.0 and "heartbeat" in what
    assert T.last_refresh_age_hours(now, commits[:1]) is None  # no refresh commit at all
    assert T.last_refresh_age_hours(now, [object()]) is None  # unreadable


def test_max_age_check_fails_when_too_old_or_unreadable(monkeypatch):
    for ret, code in (((40.0, "x"), 1), ((3.0, "x"), 0), ((36.0, "x"), 0), (None, 1)):
        monkeypatch.setattr(T, "last_refresh_age_hours", lambda *a, r=ret: r)
        assert T.check_max_age(36) == code


def test_distinct_keys_separates_a_second_decision_under_the_same_url():
    import pandas as pd
    old = pd.DataFrame({"html_url": ["https://x/fsip/2026fs_"], "pdf_url": ["a.pdf"], "case_number": ["2026 FSIP 006"]})
    new = pd.DataFrame({"html_url": ["https://x/fsip/2026fs_", "https://x/fsip/2026fs_", "https://x/fsip/2026fs_-1", "https://x/fsip/2026fs_-1"],
                        "pdf_url": ["a.pdf", "b.pdf", "c.pdf", "c.pdf"],
                        "case_number": ["2026 FSIP 006", "2026 FSIP 007", "2026 FSIP 008", "2026 FSIP 008"]})
    got, n = R.distinct_keys(new, old)
    assert list(got["html_url"]) == ["https://x/fsip/2026fs_", "https://x/fsip/2026fs_#2026_FSIP_007", "https://x/fsip/2026fs_-1"]
    assert n == 1
    merged = R.merge(old, got)
    assert len(merged) == 3 and merged["html_url"].is_unique
    # the next run sees the same listing: the same keys, so nothing is added twice
    again, _ = R.distinct_keys(new, merged)
    assert sorted(again["html_url"]) == sorted(got["html_url"])
    assert len(R.merge(merged, again)) == 3


def test_distinct_keys_leaves_ordinary_rows_alone():
    import pandas as pd
    new = pd.DataFrame({"html_url": ["u1", "u2"], "pdf_url": ["a", None], "case_number": ["1", "2"]})
    old = pd.DataFrame({"html_url": ["u2"], "pdf_url": [None], "case_number": ["2"]})
    got, n = R.distinct_keys(new, old)
    assert list(got["html_url"]) == ["u1", "u2"] and n == 0


def test_late_slot_is_judged_by_the_day_it_was_due():
    utc = lambda *a: datetime(*a, tzinfo=timezone.utc)
    assert T.slot_day("5 20 * * *", utc(2026, 12, 23, 0, 12)) == "2026-12-22"  # run 51205520174
    assert T.slot_day("5 20 * * *", utc(2026, 12, 22, 1, 59)) == "2026-12-21"  # run 50949548068
    assert T.slot_day("5 20 * * *", utc(2026, 12, 22, 21, 52)) == "2026-12-22"
    assert T.slot_day("5 11 * * *", utc(2026, 12, 22, 17, 55)) == "2026-12-22"
