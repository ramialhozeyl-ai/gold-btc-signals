
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from config import MAX_DAILY_SIGNALS, TIMEZONE

STATE_FILE = "signal_state.json"


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"date": None, "sent_signals": 0}

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            return json.load(file)
    except (json.JSONDecodeError, OSError):
        raise RuntimeError("Cannot safely read signal state")


def save_state(state):
    temp_file = STATE_FILE + ".tmp"

    with open(temp_file, "w", encoding="utf-8") as file:
        json.dump(state, file, indent=2)

    os.replace(temp_file, STATE_FILE)


def can_send_signal():
    now = datetime.now(ZoneInfo(TIMEZONE))
    today = now.date().isoformat()

    state = load_state()

    if state.get("date") != today:
        state = {
            "date": today,
            "sent_signals": 0
        }
        save_state(state)

    return state["sent_signals"] < MAX_DAILY_SIGNALS


def register_signal():
    state = load_state()
    today = datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()

    if state.get("date") != today:
        state = {"date": today, "sent_signals": 0}

    if state["sent_signals"] >= MAX_DAILY_SIGNALS:
        return False

    state["sent_signals"] += 1
    save_state(state)

    return True


def remaining_signals():
    state = load_state()
    today = datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()

    if state.get("date") != today:
        return MAX_DAILY_SIGNALS

    return max(0, MAX_DAILY_SIGNALS - state["sent_signals"])
