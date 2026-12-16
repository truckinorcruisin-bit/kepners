#!/usr/bin/env python3
"""
yahoo_waiver_pull.py -- Yahoo Fantasy API -> FAAB bid history (no Safari Shortcut needed).

Replaces the page-scrape path (yahoo_transactions_raw/ -> yahoo_transactions_parse.py) with the
league `transactions` API. Writes the SAME file and shape: yahoo_waiver_history_<year>.json, so the
cockpit's FAAB assistant reads it unchanged.

  * Completed FAAB claim: add transaction with a faab_bid -> type WAIVER, bid = winning bid.
  * Free-agent pickup: add with source_type "freeagents" -> free_agent_adds.
  * Losing bids are NOT in the API's league-wide transactions list (same limit as the page).

Auth: YAHOO_CLIENT_ID / YAHOO_CLIENT_SECRET / YAHOO_REFRESH_TOKEN (same as the other Yahoo pulls).
Read-only. Merges with the existing file: a league that fails keeps its earlier history.

Usage: python yahoo_waiver_pull.py [year]
"""
import json
import os
import sys
import time
from datetime import datetime, timezone, date
from pathlib import Path
from zoneinfo import ZoneInfo

YEAR = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 2026
OUT_FILE = Path(f"yahoo_waiver_history_{YEAR}.json")
WEEK1 = date.fromisoformat(os.environ.get("WEEK1_TUESDAY", "2026-09-08"))
TZ = ZoneInfo("America/New_York")
PAGE = 25
PAUSE = 0.25
DEFAULT_BUDGET = 100


def _api():
    from yahoo_setup import api_get          # imported lazily so tests can run without credentials
    return api_get


def get(path, tries=3):
    api_get = _api()
    for i in range(tries):
        try:
            time.sleep(PAUSE)
            return api_get(path)
        except Exception as e:                                       # noqa: BLE001
            if i == tries - 1:
                print(f"  ::warning::giving up on {path} ({e})")
                return None
            time.sleep(1.5 * (i + 1))


def waiver_week(d, week1):
    return max(1, (d - week1).days // 7 + 1)


def parse_transactions(data, flatten, numbered, find_key):
    """One page of Yahoo transactions JSON -> list of dicts (add/drop events only)."""
    block = find_key(data, "transactions")
    if not isinstance(block, dict):
        return None
    rows = []
    for r in numbered(block):
        tx = r.get("transaction") if isinstance(r, dict) else None
        if not tx:
            continue
        meta = flatten(tx[0]) if isinstance(tx, list) else flatten(tx)
        if meta.get("type") not in ("add", "add/drop", "drop"):
            continue
        if meta.get("status") not in (None, "successful"):
            continue
        adds, drops = [], []
        players = find_key(tx[1:] if isinstance(tx, list) else tx, "players")
        for pl in numbered(players or {}):
            p = flatten(pl.get("player", pl))
            td = flatten(p.get("transaction_data") or {})
            name = p.get("name") or {}
            ref = {"id": str(p.get("player_id")), "name": name.get("full") if isinstance(name, dict) else name,
                   "position": p.get("display_position")}
            if td.get("type") == "add":
                ref.update(team_key=td.get("destination_team_key"), team_name=td.get("destination_team_name"),
                           source_type=td.get("source_type"))
                adds.append(ref)
            elif td.get("type") == "drop":
                ref.update(team_key=td.get("source_team_key"), team_name=td.get("source_team_name"))
                drops.append(ref)
        if adds or drops:
            rows.append({"id": meta.get("transaction_id"), "ts": int(meta.get("timestamp") or 0),
                         "faab_bid": meta.get("faab_bid"), "adds": adds, "drops": drops})
    return rows


def build_league(rows, budget):
    claims, fa_adds, teams = [], [], {}
    for r in rows:
        dt = datetime.fromtimestamp(r["ts"], timezone.utc).astimezone(TZ)
        wk = waiver_week(dt.date(), WEEK1)
        for i, a in enumerate(r["adds"]):
            tid = int(str(a["team_key"]).split(".t.")[-1])
            t = teams.setdefault(tid, {"team_id": tid, "team_name": a.get("team_name"), "manager": None,
                                       "faab_spent": 0, "waiver_rank": None, "acquisitions": 0})
            t["acquisitions"] += 1
            d = r["drops"][i] if i < len(r["drops"]) else None
            base = {"season": YEAR, "week": wk, "date": int(dt.timestamp() * 1000), "team_id": tid,
                    "add": {k: a[k] for k in ("id", "name", "position")},
                    "drop": {"id": d["id"], "name": d["name"]} if d else None, "source": "yahoo"}
            bid = r["faab_bid"]
            if bid not in (None, "") or a.get("source_type") == "waivers":
                bid = int(float(bid or 0))
                claims.append(dict(base, type="WAIVER", status="EXECUTED", won=True, bid=bid))
                t["faab_spent"] += bid
            else:
                fa_adds.append(dict(base, type="FREEAGENT"))
    claims.sort(key=lambda c: (c["week"], c["date"]))
    fa_adds.sort(key=lambda c: (c["week"], c["date"]))
    stamps = [r["ts"] for r in rows if r["ts"]]
    iso = lambda s: datetime.fromtimestamp(s, timezone.utc).astimezone(TZ).isoformat()   # noqa: E731
    return {"platform": "yahoo", "faab": True, "budget": budget, "priorBudget": budget,
            "teams": {str(k): v for k, v in sorted(teams.items())},
            "claims": claims, "free_agent_adds": fa_adds,
            "source": "yahoo fantasy api transactions (winning bids only)",
            "rows_seen": len(rows), "oldest": iso(min(stamps)) if stamps else None,
            "newest": iso(max(stamps)) if stamps else None, "complete_history": True}


def pull_league(lk, flatten, numbered, find_key):
    rows, start = [], 0
    while True:
        data = get(f"league/{lk}/transactions;types=add,drop;start={start};count={PAGE}")
        page = parse_transactions(data, flatten, numbered, find_key) if data else None
        if page is None:
            return rows if start else None
        rows.extend(page)
        if len(page) < PAGE:      # NB: pages are by raw transaction; short page = done
            break
        start += PAGE
    return rows


def main():
    if not os.environ.get("YAHOO_REFRESH_TOKEN") and not os.path.exists("yahoo_token.json"):
        raise SystemExit("No Yahoo credentials (YAHOO_REFRESH_TOKEN secret missing).")
    from yahoo_inseason_pull import find_leagues, flatten, numbered
    from yahoo_season_pull import find_key
    rules = {}
    try:
        rules = json.loads(Path("league_rules.json").read_text())
    except Exception:
        pass
    prior = {}
    if OUT_FILE.exists():
        try:
            prior = json.loads(OUT_FILE.read_text())
        except Exception:
            pass
    out = dict(prior.get("leagues") or {})
    wrote = []
    for key, info in find_leagues().items():
        rows = pull_league(info["league_key"], flatten, numbered, find_key)
        if not rows:
            print(f"::warning::[{key}] no transactions returned -- keeping earlier history")
            continue
        b = (rules.get(key) or {}).get("faab_budget")
        lg = build_league(rows, DEFAULT_BUDGET if b is None else b)
        lg["budget_assumed"] = b is None
        out[key] = lg
        wrote.append(key)
        print(f"[{key}] {len(lg['claims'])} FAAB wins, {len(lg['free_agent_adds'])} free-agent adds, newest {lg['newest']}")
    if not wrote:
        print("Nothing pulled; leaving the output file as it was.")
        return
    doc = {"year": YEAR, "generated": datetime.now(timezone.utc).isoformat(), "leagues": out}
    OUT_FILE.write_text(json.dumps(doc, indent=1, sort_keys=True))
    print(f"Wrote {OUT_FILE} ({', '.join(wrote)})")


if __name__ == "__main__":
    main()
