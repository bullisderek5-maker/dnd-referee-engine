#!/usr/bin/env python3.11
"""abuse.py: FB-18.2 SOCIAL ABUSE / DIMINISHING RETURNS.  A small per-NPC counter (rec.dm_only.abuse = {n, t, stage}) in data/tables/abuse.json.
Each intimidation / threat / slap / grab / throw adds; kindness and time (1 per hour) subtract.  Stages: fear -> resigned -> numb -> snap.  Crossing UP into a new stage triggers ONE
logged mood-pivot draw.  `say` raises the intimidation tier (DC) with the stage; `npc_act.weigh` reads the stage; fear-based cooperation fades from `numb` on."""
import re
import common, mood as M


def tbl():
    return common.load_static("tables/abuse.json")


def _st(rec):
    return rec.setdefault("dm_only", {}).setdefault("abuse", {"n": 0, "t": 0, "stage": "fear"})


def stage_of(n):
    s = "fear"
    for lo, name in tbl()["stages"]:
        if n >= lo:
            s = name
    return s


def decay(rec, now_t):
    """time decay: 1 point per decay_s since the last change.  Pure arithmetic."""
    a = _st(rec)
    if a["n"] > 0 and now_t is not None:
        d = int((now_t - a["t"]) // tbl()["decay_s"])
        if d > 0:
            a["n"] = max(0, a["n"] - d); a["t"] += d * tbl()["decay_s"]; a["stage"] = stage_of(a["n"])
    return a


def stage(rec, now_t=None):
    return decay(rec, now_t)["stage"] if (rec.get("dm_only") or {}).get("abuse") else "fear"


def level(rec):
    return ((rec.get("dm_only") or {}).get("abuse") or {}).get("n", 0)


def acts_in(text):
    t = (text or "").lower()
    return [k for k, ws in tbl()["words"].items() if any(w in t for w in ws)]


def bump(rec, act, now_t, roller=None, who="npc"):
    """Add the act's weight (kindness is negative), clamp 0..cap; on crossing UP into a new stage make the logged pivot draw.  -> (ABUSE fact, pivot_band|None)."""
    T = tbl()
    a = decay(rec, now_t)
    old = a["stage"]
    a["n"] = common.clamp(a["n"] + T["acts"].get(act, 0), 0, T["cap"])
    a["t"] = now_t if now_t is not None else a["t"]
    a["stage"] = stage_of(a["n"])
    band = None
    if T["stage_idx"][a["stage"]] > T["stage_idx"][old] and roller is not None and a["stage"] in T["pivot"]:
        band = roller.draw(T["pivot"][a["stage"]], who=who, context=f"abuse pivot -> {a['stage']} (mood matrix)")[0]
        rec["mood"]["current"] = band
        rec["mood"].setdefault("history", []).append({"event": f"abuse pivot ({a['stage']})", "from": None, "to": band})
    return {"type": "ABUSE", "target": rec["id"], "name": rec.get("name"), "level": a["n"], "cap": T["cap"], "act": act, "says": T["says"][a["stage"]] or None,
            "stage_dm_only": a["stage"], "pivot_dm_only": band, "prov_dm_only": {"src": "table", "short": f"abuse {a['n']}/{T['cap']}", "long": f"ENGINE:table abuse {a['n']}/{T['cap']}"}}, band
