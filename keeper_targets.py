#!/usr/bin/env python3
"""
keeper_targets.py -- "Keeper adds": the best players on waivers to pick up as NEXT season's keepers.

Called by build_inseason.py for the keeper leagues (Kepners, Miami); writes leagues.<key>.keeperTargets.

WHO COUNTS AS AVAILABLE
  Every QB/RB/WR/TE in the ESPN projection pool who is on nobody's roster in that league. This is wider than the
  league's freeAgents list on purpose: that list is Yahoo's top 200 by season rank, so a star who was hurt early
  (few points) never makes it, and hurt stars are the best keeper stashes there are.

WHAT HE COSTS (league_rules.json, via lg["keeperRule"])
  drafted this season -> drafted round minus the league's advance, never earlier than R1
  undrafted           -> Miami: the UDFA round (one per team). Kepners: can't be kept, so he is left out.

WHAT HE'S WORTH
  1. Next year's draft price is predicted from this year's ADP + production, with coefficients fitted on how the
     market moved from 2025 to 2026 (keeper_model.json, built by keeper_model_fit.py).
  2. A keeper saves draft capital, so value = what the pick he'd cost NEXT year is worth minus what the pick you
     give up is worth. Pick worth = average Big Board WAR (this league's) of players going around that spot, never
     below 0. It is one curve for all positions: a per-position WAR curve makes every QB look like a bargain
     (high WAR, but the market lets them slide), when you could simply draft one late.
  3. A keeper is an option: nobody pays the price next August unless it's worth it. So step 2 is run across the
     range of prices the model has really missed by, a bad outcome counts as 0, and the average is the score
     ("stash value"). "chance" = share of outcomes where he'd go in an earlier round than he costs.

Not modelled: age, contract/team changes, off-season news, incoming rookies by name.
"""
import json
import math
import os

POSITIONS = ("QB", "RB", "WR", "TE")
SHOW = 12
NAME_ADP = 70             # drafted this high by the wider market = a name worth explaining
MIN_CHANCE = 0.10         # below this he is not worth a bench spot as a stash
LOW_GAMES = 8            # at or under this, the price estimate is much less certain (see keeper_model.json)
SEASON_WEEKS = 17


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ games played
def weekly_logs(year, key_fn):
    """{join_key: {week: pts}} from the ESPN weekly file plus both Yahoo leagues' weekly lineups."""
    logs = {}
    for p in (_load(f"espn_weekly_stats_{year}.json") or {}).get("players") or []:
        d = logs.setdefault(key_fn(p.get("name"), p.get("position")), {})
        for w, v in (p.get("weekly_points") or {}).items():
            if v is not None:
                d[int(w)] = float(v)
    for lg in ((_load(f"yahoo_season_{year}.json") or {}).get("leagues") or {}).values():
        for weeks in (lg.get("lineups") or {}).values():
            for w, e in weeks.items():
                for p in (e.get("starters") or []) + (e.get("bench") or []):
                    if p.get("name") and p.get("pts") is not None:
                        logs.setdefault(key_fn(p["name"], p.get("pos")), {}).setdefault(int(w), float(p["pts"]))
    return logs


def games_played(log, season_points, weeks_done):
    """(games, estimated?). Weeks with no record are filled in from the points they must account for."""
    log = {w: v for w, v in (log or {}).items() if w <= weeks_done}
    games = sum(1 for v in log.values() if v)
    known = sum(log.values())
    left = (season_points or 0) - known
    blank = weeks_done - len(log)
    if blank <= 0 or left < 1.5:
        return games, False
    rate = known / games if games else 8.0
    return games + max(1, min(blank, round(left / max(rate, 2.0)))), True


# ------------------------------------------------------------------ next year's price
def predict_log_adp(m, pos, adp, games, points):
    a = math.log(min(adp or m["cap"], m["cap"]))
    slope, icpt = m["expected_ppg"][pos]
    ppg = (points + m["k"] * (slope * a + icpt)) / (games + m["k"])
    c = m["coef"]
    y = (c[pos][0] + c[pos][1] * ppg + c["log_adp"] * a + c["games_share"] * min(1, games / SEASON_WEEKS)
         + c["ppg_sq"] * ppg * ppg / 20)
    return max(0.0, min(math.log(m["cap"]), y))


def price_pool(pool, m):
    """Order everyone by predicted price, then hand out the ADP slots returning players really got last time.
    (Those slots already have gaps where the rookies went.)"""
    pool.sort(key=lambda p: (p["_y"], -p["points"]))
    slots = m["returning_adp_slots"]
    for i, p in enumerate(pool):
        p["proj_adp"] = slots[i] if i < len(slots) else m["cap"]


# ------------------------------------------------------------------ what a pick is worth in this league
class PickValue:
    def __init__(self, bigboard, key, teams):
        self.teams = teams
        pts = []
        for p in bigboard.get("players") or []:
            war = (p.get("warByLeague") or {}).get(key)
            war = p.get("projectedWar") if war is None else war
            if p.get("pos") in POSITIONS and isinstance(p.get("avgRank"), (int, float)) and war is not None:
                pts.append((p["avgRank"], war))
        blocks = []                                         # best non-increasing fit (pool adjacent violators)
        for r, w in sorted(pts):
            blocks.append([[r], w])
            while len(blocks) > 1 and blocks[-2][1] < blocks[-1][1]:
                (r2, w2), (r1, w1) = blocks.pop(), blocks.pop()
                blocks.append([r1 + r2, (w1 * len(r1) + w2 * len(r2)) / (len(r1) + len(r2))])
        self.curve = [(sum(r) / len(r), max(0.0, w)) for r, w in blocks]

    def round_of(self, pick):
        return int((pick - 1) // self.teams) + 1

    def worth(self, pick):
        c = self.curve
        if pick <= c[0][0]:
            return c[0][1]
        for (r0, w0), (r1, w1) in zip(c, c[1:]):
            if pick <= r1:
                return w0 + (w1 - w0) * (pick - r0) / (r1 - r0)
        return c[-1][1]

    def stash(self, pick, cost, misses, cap):
        give_up = self.worth((cost - 0.5) * self.teams + 0.5)                       # middle of the round he costs
        outcomes = [min(cap, max(1.0, pick * math.exp(m))) for m in misses]         # best to worst
        hits = [r for r in outcomes if self.round_of(r) < cost]
        n = len(outcomes)
        return {"value": round(sum(max(0.0, self.worth(r) - give_up) for r in hits) / n, 1),
                "saved": round(sum(cost - self.round_of(r) for r in hits) / n, 2),   # expected rounds saved
                "chance": round(len(hits) / n, 2),
                "early": self.round_of(outcomes[n // 5]), "late": self.round_of(outcomes[-1 - n // 5])}


# ------------------------------------------------------------------ main entry
def best_keepers(rows, rule):
    """The best legal keeper set from graded rows: up to `count`, at most udfa_max undrafted."""
    out, udfa = [], 0
    for r in sorted(rows, key=lambda r: (-r["value"], -r["saved"])):
        if len(out) >= (rule.get("count") or 2):
            break
        if r["udfa"]:
            if udfa >= (rule.get("udfa_max") or 0):
                continue
            udfa += 1
        out.append(r)
    return out


def attach_keeper_targets(leagues, drafts, ros, bigboard, year, key_fn, norm_fn, inj=None,
                          keys=("kepners", "miami"), model_file="keeper_model.json"):
    model = _load(model_file)
    if not model or not ros or not bigboard:
        print("  keeper adds: keeper_model.json, projections or Big Board missing -- skipped")
        return
    weeks_done = max(1, min(SEASON_WEEKS, (ros.get("current_week") or SEASON_WEEKS + 1) - 1))
    logs = weekly_logs(year, key_fn)
    adp = {key_fn(p["name"], p["pos"]): p["avgRank"] for p in bigboard.get("players") or []
           if isinstance(p.get("avgRank"), (int, float))}
    returns = {key_fn(r.get("name"), r.get("pos")): r.get("ret") for r in (inj.records if inj else [])}
    pool, seen, est = [], set(), 0
    scale = SEASON_WEEKS / weeks_done
    for p in ros.get("players") or []:
        pos, k = p.get("position"), key_fn(p.get("name"), p.get("position"))
        if pos not in POSITIONS or not k or k in seen:
            continue
        seen.add(k)
        pts = p.get("season_points_actual") or 0
        g, guessed = games_played(logs.get(k), pts, weeks_done)
        est += guessed
        pool.append({"key": k, "name": p["name"], "position": pos, "pro_team": p.get("pro_team"), "points": pts,
                     "games": g, "games_est": guessed, "adp": adp.get(k), "percent_owned": p.get("percent_owned"),
                     "injury_status": None if p.get("injury_status") in (None, "ACTIVE") else p["injury_status"],
                     "_y": predict_log_adp(model, pos, adp.get(k), g * scale, pts * scale)})
    price_pool(pool, model)

    for key in keys:
        lg = leagues.get(key)
        rule, idx = (lg or {}).get("keeperRule"), drafts.get(key)
        if not lg or not rule or not idx:
            continue
        val = PickValue(bigboard, key, len(lg.get("teams") or []) or 12)
        held, initials, mine = {}, set(), None
        for t in lg.get("teams") or []:
            if t.get("is_me"):
                mine = t.get("team_id")
            for p in t.get("roster") or []:
                held[key_fn(p.get("name"), p.get("position"))] = t.get("team_id")
                toks = norm_fn(p.get("name")).split(" ")     # Yahoo shortens some names: "J. Croskey-Merritt"
                if len(toks) > 1 and len(toks[0]) == 1:
                    initials.add((p.get("position"), toks[0], " ".join(toks[1:])))
        listed = {key_fn(p.get("name"), p.get("position")) for p in lg.get("freeAgents") or []}

        def row(p):
            d = idx.get(p["key"])
            cost = max(1, d["round"] - rule["advance"]) if d else rule.get("udfa_round")
            if not cost:
                return None
            hurt = p["games"] * scale <= LOW_GAMES
            g = val.stash(p["proj_adp"], cost, model["log_miss"]["hurt" if hurt else "played"], model["cap"])
            rnd = val.round_of(p["proj_adp"])
            return {"name": p["name"], "position": p["position"], "pro_team": p["pro_team"],
                    "injury_status": p["injury_status"], "return_date": returns.get(p["key"]) if p["injury_status"] else None,
                    "percent_owned": p["percent_owned"], "udfa": not d, "draft_round": d["round"] if d else None,
                    "cost": cost, "proj_adp": round(p["proj_adp"]), "proj_round": rnd, "rounds_saved": cost - rnd,
                    "adp": p["adp"], "points": round(p["points"], 1), "games": p["games"], "games_est": p["games_est"],
                    "ppg": round(p["points"] / p["games"], 1) if p["games"] else None,
                    "uncertain": hurt, "in_fa_list": p["key"] in listed, **g}

        avail, own = [], []
        for p in pool:
            if p["key"] in held:
                if held[p["key"]] == mine and mine is not None:
                    own.append(row(p))
                continue
            toks = norm_fn(p["name"]).split(" ")
            if len(toks) > 1 and (p["position"], toks[0][0], " ".join(toks[1:])) in initials:
                continue                                     # probably that shortened name; don't call him free
            avail.append(row(p))
        order = lambda r: (-r["value"], -r["saved"])                                       # noqa: E731
        own = sorted((r for r in own if r), key=order)
        # names you'd expect to see here, and why they aren't: drafted so early that the keeper price kills it
        pricey = sorted((r for r in avail if r and r["chance"] < MIN_CHANCE and (r["adp"] or 999) <= NAME_ADP),
                        key=lambda r: r["adp"])[:6]
        avail = sorted((r for r in avail if r and r["chance"] >= MIN_CHANCE), key=order)
        now = best_keepers([r for r in own if r["chance"] >= MIN_CHANCE], rule)
        for r in avail:                                      # would he make your best legal keeper set today?
            new = best_keepers(now + [r], rule)
            out = [x for x in now if not any(x is y for y in new)]
            r["beats_mine"] = any(x is r for x in new) and all(r["chance"] >= x["chance"] for x in out)
            r["replaces"] = out[0]["name"] if r["beats_mine"] and out else None
        lg["keeperTargets"] = {"players": avail[:SHOW], "mine": now, "pricey": pricey, "low_games": LOW_GAMES,
                               "model": model.get("accuracy"), "for_season": year + 1}
        print(f"  keeper adds: {key}: {len(avail)} available with keeper value, "
              f"{sum(r['beats_mine'] for r in avail)} better than your current best two"
              + (f"; top: {avail[0]['name']}" if avail else ""))
    if est:
        print(f"  keeper adds: games played estimated for {est} player(s) -- run Update Season Stats, then "
              f"Update Weekly Stats, for {year} to fill in the missing weeks")
