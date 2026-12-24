"""Multi-market signals to Telegram. Rules must win on unseen history first. Never places trades."""
import json, math, os, sys, time, urllib.error, urllib.parse, urllib.request
from calendar import timegm
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# name, units in 1 lot, round-trip spread in price, decimals. Match units and spread to your broker.
SYMBOLS = {
    "XAU/USD": ("GOLD", 100, 0.30, 0),
    "XAG/USD": ("SILVER", 5000, 0.03, 3),
    "WTI/USD": ("OIL", 1000, 0.04, 2),
    "XBR/USD": ("BRENT", 1000, 0.04, 2),
    "BTC/USD": ("BTC", 1, 20.0, 0),
    "ETH/USD": ("ETH", 1, 2.0, 1),
    "EUR/USD": ("EURUSD", 100000, 0.00012, 5),
    "GBP/USD": ("GBPUSD", 100000, 0.00018, 5),
    "AUD/USD": ("AUDUSD", 100000, 0.00015, 5),
    "NZD/USD": ("NZDUSD", 100000, 0.0002, 5),
    "USD/JPY": ("USDJPY", 100000, 0.015, 3),
    "USD/CHF": ("USDCHF", 100000, 0.00018, 5),
    "USD/CAD": ("USDCAD", 100000, 0.0002, 5),
}
SLIP = 1.5  # spread plus half a spread of slippage is charged to every trade
STEP = {"15min": 900, "1h": 3600, "4h": 14400, "1day": 86400}
FRESH = {"15min": 900, "1h": 3600, "4h": 3600, "1day": 4 * 3600}  # a signal older than this is not sent
KIND = {"15min": "⚡ سكالب", "1h": "🕐 متوسطة", "4h": "🕓 4 ساعات", "1day": "📅 طويلة المدى"}
# The free price plan allows 800 requests a day: five markets every 15 minutes use 480 of them.
SCALP = ("XAU/USD", "BTC/USD", "EUR/USD", "GBP/USD", "USD/JPY")
MARKETS = [(m, "15min") for m in SCALP] + [(m, i) for i in ("1h", "4h", "1day") for m in SYMBOLS]
# These three failed the test but came closest. Their signals are marked as paper trades and recorded apart.
PAPER = [("XAU/USD", "1day"), ("BTC/USD", "1day"), ("USD/CHF", "1h")]
TRIAL = [(m, "15min") for m in SCALP]  # every rule runs here at the same time, on paper, to compare them
# rule: Arabic name, stop in ATR, candles until a forced exit
RULES = {
    "pullback": ("ارتداد مع الترند", 1.5, 72),
    "breakout": ("اختراق", 2.0, 120),
    "reversal": ("انعكاس من التطرف", 2.0, 72),
    "trend": ("ترند طويل", 3.0, 240),
    "opening": ("اختراق الافتتاح", 1.5, 32),  # 15-minute candles only
}
# exit: targets in R, part closed at each, whether the stop moves to entry after target 1
EXITS = {
    "thirds": ((1, 2, 3), (1 / 3, 1 / 3, 1 / 3), False),
    "guard": ((0.7, 1.5, 3), (0.5, 0.25, 0.25), True),
}
BIG = {"15min": 800, "1h": 1200, "4h": 600, "1day": 250}  # candles in the average that shows the larger trend
PAGES = {"15min": 8, "1h": 4, "4h": 4, "1day": 4}  # history for the test, in pages of 5000 candles
FOLDS = (0.4, 0.55, 0.7, 0.85, 1)  # choose on everything before each part, then judge on that part
MIN_TRADES, MIN_T, MIN_GOOD = 30, 2.5, 3  # unseen trades, strength of the profit, winning parts out of 4
MIN_HIT = 60                # percent of unseen trades that must reach target 1
LOOP = 35 * 60              # seconds one run keeps watching the 15-minute markets
NEWS_GAP = 30 * 60          # no signals this long before and after high-impact news
DAY_LOSSES = 2              # after this many losing trades, no more signals that day
WEEK_LOSS, MAX_FALL = 3, 10  # percent lost in 7 days, and from the peak, that stop new signals
MAX_OPEN = {False: 2, True: 1}  # open trades allowed: two short-term, one long-term
WEEK, ZONE = 7 * 86400, ZoneInfo("Asia/Jerusalem")
# One open trade per group, because these markets move together. Long-term trades are counted apart.
GROUPS = [("XAU/USD", "XAG/USD"), ("WTI/USD", "XBR/USD"), ("BTC/USD", "ETH/USD"),
          ("EUR/USD", "GBP/USD", "AUD/USD", "NZD/USD", "USD/JPY", "USD/CHF", "USD/CAD")]
OPENS = (ZoneInfo("Europe/London"), ZoneInfo("America/New_York"))
CRYPTO = ("BTC/USD", "ETH/USD")
STATE = Path(os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or Path(__file__).parent) / "state.json"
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
        del calls[:-8]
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
            t = timegm(time.strptime(v["datetime"][:19], "%Y-%m-%d %H:%M:%S" if ":" in v["datetime"] else "%Y-%m-%d"))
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


def opening(bars):
    """Per candle: 1 or -1 on the first close outside the range of 08:00-09:00 in London or New York, until noon."""
    out = [0] * len(bars)
    for zone in OPENS:
        today = high = low = None
        for i, (t, _, h, l, x) in enumerate(bars):
            now = datetime.fromtimestamp(t, zone)
            if now.weekday() >= 5:
                continue
            if now.hour == 8:
                new = today != now.date()
                today, high, low = now.date(), h if new else max(high, h), l if new else min(low, l)
            elif today == now.date() and high and 12 > now.hour > 8 and (x > high or low > x):
                out[i], high = (1 if x > high else -1), None
    return out


def signals(bars, rule):
    """Per candle: (side, atr) or None. Uses nothing later than that candle."""
    c = [b[4] for b in bars]
    prev = [c[0]] + c[:-1]
    e20, e50, e200 = (smooth(c, 2 / (n + 1)) for n in (20, 50, 200))
    atr = smooth([max(b[2], p) - min(b[3], p) for b, p in zip(bars, prev)], 1 / 14)
    up = smooth([max(x - p, 0) for x, p in zip(c, prev)], 1 / 14)
    dn = smooth([max(p - x, 0) for x, p in zip(c, prev)], 1 / 14)
    opens = opening(bars) if rule == "opening" else None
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
        elif rule == "opening":
            buy, sell = opens[i] > 0, 0 > opens[i]
        else:
            was = e50[i - 1] > e200[i - 1]
            buy, sell = bull and not was, was and not bull
        if (buy or sell) and atr[i] > 0:
            out[i] = (1 if buy else -1, atr[i])
    return out


def clean(symbol, interval, bars, sig):
    """Drop signals against the larger trend, in dead or wild markets, and outside London and New York hours."""
    c = [b[4] for b in bars]
    big = smooth(c, 2 / (BIG[interval] + 1))
    prev = [c[0]] + c[:-1]
    atr = smooth([max(b[2], p) - min(b[3], p) for b, p in zip(bars, prev)], 1 / 14)
    usual = smooth(atr, 1 / 200)
    hours = interval != "1day" and symbol not in CRYPTO
    out = [None] * len(sig)
    for i in range(BIG[interval], len(sig)):
        if sig[i] and sig[i][0] * (c[i] - big[i]) > 0 and 2 * usual[i] > atr[i] > 0.6 * usual[i]:
            if not hours or 20 > time.gmtime(bars[i][0]).tm_hour >= 7:
                out[i] = sig[i]
    return out


def play(bars, i, side, entry, risk, exit, limit, end):
    """Follow one trade opened at the close of candle i: (targets_hit, result_in_R, last_candle, finished).
    If a candle touches both stop and target, the stop counts first. A gap past the stop loses the full gap.
    With a guarded exit, a candle that reaches target 1 and closes beyond entry counts as stopped at entry."""
    targets, parts, guard = EXITS[exit]
    hit, r, left = 0, 0.0, 1.0
    for j in range(i + 1, end):
        _, o, h, l, x = bars[j]
        worst, best = (l, h) if side > 0 else (h, l)
        floor = 0 if guard and hit else -risk
        if floor >= side * (worst - entry):
            return hit, r + left * min(floor, side * (o - entry)) / risk, j, True
        while 3 > hit and side * (best - entry) >= targets[hit] * risk:
            r += parts[hit] * targets[hit]
            left -= parts[hit]
            hit += 1
        if hit == 3 or (guard and hit and 0 > side * (x - entry)):
            return hit, r, j, True
        if j - i >= limit:
            return hit, r + left * side * (x - entry) / risk, j, True
    return hit, r, end - 1, False


def simulate(bars, sig, cost, stop, exit, limit):
    """One trade at a time. Returns finished trades as (targets_hit, result_in_R, first, last candle)
    and the last candle's new signal."""
    trades, i, end = [], 0, len(bars)
    while end > i:
        if not sig[i]:
            i += 1
            continue
        if i == end - 1:
            return trades, sig[i]
        side, atr = sig[i]
        hit, r, last, finished = play(bars, i, side, bars[i][4], stop * atr, exit, limit, end)
        if not finished:
            return trades, None
        trades.append((hit, r - cost / (stop * atr), i, last))
        i = last + 1
    return trades, None


def summary(trades):
    """pf: money won for each unit lost. fall: deepest drop in R. streak: most losses in a row."""
    n = len(trades)
    if 2 > n:
        return {"n": n, "avg": 0.0, "t": 0.0, "hit": [0, 0, 0], "pf": 0.0, "fall": 0.0, "streak": 0}
    total = top = deepest = run = streak = 0
    for _, r, *_ in trades:
        total += r
        top = max(top, total)
        deepest = max(deepest, top - total)
        run = run + 1 if 0 > r else 0
        streak = max(streak, run)
    won = sum(r for _, r, *_ in trades if r > 0)
    avg = sum(r for _, r, *_ in trades) / n
    sd = math.sqrt(sum((r - avg) ** 2 for _, r, *_ in trades) / (n - 1))
    return {"n": n, "avg": avg, "t": avg / sd * math.sqrt(n) if sd else 0.0,
            "hit": [100 * sum(h >= k for h, *_ in trades) / n for k in (1, 2, 3)],
            "pf": won / (won - total) if won > total else 0.0, "fall": deepest, "streak": streak}


def plan_signals(symbol, interval, bars, plan):
    sig = signals(bars, plan["rule"])
    return clean(symbol, interval, bars, sig) if plan["clean"] else sig


def study(symbol, interval, bars):
    """Walk forward: at each step pick the best plan using the past only, then trade it on the next part."""
    runs, n = [], len(bars)
    for rule, (_, stop, limit) in RULES.items():
        if rule == "opening" and interval != "15min":
            continue
        raw = signals(bars, rule)
        for tidy, sig in ((False, raw), (True, clean(symbol, interval, bars, raw))):
            for exit in EXITS:
                trades = simulate(bars, sig, SYMBOLS[symbol][2] * SLIP, stop, exit, limit)[0]
                runs.append(({"rule": rule, "clean": tidy, "exit": exit}, trades))

    def best(until):
        past = [(summary([t for t in trades if until > t[3]]), plan, trades) for plan, trades in runs]
        past = [p for p in past if p[0]["n"] >= MIN_TRADES and p[0]["t"] > 0]
        return max(past, key=lambda p: p[0]["t"], default=None)

    parts = []
    for a, b in zip(FOLDS, FOLDS[1:]):
        found = best(int(n * a))
        parts.append([t for t in found[2] if int(n * b) > t[2] >= int(n * a)] if found else [])
    test, final = summary(sum(parts, [])), best(n)
    if not final:
        return {"ok": False, "test": test, "good": 0}
    good = sum(sum(t[1] for t in p) > 0 for p in parts)
    ok = test["n"] >= MIN_TRADES and test["t"] >= MIN_T and test["hit"][0] >= MIN_HIT and good >= MIN_GOOD
    return {**final[1], "ok": ok, "test": test, "good": good}


def lot_size(balance, risk_pct, distance, value):
    """Rounded down to 0.01 so the risk never exceeds the limit. 0 means the account is too small."""
    return math.floor(balance * risk_pct / 100 / (distance * value) * 100 + 1e-9) / 100


def message(symbol, interval, plan, side, atr, price, balance, risk_pct, code, until, paper=False):
    """The signal in the agreed shape, and a second message with lot, smallest balance and exit steps.
    A paper signal is one message, marked at both ends."""
    name, units, cost, d = SYMBOLS[symbol]
    cost *= SLIP
    risk = RULES[plan["rule"]][1] * atr
    value = units / price if symbol.startswith("USD/") else units  # dollars per 1.0 move of 1 lot
    lot = lot_size(balance, risk_pct, risk + cost, value)
    least = math.ceil((risk + cost) * value / risk_pct)  # balance at which 0.01 lot risks exactly risk_pct
    split = 4 if plan["exit"] == "guard" else 3
    targets = "\n".join(f"TP {price + side * k * risk:.{d}f}" for k in EXITS[plan["exit"]][0])
    size = f"LOT {lot:.2f}" if lot else f"LOT: لا تدخل، أصغر لوت يتجاوز مخاطرة {risk_pct:g}%"
    signal = f"{name} {'BUY' if side > 0 else 'SELL'} {price:.{d}f}\n\nSL {price - side * risk:.{d}f}\n\n{targets}"
    if paper:
        return (f"🧪 تجريبية، بدون مال حقيقي\n\n{signal}\n\n{code} | {KIND[interval]} | {RULES[plan['rule']][0]}\n"
                "لم تجتز الاختبار، فلا تدخلها بمال حقيقي."), ""
    return signal, (
        f"{code} | {KIND[interval]}\n{size}\n"
        f"💰 أقل محفظة: {least:,}$ (لوت 0.01 بمخاطرة {risk_pct:g}%)\n"
        f"💰 لتقسيم الأهداف: {least * split:,}$ (لوت 0.0{split})\n\n"
        f"⌛ صالحة حتى {datetime.fromtimestamp(until, ZONE):%H:%M}، "
        f"ولا تدخل إذا ابتعد السعر أكثر من {risk / 4:.{max(d, 1)}f}\n" +
        ("بعد TP الأول: أغلق النصف وانقل الستوب إلى الدخول" if split == 4 else "أغلق الثلث عند كل TP"))


def research(state):
    lines, more, missing, failed, on = [], [], [], 0, 0
    old = dict(state)
    state.clear()
    state["_"] = {**old.get("_", {}), "tested": time.time()}
    for symbol, interval in MARKETS:
        key, name = f"{symbol} {interval}", f"{SYMBOLS[symbol][0]} {interval}"
        state[key] = {"sent": old.get(key, {}).get("sent")}
        try:
            bars = fetch(symbol, interval, PAGES[interval])
            plan = study(symbol, interval, bars)
        except Exception as e:
            failed += 1
            print(key, "failed:", e, file=sys.stderr)
            missing.append(name)
            continue
        print(key, "candles", len(bars), json.dumps(plan))
        state[key]["plan"] = plan
        on += plan["ok"]
        s = plan["test"]
        mark = "✅" if plan["ok"] else "🧪" if (symbol, interval) in PAPER else "⛔"
        if mark != "⛔":
            more.append(f"{mark} {name}: معامل الربح {s['pf']:.2f} | أكبر هبوط {s['fall']:.1f}R | "
                        f"أطول خسائر متتالية {s['streak']}")
        if s["n"]:
            lines.append(f"{mark} {name}: نجاح {s['hit'][0]:.0f}% | {s['avg']:+.2f}R | "
                         f"{s['n']} صفقة | {plan['good']}/4")
        else:
            lines.append(f"⛔ {name}: لا توجد طريقة رابحة")
    STATE.write_text(json.dumps(state))
    for k in range(0, len(lines), 25):  # one Telegram message holds 4096 characters
        head = f"📊 نتيجة الاختبار: {on} من {len(MARKETS)} اجتازت\n\n" if k == 0 else ""
        telegram(head + "\n".join(lines[k:k + 25]))
    telegram("🔎 تفاصيل\n\n" + "\n".join(more) + ("\n\n⚪ بدون أسعار: " + "، ".join(missing) if missing else "") +
             f"\n\nصفقات حقيقية من ✅ فقط: نجاح {MIN_HIT}% أو أكثر، وربح واضح، و{MIN_GOOD} فترات رابحة من 4."
             "\n🧪 صفقات للمتابعة فقط، بدون مال حقيقي.")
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


def fall(trades, since):
    """Largest drop in R from the best point of the real record."""
    total = top = worst = 0
    for t in sorted((t for t in trades if t.get("closed", 0) > since and not t.get("paper")), key=lambda t: t["closed"]):
        total += t["r"]
        top = max(top, total)
        worst = max(worst, top - total)
    return worst


def blocked(symbol, interval, news, meta, risk_pct, paper=False, rule=None):
    """Why a signal must not be sent now, or None. Dollar news touches every market here."""
    now, trades = time.time(), [t for t in meta["trades"] if bool(t.get("paper")) == paper]
    for t, currency, title in news or []:
        if NEWS_GAP >= abs(t - now) and (currency == "USD" or currency in symbol):
            return f"news {currency} {title}"
    if paper:  # the money limits do not apply, only one open trade per market and rule
        mine = (symbol, interval, rule)
        busy = any(not t.get("closed") and (t["symbol"], t["interval"], t.get("rule")) == mine for t in trades)
        return "a paper trade is already open here" if busy else None
    closed = [t for t in trades if t.get("closed")]
    if fall(trades, meta.get("since", 0)) * risk_pct >= MAX_FALL:
        return "record fell too far"
    if -sum(t["r"] for t in closed if t["closed"] > now - WEEK) * risk_pct >= WEEK_LOSS:
        return "weekly loss limit"
    if sum(day(t["closed"]) == day(now) and 0 > t["r"] for t in closed) >= DAY_LOSSES:
        return "daily loss limit"
    long = interval == "1day"
    held = [t["symbol"] for t in trades if not t.get("closed") and (t["interval"] == "1day") == long]
    if len(held) >= MAX_OPEN[long]:
        return "enough open trades"
    if any(m in held for m in next(g for g in GROUPS if symbol in g)):
        return "a trade is already open in this group"
    return None


def follow(bars, symbol, interval, trades):
    """Close recorded trades that reached their end and report each result."""
    name, _, cost, d = SYMBOLS[symbol]
    cost *= SLIP
    times = [b[0] for b in bars]
    for t in trades:
        if t.get("closed") or (t["symbol"], t["interval"]) != (symbol, interval):
            continue
        tag = ("🧪 " if t.get("paper") else "") + t.get("code", "")
        if t["opened"] in times:
            hit, r, end, finished = play(bars, times.index(t["opened"]), t["side"], t["entry"], t["risk"], t["exit"],
                                         t["limit"], len(bars))
            if not finished:
                if hit and t["exit"] == "guard" and not t.get("told"):
                    todo = f"أغلق النصف وانقل الستوب إلى {t['entry']:.{d}f}"
                    telegram(f"🎯 {name} وصل TP الأول\n{tag}" + ("" if t.get("paper") else "\n" + todo))
                    t["told"] = True
                continue
        elif times[0] > t["opened"]:
            hit, r, end = 0, cost / t["risk"], len(bars) - 1  # too old to replay: counted as zero
        else:
            continue
        r -= cost / t["risk"]
        what = "🎯 كل الأهداف" if hit == 3 else f"وصل هدف {hit} ثم أُغلقت" if hit else "أُغلقت بلا هدف"
        telegram(f"{'✅' if r > 0 else '❌'} {name} {'BUY' if t['side'] > 0 else 'SELL'} {t['entry']:.{d}f}\n{tag}\n{what}\n"
                 f"النتيجة: {r:+.2f}R")
        t.update(closed=bars[end][0] + STEP[interval], hit=hit, r=r)


def record(trades, title):
    n = len(trades)
    if not n:
        return f"{title}: لا توجد صفقات مغلقة"
    return (f"{title}: {n} صفقة، ربح {sum(t['r'] > 0 for t in trades)}، خسر {sum(0 >= t['r'] for t in trades)}\n"
            f"   وصل هدف 1: {100 * sum(t['hit'] >= 1 for t in trades) / n:.0f}% | المجموع {sum(t['r'] for t in trades):+.1f}R")


def daily(meta, news):
    """Morning news and yesterday's paper result, plus the full records every Sunday. Sent once a day from 08:00."""
    now = datetime.fromtimestamp(time.time(), ZONE)
    today = now.strftime("%Y-%m-%d")
    if meta.get("brief") == today or 8 > now.hour:
        return
    events = [f"{datetime.fromtimestamp(t, ZONE):%H:%M} {c} {title}" for t, c, title in news or [] if day(t) == today]
    text = "📰 أخبار اليوم القوية\n\n" + ("⚠️ تعذّر جلب الأخبار، والفلتر متوقف الآن" if news is None else
                                       "\n".join(events) or "لا توجد أخبار قوية")
    if events:
        text += "\n\nلا إشارات قبل كل خبر وبعده بـ 30 دقيقة في الأسواق المرتبطة به."
    trial = [t for t in meta["trades"] if t.get("closed") and t.get("paper")]
    text += "\n\n" + record([t for t in trial if t["closed"] > time.time() - 86400], "🧪 تجريبي، آخر 24 ساعة")
    if now.weekday() == 6:
        text += "\n\n🧪 السكالب حسب الطريقة، منذ البداية"
        for rule in RULES:
            text += "\n" + record([t for t in trial if (t["interval"], t.get("rule")) == ("15min", rule)], RULES[rule][0])
        for title, paper in (("📒 السجل الحقيقي", False), ("🧪 السجل التجريبي", True)):
            closed = [t for t in meta["trades"] if t.get("closed") and bool(t.get("paper")) == paper]
            text += (f"\n\n{title}\n" + record([t for t in closed if t["closed"] > time.time() - WEEK], "آخر 7 أيام") +
                     "\n" + record(closed, "منذ البداية"))
    telegram(text)
    meta["brief"] = today


def plans(symbol, interval, plan):
    """What runs on this market: the tested plan if it passed or is on paper, then every rule of the trial."""
    use = plan and (plan["ok"] or ((symbol, interval) in PAPER and plan.get("rule")))
    trial = RULES if (symbol, interval) in TRIAL else ()
    return ([plan] if use else []) + [{"rule": r, "clean": True, "exit": "guard", "ok": False} for r in trial]


def expire(trades):
    """Say once that a signal is too old to enter. The recorded trade itself goes on."""
    for t in trades:
        if not (t.get("closed") or t.get("expired") or t.get("paper")) and time.time() > t.get("until", math.inf):
            telegram(f"⌛ {t['code']} انتهت مدة الدخول.\nإذا لم تدخل بعد، فلا تدخل الآن.")
            t["expired"] = True


def check(state, symbol, interval, news, balance, risk_pct):
    st, trades = state[f"{symbol} {interval}"], state["_"]["trades"]
    bars = fetch(symbol, interval)
    follow(bars, symbol, interval, trades)
    last, price, cost = bars[-1][0], bars[-1][4], SYMBOLS[symbol][2] * SLIP
    fresh, meta = FRESH[interval] > time.time() - (last + STEP[interval]), state["_"]
    sent = st["sent"] = st["sent"] if isinstance(st.get("sent"), dict) else {}
    for plan in plans(symbol, interval, st.get("plan")):
        rule, paper = plan["rule"], not plan["ok"]
        _, stop, limit = RULES[rule]
        new = simulate(bars, plan_signals(symbol, interval, bars, plan), cost, stop, plan["exit"], limit)[1]
        tag = f"{rule} {paper}"
        if not new or not fresh or sent.get(tag) == last:
            continue
        why = blocked(symbol, interval, news, meta, risk_pct, paper, rule)
        if why:
            meta["rejected"] = meta.get("rejected", [])[-199:] + [[int(time.time()), symbol, interval, why]]
        else:
            meta["count"] = meta.get("count", 0) + 1
            code = f"{symbol.replace('USD', '').strip('/')}-{meta['count']:06d}"
            until = last + STEP[interval] + FRESH[interval]
            signal, text = message(symbol, interval, plan, *new, price, balance, risk_pct, code, until, paper)
            telegram(signal)
            trades.append({"symbol": symbol, "interval": interval, "side": new[0], "entry": price, "rule": rule,
                           "risk": stop * new[1], "exit": plan["exit"], "limit": limit, "opened": last,
                           "code": code, "until": until, "paper": paper})
        sent[tag] = last
        if not why and text:
            if time.gmtime(time.time()).tm_wday >= 5 and symbol not in CRYPTO:
                text += "\n\n⚠️ السوق مغلق الآن. قارن السعر عند الافتتاح قبل الدخول"
            telegram(text + ("\n\n⚠️ لم أستطع فحص الأخبار" if news is None else ""))
        print(symbol, interval, rule, "paper" if paper else "real", "blocked: " + why if why else "sent", flush=True)


def live(state, watch=None):
    balance, risk_pct = float(os.environ.get("BALANCE") or 1000), float(os.environ.get("RISK_PERCENT") or 0.5)
    if not (balance > 0 and 100 >= risk_pct > 0):
        raise SystemExit("BALANCE must be above 0 and RISK_PERCENT between 0 and 100")
    failed = False
    if time.time() - state.get("_", {}).get("tested", 0) > WEEK:
        failed = research(state)
    meta = state["_"]
    meta["trades"] = meta.get("trades", [])[-3000:]
    news, stop_at, hour = load_news(), time.time() + (watch or LOOP), None
    while True:
        try:
            daily(meta, news)
            halted = fall(meta["trades"], meta.get("since", 0)) * risk_pct >= MAX_FALL
            if halted and not meta.get("halted"):
                telegram(f"🛑 السجل الحقيقي نزل {MAX_FALL}%. أوقفت الصفقات الجديدة.\nراجع النتائج، ثم اضغط Run workflow للاستئناف.")
            meta["halted"] = halted
            expire(meta["trades"])
        except Exception as e:
            failed = True
            print("daily failed:", e, file=sys.stderr, flush=True)
        waiting = {(t["symbol"], t["interval"]) for t in meta["trades"] if not t.get("closed")}
        active = [m for m in MARKETS if m in waiting or plans(*m, state.get(f"{m[0]} {m[1]}", {}).get("plan"))]
        for symbol, interval in active:
            this = int(time.time() // 3600)
            if interval != "15min" and hour is not None and (this == hour or (interval == "1day" and this % 2)):
                continue  # hourly markets once an hour, daily ones every second hour
            try:
                check(state, symbol, interval, news, balance, risk_pct)
            except Exception as e:
                failed = True
                print(symbol, interval, "failed:", e, file=sys.stderr, flush=True)
            STATE.write_text(json.dumps(state))
        hour = int(time.time() // 3600)
        STATE.write_text(json.dumps(state))
        if time.time() > stop_at or not any(i == "15min" for _, i in active):
            return failed  # nothing needs the 15-minute watch
        time.sleep(900 - time.time() % 900 + 15)  # just after the next 15-minute candle closes


def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def forever():
    """For a server that is always on."""
    while True:
        try:
            live(load(), 6 * 3600)
        except Exception as e:
            print("live failed:", e, file=sys.stderr, flush=True)
        time.sleep(60)


if __name__ == "__main__":
    if "forever" in sys.argv:
        forever()
    saved = load()
    if "report" in sys.argv:  # a manual run retests everything and restarts the 10% limit
        saved["_"] = {**saved.get("_", {}), "since": time.time()}
        sys.exit(research(saved))
    sys.exit(live(saved))
