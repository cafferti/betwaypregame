"""
Bet tracking for judging whether the bot really has an edge, faster than waiting for results:

  * every placed bet is logged (bet_tracking.jsonl) with how long after the Pinnacle alert it
    landed and Pinnacle's no-vig probability for the bet side ON THE LINE BET at that moment;
  * until kickoff a background job re-reads Pinnacle's price for that same line (the closing line);
  * clv_report.py then shows whether the market moved TOWARD the bets after they were placed
    (beating the closing line is the standard sign of a real edge) and whether speed matters.
"""

import json
import os
import threading
import time

import altlines
from filter import power_method_devig

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bet_tracking.jsonl")
CAPTURE_WINDOW_MS = 12 * 60 * 1000  # start watching a match this long before kickoff
_lock = threading.Lock()


def _append(rec):
    with _lock, open(FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _drop_pct(result):
    """The Pinnacle price move behind this bet, as the dashboard sidebar shows it (negative = drop)."""
    try:
        import dashboard

        v = dashboard.last_move_pct(result.get("alert_key"))
        if v is not None:
            return v
    except Exception:
        pass
    a, b = _num(result.get("alert_from")), _num(result.get("alert_to"))
    return (b / a - 1) * 100 if a and b else None


def _betslip(bet_result):
    try:
        v = ((bet_result.get("response") or {}).get("betResponses") or [{}])[0].get(
            "betslipId"
        )
        return str(v) if v not in (None, "", "None") else None
    except Exception:
        return None


def record_bet(result, bet_result, stake):
    now = time.time()
    ts = _num(result.get("alert_ts_ms"))
    delay = (now - ts / 1000.0) if ts else None
    dp = _drop_pct(result)
    _append(
        {
            "type": "bet",
            "key": f"{result.get('line_type')}:{result.get('outcomeId')}",
            "placed_at": now,
            "delay_sec": round(delay, 1)
            if delay is not None and 0 <= delay < 86400
            else None,
            "drop_pct": round(dp, 2) if dp is not None else None,
            "home": result.get("home"),
            "away": result.get("away"),
            "league": result.get("league"),
            "betslip_id": _betslip(bet_result),
            "sport": result.get("sport"),
            "line_type": result.get("line_type"),
            "outcome": result.get("outcome"),
            "period": result.get("period") or 0,
            "pin_key": result.get("pin_key"),
            "pinnacle_event_id": result.get("pinnacle_event_id"),
            "starts_ms": _num(result.get("starts_ms")),
            "betway_price": result.get("betway_price"),
            "betway_line": result.get("betway_matched_line"),
            "fair_bet": result.get("fair_prob"),
            "comparable": bool(result.get("priced_on_line")),
            "stake": stake,
            "reversed": bool(result.get("reversed")),
            "alt": bool(result.get("is_alt")),
            "ev": result.get("ev_percent"),
        }
    )


def fair_prob(prices, outcome, line_type):
    """No-vig probability of `outcome` from Pinnacle's prices on one line."""
    if line_type == "spread":
        names, vals = ["home", "away"], list(prices)
    elif line_type == "total":
        names, vals = ["over", "under"], list(prices)
    else:
        h, d, a = prices
        names, vals = (
            (["home", "draw", "away"], [h, d, a]) if d else (["home", "away"], [h, a])
        )
    if outcome not in names or any(v is None or v <= 1.0 for v in vals):
        return None
    return power_method_devig(vals)[names.index(outcome)]


def load():
    bets, closes = {}, {}
    if not os.path.exists(FILE):
        return bets, closes
    with open(FILE, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("type") == "bet":
                bets[r["key"]] = r
            elif r.get("type") == "close":
                closes[r["key"]] = r  # the latest capture before kickoff wins
    return bets, closes


def capture_closing_once():
    """Re-read Pinnacle's price on each tracked bet's line for matches about to start."""
    bets, _closes = load()
    now_ms = time.time() * 1000
    by_event = {}
    for key, b in bets.items():
        st = b.get("starts_ms")
        if not st or not b.get("pinnacle_event_id"):
            continue
        if -30_000 <= st - now_ms <= CAPTURE_WINDOW_MS:
            by_event.setdefault(b["pinnacle_event_id"], []).append((key, b))
    for eid, items in by_event.items():
        data = altlines.get_event(eid, max_age=0)
        if not data:
            continue
        for key, b in items:
            prices = altlines.prices_in_event(
                data, int(b.get("period") or 0), b["line_type"], b.get("pin_key")
            )
            if prices is None:
                continue
            fp = fair_prob(prices, b["outcome"], b["line_type"])
            if fp is not None:
                _append(
                    {"type": "close", "key": key, "at": time.time(), "fair_close": fp}
                )
