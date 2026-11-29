#!/usr/bin/env python3.11
"""tacthint.py (B5, FB-70): the TACTICAL HINT MODULE.  For every party character who is NOT the active actor in a fight, one short suggestion line
plus the brief tracker (action / bonus / reaction / movement / slots).  No menus, no option lists, one sentence.

OPT-IN, OFF BY DEFAULT: campaign_cfg `tactical_hints: {"enabled": true}`.  Pure reader: never writes state, never rolls dice.
Everything comes from `sheetmode.available_moves` (the real sheet + live state), so nothing is invented: the suggested move is always one of the
character's currently legal moves.  Player-safe: it names moves and a target by display name, never an HP number, DC or hidden fact
(enemy condition is only "wounded" / "badly hurt" in plain words)."""
import copy

import sheetmode as SM

HEAL_WORDS = ("heal", "cure", "lay on hands", "mending hands", "life")
SKIP_PREFIX = ("Move up", "Swim", "Fly", "Climb", "Burrow", "Interact", "Speak")


def enabled(cfg=None):
    try:
        if cfg is None:
            import scope
            cfg = scope.campaign_cfg()
        v = cfg.get("tactical_hints")
        return bool(isinstance(v, dict) and v.get("enabled"))
    except Exception:
        return False


def _hpfrac(c):
    mx = c.get("max_hp") or 0
    return (c.get("hp", 0) / mx) if mx else 1.0


def _word(c):
    f = _hpfrac(c)
    return "badly hurt" if f <= 0.34 else ("wounded" if f <= 0.7 else "")


def _label(c):
    return c.get("name") or c.get("id")


def _is_heal(name):
    n = name.lower()
    return any(w in n for w in HEAL_WORDS)


def _pick_attack(moves):
    for m in moves:
        if m["move"].startswith("Attack:"):
            return m["move"]
    for m in moves:
        if m["move"].startswith("Cast ") and not _is_heal(m["move"]):
            return m["move"]
    for m in moves:
        if not m["move"].startswith(SKIP_PREFIX):
            return m["move"]
    return None


def hint(char_id, st, creature=None, sheet=None, **kw):
    """-> {id, name, tracker, line, in_combat}.  Out of combat the line is empty (the tracker only)."""
    res = SM.available_moves(char_id, st=st, creature=creature, sheet=sheet, **kw)
    out = {"id": res["id"], "name": res["name"], "tracker": res["tracker"], "in_combat": res["in_combat"], "line": ""}
    if not res["in_combat"]:
        return out
    enc = (st or {}).get("encounter") or {}
    combs = enc.get("combatants") or {}
    me = combs.get(res["id"]) or {}
    first = (res["name"] or res["id"]).split()[0]
    lm = res["legal_moves"]
    action, bonus = lm.get("Action") or [], lm.get("Bonus Action") or []
    if me.get("dead") or (me.get("hp") is not None and me["hp"] <= 0) or not (action or bonus):
        out["line"] = f"{first} can't act right now."
        return out
    mates = [c for c in combs.values() if c.get("side") == me.get("side") and c.get("id") != res["id"] and not c.get("dead")]
    foes = [c for c in combs.values() if c.get("side") != me.get("side") and not c.get("dead") and c.get("hp", 1) > 0 and not c.get("fled")]
    downed = [c for c in mates if c.get("hp", 1) <= 0]
    hurt = [c for c in mates if c.get("hp", 1) > 0 and _hpfrac(c) <= 0.34]
    heal = next((m["move"] for m in action + bonus if _is_heal(m["move"]) and m["move"].startswith("Cast")), None)
    if heal and (downed or hurt):
        tgt = (downed or sorted(hurt, key=_hpfrac))[0]
        out["line"] = f"{first}: {heal.replace('Cast ', 'cast ')} on {_label(tgt)}" + (" before they bleed out." if downed else ".")
        return out
    atk = _pick_attack(action)
    if atk and foes:
        tgt = sorted(foes, key=_hpfrac)[0]
        w = _word(tgt)
        line = f"{first}: {atk.replace('Attack: ', 'attack with ').replace('Cast ', 'cast ')} on the {w + ' ' if w else ''}{_label(tgt)}"
    elif atk:
        line = f"{first}: {atk.replace('Attack: ', 'ready ').replace('Cast ', 'cast ')}"
    else:
        line = f"{first}: take a defensive action (Dodge or Help)"
    bn = next((m["move"] for m in bonus if not _is_heal(m["move"])), None)
    if bn:
        line += f", then {bn.replace('Cast ', 'cast ')} as a bonus action"
    out["line"] = line + "."
    return out


def others(st, current_id=None, **kw):
    """Hints for every party character in the encounter except the active actor.  Never raises per character."""
    enc = (st or {}).get("encounter") or {}
    combs = enc.get("combatants") or {}
    order = enc.get("order") or []
    if current_id is None and order:
        current_id = order[enc.get("turn_index", 0) % len(order)]
    import creatures as C
    store = None
    res = []
    for cid, c in combs.items():
        if c.get("side") != "party" or cid == current_id or c.get("dead"):
            continue
        try:
            if store is None:
                store = C.CreatureStore()
            res.append(hint(cid, st, creature=kw.get("creatures", {}).get(cid) or store.get(cid).d))
        except Exception as e:
            res.append({"id": cid, "name": c.get("name") or cid, "tracker": "", "line": "", "in_combat": True, "error": str(e)})
    return res


def run(st, who=None, cfg=None):
    """CLI/session entry: {ok, summary, hints:[...]} or a refusal when the campaign has not opted in."""
    if not enabled(cfg):
        return {"ok": False, "summary": "tactical hints are off for this campaign (campaign_cfg tactical_hints.enabled)", "facts": []}
    hs = [hint(who, st)] if who else others(st)
    return {"ok": True, "summary": " | ".join(h["line"] or h["tracker"] for h in hs) or "no other characters in the fight", "facts": [], "hints": hs}
