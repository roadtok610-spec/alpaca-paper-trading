"""Offline test suite for the Alpaca paper-trading bot.

Run from the repo root with the standard library only:

    python3 -m unittest discover -s tests -t .

No network, no orders, no live state.json — every test replaces the
network/state seams (trade.api, trade.snapshots, trade.load_state,
trade.save_state, analyze.shell_levels) with fakes, so the suite can run
anywhere.
"""
