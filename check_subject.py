"""check_subject.py (A3): `check <id>` for ANY creature, not only encounter combatants.
Order: encounter combatant (unchanged) -> creature record (companions, NPCs, PCs; hydrated in memory only) -> beast in game['beasts'] (its species stat block) -> a monster name.
The temporary combatant is NEVER added to the encounter and nothing is saved: a check is a roll, not a combat entry. Beasts and monsters use their stat-block skills (Perception etc.)."""
import os, json
import state as S


def _norm(x):
    return str(x).lower().replace(" ", "_")


def _from_monster(key, cid, name, skills_from=None):
    import monsters
    enc = S.new_encounter("check")
    c = S.make_monster(enc, key, name=name)
    c["id"] = cid
    m = monsters.get(key)
    c["skills"] = {k.replace(" ", "_").lower(): v for k, v in (m.get("skills_map") or {}).items()}
    c.setdefault("effects", {})
    return c


def build(ctx, ref):
    """-> temp combatant dict or None."""
    low = _norm(ref)
    try:
        import creatures, npc
        store = creatures.CreatureStore()
        cid = next((x for x in (ref, low) if store.exists(x)), None)
        if cid:
            cr = store.get(cid)
            if cr.d.get("stats") is None:
                cr, _ = npc.hydrate(store, cid)                       # in memory for the roll; hydrate persists the record the way the engine already does for any NPC
            c = cr.to_combatant(S.new_encounter("check"))
            c["id"] = cid; c.setdefault("effects", {})
            return c
    except Exception:
        pass
    try:
        import timecost, beast as BE
        g = timecost.game_of(ctx.st)
        b = (BE.beasts(g) if isinstance(g, dict) else {}).get(ref) or (BE.beasts(g) if isinstance(g, dict) else {}).get(low)
        if b:
            return _from_monster(b["species"], b["id"], b["name"])
    except Exception:
        pass
    try:
        import monsters
        m = monsters.get(ref)
        return _from_monster(m["name"], _norm(m["name"]), m["name"])
    except Exception:
        pass
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pcs")          # a PC sheet that is not in this encounter
    try:
        for fn in sorted(os.listdir(here)):
            if fn.endswith(".json"):
                d = json.load(open(os.path.join(here, fn), encoding="utf8"))
                if _norm(d.get("name", "")) == low or _norm(d.get("name", "")).startswith(low) or fn[:-5] == low:
                    enc = S.new_encounter("check")
                    c = S.make_pc_from_json(enc, d, pos=None)
                    c.setdefault("effects", {})
                    return c
    except Exception:
        pass
    return None


def attach(ctx, ref):
    """If `ref` is not addressable through ctx.rules.c, make it addressable (read-only) for this command. Returns True when a temp subject was attached."""
    import rules as R
    try:
        ctx.rules.c(ref)
        return False
    except R.RulesError:
        pass
    tc = build(ctx, ref)
    if tc is None:
        return False
    orig = ctx.rules.fallback
    keys = {_norm(ref), _norm(tc["id"])}
    ctx.rules.fallback = lambda r: tc if _norm(r) in keys else (orig(r) if orig else None)
    return True
