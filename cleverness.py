#!/usr/bin/env python3.11
"""cleverness.py (DM Engine #8, the Curious Director; GENERAL, every campaign): REWARD CLEVER PLAY, DEMAND CLEVER OBSTACLES.

check(approaches)       a designed obstacle must have >= 3 viable approaches, >= 2 of them non-combat (director_mix.json `cleverness`).
                        approaches: [{name, pillar, tags?, who?, ability?}]; an approach is non-combat when its pillar is social or exploration.
novelty(text, sid, ...) 0..1 novelty of one player action: rarely used abilities named (kit usage), a non-combat answer in a combat situation,
                        combining characters (directing another character), using the environment, a "what if" framing, and distance from
                        the player's recent actions (topic overlap).  Pure: no state, no dice.
record(g, score, ...)   the session novelty log (game['curious']['novelty']) for the debrief and the "novelty rises" check (trend())."""
import re

import curious_profile as CP
import lens_signals as LS

ENV_WORDS = ("terrain", "high ground", "ledge", "cliff", "river", "water", "rope", "barrel", "chandelier", "fire", "smoke", "fog", "mud", "ice",
             "door", "bridge", "rigging", "mast", "tide", "current", "wind", "sand", "rocks", "boulder", "trap", "net", "oil", "lantern", "crate")


def check(approaches, sid=None):
    cfg = CP.load(sid).get("cleverness") or {}
    need, need_nc = int(cfg.get("min_approaches", 3)), int(cfg.get("min_noncombat", 2))
    viable = [a for a in approaches or [] if a.get("viable", True)]
    nc = [a for a in viable if a.get("pillar") in ("social", "exploration")]
    ok = len(viable) >= need and len(nc) >= need_nc
    return {"ok": ok, "approaches": len(viable), "noncombat": len(nc), "need": need, "need_noncombat": need_nc,
            "missing": [] if ok else ([f"{need - len(viable)} more approach(es)"] if len(viable) < need else []) + ([f"{need_nc - len(nc)} more non-combat"] if len(nc) < need_nc else [])}


def novelty(text, sid=None, situation=None, idx=None, recent=(), names=()):
    """-> {score 0..1, parts{...}}.  recent: the player's last classified turns (lens_signals.classify dicts)."""
    c = LS.classify(text, names)
    t = (text or "").lower()
    parts = {}
    rare = 0.0
    if idx:
        for e in idx["kit"]:
            for k in __import__("kit_index").match_keys(e):
                if len(k) > 3 and re.search(rf"\b{re.escape(k)}\b", t):
                    rare = max(rare, 1.0 / (1.0 + e["uses"]))
    parts["rare_ability"] = round(rare, 3)
    parts["noncombat_answer"] = 1.0 if (situation == "combat" and c["pillar"] in ("social", "exploration")) else 0.0
    parts["combo"] = 1.0 if c["directs"] else 0.0
    parts["environment"] = min(1.0, sum(1 for w in ENV_WORDS if re.search(rf"\b{re.escape(w)}\b", t)) / 2.0)
    parts["what_if"] = 1.0 if c["question"] == "what_if" else 0.0
    if recent:
        seen = {}
        for r in recent:
            for k in r.get("topics") or {}:
                seen[k] = seen.get(k, 0) + 1
        mine = set(c["topics"])
        overlap = (sum(1 for k in mine if seen.get(k, 0) >= max(2, len(recent) // 2)) / len(mine)) if mine else 1.0
        parts["fresh"] = round(1.0 - overlap, 3)
    else:
        parts["fresh"] = 0.5
    w = {"rare_ability": 0.25, "noncombat_answer": 0.2, "combo": 0.15, "environment": 0.15, "what_if": 0.1, "fresh": 0.15}
    score = round(sum(parts[k] * w[k] for k in w), 3)
    return {"score": score, "parts": parts, "pillar": c["pillar"]}


def record(g, score, player=None, note=None):
    st = CP.state(g, "novelty")
    log = st.setdefault("log", [])
    log.append({"t": int((g or {}).get("t") or 0), "s": score, "p": player, "n": (note or "")[:80]})
    del log[:-500]
    return st


def trend(g, window=20):
    """-> {first, last, rising}: mean novelty of the first vs the last `window` records."""
    log = CP.peek(g, "novelty").get("log") or []
    if len(log) < 4:
        return {"n": len(log), "rising": None}
    w = min(window, len(log) // 2)
    a = sum(x["s"] for x in log[:w]) / w
    b = sum(x["s"] for x in log[-w:]) / w
    return {"n": len(log), "first": round(a, 3), "last": round(b, 3), "rising": b > a}
