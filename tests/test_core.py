from types import SimpleNamespace

from signalsd import db, edgar, score, study


def test_clean_skips_cover_page():
    raw = (
        "<html><head><style>x{}</style></head><body><p>UNITED STATES SECURITIES AND EXCHANGE COMMISSION</p>"
        "<p>Check the appropriate box...</p><p>Item&nbsp;5.02 Departure of Directors</p>"
        + "<p>The CEO resigned effective immediately.</p>" * 20
        + "</body></html>"
    )
    t = edgar.clean(raw)
    assert t.startswith("Item 5.02") and "CEO resigned" in t and "style" not in t


def test_event_day_after_close_rolls_forward():
    assert study.event_day("2025-02-04T16:05:00-05:00") == "2025-02-05"
    assert study.event_day("2025-02-04T08:30:00-05:00") == "2025-02-04"
    assert study.event_day("2025-02-04T21:30:00.000Z") == "2025-02-05"  # 16:30 New York


def test_window_return_and_gaps():
    dates = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
    px = [100, 100, 110, 121]
    assert abs(study.window_ret(dates, px, "2025-01-04") - 0.21) < 1e-9  # weekend -> Monday
    assert study.window_ret(dates, px, "2025-01-07") is None  # no day after
    assert study.window_ret(dates, px, "2024-12-01") is None  # no day before


def test_spearman_handles_ties():
    assert abs(study.spearman([1, 2, 3, 4], [10, 20, 30, 40]) - 1) < 1e-9
    assert study.spearman([1, 1, 2, 2], [1, 2, 3, 4]) > 0.8


def test_save_score_roundtrip(tmp_path):
    con = db.connect(tmp_path / "t.db")
    con.execute("INSERT INTO filings(accession, cik, form, accepted_at) VALUES ('a1', 1, '8-K', '2025-01-02')")
    msg = SimpleNamespace(
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=2000, output_tokens=100),
        content=[
            SimpleNamespace(
                type="text",
                text='{"event_type":"m_and_a","materiality":7,'
                '"direction":"positive","confidence":0.8,"summary":"Deal."}',
            )
        ],
    )
    d = score.save(con, "a1", "claude-haiku-5-5", msg, batch=True)
    row = con.execute("SELECT materiality, cost_usd FROM scores").fetchone()
    assert d["event_type"] == "m_and_a" and row[0] == 5  # clamped to 1-5
    assert abs(row[1] - (2000 * 0.10 + 100 * 0.50) / 1e6 / 2) < 1e-12


def test_refusal_not_saved(tmp_path):
    con = db.connect(tmp_path / "t.db")
    msg = SimpleNamespace(stop_reason="refusal", usage=None, content=[])
    assert score.save(con, "a1", "claude-haiku-5-5", msg, batch=False) is None
