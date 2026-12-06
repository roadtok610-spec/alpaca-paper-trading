"""Fetch live snapshot prices for candidate basket symbols (Alpaca data API).

Reads keys from ~/TOOLS.md at runtime. Prints symbol, latest price and
day change only. No secrets printed.
"""
import json
import re
import urllib.request
import urllib.parse

SYMBOLS = [
    "SOFI", "INTC", "F", "PLTR", "AMD", "MU", "RBLX", "UBER", "DKNG",
    "SNAP", "NIO", "MARA", "RIOT", "TQQQ", "SOXL", "IWM", "XLF", "ARKK",
    "HOOD", "PFE", "NKE", "SBUX", "AAL", "LYFT", "SMCI", "DELL", "CSCO",
    "VZ", "T", "ABNB", "BABA", "SPXL",
]

tools = open('/home/hatch/TOOLS.md').read()
key = re.search(r'^Key:\s*(\S+)', tools, re.M).group(1)
secret = re.search(r'^Secret:\s*(\S+)', tools, re.M).group(1)

url = ('https://data.alpaca.markets/v2/stocks/snapshots?symbols='
       + urllib.parse.quote(','.join(SYMBOLS)))
req = urllib.request.Request(
    url, headers={'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret})
with urllib.request.urlopen(req, timeout=30) as resp:
    data = json.load(resp)

for sym in SYMBOLS:
    snap = data.get(sym)
    if not snap:
        print(f'{sym:6} no data')
        continue
    price = snap.get('latestTrade', {}).get('p')
    prev = snap.get('prevDailyBar', {}).get('c')
    chg = f'{(price / prev - 1) * 100:+.1f}%' if price and prev else 'n/a'
    print(f'{sym:6} ${price:>9.2f}  day {chg}')
