# signalsd

A small Linux service that reads every SEC **Form 8-K** filed by S&P 500 companies, has Claude score each one for
event type, materiality and likely direction, and pushes high-materiality events to Telegram within minutes.

It also answers the question that matters: **do the scores carry information?** An event study joins each score with
the stock's move vs SPY around the filing. The answer goes in [RESULTS](#results), whatever it turns out to be.

```
EDGAR "latest 8-K" feed ──► fetch filing + EX-99 press release ──► Claude (structured output) ──► SQLite
        (every 5 min, systemd timer)                                       │
                                                                           ├──► Telegram alert if materiality ≥ 4
daily prices (Yahoo) ──────────────────────────────────────────────────────┴──► event study → results/
```

## Why 8-Ks

An 8-K is filed within four business days of a material corporate event: earnings, M&A, CEO departures, guidance
changes, restatements, big contracts, settlements. The SEC *item codes* (2.02 = earnings, 5.02 = officer change, …)
say what kind of event it is, but not whether it matters. A routine director appointment and a CEO fired for cause
are both Item 5.02. That gap is what the model is asked to close.

## What it scores

| field | values |
|---|---|
| `event_type` | earnings, guidance_change, m_and_a, executive_change, financing_debt, restructuring_layoffs, legal_regulatory, accounting_restatement, capital_return, material_contract, shareholder_vote, other |
| `materiality` | 1 (routine) … 5 (likely >5% move) |
| `direction` | positive / negative / neutral / mixed |
| `confidence`, `summary` | 0–1, ≤25 words |

The model is Claude Haiku 5.5 with JSON-schema-constrained output, thinking off and effort low. The live path makes
one call per filing; the history is scored through the Message Batches API at half price. The whole 2023–2026 S&P 500
history costs a few dollars.

## Running it on Linux (systemd)

```bash
sudo ./deploy/install.sh          # creates the signalsd user, /opt/signalsd venv, /etc/signalsd/env template, timers
sudoedit /etc/signalsd/env        # ANTHROPIC_API_KEY, SEC_USER_AGENT="Name email", TELEGRAM_* (optional)
systemctl list-timers 'signalsd-*'
journalctl -u signalsd-poll -f
```

| unit | schedule (America/New_York) | does |
|---|---|---|
| `signalsd-poll.timer` | every 5 min, 06:00–20:00, Mon–Fri | new 8-Ks → score → alert |
| `signalsd-collect.timer` | every 30 min | collect finished Claude batches |
| `signalsd-prices.timer` | 21:00 Mon–Fri | refresh daily closes |
| `signalsd-health.timer` | :15/:45 during the day | alert if the poller has gone quiet |
| `signalsd-alert@.service` | `OnFailure=` of every job | Telegram message naming the failed unit |

**Hardening.** Each job runs as an unprivileged system user and can write only `/var/lib/signalsd`. It has no
capabilities, a `@system-service` syscall filter, private `/tmp` and devices, read-only system, no home access,
IPv4/IPv6/Unix sockets only, and `MemoryDenyWriteExecute`. `systemd-analyze security signalsd-poll` scores
**3.1 (OK)**, down from 9.0 for a default unit. Every command is idempotent, so a timer firing twice or a crashed run
is harmless.

**Docker** (for anywhere that isn't systemd):

```bash
docker build -t signalsd .
docker run --rm --env-file .env -v signalsd:/data signalsd poll
```

## Running it by hand

```bash
uv venv && uv pip install -e ".[study,dev]"
echo 'SEC_USER_AGENT=Your Name you@example.com' > .env          # SEC fair-access policy requires a contact
export ANTHROPIC_API_KEY=...

signalsd backfill --since 2023-01-01     # every S&P 500 8-K + exhibits (≈25k filings, ~1h at SEC's rate limit)
signalsd score --batch                   # submit to the Batches API
signalsd collect                         # when the batch has ended
signalsd prices                          # daily closes + SPY
signalsd study                           # results/RESULTS.md + charts
```

## Method

* **Event day.** The filing day if EDGAR accepted the filing before 16:00 New York time, otherwise the next trading day.
* **Abnormal return.** Stock return minus SPY return over [-1, +1] trading days around the event day.
* **Tests.**
  1. Does mean |AR| rise with the materiality score? Reported per score with 95% CIs, plus Spearman ρ.
  2. The same test **inside Item 2.02 earnings releases only**. This checks whether the model adds anything beyond
     the item code.
  3. On materiality 4–5 calls, does the predicted direction match the sign of the move?
* **Look-ahead caveat.** An LLM may have seen news about older filings during training. The prompt forbids using
  hindsight, but that cannot be enforced. Results should be read separately for filings before and after the model's
  training cutoff; only the latter are a clean out-of-sample test.

## Results

**25,135 S&P 500 8-Ks (Jan 2023 to Dec 2026)**, scored by Claude Haiku 5.5 for **US$4.73** in total. Full tables are
in [results/RESULTS.md](results/RESULTS.md).

![materiality vs move](results/materiality.png)

| Materiality | Events | Mean \|abnormal return\|, [-1, +1] |
|---|---|---|
| 1 | 7,512 | 1.78% |
| 2 | 7,192 | 2.33% |
| 3 | 5,391 | 3.84% |
| 4 | 4,471 | 5.27% |
| 5 | 569 | **7.93%** |

**1. The model reads 8-Ks the way the market does.** The move rises with every step of the score; filings rated 5
move the stock about 4.5× as much as filings rated 1 (Spearman ρ = 0.36). Within **earnings releases only**, where
the SEC item code is identical, ρ is still **0.19**. So the score separates a big surprise from a routine quarter,
which the item code alone cannot do.

**2. Direction calls are right 60% of the time** on materiality 4–5 filings (n = 2,924). "Positive" calls average
+1.97% abnormal return and "negative" calls −2.44%.

**3. It holds out of sample, though weaker.** The model may have seen news about older filings in training. On
filings from 2026 onward (n = 6,208), ρ = 0.31 and the direction hit rate is 57.4% (n = 779), still clearly above
chance. Anthropic doesn't publish an exact training cutoff for this model, so 2026-01-01 is a conservative split,
not an exact one.

**4. Little is left to trade after the reaction.** Most of the move happens on the event day itself, which a
[-1, +1] window measures but nobody can trade without being faster than the market.

![post-event drift](results/car.png)

From day +2 to +10, "positive" high-materiality filings drift a further **+0.36% (t = 2.5)**; negative ones drift
nothing (t ≈ 0). Before costs and with no multiple-testing correction, that is a hint, not a strategy.

**In short:** as a real-time *triage* signal (which of today's ~30 S&P 500 8-Ks deserve attention right now), the
scores work, and cost about US$0.0002 each. As a slow alpha signal, there's little left once the filing is public.

**Limitations:**
* Abnormal returns are vs SPY, not a factor model.
* Overlapping events in the same stock aren't de-duplicated.
* Prices are daily closes, so intraday reaction speed isn't measured.
* S&P 500 membership is as of today, which adds survivorship bias.
* The 1–5 scale comes from one prompt, and prompt sensitivity is untested.

## Layout

```
signalsd/edgar.py    EDGAR client: rate limit (8 req/s), submissions + overflow pages, EX-99 exhibit detection
signalsd/score.py    prompt, JSON schema, live + batch scoring, cost accounting
signalsd/study.py    event-day logic, abnormal returns, Spearman, charts
signalsd/cli.py      backfill | poll | score | collect | prices | study | stats | health
deploy/              install.sh + systemd service/timer units
```
