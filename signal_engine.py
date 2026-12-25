
import pandas as pd
import numpy as np

from config import MIN_SIGNAL_SCORE


def calculate_indicators(df):
    """
    Calculate technical indicators using OHLC market data.
    Required columns: open, high, low, close.
    """

    df = df.copy()

    required = ["open", "high", "low", "close"]
    for col in required:
        if col not in df.columns:
            raise ValueError(f"Missing required column: {col}")

        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=required)

    if len(df) < 60:
        raise ValueError("At least 60 candles are required")

    close = df["close"]
    high = df["high"]
    low = df["low"]

    # Moving averages
    df["EMA20"] = close.ewm(span=20, adjust=False).mean()
    df["EMA50"] = close.ewm(span=50, adjust=False).mean()
    df["EMA200"] = close.ewm(span=200, adjust=False).mean()

    # RSI
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(
        alpha=1/14, adjust=False, min_periods=14
    ).mean()

    avg_loss = loss.ewm(
        alpha=1/14, adjust=False, min_periods=14
    ).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)
    df["RSI"] = 100 - (100 / (1 + rs))

    # MACD
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()

    df["MACD"] = ema12 - ema26
    df["MACD_SIGNAL"] = df["MACD"].ewm(
        span=9, adjust=False
    ).mean()

    # ATR
    previous_close = close.shift(1)

    tr = pd.concat([
        high - low,
        (high - previous_close).abs(),
        (low - previous_close).abs()
    ], axis=1).max(axis=1)

    df["ATR"] = tr.ewm(
        alpha=1/14, adjust=False, min_periods=14
    ).mean()

    return df.dropna()


def evaluate_signal(df):
    """
    Evaluate the latest CLOSED candle.
    Returns a candidate signal only if score >= MIN_SIGNAL_SCORE.

    Important:
    The score is a rule-based quality score,
    NOT a probability of winning.
    """

    if len(df) < 205:
        return None

    # Exclude the currently forming candle.
    data = calculate_indicators(df.iloc[:-1].copy())

    if len(data) < 2:
        return None

    current = data.iloc[-1]
    previous = data.iloc[-2]

    close = float(current["close"])
    atr = float(current["ATR"])
    rsi = float(current["RSI"])

    if not np.isfinite([close, atr, rsi]).all():
        return None

    if close <= 0 or atr <= 0:
        return None

    buy_score = 0
    sell_score = 0

    reasons = []

    # Trend confirmation
    if current["EMA20"] > current["EMA50"]:
        buy_score += 20
        reasons.append("Bullish EMA trend")

    elif current["EMA20"] < current["EMA50"]:
        sell_score += 20
        reasons.append("Bearish EMA trend")

    # Long-term trend
    if current["EMA50"] > current["EMA200"]:
        buy_score += 20
    elif current["EMA50"] < current["EMA200"]:
        sell_score += 20

    # RSI momentum
    if 50 < rsi < 70:
        buy_score += 15
    elif 30 < rsi < 50:
        sell_score += 15

    # MACD confirmation
    if current["MACD"] > current["MACD_SIGNAL"]:
        buy_score += 20
    elif current["MACD"] < current["MACD_SIGNAL"]:
        sell_score += 20

    # Price relative to EMA20
    if close > current["EMA20"]:
        buy_score += 15
    elif close < current["EMA20"]:
        sell_score += 15

    # Momentum confirmation
    if close > float(previous["close"]):
        buy_score += 10
    elif close < float(previous["close"]):
        sell_score += 10

    # Select direction
    if buy_score >= sell_score:
        direction = "BUY"
        score = buy_score
    else:
        direction = "SELL"
        score = sell_score

    # Reject weak or conflicting signals
    if score < MIN_SIGNAL_SCORE:
        return None

    if abs(buy_score - sell_score) < 15:
        return None

    # Initial ATR-based risk levels.
    # These are candidate levels, not broker-verified execution prices.
    if direction == "BUY":
        stop_loss = close - (1.5 * atr)
        tp1 = close + (1.5 * atr)
        tp2 = close + (2.5 * atr)
        tp3 = close + (3.5 * atr)

    else:
        stop_loss = close + (1.5 * atr)
        tp1 = close - (1.5 * atr)
        tp2 = close - (2.5 * atr)
        tp3 = close - (3.5 * atr)

    return {
        "direction": direction,
        "entry": round(close, 6),
        "stop_loss": round(stop_loss, 6),
        "tp1": round(tp1, 6),
        "tp2": round(tp2, 6),
        "tp3": round(tp3, 6),
        "score": int(score),
        "buy_score": int(buy_score),
        "sell_score": int(sell_score),
        "atr": round(atr, 6),
        "rsi": round(rsi, 2),
        "reasons": reasons,
        "status": "CANDIDATE_NOT_VALIDATED"
    }
