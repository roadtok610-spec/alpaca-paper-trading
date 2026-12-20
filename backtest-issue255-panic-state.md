# Issue #255 — momentum panic-state diagnostic

Pre-registered definition (fixed before results; see script docstring): panic = SPY trailing 126d return < 0 AND 21d realised vol >= 75th percentile of its expanding history, bars strictly before entry. Secondary: 252d trailing return. Stock trades only, gross realised P&L. Materiality bar: V-A panic n >= 30 and mean P&L/trade at least $5.00 worse than non-panic.

## V-A — primary (126d trailing)

| state | n | share | total P&L | mean/trade | win rate | worst exit |
|---|---|---|---|---|---|---|
| panic | 81 | 8.7% | $+22.22 | $+0.27 | 54.3% | $-32.21 |
| non-panic | 764 | 81.8% | $+1,051.54 | $+1.38 | 55.2% | $-65.97 |
| unclassified (insufficient SPY history) | 89 | 9.5% | $+202.07 | $+2.27 | 50.6% | $-36.55 |

## V-A — secondary (252d trailing)

| state | n | share | total P&L | mean/trade | win rate | worst exit |
|---|---|---|---|---|---|---|
| panic | 5 | 0.5% | $-90.76 | $-18.15 | 0.0% | $-26.73 |
| non-panic | 703 | 75.3% | $+1,330.96 | $+1.89 | 56.8% | $-60.86 |
| unclassified (insufficient SPY history) | 226 | 24.2% | $+35.63 | $+0.16 | 49.6% | $-65.97 |

## D1 — primary (126d trailing)

| state | n | share | total P&L | mean/trade | win rate | worst exit |
|---|---|---|---|---|---|---|
| panic | 80 | 8.1% | $+43.14 | $+0.54 | 55.0% | $-30.72 |
| non-panic | 801 | 81.1% | $+530.79 | $+0.66 | 49.3% | $-66.41 |
| unclassified (insufficient SPY history) | 107 | 10.8% | $+41.05 | $+0.38 | 42.1% | $-36.55 |

## D1 — secondary (252d trailing)

| state | n | share | total P&L | mean/trade | win rate | worst exit |
|---|---|---|---|---|---|---|
| panic | 5 | 0.5% | $-86.30 | $-17.26 | 0.0% | $-26.73 |
| non-panic | 735 | 74.4% | $+716.87 | $+0.98 | 51.2% | $-66.41 |
| unclassified (insufficient SPY history) | 248 | 25.1% | $-15.59 | $-0.06 | 43.5% | $-65.97 |

## Verdict

NOT material by the pre-registered bar (V-A panic n=81, mean gap $-1.10/trade). No walk-forward variant; the panic-state conditioning idea closes with this evidence unless new data changes the split. No live-rule change.

Caveat: the secondary 252d definition tags only n=5 V-A panic entries, all losers (mean $-18.15/trade). That is the direction Daniel & Moskowitz predict, but n=5 in a window where SPY's trailing year was almost never negative cannot carry a rule; it is recorded here so a future longer-window rerun can test it with counts, not adopted on this evidence.
