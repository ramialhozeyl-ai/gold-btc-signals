"""Multi-market signals to Telegram. Rules must win on unseen history first. Never places trades."""
import json, math, os, sys, time, urllib.error, urllib.parse, urllib.request
from calendar import timegm
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# name, units in 1 lot, round-trip spread in price, decimals. Match units and spread to your broker.
SYMBOLS = {
    "XAU/USD": ("GOLD", 100, 0.30, 1),
    "XAG/USD": ("SILVER", 5000, 0.03, 3),
    "WTI/USD": ("OIL", 1000, 0.04, 2),
    "XBR/USD": ("BRENT", 1000, 0.04, 2),
    "BTC/USD": ("BTC", 1, 20.0, 0),
    "ETH/USD": ("ETH", 1, 2.0, 1),
    "EUR/USD": ("EURUSD", 100000, 0.00012, 5),
    "GBP/USD": ("GBPUSD", 100000, 0.00018, 5),
    "AUD/USD": ("AUDUSD", 100000, 0.00015, 5),
    "USD/JPY": ("USDJPY", 100000, 0.015, 3),
    "USD/CHF": ("USDCHF", 100000, 0.00018, 5),
    "USD/CAD": ("USDCAD", 100000, 0.0002, 5),
}
STEP = {"5min": 300, "1h": 3600}
# The free price plan (800 requests a day) covers two markets every 5 minutes, not more.
MARKETS = [("XAU/USD", "5min"), ("BTC/USD", "5min")] + [(m, "1h") for m in SYMBOLS]
# rule: Arabic name, stop in ATR, candles until a forced exit
RULES = {
    "pullback": ("ارتداد مع الترند", 1.5, 72),
    "breakout": ("اختراق", 2.0, 120),
    "reversal": ("انعكاس من التطرف", 2.0, 72),
    "trend": ("ترند طويل", 3.0, 240),
}
PAGES = 4                   # history for the test: 4 x 5000 candles
TRAIN = 0.6                 # the rule is chosen on the first 60%, then judged on the rest
MIN_TRADES, MIN_T = 30, 2.0
MIN_HIT = 60                # percent of unseen trades that must reach target 1
LOOP = 50 * 60              # seconds one run keeps watching the 5-minute markets
NEWS_GAP = 30 * 60          # no signals this long before and after high-impact news
DAY_LOSSES = 2              # after this many losing trades, no more signals that day
WEEK, ZONE = 7 * 86400, ZoneInfo("Asia/Jerusalem")
# One open trade per group, because these markets move together.
GROUPS = [("XAU/USD", "XAG/USD"), ("WTI/USD", "XBR/USD"), ("BTC/USD", "ETH/USD"),
          ("EUR/USD", "GBP/USD", "AUD/USD", "USD/JPY", "USD/CHF", "USD/CAD")]
STATE = Path(__file__).with_name("state.json")
calls = []


def http(url, data=None, headers=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers or {}), timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} {e.read().decode(errors='replace')[:200]}") from None


def fetch(symbol, interval, pages=1):
    found, end = {}, None
    for page in range(pages):
        if len(calls) >= 8:  # free plan: 8 requests a minute
            time.sleep(max(0, calls[-8] + 62 - time.time()))
        calls.append(time.time())
        q = {"symbol": symbol, "interval": interval, "outputsize": 5000, "timezone": "UTC", "order": "asc"}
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
    return [found[t] for t in sorted(found) if time.time() >= t + STEP[interval]]  # closed candles only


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


def play(bars, i, side, entry, risk, limit, end):
    """Follow one trade opened at the close of candle i: (targets_hit, result_in_R, last_candle) or None if open.
    A third closes at each target and the stop never moves. If a candle touches both stop and target,
    the stop counts first. A gap past the stop loses the full gap."""
    hit, r = 0, 0.0
    for j in range(i + 1, end):
        _, o, h, l, x = bars[j]
        worst, best = (l, h) if side > 0 else (h, l)
        if -risk >= side * (worst - entry):
            return hit, r - (3 - hit) / 3 * max(1, side * (entry - o) / risk), j
        while 3 > hit and side * (best - entry) >= (hit + 1) * risk:
            hit += 1
            r += hit / 3
        if hit == 3:
            return hit, r, j
        if j - i >= limit:
            return hit, r + (3 - hit) / 3 * side * (x - entry) / risk, j
    return None


def simulate(bars, sig, cost, stop, limit, start=0, end=None):
    """One trade at a time. Returns finished trades as (targets_hit, result_in_R) and the last candle's new signal."""
    end, trades, i = end or len(bars), [], start
    while end > i:
        if not sig[i]:
            i += 1
            continue
        if i == end - 1:
            return trades, sig[i]
        side, atr = sig[i]
        done = play(bars, i, side, bars[i][4], stop * atr, limit, end)
        if not done:
            return trades, None  # trade still open
        trades.append((done[0], done[1] - cost / (stop * atr)))
        i = done[2] + 1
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
    ok = ok and test["hit"][0] >= MIN_HIT
    return {"rule": rule, "train": train["avg"], "test": test, "ok": ok}


def lot_size(balance, risk_pct, distance, value):
    """Rounded down to 0.01 so the risk never exceeds the limit. 0 means the account is too small."""
    return math.floor(balance * risk_pct / 100 / (distance * value) * 100 + 1e-9) / 100


def message(symbol, plan, side, atr, price, balance, risk_pct):
    name, units, cost, d = SYMBOLS[symbol]
    risk = RULES[plan["rule"]][1] * atr
    value = units / price if symbol.startswith("USD/") else units  # dollars per 1.0 move of 1 lot
    lot = lot_size(balance, risk_pct, risk + cost, value)
    targets = "\n".join(f"TP {price + side * k * risk:.{d}f}" for k in (1, 2, 3))
    size = f"LOT {lot:.2f}" if lot else f"LOT: لا تدخل، أصغر لوت يتجاوز مخاطرة {risk_pct:g}%"
    return (f"{name} {'BUY' if side > 0 else 'SELL'} {price:.{d}f}\n\n"
            f"SL {price - side * risk:.{d}f}\n\n{targets}\n\n{size}")


def research(state):
    lines, failed, on = [], 0, 0
    old = dict(state)
    state.clear()
    state["_"] = {**old.get("_", {}), "tested": time.time()}
    for symbol, interval in MARKETS:
        key, name = f"{symbol} {interval}", f"{SYMBOLS[symbol][0]} {interval}"
        state[key] = {"sent": old.get(key, {}).get("sent")}
        try:
            bars = fetch(symbol, interval, PAGES)
            plan = study(bars, SYMBOLS[symbol][2])
        except Exception as e:
            failed += 1
            print(key, "failed:", e, file=sys.stderr)
            lines.append(f"⚪ {name}: تعذّر جلب الأسعار")
            continue
        print(key, "candles", len(bars), json.dumps(plan))
        if not plan:
            lines.append(f"⚪ {name}: السجل قصير")
            continue
        state[key]["plan"] = plan
        on += plan["ok"]
        s = plan["test"]
        lines.append(f"{'✅' if plan['ok'] else '⛔'} {name}: {RULES[plan['rule']][0]}\n"
                     f"   نجاح {s['hit'][0]:.0f}% | متوسط {s['avg']:+.2f}R | {s['n']} صفقة")
    STATE.write_text(json.dumps(state))
    telegram(f"📊 نتيجة الاختبار: {on} من {len(MARKETS)} اجتازت\n\n" + "\n".join(lines) +
             f"\n\nالإشارات تصل من ✅ فقط: نجاح {MIN_HIT}% أو أكثر مع ربح واضح.")
    return failed == len(MARKETS)


def day(t):
    return datetime.fromtimestamp(t, ZONE).strftime("%Y-%m-%d")


def load_news():
    """This week's high-impact events as (time, currency, title), or None when the calendar is unreachable."""
    try:
        rows = http("https://nfs.faireconomy.media/ff_calendar_thisweek.json", headers={"User-Agent": "signals-bot"})
        return sorted((datetime.fromisoformat(e["date"]).timestamp(), e["country"], e["title"])
                      for e in rows if e["impact"] == "High")
    except Exception as e:
        print("news failed:", e, file=sys.stderr, flush=True)
        return None


def blocked(symbol, news, trades):
    """Why a signal must not be sent now, or None. Dollar news touches every market here."""
    now = time.time()
    for t, currency, title in news or []:
        if NEWS_GAP >= abs(t - now) and (currency == "USD" or currency in symbol):
            return f"news {currency} {title}"
    if sum(day(t["closed"]) == day(now) and 0 > t["r"] for t in trades if t.get("closed")) >= DAY_LOSSES:
        return "daily loss limit"
    group = next(g for g in GROUPS if symbol in g)
    if any(t["symbol"] in group and not t.get("closed") for t in trades):
        return "a trade is already open in this group"
    return None


def follow(bars, symbol, interval, trades):
    """Close recorded trades that reached their end and report each result."""
    name, _, cost, d = SYMBOLS[symbol]
    times = [b[0] for b in bars]
    for t in trades:
        if t.get("closed") or (t["symbol"], t["interval"]) != (symbol, interval):
            continue
        if t["opened"] in times:
            done = play(bars, times.index(t["opened"]), t["side"], t["entry"], t["risk"], t["limit"], len(bars))
            if not done:
                continue
            hit, r, end = done
        elif times[0] > t["opened"]:
            hit, r, end = 0, cost / t["risk"], len(bars) - 1  # too old to replay: counted as zero
        else:
            continue
        r -= cost / t["risk"]
        what = "🎯 كل الأهداف" if hit == 3 else f"وصل هدف {hit} ثم أُغلقت" if hit else "أُغلقت بلا هدف"
        telegram(f"{'✅' if r > 0 else '❌'} {name} {'BUY' if t['side'] > 0 else 'SELL'} {t['entry']:.{d}f}\n{what}\n"
                 f"النتيجة: {r:+.2f}R")
        t.update(closed=bars[end][0] + STEP[interval], hit=hit, r=r)


def record(trades, title):
    n = len(trades)
    if not n:
        return f"{title}: لا توجد صفقات مغلقة"
    return (f"{title}: {n} صفقة، ربح {sum(t['r'] > 0 for t in trades)}، خسر {sum(0 >= t['r'] for t in trades)}\n"
            f"   وصل هدف 1: {100 * sum(t['hit'] >= 1 for t in trades) / n:.0f}% | المجموع {sum(t['r'] for t in trades):+.1f}R")


def daily(meta, news):
    """Morning news list, plus the real record every Sunday. Sent once a day from 08:00."""
    now = datetime.fromtimestamp(time.time(), ZONE)
    today = now.strftime("%Y-%m-%d")
    if meta.get("brief") == today or 8 > now.hour:
        return
    events = [f"{datetime.fromtimestamp(t, ZONE):%H:%M} {c} {title}" for t, c, title in news or [] if day(t) == today]
    text = "📰 أخبار اليوم القوية\n\n" + ("⚠️ تعذّر جلب الأخبار، والفلتر متوقف الآن" if news is None else
                                       "\n".join(events) or "لا توجد أخبار قوية")
    if events:
        text += "\n\nلا إشارات قبل كل خبر وبعده بـ 30 دقيقة في الأسواق المرتبطة به."
    if now.weekday() == 6:
        closed = [t for t in meta["trades"] if t.get("closed")]
        text += ("\n\n📒 السجل الحقيقي\n" + record([t for t in closed if t["closed"] > time.time() - WEEK], "آخر 7 أيام") +
                 "\n" + record(closed, "منذ البداية"))
    telegram(text)
    meta["brief"] = today


def check(state, symbol, interval, news, balance, risk_pct):
    st, trades = state[f"{symbol} {interval}"], state["_"]["trades"]
    bars = fetch(symbol, interval)
    follow(bars, symbol, interval, trades)
    plan, cost, step = st.get("plan"), SYMBOLS[symbol][2], STEP[interval]
    if not plan or not plan["ok"]:
        return  # only here to finish an open trade
    _, stop, limit = RULES[plan["rule"]]
    new = simulate(bars, signals(bars, plan["rule"]), cost, stop, limit)[1]
    last, price = bars[-1][0], bars[-1][4]
    fresh = max(step, 600) > time.time() - (last + step)
    why = None
    if new and fresh and st.get("sent") != last:
        why = blocked(symbol, news, trades)
        if not why:
            text = message(symbol, plan, *new, price, balance, risk_pct)
            telegram(text + ("\n\n⚠️ لم أستطع فحص الأخبار" if news is None else ""))
            trades.append({"symbol": symbol, "interval": interval, "side": new[0], "entry": price,
                           "risk": stop * new[1], "limit": limit, "opened": last})
        st["sent"] = last
    print(symbol, interval, "signal", bool(new), "blocked:" if why else "", why or "", flush=True)


def live(state):
    balance, risk_pct = float(os.environ.get("BALANCE") or 1000), float(os.environ.get("RISK_PERCENT") or 1)
    if not (balance > 0 and 100 >= risk_pct > 0):
        raise SystemExit("BALANCE must be above 0 and RISK_PERCENT between 0 and 100")
    failed = False
    if time.time() - state.get("_", {}).get("tested", 0) > WEEK:
        failed = research(state)
    meta = state["_"]
    meta["trades"] = meta.get("trades", [])[-500:]
    news, stop_at, hour = load_news(), time.time() + LOOP, None
    while True:
        try:
            daily(meta, news)
        except Exception as e:
            failed = True
            print("daily failed:", e, file=sys.stderr, flush=True)
        waiting = {(t["symbol"], t["interval"]) for t in meta["trades"] if not t.get("closed")}
        active = [m for m in MARKETS if m in waiting or state.get(f"{m[0]} {m[1]}", {}).get("plan", {}).get("ok")]
        for symbol, interval in active:
            if interval == "1h" and hour == int(time.time() // 3600):
                continue  # this hourly candle was already checked
            try:
                check(state, symbol, interval, news, balance, risk_pct)
            except Exception as e:
                failed = True
                print(symbol, interval, "failed:", e, file=sys.stderr, flush=True)
            STATE.write_text(json.dumps(state))
        hour = int(time.time() // 3600)
        STATE.write_text(json.dumps(state))
        if time.time() > stop_at or not any(i == "5min" for _, i in active):
            return failed  # nothing needs the 5-minute watch
        time.sleep(300 - time.time() % 300 + 15)  # just after the next 5-minute candle closes


if __name__ == "__main__":
    saved = json.loads(STATE.read_text()) if STATE.exists() else {}
    sys.exit(research(saved) if "report" in sys.argv else live(saved))
