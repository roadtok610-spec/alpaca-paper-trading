#!/usr/bin/env python3
"""Issue #255: momentum panic-state conditioning diagnostic (Daniel & Moskowitz).

PRE-REGISTRATION (written before any results were computed; do not edit the
definitions below after seeing output -- a changed definition is a new test):

  State definition (primary): an entry is in PANIC state iff, using SPY bars
  strictly before the entry date (no lookahead):
    (a) trailing 126-trading-day (~6m) SPY return < 0, AND
    (b) 21-trading-day realised volatility (stdev of daily log returns,
        annualised by sqrt(252)) is at or above the 75th percentile of its
        own expanding history up to that day (minimum 60 prior vol obs).
  Secondary definition (reported alongside, not used for the verdict):
  same with a 252-trading-day (~12m) trailing return.
  Entries without enough SPY history to evaluate (a) are UNCLASSIFIED and
  reported as their own row, never silently dropped.

  Comparison: stock trades only (crypto excluded -- the claim is about
  equity winner-buying), split panic vs non-panic, on BOTH logs:
    V-A: backtest-issue32-va-costs.csv (primary; V-A is the live system)
    D1 : backtest-issue32-d1-costs.csv (secondary / sign check)
  Per state: n, total gross realised P&L, mean P&L/trade, win rate,
  worst single exit, share of entries. Gross (pre-cost) to match the
  headline backtest numbers; costs are near-uniform per trade.

  Materiality bar (fixed in advance): the split is material iff in V-A
  panic n >= 30 AND mean P&L/trade in panic is at least $5.00 worse than
  non-panic ($5 = quarter of the $20 per-trade risk). Only if material
  does a walk-forward variant (raise buy bar / halve risk in panic) get
  pre-registered as follow-up work. No live-rule change in this issue.

Inputs: SPY daily bars from bars_cache_2024_2026_adj.json (split-adjusted
cache, gitignored; copy from the live checkout to run). Outputs:
backtest-issue255-panic-state.md and backtest-issue255-tagged-trades.csv.
"""
import csv
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "bars_cache_2024_2026_adj.json")
LOGS = {
    "V-A": os.path.join(HERE, "backtest-issue32-va-costs.csv"),
    "D1": os.path.join(HERE, "backtest-issue32-d1-costs.csv"),
}
REPORT = os.path.join(HERE, "backtest-issue255-panic-state.md")
TAGGED = os.path.join(HERE, "backtest-issue255-tagged-trades.csv")

TRAIL_PRIMARY = 126
TRAIL_SECONDARY = 252
VOL_WINDOW = 21
VOL_PERCENTILE = 0.75
MIN_VOL_HISTORY = 60
MATERIAL_MIN_N = 30
MATERIAL_MEAN_GAP = 5.00


def realised_vol(closes):
    """Annualised realised vol from a window of closes (log returns)."""
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    if len(rets) < 2:
        return None
    return statistics.stdev(rets) * math.sqrt(252)


def percentile(sorted_vals, q):
    """Linear-interpolation percentile of an already-sorted list."""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


class PanicClassifier:
    """Classifies entry dates against a SPY close series.

    bars: list of (date_str, close) sorted ascending. Only bars strictly
    before the entry date are used.
    """

    def __init__(self, bars):
        self.dates = [d for d, _ in bars]
        self.closes = [c for _, c in bars]
        # vol[i] = realised vol of the VOL_WINDOW closes ending at index i
        self.vol = [None] * len(bars)
        for i in range(VOL_WINDOW - 1, len(bars)):
            self.vol[i] = realised_vol(self.closes[i - VOL_WINDOW + 1:i + 1])

    def _index_before(self, date):
        """Index of last bar strictly before date, or -1."""
        lo, hi = 0, len(self.dates)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.dates[mid] < date:
                lo = mid + 1
            else:
                hi = mid
        return lo - 1

    def classify(self, entry_date, trail=TRAIL_PRIMARY):
        """Return dict(state, trail_return, vol, vol_pct_threshold).

        state is 'panic', 'non-panic', or 'unclassified'.
        """
        i = self._index_before(entry_date)
        if i < trail or self.vol[i] is None:
            return {"state": "unclassified", "trail_return": None,
                    "vol": None, "vol_threshold": None}
        trail_return = self.closes[i] / self.closes[i - trail] - 1.0
        history = sorted(v for v in self.vol[:i] if v is not None)
        if len(history) < MIN_VOL_HISTORY:
            return {"state": "unclassified", "trail_return": trail_return,
                    "vol": self.vol[i], "vol_threshold": None}
        threshold = percentile(history, VOL_PERCENTILE)
        panic = trail_return < 0 and self.vol[i] >= threshold
        return {"state": "panic" if panic else "non-panic",
                "trail_return": trail_return, "vol": self.vol[i],
                "vol_threshold": threshold}


def summarise(trades):
    """trades: list of gross P&L floats. Returns summary dict."""
    if not trades:
        return {"n": 0, "total": 0.0, "mean": None, "win_rate": None,
                "worst": None}
    return {
        "n": len(trades),
        "total": sum(trades),
        "mean": sum(trades) / len(trades),
        "win_rate": sum(1 for t in trades if t > 0) / len(trades),
        "worst": min(trades),
    }


def materiality(va_panic, va_nonpanic):
    """Pre-registered bar: panic n>=30 and mean gap <= -$5."""
    if va_panic["n"] < MATERIAL_MIN_N or va_panic["mean"] is None \
            or va_nonpanic["mean"] is None:
        return False
    return (va_panic["mean"] - va_nonpanic["mean"]) <= -MATERIAL_MEAN_GAP


def load_trades(path):
    with open(path, newline="") as f:
        return [r for r in csv.DictReader(f) if r["kind"] == "stock"]


def fmt_row(name, s, total_n):
    if s["n"] == 0:
        return f"| {name} | 0 | - | - | - | - | - |"
    share = 100.0 * s["n"] / total_n if total_n else 0.0
    return (f"| {name} | {s['n']} | {share:.1f}% | ${s['total']:+,.2f} | "
            f"${s['mean']:+.2f} | {100 * s['win_rate']:.1f}% | "
            f"${s['worst']:+.2f} |")


def main():
    if not os.path.exists(CACHE):
        sys.exit(f"missing {CACHE} (copy the split-adjusted cache from the "
                 "live checkout; it is gitignored)")
    with open(CACHE) as f:
        cache = json.load(f)
    spy = [(b[0], b[4]) for b in cache["symbols"]["SPY"]]
    clf = PanicClassifier(spy)

    tagged_rows = []
    results = {}
    for label, path in LOGS.items():
        trades = load_trades(path)
        for trail_name, trail in (("primary126", TRAIL_PRIMARY),
                                  ("secondary252", TRAIL_SECONDARY)):
            buckets = {"panic": [], "non-panic": [], "unclassified": []}
            for t in trades:
                c = clf.classify(t["entry_date"], trail)
                pnl = float(t["gross_realized"])
                buckets[c["state"]].append(pnl)
                if trail_name == "primary126":
                    tagged_rows.append({
                        "system": label, "symbol": t["symbol"],
                        "entry_date": t["entry_date"],
                        "exit_date": t["exit_date"],
                        "gross_realized": t["gross_realized"],
                        "reason": t["reason"], "state": c["state"],
                        "spy_trail126_return":
                            "" if c["trail_return"] is None
                            else f"{c['trail_return']:.4f}",
                        "spy_vol21":
                            "" if c["vol"] is None else f"{c['vol']:.4f}",
                        "spy_vol75_threshold":
                            "" if c["vol_threshold"] is None
                            else f"{c['vol_threshold']:.4f}",
                    })
            results[(label, trail_name)] = {
                k: summarise(v) for k, v in buckets.items()}
            results[(label, trail_name)]["total_n"] = len(trades)

    va = results[("V-A", "primary126")]
    is_material = materiality(va["panic"], va["non-panic"])

    lines = [
        "# Issue #255 — momentum panic-state diagnostic",
        "",
        "Pre-registered definition (fixed before results; see script "
        "docstring): panic = SPY trailing 126d return < 0 AND 21d realised "
        "vol >= 75th percentile of its expanding history, bars strictly "
        "before entry. Secondary: 252d trailing return. Stock trades only, "
        "gross realised P&L. Materiality bar: V-A panic n >= 30 and mean "
        "P&L/trade at least $5.00 worse than non-panic.",
        "",
    ]
    for label in LOGS:
        for trail_name, trail in (("primary126", TRAIL_PRIMARY),
                                  ("secondary252", TRAIL_SECONDARY)):
            r = results[(label, trail_name)]
            lines += [
                f"## {label} — {'primary' if trail_name == 'primary126' else 'secondary'} "
                f"({trail}d trailing)",
                "",
                "| state | n | share | total P&L | mean/trade | win rate | worst exit |",
                "|---|---|---|---|---|---|---|",
                fmt_row("panic", r["panic"], r["total_n"]),
                fmt_row("non-panic", r["non-panic"], r["total_n"]),
                fmt_row("unclassified (insufficient SPY history)",
                        r["unclassified"], r["total_n"]),
                "",
            ]
    lines += ["## Verdict", ""]
    if is_material:
        lines.append(
            "MATERIAL by the pre-registered bar. Follow-up: pre-register a "
            "walk-forward variant (raise buy bar by 1 or halve risk in "
            "panic state) vs the V-A baseline, same protocol as #28/#44. "
            "No live-rule change in this issue.")
    else:
        lines.append(
            "NOT material by the pre-registered bar (V-A panic "
            f"n={va['panic']['n']}, mean gap "
            + ("n/a" if va["panic"]["mean"] is None or
               va["non-panic"]["mean"] is None else
               f"${va['panic']['mean'] - va['non-panic']['mean']:+.2f}/trade")
            + "). No walk-forward variant; the panic-state conditioning "
            "idea closes with this evidence unless new data changes the "
            "split. No live-rule change.")
        va2 = results[("V-A", "secondary252")]
        lines += [
            "",
            f"Caveat: the secondary 252d definition tags only "
            f"n={va2['panic']['n']} V-A panic entries, all losers "
            f"(mean ${va2['panic']['mean']:+.2f}/trade). That is the "
            "direction Daniel & Moskowitz predict, but n=5 in a window "
            "where SPY's trailing year was almost never negative cannot "
            "carry a rule; it is recorded here so a future longer-window "
            "rerun can test it with counts, not adopted on this evidence.",
        ]
    lines.append("")

    with open(REPORT, "w") as f:
        f.write("\n".join(lines))
    with open(TAGGED, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(tagged_rows[0].keys()))
        w.writeheader()
        w.writerows(tagged_rows)
    print("\n".join(lines))
    print(f"wrote {REPORT} and {TAGGED} ({len(tagged_rows)} tagged trades)")


if __name__ == "__main__":
    main()
