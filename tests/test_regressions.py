"""Regression tests for the bugs fixed in the December 2026 bug sweep. No network: everything is faked."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from signalsd import alert, cli, db, edgar, score, study
from signalsd.config import Config

MODEL = "claude-haiku-5-5"


def cfg(tmp_path, ua="Test Runner test@signalsd.invalid"):
    return Config(tmp_path / "t.db", ua, MODEL, "token", "chat", 4)


def iso(days_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def add_filing(con, acc, accepted_at, materiality=None, ticker="AAA"):
    con.execute(
        "INSERT INTO filings(accession, cik, ticker, company, form, items, accepted_at, url, text)"
        " VALUES (?,1,?,'Co','8-K','8.01',?,'https://example.test/doc',?)",
        (acc, ticker, accepted_at, "x" * 300),
    )
    if materiality is not None:
        con.execute(
            "INSERT INTO scores(accession, model, event_type, materiality, direction, confidence, summary)"
            " VALUES (?,?,'other',?,'positive',0.9,'Summary.')",
            (acc, MODEL, materiality),
        )
    con.commit()


# ---------------------------------------------------------------- event study


def test_study_skips_events_whose_prices_are_not_on_the_benchmark_days(tmp_path):
    """A stock with a missing daily bar used to be compared with SPY over a different set of days."""
    con = db.connect(tmp_path / "t.db")
    days = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]
    for d in days:
        con.execute("INSERT INTO prices VALUES ('SPY', ?, 100)", (d,))
        con.execute("INSERT INTO prices VALUES ('ONE', ?, 100)", (d,))
        con.execute("INSERT INTO prices VALUES ('TWO', ?, ?)", (d, 110 if d >= "2025-01-07" else 100))
        if d != "2025-01-07":  # GAP has no bar on day +1, so its "next close" is really the 8th, when it jumps
            con.execute("INSERT INTO prices VALUES ('GAP', ?, ?)", (d, 150 if d == "2025-01-08" else 100))
    add_filing(con, "one", "2025-01-06T10:00:00-05:00", 1, "ONE")
    add_filing(con, "two", "2025-01-06T10:00:00-05:00", 3, "TWO")
    add_filing(con, "gap", "2025-01-06T10:00:00-05:00", 5, "GAP")
    report = study.run(con, MODEL, tmp_path / "out")
    assert "events with prices: **2**" in report
    assert "| 3 | 1 | 10.00% |" in report
    assert "| 5 |" not in report  # GAP used to appear here with a 50% move that happened on day +2


def test_car_path_needs_matching_days():
    bd = [f"2025-01-{d:02d}" for d in range(1, 21)]
    flat = [100.0] * len(bd)
    assert study.car_path(bd, flat, bd, flat, "2025-01-03", span=10) == [0.0] * 12
    holes = bd[:5] + bd[6:]  # the stock is missing one day inside the drift window
    assert study.car_path(holes, flat[:-1], bd, flat, "2025-01-03", span=10) is None


# ---------------------------------------------------------------- ingest


class FakeEdgar:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def filing_text(self, f):
        self.calls.append(f["accession"])
        if f["accession"] in self.fail:
            raise httpx.ConnectError("boom")
        return "body " * 100


def filing(acc):
    return {"accession": acc, "cik": 1, "company": "Co", "form": "8-K", "items": "8.01", "accepted_at": iso(0),
            "url": "https://example.test/" + acc}  # fmt: skip


def test_ingest_fetches_a_filing_listed_twice_only_once(tmp_path):
    """Two share classes (GOOG/GOOGL) share one CIK, so the backfill lists every one of their filings twice."""
    con, ed = db.connect(tmp_path / "t.db"), FakeEdgar()
    n = cli.ingest(con, ed, [filing("a"), filing("a"), filing("b")], {1: "AAA"})
    assert n == 2 and sorted(ed.calls) == ["a", "b"]


def test_ingest_retries_a_failed_download_next_time(tmp_path):
    """A failed download used to be stored as an empty filing, which is never fetched or scored again."""
    con = db.connect(tmp_path / "t.db")
    assert cli.ingest(con, FakeEdgar(fail={"a"}), [filing("a"), filing("b")], {1: "AAA"}) == 1
    assert [r[0] for r in con.execute("SELECT accession FROM filings")] == ["b"]
    assert cli.ingest(con, FakeEdgar(), [filing("a"), filing("b")], {1: "AAA"}) == 1  # second run picks it up
    assert con.execute("SELECT length(text) FROM filings WHERE accession='a'").fetchone()[0] > 200


# ---------------------------------------------------------------- alerts


def test_unsent_alert_is_retried_and_never_sent_twice(tmp_path, monkeypatch):
    """An alert whose Telegram call failed used to be lost: the filing was already scored, so never revisited."""
    c = cfg(tmp_path)
    con = db.connect(c.db)
    add_filing(con, "hot", iso(0.1), 5)
    add_filing(con, "dull", iso(0.1), 2)
    add_filing(con, "old", iso(30), 5)  # backlog from a backfill: must not page anyone
    sent, ok = [], [False]
    monkeypatch.setattr(alert, "telegram", lambda token, chat, text: sent.append(text) or ok[0])
    assert cli.send_alerts(con, c) == 0 and len(sent) == 1  # Telegram down
    ok[0] = True
    assert cli.send_alerts(con, c) == 1 and len(sent) == 2  # retried on the next poll
    assert cli.send_alerts(con, c) == 0 and len(sent) == 2  # and not sent again
    assert "AAA 8-K · materiality 5/5" in sent[-1]
    assert [r[0] for r in con.execute("SELECT accession FROM alerts")] == ["hot"]


def test_poll_still_alerts_when_scoring_stops_halfway(tmp_path, monkeypatch):
    """One API error mid-run used to drop the alerts for every filing scored before it."""
    c = cfg(tmp_path)
    con = db.connect(c.db)
    add_filing(con, "hot", iso(0.1))
    con.close()

    def score_then_fail(con, model, rows):
        con.execute(
            "INSERT INTO scores(accession, model, event_type, materiality, direction, confidence, summary)"
            " VALUES ('hot', ?, 'other', 5, 'negative', 0.9, 'Summary.')",
            (model,),
        )
        con.commit()
        raise RuntimeError("API overloaded")

    sent = []
    monkeypatch.setattr(score, "score_now", score_then_fail)
    monkeypatch.setattr(alert, "telegram", lambda token, chat, text: sent.append(text) or True)
    monkeypatch.setattr(cli, "universe", lambda cfg, ed: [])
    monkeypatch.setattr(edgar.Edgar, "current_8k_ciks", lambda self: set())
    with pytest.raises(RuntimeError):
        cli.cmd_poll(c, SimpleNamespace())
    assert len(sent) == 1 and sent[0].startswith("▼ AAA")


def test_telegram_network_error_is_a_failed_send_not_a_crash(monkeypatch):
    def down(*a, **k):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(httpx, "post", down)
    assert alert.telegram("token", "chat", "hello") is False


# ---------------------------------------------------------------- universe / SEC identity


def test_sp500_rejects_an_error_page(monkeypatch):
    """A 404/500 from the list's host used to parse as an empty universe, cached for a week."""
    req = httpx.Request("GET", edgar.SP500_CSV)
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(404, text="404: Not Found", request=req))
    with pytest.raises(httpx.HTTPStatusError):
        edgar.Edgar("Test Runner test@signalsd.invalid").sp500()
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, text="<html>oops</html>", request=req))
    with pytest.raises(ValueError):
        edgar.Edgar("Test Runner test@signalsd.invalid").sp500()


def test_universe_keeps_the_old_list_when_refresh_fails(tmp_path):
    c = cfg(tmp_path)
    path = tmp_path / "universe.json"

    class Down:
        def sp500(self):
            raise httpx.ConnectError("down")

    with pytest.raises(httpx.ConnectError):  # nothing cached yet: fail loudly, write nothing
        cli.universe(c, Down())
    assert not path.exists()
    path.write_text('[{"ticker": "AAA", "company": "Co", "cik": 1}]')
    old = datetime.now().timestamp() - 30 * 86400
    import os

    os.utime(path, (old, old))
    assert cli.universe(c, Down())[0]["ticker"] == "AAA"


def test_placeholder_sec_contact_is_rejected(tmp_path):
    with pytest.raises(SystemExit):
        cfg(tmp_path, "Your Name you@example.com").require_sec()
    with pytest.raises(SystemExit):
        cfg(tmp_path, "no contact").require_sec()
    cfg(tmp_path).require_sec()
