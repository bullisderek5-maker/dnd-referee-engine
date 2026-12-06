#!/usr/bin/env python3.11
"""dangers.py (DMG-2024 build, area 10 dangers part, GENERAL, every campaign): CURSES, MAGICAL CONTAGIONS, POISONS, FEAR AND MENTAL STRESS,
DEATH AND REVIVAL, SUPERNATURAL GIFTS.  Afflictions live in the save (game.dmg.dangers.afflictions) with what ends them.

  * curse(...)           a narrative curse from the builder (trigger, effect, ending) with its potency benchmark; demonic possession (SRD).
  * infect(...) / fight  SRD contagions: infection save, onset, the daily/long-rest save that fights it, 3-day recuperation (DC 15 -> Advantage).
  * poison(...)          the 14 SRD sample poisons (type, price, save, effect) + harvesting (DC 20 Nature with a Poisoner's Kit).
  * fear / stress        OPTIONAL (switch opt_fear_stress, OFF): fear save DCs 10/15/20; mental stress as Psychic damage (1d6 / 3d6 / 9d6) and
                         prolonged effects (short / long / indefinite).
  * revive(...)          which revival magic still works (time since death vs each spell's window, gp component) + an optional complication.
  * gift(...)            supernatural gifts as rewards: blessings (permanent) and charms (limited uses), general + the campaign's own.
Per campaign: dmg_profile.json dangers {local_contagions {...}, local_poisons {...}, curses_in_play [...], gifts {blessings, charms}, notes}.
CLI: cli.py dangers curse <who> [--trigger --effect --ending] | possess <who> | contagion <id> | infect <who> <id> | fight <who> <id> [--d20] |
     afflictions [who] | cure <who> <id> | poison <id> | poisons | harvest [--mod --d20] | fear <dc-name> | stress <severity> |
     revive <days_dead> | gift [blessing|charm] [id] --to <who>"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "60-61", "section": "Curses and Magical Contagions"},
    {"pages": "62-63", "section": "Death"},
    {"pages": "70-71", "section": "Fear and Mental Stress"},
    {"pages": "90-91", "section": "Poison"},
    {"pages": "98-99", "section": "Supernatural Gifts"},
]
import common, dmgprofile as DP


def T():
    return DP.table("dangers")


def aff(g):
    return DP.state(g, "dangers").setdefault("afflictions", [])


def _add(g, who, kind, did, data):
    e = {"who": who, "kind": kind, "id": did, "t": g.get("t"), "active": True, **data}
    aff(g).append(e)
    return e


def curse(roller, g, who, trigger=None, effect=None, ending=None, until_dispelled=True):
    b = T()["curses"]["builder"]
    trigger = trigger or DP.pick(roller, b["triggers"], "curse trigger", "dangers")
    effect = effect or DP.pick(roller, b["effects"], "curse effect", "dangers")
    ending = ending or DP.pick(roller, b["endings"], "curse ending", "dangers")
    bm = T()["curses"]["benchmark"]
    return _add(g, who, "curse", f"curse_{len(aff(g)) + 1}", {"trigger": trigger, "effect": effect, "ending": ending,
                                                              "potency_spell_level": bm["until_dispelled"] if until_dispelled else bm["1_minute"],
                                                              "note": "the cursed one knows why, and can learn how to end it"})


def possess(roller, g, who, save_mod=0, d20=None):
    p = T()["curses"]["demonic_possession"]
    r = roller.roll(f"d20{save_mod:+d}" if save_mod else "d20", who=who, context=f"Charisma save vs demonic possession (DC {p['dc']})")
    total = (int(d20) + save_mod) if d20 is not None else r["total"]
    if total >= p["dc"]:
        return {"who": who, "possessed": False, "total": total, "dc": p["dc"]}
    return {**_add(g, who, "curse", "demonic_possession", {"rules": p}), "possessed": True, "total": total}


def contagion(cid, prof=None):
    c = dict(T()["contagions"])
    c.update(((prof or DP.load()).get("dangers") or {}).get("local_contagions") or {})
    if cid not in c or cid == "recuperate":
        raise KeyError(f"contagions: {', '.join(k for k in c if k != 'recuperate')}")
    return c[cid]


def infect(roller, g, who, cid, save_mod=0, d20=None, prof=None):
    c = contagion(cid, prof)
    sv = c.get("infect_save")
    if sv:
        r = roller.roll(f"d20{save_mod:+d}" if save_mod else "d20", who=who, context=f"{c['name']}: infection save DC {sv['dc']}")
        total = (int(d20) + save_mod) if d20 is not None else r["total"]
        if total >= sv["dc"]:
            return {"who": who, "contagion": cid, "infected": False, "total": total, "dc": sv["dc"]}
    onset = roller.roll(c["onset"].split()[0], who="world", context=f"{c['name']} onset (days)")["total"] if c.get("onset") else 0
    return {**_add(g, who, "contagion", cid, {"name": c["name"], "onset_days": onset, "effect": c["effect"], "fight": c.get("fight"), "successes": 0}), "infected": True}


def fight(roller, g, who, cid, save_mod=0, d20=None, prof=None):
    e = next((x for x in aff(g) if x["who"] == who and x["id"] == cid and x["active"]), None)
    if not e:
        raise KeyError(f"{who} has no active {cid}")
    f = contagion(cid, prof).get("fight")
    if not f:
        return {"who": who, "contagion": cid, "note": "no save fights this one: it needs a cure"}
    r = roller.roll(f"d20{save_mod:+d}" if save_mod else "d20", who=who, context=f"fighting {cid} (DC {f['dc']})")
    total = (int(d20) + save_mod) if d20 is not None else r["total"]
    ok = total >= f["dc"]
    if ok:
        e["successes"] = e.get("successes", 0) + 1
    if f.get("successes_to_end") and e["successes"] >= f["successes_to_end"]:
        e["active"] = False
    return {"who": who, "contagion": cid, "total": total, "dc": f["dc"], "pass": ok, "successes": e.get("successes", 0), "ended": not e["active"],
            "note": f.get("success") if ok else f.get("fail")}


def cure(g, who, did):
    hit = [x for x in aff(g) if x["who"] == who and x["id"] == did and x["active"]]
    for x in hit:
        x["active"] = False; x["ended_t"] = g.get("t")
    if not hit:
        raise KeyError(f"{who} has no active {did}")
    return hit


def poisons(prof=None):
    p = dict(T()["poisons"]["samples"])
    p.update(((prof or DP.load()).get("dangers") or {}).get("local_poisons") or {})
    return p


def poison(pid, prof=None):
    p = poisons(prof).get(pid)
    if not p:
        raise KeyError(f"poisons: {', '.join(poisons(prof))}")
    return {**p, "type_rule": T()["poisons"]["types"].get(p["type"])}


def harvest(roller, who="harvester", mod=0, d20=None):
    h = T()["poisons"]["harvest"]
    mins = roller.roll(h["time"].split()[0], who=who, context="harvesting poison (minutes)")["total"]
    r = roller.roll(f"d20{mod:+d}" if mod else "d20", who=who, context=f"harvest poison: Nature DC {h['dc']}")
    total = (int(d20) + mod) if d20 is not None else r["total"]
    return {"minutes": mins, "total": total, "dc": h["dc"], "dose": total >= h["dc"], "exposed": total <= h["dc"] - 5}


def fear(level, prof=None):
    f = T()["fear"]
    if not DP.enabled("opt_fear_stress", prof=prof):
        return {"enabled": False, "note": "fear and mental stress are an optional rule (switch opt_fear_stress OFF); use the Frightened condition from the effect itself"}
    if level not in f["fear_dcs"]:
        raise KeyError(f"fear levels: {', '.join(f['fear_dcs'])}")
    return {"enabled": True, "save": "wis", "dc": f["fear_dcs"][level], "condition": "Frightened (repeat the save at the end of each turn)", "extras": f["fear_extras"]}


def stress(severity, roller=None, prof=None):
    f = T()["fear"]
    if not DP.enabled("opt_fear_stress", prof=prof):
        return {"enabled": False, "note": "optional rule OFF (opt_fear_stress)"}
    s = f["stress"].get(severity)
    if not s:
        raise KeyError(f"severities: {', '.join(f['stress'])}")
    out = {"enabled": True, "save": "wis (or int/cha)", "dc": s["dc"], "psychic": s["psychic"], "prolonged": f["prolonged"]}
    if roller is not None:
        out["rolled"] = roller.roll(s["psychic"], who="world", context=f"mental stress ({severity})")["total"]
    return out


def revive(days_dead, roller=None):
    rv = T()["death"]["revival"]
    win = {"1 minute": 1 / 1440, "10 days": 10, "100 years": 36500, "200 years": 73000}
    ok = {k: v for k, v in rv.items() if float(days_dead) <= win[v["window"]]}
    out = {"days_dead": days_dead, "possible": ok, "too_late": sorted(set(rv) - set(ok)), "death_saves": T()["death"]["death_saves"]}
    if roller is not None:
        out["complication"] = DP.pick(roller, T()["death"]["complications"]["list"], "revival complication", "dangers")
    return out


def gifts(prof=None):
    gg = T()["gifts"]
    own = ((prof or DP.load()).get("dangers") or {}).get("gifts") or {}
    return {"blessings": {**gg["blessings"], **(own.get("blessings") or {})}, "charms": {**gg["charms"], **(own.get("charms") or {})}}


def give_gift(g, who, kind, gid, prof=None):
    G = gifts(prof)
    pool = G["blessings" if kind == "blessing" else "charms"]
    if gid not in pool:
        raise KeyError(f"{kind}s: {', '.join(pool)}")
    rec = {"who": who, "kind": kind, "id": gid, "effect": pool[gid] if kind == "blessing" else pool[gid]["effect"],
           "uses_left": None if kind == "blessing" else pool[gid]["uses"], "t": g.get("t")}
    DP.state(g, "dangers").setdefault("gifts", []).append(rec)
    return rec


def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "dangers", res)
    act, rest = (a.rest or ["afflictions"])[0], (a.rest or [])[1:]
    prof = DP.load()
    try:
        if act in ("poison", "poisons", "contagion", "fear", "stress", "revive", "harvest", "gifts"):
            r = {"poison": lambda: poison(rest[0], prof), "poisons": lambda: {"poisons": poisons(prof)}, "contagion": lambda: contagion(rest[0], prof),
                 "fear": lambda: fear(rest[0], prof), "stress": lambda: stress(rest[0], ctx.roller, prof), "revive": lambda: revive(float(rest[0]), ctx.roller),
                 "harvest": lambda: harvest(ctx.roller, a.who or "harvester", a.mod or 0, a.d20), "gifts": lambda: gifts(prof)}[act]()
            return out({"ok": True, "summary": act, "facts": [], **r})
        st, g0 = s.peek()
        if act == "afflictions":
            rows = [x for x in DP.peek_state(g0, "dangers").get("afflictions", []) if x["active"] and (not rest or x["who"] == rest[0])]
            return out({"ok": True, "summary": f"{len(rows)} active afflictions", "facts": [], "afflictions": rows})
        with s.mutate("dangers") as st2:
            g = s.game(st2)
            if act == "curse":
                r = curse(ctx.roller, g, rest[0], a.trigger, a.effect, a.ending)
            elif act == "possess":
                r = possess(ctx.roller, g, rest[0], a.mod or 0, a.d20)
            elif act == "infect":
                r = infect(ctx.roller, g, rest[0], rest[1], a.mod or 0, a.d20, prof)
            elif act == "fight":
                r = fight(ctx.roller, g, rest[0], rest[1], a.mod or 0, a.d20, prof)
            elif act == "cure":
                r = {"ended": cure(g, rest[0], rest[1])}
            elif act == "gift":
                r = give_gift(g, a.to or "party", rest[0], rest[1], prof)
            else:
                raise ValueError("usage: dangers curse|possess|contagion|infect|fight|afflictions|cure|poison|poisons|harvest|fear|stress|revive|gift|gifts")
        return out({"ok": True, "summary": f"dangers {act}", "facts": [{"type": "DANGER_" + act.upper(), "dm_only": act in ("curse", "possess"), **(r if isinstance(r, dict) else {})}], "result": r})
    except (KeyError, ValueError, IndexError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})


def register(add):
    s = add("dangers", cmd, help="DMG-2024 area 10: curses, contagions, poisons, fear/stress (optional), death and revival, supernatural gifts")
    s.add_argument("rest", nargs="*"); s.add_argument("--trigger"); s.add_argument("--effect"); s.add_argument("--ending"); s.add_argument("--mod", type=int)
    s.add_argument("--d20", type=int); s.add_argument("--who"); s.add_argument("--to")
