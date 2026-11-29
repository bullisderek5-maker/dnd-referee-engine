#!/usr/bin/env python3.11
"""mood.py: the six-band MOOD system (PANIC COWARD WARY STEADY AGGRESSIVE FANATIC), rolled per creature at combat start.

mood_roll = d20 + creature_lean + situation_mods  ->  band (<=3, 4-7, 8-11, 12-15, 16-19, 20+).  Saved on the combatant as
mood = {baseline, current, score, d20, lean, mods[], fixed, history[]}.  Every roll and every dynamic shift goes through the
logged dice service.  All numbers live in data/mood_matrix.json (editable).  ai.py consumes the matrix as the PRIORITY FILTER
(BLUEPRINT_v2 section 3b): weight = base x mood_multiplier(category) x situation x expected_value, one logged weighted draw.
"""
import json, os
import common

_CACHE = {"mtime": None, "data": None}


def matrix():
    p = common.static_path("mood_matrix.json")
    mt = os.path.getmtime(p)
    if _CACHE["mtime"] != mt:
        _CACHE["data"], _CACHE["mtime"] = common.load_static("mood_matrix.json"), mt
    return _CACHE["data"]


def bands():
    return matrix()["bands"]


def band_for_score(score):
    th = matrix()["band_thresholds"]
    for b in bands():
        if score <= th[b]:
            return b
    return bands()[-1]


def shift_band(band, delta):
    bs = bands()
    return bs[common.clamp(bs.index(band) + delta, 0, len(bs) - 1)]


def lean_for(c):
    m = matrix()["leans"]
    if c.get("mood_lean") is not None:
        return int(c["mood_lean"]), "pack/record override"
    role = c.get("creature_role") or ("boss" if c.get("is_boss") else None)
    if role in m["role"] and m["role"][role]:
        return m["role"][role], f"role {role}"
    ctype = str(c.get("creature_type") or "")
    for t, v in m["by_type"].items():
        if t.lower() in ctype.lower():
            return v, f"type {t}"
    nm = str(c.get("monster_key") or c.get("template") or c.get("name") or "").lower()
    for k, v in sorted(m["by_name"].items(), key=lambda kv: -len(kv[0])):
        if k in nm:
            return v, f"name~{k}"
    return m["default"], "default"


def _side(rules, c, include_self=False):
    return [o for o in rules.enc["combatants"].values() if o["side"] == c["side"] and (include_self or o["id"] != c["id"])]


def _is_down(o):
    return o["dead"] or o["fled"] or o.get("surrendered") or o["hp"] <= 0


def situation_mods(rules, c):
    s = matrix()["situation"]
    enc = rules.enc
    mods = []
    allies = [o for o in rules.allies_of(c, include_self=True) if not _is_down(o)]
    foes = [o for o in rules.enemies_of(c) if o["hp"] > 0]
    if allies and foes:
        ratio = len(foes) / len(allies)
        pick = 0
        for tier in s["outnumbered"]:
            if ratio >= tier["ratio_ge"]:
                pick = tier["mod"]
        if pick:
            mods.append((f"outnumbered {len(foes)}:{len(allies)}", pick))
    if c.get("unaware") or c.get("ambushed"):
        mods.append(("ambushed/surprised", s["ambushed"]))
    if c.get("defending_home") or (enc.get("mood_context") or {}).get("defending_home"):
        mods.append(("defending home", s["defending_home"]))
    leaders = [o for o in enc["combatants"].values() if o.get("is_leader") and o["side"] == c["side"]]
    if leaders and not c.get("is_leader"):
        if any(not _is_down(l) for l in leaders):
            mods.append(("leader present", s["leader_present"]))
        else:
            mods.append(("leader absent", s["leader_absent"]))
    down = [o for o in _side(rules, c) if _is_down(o)]
    if down:
        mods.append((f"{len(down)} ally down", s["ally_down_each"] * len(down)))
    for p in enc["combatants"].values():
        if p["side"] != c["side"] and (p.get("terrifying") or (p.get("rage") and p.get("size") in ("Large", "Huge", "Gargantuan"))):
            mods.append((f"terrifying display ({p['name']})", s["terrifying_display"])); break
    return mods


def _snapshot(rules, c):
    allies = [o for o in _side(rules, c) if _is_down(o)]
    pcs_down = [o for o in rules.enc["combatants"].values() if o["side"] != c["side"] and o["hp"] <= 0]
    leaders = [o for o in rules.enc["combatants"].values() if o.get("is_leader") and o["side"] == c["side"] and o["id"] != c["id"]]
    return {"allies_down": len(allies), "pcs_down": len(pcs_down), "leader_down": bool(leaders) and all(_is_down(l) for l in leaders),
            "bloodied": rules.bloodied(c)}


def roll_mood(rules, roller, c, force_log=True):
    """Roll the opening mood for one creature. Returns a fact dict."""
    spec = c.get("mood_spec") or {}
    lean, why = lean_for(c)
    if spec.get("fixed"):
        band = spec["fixed"].upper()
        c["mood"] = {"baseline": band, "current": band, "score": None, "d20": None, "lean": lean, "mods": [], "fixed": True,
                     "history": [{"event": "fixed by pack/record", "band": band}]}
        c["mood_seen"] = _snapshot(rules, c)
        roller.log.append({"kind": "mood", "who": c["id"], "event": "fixed", "band": band}) if roller.log_enabled else None
        return {"type": "mood_set", "who": c["id"], "baseline": band, "fixed": True, "dm_only": True}
    mods = situation_mods(rules, c)
    r = roller.roll("d20", who=c["id"], context="mood roll (opening)")
    score = r["total"] + lean + sum(m for _, m in mods)
    band = band_for_score(score)
    c["mood"] = {"baseline": band, "current": band, "score": score, "d20": r["total"], "lean": lean, "lean_why": why,
                 "mods": [list(m) for m in mods], "fixed": False,
                 "history": [{"event": "opening roll", "band": band, "score": score}]}
    c["mood_seen"] = _snapshot(rules, c)
    if roller.log_enabled:
        roller.log.append({"kind": "mood", "who": c["id"], "event": "opening", "d20": r["total"], "lean": lean, "mods": mods, "score": score, "band": band})
    return {"type": "mood_set", "who": c["id"], "baseline": band, "score": score, "d20": r["total"], "lean": lean, "mods": mods, "dm_only": True}


def roll_encounter(rules, roller, only_missing=True):
    facts = []
    for c in rules.enc["combatants"].values():
        if c["side"] == "enemy" and not c["dead"] and not c["fled"] and (not only_missing or not c.get("mood")):
            facts.append(roll_mood(rules, roller, c))
    return facts


def _shift_spec(c, trigger):
    sh = matrix()["shifts"]
    spec = dict(sh[trigger])
    if (c["mood"].get("lean") or 0) >= 4:
        spec.update(sh["fanatic_lean_overrides"].get(trigger, {}))
    return spec


def apply_shift(roller, c, trigger, note=""):
    """One logged weighted draw: shift or stay. Returns a fact (or None if the creature has no mood / fixed)."""
    m = c.get("mood")
    if not m or m.get("fixed"):
        return None
    spec = _shift_spec(c, trigger)
    if spec["chance"] <= 0 or spec["delta"] == 0:
        return None
    pick, x, tot = roller.draw({"shift": spec["chance"], "stay": 1 - spec["chance"]}, who=c["id"], context=f"mood shift: {trigger}")
    old = m["current"]
    if pick == "shift":
        m["current"] = shift_band(old, spec["delta"])
    m["history"].append({"event": trigger, "draw": pick, "from": old, "to": m["current"], "note": note})
    return {"type": "mood_shift", "who": c["id"], "trigger": trigger, "from": old, "to": m["current"], "shifted": pick == "shift", "dm_only": True}


def update_triggers(rules, roller, c):
    """Fire shifts for everything that changed since this creature last looked. Called at the start of its turn."""
    m = c.get("mood")
    if not m:
        return []
    facts = []
    now = _snapshot(rules, c)
    was = c.get("mood_seen") or now
    for _ in range(min(2, max(0, now["allies_down"] - was["allies_down"]))):
        facts.append(apply_shift(roller, c, "ally_falls"))
    if now["leader_down"] and not was["leader_down"] and not c.get("is_leader"):
        facts.append(apply_shift(roller, c, "leader_dies"))
    if now["bloodied"] and not was["bloodied"]:
        facts.append(apply_shift(roller, c, "self_bloodied"))
    if now["pcs_down"] > was["pcs_down"]:
        facts.append(apply_shift(roller, c, "party_member_drops"))
    for ev in c.pop("pending_mood", []) or []:
        if ev in matrix()["shifts"]:
            facts.append(apply_shift(roller, c, ev))
    c["mood_seen"] = now
    return [f for f in facts if f]


def queue_event(c, event):
    """Mark an event (big_crit, rally, intimidation_success, surrender_offer) to be resolved at the creature's next look."""
    c.setdefault("pending_mood", []).append(event)


def category_multipliers(c, rules):
    """Return ({category: multiplier}, notes) for this creature's CURRENT band including conditional flee multipliers."""
    band = c["mood"]["current"]
    mult = dict(matrix()["matrix"][band])
    notes = []
    fm = matrix()["flee_modifiers"].get(band)
    if fm:
        pct = c["hp"] * 100 / c["max_hp"]
        fallen = _snapshot(rules, c)["allies_down"] > 0
        if pct < fm["hp_below_pct"] or (fm.get("or_ally_fell") and fallen):
            mult["FLEE"] *= fm["mult"]
            notes.append(f"FLEE x{fm['mult']} (hp {pct:.0f}%" + (", ally fell" if fallen else "") + ")")
    return mult, notes


def category_of(name, kind=None):
    ac = matrix()["action_categories"]
    if name in ac["by_name"]:
        return ac["by_name"][name]
    return ac["by_kind"].get(kind, "ATTACK")
