#!/usr/bin/env python3.11
"""xp.py: the XP ENGINE (rewarding more than killing).

XP is a SHARE of the XP the party needs for its next level (so it scales by itself): Minor 2%, Standard 5%, Major 10%, Milestone 15% (data/xp_config.json, tunable).
Sources: quest objective, discovery, social outcome (= the fight it replaces), stealth/heist by tier, skill use (first success per skill per session),
combat/hazards (monster XP x 0.5), own-initiative action.  Target mix per level: ~40% combat/hazards, ~60% everything else (reported by mix()).
PIVOT-DISTANCE MULTIPLIER from the Director's tag: on-route 1.00, adjacent 0.75, tangent 0.50, off-route 0.25 with a floor of ONE Minor award.  Never negative.
Every award is an XP event: source, tier, multiplier, distance tag -> returned as a fact and logged.
"""
import json, os
import common

_C = {"mt": None, "d": None}
XP_TO_LEVEL = [0, 300, 900, 2700, 6500, 14000, 23000, 34000, 48000, 64000, 85000, 100000, 120000, 140000, 165000, 195000, 225000, 265000, 305000, 355000]   # SRD 5.2.1 Character Advancement


def table():
    """Pursuit XP (FB-139, opt-in): a campaign's retuned thresholds when pursuit_xp.enabled; otherwise the SRD table above, unchanged."""
    try:
        import xp_channels as _XC
        t = _XC.xp_table()
        if t:
            return t
    except Exception:
        pass
    return XP_TO_LEVEL


def config():
    p = common.static_path("xp_config.json")
    mt = os.path.getmtime(p)
    if _C["mt"] != mt:
        _C["d"], _C["mt"] = json.load(open(p, encoding="utf8")), mt
    return _C["d"]


def level_for_xp(xp):
    lv = 1
    for i, need in enumerate(table()):
        if xp >= need:
            lv = i + 1
    return min(lv, 20)


def xp_needed_for_next(level):
    """XP the party must earn to go from `level` to the next (e.g. level 5 -> 6 = 14000 - 6500 = 7500)."""
    if level >= 20:
        return 0
    t = table()
    return t[level] - t[level - 1]


def new_ledger(level=1):
    return {"xp": table()[level - 1], "events": [], "skills_seen": [], "by_source": {}, "level_start_xp": table()[level - 1]}


def tier_xp(level, tier):
    c = config()
    return int(round(xp_needed_for_next(level) * c["tiers"][tier]))


def multiplier(tag):
    return config()["distance_multiplier"][tag]


def award(ledger, level, source, tier=None, tag="on-route", note="", base_xp=None, session_skill=None):
    """Compute and record one award. tier in minor/standard/major/milestone, or base_xp for combat (monster XP x 0.5). Returns an XP-event fact."""
    c = config()
    if tag not in c["distance_multiplier"]:
        raise ValueError(f"unknown distance tag {tag!r}; use {', '.join(c['distance_multiplier'])}")
    if session_skill is not None:
        if session_skill in ledger["skills_seen"]:
            return {"type": "XP", "awarded": 0, "source": source, "reason": f"first success of {session_skill} this session already counted", "total": ledger["xp"]}
        ledger["skills_seen"].append(session_skill)
    if base_xp is None:
        if tier not in c["tiers"]:
            raise ValueError(f"unknown XP tier {tier!r}; use {', '.join(c['tiers'])}")
        base = tier_xp(level, tier)
    else:
        base = int(round(base_xp * c["combat_factor"]))
    mult = multiplier(tag)
    amount = int(round(base * mult))
    floor_applied = False
    if tag == "off-route" and c["off_route_floor"]:
        floor = tier_xp(level, "minor")
        if amount < floor:
            amount, floor_applied = floor, True
    amount = max(0, amount)
    ledger["xp"] += amount
    ledger["by_source"][source] = ledger["by_source"].get(source, 0) + amount
    ev = {"type": "XP", "awarded": amount, "source": source, "tier": tier or "combat", "base": base, "multiplier": mult, "distance_tag": tag, "floor_applied": floor_applied,
          "note": note, "total": ledger["xp"], "level_now": level_for_xp(ledger["xp"])}
    ledger["events"].append({k: v for k, v in ev.items() if k != "type"})
    if ev["level_now"] > level:
        ev["LEVEL_UP_AVAILABLE"] = ev["level_now"]
    return ev


def mix(ledger):
    """Share of XP from combat/hazards vs everything else (target ~40/60)."""
    tot = sum(ledger["by_source"].values()) or 1
    comb = sum(v for k, v in ledger["by_source"].items() if k in ("combat", "hazard"))
    return {"combat_hazard": round(comb / tot, 3), "other": round(1 - comb / tot, 3), "total_awarded": tot}


def award_amount(ledger, level, source, amount, note="", tag="on-route"):
    """FB-47: record an award of an ALREADY-COMPUTED amount (the rest-XP ledger converts weighted units itself and enforces its own caps).
    Not for combat (combat goes through award(base_xp=...) once per encounter). Never negative; use correct() to reverse."""
    amount = max(0, int(amount))
    ledger["xp"] += amount
    ledger["by_source"][source] = ledger["by_source"].get(source, 0) + amount
    ev = {"type": "XP", "awarded": amount, "source": source, "tier": "ledger", "base": amount, "multiplier": 1.0, "distance_tag": tag, "floor_applied": False,
          "note": note, "total": ledger["xp"], "level_now": level_for_xp(ledger["xp"])}
    ledger["events"].append({k: v for k, v in ev.items() if k != "type"})
    if ev["level_now"] > level:
        ev["LEVEL_UP_AVAILABLE"] = ev["level_now"]
    return ev


def correct(ledger, level, source, amount, note=""):
    """FB-47 CORRECTION EVENT: take back `amount` XP previously awarded under `source` (an audit row, never silent; the ledger never goes below the level-start XP)."""
    amount = max(0, min(int(amount), ledger["by_source"].get(source, 0), max(0, ledger["xp"] - ledger.get("level_start_xp", 0))))
    ledger["xp"] -= amount
    ledger["by_source"][source] = ledger["by_source"].get(source, 0) - amount
    ev = {"type": "XP", "awarded": -amount, "correction": True, "source": source, "tier": "correction", "note": note, "total": ledger["xp"], "level_now": level_for_xp(ledger["xp"])}
    ledger["events"].append({k: v for k, v in ev.items() if k != "type"})
    return ev
