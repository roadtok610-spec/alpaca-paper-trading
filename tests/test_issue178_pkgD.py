"""Issue #178 pkgD: rescore.py, backtest_walkforward_news.py,
backtest_walkforward_quickprofit.py.

Live report prose must be computed from the inputs (or emitted only
when the condition it claims holds), so re-running on different
inputs flips the wording instead of republishing the recorded
conclusions. Dead report builders are deleted. Recorded-condition
stubs below use the published figures; each flip test mutates one
input and asserts the stale claim is gone.
"""
import datetime
import unittest

import backtest_walkforward_news as news
import backtest_walkforward_quickprofit as qp
import rescore


# ---------------------------------------------------------------- rescore
def _rrow(label, end, real, csv_real, avg, days, ndays, closed, wr,
          report_closed, report_wr, crypto=None):
    d = dict(label=label, end_val=end, report_realized=real,
             csv_realized=csv_real, realized_return=real / 2000,
             total_return=end / 2000 - 1, unrealized=(end - 2000) - real,
             avg_deployed=avg, avg_deployed_frac=avg / 2000,
             days_in_market=days, n_days=ndays,
             days_in_market_frac=days / ndays, n_closed=closed,
             win_rate=wr, report_closed=report_closed,
             report_win_rate=report_wr)
    if crypto is not None:
        d['off_calendar_crypto_events'] = crypto
    return d


def _rescore_rows():
    main = [
        _rrow(rescore.MAIN[0][0], 2613.04, 613.91, 613.77, 1472.80,
              734, 735, 1068, .481, 1068, 48.1, 13),
        _rrow(rescore.MAIN[1][0], 1957.74, -90.57, -90.57, 1507.42,
              733, 735, 390, .305, 390, 30.5),
        _rrow(rescore.MAIN[2][0], 1832.05, -167.73, -167.76, 1385.86,
              734, 735, 715, .438, 715, 43.8, 13),
    ]
    app = [
        _rrow(rescore.APPENDIX[0][0], 2387.92, -72.87, -72.87, 818.03,
              734, 735, 20, .25, 20, 25.0),
        _rrow(rescore.APPENDIX[1][0], 2352.83, 326.69, 326.74, 1516.18,
              734, 735, 776, .473, 776, 47.3),
        _rrow(rescore.APPENDIX[2][0], 2143.00, 143.78, 143.78, 658.40,
              121, 131, 57, .491, 57, 49.1),
    ]
    return main, app


def _set(row, **kw):
    row.update(kw)
    row['realized_return'] = row['report_realized'] / 2000
    row['total_return'] = row['end_val'] / 2000 - 1
    row['unrealized'] = (row['end_val'] - 2000) - row['report_realized']
    row['avg_deployed_frac'] = row['avg_deployed'] / 2000
    row['days_in_market_frac'] = row['days_in_market'] / row['n_days']
    return row


class RescoreProseTest(unittest.TestCase):
    def render(self, mutate=None):
        main, app = _rescore_rows()
        if mutate:
            mutate(main, app)
        return rescore.render_report(main, app)

    def test_recorded_conditions_keep_recorded_wording(self):
        text = self.render()
        for phrase in (
                'D1 is the only variant that makes money by trading',
                '**+$613.91 (+30.70%) realized**',
                'only -$0.87 of it is unrealized',
                'flatters it by $48.31',
                'almost nothing is left open (-$0.22 unrealized)',
                'D1 beats V1 by $781.64',
                'agrees to within $0.15',
                'V1 -$167.76, D1 +$613.77, shell-only -$90.57',
                'leave almost nothing open (D1 -$0.87, V1 -$0.22, '
                'shell-only +$48.31)',
                '735-day SPY calendar',
                '(13 events in V1/D1)',
                'match the published reports exactly (V1 715 closed, '
                '43.8%; D1 1068, 48.1%; shell-only 390, 30.5%)',
                'Its 40.9% average deployment is the 2025 freeze',
                'the CSV re-score gives +$326.74',
                '131 trading days in the window; the gate kept '
                'deployment low (32.9%) and the book was empty 10 days'):
            self.assertIn(phrase, text)

    def test_intro_flips_when_shell_also_makes_money(self):
        text = self.render(lambda m, a: _set(m[1], report_realized=100.0))
        self.assertNotIn('only variant that makes money', text)
        self.assertIn('2 of the three variants made money', text)

    def test_d1_bullet_flips_when_gain_is_unrealized(self):
        # D1 unrealized +$400 instead of -$0.87.
        text = self.render(lambda m, a: _set(m[0], end_val=3013.91))
        self.assertNotIn('only -$0.87 of it is unrealized', text)
        self.assertIn('+$400.00 of unrealized P&L', text)
        self.assertNotIn('its gain is realized', text)

    def test_shell_bullet_flips_when_unrealized_negative(self):
        text = self.render(lambda m, a: _set(m[1], end_val=1900.0))
        self.assertNotIn('flatters it by $48.31', text)
        self.assertIn('understates it by $9.43', text)

    def test_v1_bullet_flips_when_much_left_open(self):
        text = self.render(lambda m, a: _set(m[2], end_val=2300.0))
        self.assertNotIn('almost nothing is left open', text)
        self.assertIn('+$467.73 of unrealized P&L left open', text)

    def test_spread_recomputes(self):
        text = self.render(lambda m, a: _set(m[0], report_realized=0.0))
        self.assertNotIn('$781.64', text)
        self.assertIn('D1 beats V1 by $167.73', text)

    def test_csv_agreement_recomputes_over_15c(self):
        def mutate(m, a):
            for r in m:
                r['csv_realized'] = r['report_realized'] + 0.40
        text = self.render(mutate)
        self.assertNotIn('agrees to within $0.15', text)
        self.assertIn('agrees to within $0.40', text)
        self.assertIn('V1 -$167.33', text)

    def test_unrealized_method_flips_when_much_open(self):
        def mutate(m, a):
            for r in m:
                _set(r, end_val=2000 + r['report_realized'] + 500)
        text = self.render(mutate)
        self.assertNotIn('leave almost nothing open', text)
        self.assertIn('D1 +$500.00', text)

    def test_closed_win_rate_mismatch_flips(self):
        text = self.render(
            lambda m, a: _set(m[2], n_closed=700, win_rate=0.40))
        self.assertNotIn('match the published reports exactly', text)
        self.assertIn('do not all match', text)
        self.assertIn('V1 700 closed, 40.0% vs report 715', text)

    def test_baseline_deployment_flips(self):
        def mutate(m, a):
            _set(a[0], end_val=2000.0, avg_deployed=1900.0)
        text = self.render(mutate)
        self.assertNotIn('40.9% average deployment', text)
        self.assertNotIn('cash was barely working', text)
        self.assertIn('95.0% average deployment', text)
        self.assertIn('unrealized +$72.87', text)

    def test_plus5_csv_recomputes(self):
        text = self.render(lambda m, a: _set(a[1], csv_realized=300.0))
        self.assertNotIn('+$326.74', text)
        self.assertIn('the CSV re-score gives +$300.00', text)

    def test_gated_deployment_flips(self):
        def mutate(m, a):
            _set(a[2], avg_deployed=1800.0, days_in_market=a[2]['n_days'])
        text = self.render(mutate)
        self.assertNotIn('kept deployment low (32.9%)', text)
        self.assertNotIn('empty 10 days', text)
        self.assertIn('deployment was 90.0% (not low)', text)
        self.assertIn('book was empty 0 days', text)

    def test_calendar_and_crypto_counts_recompute(self):
        def mutate(m, a):
            _set(m[0], n_days=700, days_in_market=699,
                 off_calendar_crypto_events=3)
            _set(m[2], off_calendar_crypto_events=5)
        text = self.render(mutate)
        self.assertIn('700-day SPY calendar', text)
        self.assertIn('(D1 3 events, V1 5 events)', text)

    def test_appendix_identity_asserts_fire(self):
        main, app = _rescore_rows()
        _set(app[0], report_realized=0.0)
        with self.assertRaises(AssertionError):
            rescore.render_report(main, app)
        main, app = _rescore_rows()
        _set(app[1], report_realized=0.0)
        with self.assertRaises(AssertionError):
            rescore.render_report(main, app)


# ------------------------------------------------------------------- news
def _closed(sym, ed, xd, entry, exit_, real, r_mult,
            reason='STOP', score=5):
    return dict(sym=sym, entry_date=ed, exit_date=xd, entry=entry,
                exit=exit_, realized=real, R=r_mult, reason=reason,
                score=score)


def _news_inputs():
    def nres(end, closed_list, buys, gate=None, spy=0.542,
             spymax=-0.19, maxdd=-0.05):
        events = [[f'2024-01-{(i % 28) + 1:02d}', f'B{i}', 'BUY', 1,
                   100, 250, 0, '2024-01-02', 100, 5, 0]
                  for i in range(buys)]
        events += [[c['exit_date'], c['sym'], 'STOP', 1, c['exit'],
                    250, c['realized'], c['entry_date'], c['entry'],
                    c['score'], c['R']] for c in closed_list]
        d = dict(end_val=end, max_dd=maxdd, spy_ret=spy,
                 spy_max_dd=spymax, closed=closed_list, events=events,
                 positions={'AAA': dict(qty=1.0, entry=100.0,
                                        realized=0.0)},
                 last_close={'AAA': 110.0}, bench_events=0,
                 cand_days=0, cand_total=0)
        if gate:
            d.update(gate)
        return d

    gate_a = dict(gate_days=613, gate_checks=3064, gate_passes=102,
                  gate_vetoes=2962, gate_api_calls=0,
                  gate_edgar_passes=0, gate_edgar_calls=0,
                  supp_edgar=False,
                  gate_log=[['2025-01-06', 'AAA', 5, False, 0, None,
                             0, None],
                            ['2026-06-01', 'AAA', 5, True, 2, 3.0,
                             0, None]])
    gate_b = dict(gate_days=31, gate_checks=155, gate_passes=95,
                  gate_vetoes=60, gate_api_calls=0, gate_edgar_passes=0,
                  gate_edgar_calls=0, supp_edgar=False,
                  gate_log=[['2026-06-01', 'AAA', 5, True, 2, 3.0,
                             0, None]])
    a_off = nres(2387.92, [_closed('AAA', '2024-01-02', '2024-06-01',
                                   100, 90, -10, -0.8)], 26)
    a_on = nres(1969.31, [_closed('NOW', '2026-05-20', '2026-06-17',
                                  100.75, 95.71, 23.06, 1.84, 'TRIM')],
                38, gate_a, maxdd=-0.1165)
    b_off = nres(1785.31, [_closed('BBB', '2026-06-02', '2026-07-01',
                                   50, 45, -5, -0.4)], 42,
                 spy=-0.0361, spymax=-0.1146)
    b_on = nres(1840.73, [_closed('CCC', '2026-06-02', '2026-07-01',
                                  50, 55, 5, 0.4, 'TRIM')], 35,
                gate_b, spy=-0.0361, spymax=-0.1146)
    cache = {'2026-06-01|AAA': [{'created_at': '2026-05-31T10:00:00Z',
                                 'symbols': ['AAA'], 'headline': 'x'}]}
    return a_off, a_on, b_off, b_on, cache


class NewsProseTest(unittest.TestCase):
    def render(self, mutate=None):
        inputs = _news_inputs()
        if mutate:
            mutate(*inputs)
        return news.render_comparison(*inputs)

    def test_recorded_conditions_keep_recorded_wording(self):
        text = self.render()
        for phrase in (
                'no articles before ~April 2026',
                'the gate vetoes everything before ~May 2026',
                'The meaningful head-to-head is **Run B**',
                'gated result is a **lower bound**',
                'no 429s encountered',
                'The gate cannot create an edge the score lacks'):
            self.assertIn(phrase, text)

    def test_supp_edgar_flips_veto_claim(self):
        def mutate(a_off, a_on, b_off, b_on, cache):
            a_on['supp_edgar'] = True
            a_on['gate_log'][0] = ['2025-01-06', 'AAA', 5, True, 0,
                                   None, 1, 10.0]
            a_on['gate_edgar_passes'] = 1
        text = self.render(mutate)
        self.assertNotIn('vetoes everything before ~May 2026', text)
        self.assertIn('with --supp-edgar, the gate does not veto '
                      'everything', text)
        self.assertIn('1 of 1 pre-May-2026 candidate checks passed',
                      text)

    def test_supp_edgar_zero_pre_may_passes_keeps_veto_wording(self):
        # PR #183 BLOCK corner: mode flag alone must not emit
        # 'does not veto everything: 0 of N passed'.
        def mutate(a_off, a_on, b_off, b_on, cache):
            a_on['supp_edgar'] = True
            # gate_log[0] stays a pre-May non-pass (recorded stub).
            a_on['gate_edgar_passes'] = 0
        text = self.render(mutate)
        self.assertIn('the gate vetoes everything before ~May 2026',
                      text)
        self.assertNotIn('does not veto everything', text)
        self.assertNotIn('0 of 1 pre-May-2026 candidate checks '
                         'passed', text)

    def test_empty_pre_may_says_nothing_about_vetoes(self):
        # Issue #186: empty pre_may (gate_log post-May only, or empty)
        # must not fall through to 'did not veto everything: 0 of 0'.
        for gate_log in ([['2026-06-01', 'AAA', 5, True, 2, 3.0,
                           0, None]], []):
            def mutate(a_off, a_on, b_off, b_on, cache,
                       gate_log=gate_log):
                a_on['gate_log'] = gate_log
            text = self.render(mutate)
            self.assertIn('no pre-May-2026 candidate checks', text)
            self.assertIn('says nothing about whether the gate '
                          'would have vetoed', text)
            self.assertNotIn('did not veto everything', text)
            self.assertNotIn('0 of 0 pre-May-2026 candidate checks',
                             text)

    def test_pre2026_cache_article_flips_coverage_claims(self):
        def mutate(a_off, a_on, b_off, b_on, cache):
            cache['2025-01-06|AAA'] = [
                {'created_at': '2025-01-05T10:00:00Z',
                 'symbols': ['AAA'], 'headline': 'old'}]
        text = self.render(mutate)
        self.assertNotIn('no articles before ~April 2026', text)
        self.assertNotIn('vetoes everything before ~May 2026', text)
        self.assertIn('earliest cached article is 2025-01-05', text)

    def test_no_vetoes_flips_lower_bound_and_edge_claims(self):
        def mutate(a_off, a_on, b_off, b_on, cache):
            a_on['gate_vetoes'] = 0
            b_on['gate_vetoes'] = 0
        text = self.render(mutate)
        self.assertNotIn('**lower bound**', text)
        self.assertIn('lower-bound caveat did not bind', text)
        self.assertNotIn('cannot create an edge', text)
        self.assertIn('gate removed no buys', text)

    def test_api_calls_flip_no_429_claim(self):
        text = self.render(
            lambda a_off, a_on, b_off, b_on, c:
            a_on.update(gate_api_calls=3))
        self.assertNotIn('no 429s encountered', text)
        self.assertIn('429s are retried', text)

    def test_run_b_without_passes_flips(self):
        text = self.render(
            lambda a_off, a_on, b_off, b_on, c:
            b_on.update(gate_passes=0))
        self.assertNotIn('meaningful head-to-head', text)
        self.assertIn('passed no candidate', text)


# ------------------------------------------------------------- quickprofit
def _qp_inputs():
    def summ(end, maxdd, buys, closedn, profits, stops, wr, pf, real,
             avgw, avgwr, avgl, avglr, nopen, gate=None):
        d = dict(end_val=end, ret=end / 2000 - 1, max_dd=maxdd,
                 n_buys=buys, n_closed=closedn, n_profits=profits,
                 n_stops=stops, win_rate=wr, pf=pf, realized=real,
                 avg_win=avgw, avg_win_r=avgwr, avg_loss=avgl,
                 avg_loss_r=avglr, n_open=nopen, gate_days=0,
                 gate_checks=0, gate_passes=0, gate_vetoes=0,
                 gate_unknowns=0, gate_api_calls=0)
        if gate:
            d.update(gate)
        return d

    summaries = {
        'V1': summ(2143.00, -0.0508, 62, 57, 28, 29, 28 / 57, 1.37,
                   143.78, 19.20, 1.54, -13.58, -1.09, 5,
                   dict(gate_days=123, gate_checks=615, gate_passes=113,
                        gate_vetoes=502, gate_unknowns=426)),
        'V2': summ(2146.57, -0.0507, 64, 59, 29, 30, 29 / 59, 1.36,
                   147.35, 19.09, 1.53, -13.55, -1.08, 5,
                   dict(gate_days=131, gate_checks=655, gate_passes=118,
                        gate_vetoes=537, gate_unknowns=462)),
        'V3': summ(2124.49, -0.0448, 64, 60, 34, 26, 34 / 60, 1.38,
                   135.82, 14.45, 1.16, -13.67, -1.09, 4,
                   dict(gate_days=128, gate_checks=640, gate_passes=109,
                        gate_vetoes=531, gate_unknowns=457)),
        'S1': summ(2017.03, -0.0909, 120, 114, 46, 68, 46 / 114, 1.00,
                   -3.40, 19.00, 1.52, -12.91, -1.03, 6),
        'S2': summ(2078.06, -0.1088, 145, 139, 59, 80, 59 / 139, 1.06,
                   57.64, 18.47, 1.55, -12.90, -1.06, 6),
        'S3': summ(2061.52, -0.0863, 137, 132, 68, 64, 68 / 132, 1.08,
                   69.47, 13.51, 1.08, -13.27, -1.06, 5),
    }
    v1_closed = [
        _closed('IT', '2026-07-31', '2026-08-04', 148.59, 185.79,
                62.59, 5.01, 'PROFIT'),
        _closed('JKHY', '2026-10-27', '2026-11-04', 160.31, 179.16,
                29.40, 2.35, 'PROFIT'),
        _closed('DELL', '2026-09-04', '2026-09-11', 513.78, 567.29,
                26.04, 2.08, 'PROFIT'),
        _closed('CTSH', '2026-10-16', '2026-10-22', 66.89, 73.72,
                25.53, 2.04, 'PROFIT'),
        _closed('Q', '2026-06-18', '2026-06-22', 160.45, 175.64,
                23.67, 1.89, 'PROFIT'),
        _closed('SWKS', '2026-10-30', '2026-11-04', 87.73, 73.28,
                -41.18, -3.29, 'STOP-GAP'),
        _closed('MOH', '2026-11-18', '2026-11-19', 219.46, 206.87,
                -14.34, -1.15, 'STOP-GAP'),
        _closed('RF', '2026-07-13', '2026-09-01', 31.22, 29.55,
                -13.37, -1.07, 'STOP-GAP'),
        _closed('APD', '2026-07-02', '2026-07-16', 306.46, 291.14,
                -12.50, -1.00),
        _closed('GIS', '2026-11-23', '2026-12-03', 34.78, 33.04,
                -12.50, -1.00),
    ]

    def buys(n):
        return [['2026-06-01', f'S{i}', 'BUY', 1, 100, 250, 0,
                 '2026-06-01', 100, 5, 0] for i in range(n)]

    results = {
        'V1': dict(events=buys(6), closed=v1_closed, cash_refusals=3,
                   positions={'ALL': dict(qty=0.9345, entry=267.52,
                                          realized=0.0)},
                   last_close={'ALL': 267.39}),
        'V2': dict(events=buys(7), closed=[], positions={},
                   last_close={}, cash_refusals=5),
        'S2': dict(events=buys(9), closed=[], positions={},
                   last_close={}),
    }
    base_stats = dict(
        n_closed=29, n_trims=10, n_open=6, p5_closed_reached=12,
        p5_closed_reached_then_stopped=12, p5_closed_given_back=280.13,
        p5_closed_would_be=212.37, p3_closed_reached=13,
        p3_closed_given_back=255.01, p5_open_reached=4,
        p5_open_value=1140.94, p3_open_reached=4, avg_win_r=0.57,
        avg_loss_r=-1.13,
        worst_given_back=[('PODD', '2026-06-29', '2026-08-05', 14.46,
                           -47.75, 62.21)])
    cache = {}
    start = datetime.date(2026, 6, 1)
    for i in range(39):
        cache[f'{(start + datetime.timedelta(days=i)).isoformat()}|AAA'] = []
    return summaries, results, base_stats, cache


class QuickProfitProseTest(unittest.TestCase):
    def render(self, mutate=None):
        inputs = _qp_inputs()
        if mutate:
            mutate(*inputs)
        return qp.render_qp_report(*inputs)

    def test_recorded_conditions_keep_recorded_wording(self):
        text = self.render()
        for phrase in (
                'V2 peak simultaneous positions: 7 (cash-bound, not '
                'cap-bound); V1 peak: 6; S2 peak: 9.',
                '+1.52R to +1.55R at the +5% target',
                "(V1's best was IT, +5.01R in four days on an "
                'earnings gap)',
                'average loss is only -1.03R to -1.09R',
                'breakeven win rate at +5% is about 41%',
                'S1 sits almost exactly on it (40.4% win rate, '
                'profit factor 1.00)',
                '+1.08R to +1.16R against a -1.06R to -1.09R loss',
                'breakeven is about 50% — V3/S3 clear it '
                '(56.7% / 51.5%)',
                'all six variants beat both baselines',
                'worth roughly +11 to +15 points',
                'gated variants look better still (+6.2% to +7.3%)',
                '(62–64 buys vs 120–145 ungated)',
                'fully-cached gate was worth about +2.8 points',
                'cache holds only 39 distinct query dates',
                'honest lower bounds on buying activity',
                'they had a profit and gave it back',
                '**Gated variants are cache-limited**'):
            self.assertIn(phrase, text)

    def test_cash_bound_flips_without_cash_refusals(self):
        text = self.render(
            lambda s, r, b, c: r['V2'].update(cash_refusals=0))
        self.assertNotIn('(cash-bound, not cap-bound)', text)
        self.assertIn('no buy was refused for cash', text)

    def test_cash_bound_flips_at_or_under_cap(self):
        def mutate(s, r, b, c):
            r['V2']['events'] = r['V2']['events'][:6]
        text = self.render(mutate)
        self.assertNotIn('(cash-bound, not cap-bound)', text)
        self.assertIn('peak at or under the cap', text)

    def test_payoff_shape_recomputes_when_reversed(self):
        def mutate(s, r, b, c):
            for n in ('V1', 'V2', 'S1', 'S2'):
                s[n].update(avg_win_r=0.80, avg_loss_r=-2.00)
            for n in ('V3', 'S3'):
                s[n].update(avg_win_r=0.50, avg_loss_r=-2.00,
                            win_rate=0.30)
            s['S1'].update(win_rate=0.30, pf=0.20)
        text = self.render(mutate)
        self.assertNotIn('+1.52R to +1.55R', text)
        self.assertIn('+0.80R to +0.80R', text)
        self.assertNotIn('about 41%', text)
        self.assertIn('S1 sits below it (30.0% win rate', text)
        self.assertNotIn('V3/S3 clear it', text)
        self.assertIn('gaps through the stop are material', text)

    def test_direction_flips_when_variants_lose(self):
        def mutate(s, r, b, c):
            for v in s.values():
                v.update(end_val=1600.0, ret=-0.20)
        text = self.render(mutate)
        self.assertNotIn('all six variants beat both baselines', text)
        self.assertIn('0 of the six variants beat both baselines', text)
        self.assertNotIn('worth roughly +11 to +15 points', text)
        self.assertNotIn('look better still', text)

    def test_query_dates_recompute(self):
        def mutate(s, r, b, c):
            start = datetime.date(2026, 6, 1)
            c.clear()
            for i in range(120):
                c[f'{(start + datetime.timedelta(days=i)).isoformat()}'
                  '|AAA'] = []
        text = self.render(mutate)
        self.assertNotIn('only 39 distinct query dates', text)
        self.assertIn('only 120 distinct query dates', text)

    def test_no_unknowns_flips_lower_bounds(self):
        def mutate(s, r, b, c):
            for n in ('V1', 'V2', 'V3'):
                s[n]['gate_unknowns'] = 0
        text = self.render(mutate)
        self.assertNotIn('honest lower bounds', text)
        self.assertNotIn('**Gated variants are cache-limited**', text)
        self.assertNotIn('gated variants are cache-limited', text)
        self.assertIn('not lower bounds on buying activity', text)
        self.assertIn('**Gated variants are not cache-limited', text)
        self.assertIn('cache-subset caveat does not apply', text)

    def test_gave_it_back_flips_at_zero(self):
        text = self.render(
            lambda s, r, b, c:
            b.update(p5_closed_reached_then_stopped=0))
        self.assertNotIn('they had a profit and gave it back', text)
        self.assertIn('0 later stopped out.', text)

    def test_api_calls_flip_no_calls_claim(self):
        text = self.render(
            lambda s, r, b, c: s['V1'].update(gate_api_calls=2))
        self.assertNotIn('**No new news API calls were made.**', text)
        self.assertIn('**2 new news API calls were made.**', text)

    def test_simulate_counts_cash_refusals(self):
        dates = [f'2026-06-{d:02d}' for d in range(1, 11)]
        symbols = {f'S{i}': [[d, 10.0, 10.0, 10.0, 10.0, 1000]
                             for d in dates] for i in range(10)}
        symbols['SPY'] = [[d, 100.0, 100.0, 100.0, 100.0, 1000]
                          for d in dates]
        scores = {d: [(f'S{i}', 5, 0.0) for i in range(10)]
                  for d in dates}
        res = qp.simulate({'symbols': symbols}, news_gate=False,
                          sim_start=dates[0], sim_end=dates[-1],
                          scores_by_date=scores, max_pos=10 ** 9)
        self.assertGreater(res['cash_refusals'], 0)
        self.assertEqual(qp.summarize(res)['cash_refusals'],
                         res['cash_refusals'])


# -------------------------------------------------------------- dead code
class DeadCodeTest(unittest.TestCase):
    def test_news_dead_code_absent_live_code_present(self):
        for name in ('write_report', 'main_old', 'fetch_all',
                     'coverage', 'compact', 'fetch_stock_bars',
                     'fetch_crypto_bars', 'CACHE', 'UNIVERSE', 'REPORT',
                     'TRADELOG', 'FETCH_START', 'FETCH_END'):
            self.assertFalse(hasattr(news, name), name)
        for name in ('fetch_news_day', 'gate_check',
                     '_edgar_symbol_count', 'simulate', 'summarize',
                     'write_tradelog', 'write_gatelog',
                     'write_comparison', 'render_comparison', 'main',
                     'NEWS_CACHE', 'NEWS_REPORT', 'NEWS_TRADELOG',
                     'NEWS_TRADELOG_COV'):
            self.assertTrue(hasattr(news, name), name)

    def test_quickprofit_dead_code_absent_live_code_present(self):
        for name in ('write_report', 'write_comparison', 'main_old',
                     'fetch_all', 'coverage', 'compact',
                     'fetch_stock_bars', 'fetch_crypto_bars', '_row',
                     'CACHE', 'UNIVERSE', 'REPORT', 'TRADELOG',
                     'FETCH_START', 'FETCH_END', 'COV_START',
                     'NEWS_REPORT', 'NEWS_TRADELOG', 'NEWS_TRADELOG_COV'):
            self.assertFalse(hasattr(qp, name), name)
        for name in ('build_gate_table', 'gate_check', 'fetch_news_day',
                     'score_window', 'simulate', 'summarize',
                     'write_tradelog', 'write_gatelog', 'write_qp_report',
                     'render_qp_report', 'analyze_baseline_profit',
                     'max_open_positions', 'main', 'NEWS_CACHE'):
            self.assertTrue(hasattr(qp, name), name)

    def test_external_imports_intact(self):
        # combined imports build_gate_table from quickprofit; issue20
        # uses news fetch_news_day/simulate/summarize; edgar tests use
        # news gate_check/_edgar_symbol_count.
        from backtest_walkforward_combined import build_gate_table
        self.assertIs(build_gate_table, qp.build_gate_table)
        for name in ('fetch_news_day', 'simulate', 'summarize',
                     'gate_check', '_edgar_symbol_count'):
            self.assertTrue(callable(getattr(news, name)), name)
        self.assertTrue(callable(rescore.render_report))


if __name__ == '__main__':
    unittest.main()
