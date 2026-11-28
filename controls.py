"""
Shared settings written by the dashboard controller and read by the bot.

bot_controls.json (next to the scripts) holds:
    "markets": {category: true/false}   which bet categories the bot may place
    "run":     true/false               false = the bot shuts itself down (like Ctrl+C)
    "stakes":  {category: naira}        stake per bet for each category (default 100)
    "filters": {key: value}             ONLY the filters changed from their defaults (see FILTER_SPECS)
    "token":   random string            the dashboard must send it to change anything

Default (no file): every category ON, run = True.
"""

import json
import os
import secrets
import threading
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONTROLS_FILE = os.path.join(SCRIPT_DIR, "bot_controls.json")

# key, label, sport, line colour on the charts
CATEGORIES = [
    {
        "key": "bb_moneyline",
        "label": "Basketball Moneyline",
        "short": "BB Moneyline",
        "sport": "basketball",
        "color": "#ff9100",
    },
    {
        "key": "bb_spread",
        "label": "Basketball Spreads",
        "short": "BB Spreads",
        "sport": "basketball",
        "color": "#ffd600",
    },
    {
        "key": "bb_over",
        "label": "Basketball Overs",
        "short": "BB Overs",
        "sport": "basketball",
        "color": "#ff4081",
    },
    {
        "key": "bb_under",
        "label": "Basketball Unders",
        "short": "BB Unders",
        "sport": "basketball",
        "color": "#d500f9",
    },
    {
        "key": "fb_moneyline",
        "label": "Football Moneyline",
        "short": "FB Moneyline",
        "sport": "football",
        "color": "#00e676",
    },
    {
        "key": "fb_spread",
        "label": "Football Spreads",
        "short": "FB Spreads",
        "sport": "football",
        "color": "#c6ff00",
    },
    {
        "key": "fb_over",
        "label": "Football Overs",
        "short": "FB Overs",
        "sport": "football",
        "color": "#1de9b6",
    },
    {
        "key": "fb_under",
        "label": "Football Unders",
        "short": "FB Unders",
        "sport": "football",
        "color": "#7c4dff",
    },
]
KEYS = [c["key"] for c in CATEGORIES]

DEFAULT_STAKE = 100.0
MIN_STAKE = 10.0
MAX_STAKE = 5000.0  # safety cap: the bot never stakes more than this on one bet


# ---------------------------------------------------------------------------------------
# Filters the dashboard can change. The defaults here ARE the bot's original settings; the
# dashboard stores only the values you change, so "reset" always returns to these numbers.
# ---------------------------------------------------------------------------------------
def _num(key, label, group, default, lo, hi, step, help="", row=None, col=None):
    return {
        "key": key,
        "label": label,
        "group": group,
        "kind": "num",
        "default": default,
        "min": lo,
        "max": hi,
        "step": step,
        "help": help,
        "row": row,
        "col": col,
    }


def _bool(key, label, group, default, help=""):
    return {
        "key": key,
        "label": label,
        "group": group,
        "kind": "bool",
        "default": default,
        "min": None,
        "max": None,
        "step": None,
        "help": help,
        "row": None,
        "col": None,
    }


# (sport, line type, side, row label, min EV %, max NVP).  side: over/under, +/- (line sign of the bet), ml
_CAT_ROWS = [
    ("basketball", "total", "over", "Basketball overs", 4.0, 2.5),
    ("basketball", "total", "under", "Basketball unders", 4.0, 2.5),
    ("basketball", "spread", "+", "Basketball spread, positive line", 5.0, 2.5),
    ("basketball", "spread", "-", "Basketball spread, negative line", 6.0, 2.5),
    ("basketball", "money_line", "ml", "Basketball moneyline", 7.0, 2.5),
    ("football", "money_line", "ml", "Football moneyline", 6.0, 2.7),
    ("football", "total", "over", "Football overs", 4.0, 2.5),
    ("football", "total", "under", "Football unders", 4.0, 2.5),
    ("football", "spread", "+", "Football spread, positive line", 5.0, 2.5),
    ("football", "spread", "-", "Football spread, negative line", 5.0, 2.5),
]
FILTER_SPECS = []
for _s, _lt, _side, _label, _ev, _nvp in _CAT_ROWS:
    _suffix = f"{_s}:{_lt}:{_side}"
    FILTER_SPECS.append(
        _num(
            f"ev:{_suffix}",
            "Min EV %",
            "EV and NVP",
            _ev,
            0.0,
            100.0,
            0.5,
            "Bet only when the EV is at least this",
            _label,
            "ev",
        )
    )
    FILTER_SPECS.append(
        _num(
            f"nvp:{_suffix}",
            "Max NVP",
            "EV and NVP",
            _nvp,
            1.05,
            50.0,
            0.05,
            "Skip when the no-vig price of the bet side is above this (longshots)",
            _label,
            "nvp",
        )
    )
FILTER_SPECS += [
    _num(
        "max_line_ev",
        "Skip spread/total bets whose EV is above (%, 0 = off)",
        "Safety limits",
        60.0,
        0.0,
        1000.0,
        5.0,
        "An EV this high is almost always a wrong line or selection",
    ),
    _num(
        "reverse_max_odds",
        "Football reversed moneyline: skip when Betway odds are at or above (0 = no cap)",
        "Safety limits",
        2.7,
        0.0,
        50.0,
        0.05,
    ),
    _bool(
        "block_alt_stat",
        "Block corners and bookings markets",
        "Safety limits",
        True,
        "They are not goals markets and were once matched wrongly",
    ),
    _bool(
        "reverse_only_fav",
        "Reverse a football moneyline signal only when the other side is the Betway favourite",
        "Moneyline reversal",
        True,
    ),
    _bool(
        "fb_spread_rules",
        "Apply the football spread rules (below)",
        "Football spread rules",
        True,
        "Negative lines only on the favourite; underdog rules by odds gap",
    ),
    _num(
        "fb_underdog_gap",
        "A match is 'close' when the teams' Betway win odds are within",
        "Football spread rules",
        0.5,
        0.0,
        20.0,
        0.05,
    ),
    _num(
        "fb_underdog_min_line",
        "Underdog in a lopsided match needs a line of at least +",
        "Football spread rules",
        1.0,
        0.0,
        10.0,
        0.25,
    ),
    _bool(
        "price_on_betway_line",
        "Price each Betway line against Pinnacle's price on that same line",
        "Line matching",
        True,
        "Off = the old method (EV against the alert's own line)",
    ),
    _num(
        "bb_spread_down",
        "Basketball spread: Betway line may be harder than Pinnacle's by up to (pts)",
        "Line matching",
        3.0,
        0.0,
        30.0,
        0.5,
    ),
    _num(
        "bb_spread_up_pos",
        "Basketball spread: ...easier by up to (pts) when the team gets points",
        "Line matching",
        6.0,
        0.0,
        30.0,
        0.5,
    ),
    _num(
        "bb_spread_up_neg",
        "Basketball spread: ...easier by up to (pts) when the team gives points",
        "Line matching",
        3.0,
        0.0,
        30.0,
        0.5,
    ),
    _num(
        "bb_total_gap",
        "Basketball total: allowed line difference (pts)",
        "Line matching",
        7.0,
        0.0,
        40.0,
        0.5,
    ),
    _num(
        "fb_spread_gap",
        "Football spread: allowed line difference (goals)",
        "Line matching",
        1.0,
        0.0,
        5.0,
        0.25,
    ),
    _num(
        "fb_total_gap",
        "Football total: allowed line difference (goals)",
        "Line matching",
        1.0,
        0.0,
        5.0,
        0.25,
    ),
    _bool(
        "alt_enabled",
        "Bet alternate lines (every dropping line of an alerted match)",
        "Alternate lines",
        True,
    ),
    _num(
        "alt_min_drop",
        "Minimum odds drop for an alternate line (%, 0 = the alert's own)",
        "Alternate lines",
        0.0,
        0.0,
        90.0,
        0.5,
    ),
    _num(
        "alt_max_per_alert",
        "Most alternate lines checked per alert",
        "Alternate lines",
        30,
        1,
        200,
        1,
    ),
]
FILTER_BY_KEY = {s["key"]: s for s in FILTER_SPECS}

_lock = threading.Lock()
_cache = {"at": 0.0, "state": None}


def category_of(sport, line_type, outcome):
    """Maps a bet to one of the 8 categories (None if it isn't one of them)."""
    s = {"basketball": "bb", "football": "fb"}.get((sport or "").lower())
    if s is None:
        return None
    if line_type == "money_line":
        return f"{s}_moneyline"
    if line_type == "spread":
        return f"{s}_spread"
    if line_type == "total":
        o = (outcome or "").lower()
        if o in ("over", "under"):
            return f"{s}_{o}"
    return None


def _defaults():
    return {
        "run": True,
        "markets": {k: True for k in KEYS},
        "stakes": {k: DEFAULT_STAKE for k in KEYS},
        "filters": {},
        "token": "",
    }


def _read_file():
    state = _defaults()
    try:
        with open(CONTROLS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        state["run"] = bool(data.get("run", True))
        state["token"] = str(data.get("token", ""))
        for k in KEYS:
            state["markets"][k] = bool((data.get("markets") or {}).get(k, True))
            try:
                v = float((data.get("stakes") or {}).get(k, DEFAULT_STAKE))
                state["stakes"][k] = v if MIN_STAKE <= v <= MAX_STAKE else DEFAULT_STAKE
            except (TypeError, ValueError):
                state["stakes"][k] = DEFAULT_STAKE
        for k, v in (data.get("filters") or {}).items():
            spec = FILTER_BY_KEY.get(k)
            if spec is None:
                continue
            try:
                x = _coerce_filter(spec, v)
            except (TypeError, ValueError):
                continue
            if x != spec["default"]:
                state["filters"][k] = x
    except (OSError, ValueError):
        pass
    return state


def load_state(max_age=0.5, copy=True):
    """Current settings (cached for max_age seconds so hot paths stay cheap)."""
    now = time.time()
    with _lock:
        if _cache["state"] is None or now - _cache["at"] >= max_age:
            _cache["state"] = _read_file()
            _cache["at"] = now
        return json.loads(json.dumps(_cache["state"])) if copy else _cache["state"]


def _write(state):
    tmp = CONTROLS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    for attempt in range(5):  # Windows can briefly lock the file while it is being read
        try:
            os.replace(tmp, CONTROLS_FILE)
            break
        except PermissionError:
            time.sleep(0.05)
    with _lock:
        _cache["state"] = state
        _cache["at"] = time.time()


def set_market(key, on):
    if key not in KEYS:
        raise KeyError(key)
    with _lock:
        _cache["at"] = 0.0
    state = _read_file()
    state["markets"][key] = bool(on)
    _write(state)
    return state


def set_stake(key, amount):
    """Stake per bet for one category. Raises KeyError (unknown category) or ValueError."""
    if key not in KEYS:
        raise KeyError(key)
    v = round(float(amount), 2)
    if not (MIN_STAKE <= v <= MAX_STAKE):
        raise ValueError(f"stake must be between {MIN_STAKE:g} and {MAX_STAKE:g}")
    with _lock:
        _cache["at"] = 0.0
    state = _read_file()
    state["stakes"][key] = v
    _write(state)
    return state


def stake_for(category):
    """Stake in naira for a bet category (the default for anything unknown)."""
    if category is None:
        return DEFAULT_STAKE
    return load_state()["stakes"].get(category, DEFAULT_STAKE)


def _coerce_filter(spec, v):
    if spec["kind"] == "bool":
        if isinstance(v, str):
            v = v.strip().lower() in ("1", "true", "yes", "on")
        return bool(v)
    if isinstance(v, bool) or v is None or v == "":
        raise ValueError(f"{spec['label']}: enter a number")
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{spec['label']}: enter a number")
    if not (spec["min"] <= x <= spec["max"]):
        raise ValueError(
            f"{spec['label']} must be between {spec['min']:g} and {spec['max']:g}"
        )
    return round(x, 4)


def fv(key):
    """Effective value of a filter: what the dashboard set, else the default."""
    spec = FILTER_BY_KEY[key]
    v = load_state(copy=False)["filters"].get(key)
    return spec["default"] if v is None else v


def filter_values(state=None):
    """Effective value of every filter (for the dashboard)."""
    ov = (state or load_state())["filters"]
    return {s["key"]: ov.get(s["key"], s["default"]) for s in FILTER_SPECS}


def set_filter(key, value):
    """Change one filter. Raises KeyError (unknown) or ValueError (bad / out of range)."""
    spec = FILTER_BY_KEY[key]
    x = _coerce_filter(spec, value)
    with _lock:
        _cache["at"] = 0.0
    state = _read_file()
    if x == spec["default"]:
        state["filters"].pop(key, None)
    else:
        state["filters"][key] = x
    _write(state)
    return state


def reset_filters(key=None):
    """Back to the defaults: one filter, or all when key is None."""
    with _lock:
        _cache["at"] = 0.0
    state = _read_file()
    if key is None:
        state["filters"] = {}
    else:
        if key not in FILTER_BY_KEY:
            raise KeyError(key)
        state["filters"].pop(key, None)
    _write(state)
    return state


def set_run(on):
    state = _read_file()
    state["run"] = bool(on)
    _write(state)
    return state


def new_session():
    """Called when the controller starts: run = True and a fresh token."""
    state = _read_file()
    state["run"] = True
    state["token"] = secrets.token_hex(16)
    _write(state)
    return state


def is_enabled(category):
    if category is None:
        return True
    return load_state()["markets"].get(category, True)


def run_requested():
    return load_state()["run"]


def token():
    return load_state(0.0)["token"]
