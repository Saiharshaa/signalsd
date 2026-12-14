"""Score a filing with Claude: event type, materiality, direction. Live = one call; backfill = batches."""

import json
import sqlite3

import anthropic

PRICE = {  # US$ per MTok (input, output), standard tier; batches are half
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}
EVENTS = [
    "earnings",
    "guidance_change",
    "m_and_a",
    "executive_change",
    "financing_debt",
    "restructuring_layoffs",
    "legal_regulatory",
    "accounting_restatement",
    "capital_return",
    "material_contract",
    "shareholder_vote",
    "other",
]
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["event_type", "materiality", "direction", "confidence", "summary"],
    "properties": {
        "event_type": {"type": "string", "enum": EVENTS},
        "materiality": {"type": "integer", "description": "1 routine/boilerplate ... 5 likely to move the stock >5%"},
        "direction": {"type": "string", "enum": ["positive", "negative", "neutral", "mixed"]},
        "confidence": {"type": "number", "description": "0-1"},
        "summary": {"type": "string", "description": "max 25 words"},
    },
}
SYSTEM = """You are an equity event analyst. You read one SEC Form 8-K and judge, as of the moment it was filed, \
how much new, price-relevant information it contains for the company's stock.

materiality: 1 = routine/administrative (bylaw tweak, routine vote results, scheduled dividend); 2 = minor; \
3 = notable but largely expected; 4 = significant surprise or large deal; 5 = likely to move the stock more than 5% \
(e.g. guidance cut, CEO exit without successor, restatement, transformative M&A).
direction: the likely first-day effect on the stock.
Judge only from the filing text. Do not use any knowledge of what happened after the filing date."""


def params(f: sqlite3.Row, model: str) -> dict:
    body = (
        f"Company: {f['company']} ({f['ticker']})\nForm: {f['form']}  Items: {f['items']}\n"
        f"Accepted: {f['accepted_at']}\n\n{f['text']}"
    )
    return {
        "model": model,
        "max_tokens": 1024,
        "system": SYSTEM,
        "thinking": {"type": "disabled"},
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        "messages": [{"role": "user", "content": body}],
    }


def cost(model: str, usage, batch: bool) -> float:
    pin, pout = PRICE[model]
    c = (usage.input_tokens * pin + usage.output_tokens * pout) / 1e6
    return c / 2 if batch else c


def save(con: sqlite3.Connection, accession: str, model: str, msg, batch: bool) -> dict | None:
    if msg.stop_reason == "refusal":
        return None
    text = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        d = json.loads(text)
    except json.JSONDecodeError:
        return None
    con.execute(
        "INSERT OR REPLACE INTO scores(accession, model, event_type, materiality, direction, confidence, "
        "summary, raw, cost_usd) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            accession,
            model,
            d["event_type"],
            max(1, min(5, int(d["materiality"]))),
            d["direction"],
            float(d["confidence"]),
            d["summary"],
            text,
            cost(model, msg.usage, batch),
        ),
    )
    return d


def unscored(con: sqlite3.Connection, model: str, limit: int | None = None) -> list[sqlite3.Row]:
    q = (
        "SELECT f.* FROM filings f LEFT JOIN scores s ON s.accession=f.accession AND s.model=? "
        "WHERE s.accession IS NULL AND length(f.text) > 200 ORDER BY f.accepted_at DESC"
    )
    return con.execute(q + (f" LIMIT {int(limit)}" if limit else ""), (model,)).fetchall()


def score_now(con: sqlite3.Connection, model: str, rows) -> list[tuple[sqlite3.Row, dict]]:
    client, out = anthropic.Anthropic(), []
    for f in rows:
        d = save(con, f["accession"], model, client.messages.create(**params(f, model)), batch=False)
        con.commit()
        if d:
            out.append((f, d))
    return out


def submit_batch(con: sqlite3.Connection, model: str, rows) -> list[str]:
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    client, ids = anthropic.Anthropic(), []
    for i in range(0, len(rows), 20_000):
        chunk = rows[i : i + 20_000]
        b = client.messages.batches.create(
            requests=[
                Request(custom_id=f["accession"], params=MessageCreateParamsNonStreaming(**params(f, model)))
                for f in chunk
            ]
        )
        con.execute(
            "INSERT INTO batches(id, model, n, status) VALUES (?,?,?,?)", (b.id, model, len(chunk), "submitted")
        )
        con.commit()
        ids.append(b.id)
    return ids


def collect_batches(con: sqlite3.Connection) -> tuple[int, int, int]:
    """-> (collected, failed, still_running)."""
    client, got, failed, running = anthropic.Anthropic(), 0, 0, 0
    for b in con.execute("SELECT id, model FROM batches WHERE status != 'collected'").fetchall():
        st = client.messages.batches.retrieve(b["id"])
        if st.processing_status != "ended":
            running += 1
            continue
        for res in client.messages.batches.results(b["id"]):
            if res.result.type == "succeeded" and save(con, res.custom_id, b["model"], res.result.message, True):
                got += 1
            else:
                failed += 1
        con.execute("UPDATE batches SET status='collected' WHERE id=?", (b["id"],))
        con.commit()
    return got, failed, running
