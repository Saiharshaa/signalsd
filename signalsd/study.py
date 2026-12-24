"""Event study: do filings the model rates as more material move the stock more?

Abnormal return AR = stock return - SPY return, measured from the close before the event day to the close
after it (window [-1, +1]). The event day is the filing day if EDGAR accepted it before 16:00 New York time,
otherwise the next trading day.
"""

import math
import sqlite3
import statistics as st
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
BENCH = "SPY"


def series(con, ticker):
    rows = con.execute("SELECT date, close FROM prices WHERE ticker=? ORDER BY date", (ticker,)).fetchall()
    return [r[0] for r in rows], [r[1] for r in rows]


def event_day(accepted_at: str) -> str:
    t = datetime.fromisoformat(accepted_at.replace("Z", "+00:00"))
    local = t.astimezone(NY) if t.tzinfo else t
    d = local.date()
    return (d + timedelta(days=1)).isoformat() if local.hour >= 16 else d.isoformat()


def window_ret(dates, px, day, pre=1, post=1):
    i = bisect_left(dates, day)  # first trading day on/after the event day
    if i - pre < 0 or i + post >= len(dates):
        return None
    if (datetime.fromisoformat(dates[i]) - datetime.fromisoformat(day)).days > 5:  # gap in price history
        return None
    return px[i + post] / px[i - pre] - 1


def same_days(dates, bd, day, pre=1, post=1):
    """True if the stock and the benchmark have the same trading days over the window around `day`.

    A stock with a missing daily bar would otherwise be compared with SPY over a different set of days.
    """
    i, j = bisect_left(dates, day), bisect_left(bd, day)
    return i >= pre and j >= pre and dates[i - pre : i + post + 1] == bd[j - pre : j + post + 1]


def car_path(dates, px, bd, bpx, day, span=10):
    i, j = bisect_left(dates, day), bisect_left(bd, day)
    if i < 1 or j < 1 or i + span >= len(dates) or j + span >= len(bd):
        return None
    if not same_days(dates, bd, day, 1, span):
        return None
    return [(px[i + k] / px[i - 1] - 1) - (bpx[j + k] / bpx[j - 1] - 1) for k in range(-1, span + 1)]


def ci95(xs):
    if len(xs) < 2:
        return float("nan")
    return 1.96 * st.stdev(xs) / math.sqrt(len(xs))


def spearman(x, y):
    def ranks(v):
        order = sorted(range(len(v)), key=v.__getitem__)
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r

    rx, ry = ranks(x), ranks(y)
    return st.correlation(rx, ry)


def run(con: sqlite3.Connection, model: str, out: Path, cutoff: str = "") -> str:
    bd, bpx = series(con, BENCH)
    if not bd:
        raise SystemExit("no SPY prices; run `signalsd prices` first")
    cache, rows = {}, []
    q = (
        "SELECT f.accession, f.ticker, f.items, f.accepted_at, s.materiality, s.direction, s.event_type "
        "FROM filings f JOIN scores s ON s.accession=f.accession AND s.model=?"
    )
    for r in con.execute(q, (model,)):
        if r["ticker"] not in cache:
            cache[r["ticker"]] = series(con, r["ticker"])
        d, px = cache[r["ticker"]]
        day = event_day(r["accepted_at"])
        a, b = window_ret(d, px, day), window_ret(bd, bpx, day)
        if a is None or b is None or not same_days(d, bd, day):
            continue
        rows.append({**dict(r), "day": day, "ar": a - b, "path": car_path(d, px, bd, bpx, day)})
    if not rows:
        raise SystemExit("no events with prices yet")

    by_m = defaultdict(list)
    for r in rows:
        by_m[r["materiality"]].append(abs(r["ar"]))
    rho = spearman([r["materiality"] for r in rows], [abs(r["ar"]) for r in rows])

    # Does the model add anything beyond the SEC item code? Same test inside earnings releases (Item 2.02) only.
    earn = [r for r in rows if "2.02" in (r["items"] or "")]
    rho_earn = (
        spearman([r["materiality"] for r in earn], [abs(r["ar"]) for r in earn]) if len(earn) > 30 else float("nan")
    )

    # Signed: among high-materiality calls, does the predicted direction match the move?
    hi = [r for r in rows if r["materiality"] >= 4 and r["direction"] in ("positive", "negative")]
    hit = sum((r["ar"] > 0) == (r["direction"] == "positive") for r in hi) / len(hi) if hi else float("nan")
    by_dir = defaultdict(list)
    for r in hi:
        by_dir[r["direction"]].append(r["ar"])

    out.mkdir(parents=True, exist_ok=True)
    charts = _charts(rows, by_m, out)
    lines = [
        "# Results",
        "",
        f"Model: `{model}` · events with prices: **{len(rows):,}** · "
        f"{min(r['day'] for r in rows)} to {max(r['day'] for r in rows)}",
        "",
        "## 1. Materiality vs size of the move",
        "",
        "Mean |abnormal return| over [-1, +1] trading days, vs SPY.",
        "",
        "| Materiality | Events | Mean \\|AR\\| | ±95% CI |",
        "|---|---|---|---|",
    ]
    for m in sorted(by_m):
        xs = by_m[m]
        lines.append(f"| {m} | {len(xs):,} | {st.mean(xs):.2%} | {ci95(xs):.2%} |")
    lines += [
        "",
        f"Spearman ρ(materiality, |AR|) = **{rho:.3f}** (all events); "
        f"**{rho_earn:.3f}** within Item 2.02 earnings releases only (n={len(earn):,}).",
        "",
    ]
    if cutoff:  # look-ahead check: the model may have seen news about filings before its training cutoff
        lines += [
            "### Before vs after the model's training cutoff",
            "",
            f"Cutoff: {cutoff}.",
            "",
            "| Period | Events | ρ(materiality, \\|AR\\|) | Direction hit rate (m≥4) |",
            "|---|---|---|---|",
        ]
        for label, part in (
            ("before", [r for r in rows if r["day"] < cutoff]),
            ("after (out-of-sample)", [r for r in rows if r["day"] >= cutoff]),
        ):
            if len(part) < 30:
                lines.append(f"| {label} | {len(part):,} | n/a | n/a |")
                continue
            r_ = spearman([r["materiality"] for r in part], [abs(r["ar"]) for r in part])
            h_ = [r for r in part if r["materiality"] >= 4 and r["direction"] in ("positive", "negative")]
            hr = sum((r["ar"] > 0) == (r["direction"] == "positive") for r in h_) / len(h_) if h_ else float("nan")
            lines.append(f"| {label} | {len(part):,} | {r_:.3f} | {hr:.1%} (n={len(h_):,}) |")
        lines.append("")
    lines += [
        "## 2. Direction calls on high-materiality filings (4–5)",
        "",
        f"Hit rate (sign of AR matches predicted direction): **{hit:.1%}** on {len(hi):,} events.",
        "",
        "| Predicted | Events | Mean AR | ±95% CI |",
        "|---|---|---|---|",
    ]
    for k in ("positive", "negative"):
        xs = by_dir.get(k, [])
        if xs:
            lines.append(f"| {k} | {len(xs):,} | {st.mean(xs):+.2%} | {ci95(xs):.2%} |")
    # Tradability: after the [-1,+1] reaction, does the move keep going? CAR(+10) - CAR(+1).
    lines += [
        "",
        "## 3. Post-event drift (is there anything left to trade?)",
        "",
        "Abnormal return from the close of day +1 to day +10 for materiality 4–5 calls.",
        "",
        "| Predicted | Events | Drift +2..+10 | t-stat |",
        "|---|---|---|---|",
    ]
    for k in ("positive", "negative"):
        xs = [r["path"][11] - r["path"][2] for r in hi if r["direction"] == k and r["path"]]
        if len(xs) > 2:
            t = st.mean(xs) / (st.stdev(xs) / math.sqrt(len(xs)))
            lines.append(f"| {k} | {len(xs):,} | {st.mean(xs):+.2%} | {t:+.2f} |")
    lines += [""] + [f"![{c}]({c})" for c in charts]
    report = "\n".join(lines) + "\n"
    (out / "RESULTS.md").write_text(report)
    return report


def _charts(rows, by_m, out: Path) -> list[str]:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return []
    ms = sorted(by_m)
    fig, ax = plt.subplots(figsize=(6, 3.6))
    ax.bar(
        [str(m) for m in ms],
        [st.mean(by_m[m]) * 100 for m in ms],
        yerr=[ci95(by_m[m]) * 100 for m in ms],
        color="#3b6fb6",
        capsize=4,
    )
    ax.set_xlabel("LLM materiality score")
    ax.set_ylabel("mean |abnormal return| %, [-1,+1]")
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(out / "materiality.png", dpi=160)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(6, 3.6))
    for k, color in (("positive", "#2e8b57"), ("negative", "#c0392b")):
        paths = [r["path"] for r in rows if r["materiality"] >= 4 and r["direction"] == k and r["path"]]
        if paths:
            avg = [st.mean(p[i] for p in paths) * 100 for i in range(len(paths[0]))]
            ax.plot(range(-1, len(avg) - 1), avg, color=color, label=f"{k} (n={len(paths)})")
    ax.axhline(0, color="#888", lw=0.8)
    ax.axvline(0, color="#888", lw=0.8, ls=":")
    ax.set_xlabel("trading days from event")
    ax.set_ylabel("cumulative abnormal return %")
    ax.legend(frameon=False)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(out / "car.png", dpi=160)
    plt.close(fig)
    return ["materiality.png", "car.png"]
