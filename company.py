"""company.py: the COMPANY LADDER and QUARTERS view (FB-78 / T-09736; the DM 2026-11-04).

Tiers (data/tables/company_tiers.json): stray < camp_npc < crew < pinnacle < candidate < companion. `company promote` checks the tier's
requirements (met, bond, join conference, story flag). State: <scope dir>/company.json. Player view shows ONLY people already met, by
plain labels; hidden-roster identities stay out (they have no entry until introduced). Quarters read the scope's quarters.json and show berths
of people the hero has met. Advisory: it never rolls dice and never edits campaign.json.
usage: company list|add|met|promote|demote|leave|set|quarters"""
import json
import os

import common
import scope

TABLE = os.path.join(common.ENGINE_DIR, "data", "tables", "company_tiers.json")


def tiers():
    return json.load(open(TABLE, encoding="utf8"))


def order():
    return [t["id"] for t in tiers()["tiers"]]


def path():
    return os.path.join(scope.scope_dir(scope.active()), "company.json")


def load():
    try:
        return json.load(open(path(), encoding="utf8"))
    except Exception:
        return {"schema": 1, "members": {}}


def save(d):
    json.dump(d, open(path(), "w", encoding="utf8"), indent=1)


def _bond(mid):
    try:
        d = json.load(open(os.path.join(scope.scope_dir(scope.active()), "companions.json"), encoding="utf8"))
        return int(((d.get("state") or {}).get(mid) or {}).get("bond", 0))
    except Exception:
        return 0


def add(d, mid, name, tier, role="", met=False):
    if tier not in order():
        raise ValueError(f"tier must be one of {order()}")
    d["members"][mid] = {"id": mid, "name": name, "tier": tier, "role": role, "met": bool(met), "status": "with us", "history": []}
    return d["members"][mid]


def _req_ok(m, req, flags=None):
    miss = []
    if req.get("met") and not m.get("met"):
        miss.append("not yet met")
    if req.get("bond_at_least") and _bond(m["id"]) < req["bond_at_least"]:
        miss.append(f"bond {_bond(m['id'])} < {req['bond_at_least']}")
    if req.get("join_conference_held") and not m.get("join_conference_held"):
        miss.append("join conference not held (FB-72)")
    if req.get("story_flag") and not m.get("story_flag"):
        miss.append("no story flag set")
    return miss


def promote(d, mid, why="", force=False):
    m = d["members"][mid]
    T = {t["id"]: t for t in tiers()["tiers"]}
    cur = T[m["tier"]]
    if not cur["promote_to"]:
        return {"ok": False, "error": f"{m['name']} is already a {m['tier']}"}
    miss = _req_ok(m, cur["requires"])
    if miss and not force:
        return {"ok": False, "blocked_by": miss, "tier": m["tier"], "next": cur["promote_to"]}
    old = m["tier"]; m["tier"] = cur["promote_to"]; m["history"].append({"from": old, "to": m["tier"], "why": why or "promoted", "forced": bool(miss and force)})
    return {"ok": True, "from": old, "to": m["tier"], "forced": bool(miss and force)}


def demote(d, mid, why=""):
    m = d["members"][mid]; o = order(); i = o.index(m["tier"])
    if i == 0:
        return {"ok": False, "error": "already the lowest tier"}
    old = m["tier"]; m["tier"] = o[i - 1]; m["history"].append({"from": old, "to": m["tier"], "why": why or "demoted"})
    return {"ok": True, "from": old, "to": m["tier"]}


def leave(d, mid, why=""):
    m = d["members"][mid]; m["status"] = "left"; m["history"].append({"event": "left", "why": why})
    return {"ok": True, "status": "left", "name": m["name"], "arc_open": tiers()["tiers"][order().index(m["tier"])]["personal_quest"]}


def listing(d, dm=False):
    rows = []
    T = {t["id"]: t for t in tiers()["tiers"]}
    for m in d["members"].values():
        if not dm and not m.get("met"):
            continue
        r = {"id": m["id"], "name": m["name"], "role": m.get("role", ""), "status": m["status"]}
        r["tier"] = m["tier"] if dm else T[m["tier"]]["label"]
        if dm:
            r["history"] = m["history"][-3:]; r["combat_slot"] = T[m["tier"]]["combat_slot"]
        rows.append(r)
    return rows


def quarters(d, dm=False):
    qp = os.path.join(scope.scope_dir(scope.active()), "quarters.json")
    if not os.path.exists(qp):
        return {"ok": False, "error": "no quarters.json in this scope"}
    q = json.load(open(qp, encoding="utf8"))
    rung = next((v for k, v in q.items() if k.startswith("rung1") and isinstance(v, dict) and "assignments" in v), None) or {}
    areas, asg = rung.get("areas", {}), rung.get("assignments", {})
    out = []
    for mid, a in asg.items():
        if not isinstance(a, dict):
            continue
        m = d["members"].get(mid)
        if not dm and not (m and m.get("met")):
            continue
        out.append({"who": (m or {}).get("name", mid), "berth": a.get("berth"), "area": a.get("area")})
    res = {"ok": True, "berths": out}
    if dm:
        res["pairing_rules"] = q.get("pairing_rules")
    return res
