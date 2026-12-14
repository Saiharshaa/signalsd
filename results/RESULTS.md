# Results

Model: `claude-haiku-5-5` · events with prices: **25,135** · 2023-01-03 to 2026-12-11

## 1. Materiality vs size of the move

Mean |abnormal return| over [-1, +1] trading days, vs SPY.

| Materiality | Events | Mean \|AR\| | ±95% CI |
|---|---|---|---|
| 1 | 7,512 | 1.78% | 0.04% |
| 2 | 7,192 | 2.33% | 0.06% |
| 3 | 5,391 | 3.84% | 0.11% |
| 4 | 4,471 | 5.27% | 0.15% |
| 5 | 569 | 7.93% | 0.69% |

Spearman ρ(materiality, |AR|) = **0.360** (all events); **0.187** within Item 2.02 earnings releases only (n=8,276).

### Before vs after the model's training cutoff

Cutoff: 2026-01-01.

| Period | Events | ρ(materiality, \|AR\|) | Direction hit rate (m≥4) |
|---|---|---|---|
| before | 18,927 | 0.373 | 60.9% (n=2,145) |
| after (out-of-sample) | 6,208 | 0.314 | 57.4% (n=779) |

## 2. Direction calls on high-materiality filings (4–5)

Hit rate (sign of AR matches predicted direction): **60.0%** on 2,924 events.

| Predicted | Events | Mean AR | ±95% CI |
|---|---|---|---|
| positive | 2,180 | +1.97% | 0.36% |
| negative | 744 | -2.44% | 0.51% |

## 3. Post-event drift (is there anything left to trade?)

Abnormal return from the close of day +1 to day +10 for materiality 4–5 calls.

| Predicted | Events | Drift +2..+10 | t-stat |
|---|---|---|---|
| positive | 2,171 | +0.36% | +2.50 |
| negative | 739 | -0.01% | -0.03 |

![materiality.png](materiality.png)
![car.png](car.png)
