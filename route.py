#!/usr/bin/env python3.11
"""route.py: the ROUTE (azimuth + ordered checkpoints) and the LOOK-AHEAD rule.

Each checkpoint = gate + setting + event table + enemy table (by XP budget) + cast + triggers + discoveries (3 clues each) + rewards + exit state.
LOOK-AHEAD: when the party enters checkpoint N, N+1 and N+2 must already be complete; otherwise the activation board is RED and `status` lists what to build.
"""
import monsters, budget, mood as M

REQUIRED = ["gate", "setting", "event_table", "enemy_table", "cast", "triggers", "discoveries", "rewards", "exit"]


def checkpoints(spine):
    return sorted((spine or {}).get("checkpoints", []), key=lambda c: c["n"])


def missing_parts(cp, cast_ids=()):
    """What is missing from one checkpoint (list of human-readable fixes)."""
    probs = []
    for k in REQUIRED:
        if not cp.get(k):
            probs.append(f"{cp['id']}: missing {k}")
    g = cp.get("gate") or {}
    for k in ("dice", "on_schedule", "delayed", "divert"):
        if cp.get("gate") and k not in g:
            probs.append(f"{cp['id']}: gate missing {k}")
    et = cp.get("event_table") or {}
    if et and len(et.get("entries", [])) < 6:
        probs.append(f"{cp['id']}: event table has {len(et.get('entries', []))} entries (need >= 6; a d12 table is expected)")
    en = cp.get("enemy_table") or {}
    if cp.get("enemy_table"):
        if not en.get("entries"):
            probs.append(f"{cp['id']}: enemy table has no entries")
        for e in en.get("entries", []):
            for u in e.get("units", []):
                try:
                    monsters.get(u["monster"])
                except Exception:
                    probs.append(f"{cp['id']}: enemy {u['monster']!r} is not in the monster database")
    for d in cp.get("discoveries", []):
        if len(d.get("clues", [])) < 3:
            probs.append(f"{cp['id']}: discovery {d.get('id')} has {len(d.get('clues', []))} clues (three-clue rule)")
    for nid in cp.get("cast", []):
        if cast_ids and nid not in cast_ids:
            probs.append(f"{cp['id']}: cast member {nid} has no definition in cast.json")
    if cp.get("rewards") and not cp["rewards"].get("xp"):
        probs.append(f"{cp['id']}: rewards list no XP values")
    ex = cp.get("exit") or {}
    if cp.get("exit") and ("next" not in ex or "flags" not in ex):
        probs.append(f"{cp['id']}: exit needs flags and next gate")
    return probs


def complete(cp, cast_ids=()):
    return not missing_parts(cp, cast_ids)


def lookahead(spine, current, cast_ids=()):
    """Checkpoints current .. current+2 must be complete (current itself, N+1, N+2).  Returns (ok, problems)."""
    cps = checkpoints(spine)
    probs = []
    for n in (current, current + 1, current + 2):
        cp = next((c for c in cps if c["n"] == n), None)
        if cp is None:
            if n <= len(cps) or n == current:
                probs.append(f"checkpoint {n} does not exist")
            continue
        probs += missing_parts(cp, cast_ids)
    return not probs, probs


def build_status(spine, current, cast_ids=()):
    cps = checkpoints(spine)
    out = []
    for c in cps:
        mp = missing_parts(c, cast_ids)
        out.append({"id": c["id"], "n": c["n"], "name": c["name"], "complete": not mp, "missing": mp})
    ok, probs = lookahead(spine, current, cast_ids)
    return {"current": current, "lookahead_ok": ok, "lookahead_problems": probs, "checkpoints": out, "board": "GREEN" if ok else "RED"}


def resolve_gate(cp, game, roller, ctx=None):
    """Gate roll: on schedule / delayed / diverted, driven by time, weather, noise and the drift meter."""
    ctx = ctx or {}
    g = cp["gate"]
    mods = []
    part = ctx.get("part")
    if part in ("night", "small_hours"):
        mods.append(("travelling at night", cp.get("setting", {}).get("mods", {}).get("night_gate", -1)))
    w = (game.get("weather") or {}).get("today") or {}
    mult = (w.get("hooks") or {}).get("travel_pace_mult", 1.0)
    if mult < 0.5:
        mods.append((f"{w.get('state')} (pace x{mult})", -2))
    elif mult < 0.8:
        mods.append((f"{w.get('state')} (pace x{mult})", -1))
    alert = game["flags"].get("alert", 0) if isinstance(game["flags"].get("alert", 0), int) else 0
    if alert >= 6:
        mods.append(("high alert", -2))
    elif alert >= 3:
        mods.append(("raised alert", -1))
    drift = ctx.get("drift", 0)
    if drift >= 8:
        mods.append(("drift (the party has wandered)", -1))
    r = roller.roll(g["dice"], who="route", context=f"gate {cp['id']}")
    total = r["total"] + sum(m for _, m in mods)
    out = "on_schedule" if total >= g["on_schedule"] else "delayed" if total >= g["delayed"] else "diverted"
    res = {"type": "GATE", "checkpoint": cp["id"], "outcome": out, "roll_dm_only": r["total"], "mods_dm_only": mods, "total_dm_only": total}
    if out == "delayed":
        res["delay_hours"] = g.get("delay_hours", 4)
    if out == "diverted":
        res["divert"] = g["divert"]
    return res


def pick_event(cp, roller, who="route"):
    et = cp["event_table"]
    tot = roller.roll(et["dice"], who=who, context=f"event table {cp['id']}")["total"]
    best = et["entries"][0][1]
    for key, val in et["entries"]:
        if tot >= key:
            best = val
    return {"type": "EVENT", "checkpoint": cp["id"], "roll_dm_only": tot, "event": best}


def pick_enemy_entry(cp, roller, who="route"):
    ents = cp["enemy_table"]["entries"]
    key = roller.draw({str(i): e.get("weight", 1) for i, e in enumerate(ents)}, who=who, context=f"enemy table {cp['id']}")[0]
    return ents[int(key)]


def plan_encounter(cp, level, size, roller, boss=None):
    e = pick_enemy_entry(cp, roller)
    b = bool(e.get("boss")) if boss is None else boss
    plan = budget.build(e, level, size, band=cp["enemy_table"].get("band", "moderate"), boss=b)
    return budget.apply_dials(plan, "high")
