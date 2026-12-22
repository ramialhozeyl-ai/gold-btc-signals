"""Multi-market signals to Telegram. Rules must win on unseen history first. Never places trades."""
import json, math, os, sys, time, urllib.error, urllib.parse, urllib.request
from calendar import timegm
from pathlib import Path

# name, units in 1 lot, round-trip spread in price, decimals. Match units and spread to your broker.
SYMBOLS = {
    "XAU/USD": ("الذهب", 100, 0.30, 2),
    "XAG/USD": ("الفضة", 5000, 0.03, 3),
    "WTI/USD": ("النفط الأمريكي", 1000, 0.04, 2),
    "XBR/USD": ("نفط برنت", 1000, 0.04, 2),
    "BTC/USD": ("البيتكوين", 1, 20.0, 2),
    "ETH/USD": ("الإيثيريوم", 1, 2.0, 2),
    "EUR/USD": ("يورو/دولار", 100000, 0.00012, 5),
    "GBP/USD": ("باوند/دولار", 100000, 0.00018, 5),
    "AUD/USD": ("أسترالي/دولار", 100000, 0.00015, 5),
    "USD/JPY": ("دولار/ين", 100000, 0.015, 3),
    "USD/CHF": ("دولار/فرنك", 100000, 0.00018, 5),
    "USD/CAD": ("دولار/كندي", 100000, 0.0002, 5),
}
# rule: Arabic name, stop in ATR, candles until a forced exit
RULES = {
    "pullback": ("ارتداد مع الترند", 1.5, 72),
    "breakout": ("اختراق", 2.0, 120),
    "reversal": ("انعكاس من التطرف", 2.0, 72),
    "trend": ("ترند طويل", 3.0, 240),
}
HOUR, ZONE_ATR = 3600, 0.25
PAGES = 4                   # history for the test: 4 x 5000 hourly candles
TRAIN = 0.6                 # the rule is chosen on the first 60%, then judged on the rest
MIN_TRADES, MIN_T = 30, 2.0
STATE = Path(__file__).with_name("state.json")
calls = []


def http(url, data=None, headers=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers or {}), timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} {e.read().decode(errors='replace')[:200]}") from None


def fetch(symbol, pages=1):
    found, end = {}, None
    for page in range(pages):
        if len(calls) >= 8:  # free plan: 8 requests a minute
            time.sleep(max(0, calls[-8] + 62 - time.time()))
        calls.append(time.time())
        q = {"symbol": symbol, "interval": "1h", "outputsize": 5000, "timezone": "UTC", "order": "asc"}
        if end:
            q["end_date"] = end
        try:
            d = http("https://api.twelvedata.com/time_series?" + urllib.parse.urlencode(q),
                     headers={"Authorization": "apikey " + os.environ["TWELVEDATA_KEY"], "User-Agent": "signals-bot"})
            if "values" not in d:
                raise RuntimeError(d.get("message", "no data"))
        except RuntimeError:
            if page:
                break  # no older history: use what we have
            raise
        for v in d["values"]:
            t = timegm(time.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S"))
            found[t] = (t, *(float(v[k]) for k in ("open", "high", "low", "close")))
        end = d["values"][0]["datetime"]
        if 5000 > len(d["values"]):
            break
    return [found[t] for t in sorted(found) if time.time() >= t + HOUR]  # closed candles only


def telegram(text):
    http(f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage",
         {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text})


def smooth(xs, alpha):
    out = [xs[0]]
    for x in xs[1:]:
        out.append(out[-1] + alpha * (x - out[-1]))
    return out


def signals(bars, rule):
    """Per candle: (side, atr) or None. Uses nothing later than that candle."""
    c = [b[4] for b in bars]
    prev = [c[0]] + c[:-1]
    e20, e50, e200 = (smooth(c, 2 / (n + 1)) for n in (20, 50, 200))
    atr = smooth([max(b[2], p) - min(b[3], p) for b, p in zip(bars, prev)], 1 / 14)
    up = smooth([max(x - p, 0) for x, p in zip(c, prev)], 1 / 14)
    dn = smooth([max(p - x, 0) for x, p in zip(c, prev)], 1 / 14)
    out = [None] * len(bars)
    for i in range(250, len(bars)):
        _, o, h, l, x = bars[i]
        rsi = 100 * up[i] / (up[i] + dn[i]) if up[i] + dn[i] else 50
        bull, buy, sell = e50[i] > e200[i], False, False
        if rule == "pullback":
            buy = bull and x > e20[i] >= l and x > o and 65 >= rsi >= 45
            sell = not bull and h >= e20[i] > x and o > x and 55 >= rsi >= 35
        elif rule == "breakout":
            buy = bull and x > max(b[2] for b in bars[i - 48:i])
            sell = not bull and min(b[3] for b in bars[i - 48:i]) > x
        elif rule == "reversal":
            last = c[i - 19:i + 1]
            mid = sum(last) / 20
            sd = math.sqrt(sum((v - mid) ** 2 for v in last) / 20)
            buy = mid - 2 * sd > x and 30 > rsi
            sell = x > mid + 2 * sd and rsi > 70
        else:
            was = e50[i - 1] > e200[i - 1]
            buy, sell = bull and not was, was and not bull
        if (buy or sell) and atr[i] > 0:
            out[i] = (1 if buy else -1, atr[i])
    return out


def simulate(bars, sig, cost, stop, limit, start=0, end=None):
    """One trade at a time, a third closed at each target, stop never moved.
    If a candle touches both stop and target, the stop counts first. A gap past the stop loses the full gap.
    Returns finished trades as (targets_hit, result_in_R) and the last candle's new signal."""
    end, trades, i = end or len(bars), [], start
    while end > i:
        if not sig[i]:
            i += 1
            continue
        if i == end - 1:
            return trades, sig[i]
        side, atr = sig[i]
        entry, risk, hit, r = bars[i][4], stop * atr, 0, 0.0
        for j in range(i + 1, end):
            _, o, h, l, x = bars[j]
            worst, best = (l, h) if side > 0 else (h, l)
            if -risk >= side * (worst - entry):
                r -= (3 - hit) / 3 * max(1, side * (entry - o) / risk)
                break
            while 3 > hit and side * (best - entry) >= (hit + 1) * risk:
                hit += 1
                r += hit / 3
            if hit == 3:
                break
            if j - i >= limit:
                r += (3 - hit) / 3 * side * (x - entry) / risk
                break
        else:
            return trades, None  # trade still open
        trades.append((hit, r - cost / risk))
        i = j + 1
    return trades, None


def summary(trades):
    n = len(trades)
    if 2 > n:
        return {"n": n, "avg": 0.0, "t": 0.0, "hit": [0, 0, 0]}
    avg = sum(r for _, r in trades) / n
    sd = math.sqrt(sum((r - avg) ** 2 for _, r in trades) / (n - 1))
    return {"n": n, "avg": avg, "t": avg / sd * math.sqrt(n) if sd else 0.0,
            "hit": [100 * sum(h >= k for h, _ in trades) / n for k in (1, 2, 3)]}


def study(bars, cost):
    """Pick the best rule on the older candles, then judge that one rule on the newer ones."""
    cut, best = int(len(bars) * TRAIN), None
    for rule, (_, stop, limit) in RULES.items():
        sig = signals(bars, rule)
        train = summary(simulate(bars, sig, cost, stop, limit, 0, cut)[0])
        if train["n"] >= MIN_TRADES and (best is None or train["t"] > best[1]["t"]):
            best = (rule, train, sig)
    if best is None:
        return None
    rule, train, sig = best
    test = summary(simulate(bars, sig, cost, *RULES[rule][1:], cut)[0])
    ok = train["avg"] > 0 and test["n"] >= MIN_TRADES and test["avg"] > 0 and test["t"] >= MIN_T
    return {"rule": rule, "train": train["avg"], "test": test, "ok": ok}


def lot_size(balance, risk_pct, distance, value):
    """Rounded down to 0.01 so the risk never exceeds the limit. 0 means the account is too small."""
    return math.floor(balance * risk_pct / 100 / (distance * value) * 100 + 1e-9) / 100


def message(symbol, plan, side, atr, price, balance, risk_pct):
    name, units, cost, d = SYMBOLS[symbol]
    title, stop, _ = RULES[plan["rule"]]
    risk, s = stop * atr, plan["test"]
    # The stop is measured from the zone edge farthest from it, so any fill in the zone risks less.
    zone = sorted((price, price - side * ZONE_ATR * atr))
    value = units / price if symbol.startswith("USD/") else units  # dollars per 1.0 move of 1 lot
    per_lot = (risk + cost) * value
    lot = lot_size(balance, risk_pct, risk + cost, value)
    if lot:
        size = f"اللوت: {lot:.2f}\nالمخاطرة: {100 * lot * per_lot / balance:.2f}% (حوالي {lot * per_lot:.2f}$)"
    else:
        size = (f"اللوت: لا تدخل. أصغر لوت 0.01 يخاطر بـ {per_lot / balance:.1f}% "
                f"من حسابك، وحدّك {risk_pct:g}%")
    targets = "\n".join(f"هدف {k}: {price + side * k * risk:.{d}f}" for k in (1, 2, 3))
    return (f"{'🟢 شراء' if side > 0 else '🔴 بيع'} {name} ({symbol})\nالطريقة: {title}\n\n"
            f"منطقة الدخول: {zone[0]:.{d}f} - {zone[1]:.{d}f}\n"
            f"ستوب لوز: {price - side * risk:.{d}f}\n{targets}\n\n{size}\n\n"
            f"السجل الذي لم تره الطريقة: {s['n']} صفقة، متوسط {s['avg']:+.2f}R\n"
            f"وصل هدف 1: {s['hit'][0]:.0f}% | هدف 2: {s['hit'][1]:.0f}% | هدف 3: {s['hit'][2]:.0f}%\n\n"
            "إشارة آلية وليست ضمانًا ولا نصيحة مالية. قارن السعر عند وسيطك قبل الدخول.")


def research(state):
    lines, failed = [], 0
    for symbol, (name, _, cost, _) in SYMBOLS.items():
        old = state.get(symbol, {})
        state[symbol] = {"sent": old.get("sent")}
        try:
            bars = fetch(symbol, PAGES)
            plan = study(bars, cost)
        except Exception as e:
            failed += 1
            print(symbol, "failed:", e, file=sys.stderr)
            lines.append(f"⚪ {name}: تعذّر جلب الأسعار")
            continue
        print(symbol, "candles", len(bars), json.dumps(plan))
        if not plan:
            lines.append(f"⚪ {name}: السجل قصير")
            continue
        state[symbol]["plan"] = plan
        s = plan["test"]
        lines.append(f"{'✅' if plan['ok'] else '⛔'} {name}: {RULES[plan['rule']][0]}\n"
                     f"   الاختيار {plan['train']:+.2f}R | التحقق {s['avg']:+.2f}R ({s['n']} صفقة)")
    STATE.write_text(json.dumps(state))
    on = sum(bool(v.get("plan", {}).get("ok")) for v in state.values())
    telegram(f"📊 نتيجة الاختبار: {on} من {len(SYMBOLS)} اجتازت\n\n" + "\n".join(lines) +
             "\n\nالإشارات تصل من ✅ فقط. النجاح في السجل لا يضمن المستقبل.")
    return failed == len(SYMBOLS)


def live(state):
    balance, risk_pct = float(os.environ.get("BALANCE") or 1000), float(os.environ.get("RISK_PERCENT") or 1)
    if not (balance > 0 and 100 >= risk_pct > 0):
        raise SystemExit("BALANCE must be above 0 and RISK_PERCENT between 0 and 100")
    failed = False
    for symbol, (_, _, cost, _) in SYMBOLS.items():
        st = state.get(symbol, {})
        plan = st.get("plan")
        if not plan or not plan["ok"]:
            continue
        try:
            bars = fetch(symbol)
            _, stop, limit = RULES[plan["rule"]]
            new = simulate(bars, signals(bars, plan["rule"]), cost, stop, limit)[1]
            last = bars[-1][0]
            fresh = HOUR > time.time() - (last + HOUR)
            if new and fresh and st.get("sent") != last:
                telegram(message(symbol, plan, *new, bars[-1][4], balance, risk_pct))
                st["sent"] = last
                STATE.write_text(json.dumps(state))
            print(symbol, "signal", bool(new))
        except Exception as e:
            failed = True
            print(symbol, "failed:", e, file=sys.stderr)
    return failed


if __name__ == "__main__":
    saved = json.loads(STATE.read_text()) if STATE.exists() else {}
    sys.exit(research(saved) if "report" in sys.argv else live(saved))
