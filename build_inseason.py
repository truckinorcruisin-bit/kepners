"""
build_inseason.py
The in-season equivalent of convert_bigboard.py: takes the raw platform pulls
plus the global projection file and emits ONE normalized artifact the site
reads, inseason_<year>.json.

INPUTS (all optional -- a missing one degrades that league, not the run):
    yahoo_inseason_<year>.json   rosters/FA for Kepners + Miami (Yahoo API -- blocked)
    <league>_live_rosters.json   rosters scraped by the iPhone Shortcut and parsed by
                                 yahoo_parse_local.py (see LIVE_LEAGUES). Used for a
                                 Yahoo league whenever the API pull above lacks it.
    espn_inseason_<year>.json    rosters/FA for Zimmer
    player_ros_<year>.json       rest-of-season projections for everybody
    bigboard.json                roster shapes (already merged from the Excel
                                 Team sheets + league_rules.json)

OUTPUT: inseason_<year>.json

WHAT THIS ADDS BEYOND MERGING
  1. Name-joins every rostered and free-agent player to a ROS projection,
     reusing normalize_name() from convert_bigboard.py so an in-season join
     can't silently diverge from the draft-season one.
  2. Computes each team's OPTIMAL starting lineup from its roster.
  3. Ranks my starter at every starting slot against the same slot on every
     other team -- the "where do I need to improve" read. This is the headline
     number for the Manager Cockpit overview.

WHY OPTIMAL LINEUP RATHER THAN WHO THEY ACTUALLY STARTED
An opponent's lineup this week reflects their attention span as much as their
roster. For "how strong is this team", what matters is the talent they hold,
not whether they remembered to bench a player on bye. Actual lineup_slot is
still carried through in the player rows for the trade engine, which genuinely
does care whether an owner rates a player enough to start him.

NO NETWORK ACCESS IS USED HERE. This script is pure transformation, which is
also what makes it testable without live API credentials.
"""
import os
import sys
import json
from datetime import date, datetime, timedelta, timezone

from convert_bigboard import normalize_name, bye_week_for_team

YEAR = int(sys.argv[1]) if len(sys.argv) > 1 else 2026
OUT_FILE = f"inseason_{YEAR}.json"

# Which slot a position may occupy. FLEX is filled after dedicated slots.
FLEX_ELIGIBLE = {"RB", "WR", "TE"}
# Positions we rank and recommend on. K/DEF are carried on rosters but excluded
# from positional strength for the same reason they're excluded from the draft
# optimizer: their supply is elastic and week-to-week streamable, so "your DEF
# ranks 9th" is not an actionable weakness the way "your RB2 ranks 11th" is.
STRENGTH_POSITIONS = {"QB", "RB", "WR", "TE"}

# Yahoo uses terse codes, ESPN uses words. Normalized so the UI has one
# vocabulary and an OUT player can be discounted consistently in both.
INJURY_MAP = {
    "Q": "QUESTIONABLE", "D": "DOUBTFUL", "O": "OUT", "IR": "OUT",
    "NA": "OUT", "PUP": "OUT", "SUSP": "OUT",
    "QUESTIONABLE": "QUESTIONABLE", "DOUBTFUL": "DOUBTFUL", "OUT": "OUT",
    "INJURY_RESERVE": "OUT", "ACTIVE": None, "NORMAL": None,
}
# How much of a player's ROS to trust given his status. DOUBTFUL/OUT are about
# this week, not the rest of the season, so the haircut is deliberately mild --
# it should reorder close calls, not write a star off over one missed game.
INJURY_DISCOUNT = {"QUESTIONABLE": 0.97, "DOUBTFUL": 0.90, "OUT": 0.75}

# ---- Returning from IR (home-page view) and return dates on roster rows ----
# espn_injury_pull.py saves ESPN's raw injury status and expected-return date per injured player. Raw status matters:
# INJURY_MAP above folds IR into OUT, so after normalising, an IR player is indistinguishable from a one-week OUT.
IR_RAW = {"INJURY_RESERVE", "IR"}
EARLY_ROUND = 6             # not a cutoff: drafted in this round or earlier is highlighted as an "early pick"
IR_WINDOW_DAYS = 28         # "returning soon": expected back within this many days (overdue counts too)
NFL_REG_WEEKS = 18
IR_POSITIONS = ("QB", "RB", "WR", "TE")     # nobody is stashing a kicker


def week1_tuesday(year):
    """Tuesday after Labor Day = the start of NFL week 1's waiver week (Thursday kickoff follows). Matches the
    Tuesday->Monday weeks yahoo_transactions_parse.py uses, so the whole project agrees on what 'Week N' is."""
    d = date(year, 9, 1)
    while d.weekday() != 0:          # first Monday of September
        d += timedelta(days=1)
    return d + timedelta(days=1)


def nfl_week_for(d, year):
    """NFL week a calendar date falls in (Tue->Mon). None once it is past the regular season."""
    wk = (d - week1_tuesday(year)).days // 7 + 1
    return max(1, wk) if wk <= NFL_REG_WEEKS else None


class InjuryIndex:
    """ESPN's injured players, looked up by ESPN id (ESPN leagues) or by normalised name (every league)."""

    def __init__(self, doc):
        self.by_id, self.by_key, self.records = {}, {}, []
        for r in (doc or {}).get("injuries") or []:
            self.records.append(r)
            if r.get("id") is not None:
                self.by_id[r["id"]] = r
            k = join_key(r.get("name"), r.get("pos"))
            if k and (k not in self.by_key or r.get("status") in IR_RAW):   # an IR entry wins a name clash
                self.by_key[k] = r

    def lookup(self, player, use_id):
        pos = canonical_pos(player.get("position"))
        if use_id and player.get("player_id") in self.by_id:
            return self.by_id[player["player_id"]]
        return self.by_key.get(join_key(player.get("name"), pos))


def attach_return(row, inj, use_id, year):
    """Sparse by design: only injured players with something to say get these keys."""
    rec = inj.lookup(row, use_id) if inj else None
    if not rec or not rec.get("status"):
        return
    ret = rec.get("ret")
    if rec["status"] in IR_RAW:
        row["ir"] = True
    if not ret:
        return
    try:
        d = date.fromisoformat(ret)
    except ValueError:
        return
    row["return_date"] = ret
    wk = nfl_week_for(d, year)
    if wk is None:
        row["return_beyond_season"] = True        # ESPN's estimate lands after week 18: effectively season-ending
    else:
        row["return_week"] = wk


def load_json(path, label):
    if not os.path.exists(path):
        print(f"  {label}: {path} not found -- skipping.")
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except Exception as e:
        print(f"::warning::{label}: {path} failed to parse ({e}) -- skipping.")
        return None


def canonical_pos(pos):
    """Position codes vary by source: ESPN says D/ST, Yahoo says DEF, and the
    Big Board workbook historically used DE and K-. One vocabulary here."""
    if not pos:
        return None
    p = str(pos).strip().upper()
    if p in ("D/ST", "DST", "DEF", "DE", "D"):
        return "DEF"
    if p in ("K", "K-", "PK"):
        return "K"
    for sep in ("/", ","):            # Yahoo multi-eligibility, e.g. "WR/TE" or "WR,RB"
        if sep in p:
            p = p.split(sep)[0].strip()
    return p


# Defenses are the one systematic name mismatch across sources: ESPN calls them
# "Texans D/ST", Yahoo says "Houston", and the Big Board says "Houston Texans".
# normalize_name() can't fix this -- it strips punctuation and suffixes, not
# nicknames -- so defenses get their own join key: the team NICKNAME alone.
DST_TOKENS = ("d/st", "dst", "d st", "defense", "def")
NFL_NICKNAMES = {
    "cardinals", "falcons", "ravens", "bills", "panthers", "bears", "bengals",
    "browns", "cowboys", "broncos", "lions", "packers", "texans", "colts",
    "jaguars", "chiefs", "raiders", "chargers", "rams", "dolphins", "vikings",
    "patriots", "saints", "giants", "jets", "eagles", "steelers", "49ers",
    "seahawks", "buccaneers", "titans", "commanders",
}


# City-only fallback, for a source that names a defense "Houston" with no
# nickname. Deliberately EXCLUDES the shared markets -- New York (Giants/Jets)
# and Los Angeles (Rams/Chargers) are genuinely ambiguous from the city alone,
# and guessing there would join a real roster slot to the wrong defense.
CITY_TO_NICKNAME = {
    "arizona": "cardinals", "atlanta": "falcons", "baltimore": "ravens",
    "buffalo": "bills", "carolina": "panthers", "chicago": "bears",
    "cincinnati": "bengals", "cleveland": "browns", "dallas": "cowboys",
    "denver": "broncos", "detroit": "lions", "green bay": "packers",
    "houston": "texans", "indianapolis": "colts", "jacksonville": "jaguars",
    "kansas city": "chiefs", "las vegas": "raiders", "miami": "dolphins",
    "minnesota": "vikings", "new england": "patriots", "new orleans": "saints",
    "philadelphia": "eagles", "pittsburgh": "steelers",
    "san francisco": "49ers", "seattle": "seahawks", "tampa bay": "buccaneers",
    "tennessee": "titans", "washington": "commanders",
}


def defense_key(name):
    """Team nickname out of any of the three defense naming conventions.

    Returns None when no known nickname is present, so a genuine miss stays a
    miss rather than silently joining to whatever the last word happened to be
    -- a wrong defense join is worse than an unmatched one, because it looks
    like real data.
    """
    if not name:
        return None
    n = str(name).lower()
    for tok in DST_TOKENS:
        n = n.replace(tok, " ")
    for word in reversed(n.replace("-", " ").split()):
        w = "".join(ch for ch in word if ch.isalnum())
        if w in NFL_NICKNAMES:
            return w
    cleaned = " ".join(n.replace("-", " ").split())
    return CITY_TO_NICKNAME.get(cleaned)


def join_key(name, pos):
    """The key a player is indexed and looked up under."""
    if canonical_pos(pos) == "DEF":
        dk = defense_key(name)
        if dk:
            return f"dst:{dk}"
    return normalize_name(name or "")


def norm_injury(raw):
    if not raw:
        return None
    return INJURY_MAP.get(str(raw).strip().upper(), None)


def build_ros_index(ros_doc):
    """Normalized name -> projection row.

    On a duplicate name the higher ROS wins. That's the right tiebreak for the
    real collision case (a practice-squad body sharing a name with a starter),
    and it's deterministic, which matters more than being clever: a join that
    picks a different player run to run would make every downstream
    recommendation unreproducible.
    """
    index = {}
    for p in (ros_doc or {}).get("players", []):
        key = join_key(p.get("name"), p.get("position"))
        if not key:
            continue
        prev = index.get(key)
        if prev is None or (p.get("ros_points") or 0) > (prev.get("ros_points") or 0):
            index[key] = p
    return index


def enrich(player, ros_index, inj=None, use_id=False):
    """Attach projection + normalized status to one roster/FA row."""
    pos = canonical_pos(player.get("position"))
    row = dict(player)
    row["position"] = pos
    row["injury_status"] = norm_injury(player.get("injury_status"))
    # Bye from the authoritative TEAM_BYE_2026 map (same source the draft
    # boards use), not ESPN's per-player field -- lets the trade engine zero
    # out a player in his bye week for the "this week"/"next 3 weeks" views.
    row["bye_week"] = bye_week_for_team(player.get("pro_team"))

    match = ros_index.get(join_key(player.get("name"), pos))
    if match:
        row["ros_points"] = match.get("ros_points")
        row["ros_per_week"] = match.get("ros_per_week")
        row["trend"] = match.get("trend")
        row["season_points_actual"] = match.get("season_points_actual")
        # percent_owned is the free-agent engine's sanity check: a "free agent"
        # at 80% owned across ESPN is almost certainly a stale pull.
        if row.get("percent_owned") is None:
            row["percent_owned"] = match.get("percent_owned")
        if not row.get("injury_status"):
            row["injury_status"] = norm_injury(match.get("injury_status"))
        row["ros_matched"] = True
    else:
        row["ros_points"] = None
        row["ros_per_week"] = None
        row["trend"] = None
        row["ros_matched"] = False

    attach_return(row, inj, use_id, YEAR)

    # Effective value = what this player is worth to a lineup right now.
    base = row.get("ros_per_week")
    if base is None:
        row["effective_per_week"] = None
    else:
        row["effective_per_week"] = round(
            base * INJURY_DISCOUNT.get(row.get("injury_status"), 1.0), 2)
    return row


def optimal_lineup(roster, roster_slots):
    """Greedy best legal lineup: dedicated slots first, then FLEX.

    Greedy is exact here, not an approximation, because the slot structure is a
    simple hierarchy -- every FLEX-eligible position also has its own dedicated
    slots, so taking the best player at each dedicated slot can never strand a
    better FLEX option than the one greedy then picks up. (This is NOT true in
    general slot systems; if a superflex/QB-eligible FLEX ever appears in one
    of these leagues, this needs to become a real assignment solve.)

    Returns [{slot, slot_label, player}] with player=None for an unfillable slot.
    """
    pool = [p for p in roster if p.get("effective_per_week") is not None]
    pool.sort(key=lambda p: p["effective_per_week"], reverse=True)
    used = set()
    out = []

    # Dedicated slots, in roster order, so RB1 is always the better of the two.
    counter = {}
    for slot in roster_slots:
        if slot in ("BEN", "IR", "FLEX"):
            continue
        counter[slot] = counter.get(slot, 0) + 1
        label = f"{slot}{counter[slot]}" if roster_slots.count(slot) > 1 else slot
        pick = next((p for i, p in enumerate(pool)
                     if i not in used and p.get("position") == slot), None)
        if pick is not None:
            used.add(pool.index(pick))
        out.append({"slot": slot, "slot_label": label, "player": pick})

    flex_n = roster_slots.count("FLEX")
    for n in range(flex_n):
        label = f"FLEX{n+1}" if flex_n > 1 else "FLEX"
        pick = next((p for i, p in enumerate(pool)
                     if i not in used and p.get("position") in FLEX_ELIGIBLE), None)
        if pick is not None:
            used.add(pool.index(pick))
        out.append({"slot": "FLEX", "slot_label": label, "player": pick})

    return out


def positional_strength(teams, roster_slots):
    """For every starting slot, rank each team's starter league-wide.

    Ranked per SLOT LABEL rather than per position: your RB1 is measured
    against every other team's RB1, not against the whole pool of rostered
    RBs. That's the comparison that answers "where do I need to improve",
    because RB1 and RB2 are different jobs with different market prices.
    """
    lineups = {t["team_id"]: optimal_lineup(t["roster"], roster_slots) for t in teams}
    labels = [s["slot_label"] for s in next(iter(lineups.values()), [])]

    by_label = {}
    for label in labels:
        vals = []
        for tid, lineup in lineups.items():
            slot = next((s for s in lineup if s["slot_label"] == label), None)
            player = slot["player"] if slot else None
            vals.append({
                "team_id": tid,
                "player": player["name"] if player else None,
                "value": player["effective_per_week"] if player else 0.0,
            })
        # Descending: rank 1 is the strongest starter at this slot.
        vals.sort(key=lambda v: v["value"], reverse=True)
        for i, v in enumerate(vals):
            v["rank"] = i + 1
        by_label[label] = vals

    out = {}
    for t in teams:
        rows = []
        for label in labels:
            entries = by_label[label]
            mine = next(e for e in entries if e["team_id"] == t["team_id"])
            values = [e["value"] for e in entries]
            n = len(values)
            # True median: average the two middle values on an even count.
            # sorted(values)[n//2] takes the upper-middle, which biases the
            # median up and makes league-wide surpluses fail to sum to zero.
            sv = sorted(values)
            median = (sv[n // 2] if n % 2 else (sv[n // 2 - 1] + sv[n // 2]) / 2) if n else 0.0
            pos = label.rstrip("0123456789") or label
            rows.append({
                "slot": label,
                "position": pos,
                "player": mine["player"],
                "perWeek": round(mine["value"], 2),
                "rank": mine["rank"],
                "of": n,
                "leagueMedian": round(median, 2),
                "gapToMedian": round(mine["value"] - median, 2),
                "leagueBest": round(max(values), 2) if values else 0.0,
                # Min/max as a FALLBACK only. The Manager Cockpit derives the
                # league spread itself from the team rows, so the bar renders
                # correctly even against a JSON built before this field
                # existed -- which is exactly how it shipped blank once.
                # Emitted anyway so the file is self-describing for anything
                # else that reads it.
                "leagueMin": round(min(values), 2) if values else 0.0,
                "leagueMax": round(max(values), 2) if values else 0.0,
                # Only QB/RB/WR/TE/FLEX are worth acting on -- see
                # STRENGTH_POSITIONS. K/DEF are carried but flagged so the UI
                # can grey them out instead of prompting a trade for a kicker.
                "actionable": pos in STRENGTH_POSITIONS or pos == "FLEX",
            })
        out[t["team_id"]] = rows
    return out, lineups


def roster_slots_for(key, raw, bigboard, rules):
    """Roster shape, in order of trust: live ESPN settings, then bigboard.json,
    then the hand-maintained fallback in league_rules.json.

    espn_inseason_pull.py now derives an ESPN league's shape directly from
    that league's own settings on every run (see its module docstring) --
    that's ground truth and can never drift, so it wins whenever present.
    Kepners' and Miami's still come off their Big Board Team sheets via
    convert_bigboard.py (Yahoo doesn't expose an equivalent settings read the
    same way), so bigboard.json remains their real source. league_rules.json
    is now purely a last-resort fallback for whenever neither of the above
    has an answer yet.
    """
    slots = (raw or {}).get("rosterSlots") or []
    if slots:
        return list(slots)
    lg = ((bigboard or {}).get("leagues") or {}).get(key) or {}
    slots = lg.get("rosterSlots") or []
    if slots:
        return list(slots)
    return list((rules.get(key, {}) or {}).get("rosterSlots") or [])


def build_league(key, raw, roster_slots, ros_index, inj=None):
    if not roster_slots:
        print(f"  ::warning::{key}: no rosterSlots found in bigboard.json or "
              f"league_rules.json -- positional strength will be empty for this "
              f"league. Run Update Big Board Data first.")

    # ESPN ids only mean something inside ESPN leagues; Yahoo leagues match injuries by name.
    use_id = raw.get("platform") == "espn"
    teams = []
    for t in raw.get("teams", []):
        team = dict(t)
        team["roster"] = [enrich(p, ros_index, inj, use_id) for p in t.get("roster", [])]
        teams.append(team)

    free_agents = [enrich(p, ros_index, inj, use_id) for p in raw.get("free_agents", [])]
    # Unprojected free agents are noise -- the deep tail nobody expects to
    # play. Dropped so the waiver engine doesn't have to re-filter.
    #
    # BUT: only when the drop is selective. If NOTHING has a projection, the
    # cause is a broken projection join, not a worthless free-agent pool, and
    # silently emitting an empty list turns a data failure into what looks
    # like a quiet league. Keep them and say so instead.
    valued = [p for p in free_agents if p.get("ros_per_week") is not None]
    if valued or not free_agents:
        free_agents = valued
    else:
        print(f"  ::warning::{key}: all {len(free_agents)} free agents are unprojected. "
              f"Keeping them unvalued -- this is a projection-join failure, not an "
              f"empty waiver wire. Check player_ros_{YEAR}.json before trusting "
              f"anything downstream.")
    free_agents.sort(key=lambda p: p.get("effective_per_week") or 0, reverse=True)

    strength, lineups = ({}, {})
    if roster_slots and teams:
        strength, lineups = positional_strength(teams, roster_slots)

    for t in teams:
        t["positionStrength"] = strength.get(t["team_id"], [])
        t["startingLineup"] = [
            {"slot": s["slot_label"],
             "player": s["player"]["name"] if s["player"] else None,
             "perWeek": s["player"]["effective_per_week"] if s["player"] else None}
            for s in lineups.get(t["team_id"], [])
        ]
        t["rosPerWeekTotal"] = round(
            sum(s["player"]["effective_per_week"]
                for s in lineups.get(t["team_id"], []) if s["player"]), 2)

    matched = sum(1 for t in teams for p in t["roster"] if p.get("ros_matched"))
    total = sum(len(t["roster"]) for t in teams)
    if total:
        pct = 100.0 * matched / total
        print(f"  {key}: {len(teams)} teams, {total} rostered, "
              f"{matched} matched to a projection ({pct:.0f}%), "
              f"{len(free_agents)} usable free agents.")
        if pct < 85:
            # A low match rate quietly poisons everything downstream: an
            # unmatched player reads as worth zero, which makes a real starter
            # look like a hole to fix. Loud on purpose.
            print(f"  ::warning::{key}: only {pct:.0f}% of rostered players matched a "
                  f"projection. Unmatched players count as zero, so positional "
                  f"strength and every recommendation will be wrong until this is "
                  f"fixed. Check name formats (suffixes, defenses) first.")
            unmatched = [p["name"] for t in teams for p in t["roster"]
                         if not p.get("ros_matched")][:15]
            print(f"  Sample unmatched: {', '.join(unmatched)}")

    return {
        "platform": raw.get("platform"),
        "currentWeek": raw.get("current_week"),
        "rosterSlots": roster_slots,
        "teams": teams,
        "freeAgents": free_agents,
    }


# ---------------------------------------------------------------------------
# Kepners from the phone bridge (kepners_live_rosters.json)
# ---------------------------------------------------------------------------
# The Yahoo API is blocked, so Kepners rosters arrive as phone-scraped HTML
# parsed by yahoo_parse_local.py. That file has rosters only -- no free-agent
# list, no weekly projections, no standings -- so this section fills the gaps
# from data the build already has:
#   free agents      = ESPN's projected player pool minus everyone rostered in
#                      Kepners. Every NFL player not on a Kepners roster is
#                      addable (FA or waivers), so this is the real available
#                      pool, just valued by ESPN like everything else here.
#   week projection  = ESPN's own weekly projection for the same player, taken
#                      from the Zimmer/Inspire11 pulls. Valid because every
#                      league here uses the same standard scoring.
# A real Yahoo API pull, if one ever lands, takes precedence over all of this.
#
# One entry per scraped league. Each Shortcut run pushes
# yahoo_roster_raw/<key>/team_<id>.html; the Parse workflow turns that folder
# into <key>_live_rosters.json; this reads it.
#   team_id    Sean's team number in that league (the number in his roster URL,
#              .../f1/<league_id>/<team_id>/team). PRIMARY match.
#   team_name  fallback match only, in case Yahoo renumbers teams.
#   aliases    optional {Yahoo team label -> manager} file; absent is fine.
LIVE_LEAGUES = {
    "kepners": {"label": "Kepners", "file": "kepners_live_rosters.json",
                "team_id": "12", "team_name": "The Pickups",
                "aliases": "kepners_team_aliases.json"},
    "miami":   {"label": "Miami", "file": "miami_live_rosters.json",
                "team_id": "4", "team_name": "Hanna Lees Revenge",
                "aliases": "miami_team_aliases.json"},
}

# Yahoo slot codes -> the vocabulary the UI/optimizer use. BN is Yahoo's bench
# (ESPN's, which the UI checks, is BE). Miami has two FLEX slots, which Yahoo
# labels W/R/T in the roster table -- listed under every spelling it is known
# to use so a variant can't silently turn a starter into a "bench" player.
YAHOO_SLOT_MAP = {
    "BN": "BE",
    "W/R/T": "FLEX", "W/R": "FLEX", "R/W/T": "FLEX", "WR/RB/TE": "FLEX",
    "W/T": "FLEX", "FLEX": "FLEX", "UTIL": "FLEX",
}

DERIVED_FA_LIMIT = 200          # mirrors FA_LIMIT in the platform pulls
STALE_ROSTER_DAYS = 8           # older than a week = the phone hasn't run


def manager_for(team_name, aliases):
    """Manager label from kepners_team_aliases.json. Its keys are Yahoo's
    (sometimes truncated, e.g. 'Denim Like A...') team labels."""
    if not team_name:
        return None
    for label, info in (aliases or {}).items():
        if label.startswith("_") or not isinstance(info, dict):
            continue
        if team_name == label:
            return info.get("manager")
        if label.endswith("...") and team_name.startswith(label[:-3]):
            return info.get("manager")
    return None


def weekly_projection_index(espn_doc):
    """join key -> ESPN week_projection, from every ESPN league pull."""
    idx = {}
    for lg in ((espn_doc or {}).get("leagues") or {}).values():
        rows = [p for t in lg.get("teams", []) for p in t.get("roster", [])]
        rows += list(lg.get("free_agents", []))
        for p in rows:
            wp = p.get("week_projection")
            if wp is None:
                continue
            key = join_key(p.get("name"), p.get("position"))
            if key and key not in idx:
                idx[key] = wp
    return idx


def live_raw_from_rosters(key, cfg, live, ros_doc, ros_index, espn_doc, aliases):
    """Reshape kepners_live_rosters.json into the same raw league shape
    yahoo_inseason_pull.py emits, so build_league() treats it identically."""
    mine = {"team_id": cfg.get("team_id"), "team_name": cfg.get("team_name")}
    week_idx = weekly_projection_index(espn_doc)

    def tid_sort(kv):
        return int(kv[0]) if str(kv[0]).isdigit() else 10 ** 6

    teams, rostered_keys = [], set()
    for tid, t in sorted((live.get("teams") or {}).items(), key=tid_sort):
        roster = []
        for p in t.get("players", []):
            key = join_key(p.get("name"), p.get("position"))
            if key:
                rostered_keys.add(key)
            slot = p.get("roster_slot")
            roster.append({
                "player_id": p.get("player_id"),
                "name": p.get("name"),
                "position": p.get("position"),
                "pro_team": p.get("nfl_team"),
                "lineup_slot": YAHOO_SLOT_MAP.get(slot, slot),
                "injury_status": None,      # filled from ESPN by enrich()
                "injured": False,
                "percent_owned": None,      # filled from ESPN by enrich()
                "is_keeper": bool(p.get("is_keeper")),
                "week_projection": week_idx.get(key),
            })
        teams.append({
            "team_id": str(tid),
            "team_name": t.get("team_name"),
            "manager": manager_for(t.get("team_name"), aliases),
            "is_me": mine["team_id"] is not None and str(tid) == str(mine["team_id"]),
            "roster": roster,
        })

    if teams and not any(t["is_me"] for t in teams):
        for t in teams:
            if mine["team_name"] and t["team_name"] == mine["team_name"]:
                t["is_me"] = True
        if not any(t["is_me"] for t in teams):
            print(f"  ::warning::{key}: couldn't find my team (id {mine['team_id']} / "
                  f"'{mine['team_name']}') in {cfg['file']}. Set team_id for '{key}' in "
                  f"LIVE_LEAGUES. Teams seen: "
                  f"{', '.join(str(t['team_id'])+'='+str(t['team_name']) for t in teams)}")

    free_agents = []
    for key, p in ros_index.items():
        if key in rostered_keys:
            continue
        free_agents.append({
            "player_id": p.get("player_id"),
            "name": p.get("name"),
            "position": p.get("position"),
            "pro_team": p.get("pro_team"),
            "lineup_slot": None,
            "injury_status": p.get("injury_status"),
            "injured": bool(p.get("injured")),
            "percent_owned": p.get("percent_owned"),
            "week_projection": week_idx.get(key),
            "_ros": p.get("ros_per_week") or 0,
        })
    free_agents.sort(key=lambda r: r["_ros"], reverse=True)
    free_agents = free_agents[:DERIVED_FA_LIMIT]
    for r in free_agents:
        r.pop("_ros", None)

    return {
        "platform": "yahoo",
        "current_week": (ros_doc or {}).get("current_week"),
        "teams": teams,
        "free_agents": free_agents,
    }


def roster_age_days(fetched_at):
    try:
        dt = datetime.fromisoformat(str(fetched_at).replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - dt).total_seconds() / 86400
    except Exception:
        return None


# ---------------------------------------------------------------------------
# "Returning from IR": good players back soon, and where each one is rostered vs available
# ---------------------------------------------------------------------------
def load_draft_indexes():
    """-> ({league: {join_key: {round, overall, keeper}}}, [leagues with draft data], [leagues without]).
    Yahoo leagues come from the parsed draft-results files; ESPN leagues from espn_drafts_<year>.json."""
    idx = {}
    for key in ("kepners", "miami"):
        doc = load_json(f"{key}_draft_history.json", f"{key} draft history")
        picks = (((doc or {}).get("seasons") or {}).get(str(YEAR)) or {}).get("picks") or []
        for pk in picks:
            k = join_key(pk.get("player"), pk.get("position"))
            if k and pk.get("round"):
                idx.setdefault(key, {})[k] = {"round": pk["round"], "overall": pk.get("overall_pick"),
                                             "keeper": bool(pk.get("is_keeper")),
                                             "name": pk.get("player"), "pos": pk.get("position")}
    # Kepners has no hand-parsed <year> draft file (kepners_draft_history.json only holds finished seasons), but
    # Yahoo's own draft results -- all 192 picks, pulled into yahoo_season_<year>.json by the Update Yahoo
    # Season workflow -- are on file. Yahoo doesn't flag keepers, so a pick is a keeper when the live Google-Sheet
    # keeper list (kepners_draft_order.json) names that player at that same round (all 22 line up exactly).
    if "kepners" not in idx:
        ys = load_json(f"yahoo_season_{YEAR}.json", "Yahoo season detail")
        picks = ((((ys or {}).get("leagues") or {}).get("kepners") or {}).get("draft")) or []
        order = load_json("kepners_draft_order.json", "Kepners draft order / keepers") or {}
        kept = set()
        for row in order.get("draft_order") or []:
            for i in (1, 2):
                nm, rd = row.get(f"keeper{i}_name"), row.get(f"keeper{i}_round")
                if nm and rd:
                    kept.add((normalize_name(nm), int(rd)))
        n_kept = 0
        for pk in picks:
            k = join_key(pk.get("player"), pk.get("pos"))
            if k and pk.get("round"):
                is_k = (normalize_name(pk.get("player")), int(pk["round"])) in kept
                n_kept += is_k
                idx.setdefault("kepners", {})[k] = {"round": pk["round"], "overall": pk.get("pick"),
                                                    "keeper": is_k, "name": pk.get("player"),
                                                    "pos": pk.get("pos")}
        if picks:
            print(f"  kepners draft: {len(picks)} Yahoo picks, {n_kept} of {len(kept)} sheet keepers matched")
    espn = load_json(f"espn_drafts_{YEAR}.json", "ESPN league drafts")
    for key, d in ((espn or {}).get("leagues") or {}).items():
        for pk in d.get("picks") or []:
            k = join_key(pk.get("name"), pk.get("pos"))
            if k and pk.get("round"):
                idx.setdefault(key, {})[k] = {"round": pk["round"], "overall": pk.get("overall"),
                                             "keeper": bool(pk.get("keeper")),
                                             "name": pk.get("name"), "pos": pk.get("pos")}
    return idx


def build_ir_returns(leagues, inj, ros_index, today=None, drafts=None):
    today = today or datetime.now(timezone.utc).date()
    drafts = drafts if drafts is not None else load_draft_indexes()
    have = sorted(k for k in leagues if k in drafts)
    missing = sorted(k for k in leagues if k not in drafts)
    out = {"windowDays": IR_WINDOW_DAYS, "earlyRound": EARLY_ROUND, "asOf": today.isoformat(),
           "draftLeagues": have, "leaguesWithoutDraftData": missing, "players": []}
    if not inj or not inj.records:
        out["note"] = "no injury data (espn_injuries_<year>.json missing)"
        return out
    if not have:
        out["note"] = "no draft data for any league, so 'good' can't be judged"
        return out

    # who holds whom, per league
    holders = {}
    for key, lg in leagues.items():
        m = {}
        for t in lg.get("teams", []):
            for p in t.get("roster", []):
                m[join_key(p.get("name"), p.get("position"))] = (t, p)
        holders[key] = m

    rows = []
    for rec in inj.records:
        if rec.get("status") not in IR_RAW or rec.get("pos") not in IR_POSITIONS or not rec.get("ret"):
            continue
        try:
            ret = date.fromisoformat(rec["ret"])
        except ValueError:
            continue
        days = (ret - today).days
        if days > IR_WINDOW_DAYS:
            continue
        k = join_key(rec.get("name"), rec.get("pos"))
        picks = {lk: {f: drafts[lk][k].get(f) for f in ("round", "overall", "keeper")} for lk in have if k in drafts[lk]}
        where, pro_team = {}, (ros_index.get(k) or {}).get("pro_team")
        for lk in leagues:
            hit = holders.get(lk, {}).get(k)
            if not hit:
                where[lk] = {"state": "available"}
                continue
            team, prow = hit
            pro_team = pro_team or prow.get("pro_team")
            where[lk] = {"state": "mine" if team.get("is_me") else "rostered", "team": team.get("team_name"),
                         "slot": prow.get("lineup_slot")}
        # Qualifies if he was drafted in any league we have draft data for, OR somebody currently holds him
        # (a pickup: e.g. a rookie stashed after the draft). Unowned, undrafted IR players are noise.
        owned = any(v["state"] != "available" for v in where.values())
        if not picks and not owned:
            continue
        best = min((v["round"] for v in picks.values()), default=None)
        wk = nfl_week_for(ret, YEAR)
        rows.append({"name": rec["name"], "pos": rec["pos"], "pro_team": pro_team, "return_date": rec["ret"],
                     "return_week": wk, "return_beyond_season": wk is None, "days_away": days,
                     "best_round": best, "early": best is not None and best <= EARLY_ROUND,
                     "pickup": not picks, "drafts": picks, "leagues": where})
    # soonest back first; on a tie, earlier picks first, then pickups
    rows.sort(key=lambda r: (r["return_date"], r["best_round"] if r["best_round"] is not None else 99, r["name"]))
    out["players"] = rows
    return out


# ---------------------------------------------------------------------------
# Keeper eligibility (Kepners, Miami): every player row gets the round he went in THIS season's draft, which is
# what next season's keeper cost is based on. The cost itself is computed on the page from the rule published
# here (league_rules.json), so the formula lives in one place.
# ---------------------------------------------------------------------------
KEEPER_LEAGUES = ("kepners", "miami")


def keeper_rule_for(key, rules):
    k = ((rules or {}).get(key) or {}).get("keepers") or {}
    if not k.get("cost_rounds_advance"):
        return None
    udfa = k.get("udfa_rule") or {}
    allowed = bool(udfa.get("allowed"))
    return {"advance": k["cost_rounds_advance"], "count": k.get("count"),
            "udfa_round": udfa.get("cost_round") if allowed else None,
            "udfa_max": udfa.get("max_udfa_keepers") if allowed else 0,
            "draft_season": YEAR}


def attach_keeper_info(leagues, rules, drafts):
    for key in KEEPER_LEAGUES:
        lg = leagues.get(key)
        if not lg:
            continue
        idx = drafts.get(key)
        lg["keeperRule"] = keeper_rule_for(key, rules)
        lg["draftOnFile"] = bool(idx)
        if not idx:
            print(f"  keeper info: no {YEAR} draft results on file for {key} -- draft rounds not shown there")
            continue
        # compact name -> [round, kept] lookup, for players a page knows by name only (e.g. the player search)
        lg["draftIndex"] = {k: [v["round"], 1 if v.get("keeper") else 0] for k, v in idx.items()}
        rows = [p for t in lg.get("teams", []) for p in t.get("roster", [])] + list(lg.get("freeAgents", []))
        # Yahoo roster pages abbreviate some long names ("J. Croskey-Merritt"); the draft has the full name. Only a name
        # whose first part IS a lone initial gets this fallback, and only when exactly one drafted player at that position
        # shares the initial + surname -- "Brian Robinson Jr." must never be matched to "Bijan Robinson".
        by_initial = {}
        for v in idx.values():
            toks = normalize_name(v.get("name")).split(" ")
            if len(toks) >= 2 and toks[0]:
                by_initial.setdefault((canonical_pos(v.get("pos")), toks[0][0], " ".join(toks[1:])), []).append(v)

        def lookup(p):
            d = idx.get(join_key(p.get("name"), p.get("position")))
            if d:
                return d
            toks = normalize_name(p.get("name")).split(" ")
            if len(toks) >= 2 and len(toks[0]) == 1:
                cands = by_initial.get((canonical_pos(p.get("position")), toks[0], " ".join(toks[1:]))) or []
                if len(cands) == 1:
                    return cands[0]
            return None

        hit = 0
        for p in rows:
            d = lookup(p)
            if d:
                hit += 1
                p["draft_round"] = d["round"]
                if d.get("overall"):
                    p["draft_overall"] = d["overall"]
                if d.get("keeper"):
                    p["draft_kept"] = True
            else:
                p["undrafted"] = True
        rostered = sum(len(t.get("roster", [])) for t in lg.get("teams", []))
        print(f"  keeper info: {key}: {hit} of {len(rows)} players matched to the {YEAR} draft "
              f"({len(idx)} picks; {rostered} rostered players)")


def main():
    print(f"Building inseason_{YEAR}.json...")
    yahoo = load_json(f"yahoo_inseason_{YEAR}.json", "Yahoo state")
    espn = load_json(f"espn_inseason_{YEAR}.json", "ESPN state")
    ros = load_json(f"player_ros_{YEAR}.json", "ROS projections")
    bigboard = load_json("bigboard.json", "Big Board") or {}
    rules = load_json("league_rules.json", "League rules") or {}

    if ros is None:
        print("::warning::No ROS projection file. Every player will be unvalued and "
              "the Manager Cockpit will have nothing to recommend. Run the "
              "ESPN ROS Projections step first.")
    ros_index = build_ros_index(ros)
    print(f"Projection index: {len(ros_index)} unique names.")
    inj_doc = load_json(f"espn_injuries_{YEAR}.json", "ESPN injury return dates")
    inj = InjuryIndex(inj_doc) if inj_doc else None
    if inj:
        print(f"Injury index: {len(inj.records)} injured players "
              f"({sum(1 for r in inj.records if r.get('status') in IR_RAW)} on IR).")

    leagues = {}
    for doc in (yahoo, espn):
        for key, raw in ((doc or {}).get("leagues") or {}).items():
            leagues[key] = build_league(
                key, raw, roster_slots_for(key, raw, bigboard, rules), ros_index, inj)

    # Yahoo leagues via the phone bridge, each unless a real Yahoo API pull
    # already covered it.
    for key, cfg in LIVE_LEAGUES.items():
        live = load_json(cfg["file"], f"{cfg['label']} live rosters (phone bridge)")
        if key in leagues or not live or not live.get("teams"):
            continue
        if not ros_index:
            print(f"  ::warning::{key}: no ROS projections -- skipping, every "
                  f"player would be unvalued.")
            continue
        aliases = load_json(cfg["aliases"], f"{cfg['label']} aliases") or {}
        raw = live_raw_from_rosters(key, cfg, live, ros, ros_index, espn, aliases)
        lg = build_league(key, raw, roster_slots_for(key, raw, bigboard, rules), ros_index, inj)
        lg["rosterSource"] = "yahoo-phone-html"
        lg["rostersFetchedAt"] = live.get("fetched_at")
        lg["freeAgentSource"] = f"derived: ESPN projection pool minus {cfg['label']} rosters"
        leagues[key] = lg
        age = roster_age_days(live.get("fetched_at"))
        if age is not None and age > STALE_ROSTER_DAYS:
            print(f"  ::warning::{key}: rosters are {age:.0f} days old -- run the "
                  f"YahooScraper Shortcut to refresh them.")
        if live.get("problems"):
            print(f"  ::warning::{key}: {len(live['problems'])} team(s) failed to "
                  f"parse last scrape: {', '.join(sorted(live['problems']))}")

    if not leagues:
        raise SystemExit(
            "No league state to build from. Both yahoo_inseason_*.json and "
            "espn_inseason_*.json are missing or empty -- check that the pull "
            "steps above actually succeeded rather than failing quietly."
        )

    current_week = (ros or {}).get("current_week") or next(
        (lg.get("currentWeek") for lg in leagues.values() if lg.get("currentWeek")), None)

    out = {
        "year": YEAR,
        "generated": datetime.now(timezone.utc).isoformat(),
        "currentWeek": current_week,
        "weeksRemaining": (ros or {}).get("weeks_remaining"),
        "leagues": leagues,
    }
    drafts = load_draft_indexes()
    # Draft rounds for keeper eligibility. Wrapped like the IR list: never allowed to cost the rest of the build.
    try:
        attach_keeper_info(leagues, rules, drafts)
    except Exception as e:
        print(f"  ::warning::keeper info failed ({e}) -- build itself is fine.")
    # Waiver players worth adding as next season's keepers (Kepners, Miami). Wrapped for the same reason.
    try:
        from keeper_targets import attach_keeper_targets
        attach_keeper_targets(leagues, drafts, ros, bigboard, YEAR, join_key, normalize_name, inj)
    except Exception as e:
        print(f"  ::warning::keeper adds failed ({e}) -- build itself is fine.")
    # The home-page "Returning from IR" list. Wrapped: a problem here must never cost the rest of the build.
    try:
        out["irReturns"] = build_ir_returns(leagues, inj, ros_index, drafts=drafts)
        ir = out["irReturns"]
        print(f"IR returns: {len(ir['players'])} good player(s) back within {IR_WINDOW_DAYS} days"
              + (f" ({ir['note']})" if ir.get("note") else "")
              + (f"; no draft data for: {', '.join(ir['leaguesWithoutDraftData'])}" if ir["leaguesWithoutDraftData"] else ""))
    except Exception as e:
        print(f"  ::warning::IR returns list failed ({e}) -- build itself is fine.")
    with open(OUT_FILE, "w") as f:
        json.dump(out, f, indent=2)
    print(f"Wrote {OUT_FILE}: {len(leagues)} league(s), week {current_week}.")

    # Weekly power-ranking snapshot (one entry per league per NFL week; a re-run
    # in the same week replaces it). Wrapped so history can never fail the build.
    try:
        from power_history import update_history
        update_history(out)
    except Exception as e:
        print(f"  ::warning::power history snapshot failed ({e}) -- build itself is fine.")


if __name__ == "__main__":
    main()
