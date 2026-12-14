"""Daily adjusted closes from Yahoo's public chart endpoint (no key). Cached in SQLite."""

import sqlite3
import time
from datetime import UTC, datetime

import httpx

CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{t}?period1={a}&period2={b}&interval=1d&events=div,split"


def fetch(ticker: str, start: str) -> list[tuple[str, float]]:
    a = int(datetime.fromisoformat(start).replace(tzinfo=UTC).timestamp())
    b = int(time.time())
    r = httpx.get(CHART.format(t=ticker, a=a, b=b), timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    if r.status_code == 404:
        return []
    r.raise_for_status()
    res = r.json()["chart"]["result"]
    if not res:
        return []
    res = res[0]
    ts = res.get("timestamp") or []
    adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or res["indicators"]["quote"][0]["close"]
    return [(datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d"), c) for t, c in zip(ts, adj, strict=False) if c]


def update(con: sqlite3.Connection, tickers: list[str], start: str) -> int:
    n = 0
    for t in tickers:
        try:
            rows = fetch(t, start)
        except httpx.HTTPError:
            continue
        con.executemany(
            "INSERT OR REPLACE INTO prices(ticker, date, close) VALUES (?,?,?)", [(t, d, c) for d, c in rows]
        )
        con.commit()
        n += bool(rows)
        time.sleep(0.3)
    return n
