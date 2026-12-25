import os

# Rami Trading Signals Pro Configuration

SCAN_INTERVAL_MINUTES = 5

MAX_DAILY_SIGNALS = 8

MIN_SIGNAL_SCORE = 80

TIMEZONE = "Asia/Jerusalem"

ENABLED_MARKETS = [
    "XAU/USD",
    "XAG/USD",
    "WTI/USD",
    "BTC/USD",
    "ETH/USD",
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "USD/CHF",
    "USD/CAD",
    "AUD/USD",
    "NZD/USD",
]

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

TWELVE_DATA_API_KEY = os.getenv("TWELVE_DATA_API_KEY")

AUTO_TRADE_ENABLED = False
