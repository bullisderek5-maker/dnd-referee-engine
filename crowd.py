#!/usr/bin/env python3.11
"""crowd.py (FB-135): how a CROWD reacts to something it can see: a dangerous creature led or ridden into town, a drawn weapon, a spell, a corpse, a brawl.

PUBLIC THREAT 0-5 (data/tables/public_threat.json): a creature's CR and type, or a named 'thing'. Effective threat = public threat x local temper (the zone's kind: jaded city 0.7, jumpy
hamlet 1.3, frontier 1.4) minus mitigations (the beast's trust stage, a visible token such as a collar and leash, a handler's calming check, a Persuasion pass, a small crowd, a familiar
creature). The result picks a reaction: ignore / stare / avoid / flee and shout / guards and refusal / panic and mob, with one logged draw between the two nearest rungs so it is never rigid.
Reference: DMG NPC attitudes and reaction rolls; BG3 civilians who ignore, flee, shout for guards, or call the Watch. DM-only. Never rolls for the party.
"""
import json, math, os

HERE = os.path.dirname(os.path.abspath(__file__))


def table():
    with open(os.path.join(HERE, "data", "tables", "public_threat.json"), encoding="utf8") as fh:
        return json.load(fh)


def threat_of(thing=None, monster=None):
    """Base public threat 0-5 for a creature (monster name) or a named thing (violence_seen, spell_cast...)."""
    T = table()
    if monster:
        import monsters
        m = monsters.get(monster)
        import opposition
        cr = opposition._cr(m.get("cr"))
        ctype = ((m.get("creature_type") or "").lower().split()[-1:] or [""])[0]            # "Large Monstrosity" -> monstrosity
        base = min(T["threat"]["cap"], math.ceil(cr / T["threat"]["cr_divisor"])) if cr >= T["threat"]["tame_beast_cr_floor"] else 0
        return min(T["threat"]["cap"], base + T["threat"]["type_add"].get(ctype, 0)), f"{m['name']} (CR {m.get('cr')}, {ctype})"
    if thing:
        if thing not in T["things"]:
            raise KeyError(f"unknown thing {thing!r}; known: " + ", ".join(T["things"]))
        return T["things"][thing], thing
    raise ValueError("name a --monster or a --thing")


def react(roller, zone_kind="town", thing=None, monster=None, stage="wild", token=False, handler_calm=False, persuasion=False, size=10, familiar=False):
    T = table()
    base, label = threat_of(thing, monster)
    temper = T["temper_by_kind"].get(zone_kind, 1.0)
    mit = T["mitigations"]
    reduce = mit["stage"].get(stage, 0) + (mit["token"] if token else 0) + (mit["handler_calm_pass"] if handler_calm else 0) + (mit["persuasion_pass"] if persuasion else 0) \
        + (mit["crowd_small"] if size <= 3 else 0) + (mit["familiar_creature"] if familiar else 0)
    floor = base // 2 if base >= 2 else 0            # a savage creature is never simply ignored, however tame: threat 3 stays a stare at least, 4 and 5 stay avoided
    eff = max(float(floor), base * temper - reduce)
    lo = int(math.floor(eff)); hi = min(5, lo + 1); frac = eff - lo
    pick, x, tot = roller.draw({str(lo): max(1e-6, 1 - frac) * 100, str(hi): frac * 100} if lo < 5 and frac > 0 else {str(min(5, lo)): 100}, who="crowd", context=f"crowd reacts to {label} in a {zone_kind} (eff threat {eff:.2f})")
    r = T["reactions"][pick]
    cons = T["consequences"].get(r["id"], [])
    calm_dc = T["calm_dc"]["base"] + T["calm_dc"]["per_threat"] * int(pick)
    return {"ok": True, "thing": label, "zone_kind": zone_kind, "public_threat": base, "temper": temper, "mitigations": reduce, "effective": round(eff, 2), "level": int(pick),
            "reaction": r["id"], "says": r["says"], "consequences": cons, "options": T["options"], "calm_dc_dm_only": calm_dc,
            "guards_called": int(pick) >= 3, "service_refused": int(pick) >= 4, "militia": int(pick) >= 5}
