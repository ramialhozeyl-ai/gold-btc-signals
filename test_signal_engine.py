
import unittest
import numpy as np
import pandas as pd

from signal_engine import calculate_indicators, evaluate_signal
from config import MIN_SIGNAL_SCORE


def create_market_data(direction="up", candles=300):
    np.random.seed(42)

    if direction == "up":
        changes = np.random.normal(0.08, 0.12, candles)
    else:
        changes = np.random.normal(-0.08, 0.12, candles)

    close = 2000 + np.cumsum(changes)

    if direction == "down":
        close = 2000 + np.cumsum(changes)

    open_prices = np.concatenate([[close[0]], close[:-1]])

    high = np.maximum(open_prices, close) + 0.15
    low = np.minimum(open_prices, close) - 0.15

    return pd.DataFrame({
        "open": open_prices,
        "high": high,
        "low": low,
        "close": close
    })


class TestSignalEngine(unittest.TestCase):

    def test_indicator_calculation(self):
        df = create_market_data()

        result = calculate_indicators(df)

        required = [
            "EMA20",
            "EMA50",
            "EMA200",
            "RSI",
            "MACD",
            "MACD_SIGNAL",
            "ATR"
        ]

        for column in required:
            self.assertIn(column, result.columns)

        self.assertFalse(
            result[required].iloc[-1].isna().any()
        )

    def test_insufficient_data(self):
        df = create_market_data(candles=100)

        result = evaluate_signal(df)

        self.assertIsNone(result)

    def test_signal_structure(self):
        df = create_market_data("up")

        result = evaluate_signal(df)

        if result is not None:
            required = [
                "direction",
                "entry",
                "stop_loss",
                "tp1",
                "tp2",
                "tp3",
                "score",
                "status"
            ]

            for key in required:
                self.assertIn(key, result)

            self.assertIn(
                result["direction"],
                ["BUY", "SELL"]
            )

            self.assertGreaterEqual(
                result["score"],
                MIN_SIGNAL_SCORE
            )

    def test_buy_levels(self):
        df = create_market_data("up")

        result = evaluate_signal(df)

        if result and result["direction"] == "BUY":
            self.assertLess(
                result["stop_loss"],
                result["entry"]
            )

            self.assertGreater(result["tp1"], result["entry"])
            self.assertGreater(result["tp2"], result["tp1"])
            self.assertGreater(result["tp3"], result["tp2"])

    def test_sell_levels(self):
        df = create_market_data("down")

        result = evaluate_signal(df)

        if result and result["direction"] == "SELL":
            self.assertGreater(
                result["stop_loss"],
                result["entry"]
            )

            self.assertLess(result["tp1"], result["entry"])
            self.assertLess(result["tp2"], result["tp1"])
            self.assertLess(result["tp3"], result["tp2"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
