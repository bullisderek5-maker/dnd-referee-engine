#!/usr/bin/env python3.11
"""budget.py: the encounter budget calculator + BOSS SCALING + difficulty dials.

Budget = the 2024 XP budget per character (Low / Moderate / High, from tools/encounter_builder.py BUDGET) x party size (2-5 rescaled).
Bosses are built at HIGH and CAPPED: no single monster above ~1.5x the average party level in CR; hardness comes from mood (FANATIC), terrain, minions,
phases -- not from raw stat blocks.  Dials when a fight rates over budget (applied in this order): fewer monsters -> minions in place of elites ->
lower HP -> split into waves -> an escape/parley option -> a telegraphed attack.
"""
import math
import monsters, pack

BANDS = {"low": 0, "moderate": 1, "high": 2}


def per_character(level, band="moderate"):
    return pack.budget_table()[level][BANDS[band]]


def party_budget(level, size, band="moderate"):
    return per_character(level, band) * size


def cr_cap(level, factor=1.5):
    return math.floor(level * factor)


def monster_xp(name):
    return monsters.get(name)["xp"]


def monster_cr(name):
    return monsters.cr_value(monsters.get(name)["cr"])


def rate(xp, level, size):
    lo, mo, hi = (party_budget(level, size, b) for b in ("low", "moderate", "high"))
    if xp < lo * 0.5:
        return "trivial"
    if xp < mo:
        return "low" if xp <= lo else "low-moderate"
    if xp <= hi:
        return "moderate" if xp <= mo * 1.15 else "high"
    return "over budget"


def build(entry, level, size, band="moderate", boss=False, cap_factor=None):   # B2: cap_factor (opt-in boss_scaling) raises the boss CR cap
    """entry = {"id", "units": [{"monster", "share": 0-1, "role": "minion|standard|elite|boss", "fallback": "Monster", "minion_of": "Monster"}]}.
    Returns a plan {units:[{monster,count,xp_each,mood,role}], xp, budget, rating, dials, notes}."""
    bud = party_budget(level, size, "high" if boss else band)
    cap = cr_cap(level, cap_factor) if cap_factor else cr_cap(level)
    notes, units = [], []
    shares = sum(u.get("share", 1.0) for u in entry["units"]) or 1.0
    for u in entry["units"]:
        name = u["monster"]
        role = u.get("role", "standard")
        if monster_cr(name) > cap:
            fb = u.get("fallback")
            notes.append(f"boss cap: {name} (CR {monsters.get(name)['cr']}) exceeds CR {cap} for a level-{level} party" + (f"; using {fb} + FANATIC mood + minions" if fb else "; clamped"))
            name = fb or name
        xp_each = monster_xp(name)
        want = bud * u.get("share", 1.0) / shares
        count = u.get("count") or max(1, int(round(want / max(1, xp_each))))
        count = min(count, u.get("max_count", 2 * size + 2))          # a table never throws a crowd the map and the action economy cannot carry
        if role == "boss":
            count = 1
        units.append({"monster": name, "count": count, "xp_each": xp_each, "role": role, "mood": {"fixed": "FANATIC"} if role == "boss" else None,
                      "minion_of": u.get("minion_of"), "hp_mode": "average"})
    plan = {"entry": entry["id"], "level": level, "size": size, "band": "high(boss)" if boss else band, "budget": bud, "units": units, "dials": [], "notes": notes, "waves": 1,
            "escape_option": False, "telegraphed": False}
    plan["xp"] = sum(u["count"] * u["xp_each"] for u in units)
    plan["rating"] = rate(plan["xp"], level, size)
    return plan


def apply_dials(plan, limit_band="high"):
    """Walk the dials until the plan rates at or under `limit_band` (never touches the boss unit's presence)."""
    lim = party_budget(plan["level"], plan["size"], limit_band)
    dials = plan["dials"]

    def total():
        return sum(u["count"] * u["xp_each"] for u in plan["units"])
    # 1 fewer monsters (non-boss)
    while total() > lim:
        cand = [u for u in plan["units"] if u["role"] != "boss" and u["count"] > 1]
        if not cand:
            break
        u = max(cand, key=lambda u: u["count"] * u["xp_each"])
        u["count"] -= 1
        if "fewer monsters" not in dials:
            dials.append("fewer monsters")
    # 2 minions in place of elites
    if total() > lim:
        for u in plan["units"]:
            if u["role"] == "elite" and u.get("minion_of"):
                u.update(monster=u["minion_of"], xp_each=monster_xp(u["minion_of"]), role="minion")
                if "minions in place of elites" not in dials:
                    dials.append("minions in place of elites")
    # 3 lower HP
    if total() > lim:
        for u in plan["units"]:
            u["hp_mode"] = "reduced (x0.75)"
        dials.append("lower HP (x0.75)")
        plan["hp_factor"] = 0.75
    # 4 waves
    if total() > lim:
        plan["waves"] = 2
        dials.append("split into 2 waves")
    # 5 escape / parley, 6 telegraph
    if total() > lim:
        plan["escape_option"] = True
        dials.append("escape or parley option")
        plan["telegraphed"] = True
        dials.append("telegraphed big attack")
    plan["xp"] = total()
    eff = plan["xp"] / (2 if plan["waves"] == 2 else 1)
    plan["rating"] = rate(int(eff), plan["level"], plan["size"])
    return plan
