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
    return [b for b in bars if time.time() >= b[0] + HOUR]  # closed candles only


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
        if e50[i] > e200[i] and x > e20[i] >= l and x > o and 65 >= rsi >= 45:
            out[i] = (1, atr[i])
        elif e200[i] > e50[i] and h >= e20[i] > x and o > x and 55 >= rsi >= 35:
            out[i] = (-1, atr[i])
    return out


def simulate(bars, cost):
    """One trade at a time, a third closed at each target, stop never moved.
    If a candle touches both stop and target, the stop counts first.
    Returns finished trades as (targets_hit, result_in_R) and the last candle's new signal."""
    sig, trades, i = signals(bars), [], 0
    while len(bars) > i:
        if not sig[i]:
            i += 1
            continue
        if i == len(bars) - 1:
            return trades, sig[i]
        side, atr = sig[i]
        entry, risk, hit, r = bars[i][4], STOP_ATR * atr, 0, 0.0
        for j in range(i + 1, len(bars)):
            _, _, h, l, x = bars[j]
            worst, best = (l, h) if side > 0 else (h, l)
            if -risk >= side * (worst - entry):
                r -= (3 - hit) / 3
                break
            while 3 > hit and side * (best - entry) >= (hit + 1) * risk:
                hit += 1
                r += hit / 3
            if hit == 3:
                break
            if j - i >= MAX_BARS:
                r += (3 - hit) / 3 * side * (x - entry) / risk
                break
        else:
            return trades, None  # trade still open
        trades.append((hit, r - cost / risk))
        i = j + 1
    return trades, None


def summary(trades):
    n = len(trades)
    return {"n": n, "avg": sum(r for _, r in trades) / n if n else 0.0,
            "hit": [100 * sum(h >= t for h, _ in trades) / n if n else 0 for t in (1, 2, 3)]}


def passes(s):
    return s["n"] >= MIN_TRADES and s["avg"] > 0


def stats_text(s):
    return (f"السجل: {s['n']} صفقة سابقة بنفس الشروط\n"
            f"وصل هدف 1: {s['hit'][0]:.0f}% | هدف 2: {s['hit'][1]:.0f}% | هدف 3: {s['hit'][2]:.0f}%\n"
            f"متوسط النتيجة: {s['avg']:+.2f}R للصفقة")


def lot_size(balance, risk_pct, distance, contract):
    """Rounded down to 0.01 so the risk never exceeds the limit. 0 means the account is too small."""
    return math.floor(balance * risk_pct / 100 / (distance * contract) * 100 + 1e-9) / 100


def message(symbol, side, atr, price, s, balance, risk_pct):
    cfg, risk = SYMBOLS[symbol], STOP_ATR * atr
    # The stop is measured from the zone edge farthest from it, so any fill in the zone risks less.
    zone = sorted((price, price - side * ZONE_ATR * atr))
    per_lot = (risk + cfg["cost"]) * cfg["contract"]
    lot = lot_size(balance, risk_pct, risk + cfg["cost"], cfg["contract"])
    if lot:
        size = f"اللوت: {lot:.2f}\nالمخاطرة: {100 * lot * per_lot / balance:.2f}% (حوالي {lot * per_lot:.2f}$)"
    else:
        size = (f"اللوت: لا تدخل. أصغر لوت 0.01 يخاطر بـ {per_lot / balance:.1f}% "
                f"من حسابك، وحدّك {risk_pct:g}%")
    targets = "\n".join(f"هدف {k}: {price + side * k * risk:.2f}" for k in (1, 2, 3))
    return (f"{'🟢 شراء' if side > 0 else '🔴 بيع'} {cfg['name']} ({symbol})\n\n"
            f"منطقة الدخول: {zone[0]:.2f} - {zone[1]:.2f}\n"
            f"ستوب لوز: {price - side * risk:.2f}\n{targets}\n\n{size}\n\n{stats_text(s)}\n\n"
            "إشارة آلية وليست ضمانًا ولا نصيحة مالية. قارن السعر عند وسيطك قبل الدخول.")


def run(report=False):
    balance, risk_pct = float(os.environ.get("BALANCE") or 1000), float(os.environ.get("RISK_PERCENT") or 1)
    if not (balance > 0 and 100 >= risk_pct > 0):
        raise SystemExit("BALANCE must be above 0 and RISK_PERCENT between 0 and 100")
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    failed = False
    for symbol, cfg in SYMBOLS.items():
        try:
            bars = fetch(symbol)
            trades, new = simulate(bars, cfg["cost"])
            s, st = summary(trades), state.setdefault(symbol, {})
            ok = passes(s)
            if report or st.get("on") != ok:
                telegram(f"{cfg['name']}: الإشارات {'مفعّلة ✅' if ok else 'متوقفة ⛔ لأن السجل لا يثبت ربحية الشروط'}"
                         f"\n\n{stats_text(s)}")
                st["on"] = ok
            fresh = HOUR > time.time() - (bars[-1][0] + HOUR)
            if new and ok and fresh and st.get("sent") != bars[-1][0]:
                telegram(message(symbol, *new, bars[-1][4], s, balance, risk_pct))
                st["sent"] = bars[-1][0]
            STATE.write_text(json.dumps(state))
            print(symbol, "candles", len(bars), "trades", s["n"], "avg R", round(s["avg"], 3), "signal", bool(new))
        except Exception as e:
            failed = True
            print(symbol, "failed:", e, file=sys.stderr)
    return failed


if __name__ == "__main__":
    sys.exit(run(report="report" in sys.argv))
