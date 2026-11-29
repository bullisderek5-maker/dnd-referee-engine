#!/usr/bin/env python3.11
"""triggers.py: preplanned triggers on scenes, locations (checkpoints) and NPCs.   {id, when, odds | threshold, effect}

  when      {tags: [...any of...], all_tags: [...], mood_at_least: BAND, mood_at_most: BAND, flag: name, not_flag: name, scene_type: [..], part: [..], attitude: [..]}
  odds      probability 0-1 (one logged weighted draw)   OR   threshold {stat, op, value} evaluated deterministically on the world stats
  effect    {fight, alert: +n, mood_shift: +/-n, attitude_step: +/-1, clock: id, flag: name, xp: {tier, source}, note: text, hydrate: true}

EVERY trigger is evaluated against EVERY player action's tags each turn, and EVERY evaluation is returned (and logged as a TRIG event) as one of:
not_applicable / missed (odds draw failed) / fired.
"""
import mood as M

OPS = {">=": lambda a, b: a >= b, ">": lambda a, b: a > b, "<=": lambda a, b: a <= b, "<": lambda a, b: a < b, "==": lambda a, b: a == b}


def _band_idx(b):
    return M.bands().index(b)


def applicable(trigger, ctx):
    w = trigger.get("when", {})
    tags = set(ctx.get("tags", []))
    if w.get("tags") and not (tags & set(w["tags"])):
        return False, "no matching tag"
    if w.get("all_tags") and not set(w["all_tags"]) <= tags:
        return False, "missing tags"
    band = ctx.get("mood_band")
    if "mood_at_least" in w:
        if band is None:
            band = "STEADY" if w.get("assume_steady", True) else None
        if band is None or _band_idx(band) < _band_idx(w["mood_at_least"]):
            return False, f"mood {band} below {w['mood_at_least']}"
    if "mood_at_most" in w and band is not None and _band_idx(band) > _band_idx(w["mood_at_most"]):
        return False, f"mood {band} above {w['mood_at_most']}"
    flags = ctx.get("flags", {})
    if w.get("flag") and not flags.get(w["flag"]):
        return False, f"flag {w['flag']} not set"
    if w.get("not_flag") and flags.get(w["not_flag"]):
        return False, f"flag {w['not_flag']} set"
    if w.get("scene_type") and ctx.get("scene_type") not in w["scene_type"]:
        return False, "scene type"
    if w.get("part") and ctx.get("part") not in w["part"]:
        return False, "time of day"
    if w.get("attitude") and ctx.get("attitude") not in w["attitude"]:
        return False, "attitude"
    th = trigger.get("threshold")
    if th:
        val = ctx.get("stats", {}).get(th["stat"], 0)
        if not OPS[th["op"]](val, th["value"]):
            return False, f"{th['stat']}={val} not {th['op']} {th['value']}"
    return True, "conditions met"


def evaluate(triggers, ctx, roller, source, log=None):
    """Evaluate a list of triggers. ctx carries tags, mood_band, flags, scene_type, part, attitude, stats. Returns [result]."""
    out = []
    for tr in triggers or []:
        ok, why = applicable(tr, ctx)
        res = {"id": tr["id"], "source": source, "applicable": ok, "why": why, "odds": tr.get("odds"), "fired": False, "effect": tr.get("effect"), "outcome": "not_applicable"}
        if ok:
            if tr.get("odds") is not None and not tr.get("threshold"):
                p = max(0.0, min(1.0, float(tr["odds"])))
                pick, x, tot = roller.draw({"fire": p, "miss": 1 - p}, who=source, context=f"trigger {tr['id']} (odds {p})")
                res["fired"] = pick == "fire"
                res["outcome"] = "fired" if res["fired"] else "missed"
                res["x"] = round(x, 4)
            else:
                res["fired"] = True; res["outcome"] = "fired"
        out.append(res)
        if log:
            log(res)
    return out
