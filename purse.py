#!/usr/bin/env python3.11
"""purse.py (FB-130, GENERAL): a party purse and per-character inventory for any campaign, kept in the campaign's save (game['purse'], game['inventory']).
`purse status` | `purse add 4gp [why]` | `purse spend 12sp [why]` | `purse break 9gp` | `purse item add <who|party> <item>` | `purse item drop <who|party> <item>`.
Coin is whole cp internally: 1 gp = 10 sp = 100 cp, as in the rules. Sea crew pay and the ship chest stay separate. Nothing here rolls dice or advances time."""
import re

CP = {"cp": 1, "sp": 10, "ep": 50, "gp": 100, "pp": 1000}


def parse(text):
    m = re.fullmatch(r"\s*(\d+)\s*(cp|sp|ep|gp|pp)\s*", str(text).lower())
    if not m:
        raise ValueError(f"amount must look like 4gp or 12sp, not {text!r}")
    return int(m.group(1)), m.group(2)


def purse(g):
    p = g.setdefault("purse", {"cp": 0, "sp": 0, "ep": 0, "gp": 0, "pp": 0, "log": []})
    p.setdefault("log", [])
    return p


def total_cp(p):
    return sum(p.get(k, 0) * v for k, v in CP.items())


def label(p):
    parts = [f"{p[k]} {k}" for k in ("pp", "gp", "ep", "sp", "cp") if p.get(k)]
    return ", ".join(parts) or "no coin"


def _log(p, kind, amount, why, t):
    p["log"].append({"kind": kind, "amount": amount, "why": why, "t": t})


def add(g, text, why=""):
    n, d = parse(text)
    p = purse(g)
    p[d] = p.get(d, 0) + n
    _log(p, "add", f"{n}{d}", why, g.get("t"))
    return p


def spend(g, text, why=""):
    """Pay in the named coin first, then break larger coin, smallest first. Refuses if the purse can't cover it."""
    n, d = parse(text)
    p = purse(g)
    need = n * CP[d]
    if total_cp(p) < need:
        raise ValueError(f"the purse holds {label(p)}, which won't cover {n}{d}")
    take = min(p.get(d, 0), n)
    p[d] = p.get(d, 0) - take
    need -= take * CP[d]
    for k in ("cp", "sp", "ep", "gp", "pp"):
        while need > 0 and p.get(k, 0) > 0:
            p[k] -= 1
            need -= CP[k]
    if need < 0:                                 # change back, largest coin first
        change = -need
        for k in ("pp", "gp", "ep", "sp", "cp"):
            q, change = divmod(change, CP[k])
            if k != "ep":
                p[k] = p.get(k, 0) + q
            else:
                change += q * CP[k]
    _log(p, "spend", f"{n}{d}", why, g.get("t"))
    return p


def break_coin(g, text):
    """Turn gold into silver or silver into copper, one denomination down."""
    n, d = parse(text)
    down = {"gp": "sp", "sp": "cp", "pp": "gp"}.get(d)
    p = purse(g)
    if not down or p.get(d, 0) < n:
        raise ValueError(f"can't break {n}{d} from {label(p)}")
    p[d] -= n
    p[down] = p.get(down, 0) + n * CP[d] // CP[down]
    _log(p, "break", f"{n}{d}", f"into {down}", g.get("t"))
    return p


def items(g, who=None):
    inv = g.setdefault("inventory", {})
    return inv if who is None else inv.setdefault(who, [])


def item_add(g, who, name):
    items(g, who).append(name)
    return items(g, who)


def item_drop(g, who, name):
    lst = items(g, who)
    for i, x in enumerate(lst):
        if x.lower() == name.lower():
            lst.pop(i)
            return lst
    raise ValueError(f"{who} isn't carrying {name!r}")


def run(g, rest):
    verb = (rest or ["status"])[0]
    r = rest[1:]
    if verb == "status":
        pass
    elif verb in ("add", "spend"):
        (add if verb == "add" else spend)(g, r[0], " ".join(r[1:]))
    elif verb == "break":
        break_coin(g, r[0])
    elif verb == "item" and r and r[0] in ("add", "drop") and len(r) >= 3:
        (item_add if r[0] == "add" else item_drop)(g, r[1], " ".join(r[2:]))
    else:
        raise ValueError("usage: purse status|add 4gp [why]|spend 12sp [why]|break 9gp|item add|drop <who|party> <item>")
    p = purse(g)
    return {"purse": label(p), "coin": {k: p.get(k, 0) for k in CP}, "inventory": items(g)}
