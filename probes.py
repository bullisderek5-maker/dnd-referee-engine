#!/usr/bin/env python3.11
"""probes.py (DM Engine #8, the Curious Director; GENERAL, every campaign): MICRO-HOOKS + THE EXPLORATION-HEAVY LEARNER.

draw(g, sid, roller, player)  picks a probe type for that player: weight = floor + learned bite rate (Beta prior), boosted when the type has not
                              been offered for `untested_boost_after` scenes.  The floor means NO TYPE EVER FALLS TO ZERO (never a funnel).
                              The wording comes from the campaign's curious_flavor.json (else the general text).  The draw is a logged dice draw.
result(g, player, type, bit)  records a bite (the player followed it up) or an ignore.
weights(g, player, sid)       the current weights (DM-only, for the debrief).
STATE: game['curious']['probes'] = {scene: n, players: {player: {type: {offered, bit, last_scene}}}, log: [...]}"""
import curious_profile as CP


def types():
    return CP.table("probe_hooks.json")["types"]


def _cfg(sid):
    return CP.load(sid).get("probes") or {}


def weights(g, player, sid=None):
    cfg = _cfg(sid)
    st = CP.peek(g, "probes")
    scene = int(st.get("scene", 0))
    mine = ((st.get("players") or {}).get(player) or {})
    out = {}
    for t in types():
        r = mine.get(t) or {}
        off, bit = int(r.get("offered", 0)), int(r.get("bit", 0))
        rate = (bit + cfg.get("prior_bites", 1)) / (off + cfg.get("prior_offers", 2))
        w = cfg.get("floor_weight", 0.08) + rate
        last = r.get("last_scene")
        if last is None or scene - int(last) >= int(cfg.get("untested_boost_after", 4)):
            w *= float(cfg.get("boost", 2.5))
        out[t] = round(w, 4)
    return out


def text_for(sid, t):
    fl = CP.flavor(sid).get("probes") or {}
    return fl.get(t) or types()[t]["text"]


def draw(g, sid, roller, player="host", exclude=()):
    w = {k: v for k, v in weights(g, player, sid).items() if k not in exclude}
    t, _, _ = roller.draw(w, who="curious_probe", context=f"probe type for {player}")
    st = CP.state(g, "probes")
    r = st.setdefault("players", {}).setdefault(player, {}).setdefault(t, {"offered": 0, "bit": 0})
    r["offered"] += 1
    r["last_scene"] = int(st.get("scene", 0))
    st.setdefault("log", []).append({"t": int((g or {}).get("t") or 0), "player": player, "type": t, "scene": r["last_scene"]})
    del st["log"][:-300]
    return {"type": t, "pillar": types()[t]["pillar"], "text": text_for(sid, t), "weights": w, "optional": True,
            "note": "light and optional: drop it in passing; record bite/ignore with `curious probe result`"}


def result(g, player, t, bit):
    st = CP.state(g, "probes")
    r = st.setdefault("players", {}).setdefault(player, {}).setdefault(t, {"offered": 0, "bit": 0})
    if bit:
        r["bit"] = int(r.get("bit", 0)) + 1
    st.setdefault("log", []).append({"t": int((g or {}).get("t") or 0), "player": player, "type": t, "result": "bit" if bit else "ignored"})
    return r


def next_scene(g):
    st = CP.state(g, "probes")
    st["scene"] = int(st.get("scene", 0)) + 1
    return st["scene"]
