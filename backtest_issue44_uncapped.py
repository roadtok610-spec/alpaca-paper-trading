#!/usr/bin/env python3
"""Issue #44 diagnostic: test removing the max-2-buys/day cap.

Ben directed Dec 7, 2026 that the buy cap should go ("buy slots should
not be maxed at 2"; "let's remove the buy cap number entirely. If the
model runs optimally, I feel it would constrain the potential of the
model") and, as project lead, left the final decision to the evidence.
The cap was never varied in testing — it was inherited from the early
sim design — so there is no evidence 2 is the right number, and the
budget ($2,000), per-position cap ($300), $150 cash floor, score bar,
and fresh-catalyst gate still bound risk if it goes.

Pre-registered design (issue #44, written before this script ran):
harness `simulate()` takes an optional `max_buys_per_day` parameter
(default = MAX_BUYS_PER_DAY = 2, so existing drivers are unchanged);
uncapped = None. Six variants, same window (Jan 2024–Dec 2026), same
adjusted cache, everything else = the published systems: D1-capped
(reproduction), D1-cap4, D1-uncapped, V-A-capped (reproduction),
V-A-cap4, V-A-uncapped. V-A = use_chand=False, skip_over_cap=True.

Pre-registered decision rule (issue #44, written before the run):
ADOPT (remove the cap from trade.py + STRATEGY.md, live via the daily
release) iff V-A-uncapped is not materially worse than V-A-capped —
realized >= capped realized − $100, PF >= capped PF − 0.05, max
drawdown no worse than 3pts. D1-uncapped is reported for context.
REJECT (keep the cap) iff V-A-uncapped fails any of those bands.
Cap-4 variants are a dose-response, not decision-driving.

The run first re-runs D1 and V-A capped and asserts both reproduce the
published numbers; if either does not, nothing is trusted and the script
exits non-zero before trusting any variant result.

Pure simulation: places NO orders, reads only the local split-adjusted
bars cache. Writes V-A + D1 trade logs and rewrites the report's
Results section — re-running replaces the section, never appends a
duplicate (helper re-review of PR #45, nit 1).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_walkforward_combined as bw
from cache_freshness import verify_or_exit

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(HERE, 'backtest-issue44-uncapped.md')

# Published numbers — reproduction targets.
D1_END = 2613.04
D1_REALIZED = 613.91
D1_BUYS = 1078
D1_TP5 = 491
VA_END = 3298.14
VA_REALIZED = 1322.04
VA_BUYS = 1029
VA_TP5 = 536

# Pre-registered ADOPT bands (issue #44): uncapped must not be
# materially worse than capped on any of these.
ADOPT_REALIZED_SLACK = 100.0   # $ of realized P&L
ADOPT_PF_SLACK = 0.05
ADOPT_DD_SLACK = 0.03           # 3 points of max drawdown


def compute_verdict(s_va, s_unc):
    """Pre-registered ADOPT rule (issue #44). Returns
    (adopt, d_real, d_pf, d_dd). max_dd is negative (a loss), so a
    WORSE drawdown is a MORE NEGATIVE number and d_dd =
    capped − uncapped is positive when worse. (Helper review of
    PR #45, Dec 7: the original d_dd = uncapped − capped had the
    sign backwards, so a 13.69pt-worse drawdown read as −13.69pts
    and passed the +3pts band — only two of three bands failed as
    written.)"""
    d_real = s_unc['realized'] - s_va['realized']
    d_pf = s_unc['pf'] - s_va['pf']
    d_dd = s_va['max_dd'] - s_unc['max_dd']  # > 0 means worse drawdown
    adopt = (d_real >= -ADOPT_REALIZED_SLACK
             and d_pf >= -ADOPT_PF_SLACK
             and d_dd <= ADOPT_DD_SLACK)
    return adopt, d_real, d_pf, d_dd


def check_reproduction(label, s, end, realized, buys, tp5):
    assert abs(s['end_val'] - end) < 0.05, \
        f"{label} end value {s['end_val']} != published {end}"
    assert abs(s['realized'] - realized) < 1.0, \
        f"{label} realized {s['realized']} != published {realized}"
    assert s['n_buys'] == buys, \
        f"{label} buys {s['n_buys']} != published {buys}"
    assert s['by_reason'].get('TP5', 0) == tp5, \
        f"{label} TP5 {s['by_reason'].get('TP5')} != published {tp5}"
    bw.log('%s reproduced: end $%.2f, realized $%.2f, %d buys — OK'
           % (label, s['end_val'], s['realized'], s['n_buys']))


def max_buys_in_a_day(res):
    counts = {}
    for e in res['events']:
        if e[2] == 'BUY':
            counts[e[0]] = counts.get(e[0], 0) + 1
    return max(counts.values()) if counts else 0


# Trade logs shipped with the report, in the order they are listed
# there — one per variant in the results table. D1 logs were missing
# from PR #45 (only the two V-A logs shipped; helper re-review of
# PR #45, nit 2) and the V-A-cap4 log was missing until issue #74
# (helper review of PR #72, nit 1).
TRADE_LOG_NAMES = (
    'backtest-issue44-d1-capped-trades.csv',
    'backtest-issue44-d1-cap4-trades.csv',
    'backtest-issue44-d1-uncapped-trades.csv',
    'backtest-issue44-va-capped-trades.csv',
    'backtest-issue44-va-cap4-trades.csv',
    'backtest-issue44-va-uncapped-trades.csv',
)


def write_trade_logs(here, logs):
    """Write [(filename, events)] trade logs via bw.write_tradelog."""
    for filename, events in logs:
        bw.write_tradelog(os.path.join(here, filename), events)


def render_results(rows, d_real, d_pf, d_dd, verdict):
    """Render the report's Results section text (ends with a blank
    line, matching the section the original driver appended)."""
    lines = []
    lines.append('## Results')
    lines.append('')
    lines.append('<!-- written by backtest_issue44_uncapped.py; re-running '
                 'replaces this section -->')
    lines.append('### Headline (full window Jan 2024 – Dec 2026; the only '
                 'difference within each family is max buys/day)')
    lines.append('')
    lines.append('| Variant | End | Realized | PF | Max DD | Buys | Win rate |')
    lines.append('|---|---:|---:|---:|---:|---:|---:|')
    for label, s in rows:
        lines.append('| %s | $%.2f | $%+.2f | %.2f | %.2f%% | %d | %.1f%% |'
                     % (label, s['end_val'], s['realized'], s['pf'],
                        s['max_dd'] * 100, s['n_buys'],
                        s['win_rate'] * 100))
    lines.append('')
    lines.append('### Verdict (pre-registered rule, issue #44)')
    lines.append('')
    lines.append('V-A-uncapped vs V-A-capped: realized Δ $%+.2f (band '
                 '−$%.0f), PF Δ %+.2f (band −%.2f), max-DD Δ %+.2fpts '
                 '(band +%.0fpts).' % (d_real, ADOPT_REALIZED_SLACK,
                                       d_pf, ADOPT_PF_SLACK,
                                       d_dd * 100, ADOPT_DD_SLACK * 100))
    lines.append('')
    lines.append('**Verdict: %s.**' % verdict)
    lines.append('')
    lines.append('Trade logs: ' + ', '.join('`%s`' % name
                                            for name in TRADE_LOG_NAMES)
                 + '. Unit tests: `tests/test_issue44_uncapped.py`.')
    lines.append('')
    return '\n'.join(lines) + '\n'


def _fence_marker(line):
    """(char, length, rest) if line opens/closes a fenced code
    block (``` or ~~~, up to 3 leading spaces), else None. A
    backtick fence's info string may not contain backticks."""
    stripped = line.lstrip(' ')
    if len(line) - len(stripped) > 3 or len(stripped) < 3:
        return None
    char = stripped[0]
    if char not in '`~':
        return None
    length = 0
    while length < len(stripped) and stripped[length] == char:
        length += 1
    if length < 3:
        return None
    rest = stripped[length:]
    if char == '`' and '`' in rest:
        return None
    return char, length, rest


def _scan_sections(existing):
    """(level-2 heading offsets, open fence at EOF or None).
    A heading inside a fenced code block is quoted text, not a
    section boundary (issue #166). Only '\n' is a line boundary
    (issue #211): str.splitlines also breaks on lone CR, VT, FF,
    NEL, LS and PS, and one of those before '## Results' inside
    a kept section would make it a boundary and drop the
    following content. The fence left open at EOF, if any, is
    returned so write_report can close it before appending
    (issue #236)."""
    starts = []
    fence = None  # (char, length) of the open fence
    pos = 0
    while pos < len(existing):
        nl = existing.find('\n', pos)
        end = len(existing) if nl == -1 else nl + 1
        line = existing[pos:end]
        marker = _fence_marker(line.rstrip('\n'))
        if fence is not None:
            if (marker and marker[0] == fence[0]
                    and marker[1] >= fence[1]
                    and not marker[2].strip()):
                fence = None
        elif marker:
            fence = (marker[0], marker[1])
        elif line.startswith('## '):
            starts.append(pos)
        pos = end
    return starts, fence


def _level2_heading_starts(existing):
    """Offsets of every level-2 heading line outside a fenced
    code block (see _scan_sections)."""
    return _scan_sections(existing)[0]


def _tail_after_results(existing, idx):
    """Return the content after the Results section starting at idx:
    every later level-2 section except stale '## Results'
    duplicates, byte-for-byte, or '' if Results is the last
    section. A further '## Results' heading is a stale duplicate
    from the old append behaviour, not an appendix, so that
    section is dropped wherever it sits — before a real appendix
    (issue #75) or after one (issue #120: the old search stopped
    at the first non-Results heading and preserved a duplicate
    sitting behind an appendix, leaving two Results sections
    stable across re-runs). Headings inside fenced code blocks
    are quoted text, not sections (issue #166): a fenced
    '## Results' in an appendix is preserved with it, and a
    fenced heading inside a dropped duplicate does not resurrect
    part of it. The one byte-level change: where a dropped
    duplicate sat between two kept sections and the earlier one
    has no trailing blank line, one blank line is inserted at
    the seam so the next heading does not join its last line."""
    starts = [s for s in _level2_heading_starts(existing) if s > idx]
    kept = []
    dropped_between = False
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(existing)
        section = existing[start:end]
        if section.split('\n', 1)[0].strip() == '## Results':
            dropped_between = bool(kept)
            continue
        if dropped_between and kept and not kept[-1].endswith('\n\n'):
            # kept[-1] is never the last section (a later heading
            # follows it), so it always ends with '\n' and one
            # more makes the blank line (issue #211 nit 3: the old
            # no-trailing-newline arm was unreachable).
            kept[-1] += '\n'
        dropped_between = False
        kept.append(section)
    return ''.join(kept)


def write_report(path, section):
    """Write the Results section into the report, replacing any
    previous Results section instead of appending a fresh one on
    every run (helper re-review of PR #45, nit 1: the old driver
    appended, so a re-run left two Results sections and the reviewer
    had to strip one before comparing). The preamble before the
    first '## Results' heading is kept byte-for-byte, as is any
    later section that starts at its own level-2 heading (e.g. an
    appendix — issue #75: the old replace path kept only
    existing[:idx] and silently deleted the tail). Preservation
    starts at that next level-2 heading, so an appendix must use a
    level-2 ('## ') heading to survive regeneration: a plain
    paragraph or a '### Appendix' after Results is part of the
    Results section and is dropped (issue #119). A stale
    duplicate '## Results' section is dropped wherever it sits,
    including after a real appendix (issue #120). Headings
    inside fenced code blocks are quoted text, not sections
    (issue #166). The Results heading must match exactly:
    '## Results extra' or an inline mention is not the Results
    section (issue #211 nit 2 — the pre-#166 substring search
    treated both as one). Only '\n' is a line boundary, and the
    file is read/written with newline='' so kept sections stay
    byte-for-byte even with lone-CR or CRLF content (issue #211
    nit 4). If the report has no Results section yet, the
    section is appended after a blank line. One exception to
    byte-for-byte: if the existing report ends inside an
    unclosed fence (a hand edit), appending would put the new
    section inside that fence, so no later run would find it
    and each re-run would append another (issue #236). The
    dangling fence is therefore closed first — same character,
    the opener's length — before the blank line and section.
    CommonMark already renders an unclosed fence as closing at
    EOF, so the existing content's rendering is unchanged; the
    closer only lets the appended section be a real section. An
    unclosed fence in a kept appendix after a real Results
    section is left alone: the new section is inserted before
    it and cannot be swallowed."""
    existing = ''
    if os.path.exists(path):
        with open(path, newline='') as f:
            existing = f.read()
    starts, open_fence = _scan_sections(existing)
    idx = -1
    for start in starts:
        if existing[start:].split('\n', 1)[0].strip() == '## Results':
            idx = start
            break
    if idx == -1:
        head = existing
        if head and not head.endswith('\n'):
            head += '\n'
        if open_fence is not None:
            head += open_fence[0] * open_fence[1] + '\n'
        if head:
            head += '\n'
        text = head + section
    else:
        tail = _tail_after_results(existing, idx)
        text = existing[:idx] + section
        if tail:
            if not text.endswith('\n'):
                text += '\n'
            if not text.endswith('\n\n'):
                text += '\n'
            text += tail
    with open(path, 'w', newline='') as f:
        f.write(text)


def main():
    verify_or_exit(bw.CACHE)
    with open(bw.CACHE) as f:
        cache = json.load(f)
    bw.log('precomputing (scores, ATR maps) ...')
    pre = bw.precompute(cache)

    bw.log('D1 capped (reproduction check) ...')
    d1 = bw.simulate(pre, bw.SIM_START, bw.SIM_END, skip_over_cap=True,
                     label='D1')
    s_d1 = bw.summarize(d1)
    check_reproduction('D1', s_d1, D1_END, D1_REALIZED, D1_BUYS, D1_TP5)

    bw.log('V-A capped (reproduction check) ...')
    va = bw.simulate(pre, bw.SIM_START, bw.SIM_END, skip_over_cap=True,
                     label='V-A no-chand', use_chand=False)
    s_va = bw.summarize(va)
    check_reproduction('V-A', s_va, VA_END, VA_REALIZED, VA_BUYS, VA_TP5)
    assert s_va['by_reason'].get('CHAND', 0) == 0, 'V-A has CHAND exits'

    variants = {}
    for label, kwargs in (
            ('D1-cap4', {'skip_over_cap': True, 'max_buys_per_day': 4}),
            ('D1-uncapped', {'skip_over_cap': True,
                             'max_buys_per_day': None}),
            ('V-A-cap4', {'skip_over_cap': True, 'use_chand': False,
                          'max_buys_per_day': 4}),
            ('V-A-uncapped', {'skip_over_cap': True, 'use_chand': False,
                              'max_buys_per_day': None})):
        bw.log('%s ...' % label)
        res = bw.simulate(pre, bw.SIM_START, bw.SIM_END,
                          label=label, **kwargs)
        variants[label] = (res, bw.summarize(res))

    # Knob checks: the cap must demonstrably bind when set and lift
    # when removed — otherwise the comparison is vacuous.
    assert max_buys_in_a_day(variants['V-A-uncapped'][0]) > \
        max_buys_in_a_day(va), \
        'uncapped V-A never bought more per day than capped V-A'
    assert max_buys_in_a_day(va) == 2, \
        'capped V-A max buys/day is not 2 — the cap never bound'
    bw.log('knob checks OK: capped V-A max %d buys/day, uncapped max %d'
           % (max_buys_in_a_day(va),
              max_buys_in_a_day(variants['V-A-uncapped'][0])))

    write_trade_logs(HERE, [
        ('backtest-issue44-d1-capped-trades.csv', d1['events']),
        ('backtest-issue44-d1-cap4-trades.csv',
         variants['D1-cap4'][0]['events']),
        ('backtest-issue44-d1-uncapped-trades.csv',
         variants['D1-uncapped'][0]['events']),
        ('backtest-issue44-va-capped-trades.csv', va['events']),
        ('backtest-issue44-va-cap4-trades.csv',
         variants['V-A-cap4'][0]['events']),
        ('backtest-issue44-va-uncapped-trades.csv',
         variants['V-A-uncapped'][0]['events']),
    ])

    # Verdict per the pre-registered rule (issue #44).
    s_unc = variants['V-A-uncapped'][1]
    adopt, d_real, d_pf, d_dd = compute_verdict(s_va, s_unc)
    verdict = 'ADOPT — remove the cap' if adopt else 'REJECT — keep the cap'

    rows = [('D1-capped', s_d1), ('D1-cap4', variants['D1-cap4'][1]),
            ('D1-uncapped', variants['D1-uncapped'][1]),
            ('V-A-capped', s_va), ('V-A-cap4', variants['V-A-cap4'][1]),
            ('V-A-uncapped', s_unc)]
    write_report(REPORT, render_results(rows, d_real, d_pf, d_dd, verdict))
    bw.log('report written to %s' % REPORT)

    for label, s in rows:
        print('%s end $%.2f realized $%.2f pf %.2f dd %.2f%% buys %d'
              % (label, s['end_val'], s['realized'], s['pf'],
                 s['max_dd'] * 100, s['n_buys']))
    print('VERDICT: %s' % verdict)


if __name__ == '__main__':
    main()
