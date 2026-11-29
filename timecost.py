#!/usr/bin/env python3.11
"""timecost.py: the BEAT-COST TABLE (v2.1 item M, data/time_costs.json).  No beat is free.
Combat is charged by ROUNDS (6 s per round, charged as rounds end).  Out of combat each beat costs its table time.  Costs are only charged while a game is activated (mode live/DM)."""
import math
import common

_C = {"mt": None, "d": None}


def table():
    import os
    p = common.static_path("time_costs.json")
    mt = os.path.getmtime(p)
    if _C["mt"] != mt:
        import json
        _C["d"], _C["mt"] = json.load(open(p, encoding="utf8")), mt
    return _C["d"]


def game_of(st):
    return ((st or {}).get("campaign") or {}).get("game")


def active(st):
    g = game_of(st)
    return bool(g and g.get("mode") in ("live", "DM"))


def paused_fact(st):
    """FB-151: a game with a running clock whose mode is not live/DM charges no beat time. Say so (DM-only) instead of skipping silently."""
    g = game_of(st)
    if not g or g.get("t") is None or g.get("mode") in ("live", "DM"):
        return None
    return {"type": "CLOCK_PAUSED", "dm_only": True, "mode": g.get("mode"),
            "note": f"game mode is '{g.get('mode')}', so this beat cost NO time. If you are playing, run `go` (or `campaign open <scope>`) to put the game back in live mode."}


def in_combat(st):
    enc = (st or {}).get("encounter")
    return bool(enc and enc.get("active") and enc.get("order"))


def skill_s(skill):
    T = table()["skills_s"]
    return T.get(skill, T["default"])


def dialogue_s(words, long=False):
    D = table()["dialogue"]
    n = len(str(words or "").split())
    return D["long_s"] if (long or n > D["long_if_words_over"]) else D["short_s"]


def room_search_s(tier=None):
    S = table()["search"]
    return {"very_easy": S["room_min_s"], "easy": S["room_min_s"], "medium": S["room_default_s"], "hard": S["room_max_s"], "very_hard": S["room_max_s"]}.get(tier or "medium", S["room_default_s"])


def move_s(cost_ft, speed_ft):
    """Out-of-combat walking: feet at the creature's speed (feet per 6 s round), at least one round."""
    per_round = max(5, speed_ft)
    return max(table()["out_of_combat_action_s"], int(math.ceil(cost_ft / per_round)) * 6)


def travel_s(miles, pace="normal", terrain="road"):
    T = table()["travel"]
    mph = T["pace_mph"][pace] * T["terrain_mult"].get(terrain, 1.0)
    return int(round(miles / mph * 3600))
