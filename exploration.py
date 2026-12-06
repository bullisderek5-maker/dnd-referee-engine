#!/usr/bin/env python3.11
"""exploration.py (DMG-2024 build, area 8, GENERAL, every campaign): the EXPLORATION ENGINE.  Works beside the existing `travel` command (Session.travel:
miles and time), weather.py (precipitation/wind states), environment.py (where the party is) and pursuit.py (fled creatures).

  * pace(pace, terrain, road)       SRD travel pace: miles/hour/day, the pace's check effects (fast = Disadvantage on Perception/Survival/Stealth,
                                    normal = Stealth Disadvantage, slow = Advantage on Perception/Survival), capped by the terrain's max pace
                                    (+1 step on a good road), extended travel (Con save DC 10 + 1 per hour past 8, altitude doubles hours).
  * navigate / forage               Wisdom (Survival) vs the terrain's Navigation / Foraging DC (logged); a failed navigation leaves the party astray
                                    1d6 hours; foraging yields 1d6 + Wis person-days of food (and water where there is water).
  * encounter_distance(terrain)     SRD dice per terrain.
  * marching order                  front / middle / rear with what each rank means; who spots ambush and who trips the trap.
  * light(sources, darkvision)      the light level at a range from carried sources; darkvision steps it up; what that does to Perception.
  * environment(effect, ...)        SRD environmental effects (extreme cold/heat, altitude, deep/frigid water, precipitation, ice, wind) as save calls,
                                    plus the campaign's own regional conditions (dmg_profile exploration.regions / sea_conditions).
  * hazard(...)                     burning, falling (with the water landing), dehydration, malnutrition, suffocation.
  * traps                           the 2024 trap format: SRD example traps scaled by level band + the campaign's own traps (same format).
  * door(kind, state)               how to get through: checks by ladder tier, object AC/HP to break, noise.
  * chase                           rounds, free dashes, a complication draw per participant (campaign tables), escape test.
  * dressing                        the campaign's dungeon/ship/town dressing tables (sounds, smells, sights).
Per campaign: dmg_profile.json exploration {default_terrain, regions {id: {terrain, altitude_ft, temp_f, effects}}, traps {...}, chase_complications {...},
dressing {...}, notes}.
CLI: cli.py explore pace <pace> [--terrain T --road] | navigate|forage [--terrain T --mod N --d20 N] | distance [--terrain] | march [set front=a,b mid=c rear=d] |
     light <source,...> [--range ft --darkvision ft] | env <effect> [--hours N] | region [id] | hazard <kind> [--feet N] | trap <id> [--level N] | traps |
     door <kind> <state> | chase <setting> <n_participants> | dress [table]"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "33-41", "section": "Running Exploration"},
    {"pages": "35", "section": "Perception"},
    {"pages": "36-41", "section": "Travel"},
    {"pages": "52-54", "section": "Chases"},
    {"pages": "64", "section": "Doors"},
    {"pages": "65-67", "section": "Dungeons"},
    {"pages": "68-69", "section": "Environmental Effects"},
    {"pages": "76-79", "section": "Hazards"},
    {"pages": "100-103", "section": "Traps"},
]
import common, dmgprofile as DP


def T():
    return DP.table("exploration")


def terrain_id(t, prof=None):
    prof = prof or DP.load()
    t = (t or (prof.get("exploration") or {}).get("default_terrain") or "grassland").lower()
    t = T()["terrain_aliases"].get(t, t)
    if t not in T()["terrain"]:
        raise KeyError(f"terrain {t!r}: {', '.join(T()['terrain'])}")
    return t


def pace(p, terrain=None, road=False, prof=None):
    pc = T()["pace"]
    if p not in ("fast", "normal", "slow"):
        raise ValueError("pace: fast | normal | slow")
    tid = terrain_id(terrain, prof)
    ter = T()["terrain"][tid]
    order = pc["max_pace_order"]
    note = None
    if ter["max_pace"] == "vehicle":
        return {"pace": "vessel", "terrain": tid, "note": "waterborne: the vessel's speed sets the rate; no pace choice", "effects": {}}
    cap = order.index(ter["max_pace"]) + (1 if road else 0)
    cap = min(cap, len(order) - 1)
    eff = p
    if order.index(p) > cap:
        eff = order[cap]
        note = f"{tid} caps the pace at {order[cap]}" + (" (good road +1)" if road else "")
    sp = pc[eff]
    return {"pace": eff, "asked": p, "terrain": tid, "mph": sp["mph"], "miles_per_day": sp["per_day"], "effects": sp["effects"], "note": note}


def extended_travel_dc(hours, altitude_ft=0):
    e = T()["pace"]["extended"]
    eff_hours = hours * (2 if altitude_ft >= 10000 else 1)
    over = max(0, int(eff_hours) - e["hours_base"])
    return {"hours": hours, "effective_hours": eff_hours, "saves": over, "dcs": [e["dc_base"] + i for i in range(1, over + 1)], "fail": e["fail"]}


def _check(roller, who, what, dc, mod=0, d20=None, adv=None):
    r = roller.roll(f"d20{int(mod):+d}" if mod else "d20", who=who, context=f"{what} (DC {dc})", adv=adv)
    total = (int(d20) + int(mod)) if d20 is not None else r["total"]
    return {"total": total, "dc": dc, "pass": total >= dc, "margin": total - dc}


def navigate(roller, terrain=None, mod=0, d20=None, pace_name="normal", prof=None, who="navigator"):
    tid = terrain_id(terrain, prof)
    adv = "dis" if pace_name == "fast" else "adv" if pace_name == "slow" else None
    c = _check(roller, who, f"navigation, {tid}", T()["terrain"][tid]["navigate_dc"], mod, d20, adv)
    out = {"terrain": tid, **c}
    if not c["pass"]:
        out["astray_hours"] = roller.roll(T()["navigation"]["astray_hours"], who="world", context="hours astray before anyone notices")["total"]
        if c["margin"] <= -5:
            out["complication"] = True
    return out


def forage(roller, terrain=None, mod=0, d20=None, pace_name="normal", prof=None, who="forager"):
    tid = terrain_id(terrain, prof)
    adv = "dis" if pace_name == "fast" else "adv" if pace_name == "slow" else None
    c = _check(roller, who, f"foraging, {tid}", T()["terrain"][tid]["forage_dc"], mod, d20, adv)
    out = {"terrain": tid, **c}
    if c["pass"]:
        food = max(0, roller.roll(T()["foraging"]["yield"], who="world", context="foraged food")["total"] + int(mod if d20 is None else 0))
        out["food_person_days"] = food
        out["water"] = tid not in T()["foraging"]["no_water"]
    return out


def encounter_distance(roller, terrain=None, prof=None):
    tid = terrain_id(terrain, prof)
    expr = T()["terrain"][tid]["encounter_distance"]
    dice_expr, mult = expr.split("*")
    return {"terrain": tid, "feet": roller.roll(dice_expr, who="world", context=f"encounter distance ({tid})")["total"] * int(mult), "dice": expr}


def march(g, ranks=None):
    s = DP.state(g, "exploration")
    if ranks:
        s["marching"] = {k: list(v) for k, v in ranks.items()}
    m = s.get("marching") or {"front": [], "middle": [], "rear": []}
    return {"order": m, "meaning": T()["marching"]["notes"]}


def first_in_line(g, from_dir="ahead"):
    m = (DP.peek_state(g, "exploration").get("marching") or {})
    return (m.get("front") if from_dir == "ahead" else m.get("rear")) or []


def light(sources, at_ft=0, darkvision=0, ambient="dark"):
    L = T()["light"]["sources"]
    level = ambient
    for s in sources:
        sp = L.get(common.slug(s))
        if not sp:
            raise KeyError(f"light sources: {', '.join(L)}")
        bright = sp["bright"]
        dim = bright + sp["dim"]
        if at_ft <= bright:
            level = "bright"
        elif at_ft <= dim and level != "bright":
            level = "dim"
    seen = level
    if darkvision and at_ft <= darkvision:
        seen = {"dark": "dim", "dim": "bright"}.get(level, level)
    return {"at_ft": at_ft, "light": level, "as_seen": seen, "effect": T()["light"]["levels"][seen], "darkvision": darkvision}


def environment(effect, hours=1, prof=None):
    e = T()["environment_effects"].get(effect)
    if not e:
        raise KeyError(f"effects: {', '.join(T()['environment_effects'])}")
    out = {"effect": effect, **e}
    if effect == "extreme_heat":
        out["dcs"] = [5 + i for i in range(int(hours))]
    elif e.get("every") == "hour":
        out["saves"] = int(hours)
    return out


def region(rid=None, prof=None):
    prof = prof or DP.load()
    regs = (prof.get("exploration") or {}).get("regions") or {}
    if rid is None:
        return regs
    r = regs.get(rid)
    if not r:
        raise KeyError(f"regions for this campaign: {', '.join(regs) or 'none'}")
    eff = list(r.get("effects") or [])
    if (r.get("altitude_ft") or 0) >= 10000 and "high_altitude" not in eff:
        eff.append("high_altitude")
    if r.get("temp_f") is not None and r["temp_f"] <= 0 and "extreme_cold" not in eff:
        eff.append("extreme_cold")
    if r.get("temp_f") is not None and r["temp_f"] >= 100 and "extreme_heat" not in eff:
        eff.append("extreme_heat")
    return {**r, "id": rid, "effects": eff, "rules": {x: T()["environment_effects"].get(x) for x in eff}}


def hazard(kind, feet=0, roller=None):
    h = T()["hazards"].get(kind)
    if not h:
        raise KeyError(f"hazards: {', '.join(T()['hazards'])}")
    out = {"hazard": kind, **h}
    if kind == "falling":
        n = min(20, int(feet) // 10)
        out["dice"] = f"{n}d6" if n else "0"
        if roller is not None and n:
            out["rolled"] = roller.roll(out["dice"], who="world", context=f"falling {feet} ft")["total"]
    return out


def traps(prof=None):
    prof = prof or DP.load()
    out = {k: v for k, v in T()["traps"].items() if not k.startswith("_")}
    out.update((prof.get("exploration") or {}).get("traps") or {})
    return out


def _band(level):
    level = int(level or 1)
    return 0 if level <= 4 else 1 if level <= 10 else 2 if level <= 16 else 3


def trap(tid, level=1, prof=None):
    t = traps(prof).get(tid)
    if not t:
        raise KeyError(f"traps: {', '.join(traps(prof))}")
    i = _band(level)
    out = {"id": tid, "name": t["name"], "severity": t["severity"], "levels": t["levels"], "trigger": t["trigger"], "duration": t["duration"],
           "detect": t.get("detect"), "disarm": t.get("disarm"), "level_band": ["1-4", "5-10", "11-16", "17-20"][i]}
    if t.get("save"):
        out["save"] = {"ability": t["save"]["ability"], "dc": t["save"]["dc"][i]}
    for k in ("damage", "damage_per_dart", "area", "depth_ft"):
        if t.get(k):
            out[k] = t[k][i]
    for k in ("type", "half_on_save", "condition", "effect", "escape", "aftermath", "darts", "reset"):
        if t.get(k) is not None:
            out[k] = t[k]
    lo = int(t["levels"].split("-")[0])
    if level < lo:
        out["warning"] = "the party is below this trap's level range: a nuisance here can be deadly"
    return out


def door(kind, state):
    d = T()["doors"]
    k = d["kinds"].get(kind)
    if not k:
        raise KeyError(f"door kinds: {', '.join(d['kinds'])}")
    if state not in d["states"]:
        raise KeyError(f"door states: {', '.join(d['states'])}")
    import adjudicate as AJ, equipment as EQ
    out = {"kind": kind, "state": state, "object": EQ.object_stats(k["material"], k["size"], k.get("resilient", False)), "break": {"check": "athletics", **AJ.dc(k["break_tier"])}}
    s = d["states"][state]
    if s:
        out["way_through"] = {kk: vv for kk, vv in s.items()}
        if s.get("tier") and s["tier"] in ("easy", "medium", "hard", "very_hard"):
            out["way_through"]["dc"] = AJ.dc(s["tier"])["dc"]
    if k.get("lift_tier"):
        out["lift"] = {"check": "athletics", **AJ.dc(k["lift_tier"])}
    out["noise"] = d["noise"]
    return out


def chase_round(roller, setting, participants, prof=None):
    prof = prof or DP.load()
    ch = T()["chase"]
    tabs = dict(ch["complications"])
    tabs.update((prof.get("exploration") or {}).get("chase_complications") or {})
    if setting not in tabs:
        raise KeyError(f"chase settings: {', '.join(tabs)}")
    p = float((prof.get("exploration") or {}).get("chase_complication_p", ch["complication_p"]))
    out = []
    for i, who in enumerate(participants):
        if DP.chance(roller, p, f"chase complication for {who}", "chase"):
            # DMG 2024 p.53 (Chase Complications): the complication a participant rolls hits the NEXT participant in Initiative order (dmgwire fix)
            nxt = participants[(i + 1) % len(participants)] if len(participants) > 1 else who
            out.append({"who": who, "affects": nxt, "complication": DP.pick(roller, tabs[setting], f"chase complication ({setting})", "chase")})
    return {"setting": setting, "complications": out, "free_dashes": ch["free_dashes"], "extra_dash": f"DC {ch['extra_dash_save_dc']} Constitution or 1 Exhaustion level",
            "drop_out": ch.get("drop_out"), "escape": ch["escape"], "dmg_ref": "DMG pp.52-54 Chases"}


def dress(roller, table=None, prof=None):
    prof = prof or DP.load()
    d = (prof.get("exploration") or {}).get("dressing") or {}
    if not d:
        return {"note": "no dressing tables authored for this campaign"}
    table = table or DP.pick(roller, list(d), "dressing table", "dressing")
    return {"table": table, "detail": DP.pick(roller, d[table], f"dressing ({table})", "dressing")}


# ------------------------------------------------------------------ CLI
def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res, summ: V.out(ctx, "explore", {"ok": True, "summary": summ, "facts": [], **res})
    act, rest = (a.rest or ["pace", "normal"])[0], (a.rest or [])[1:]
    prof = DP.load()
    lvl = a.level or (prof.get("party") or {}).get("level") or 1
    try:
        if act == "pace":
            r = pace(rest[0] if rest else "normal", a.terrain, a.road, prof); return out(r, f"{r['pace']} pace in {r['terrain']}")
        if act == "navigate":
            r = navigate(ctx.roller, a.terrain, a.mod or 0, a.d20, a.pace or "normal", prof); return out(r, f"navigation {'holds' if r['pass'] else 'goes astray'}")
        if act == "forage":
            r = forage(ctx.roller, a.terrain, a.mod or 0, a.d20, a.pace or "normal", prof); return out(r, f"foraging {'finds food' if r['pass'] else 'finds nothing'}")
        if act == "distance":
            r = encounter_distance(ctx.roller, a.terrain, prof); return out(r, f"encounter at {r['feet']} ft")
        if act == "light":
            r = light((rest[0] if rest else "torch").split(","), a.range or 0, a.darkvision or 0); return out(r, f"{r['as_seen']} at {r['at_ft']} ft")
        if act == "env":
            r = environment(rest[0], a.hours or 1, prof); return out(r, rest[0])
        if act == "region":
            r = region(rest[0] if rest else None, prof); return out({"region": r}, "regions")
        if act == "hazard":
            r = hazard(rest[0], a.feet or 0, ctx.roller if a.feet else None); return out(r, rest[0])
        if act == "traps":
            return out({"traps": {k: {"name": v["name"], "severity": v["severity"], "levels": v["levels"]} for k, v in traps(prof).items()}}, "traps")
        if act == "trap":
            r = trap(rest[0], lvl, prof); return out(r, f"{r['name']} ({r['severity']}, levels {r['levels']}) at band {r['level_band']}")
        if act == "door":
            r = door(rest[0], rest[1]); return out(r, f"{rest[0]} door, {rest[1]}")
        if act == "chase":
            names = rest[1].split(",") if len(rest) > 1 and not rest[1].isdigit() else [f"p{i + 1}" for i in range(int(rest[1]) if len(rest) > 1 else 2)]
            r = chase_round(ctx.roller, rest[0], names, prof); return out(r, f"chase round: {len(r['complications'])} complication(s)")
        if act == "dress":
            r = dress(ctx.roller, rest[0] if rest else None, prof); return out(r, r.get("detail") or r.get("note"))
        if act == "march":
            with s.mutate("explore") as st2:
                g = s.game(st2)
                ranks = None
                if rest and rest[0] == "set":
                    ranks = {kv.split("=")[0].replace("mid", "middle"): kv.split("=")[1].split(",") for kv in rest[1:] if "=" in kv}
                r = march(g, ranks)
            return out(r, "marching order")
    except (KeyError, ValueError, IndexError) as e:
        return V.out(ctx, "explore", {"ok": False, "summary": str(e).strip('"'), "facts": []})
    return V.out(ctx, "explore", {"ok": False, "summary": "usage: explore pace|navigate|forage|distance|march|light|env|region|hazard|trap|traps|door|chase|dress", "facts": []})


def register(add):
    s = add("explore", cmd, help="DMG-2024 area 8: exploration: pace|navigate|forage|distance|march|light|env|region|hazard|trap|traps|door|chase|dress")
    s.add_argument("rest", nargs="*"); s.add_argument("--terrain"); s.add_argument("--road", action="store_true"); s.add_argument("--mod", type=int); s.add_argument("--d20", type=int)
    s.add_argument("--pace"); s.add_argument("--range", type=int); s.add_argument("--darkvision", type=int); s.add_argument("--hours", type=int); s.add_argument("--feet", type=int)
    s.add_argument("--level", type=int)
