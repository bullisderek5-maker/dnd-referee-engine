"""pursuit.py: fled-creature LEDGER, recovery, return/ambush odds, lair and exits, `pursuit` chase (FB-104; the octopus audit 2026-11-04).

A creature that flees an encounter is no longer forgotten: it is recorded (HP, wounds, last position, mood, when), it heals over elapsed
time, and every hour the engine rolls (registered tables, fair dice) whether it stays hidden, moves on, or comes back (stalks the camp,
ambushes a lone member, returns with friends, or strikes the prize). Chasing it is a tracking check against a DC that grows with the time
since it fled; finding it generates its lair and exits from registered weights. Everything is DM-ONLY; the narrator stages the results.
"""
import json
import os

import common

TABLE = os.path.join(common.ENGINE_DIR, "data", "tables", "pursuit.json")


def tab():
    return json.load(open(TABLE, encoding="utf8"))


def _band(c):
    m = str(c.get("mood_band") or c.get("mood") or "WARY").upper()
    return m if m in ("PANIC", "COWARD", "WARY", "STEADY", "AGGRESSIVE", "FANATIC") else "WARY"


def register(game, c, why="fled the encounter"):
    """Record a fled creature (called at encounter end for enemies with fled=True and not dead). Idempotent per id."""
    led = game.setdefault("fled", {})
    cid = c["id"]
    led[cid] = {"id": cid, "name": c.get("name", cid), "hp": int(c.get("hp", 1)), "max_hp": int(c.get("max_hp", c.get("hp", 1))),
                "fled_t": game["t"], "checked_t": game["t"], "last_pos": c.get("pos"), "mood": _band(c), "reason": why, "status": "hiding",
                "kind": c.get("creature_type") or c.get("kind") or "creature", "lair": None, "log": []}
    return led[cid]


def recover(entry, hours, beast=None):
    t = tab()["recovery"]
    is_beast = beast if beast is not None else ("beast" in str(entry.get("kind", "")).lower())
    frac = t["beast_fraction_of_max_per_hour"] if is_beast else t["fraction_of_max_per_hour"]
    gain = max(t["min_per_hour"], int(entry["max_hp"] * frac)) * int(hours)
    entry["hp"] = min(entry["max_hp"], entry["hp"] + gain)
    return gain


def on_time(game, t0, t1, roller):
    led = game.get("fled") or {}
    if not led:
        return []
    T = tab()
    facts = []
    for e in led.values():
        if e["status"] != "hiding":
            continue
        hours = int(max(0, t1 - e["checked_t"]) // 3600)
        for h in range(min(hours, 48)):
            e["checked_t"] += 3600
            elapsed_h = (e["checked_t"] - e["fled_t"]) / 3600
            recover(e, 1)
            if elapsed_h < T["min_hours_before_return"]:
                continue
            ratio = e["hp"] / max(1, e["max_hp"])
            mod = T["hp_modifier"]["below_40pct"] if ratio < 0.4 else (T["hp_modifier"]["above_80pct"] if ratio >= 0.8 else 1.0)
            p_ret = min(0.95, T["return_per_hour"][e["mood"]] * mod)
            p_rel = T["relocate_per_hour"][e["mood"]]
            pick = roller.draw({"returns": p_ret, "relocates": p_rel, "stays": max(0.0, 1 - p_ret - p_rel)}, who=e["id"], context=f"pursuit: {e['name']} hour {int(elapsed_h)} ({e['mood']}, {int(ratio*100)}% HP)")[0]
            if pick == "returns":
                kind = roller.draw(T["return_kind_weights"], who=e["id"], context=f"pursuit: how {e['name']} returns")[0]
                e["status"] = "returned"; e["returned_t"] = e["checked_t"]; e["return_kind"] = kind
                facts.append({"type": "PURSUIT_EVENT", "dm_only": True, "who": e["id"], "name": e["name"], "event": "returns", "kind": kind, "hp": e["hp"], "max_hp": e["max_hp"], "hours_since_flee": int(elapsed_h)})
                break
            if pick == "relocates":
                e["last_pos"] = None; e["relocated"] = e.get("relocated", 0) + 1; e["lair"] = None
                facts.append({"type": "PURSUIT_EVENT", "dm_only": True, "who": e["id"], "name": e["name"], "event": "relocates", "hours_since_flee": int(elapsed_h)})
    return facts


def lair(game, cid, roller):
    e = (game.get("fled") or {}).get(cid)
    if not e:
        return {"ok": False, "error": f"{cid} is not in the fled ledger"}
    T = tab()
    layout = roller.draw(T["lair_layout_weights"], who=cid, context=f"lair layout for {e['name']}")[0]
    hidden = roller.roll("1d100", who=cid, context="lair: hidden exit?")["total"] <= T["lair_extras"]["hidden_exit_chance_pct"]
    trapped = roller.roll("1d100", who=cid, context="lair: trapped?")["total"] <= T["lair_extras"]["trapped_pct"]
    occ = None
    if layout == "occupied":
        k = str(roller.roll("1d6", who=cid, context="lair: who else is here")["total"])
        occ = T["lair_extras"]["occupied_by"][k]
    e["lair"] = {"layout": layout, "hidden_exit": hidden, "trapped": trapped, "occupant": occ}
    return {"ok": True, "lair": e["lair"]}


def chase(game, cid, roller, mod=0):
    e = (game.get("fled") or {}).get(cid)
    if not e:
        return {"ok": False, "error": f"{cid} is not in the fled ledger"}
    T = tab()["chase"]
    hours = (game["t"] - e["fled_t"]) / 3600
    dc = min(T["max_dc"], T["base_dc"] + int(hours // 2) * T["dc_per_two_hours"] + (5 if e.get("relocated") else 0))
    r = roller.roll("1d20", who="party", context=f"pursuit: track {e['name']} (DC {dc})")["total"]
    total = r + int(mod)
    if r == 1:
        res = "ambushed"
    elif total >= dc:
        res = "found"
    else:
        res = "lost_the_trail"
    out = {"ok": True, "result": res, "roll": r, "total": total, "dc": dc, "hours_since_flee": round(hours, 1), "hp": e["hp"], "max_hp": e["max_hp"]}
    if res == "found" and not e.get("lair"):
        out["lair"] = lair(game, cid, roller)["lair"]
    elif res == "found":
        out["lair"] = e["lair"]
    e["log"].append({"t": game["t"], "chase": res})
    return out


def listing(game):
    return [{"id": e["id"], "name": e["name"], "hp": f"{e['hp']}/{e['max_hp']}", "status": e["status"], "mood": e["mood"],
             "hours": round((game["t"] - e["fled_t"]) / 3600, 1), "lair": e.get("lair")} for e in (game.get("fled") or {}).values()]


def search_exits(game, cid, roller, mod=0, current_draught=False):
    """Searching a lair for a way through: a hidden exit exists only if the lair roll made one (or it is a through passage / second exit);
    a draught or current gives advantage."""
    e = (game.get("fled") or {}).get(cid)
    if not e or not e.get("lair"):
        return {"ok": False, "error": "no lair generated yet (pursuit chase or lair first)"}
    L = e["lair"]; T = tab()["search_exits"]
    has = L["layout"] in ("through_passage", "second_exit") or L.get("hidden_exit")
    dc = T["dc"] + (T["modifier_for_through_passage"] if L["layout"] == "through_passage" else 0)
    r = roller.roll("2d20kh1" if current_draught else "1d20", who="party", context=f"pursuit: search {e['name']}'s lair for another way out (DC {dc})")["total"]
    found = bool(has and r + int(mod) >= dc)
    return {"ok": True, "has_exit": has, "found": found, "roll": r, "total": r + int(mod), "dc": dc, "layout": L["layout"]}
