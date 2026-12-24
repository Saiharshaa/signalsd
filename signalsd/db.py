import sqlite3
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS filings (
    accession   TEXT PRIMARY KEY,
    cik         INTEGER NOT NULL,
    ticker      TEXT,
    company     TEXT,
    form        TEXT NOT NULL,
    items       TEXT,             -- e.g. "2.02,9.01"
    accepted_at TEXT NOT NULL,    -- ISO UTC from EDGAR ("...Z"); study.event_day converts to New York
    url         TEXT,
    text        TEXT,             -- cleaned body (primary doc, or EX-99 when the primary is a stub)
    fetched_at  TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS filings_ticker ON filings(ticker, accepted_at);
CREATE TABLE IF NOT EXISTS scores (
    accession   TEXT NOT NULL REFERENCES filings(accession),
    model       TEXT NOT NULL,
    event_type  TEXT, materiality INTEGER, direction TEXT, confidence REAL,
    summary     TEXT, raw TEXT, cost_usd REAL,
    scored_at   TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (accession, model)
);
CREATE TABLE IF NOT EXISTS prices (
    ticker TEXT NOT NULL, date TEXT NOT NULL, close REAL NOT NULL,
    PRIMARY KEY (ticker, date)
);
CREATE TABLE IF NOT EXISTS alerts (
    accession TEXT PRIMARY KEY, sent_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY, model TEXT, n INTEGER, status TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS heartbeat (
    job TEXT PRIMARY KEY, ok_at TEXT, detail TEXT
);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def beat(con: sqlite3.Connection, job: str, detail: str = "") -> None:
    con.execute(
        "INSERT INTO heartbeat(job, ok_at, detail) VALUES (?, datetime('now'), ?) "
        "ON CONFLICT(job) DO UPDATE SET ok_at=excluded.ok_at, detail=excluded.detail",
        (job, detail),
    )
    con.commit()
