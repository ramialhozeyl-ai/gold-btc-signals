"""Rule-based gold and Bitcoin signals to Telegram. It never places trades."""
import json, math, os, sys, time, urllib.parse, urllib.request
from calendar import timegm
from pathlib import Path

# contract = units in 1 lot, cost = round-trip spread in dollars. Match both to your broker.
SYMBOLS = {
    "XAU/USD": {"name": "الذهب", "contract": 100, "cost": 0.30},
    "BTC/USD": {"name": "البيتكوين", "contract": 1, "cost": 20.0},
}
HOUR = 3600
STOP_ATR, ZONE_ATR = 1.5, 0.25
MAX_BARS = 72      # a trade still open after this many candles is closed at market
MIN_TRADES = 20    # below this the history proves nothing, so no signals are sent
STATE = Path(__file__).with_name("state.json")


def http(url, data=None, headers=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    with urllib.request.urlopen(urllib.request.Request(url, body, headers or {}), timeout=30) as r:
        return json.load(r)


def fetch(symbol):
    q = urllib.parse.urlencode({"symbol": symbol, "interval": "1h", "outputsize": 5000,
                                "timezone": "UTC", "order": "asc"})
    d = http("https://api.twelvedata.com/time_series?" + q,
             headers={"Authorization": "apikey " + os.environ["TWELVEDATA_KEY"], "User-Agent": "signals-bot"})
    if "values" not in d:
        raise RuntimeError(f"{symbol}: {d.get('message', 'no data')}")
    bars = [(timegm(time.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S")),
             *(float(v[k]) for k in ("open", "high", "low", "close"))) for v in d["values"]]
    return [b for b in bars if b[0] + HOUR <= time.time()]  # closed candles only


def telegram(text):
    http(f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage",
         {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text})


def smooth(xs, alpha):
    out = [xs[0]]
    for x in xs[1:]:
        out.append(out[-1] + alpha * (x - out[-1]))
    return out


def signals(bars):
    """Per candle: (side, atr) or None. Uses nothing later than that candle."""
    c = [b[4] for b in bars]
    e20, e50, e200 = (smooth(c, 2 / (n + 1)) for n in (20, 50, 200))
    prev = [c[0]] + c[:-1]
    atr = smooth([max(b[2], p) - min(b[3], p) for b, p in zip(bars, prev)], 1 / 14)
    up = smooth([max(x - p, 0) for x, p in zip(c, prev)], 1 / 14)
    dn = smooth([max(p - x, 0) for x, p in zip(c, prev)], 1 / 14)
    out = [None] * len(bars)
    for i in range(250, len(bars)):
        _, o, h, l, x = bars[i]
        rsi = 100 * up[i] / (up[i] + dn[i]) if up[i] + dn[i] else 50
        if e50[i] > e200[i] and l <= e20[i] < x and x > o and 45 <= rsi <= 65:
            out[i] = (1, atr[i])
        elif e50[i] < e200[i] and h >= e20[i] > x and x < o and 35 <= rsi <= 55:
            out[i] = (-1, atr[i])
    return out


def simulate(bars, cost):
    """One trade at a time, a third closed at each target, stop never moved.
    If a candle touches both stop and target, the stop counts first.
    Returns finished trades as (targets_hit, result_in_R) and the last candle's new signal."""
    sig, trades, i = signals(bars), [], 0
    while i
