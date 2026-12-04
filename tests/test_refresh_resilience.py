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
