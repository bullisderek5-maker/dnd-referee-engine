#!/usr/bin/env python3.11
"""combatflow.py (FB-143, dm_loop section 000zzzzzzz): strictly turn-based combat helpers. New behavior is OPT-IN per campaign (campaign_cfg.json "combat_flow": true);
the bug-fix parts (surrendered/fled/captive never act or react, setup distance warning, per-attack sequence output) are always on.
  flag()                      the campaign switch
  unused_prompts(rules, c)    turn-end confirm for a PLAYER-controlled combatant: unused movement, bonus action, reaction (answer: end-turn --confirm)
  move_preview(rules, c, dest) the enemies that would get an opportunity attack on this move (empty = free)
  setup_distance(rules)       can anyone engage on round 1? (fact, never blocks)
  sequence(results)           one entry per attack of each actor's turn (multiattack shown one result at a time)
  inactive(c)                 surrendered / fled / captive / dead: takes no actions and no reactions
Nothing here rolls dice; the player-visible text names no DC or hidden value."""


def flag(name="combat_flow"):
    try:
        import scope
        return bool(scope.campaign_cfg(scope.active()).get(name))
    except Exception:
        return False


def inactive(c):
    return bool(c.get("dead") or c.get("fled") or c.get("surrendered") or "captive" in (c.get("conditions") or {}))


def _player_controlled(c):
    return c.get("side") == "party" and c.get("kind") == "pc" and not c.get("ai_controlled") and c.get("control") != "engine"


def unused_prompts(rules, c):
    """-> [PROMPT facts]. Only for a standing player-controlled combatant, only when the flag is on."""
    if not flag() or not _player_controlled(c) or c["hp"] <= 0 or rules.is_incapacitated(c):
        return []
    import features as F
    e = F.econ(c)
    out = []
    left = rules.move_budget(c)
    if left > 0:
        out.append(f"{left} ft of movement")
    if e.get("bonus") is None and not c.get("bonus_used"):
        out.append("your bonus action")
    if not c.get("reaction_used") and e.get("reaction") is None:
        out.append("your reaction (held for the enemy's turn)")
    if not out:
        return []
    return [{"type": "PROMPT", "kind": "turn_end_confirm", "who": c["id"], "unused": out, "text": f"{c['name']}: unused: " + ", ".join(out) + ". End the turn?",
             "answer_with": "end-turn --confirm (or use them first)"}]


def move_preview(rules, c, dest, dash=False):
    """Enemies that would get an opportunity attack along the cheapest route. [] when disengaging, free, or nothing is provoked."""
    if c.get("disengaged") or not c.get("pos"):
        return []
    kind = "walk"
    budget = rules.move_budget(c, kind)
    reach = rules.reachable(c, budget * (2 if dash and not c.get("dashed") else 1)) if budget >= 0 else {}
    if dest not in reach:
        return []
    cost, route = reach[dest]
    cur, hit = c["pos"], {}
    for cell in route:
        for o in rules.threatened_by(c, cur, cell):
            hit[o["id"]] = o["name"]
        cur = cell
    return [{"id": k, "name": v} for k, v in hit.items()]


def setup_distance(rules):
    """Fact when nobody can reach a foe on round 1 (distance beyond walk speed + reach / range). Pure read."""
    import grid
    cb = [c for c in rules.enc["combatants"].values() if c.get("pos") and not c["dead"] and not c["fled"] and not c.get("surrendered") and c["hp"] > 0]
    pty = [c for c in cb if c["side"] == "party"]
    foe = [c for c in cb if c["side"] == "enemy"]
    if not pty or not foe:
        return None
    best = None
    for p in pty:
        for f in foe:
            try:
                d = grid.min_dist_ft(rules.fp(p), rules.fp(f), rules.mode())
            except Exception:
                continue
            if best is None or d < best:
                best = d

    def engage(c):
        spd = rules.speed_of(c)
        def reach_of(a):
            r_ = a.get("range")
            return int(r_[0]) if isinstance(r_, (list, tuple)) and r_ else int(a.get("reach") or 5)
        rng = max([reach_of(a) for a in (c.get("attacks") or [])] or [5])
        return spd + rng
    can = max([engage(c) for c in pty + foe] or [0])
    if best is None or best <= can:
        return None
    return {"type": "SETUP_DISTANCE", "nearest_ft": int(best), "best_round1_reach_ft": int(can), "warning": f"the nearest pair is {int(best)} ft apart; nobody can engage on round 1 (best walk + reach/range is {int(can)} ft). Move the gang in, or telegraph and let them close."}


def sequence(results):
    """[{actor, step, of, summary, facts}] one entry per attack roll fact of each actor's turn (a multiattack shows as 'attack 2 of 3')."""
    seq = []
    for r in results or []:
        atk = [f for f in r.get("facts", []) if isinstance(f, dict) and f.get("type") == "attack"]
        n = len(atk)
        for i, f in enumerate(atk, 1):
            seq.append({"actor": r.get("who"), "step": i, "of": n, "fact": f})
    return seq


def flurry_offer(rules, c):
    """Warrior of Mercy: before Flurry of Blows runs, offer the free swap of ONE strike for Hand of Healing on a hurt ally in reach. -> PROMPT fact or None. Opt-in (combat_flow)."""
    if not flag():
        return None
    import features as F
    if not F.has(c, "hand_of_healing"):
        return None
    hurt = []
    for o in rules.enc["combatants"].values():
        if o["id"] == c["id"] or o["side"] != c["side"] or o["dead"] or o["hp"] >= o["max_hp"] or not o.get("pos"):
            continue
        d = rules.dist(c, o)
        if d is not None and d <= 5:
            hurt.append({"id": o["id"], "name": o["name"], "hp": f"{o['hp']}/{o['max_hp']}"})
    if not hurt:
        return None
    return {"type": "PROMPT", "kind": "flurry_offer", "who": c["id"], "hurt_allies_in_reach": hurt,
            "text": f"{c['name']}: replace one of the two Flurry strikes with Hand of Healing (no extra Focus Point)? Hurt in reach: " + ", ".join(h["name"] for h in hurt),
            "answer_with": "--heal-target <id> (one strike becomes the heal) | --no-heal (both strikes)"}
