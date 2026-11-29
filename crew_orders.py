"""crew_orders.py (FB-73): CREW ORDERS MEMORY. When the DM sends sailors on a task (fish, scout, trade, guard) it is a tactical decision, not colour.
Each order is stored with who, kind, the DM's words, the expected result, and later the real result (from a check or an engine change). `due` lists what the
crew REMEMBERS so the narrator and port scenes react to it ('the lads who fished hold the cook's favour').  State: <scope dir>/crew_orders.json.
usage: crew-orders add <kind> <who,...> <text> | close <id> good|bad|neutral <result> | list [open] | due"""
import os, json, time
import scope


def path():
    sid = scope.active()
    base = scope.scope_dir(sid) if sid else os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "crew_orders.json")


def load():
    try:
        return json.load(open(path(), encoding="utf8"))
    except Exception:
        return {"schema": 1, "orders": [], "next": 1}


def save(d):
    os.makedirs(os.path.dirname(path()), exist_ok=True)
    tmp = path() + ".tmp"
    json.dump(d, open(tmp, "w", encoding="utf8"), indent=1, ensure_ascii=False)
    os.replace(tmp, path())


def add(kind, who, text, world_label=""):
    d = load()
    o = {"id": d["next"], "kind": kind, "who": who, "text": text, "given": world_label, "status": "open", "result": None, "tone": None, "remembered_at_port": True}
    d["orders"].append(o); d["next"] += 1; save(d)
    return o


def close(oid, result, tone="neutral"):
    d = load()
    for o in d["orders"]:
        if o["id"] == int(oid):
            o["status"] = "done"; o["result"] = result; o["tone"] = tone; save(d); return o
    raise KeyError(oid)


def due():
    return [o for o in load()["orders"] if o.get("remembered_at_port")]
