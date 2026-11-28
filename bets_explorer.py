"""
Bets report page (searchable, filterable). Served by the controller at  /report  and linked from
the dashboard header; a standalone snapshot (bets_explorer.html) can also be written.

It reads
  * the bot's bet log CSV (the one betlog.py writes),
  * bet_tracking.jsonl (bettracker.py): the Pinnacle drop behind each bet placed since tracking began,
    delay, kickoff time and the closing price captured before kickoff,
  * bet_history_cache.json: the same figures RECONSTRUCTED for older bets from Pinnacle's price history
    (filled in slowly in the background by backfill_step()).
Nothing here needs the bot's heavy modules, so the controller can import it cheaply.
"""

import csv
import json
import os
import re
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK_FILE = os.path.join(BASE, "bet_tracking.jsonl")
CACHE_FILE = os.path.join(BASE, "bet_history_cache.json")
SNAPSHOT_FILE = os.path.join(BASE, "bets_explorer.html")

SETTLED = ("Win", "Loss", "Void", "Cashed Out")
WINDOW_MS = 210000  # the alert window (3.5 min): the drop is measured against the price this long before the bet
# until this moment the CSV's "Pinnacle Point" of away bets was the raw (home) line, afterwards the team's own line
PP_OWN_FROM = time.mktime(time.strptime("2026-11-06 12:08:00", "%Y-%m-%d %H:%M:%S"))
_PERIODS = {"1st half": 1, "2nd half": 2, "Q1": 3, "Q2": 4, "Q3": 5, "Q4": 6}
_TAG = re.compile(r"\s*\[([^\]]+)\]")
_lock = threading.Lock()


def _f(x):
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def csv_path():
    try:
        from betlog import BET_LOG_CSV

        return BET_LOG_CSV
    except Exception:
        return os.path.join(BASE, "placed_bets_log.csv")


# ---------------------------------------------------------------- reading the sources
def read_csv_rows():
    out = []
    try:
        f = open(csv_path(), encoding="utf-8-sig", newline="")
    except OSError:
        return out
    with f:
        rd = csv.reader(f, skipinitialspace=True)
        try:
            hdr = [h.strip() for h in next(rd)]
        except StopIteration:
            return out
        ix = {h: i for i, h in enumerate(hdr)}

        def get(row, name):
            i = ix.get(name)
            return row[i].strip() if i is not None and i < len(row) else ""

        for row in rd:
            date = get(row, "Date")
            if not re.match(r"\d{4}-\d\d-\d\d", date):
                continue
            try:
                t = time.mktime(time.strptime(date[:19], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            game = get(row, "Game")
            home, _, away = game.partition(" vs ")
            league_raw = get(row, "League")
            tags = _TAG.findall(league_raw)
            ev_s = get(row, "EV %")
            slip, pin_eid = get(row, "Betslip ID"), get(row, "Pinnacle Event ID")
            r = {
                "t": t,
                "game": game,
                "home": home,
                "away": away,
                "league": _TAG.sub("", league_raw).strip(),
                "alt": "alt" in tags,
                "period": max([_PERIODS[x] for x in tags if x in _PERIODS] or [0]),
                "sport": get(row, "Sport"),
                "market": get(row, "Market Type"),
                "outcome": get(row, "Outcome"),
                "pp": _f(get(row, "Pinnacle Point")),
                "bl": _f(get(row, "Betway Line")),
                "odds": _f(get(row, "Bookie Odds")),
                "pinn": _f(get(row, "Pinnacle Odds")),
                "nvp": _f(get(row, "NVP")),
                "rev": ev_s.lower().startswith("r"),
                "ev": _f(ev_s.lstrip("rR")),
                "stake": _f(get(row, "Stake")),
                "status": get(row, "Status"),
                "ret": _f(get(row, "Return")),
                "profit": _f(get(row, "Profit")),
                "score": get(row, "Final Score"),
                "code": get(row, "Booking Code"),
                "slip": slip,
                "pin_eid": pin_eid,
            }
            r["id"] = slip or f"{pin_eid}|{date}|{r['market']}|{r['outcome']}|{r['bl']}"
            out.append(r)
    return out


def read_tracking():
    bets, closes = {}, {}
    try:
        f = open(TRACK_FILE, encoding="utf-8")
    except OSError:
        return bets, closes
    with f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("type") == "bet":
                bets[r["key"]] = r
            elif r.get("type") == "close":
                closes[r["key"]] = r
    return bets, closes


def load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_cache(cache):
    tmp = CACHE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f)
    os.replace(tmp, CACHE_FILE)


# ---------------------------------------------------------------- merging into rows for the page
def build_rows():
    rows = read_csv_rows()
    trk, closes = read_tracking()
    cache = load_cache()
    by_slip = {b["betslip_id"]: b for b in trk.values() if b.get("betslip_id")}
    for r in rows:
        b = by_slip.get(r["slip"]) if r["slip"] else None
        c = cache.get(r["id"]) or {}
        r.update(
            {
                "drop": None,
                "drop_src": None,
                "clv": None,
                "move": None,
                "delay": None,
                "start": None,
            }
        )
        if b:
            if b.get("drop_pct") is not None:
                r["drop"], r["drop_src"] = b["drop_pct"], "alert"
            r["delay"] = b.get("delay_sec")
            if b.get("starts_ms"):
                r["start"] = b["starts_ms"] / 1000.0
            cl = closes.get(b["key"])
            if cl and b.get("comparable") and b.get("fair_bet") and r["odds"]:
                r["move"] = round((cl["fair_close"] - b["fair_bet"]) * 100, 2)
                r["clv"] = round((cl["fair_close"] * r["odds"] - 1) * 100, 1)
        if r["drop"] is None and c.get("drop") is not None:
            r["drop"], r["drop_src"] = c["drop"], "history"
        if r["start"] is None and c.get("start"):
            r["start"] = c["start"]
        if r["clv"] is None and c.get("clv") is not None:
            r["clv"], r["move"] = c["clv"], c.get("move")
    return rows


_payload_cache = {"at": 0.0, "data": None}


def api_payload():
    with _lock:
        if time.time() - _payload_cache["at"] < 4 and _payload_cache["data"]:
            return _payload_cache["data"]
    data = {"now": time.time(), "rows": build_rows()}
    with _lock:
        _payload_cache.update(at=time.time(), data=data)
    return data


# ---------------------------------------------------------------- reconstructing history for older bets
def _devig(prices):
    imp = [1.0 / p for p in prices]
    if sum(imp) <= 1.0:
        return imp
    lo, hi = 1.0, 2.0
    while sum(p**hi for p in imp) > 1.0 and hi < 1000:
        hi *= 2
    mid = hi
    for _ in range(100):
        mid = (lo + hi) / 2
        s = sum(p**mid for p in imp)
        if abs(s - 1.0) < 1e-10:
            break
        if s > 1.0:
            lo = mid
        else:
            hi = mid
    return [p**mid for p in imp]


def _series(hist, kind, key, side):
    """Price history [[ts_ms, price, limit], ...] of one side of one exact line."""
    if kind == "moneyline":
        return (hist.get("moneyline") or {}).get(side) or []
    for k, v in (hist.get(kind) or {}).items():
        kv = _f(k)
        if kv is not None and key is not None and abs(kv - key) < 1e-6:
            return v.get(side) or []
    return []


def _price_at(series, t_ms):
    """Last non-zero price at or before t_ms (a 0 entry is skipped, the price before it is used)."""
    p = None
    for row in series:
        try:
            ts, pr = row[0], float(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        if ts > t_ms:
            break
        if pr > 0:
            p = pr
    return p


def derive(data, r):
    """Drop %, kickoff time and closing-line figures for one logged bet from an events-API reply."""
    out = {"drop": None, "clv": None, "move": None, "start": None}
    st = _f(data.get("starts"))
    out["start"] = st / 1000.0 if st else None
    per = next(
        (
            p
            for p in (data.get("periods") or {}).values()
            if int(_f(p.get("number")) or 0) == r["period"]
        ),
        None,
    )
    if not per:
        return out
    hist = per.get("history") or {}
    market, side, bt = r["market"], r["outcome"], r["t"] * 1000
    kind = {"spread": "spreads", "total": "totals", "money_line": "moneyline"}.get(
        market
    )
    if not kind:
        return out

    def key_for(line, own_line):
        if market == "spread" and line is not None:
            return line if side == "home" else (-line if own_line else line)
        return line

    # --- the Pinnacle drop behind the bet: price at bet time vs one alert-window earlier (on the alert's line)
    sig = side if not r["rev"] else ("away" if side == "home" else "home")
    cands = []
    if r["pp"] is not None:
        own = r["t"] >= PP_OWN_FROM
        cands.append(
            r["pp"] if sig == "home" or not (market == "spread" and own) else -r["pp"]
        )
    if r["bl"] is not None:
        cands.append(
            (r["bl"] if sig == "home" else -r["bl"]) if market == "spread" else r["bl"]
        )
    if market == "money_line":
        cands = [None]
    for k in cands:
        s = _series(hist, kind, k, sig)
        now_p = _price_at(s, bt)
        if now_p:
            ref = _price_at(s, bt - WINDOW_MS) or next(
                (float(x[1]) for x in s if x[1] and float(x[1]) > 0), None
            )
            if ref:
                out["drop"] = round((now_p / ref - 1) * 100, 2)
                break

    # --- the closing line on the line actually bet
    start_ms = out["start"] * 1000 if out["start"] else None
    if start_ms and r["odds"]:
        bkey = key_for(r["bl"], True) if market != "money_line" else None
        sides = {
            "spread": ["home", "away"],
            "total": ["over", "under"],
            "money_line": ["home", "draw", "away"],
        }[market]
        pb = {s_: _price_at(_series(hist, kind, bkey, s_), bt) for s_ in sides}
        pc = {s_: _price_at(_series(hist, kind, bkey, s_), start_ms) for s_ in sides}
        if market == "money_line" and not (pb.get("draw") and pc.get("draw")):
            sides = ["home", "away"]
        if side in sides and all(
            pb.get(s_) and pc.get(s_) and pb[s_] > 1 and pc[s_] > 1 for s_ in sides
        ):
            i = sides.index(side)
            fb, fc = (
                _devig([pb[s_] for s_ in sides])[i],
                _devig([pc[s_] for s_ in sides])[i],
            )
            out["move"] = round((fc - fb) * 100, 2)
            out["clv"] = round((fc * r["odds"] - 1) * 100, 1)
    return out


def backfill_step(max_events=2, fetch=None):
    """Reconstruct figures for a couple of older bets' matches (called from the bot's background loop)."""
    if fetch is None:
        import altlines

        fetch = altlines.fetch_event
    rows, cache, now = read_csv_rows(), load_cache(), time.time()
    trk, _ = read_tracking()
    tracked = {
        b["betslip_id"]
        for b in trk.values()
        if b.get("betslip_id") and b.get("drop_pct") is not None and b.get("starts_ms")
    }
    todo = {}
    for r in rows:
        if not r["pin_eid"] or r["slip"] in tracked:
            continue
        c = cache.get(r["id"]) or {}
        settled = r["status"] in SETTLED
        if (
            c.get("full")
            or c.get("retry_after", 0) > now
            or (not settled and c.get("start"))
        ):
            continue
        todo.setdefault(r["pin_eid"], []).append((r, settled))
    done = 0
    for eid, items in todo.items():
        if done >= max_events:
            break
        done += 1
        data = fetch(eid)
        for r, settled in items:
            c = cache.get(r["id"]) or {}
            if not data:
                c["retry_after"] = now + 6 * 3600
            else:
                c.update(derive(data, r))
                c["full"] = settled
            cache[r["id"]] = c
    if done:
        save_cache(cache)
    return done


# ---------------------------------------------------------------- the page
def page_html(token=None, embed=False):
    tok = f"window.__TOKEN__={json.dumps(token)};" if token else ""
    emb = ""
    if embed:
        emb = (
            "window.__SNAPSHOT__="
            + json.dumps(api_payload()).replace("</", "<\\/")
            + ";"
        )
    return TEMPLATE.replace("/*TOKEN*/", tok).replace("/*EMBED*/", emb)


def write_snapshot():
    with open(SNAPSHOT_FILE, "w", encoding="utf-8") as f:
        f.write(page_html(embed=True))
    return SNAPSHOT_FILE


TEMPLATE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Bets report</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<script>/*TOKEN*/</script><script>/*EMBED*/</script>
<style>
:root{--bg:#0b0e14;--panel:#131722;--line:#232a3a;--txt:#d1d4dc;--mut:#7d8597;--up:#26a69a;--down:#ef5350;--amb:#f0b90b;--acc:#4fc3f7}
*{box-sizing:border-box}html,body{margin:0}body{background:var(--bg);color:var(--txt);font:13px system-ui,Segoe UI,Arial;padding:0 0 30px}
.s{color:var(--mut)}.pos{color:var(--up)}.neg{color:var(--down)}.amb{color:var(--amb)}sup{color:var(--mut);cursor:help}
header{display:flex;align-items:center;gap:14px;padding:10px 18px;border-bottom:1px solid var(--line);background:var(--panel)}
header h1{font-size:15px;margin:0}header a{color:var(--acc);text-decoration:none}
.bar{padding:10px 18px;border-bottom:1px solid var(--line);background:var(--panel);display:flex;flex-wrap:wrap;gap:8px;align-items:center}
input,select,button{background:var(--bg);color:var(--txt);border:1px solid var(--line);border-radius:4px;padding:4px 8px;font:inherit}
input[type=number]{width:74px}input#q{flex:1 1 380px;min-width:240px;padding:6px 10px}
button{cursor:pointer}button:hover{background:#171c2a}
.chip{border-radius:12px;padding:3px 11px;border:1px solid var(--line);background:transparent}.chip.on{background:#17403a;border-color:var(--up);color:#fff}
.lbl{color:var(--mut);font-size:11px;text-transform:uppercase;letter-spacing:.3px}
.cards{display:flex;gap:10px;flex-wrap:wrap;padding:12px 18px}.card{background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:7px 14px;min-width:96px}
.card b{display:block;font-size:17px;margin-top:2px}
.grp{padding:0 18px}.grp table{margin-top:6px}
.tw{margin:8px 18px;overflow:auto;max-height:66vh;border:1px solid var(--line);border-radius:6px;background:var(--panel)}
table{border-collapse:collapse;width:100%}th,td{padding:5px 8px;border-bottom:1px solid var(--line);white-space:nowrap;text-align:right}
th{position:sticky;top:0;background:#171c2a;color:var(--mut);font-weight:600;cursor:pointer;z-index:1;user-select:none}
th.l,td.l{text-align:left}th.on{color:var(--txt)}tr:hover td{background:#171c2a}
td.g{max-width:210px;overflow:hidden;text-overflow:ellipsis}
.note{padding:4px 18px;color:var(--mut);font-size:12px}
</style></head><body>
<header><h1>Bets report</h1><a id="back" href="/">← Dashboard</a><span class="s" id="upd"></span><span style="flex:1"></span>
<button id="exp">Export CSV</button></header>
<div class="bar">
 <input id="q" placeholder="Search game, league, market, outcome, booking code, betslip id …">
 <span id="stc"><button class="chip on" data-st="all">All</button><button class="chip" data-st="Pending">Pending</button><button class="chip" data-st="settled">Settled</button><button class="chip" data-st="Win">Won</button><button class="chip" data-st="Loss">Lost</button></span>
 <span class="lbl">Drop ≥</span><span id="dc"><button class="chip" data-d="10">10%</button><button class="chip" data-d="15">15%</button><button class="chip" data-d="20">20%</button><button class="chip" data-d="25">25%</button></span>
 <button class="chip" id="beat">Beat closing price</button><button class="chip" id="upc">Not started</button><button id="clr">Clear filters</button>
</div>
<div class="bar">
 <select id="sport"><option value="">Sport: all</option><option>football</option><option>basketball</option></select>
 <select id="mkt"><option value="">Market: all</option><option value="money_line">Moneyline</option><option value="spread">Spread</option><option value="total">Total</option></select>
 <select id="out"><option value="">Bet on: all</option><option>home</option><option>away</option><option>draw</option><option>over</option><option>under</option></select>
 <select id="per"><option value="">Period: all</option><option value="0">Full game</option><option value="1">1st half</option><option value="2">2nd half</option><option value="q">Quarters</option></select>
 <select id="src"><option value="">Source: all</option><option value="real">Real alerts</option><option value="alt">Alternate lines</option><option value="rev">Reversed moneyline</option></select>
 <input id="lg" list="lgl" placeholder="League contains…" style="width:190px"><datalist id="lgl"></datalist>
 <span class="lbl">Placed</span><input type="date" id="dfrom"><input type="date" id="dto">
 <span class="lbl">Odds</span><input type="number" step="0.01" id="omin" placeholder="min"><input type="number" step="0.01" id="omax" placeholder="max">
 <span class="lbl">EV %</span><input type="number" step="0.1" id="evmin" placeholder="min"><input type="number" step="0.1" id="evmax" placeholder="max">
 <span class="lbl">Drop ≥ %</span><input type="number" step="0.1" id="dmin" placeholder="any">
 <select id="clvf"><option value="">CLV: any</option><option value="pos">CLV positive</option><option value="neg">CLV negative</option><option value="known">CLV known</option><option value="unk">CLV unknown</option></select>
 <select id="stf"><option value="">Kickoff: any</option><option value="1h">Starts within 1 h</option><option value="3h">within 3 h</option><option value="24h">within 24 h</option><option value="up">Not started</option><option value="st">Started</option></select>
 <select id="stk"><option value="">Stake: all</option></select>
</div>
<div class="cards" id="cards"></div>
<div class="grp"><span class="lbl">Break down by</span> <select id="grp"><option value="">— none —</option><option value="sport">Sport</option><option value="market">Market</option><option value="league">League</option><option value="outcome">Bet on</option><option value="period">Period</option><option value="status">Status</option><option value="src">Source</option><option value="dropb">Size of drop</option><option value="oddsb">Odds range</option><option value="evb">Stated EV</option><option value="clvs">CLV sign</option><option value="day">Day</option></select><div id="gt"></div></div>
<div class="note" id="note"></div>
<div class="tw"><table><thead><tr id="hd"></tr></thead><tbody id="tb"></tbody></table></div>
<div class="note">Drop % = the Pinnacle price move behind the bet, shown like the dashboard sidebar (▼ red = odds fell). <sup>≈</sup> = reconstructed for an older bet from Pinnacle's price history (approximate). CLV = the return the bet's odds would have had at Pinnacle's closing no-vig price on the same line; move = change in Pinnacle's fair probability between the bet and the last price before kickoff.</div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const SETTLED=['Win','Loss','Void','Cashed Out'];
let ROWS=(window.__SNAPSHOT__&&window.__SNAPSHOT__.rows)||[],FIL=[],sortKey='t',sortDir=-1,STATUS='all',DROPCHIP=null,BEAT=false,UPC=false;
const PER=['Full','1st half','2nd half','Q1','Q2','Q3','Q4'];
const fx=(v,d=1)=>v==null?'—':v.toFixed(d);
const sg=(v,d=1,u='')=>v==null?'<span class="s">—</span>':`<span class="${v>0?'pos':v<0?'neg':''}">${v>0?'+':''}${v.toFixed(d)}${u}</span>`;
function pct(r){const p=r.drop;if(p==null)return '<span class="s">—</span>';const up=p>=0,c=up?'pos':'neg';
 return `<span class="${c}"><b>${up?'▲':'▼'}</b> ${up?'+':''}${p.toFixed(1)}%</span>${r.drop_src==='history'?'<sup title="reconstructed from Pinnacle price history (approximate)">≈</sup>':''}`}
function startTxt(r){if(r.start==null)return '—';const d=r.start*1000-Date.now();
 if(d>0){const m=Math.floor(d/60000),h=Math.floor(m/60);return h>=48?Math.floor(h/24)+'d '+(h%24)+'h':h>=1?h+'h '+(m%60)+'m':m+'m '+Math.floor(d%60000/1000)+'s'}
 return SETTLED.includes(r.status)?'finished':'started'}
const stCls=s=>s==='Win'?'pos':s==='Loss'?'neg':s==='Pending'?'s':'amb';
const dt=t=>{const d=new Date(t*1000),p=n=>String(n).padStart(2,'0');return p(d.getMonth()+1)+'-'+p(d.getDate())+' '+p(d.getHours())+':'+p(d.getMinutes())};
const src=r=>r.rev?'rev':r.alt?'alt':'real';
const betTxt=r=>r.outcome+(r.bl!=null&&r.market!=='money_line'?' '+(r.market==='spread'&&r.bl>0?'+':'')+r.bl:'');
const COLS=[
 ['t','Placed',r=>dt(r.t),'l'],['start','Starts in',r=>`<span data-s="${r.start==null?'':r.start}" data-st="${esc(r.status)}">${startTxt(r)}</span>`,''],
 ['game','Game',r=>esc(r.game),'l g'],['league','League',r=>esc(r.league)+(r.period?` <span class="s">[${PER[r.period]}]</span>`:'')+(r.alt?' <span class="s">[alt]</span>':''),'l g'],
 ['market','Market',r=>esc(r.sport.slice(0,4))+' '+esc(r.market.replace('money_line','ML'))+(r.rev?' <span class="amb">r</span>':''),'l'],['bet','Bet',r=>esc(betTxt(r)),'l'],
 ['odds','Odds',r=>fx(r.odds,2),''],['pinn','Pinn',r=>fx(r.pinn,2),''],['nvp','NVP',r=>fx(r.nvp,2),''],['ev','EV %',r=>fx(r.ev,1),''],
 ['drop','Drop %',pct,''],['clv','CLV %',r=>sg(r.clv,1,'%'),''],['move','Move pts',r=>sg(r.move,2),''],['delay','Delay s',r=>r.delay==null?'—':Math.round(r.delay),''],
 ['stake','Stake',r=>fx(r.stake,0),''],['status','Status',r=>`<span class="${stCls(r.status)}">${esc(r.status)}</span>`,'l'],['profit','Profit',r=>sg(r.profit,0),''],['score','Score',r=>esc(r.score),'l']];
const val=(r,k)=>k==='bet'?betTxt(r):r[k];
const num=id=>{const v=parseFloat($(id).value);return isNaN(v)?null:v};
function pred(){
 const q=$('q').value.trim().toLowerCase().split(/\s+/).filter(Boolean);
 const f={sport:$('sport').value,mkt:$('mkt').value,out:$('out').value,per:$('per').value,src:$('src').value,lg:$('lg').value.trim().toLowerCase(),
  d0:$('dfrom').value?new Date($('dfrom').value+'T00:00:00').getTime()/1000:null,d1:$('dto').value?new Date($('dto').value+'T23:59:59').getTime()/1000:null,
  o0:num('omin'),o1:num('omax'),e0:num('evmin'),e1:num('evmax'),dm:num('dmin')!=null?num('dmin'):DROPCHIP,clv:$('clvf').value,st:$('stf').value,stk:$('stk').value};
 const now=Date.now()/1000;
 return r=>{
  if(STATUS==='settled'?!SETTLED.includes(r.status):STATUS!=='all'&&r.status!==STATUS)return false;
  if(f.sport&&r.sport!==f.sport||f.mkt&&r.market!==f.mkt||f.out&&r.outcome!==f.out)return false;
  if(f.per!==''&&(f.per==='q'?r.period<3:String(r.period)!==f.per))return false;
  if(f.src&&src(r)!==f.src)return false;
  if(f.lg&&!r.league.toLowerCase().includes(f.lg))return false;
  if(f.d0!=null&&r.t<f.d0||f.d1!=null&&r.t>f.d1)return false;
  if(f.o0!=null&&!(r.odds>=f.o0)||f.o1!=null&&!(r.odds<=f.o1)||f.e0!=null&&!(r.ev>=f.e0)||f.e1!=null&&!(r.ev<=f.e1))return false;
  if(f.dm!=null&&!(r.drop!=null&&-r.drop>=f.dm))return false;
  if(BEAT&&!(r.clv>0))return false;
  if(f.clv==='pos'&&!(r.clv>0)||f.clv==='neg'&&!(r.clv<0)||f.clv==='known'&&r.clv==null||f.clv==='unk'&&r.clv!=null)return false;
  if(UPC&&!(r.start!=null&&r.start>now))return false;
  if(f.st){if(r.start==null)return false;const d=r.start-now;
   if(f.st==='up'&&!(d>0)||f.st==='st'&&!(d<=0)||f.st==='1h'&&!(d>0&&d<=3600)||f.st==='3h'&&!(d>0&&d<=10800)||f.st==='24h'&&!(d>0&&d<=86400))return false}
  if(f.stk&&String(r.stake)!==f.stk)return false;
  if(q.length){const h=(r.game+' '+r.league+' '+r.market+' '+r.outcome+' '+r.sport+' '+r.status+' '+r.code+' '+r.slip+' '+(r.alt?'alt':'')+(r.rev?' reversed':'')).toLowerCase();
   for(const t of q)if(!h.includes(t))return false}
  return true}}
function stats(rs){const se=rs.filter(r=>SETTLED.includes(r.status)&&r.profit!=null),st=se.reduce((a,r)=>a+(r.stake||0),0),pf=se.reduce((a,r)=>a+r.profit,0);
 const mean=(a)=>a.length?a.reduce((x,y)=>x+y,0)/a.length:null,dr=rs.filter(r=>r.drop!=null).map(r=>r.drop),cl=rs.filter(r=>r.clv!=null).map(r=>r.clv);
 return{n:rs.length,ns:se.length,st,pf,roi:st?pf/st*100:null,win:se.length?se.filter(r=>r.status==='Win').length/se.length*100:null,
  ev:mean(rs.filter(r=>r.ev!=null).map(r=>r.ev)),drop:mean(dr),clv:mean(cl),beat:cl.length?cl.filter(x=>x>0).length/cl.length*100:null,nc:cl.length}}
const dropb=r=>{if(r.drop==null)return'unknown';const d=-r.drop;return d<=0?'rise':d<5?'under 5%':d<10?'5-10%':d<15?'10-15%':d<25?'15-25%':'25%+'};
const GF={sport:r=>r.sport,market:r=>r.market,league:r=>r.league,outcome:r=>r.outcome,period:r=>PER[r.period],status:r=>r.status,src:src,dropb,
 oddsb:r=>r.odds<1.9?'<1.9':r.odds<2.2?'1.9-2.2':r.odds<2.8?'2.2-2.8':'2.8+',evb:r=>r.ev==null?'?':r.ev<6?'<6':r.ev<8?'6-8':r.ev<12?'8-12':r.ev<20?'12-20':'20+',
 clvs:r=>r.clv==null?'unknown':r.clv>0?'positive':'negative',day:r=>dt(r.t).slice(0,5)};
function render(){
 const p=pred();FIL=ROWS.filter(p);const k=sortKey,d=sortDir;
 FIL.sort((a,b)=>{const x=val(a,k),y=val(b,k);if(x==null&&y==null)return 0;if(x==null)return 1;if(y==null)return -1;return(x<y?-1:x>y?1:0)*d});
 const s=stats(FIL);
 $('cards').innerHTML=[['Bets',s.n],['Settled',s.ns],['Staked ₦',s.st.toFixed(0)],['Profit ₦',sg(s.pf,0)],['ROI',sg(s.roi,1,'%')],['Win rate',s.win==null?'—':s.win.toFixed(0)+'%'],
  ['Avg stated EV',s.ev==null?'—':s.ev.toFixed(1)+'%'],['Avg drop',s.drop==null?'—':pct({drop:s.drop})],['Avg CLV',sg(s.clv,1,'%')],['Beat closing',s.beat==null?'—':s.beat.toFixed(0)+'% of '+s.nc]]
  .map(([a,b])=>`<div class="card"><span class="s">${a}</span><b>${b}</b></div>`).join('');
 const g=$('grp').value;
 if(g){const m={};for(const r of FIL)(m[GF[g](r)]??=[]).push(r);
  const rows=Object.entries(m).map(([n,rs])=>[n,stats(rs)]).sort((a,b)=>b[1].n-a[1].n).slice(0,60);
  $('gt').innerHTML='<div class="tw" style="margin:6px 0;max-height:34vh"><table><tr><th class="l">group</th><th>bets</th><th>settled</th><th>profit ₦</th><th>ROI</th><th>win %</th><th>avg EV</th><th>avg drop</th><th>avg CLV</th><th>beat close</th></tr>'+
   rows.map(([n,a])=>`<tr><td class="l">${esc(n)}</td><td>${a.n}</td><td>${a.ns}</td><td>${sg(a.pf,0)}</td><td>${sg(a.roi,1,'%')}</td><td>${a.win==null?'—':a.win.toFixed(0)}</td><td>${a.ev==null?'—':a.ev.toFixed(1)}</td><td>${a.drop==null?'—':pct({drop:a.drop})}</td><td>${sg(a.clv,1,'%')}</td><td>${a.beat==null?'—':a.beat.toFixed(0)+'%'}</td></tr>`).join('')+'</table></div>'}
 else $('gt').innerHTML='';
 const L=1500;$('note').textContent=FIL.length>L?`showing the first ${L} of ${FIL.length} matching bets — narrow the filters to see the rest`:`${FIL.length} bet${FIL.length==1?'':'s'}`;
 $('hd').innerHTML=COLS.map(c=>`<th class="${c[3].includes('l')?'l ':''}${sortKey===c[0]?'on':''}" data-k="${c[0]}">${c[1]}${sortKey===c[0]?(sortDir>0?' ▲':' ▼'):''}</th>`).join('');
 $('tb').innerHTML=FIL.slice(0,L).map(r=>'<tr>'+COLS.map(c=>`<td class="${c[3]}">${c[2](r)}</td>`).join('')+'</tr>').join('');
 document.querySelectorAll('#hd th').forEach(th=>th.onclick=()=>{const k=th.dataset.k;if(sortKey===k)sortDir=-sortDir;else{sortKey=k;sortDir=['game','league','market','bet','status','score'].includes(k)?1:-1}render()});
}
function fillOptions(){
 const lg=[...new Set(ROWS.map(r=>r.league))].sort();$('lgl').innerHTML=lg.map(l=>`<option value="${esc(l)}">`).join('');
 const cur=$('stk').value,st=[...new Set(ROWS.map(r=>r.stake))].filter(x=>x!=null).sort((a,b)=>a-b);
 $('stk').innerHTML='<option value="">Stake: all</option>'+st.map(x=>`<option value="${x}">₦${x}</option>`).join('');$('stk').value=cur}
function tick(){document.querySelectorAll('[data-s]').forEach(e=>{const s=e.dataset.s;if(s==='')return;e.textContent=startTxt({start:+s,status:e.dataset.st})})}
function setChips(box,attr,val){box.querySelectorAll('.chip').forEach(b=>b.classList.toggle('on',b.dataset[attr]===val))}
$('stc').onclick=e=>{const b=e.target.closest('.chip');if(!b)return;STATUS=b.dataset.st;setChips($('stc'),'st',STATUS);render()};
$('dc').onclick=e=>{const b=e.target.closest('.chip');if(!b)return;DROPCHIP=DROPCHIP==+b.dataset.d?null:+b.dataset.d;$('dmin').value='';
 $('dc').querySelectorAll('.chip').forEach(x=>x.classList.toggle('on',+x.dataset.d===DROPCHIP));render()};
$('beat').onclick=()=>{BEAT=!BEAT;$('beat').classList.toggle('on',BEAT);render()};
$('upc').onclick=()=>{UPC=!UPC;$('upc').classList.toggle('on',UPC);render()};
$('clr').onclick=()=>{document.querySelectorAll('.bar input,.bar select').forEach(e=>e.value='');STATUS='all';DROPCHIP=null;BEAT=false;UPC=false;
 setChips($('stc'),'st','all');document.querySelectorAll('#dc .chip,#beat,#upc').forEach(b=>b.classList.remove('on'));render()};
document.querySelectorAll('.bar input,.bar select,#grp').forEach(e=>{e.oninput=render;e.onchange=render});
$('exp').onclick=()=>{const cols=['t','game','league','sport','market','outcome','bl','odds','pinn','nvp','ev','drop','clv','move','delay','start','stake','status','profit','score','code','slip'];
 const q=v=>{v=v==null?'':String(v);return /[",\n]/.test(v)?'"'+v.replace(/"/g,'""')+'"':v};
 const t=cols.join(',')+'\n'+FIL.map(r=>cols.map(c=>q(c==='t'||c==='start'?(r[c]?new Date(r[c]*1000).toISOString():''):r[c])).join(',')).join('\n');
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([t],{type:'text/csv'}));a.download='bets_filtered.csv';a.click()};
async function pull(){if(!location.protocol.startsWith('http'))return;
 try{const r=await fetch('/api/bets',{headers:{'X-Token':window.__TOKEN__||''}});if(r.ok){ROWS=(await r.json()).rows;fillOptions();render();$('upd').textContent='updated '+new Date().toLocaleTimeString()}}catch(e){}}
if(location.protocol==='file:')$('back').href='http://127.0.0.1:8765/';
fillOptions();render();pull();setInterval(pull,15000);setInterval(tick,5000);
</script></body></html>
"""
