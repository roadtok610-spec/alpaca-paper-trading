"""Verify the Alpaca paper account using keys the user placed in ~/TOOLS.md.

Reads the key, secret and endpoint from that file at runtime. Nothing
secret is printed, stored, or passed on the command line.
"""
import json
import re
import urllib.request

tools = open('/home/hatch/TOOLS.md').read()
key = re.search(r'^Key:\s*(\S+)', tools, re.M).group(1)
secret = re.search(r'^Secret:\s*(\S+)', tools, re.M).group(1)
endpoint = re.search(r'^endpoint:\s*(\S+)', tools, re.M).group(1).rstrip('/')

req = urllib.request.Request(
    endpoint + '/account',
    headers={'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret},
)
with urllib.request.urlopen(req, timeout=20) as resp:
    acct = json.load(resp)

for field in ('status', 'buying_power', 'cash', 'portfolio_value',
              'currency', 'pattern_day_trader', 'trading_blocked'):
    print(f'{field}: {acct.get(field)}')
