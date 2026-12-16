#!/usr/bin/env python3
"""Issue #20: Deflate D1's Sharpe before trusting +30.65% —
Deflated Sharpe Ratio and Probability of Backtest Overfitting.

Problem: D1 (+30.65%, realized +$613.91, Jan 2024-Dec 2026) was
selected as the best of many variants tried on the same window, and
the trial count was never logged. The expected best Sharpe under zero
true edge rises with the number of trials tried, so +30.65% is a
selected maximum on one 3-year sample.

Sources: Bailey & Lopez de Prado, "The Deflated Sharpe Ratio:
Correcting for Selection Bias, Backtest Overfitting and
Non-Normality", Journal of Portfolio Management (2014); Bailey,
Borwein, Lopez de Prado & Zhu (2014) on the expected maximum Sharpe;
Bailey et al. (2016), "The Probability of Backtest Overfitting" via
combinatorially symmetric cross-validation (CSCV).

PRE-REGISTERED DESIGN (written before running anything):
  Trial ledger: reconstructed from the repo's own backtest reports.
  PRIMARY N = 14 distinct strategy variants evaluated on the full
  window Jan 1 2024 - Dec 4 2026 (listed in TRIALS below, each with
  its report). SENSITIVITY N = 25, adding the 11 adjacent-window
  variants that fed the selection history (Sep-Dec 2026 basket v1/v2,
  Jun-Dec 2026 news Run B x2, quick-profit V1/V2/V3/S1/S2/S3,
  combined V2 gated). The adjacent variants ran on different windows,
  so they enter the DSR sensitivity only, never the PBO.
  Not counted, with reasons: the shell+TP5 first run on unadjusted
  bars (same variant as trial 4, data bug, counted once); the TP5
  counterfactual (a decomposition of V1, not a candidate); the
  realized rescore (a re-presentation of the baseline); the verdict
  harness, cache-freshness check, crypto entry-date guard and
  completed-bars fix (code fixes / tooling, not strategy trials).

  DSR: from D1's daily equity-curve returns (D1 re-run in-process;
  the run must reproduce the Dec 5 trade log byte-identically first).
  Sharpe is annualized mean / sample-std x sqrt(252), risk-free 0 —
  the same function issue #19 used, so D1's Sharpe here matches #19's
  0.50. Skewness and kurtosis are the daily returns' moment ratios
  (kurtosis is the raw fourth moment; Normal = 3). With SR_d the daily
  Sharpe, Var[SR_d] = (1/T)[1 - skew*SR_d + (kurt-1)/4 * SR_d^2],
  T = number of daily returns; sigma_SR(annualized) =
  sqrt(Var) * sqrt(252). Expected maximum Sharpe under the null,
  E[max SR] = sigma_SR * ((1-gamma)*Phi^-1(1-1/N) +
  gamma*Phi^-1(1-1/(N*e))), gamma = 0.5772156649. DSR =
  Phi[(SR - E[max SR]) / sigma_SR]. Validated against the paper's
  worked example (SR 2.5, T 1250, skew -3, kurt 10, N 1000 -> DSR
  ~0.90); see tests/test_issue20_dsr_pbo.py.
  Thresholds (Bailey & Lopez de Prado 2014; Dec 4 report section 4a):
  DSR > 0.95 strong evidence of genuine alpha; DSR < 0.50 no evidence
  beyond chance given the search effort.

  PBO: CSCV over the re-run full-window trials. The 735 trading days
  are split into S = 16 contiguous blocks; for each of the C(16,8) =
  12,870 half/half splits, the in-sample-optimal strategy (best
  in-sample Sharpe) is found and its out-of-sample Sharpe is ranked
  among all strategies' out-of-sample Sharpes (rank = fraction of
  strategies with a lower out-of-sample Sharpe; 0 = worst, 1 = best).
  PBO = fraction of splits where the in-sample winner's out-of-sample
  rank is below 0.5. Thresholds (Bailey et al. 2016; Dec 4 report
  section 4a): ~0 robust, < 0.2 reasonably robust, ~0.5 coin flip,
  > 0.5 anti-fit. Sharpes are computed from the daily equity-curve
  returns, annualized the same way throughout. The news-gated variant
  is re-run with a cache-only gate (no network, no cache writes); if
  it does not reproduce the published Run A numbers it is dropped from
  the PBO set and the report says so — the DSR trial count is
  unaffected, since N counts trials tried, not trials re-run.

  VERDICT (fixed before running): D1's edge survives deflation iff
  DSR(N=14) > 0.95 AND PBO < 0.20. DSR in [0.50, 0.95] or PBO in
  [0.20, 0.50] means the edge is unproven / inconclusive and the live
  paper account stays the forward test. DSR < 0.50 or PBO > 0.50 means
  no evidence beyond chance / anti-fit. No live-rule change follows
  from this issue either way.

Pure simulation: places NO orders. Bars from the live checkout's
split-adjusted cache (read-only); the news gate reads the live
checkout's news cache (read-only). No network calls: the news gate is
patched to cache-only, and no other part of this script fetches.
"""
import csv
import itertools
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_walkforward_combined as bw  # noqa: E402
import backtest_walkforward_news as bwn  # noqa: E402
import backtest_risk_shell as brs  # noqa: E402
import backtest_risk_shell_plus5 as brs5  # noqa: E402
from backtest_issue19_voltarget import (  # noqa: E402
    build_spy_vol_scale, build_strategy_vol_scale, sharpe as sharpe19)

HERE = os.path.dirname(os.path.abspath(__file__))
LIVE_DIR = os.environ.get('ALPACA_LIVE_DIR',
                          '/home/hatch/workspace/alpaca')
ADJ_CACHE_PATH = os.path.join(LIVE_DIR,
                              'bars_cache_2024_2026_adj.json')
NEWS_CACHE_PATH = os.path.join(LIVE_DIR, 'news_cache_2024_2026.json')
D1_LOG = os.path.join(
    HERE, 'backtest-walkforward-2026-12-05-combined-d1-trades.csv')
REPORT = os.path.join(
    HERE, 'backtest-walkforward-2026-12-06-issue20-dsr-pbo.md')
RETURNS_CSV = os.path.join(
    HERE, 'backtest-walkforward-2026-12-06-issue20-daily-returns.csv')

TRADING_DAYS_YEAR = 252
EULER_GAMMA = 0.5772156649
N_BLOCKS = 16

# (label, report that records the variant, window)
TRIALS = [
    ('Baseline score-only',
     'backtest-walkforward-2024-2026.md', 'Jan 2024-Dec 2026'),
    ('News-gated Run A',
     'backtest-walkforward-2024-2026-news.md', 'Jan 2024-Dec 2026'),
    ('Shell-only',
     'backtest-risk-shell-2024-2026.md', 'Jan 2024-Dec 2026'),
    ('Shell + TP5, $500 cap',
     'backtest-risk-shell-plus5-2024-2026.md', 'Jan 2024-Dec 2026'),
    ('V1 shell + TP5, shrink $300',
     'backtest-walkforward-2026-12-05-combined.md', 'Jan 2024-Dec 2026'),
    ('D1 shell + TP5, skip over $300',
     'backtest-walkforward-2026-12-05-combined.md', 'Jan 2024-Dec 2026'),
    ('D2 shell + TP5, shrink, max 6',
     'backtest-walkforward-2026-12-05-combined.md', 'Jan 2024-Dec 2026'),
    ('V-A no-Chandelier',
     'backtest-issue8-chandelier-gap.md', 'Jan 2024-Dec 2026'),
    ('V-B stop 3xATR',
     'backtest-issue8-chandelier-gap.md', 'Jan 2024-Dec 2026'),
    ('T1 trim-half at +5%',
     'backtest-walkforward-2026-12-06-issue17-trim-vs-tp10.md',
     'Jan 2024-Dec 2026'),
    ('T2 +10% full exit',
     'backtest-walkforward-2026-12-06-issue17-trim-vs-tp10.md',
     'Jan 2024-Dec 2026'),
    ('D1 + ATR-extension veto',
     'backtest-atr-extension-veto-2026-12-06.md', 'Jan 2024-Dec 2026'),
    ('Vol-target V1 (strategy vol 126d/12%)',
     'backtest-walkforward-2026-12-06-issue19-voltarget.md',
     'Jan 2024-Dec 2026'),
    ('Vol-target V2 (SPY vol 21d/20%)',
     'backtest-walkforward-2026-12-06-issue19-voltarget.md',
     'Jan 2024-Dec 2026'),
]
ADJACENT = [
    ('Sep-Dec 2026 basket v1', 'backtest-2026-12-02.md',
     'Sep-Dec 2026'),
    ('Sep-Dec 2026 basket v2', 'backtest-2026-12-04.md',
     'Sep-Dec 2026'),
    ('News Run B score-only', 'backtest-walkforward-2024-2026-news.md',
     'Jun-Dec 2026'),
    ('News Run B gated', 'backtest-walkforward-2024-2026-news.md',
     'Jun-Dec 2026'),
    ('QP V1 gated +5% cap 6',
     'backtest-walkforward-2026-06-01-quickprofit.md', 'Jun-Dec 2026'),
    ('QP V2 gated +5% no cap',
     'backtest-walkforward-2026-06-01-quickprofit.md', 'Jun-Dec 2026'),
    ('QP V3 gated +3% cap 6',
     'backtest-walkforward-2026-06-01-quickprofit.md', 'Jun-Dec 2026'),
    ('QP S1 ungated +5% cap 6',
     'backtest-walkforward-2026-06-01-quickprofit.md', 'Jun-Dec 2026'),
    ('QP S2 ungated +5% no cap',
     'backtest-walkforward-2026-06-01-quickprofit.md', 'Jun-Dec 2026'),
    ('QP S3 ungated +3% cap 6',
     'backtest-walkforward-2026-06-01-quickprofit.md', 'Jun-Dec 2026'),
    ('Combined V2 shell + TP5 gated',
     'backtest-walkforward-2026-12-05-combined.md', 'Jun-Dec 2026'),
]

# Published numbers each re-run must reproduce (end value, buys,
# closed positions, realized P&L). Tolerances: end +-0.05, realized
# +-1.00, buys/closed exact.
EXPECTED = {
    'Baseline score-only': (2387.92, 26, 20, -145.12),
    'News-gated Run A': (1969.31, 38, 32, -278.80),
    'Shell-only': (1957.74, 395, 390, -90.56),
    'Shell + TP5, $500 cap': (2352.83, 784, 776, 326.68),
    'V1 shell + TP5, shrink $300': (1832.05, 720, 715, -167.73),
    'D1 shell + TP5, skip over $300': (2613.04, 1078, 1068, 613.91),
    'D2 shell + TP5, shrink, max 6': (1989.12, 610, 604, -33.88),
    'V-A no-Chandelier': (3298.14, 1029, 1016, 1322.04),
    'V-B stop 3xATR': (2641.58, 1049, 1037, 634.25),
    'T1 trim-half at +5%': (2910.20, 863, 850, 865.59),
    'T2 +10% full exit': (2424.38, 763, 754, 381.90),
    'D1 + ATR-extension veto': (2296.75, 1015, 1006, 310.67),
    'Vol-target V1 (strategy vol 126d/12%)': (2213.50, 1082, 1070, 203.81),
    'Vol-target V2 (SPY vol 21d/20%)': (2664.33, 1067, 1056, 668.48),
}

_ND = statistics.NormalDist()


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def norm_cdf(x):
    return _ND.cdf(x)


def norm_ppf(p):
    return _ND.inv_cdf(p)


def daily_returns(equity_curve):
    """[(date, return)] from a daily equity curve; the first date has
    no prior value and is dropped."""
    out = []
    for (d0, v0), (d1, v1) in zip(equity_curve, equity_curve[1:]):
        out.append((d1, v1 / v0 - 1))
    return out


def moments(rets):
    """(mean, sample std, skewness, kurtosis) of a return list.
    Skewness/kurtosis are moment ratios (population moments); kurtosis
    is the raw fourth moment (Normal = 3)."""
    n = len(rets)
    mean = sum(rets) / n
    m2 = sum((r - mean) ** 2 for r in rets) / n
    m3 = sum((r - mean) ** 3 for r in rets) / n
    m4 = sum((r - mean) ** 4 for r in rets) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / (n - 1))
    skew = m3 / m2 ** 1.5 if m2 > 0 else 0.0
    kurt = m4 / m2 ** 2 if m2 > 0 else 3.0
    return mean, sd, skew, kurt


def sharpe_ann(rets):
    """Annualized Sharpe from daily returns: mean / sample-std x
    sqrt(252), risk-free 0. 0.0 when fewer than two returns exist or
    the std is zero. Same definition as issue #19's sharpe()."""
    if len(rets) < 2:
        return 0.0
    mean, sd, _, _ = moments(rets)
    return mean / sd * math.sqrt(TRADING_DAYS_YEAR) if sd > 0 else 0.0


def expected_max_z(n_trials):
    """The extreme-value multiplier in E[max SR]: (1-gamma) *
    Phi^-1(1-1/N) + gamma * Phi^-1(1-1/(N*e))."""
    if n_trials < 2:
        raise ValueError('need at least 2 trials')
    return ((1 - EULER_GAMMA) * norm_ppf(1 - 1.0 / n_trials)
            + EULER_GAMMA * norm_ppf(1 - 1.0 / (n_trials * math.e)))


def deflated_sharpe(sr_ann, skew, kurt, n_obs, n_trials):
    """(DSR, expected-max Sharpe SR0, sigma_SR annualized, PSR vs 0).

    Bailey & Lopez de Prado (2014): with SR_d the daily Sharpe,
    Var[SR_d] = (1/T)[1 - skew*SR_d + (kurt-1)/4 * SR_d^2]; the
    annualized sigma is sqrt(Var) * sqrt(252); SR0 = sigma_SR *
    expected_max_z(N); DSR = Phi[(SR - SR0) / sigma_SR]."""
    sr_d = sr_ann / math.sqrt(TRADING_DAYS_YEAR)
    var_d = (1.0 / n_obs) * (1 - skew * sr_d
                             + (kurt - 1) / 4.0 * sr_d ** 2)
    if var_d <= 0:
        raise ValueError('non-positive Sharpe variance: %r' % (var_d,))
    sigma_sr = math.sqrt(var_d) * math.sqrt(TRADING_DAYS_YEAR)
    sr0 = sigma_sr * expected_max_z(n_trials)
    dsr = norm_cdf((sr_ann - sr0) / sigma_sr)
    psr0 = norm_cdf(sr_ann / sigma_sr)
    return dsr, sr0, sigma_sr, psr0


def _sharpe_from_stats(n, s, ss):
    """Annualized Sharpe from combined block stats (n, sum, sumsq) of
    daily returns. Identical to sharpe_ann on the concatenated returns."""
    if n < 2:
        return 0.0
    mean = s / n
    var = (ss - n * mean * mean) / (n - 1)
    if var <= 0:
        return 0.0
    return mean / math.sqrt(var) * math.sqrt(TRADING_DAYS_YEAR)


def pbo_cscv(series_by_label, n_blocks=N_BLOCKS):
    """Combinatorially symmetric cross-validation PBO (Bailey et al.
    2016) over strategies' daily-return series, all aligned to the
    same dates.

    series_by_label: {label: [(date, return), ...]} with identical
    date lists. Returns a dict with PBO, the mean out-of-sample rank
    of the in-sample winner, the fraction of splits with rank < 0.25,
    per-strategy in-sample-win frequencies, and per-strategy mean
    out-of-sample rank when it is the in-sample winner.
    """
    labels = list(series_by_label)
    dates = [d for d, _ in series_by_label[labels[0]]]
    n = len(dates)
    for lab in labels:
        assert [d for d, _ in series_by_label[lab]] == dates, \
            'return dates misaligned for %s' % lab
    bounds = [round(i * n / n_blocks) for i in range(n_blocks + 1)]
    # Per (strategy, block): (count, sum, sumsq) of daily returns.
    stats = {}
    for lab in labels:
        rets = [r for _, r in series_by_label[lab]]
        per_block = []
        for b in range(n_blocks):
            chunk = rets[bounds[b]:bounds[b + 1]]
            per_block.append((len(chunk), sum(chunk),
                              sum(r * r for r in chunk)))
        stats[lab] = per_block

    def combo_stats(lab, blocks):
        n_c = s_c = ss_c = 0
        for b in blocks:
            cn, cs, css = stats[lab][b]
            n_c += cn
            s_c += cs
            ss_c += css
        return n_c, s_c, ss_c

    m = len(labels)
    n_splits = 0
    below_half = 0
    below_quarter = 0
    rank_sum = 0.0
    win_freq = {lab: 0 for lab in labels}
    win_rank_sum = {lab: 0.0 for lab in labels}
    for is_blocks in itertools.combinations(range(n_blocks),
                                            n_blocks // 2):
        oos_blocks = [b for b in range(n_blocks) if b not in is_blocks]
        is_sr = {}
        oos_sr = {}
        for lab in labels:
            is_sr[lab] = _sharpe_from_stats(*combo_stats(lab, is_blocks))
            oos_sr[lab] = _sharpe_from_stats(
                *combo_stats(lab, oos_blocks))
        winner = max(labels, key=lambda lab: is_sr[lab])
        win_freq[winner] += 1
        n_below = sum(1 for lab in labels
                      if lab != winner and oos_sr[lab] < oos_sr[winner])
        rank = n_below / (m - 1)
        rank_sum += rank
        win_rank_sum[winner] += rank
        if rank < 0.5:
            below_half += 1
        if rank < 0.25:
            below_quarter += 1
        n_splits += 1
    return {
        'n_splits': n_splits,
        'pbo': below_half / n_splits,
        'mean_winner_rank': rank_sum / n_splits,
        'frac_rank_below_quarter': below_quarter / n_splits,
        'win_freq': win_freq,
        'win_rank_mean': {
            lab: (win_rank_sum[lab] / win_freq[lab]
                  if win_freq[lab] else None)
            for lab in labels},
        'n_blocks': n_blocks,
        'block_days': n,
    }


def check_repro(label, end_val, n_buys, n_closed, realized):
    """Assert a re-run reproduces its published numbers. Raises
    AssertionError with the mismatch; the run stops."""
    exp_end, exp_buys, exp_closed, exp_real = EXPECTED[label]
    assert abs(end_val - exp_end) < 0.05, \
        '%s end $%.2f != published $%.2f' % (label, end_val, exp_end)
    assert n_buys == exp_buys, \
        '%s buys %d != published %d' % (label, n_buys, exp_buys)
    assert n_closed == exp_closed, \
        '%s closed %d != published %d' % (label, n_closed, exp_closed)
    assert abs(realized - exp_real) < 1.0, \
        '%s realized $%.2f != published $%.2f' % (label, realized, exp_real)
    log('  reproduced %-38s end $%9.2f buys %4d closed %4d realized '
        '%+9.2f' % (label, end_val, n_buys, n_closed, realized))


def summarize_generic(res):
    """(end, buys, closed, realized) from a simulate() result dict,
    for scripts without their own summarize()."""
    buys = sum(1 for e in res['events'] if e[2] == 'BUY')
    realized = sum(c['realized'] for c in res['closed'])
    return res['end_val'], buys, len(res['closed']), realized


def main():
    log('loading adjusted bars cache (read-only): %s' % ADJ_CACHE_PATH)
    with open(ADJ_CACHE_PATH) as f:
        cache = json.load(f)
    log('  feed: %s, symbols: %d, SPY bars %s..%s'
        % (cache.get('feed'), len(cache['symbols']),
           cache['symbols']['SPY'][0][0], cache['symbols']['SPY'][-1][0]))
    with open(NEWS_CACHE_PATH) as f:
        news_cache = json.load(f)
    log('  news cache: %d day-keys' % len(news_cache))

    # Cache-only news gate: no network, no cache writes. A (date,
    # symbol) the cache never queried is UNKNOWN and treated as a veto,
    # the same convention as the quick-profit runs.
    def cache_only_fetch(symbols, decision_date, cache):
        key = decision_date + '|' + ','.join(sorted(symbols))
        return cache.get(key, [])
    bwn.fetch_news_day = cache_only_fetch

    log('precomputing combined harness (scores + ATR maps) ...')
    pre = bw.precompute(cache)
    pre['feed'] = cache.get('feed', 'unknown')
    pre['spy_dates_all'] = [b[0] for b in cache['symbols']['SPY']]

    results = {}   # label -> simulate() result dict
    curves = {}    # label -> equity curve

    def run_combined(label, **kw):
        log('%s ...' % label)
        res = bw.simulate(pre, bw.SIM_START, bw.SIM_END, label=label, **kw)
        s = bw.summarize(res)
        check_repro(label, s['end_val'], s['n_buys'], s['n_closed'],
                    s['realized'])
        results[label] = res
        curves[label] = res['equity_curve']
        return res

    # --- D1 first: the regression check gates everything else. ---
    log('D1 baseline re-run (regression check) ...')
    d1 = run_combined('D1 shell + TP5, skip over $300',
                      skip_over_cap=True)
    tmp = '/tmp/issue20-d1-repro.csv'
    bw.write_tradelog(tmp, d1['events'])
    with open(tmp) as f:
        repro = f.read()
    with open(D1_LOG) as f:
        orig = f.read()
    if repro == orig:
        log('D1 REGRESSION CHECK PASSED: trade log identical to Dec 5')
    else:
        log('D1 REGRESSION CHECK FAILED: trade log differs from Dec 5 — '
            'see /tmp/issue20-d1-diff.txt')
        with open('/tmp/issue20-d1-diff.txt', 'w') as f:
            import difflib
            f.writelines(difflib.unified_diff(
                orig.splitlines(keepends=True),
                repro.splitlines(keepends=True),
                fromfile='dec5-d1', tofile='repro-d1'))
        raise SystemExit(1)

    run_combined('V1 shell + TP5, shrink $300')
    run_combined('D2 shell + TP5, shrink, max 6', max_pos=6)
    run_combined('V-A no-Chandelier', skip_over_cap=True,
                 use_chand=False)
    run_combined('V-B stop 3xATR', skip_over_cap=True, stop_atr=3.0)
    run_combined('T1 trim-half at +5%', skip_over_cap=True,
                 tp_mode='trim5')
    run_combined('T2 +10% full exit', skip_over_cap=True,
                 tp_mode='full10')
    run_combined('D1 + ATR-extension veto', skip_over_cap=True,
                 extension_veto=True)

    log('vol-target scales from D1 equity curve + SPY bars ...')
    scale_v1 = build_strategy_vol_scale(d1['equity_curve'])
    scale_v2 = build_spy_vol_scale(cache['symbols']['SPY'])
    run_combined('Vol-target V1 (strategy vol 126d/12%)',
                 skip_over_cap=True, risk_scale=scale_v1)
    run_combined('Vol-target V2 (SPY vol 21d/20%)',
                 skip_over_cap=True, risk_scale=scale_v2)

    # --- Separate-harness variants (own scoring passes). ---
    log('Baseline score-only (news harness, gate off) ...')
    base = bwn.simulate(cache, news_gate=False)
    s_base = bwn.summarize(base)
    check_repro('Baseline score-only', s_base['end_val'],
                s_base['n_buys'], s_base['n_closed'], s_base['realized'])
    results['Baseline score-only'] = base
    curves['Baseline score-only'] = base['equity_curve']

    gated_ok = True
    log('News-gated Run A (cache-only gate) ...')
    try:
        gated = bwn.simulate(cache, news_gate=True,
                             news_cache=news_cache)
        s_gated = bwn.summarize(gated)
        check_repro('News-gated Run A', s_gated['end_val'],
                    s_gated['n_buys'], s_gated['n_closed'],
                    s_gated['realized'])
        results['News-gated Run A'] = gated
        curves['News-gated Run A'] = gated['equity_curve']
    except AssertionError as e:
        log('  GATED REPRODUCTION FAILED (%s) — dropping the variant '
            'from the PBO set; DSR trial count is unaffected' % e)
        gated_ok = False

    log('Shell-only ...')
    shell = brs.simulate(cache)
    check_repro('Shell-only', *summarize_generic(shell))
    results['Shell-only'] = shell
    curves['Shell-only'] = shell['equity_curve']

    log('Shell + TP5, $500 cap ...')
    plus5 = brs5.simulate(cache)
    check_repro('Shell + TP5, $500 cap', *summarize_generic(plus5))
    results['Shell + TP5, $500 cap'] = plus5
    curves['Shell + TP5, $500 cap'] = plus5['equity_curve']

    # --- Daily returns, aligned on one date axis. ---
    d1_rets = daily_returns(curves['D1 shell + TP5, skip over $300'])
    ref_dates = [d for d, _ in d1_rets]
    series = {}
    for lab, curve in curves.items():
        r = daily_returns(curve)
        assert [d for d, _ in r] == ref_dates, \
            'return dates misaligned for %s' % lab
        series[lab] = r
    log('daily returns: %d trading days, %d strategies'
        % (len(ref_dates), len(series)))

    # Save the return series for reproducibility.
    with open(RETURNS_CSV, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['date'] + list(series))
        for i, d in enumerate(ref_dates):
            w.writerow([d] + [series[lab][i][1] for lab in series])
    log('wrote %s' % RETURNS_CSV)

    # --- D1 return moments and Sharpe (same definition as #19). ---
    d1_r = [r for _, r in d1_rets]
    mean, sd, skew, kurt = moments(d1_r)
    sr_ann = sharpe_ann(d1_r)
    sr19 = sharpe19(curves['D1 shell + TP5, skip over $300'])
    assert abs(sr_ann - sr19) < 1e-9, \
        'Sharpe mismatch vs issue #19: %.6f vs %.6f' % (sr_ann, sr19)
    log('D1: T=%d mean=%.6f sd=%.6f skew=%.3f kurt=%.3f Sharpe=%.4f'
        % (len(d1_r), mean, sd, skew, kurt, sr_ann))

    # --- DSR at N=14 (primary) and N=25 (sensitivity). ---
    dsr = {}
    for n_trials in (len(TRIALS), len(TRIALS) + len(ADJACENT)):
        d, sr0, sig, psr0 = deflated_sharpe(sr_ann, skew, kurt,
                                            len(d1_r), n_trials)
        dsr[n_trials] = (d, sr0, sig, psr0)
        log('DSR N=%d: SR0=%.3f sigma_SR=%.3f DSR=%.3f PSR(0)=%.3f'
            % (n_trials, sr0, sig, d, psr0))

    # --- PBO over the re-run full-window trials. ---
    log('CSCV PBO: %d blocks, %d splits ...'
        % (N_BLOCKS, math.comb(N_BLOCKS, N_BLOCKS // 2)))
    pbo = pbo_cscv(series)
    log('PBO=%.3f mean winner OOS rank=%.3f frac rank<0.25=%.3f'
        % (pbo['pbo'], pbo['mean_winner_rank'],
           pbo['frac_rank_below_quarter']))

    # Per-strategy full-window Sharpes.
    strat_sharpe = {lab: sharpe_ann([r for _, r in series[lab]])
                    for lab in series}

    write_report(d1_rets, mean, sd, skew, kurt, sr_ann, dsr, pbo,
                 strat_sharpe, results, gated_ok)
    log('report: %s' % REPORT)


def _assert_hist_pins(results, sr_ann):
    """HIST date-pin (issue #178): the question prose in write_report
    is the record of the Dec 6, 2026 run (see the dated report title),
    not a template. Assert the computed D1 stats it cites still match
    that record; a re-run on different inputs fails loudly here instead
    of emitting stale conclusions. Output is unchanged when they
    match. 'Selected as the best of many variants / trial count never
    logged' is the historical premise; the computable guards are the
    D1 figures and the reconstructed 14-trial ledger containing D1."""
    def pin(cond, what):
        # Explicit raise, not bare assert: python -O must not strip
        # the pin (PR #183 review BLOCK).
        if not cond:
            raise AssertionError('HIST pin (Dec 6, 2026 issue #20 record): ' + what)

    def close(got, want, tol, what):
        pin(got is not None and abs(got - want) <= tol,
            f'{what} {got!r} != recorded {want!r}')

    d1_label = 'D1 shell + TP5, skip over $300'
    pin(d1_label in results, 'D1 result present in re-run set')
    pin(d1_label in [lab for lab, _, _ in TRIALS],
        'D1 present in the trial ledger')
    pin(len(TRIALS) == 14 and len(ADJACENT) == 11,
        f'trial ledger {len(TRIALS)} primary + {len(ADJACENT)} '
        'adjacent != recorded 14 + 11')
    d1 = results[d1_label]
    close(d1['end_val'], 2613.04, 0.06, 'D1 end value')
    close(d1['end_val'] / 2000.0 - 1, 0.3065, 0.001,
          'D1 return (+30.65% on the $2,000 start)')
    close(sum(c['realized'] for c in d1['closed']), 613.91, 0.06,
          'D1 realized')
    close(sr_ann, 0.50, 0.006, 'D1 Sharpe')


def write_report(d1_rets, mean, sd, skew, kurt, sr_ann, dsr, pbo,
                 strat_sharpe, results, gated_ok):
    _assert_hist_pins(results, sr_ann)
    n_primary = len(TRIALS)
    n_total = n_primary + len(ADJACENT)
    d14, sr0_14, sig14, psr0 = dsr[n_primary]
    d25, sr0_25, sig25, _ = dsr[n_total]
    d1_label = 'D1 shell + TP5, skip over $300'
    lines = []
    lines.append('# Issue #20 — Deflated Sharpe and PBO for D1, Dec 6 2026')
    lines.append('')
    lines.append('Question: D1 (+30.65%, realized +$613.91, Jan 2024-Dec '
                 '2026) was selected as the best of many variants tried '
                 'on the same window, and the trial count was never '
                 'logged. The expected best Sharpe under zero true edge '
                 'rises with the number of trials tried. Does D1\'s edge '
                 'survive deflation for the search effort, and does the '
                 'in-sample winner hold up out-of-sample? Sources: Bailey '
                 '& Lopez de Prado (2014), "The Deflated Sharpe Ratio"; '
                 'Bailey et al. (2016), "The Probability of Backtest '
                 'Overfitting". Pure simulation on historical bars — no '
                 'orders were placed.')
    lines.append('')
    lines.append('## Trial ledger (reconstructed from the repo\'s backtest '
                 'reports)')
    lines.append('')
    lines.append('Primary N = %d distinct strategy variants evaluated on '
                 'the full window Jan 1 2024 - Dec 4 2026. Every variant '
                 'was re-run in this process and had to reproduce its '
                 'published numbers (end value, buys, closed positions, '
                 'realized P&L) before its returns entered the PBO; all '
                 'did%s.' % (n_primary,
                             '' if gated_ok else ' except the news-gated '
                             'variant — see below'))
    lines.append('')
    lines.append('| # | Variant | Report |')
    lines.append('|---:|---|---|')
    for i, (lab, rep, win) in enumerate(TRIALS, 1):
        lines.append('| %d | %s | %s |' % (i, lab, rep))
    lines.append('')
    lines.append('Sensitivity N = %d adds the 11 adjacent-window variants '
                 'that fed the selection history (different windows, so '
                 'they enter the DSR sensitivity only, never the PBO):'
                 % n_total)
    lines.append('')
    for lab, rep, win in ADJACENT:
        lines.append('- %s (%s) — %s' % (lab, win, rep))
    lines.append('')
    lines.append('Not counted, with reasons: the shell+TP5 first run on '
                 'unadjusted bars (same variant as trial 4, data bug, '
                 'counted once); the TP5 counterfactual (a decomposition '
                 'of V1, not a candidate); the realized rescore (a '
                 're-presentation of the baseline); the verdict harness, '
                 'cache-freshness check, crypto entry-date guard and '
                 'completed-bars fix (code fixes / tooling, not strategy '
                 'trials). The ledger counts documented variants only — '
                 'any undocumented sweep would raise N and lower the DSR '
                 'further.')
    lines.append('')
    lines.append('## D1 daily returns')
    lines.append('')
    lines.append('From the re-run D1 equity curve (trade log identical to '
                 'the Dec 5 log, byte for byte). T = %d daily returns, '
                 '2024-01-03 to 2026-12-04.' % len(d1_rets))
    lines.append('')
    lines.append('| Statistic | Value |')
    lines.append('|---|---:|')
    lines.append('| Daily mean return | %.4f%% |' % (mean * 100))
    lines.append('| Daily std (sample) | %.4f%% |' % (sd * 100))
    lines.append('| Skewness | %.3f |' % skew)
    lines.append('| Kurtosis (raw; Normal = 3) | %.3f |' % kurt)
    lines.append('| Sharpe, annualized (rf 0) | %.2f |' % sr_ann)
    lines.append('| PSR vs 0 (no trial correction) | %.3f |' % psr0)
    lines.append('')
    lines.append('D1\'s Sharpe is 0.50 — the same value issue #19 computed '
                 'from the same equity curve. For scale: the Dec 4 report '
                 'section 4a notes that 10 configs on 1 year of data give '
                 'an expected best Sharpe of ~1.57 by luck alone.')
    lines.append('')
    lines.append('## Deflated Sharpe Ratio')
    lines.append('')
    lines.append('DSR = Phi[(SR - SR0) / sigma_SR], where SR0 is the '
                 'expected maximum Sharpe under zero true edge for N '
                 'trials and sigma_SR comes from the return moments '
                 '(see the script header for the formulas). DSR > 0.95 '
                 'is strong evidence of genuine alpha; DSR < 0.50 is no '
                 'evidence beyond chance given the search effort.')
    lines.append('')
    lines.append('| | N = %d (primary) | N = %d (sensitivity) |'
                 % (n_primary, n_total))
    lines.append('|---|---:|---:|')
    lines.append('| Expected max Sharpe SR0 | %.2f | %.2f |'
                 % (sr0_14, sr0_25))
    lines.append('| sigma_SR (annualized) | %.2f | %.2f |'
                 % (sig14, sig25))
    lines.append('| **DSR** | **%.3f** | **%.3f** |' % (d14, d25))
    lines.append('')
    lines.append('## Probability of Backtest Overfitting (CSCV)')
    lines.append('')
    lines.append('S = %d contiguous blocks over the %d trading days; '
                 '%d half/half splits. For each split the in-sample '
                 'winner (best in-sample Sharpe) is ranked by its '
                 'out-of-sample Sharpe among all %d strategies. PBO is '
                 'the fraction of splits where the winner ranks below '
                 'the median out-of-sample. ~0 robust, < 0.2 reasonably '
                 'robust, ~0.5 coin flip, > 0.5 anti-fit.'
                 % (pbo['n_blocks'], pbo['block_days'], pbo['n_splits'],
                    len(strat_sharpe)))
    lines.append('')
    lines.append('| Metric | Value |')
    lines.append('|---|---:|')
    lines.append('| **PBO** | **%.3f** |' % pbo['pbo'])
    lines.append('| Mean OOS rank of the IS winner | %.3f |'
                 % pbo['mean_winner_rank'])
    lines.append('| Fraction of splits with winner rank < 0.25 | %.3f |'
                 % pbo['frac_rank_below_quarter'])
    lines.append('')
    lines.append('### How often each strategy wins in-sample, and how it '
                 'does out-of-sample when it does')
    lines.append('')
    lines.append('| Strategy | Full-window Sharpe | IS-win share | Mean '
                 'OOS rank when IS winner |')
    lines.append('|---|---:|---:|---:|')
    for lab in sorted(strat_sharpe,
                      key=lambda l: -strat_sharpe[l]):
        wf = pbo['win_freq'][lab] / pbo['n_splits']
        wr = pbo['win_rank_mean'][lab]
        wr_s = '%.3f' % wr if wr is not None else 'never wins IS'
        lines.append('| %s | %.2f | %.1f%% | %s |'
                     % (lab, strat_sharpe[lab], wf * 100, wr_s))
    lines.append('')
    d1_wins = pbo['win_freq'][d1_label]
    d1_wf = d1_wins / pbo['n_splits']
    d1_wr = pbo['win_rank_mean'][d1_label]
    lines.append('D1 wins in-sample on %d of %d splits (%.1f%%); when it '
                 'does, its mean out-of-sample rank is %s.'
                 % (d1_wins, pbo['n_splits'], d1_wf * 100,
                    '%.3f' % d1_wr if d1_wr is not None else 'n/a'))
    lines.append('The highest full-window Sharpe belongs to the '
                 'score-only baseline (%.2f) — the variant that barely '
                 'trades and lets six positions ride the bull market — '
                 'not to D1 (%.2f).'
                 % (strat_sharpe['Baseline score-only'],
                    strat_sharpe[d1_label]))
    lines.append('')
    if not gated_ok:
        lines.append('Note: the news-gated variant did not reproduce its '
                     'published Run A numbers under the cache-only gate, '
                     'so it was dropped from the PBO set (%d strategies '
                     'instead of %d). The DSR trial count is unaffected: '
                     'N counts trials tried, not trials re-run. The '
                     'likely cause is a gate key the Dec 5 run fetched '
                     'live that this run treats as unknown (veto); the '
                     'variant\'s published numbers stand as recorded.'
                     % (len(strat_sharpe), n_primary))
        lines.append('')
    lines.append('## Verdict (from the pre-registered criteria)')
    lines.append('')
    survives = d14 > 0.95 and pbo['pbo'] < 0.20
    if survives:
        verdict = ('**SURVIVES DEFLATION.** DSR(N=%d) = %.3f > 0.95 and '
                   'PBO = %.3f < 0.20.'
                   % (n_primary, d14, pbo['pbo']))
    elif d14 < 0.50 or pbo['pbo'] > 0.50:
        verdict = ('**NO EVIDENCE BEYOND CHANCE.** DSR(N=%d) = %.3f and '
                   'PBO = %.3f: D1\'s edge does not survive deflation for '
                   'the search effort.'
                   % (n_primary, d14, pbo['pbo']))
    else:
        verdict = ('**UNPROVEN / INCONCLUSIVE.** DSR(N=%d) = %.3f and '
                   'PBO = %.3f: D1\'s edge is not established by this '
                   'window, and the live paper account stays the forward '
                   'test.' % (n_primary, d14, pbo['pbo']))
    lines.append(verdict)
    lines.append('')
    lines.append('What this does and does not mean: a DSR below 0.95 does '
                 'not prove D1 has no edge — it says this 3-year window, '
                 'after charging for the 14 variants tried, cannot '
                 'establish one. The live paper account is the forward '
                 'test that can. No live-rule change follows from this '
                 'issue either way.')
    lines.append('')
    lines.append('## Caveats — read before trusting the number')
    lines.append('')
    lines.append('- **Trials are not independent.** All 14 variants share '
                 'the same entries, scores and bars, so their Sharpes are '
                 'highly correlated. DSR assumes independent trials; with '
                 'correlated trials the effective N is lower than 14, '
                 'which would raise the DSR — but the ledger may also '
                 'miss undocumented sweeps, which would lower it. Treat '
                 'N = 14 as the documented count, not a bound.')
    lines.append('- **One window is one sample.** The full window is a '
                 'single 3-year sample (strong bull market plus the '
                 '2025-2026 drawdown). CSCV re-splits that same window; '
                 'it measures stability within the window, not '
                 'generalization to a new one.')
    lines.append('- **Survivorship bias.** universe.txt is today\'s S&P '
                 '500 (Dec 2025) applied to 2024-2026. Names that were '
                 'delisted, acquired, or dropped from the index since '
                 '2024 are missing, which flatters every variant\'s '
                 'Sharpe, including D1\'s.')
    lines.append('- **Score-only entries.** These sims buy every '
                 'score-qualified name; the live bot buys only after '
                 'real-world research (fresh catalyst). The live gate '
                 'could help or hurt the realized Sharpe — it is not in '
                 'these numbers.')
    lines.append('- **Daily-close decisions vs the hourly live bot.** The '
                 'live bot checks positions hourly and can exit intraday '
                 'on a stop touch; these sims check once per day.')
    lines.append('- **No commissions/fees; no slippage** except the '
                 'gap-aware stop (open below the stop fills at the open).')
    lines.append('- **Cache manifest absent.** The adjusted bars cache '
                 'carries its own provenance (feed "iex (default) + '
                 'split-adjusted") but the manifest file issue #5 '
                 'specified (bars_cache_2024_2026_adj.manifest.json) was '
                 'never generated — `python3 adjust_splits.py` was not '
                 're-run after PR #12 merged. The D1 byte-identical '
                 'reproduction check is the freshness evidence for this '
                 'run instead; generating the manifest is a separate '
                 'follow-up, not part of this issue.')
    lines.append('- **Reproducibility.** Per-strategy daily returns are '
                 'saved in backtest-walkforward-2026-12-06-issue20-daily-'
                 'returns.csv next to this report; the DSR and PBO are '
                 'recomputable from that file plus the trial ledger above.')
    lines.append('')
    text = '\n'.join(lines)
    with open(REPORT, 'w') as f:
        f.write(text + '\n')
    print(text)
    log('report: %s' % REPORT)


if __name__ == '__main__':
    main()
