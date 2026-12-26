#!/usr/bin/env python3
"""Synthetic tests for keeper_targets.py. Run: python test_keeper_targets.py"""
import json
import os
import tempfile

import keeper_targets as K

here = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(here, "keeper_model.json")
norm = lambda n: str(n or "").lower().replace(".", "")            # noqa: E731
key = lambda n, p: norm(n)                                        # noqa: E731


def pl(name, pos, pts, own=50, inj="ACTIVE"):
    return {"name": name, "position": pos, "pro_team": "X", "season_points_actual": pts, "percent_owned": own,
            "injury_status": inj}


# 200 filler players give the pool and the pick-value curve a realistic shape
FILL = [(f"Filler{i} Man{i}", ("RB", "WR", "WR", "TE", "QB")[i % 5], i + 1) for i in range(200)]
board = {"players": [{"name": n, "pos": p, "avgRank": r, "warByLeague": {"kepners": 100 - r, "miami": 60 - r}}
                     for n, p, r in FILL] + [
    {"name": "Late Star", "pos": "RB", "avgRank": 150, "warByLeague": {"kepners": -50, "miami": -60}},
    {"name": "Early Bust", "pos": "WR", "avgRank": 5, "warByLeague": {"kepners": 95, "miami": 55}}]}
ros = {"current_week": 16, "players": [pl(n, p, max(5, 230 - r)) for n, p, r in FILL] + [
    pl("Late Star", "RB", 240), pl("Early Bust", "WR", 10, inj="INJURY_RESERVE"), pl("Free Gem", "RB", 235),
    pl("Taken Guy", "RB", 260), pl("Jacory Croskey", "RB", 250), pl("Some Kicker", "K", 150)]}
drafts = {k: {"late star": {"round": 14}, "early bust": {"round": 1}, "taken guy": {"round": 12}} for k in ("kepners", "miami")}


def run():
    roster = [{"name": n, "position": p} for n, p, _ in FILL] + [{"name": "J. Croskey", "position": "RB"}]
    def lg(rule):
        return {"keeperRule": rule, "freeAgents": [{"name": "Free Gem", "position": "RB"}],
                "teams": [{"team_id": 1, "is_me": True, "roster": [{"name": "Taken Guy", "position": "RB"}]},
                          {"team_id": 2, "roster": roster}] + [{"team_id": i, "roster": []} for i in range(3, 13)]}
    L = {"kepners": lg({"advance": 2, "count": 2, "udfa_round": None, "udfa_max": 0}),
         "miami": lg({"advance": 3, "count": 2, "udfa_round": 13, "udfa_max": 1}), "zimmer": {"teams": []}}
    old = os.getcwd()
    with tempfile.TemporaryDirectory() as d:                      # no weekly files here: games get estimated
        os.chdir(d)
        try:
            K.attach_keeper_targets(L, drafts, ros, board, 2026, key, norm, model_file=MODEL)
        finally:
            os.chdir(old)
    return L


L = run()
kep, mia = L["kepners"]["keeperTargets"], L["miami"]["keeperTargets"]
names = lambda t: [r["name"] for r in t["players"]]               # noqa: E731
row = lambda t, n: next(r for r in t["players"] if r["name"] == n)  # noqa: E731
checks = {
    "dropped late-round breakout is found": "Late Star" in names(kep),
    "found even though Yahoo's list omits him": row(kep, "Late Star")["in_fa_list"] is False,
    "Kepners cost = round - 2": row(kep, "Late Star")["cost"] == 12,
    "Miami cost = round - 3": row(mia, "Late Star")["cost"] == 11,
    "undrafted never shown in Kepners": not any(r["udfa"] for r in kep["players"]),
    "undrafted costs R13 in Miami": row(mia, "Free Gem")["cost"] == 13,
    "rostered player not offered": "Taken Guy" not in names(kep),
    "my own player used as the bar": [r["name"] for r in kep["mine"]] == ["Taken Guy"],
    "shortened Yahoo name not called free": "Jacory Croskey" not in names(mia),
    "kickers ignored": "Some Kicker" not in names(mia),
    "R1 bust listed as over-priced, not as an add": "Early Bust" not in names(kep) and "Early Bust" in [r["name"] for r in kep["pricey"]],
    "an open keeper slot counts as an upgrade": row(kep, "Late Star")["beats_mine"] is True,
    "non-keeper league untouched": "keeperTargets" not in L["zimmer"],
    "chances are probabilities": all(0 <= r["chance"] <= 1 for t in (kep, mia) for r in t["players"]),
    "only one undrafted keeper allowed": sum(r["udfa"] for r in K.best_keepers(
        [{"value": 9, "saved": 1, "udfa": True}, {"value": 8, "saved": 1, "udfa": True}, {"value": 1, "saved": 1, "udfa": False}],
        {"count": 2, "udfa_max": 1})) == 1,
    "games: blanks filled from missing points": K.games_played({1: 10.0, 2: 10.0}, 50, 6) == (5, True),
    "games: complete log used as is": K.games_played({1: 10.0, 2: 0.0, 3: 5.0}, 15, 3) == (2, False),
}
for n, ok in checks.items():
    print("PASS" if ok else "FAIL", n)
raise SystemExit(0 if all(checks.values()) else 1)
