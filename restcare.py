#!/usr/bin/env python3.11
"""restcare.py (FB-144): what a rest owes everyone traveling with the party, and the food warnings that come with it. Always on (bug fix).
  traveling_ids(g)      creature-record ids of joined companions and allies (party.json members not in game['party'], minus abandoned/caged/absent/dead people)
  rest_beasts(g, kind)  bonded beasts (game['beasts'], not released): a LONG rest restores HP to max
  supply_facts(g, enc)  SUPPLY_WARNING at 3 days and at 1 day of food, and a SUPPLY_PRISONERS line (who is held, who is counted as eating)
Reads scope files read-only; writes only the game dict it is handed."""
import supplies


def traveling_ids(g):
    ids, seen = [], set(g.get("party") or [])
    pt = supplies._scope_json("party.json") or {}
    for mid, m in (pt.get("members") or {}).items():
        sid = m.get("sys_id") or mid
        if sid in seen or mid in seen:
            continue
        st_ = str(m.get("status") or "").lower()
        if st_ in supplies.NOT_EATING or m.get("present") is False:
            continue
        ids.append(sid); seen.add(sid)
    return ids


def rest_beasts(g, kind):
    out = []
    if kind != "long":
        return out
    for bid, b in (g.get("beasts") or {}).items():
        if b.get("released"):
            continue
        mx = int(b.get("max") or 0)
        if mx and int(b.get("hp", mx)) < mx:
            out.append({"id": bid, "name": b.get("name", bid), "from": b.get("hp"), "to": mx})
            b["hp"] = mx
    return out


def supply_facts(g, enc=None):
    sp = g.get("supplies") or {}
    out = []
    n = max(1, int(sp.get("party_size") or 1))
    days = sp.get("rations", 0) / n
    if days <= 1:
        out.append({"type": "SUPPLY_WARNING", "level": "1_day", "ship_days": round(days, 1), "note": "about one day of food or less" if days > 0 else "NO FOOD LEFT"})
    elif days <= 3:
        out.append({"type": "SUPPLY_WARNING", "level": "3_days", "ship_days": round(days, 1), "note": "about three days of food or less"})
    held = []
    for c in ((enc or {}).get("combatants") or {}).values():
        if c.get("side") != "party" and not c.get("dead") and not c.get("fled") and (c.get("surrendered") or "captive" in (c.get("conditions") or {})):
            held.append(c["name"])
    try:
        r = supplies.roster(g)
        eat = {x.lower() for x in r["eaters"]}
        for x in r["excluded"]:
            if x["why"] in ("caged", "captured") and x["name"] not in held:
                held.append(x["name"])
    except Exception:
        eat = set()
    if held:
        out.append({"type": "SUPPLY_PRISONERS", "count": len(held), "names": held, "counted_as_eating": [h for h in held if h.lower() in eat],
                    "note": f"{len(held)} held in camp; rations are counted for {sp.get('party_size')} people. Feeding a prisoner: `supplies exclude remove NAME` (they eat) or leave them off the roll."})
    return out
