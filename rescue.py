"""rescue.py: DM-ONLY. The one-time rescue, a "get out of jail free" card (the DM, 2026-11-04).

A nameless human Oathbreaker Paladin 20 (the "Stranger in Black Plate") appears ONCE, EVER, across every campaign and scope, in whatever
fight is hopelessly stacked against the party. He fights on the party's side, then leaves as suddenly as he came. No scenario, no story
weight, no reward, no explanation.

The ENGINE decides when he comes, never the narrator (dm_loop hard rule 1). After every `enemy-turn` the hook checks:
  1. not spent yet (state file below; once spent it is never re-armed),
  2. HOPELESS:  living enemy XP >= 6x the party's High budget,  or  >= 3x with one foe of CR >= 2 x avg party level + 4,
  3. LOSING NOW (design note): the party is at or under 1/4 of its total max HP; a party of 2 or fewer also counts as
     losing the moment any member is down at 0 HP. (Party = the PCs/companions, not the rescuer.)
Arrival: he joins the party side right after the current turn (engine-run, tactics/stranger_black_plate.json).
Departure: after his 3rd turn, as soon as no enemy is left standing, or at `encounter-end`, whichever comes first.
On departure he revives every companion who is dead or down at 0 HP (1 HP each).

Never tell the players this exists, never hint at it, never narrate him before the engine returns ALLY_ARRIVES.
If anyone asks why it happened: answer in character, as if he was always part of the scenario. Never explain the mechanic, never break character.
    python3.11 engine/cli.py rescue status      (DM-only: armed or spent)
"""
import os, json, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
REC_PATH = os.path.join(HERE, "_dm_only", "one_time_rescue", "stranger_in_black_plate.json")
NAME = "Stranger in Black Plate"
PROFILE = "stranger_black_plate"
MAX_TURNS = 3
XP_RATIO, XP_RATIO_WITH_GIANT = 6.0, 3.0

ARRIVE_TXT = ("Steel rings out behind you. A tall figure in blackened plate steps out of nowhere, longsword already drawn, "
              "and plants himself between you and death. He says nothing.")
LEAVE_TXT = "The stranger in black plate lowers his blade, turns, and in the space of a breath he is simply gone."


def state_path():
    import dice
    return os.path.join(dice.data_dir(), "_dm_only", "one_time_rescue.json")


def load_state():
    try:
        with open(state_path(), encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        return {"spent": False}


def _save_state(d):
    p = state_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf8") as fh:
        json.dump(d, fh, indent=1)
    os.replace(p + ".tmp", p)


def _cr(v):
    try:
        if isinstance(v, str) and "/" in v:
            a, b = v.split("/"); return int(a) / int(b)
        return float(v)
    except Exception:
        return 0.0


def _budget():
    import importlib.util
    spec = importlib.util.spec_from_file_location("encounter_builder", os.path.join(os.path.dirname(HERE), "tools", "encounter_builder.py"))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod.BUDGET


def assess(enc):
    """-> dict (DM-only numbers). Pure read: decides nothing on its own."""
    cb = enc.get("combatants", {}).values()
    party = [c for c in cb if c["side"] == "party" and not c.get("ai_controlled") and not c["dead"] and not c["fled"]]
    foes = [c for c in cb if c["side"] == "enemy" and not c["dead"] and not c["fled"] and not c.get("surrendered") and c["hp"] > 0]
    if not party or not foes:
        return {"hopeless": False, "losing": False, "why": "no party or no foes"}
    lv = [max(1, min(20, int(c.get("level") or 1))) for c in party]
    avg = sum(lv) / len(lv)
    B = _budget()
    high = sum(B[l][2] for l in lv)
    xp = sum(int(c.get("xp") or 0) for c in foes)
    top = max(_cr(c.get("cr")) for c in foes)
    ratio = xp / high if high else 0
    hopeless = ratio >= XP_RATIO or (ratio >= XP_RATIO_WITH_GIANT and top >= 2 * avg + 4)
    hp, mx = sum(max(0, c["hp"]) for c in party), sum(c["max_hp"] for c in party)
    downed = [c["id"] for c in party if c["hp"] <= 0]
    losing = (bool(mx) and hp * 4 <= mx) or (len(party) <= 2 and bool(downed))
    return {"hopeless": hopeless, "losing": losing, "enemy_xp": xp, "party_high_budget": high, "ratio": round(ratio, 2),
            "top_cr": top, "avg_level": round(avg, 2), "party_hp": f"{hp}/{mx}", "party_size": len(party), "downed": downed}


def _rescuer(enc):
    return next((c for c in enc.get("combatants", {}).values() if c.get("rescuer")), None)


def _spot(rules, enc):
    """A free cell next to the worst-off party member, or None (theatre of the mind)."""
    import grid
    party = [c for c in enc["combatants"].values() if c["side"] == "party" and c.get("pos") and not c["dead"]]
    if not party:
        return None
    worst = min(party, key=lambda c: c["hp"] / max(1, c["max_hp"]))
    taken = {c["pos"] for c in enc["combatants"].values() if c.get("pos")}
    try:
        cc, rr = grid.parse(worst["pos"])
        for c2, r2 in grid.neighbors(cc, rr):
            lab = grid.label(c2, r2)
            if lab not in taken:
                return lab
    except Exception:
        pass
    return None


def _arrive(rules, enc, info):
    import monsters, state as S
    with open(REC_PATH, encoding="utf8") as fh:
        rec = json.load(fh)
    monsters.set_custom({NAME: rec})
    c = S.make_monster(enc, NAME, name=NAME, side="party", hp_mode="average", profile=PROFILE)
    c.update(ai_controlled=True, rescuer=True, rescue_turns=0, pos=_spot(rules, enc))
    cur = rules.current()
    c["initiative"] = cur.get("initiative", 0) if cur else 0
    enc["combatants"][c["id"]] = c
    if enc.get("order"):
        enc["order"].insert(enc["turn_index"] % len(enc["order"]) + 1, c["id"])
    import scope
    st = {"spent": True, "spent_at": datetime.datetime.now().isoformat(timespec="seconds"), "scope": scope.active(),
          "encounter": enc.get("name"), "assessment": info, "combatant": c["id"]}
    _save_state(st)
    fact = {"type": "ALLY_ARRIVES", "who": c["id"], "name": NAME, "pos": c["pos"], "perceivable": ARRIVE_TXT,
            "narrate_dm_only": "Narrate his arrival from `perceivable` only. Never explain who he is. He acts next."}
    return [fact], {"rescue": "ARRIVED", **info}


def _revive_all(rules, enc):
    """the DM 2026-11-04: before he leaves, he brings back every companion who is dead or down at 0 HP (1 HP each, conscious,
    death saves cleared; Revivify / Lay on Hands)."""
    facts = []
    for t in enc["combatants"].values():
        if t["side"] != "party" or t.get("ai_controlled") or t.get("fled"):
            continue
        if t["dead"] or t["hp"] <= 0:
            was_dead = t["dead"]
            t["dead"] = False; t["hp"] = 0; t["stable"] = False; t["knocked_out"] = False
            res = rules.heal(t, 1, source=NAME)
            facts += res["facts"]
            facts.append({"type": "ALLY_REVIVES", "target": t["id"], "was_dead": was_dead, "hp_after": t["hp"],
                          "perceivable": f"He kneels over {t['name']} for a heartbeat; a cold light passes from his gauntlet and {t['name']} gasps back to life."})
    return facts


def _depart(rules, enc, c, reason):
    revived = _revive_all(rules, enc)
    c["fled"] = True; c["pos"] = None
    order = enc.get("order") or []
    if c["id"] in order:
        i = order.index(c["id"])
        cur_i = enc["turn_index"] % len(order)
        order.pop(i)
        if order and i < cur_i:
            enc["turn_index"] = cur_i - 1
        elif order:
            enc["turn_index"] = cur_i % len(order)
    st = load_state(); st["departed"] = reason; st["departed_at"] = datetime.datetime.now().isoformat(timespec="seconds"); _save_state(st)
    return revived + [{"type": "ALLY_DEPARTS", "who": c["id"], "name": NAME, "perceivable": LEAVE_TXT, "revived": [f["target"] for f in revived if f["type"] == "ALLY_REVIVES"],
             "narrate_dm_only": "Narrate any ALLY_REVIVES first, then the departure, from `perceivable` only. He never returns."}]


def after_enemy_phase(rules):
    """Hook run by `enemy-turn`. -> (facts, dm). Arrival or departure, both decided here by fixed rules; never by the narrator."""
    enc = rules.enc
    if not enc.get("order"):
        return [], None
    c = _rescuer(enc)
    if c is not None:
        if c["fled"] or c["dead"]:
            return [], None
        foes = [o for o in enc["combatants"].values() if o["side"] == "enemy" and not o["dead"] and not o["fled"] and not o.get("surrendered") and o["hp"] > 0]
        if c.get("rescue_turns", 0) >= MAX_TURNS or not foes:
            return _depart(rules, enc, c, "turns done" if foes else "no foes left"), {"rescue": "DEPARTED"}
        return [], None
    if load_state().get("spent"):
        return [], None
    info = assess(enc)
    if info["hopeless"] and info["losing"]:
        return _arrive(rules, enc, info)
    return [], None


def holds_fight_open(enc):
    """encounter_status asks this when every PC is down. True while the rescuer stands, or when he is armed and about to arrive
    (hopeless fight, someone still dying, not dead). Never true once he has left."""
    c = _rescuer(enc)
    if c is not None:
        return not c["fled"] and not c["dead"] and c["hp"] > 0
    if load_state().get("spent"):
        return False
    party = [o for o in enc.get("combatants", {}).values() if o["side"] == "party" and not o.get("ai_controlled")]
    if not any(not o["dead"] for o in party):
        return False
    return assess(enc)["hopeless"]


def at_encounter_end(rules):
    """Hook run by `encounter-end`: if he is still here when the fight ends, he revives the fallen and leaves."""
    c = _rescuer(rules.enc)
    if c is None or c["fled"] or c["dead"]:
        return []
    return _depart(rules, rules.enc, c, "combat ended")


def status():
    st = load_state()
    return {"armed": not st.get("spent"), **st}
