"""spellprep.py: a shifter companion's RANDOM spell preparation with earned MASTERY (design note/101). DM-only; nobody chooses his spells.

 - His spellbook and cantrips are drawn at random (engine dice) from the full-scope wizard pool (data/tables/shifter_wizard_spells.json).
 - Prepared total P = wizard level + INT mod. After every LONG REST the prepared list is rebuilt:
   K = min(P - 1, floor(P * (level - 5) / 6)) spells are MASTERED (retained, not re-rolled), chosen by USE (the spells he cast most;
   ties broken by engine dice); the other P - K are RANDOM, drawn from the rest of his spellbook.
 - Level-up adds 2 random spells to the spellbook.
Inert unless the active scope has _dm_only/SHIFTER_RANDOM_SPELLS.json.
"""
import json
import os

import common

POOL = os.path.join(common.ENGINE_DIR, "data", "tables", "shifter_wizard_spells.json")


def _dm_dir():
    import scope
    return os.path.join(scope.scope_dir(scope.active()), "_dm_only")


def load_cfg():
    try:
        p = os.path.join(_dm_dir(), "SHIFTER_RANDOM_SPELLS.json")
        if not os.path.exists(p):
            return None
        import scope
        cp = os.path.join(scope.scope_dir(scope.active()), "creatures", "shifter.json")
        rec = json.load(open(cp, encoding="utf8")) if os.path.exists(cp) else {}
        return {"path": p, "kit": json.load(open(p, encoding="utf8")), "creature_path": cp, "pool": json.load(open(POOL, encoding="utf8"))["pools"],
                "level": int(rec.get("level") or 5), "int_mod": int(((rec.get("abilities") or {}).get("int") or {}).get("mod", 4))}
    except Exception:
        return None


def prepared_total(level, int_mod):
    return max(1, level + int_mod)


def mastered_count(level, int_mod):
    P = prepared_total(level, int_mod)
    return max(0, min(P - 1, int(P * max(0, level - 5) / 6)))


def caster_id(cfg=None):
    """FB-162 (all campaigns): the random-wizard's creature id comes from the scope's kit file (`who`); defaults to shifter for the Gatekeep kit."""
    cfg = cfg if cfg is not None else load_cfg()
    return str(((cfg or {}).get("kit") or {}).get("who") or "shifter").lower()


def _uses(game, cfg=None):
    return (game.get("spell_use") or {}).get(caster_id(cfg), {})


def use(game, spell):
    u = game.setdefault("spell_use", {}).setdefault(caster_id(), {})
    u[spell] = u.get(spell, 0) + 1
    return {"spell": spell, "uses": u[spell]}


def _name(entry):
    return entry.split("|")[1]


def _draw(items, k, roller, label):
    pool = list(items)
    got = []
    for i in range(min(k, len(pool))):
        r = roller.roll(f"1d{len(pool)}", who="shifter", context=f"spellprep: {label} draw {i + 1}")["total"]
        got.append(pool.pop(r - 1))
    return got


def rest(game, roller, cfg=None):
    cfg = cfg or load_cfg()
    if not cfg:
        return {"ok": False, "error": "no random wizard in this scope"}
    kit = cfg["kit"]
    P = prepared_total(cfg["level"], cfg["int_mod"])
    K = mastered_count(cfg["level"], cfg["int_mod"])
    uses = _uses(game, cfg)
    book = list(kit["spellbook"])
    cur = [s for s in kit.get("prepared", []) if s in book]
    # mastered = most-used among the book; ties by dice
    ranked = sorted(cur, key=lambda s: -uses.get(_name(s), 0))
    kept = []
    i = 0
    while len(kept) < K and i < len(ranked):
        top = uses.get(_name(ranked[i]), 0)
        group = [s for s in ranked[i:] if uses.get(_name(s), 0) == top]
        need = K - len(kept)
        kept += group if len(group) <= need else _draw(group, need, roller, "mastery tie-break")
        i += len(group)
    rest_pool = [s for s in book if s not in kept]
    rnd = _draw(rest_pool, max(0, P - len(kept)), roller, "random prepared")
    kit["prepared"] = kept + rnd
    kit["mastered"] = kept                                              # FB-165: wildcast casts these directly (no tug-of-war)
    json.dump(kit, open(cfg["path"], "w", encoding="utf8"), indent=1)
    return {"ok": True, "prepared_total": P, "mastered": kept, "random": rnd, "mastered_count": len(kept)}


def levelup(roller, cfg=None, n=2):
    cfg = cfg or load_cfg()
    if not cfg:
        return {"ok": False, "error": "no random wizard in this scope"}
    kit = cfg["kit"]
    maxlvl = min(3, (cfg["level"] + 1) // 2)
    have = set(kit["spellbook"])
    names = [f"{lv}|{s}" for lv in range(1, maxlvl + 1) for s in cfg["pool"][str(lv)] if f"{lv}|{s}" not in have]
    added = _draw(names, n, roller, "level-up spellbook")
    kit["spellbook"] = kit["spellbook"] + added
    json.dump(kit, open(cfg["path"], "w", encoding="utf8"), indent=1)
    return {"ok": True, "added": added, "note": "pool currently stops at 3rd level; extend shifter_wizard_spells.json for higher slots" if cfg["level"] >= 7 else ""}


def canonical(spell):
    """FB-162: match a spoken spell name to the kit's entry name (case/spacing-insensitive); unknown names pass through."""
    cfg = load_cfg()
    want = " ".join(str(spell).split()).lower()
    if cfg:
        kit = cfg["kit"]
        for e in list(kit.get("spellbook", [])) + list(kit.get("prepared", [])) + list(kit.get("cantrips", [])):
            parts = e.split("|")
            nm = parts[1] if len(parts) > 2 and parts[0].isdigit() else parts[0]
            if nm.lower() == want:
                return nm
    return " ".join(str(spell).split())


def _cname(entry):
    return entry.split("|")[0]


def reroll_cantrips(game, roller, cfg=None):
    """FB-162 / FB-96: his CANTRIPS also rotate every long rest. Same count as now; mastery by use with the same gradient as prepared spells."""
    cfg = cfg or load_cfg()
    if not cfg:
        return {"ok": False, "error": "no random wizard in this scope"}
    kit = cfg["kit"]
    cur = list(kit.get("cantrips", []))
    n = len(cur) or 4
    K = min(max(0, n - 1), mastered_count(cfg["level"], cfg["int_mod"]))
    uses = _uses(game, cfg)
    ranked = sorted(cur, key=lambda s: -uses.get(_cname(s), 0))
    kept = [s for s in ranked[:K] if uses.get(_cname(s), 0) > 0]
    pool = []
    for s in cfg["pool"].get("0", []):
        nm = s.split("|")[0]
        if not any(_cname(k) == nm for k in kept):
            pool.append(s)
    rnd = _draw(pool, max(0, n - len(kept)), roller, "random cantrip")
    kit["cantrips"] = kept + rnd
    kit["cantrips_mastered"] = kept                                     # FB-165
    json.dump(kit, open(cfg["path"], "w", encoding="utf8"), indent=1)
    return {"ok": True, "cantrips": kit["cantrips"], "mastered": kept}


def after_long_rest(game, roller):
    """FB-162: the automatic long-rest rotation (called by rest.py on a FULL long rest). Inert outside a random-wizard scope."""
    cfg = load_cfg()
    if not cfg:
        return None
    prep = rest(game, roller, cfg)
    cfg = load_cfg()
    can = reroll_cantrips(game, roller, cfg)
    log = game.setdefault("spellprep_log", [])
    log.append({"t": int(game.get("t", 0)), "prepared": prep.get("mastered", []) + prep.get("random", []), "cantrips": can.get("cantrips")})
    del log[:-30]
    return {"type": "SPELLPREP_LONG_REST", "dm_only": True, "prepared": prep, "cantrips": can,
            "note": "a shifter companion's kit rotated (FB-96/162). DM-only: never tell the table his list."}


def status(game, cfg=None):
    cfg = cfg or load_cfg()
    if not cfg:
        return None
    P = prepared_total(cfg["level"], cfg["int_mod"])
    return {"level": cfg["level"], "prepared_total": P, "mastered_slots": mastered_count(cfg["level"], cfg["int_mod"]),
            "prepared": cfg["kit"].get("prepared", []), "cantrips": cfg["kit"].get("cantrips", []), "uses": _uses(game, cfg),
            "last_rotation": ((game.get("spellprep_log") or [None])[-1])}
