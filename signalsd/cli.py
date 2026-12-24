"""signalsd command line. Every command is idempotent, so systemd timers can re-run them safely."""

import argparse
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import alert, db, edgar, prices, score, study
from .config import Config, load_dotenv

log = logging.getLogger("signalsd")


def universe(cfg: Config, ed: edgar.Edgar) -> list[dict]:
    path = cfg.db.parent / "universe.json"
    if not path.exists() or (datetime.now().timestamp() - path.stat().st_mtime) > 7 * 86400:
        try:
            path.write_text(json.dumps(ed.sp500()))
        except Exception as e:  # keep last week's list rather than stop (or cache an empty one)
            if not path.exists():
                raise
            log.warning("universe refresh failed, keeping the old list: %s", e)
    return json.loads(path.read_text())


def ingest(con, ed: edgar.Edgar, filings: list[dict], tickers: dict[int, str], workers: int = 6) -> int:
    known = {r[0] for r in con.execute("SELECT accession FROM filings")}
    new = []
    for f in filings:  # two share classes of one company (GOOG/GOOGL) list the same filings twice
        if f["accession"] not in known:
            known.add(f["accession"])
            new.append(f)

    def fetch(f):
        try:
            return f, ed.filing_text(f)
        except Exception as e:  # one bad document shouldn't stop the run
            log.warning("text failed %s: %s", f["accession"], e)
            return f, None

    n = 0
    with ThreadPoolExecutor(workers) as pool:
        for fut in as_completed([pool.submit(fetch, f) for f in new]):
            f, text = fut.result()
            if text is None:  # not stored, so the next run fetches it again instead of keeping an empty filing
                continue
            con.execute(
                "INSERT OR IGNORE INTO filings(accession, cik, ticker, company, form, items, accepted_at, url, text)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    f["accession"],
                    f["cik"],
                    tickers.get(f["cik"]),
                    f["company"],
                    f["form"],
                    f["items"],
                    f["accepted_at"],
                    f["url"],
                    text,
                ),
            )
            n += 1
            if n % 200 == 0:
                con.commit()
                log.info("ingested %d/%d", n, len(new))
    con.commit()
    return n


def cmd_backfill(cfg, a):
    cfg.require_sec()
    ed, con = edgar.Edgar(cfg.sec_user_agent), db.connect(cfg.db)
    uni = universe(cfg, ed)[: a.companies or None]
    tickers = {u["cik"]: u["ticker"] for u in uni}
    filings = []
    for i, u in enumerate(uni, 1):
        try:
            filings += ed.company_8ks(u["cik"], a.since)
        except Exception as e:
            log.warning("submissions failed %s: %s", u["ticker"], e)
        if i % 50 == 0:
            log.info("listed %d/%d companies, %d filings", i, len(uni), len(filings))
    log.info("%d 8-Ks since %s across %d companies", len(filings), a.since, len(uni))
    n = ingest(con, ed, filings, tickers)
    db.beat(con, "backfill", f"{n} new")
    print(f"ingested {n} new filings")


def send_alerts(con, cfg: Config) -> int:
    """Alert on every recent high-materiality score that has no row in `alerts` yet.

    Works from the database, not from "what this run scored", so an alert that failed to send (Telegram down, or
    the run died after scoring) goes out on the next poll, and one that was sent is never sent twice. Only filings
    accepted in the last 4 days qualify (`poll` looks back 3 calendar days), so a backfill never pages anyone.
    """
    since = (datetime.now(UTC) - timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%S")
    q = (
        "SELECT f.accession, f.ticker, f.url, s.materiality, s.direction, s.event_type, s.summary "
        "FROM scores s JOIN filings f ON f.accession=s.accession LEFT JOIN alerts a ON a.accession=s.accession "
        "WHERE s.model=? AND s.materiality>=? AND a.accession IS NULL AND f.accepted_at>=? ORDER BY f.accepted_at"
    )
    sent = 0
    for r in con.execute(q, (cfg.model, cfg.alert_min_materiality, since)).fetchall():
        if alert.telegram(cfg.telegram_token, cfg.telegram_chat, alert.format_signal(r, r)):
            con.execute("INSERT OR IGNORE INTO alerts(accession) VALUES (?)", (r["accession"],))
            con.commit()  # straight away: a crash later in the loop must not cause a second send
            sent += 1
    return sent


def cmd_poll(cfg, a):
    """Live loop body: new 8-Ks from the EDGAR feed -> text -> score -> alert. Run by a systemd timer."""
    cfg.require_sec()
    ed, con = edgar.Edgar(cfg.sec_user_agent), db.connect(cfg.db)
    uni = {u["cik"]: u for u in universe(cfg, ed)}
    hits = ed.current_8k_ciks() & set(uni)
    since = (date.today() - timedelta(days=3)).isoformat()
    filings = [f for cik in hits for f in ed.company_8ks(cik, since)]
    n = ingest(con, ed, filings, {c: u["ticker"] for c, u in uni.items()})
    try:
        scored = score.score_now(con, cfg.model, score.unscored(con, cfg.model, limit=50))  # also clears any backlog
    finally:  # scores are committed one by one, so alert on those even if a later filing raised
        sent = send_alerts(con, cfg)
    db.beat(con, "poll", f"{len(hits)} feed hits, {n} new, {len(scored)} scored, {sent} alerts")
    log.info("poll: %d feed hits, %d new, %d scored, %d alerts", len(hits), n, len(scored), sent)


def cmd_score(cfg, a):
    con = db.connect(cfg.db)
    model = a.model or cfg.model
    rows = score.unscored(con, model, a.limit or None)
    if not rows:
        return print("nothing to score")
    if a.batch:
        print("submitted", score.submit_batch(con, model, rows), f"({len(rows)} filings)")
    else:
        done = score.score_now(con, model, rows)
        spent = con.execute("SELECT sum(cost_usd) FROM scores WHERE model=?", (model,)).fetchone()[0]
        for f, d in done:
            print(
                f"{f['ticker']:6} {f['items']:14} m={d['materiality']} {d['direction']:8} {d['event_type']:22} "
                f"{d['summary'][:70]}"
            )
        print(f"{len(done)} scored; total spend on {model}: US${spent:.4f}")


def cmd_collect(cfg, a):
    con = db.connect(cfg.db)
    got, failed, running = score.collect_batches(con)
    db.beat(con, "collect", f"{got} collected, {failed} failed, {running} running")
    print(f"collected {got}, failed {failed}, still running {running}")


def cmd_prices(cfg, a):
    con = db.connect(cfg.db)
    tickers = [r[0] for r in con.execute("SELECT DISTINCT ticker FROM filings WHERE ticker IS NOT NULL")]
    n = prices.update(con, [study.BENCH] + tickers, a.since)
    db.beat(con, "prices", f"{n} tickers")
    print(f"prices for {n} tickers")


def cmd_study(cfg, a):
    print(study.run(db.connect(cfg.db), a.model or cfg.model, Path(a.out), a.cutoff))


def cmd_stats(cfg, a):
    con = db.connect(cfg.db)
    q = lambda s: con.execute(s).fetchall()
    print(
        "filings",
        q("SELECT count(*) FROM filings")[0][0],
        "| with text",
        q("SELECT count(*) FROM filings WHERE length(text) > 200")[0][0],
    )
    for r in q("SELECT model, count(*), round(sum(cost_usd), 4) FROM scores GROUP BY model"):
        print("scores", tuple(r))
    for r in q("SELECT materiality, count(*) FROM scores GROUP BY 1 ORDER BY 1"):
        print("  materiality", tuple(r))
    for r in q("SELECT id, n, status FROM batches"):
        print("batch", tuple(r))


def cmd_health(cfg, a):
    """Exit 1 if the poller hasn't succeeded recently (systemd OnFailure= turns that into an alert)."""
    con = db.connect(cfg.db)
    row = con.execute("SELECT ok_at, detail FROM heartbeat WHERE job='poll'").fetchone()
    age = (
        (datetime.now(UTC).replace(tzinfo=None) - datetime.fromisoformat(row["ok_at"])).total_seconds() / 60
        if row
        else None
    )
    if age is None or age > a.max_minutes:
        msg = f"signalsd: poller stale ({'never ran' if age is None else f'{age:.0f} min'})"
        alert.telegram(cfg.telegram_token, cfg.telegram_chat, msg)
        print(msg)
        sys.exit(1)
    print(f"ok: last poll {age:.1f} min ago ({row['detail']})")


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpx2", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    ap = argparse.ArgumentParser(prog="signalsd")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("backfill")
    p.add_argument("--since", default="2023-01-01")
    p.add_argument("--companies", type=int, default=0)
    sp.add_parser("poll")
    p = sp.add_parser("score")
    p.add_argument("--batch", action="store_true")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--model")
    sp.add_parser("collect")
    sp.add_parser("prices").add_argument("--since", default="2022-12-01")
    p = sp.add_parser("study")
    p.add_argument("--out", default="results")
    p.add_argument("--model")
    p.add_argument("--cutoff", default="", help="model training cutoff YYYY-MM-DD; splits results before/after")
    sp.add_parser("stats")
    sp.add_parser("health").add_argument("--max-minutes", type=int, default=30)
    a = ap.parse_args(argv)
    load_dotenv()
    cfg = Config.load()
    {
        "backfill": cmd_backfill,
        "poll": cmd_poll,
        "score": cmd_score,
        "collect": cmd_collect,
        "prices": cmd_prices,
        "study": cmd_study,
        "stats": cmd_stats,
        "health": cmd_health,
    }[a.cmd](cfg, a)


if __name__ == "__main__":
    main()
