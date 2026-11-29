#!/usr/bin/env python3.11
"""wildshape.py (FB-76): Druid WILD SHAPE (2024 SRD 5.2.1, Druid level 2).

    use-move <druid> wild_shape --option "<Form>"     shift (Bonus Action, spends a use, gains Temporary HP = Druid level, lasts half the Druid level in hours, min 1)
    use-move <druid> wild_shape --option end          leave the form early (Bonus Action)         (also:  wild-shape end <druid>)
    wild-shape status <druid>                         forms known, uses left, current form and time left

The form is a TIMED EFFECT on the world clock (statusfx.timed_*): it survives new-encounter / encounter-end, and statusfx.timed_reconcile re-applies it to the
creature that now stands for the druid.  While shifted the game statistics are the Beast's (AC, speeds, size, attacks, Str/Dex/Con, from monsters_2024.json); the druid keeps
HP, Hit Dice, Int/Wis/Cha, class features.  No spellcasting while shifted (Rules.cast refuses).  Hit points are ONE pool: Temporary HP absorb damage first, anything past
them lands on the druid's real HP, so excess damage carries over by itself; at 0 HP (or Incapacitated, or the time running out, or `end`) the druid reverts.
Uses: 2 at level 2; regain 1 on a Short Rest and all on a Long Rest (pc_records / rest_record do that; this module only spends).
The sheet's wild_shape block (creature record `wild_shape`) lists the known forms, the CR cap and the table restriction (a companion: WATER forms only).
"""
import copy, json, os, sys
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

INCAPACITATING = {"incapacitated", "paralyzed", "petrified", "stunned", "unconscious"}
KEEP_ABILITIES = ("int", "wis", "cha")


def sheet_data(c):
    """The druid's wild_shape block: on the combatant, else from its creature record (older combatants were built before the block was copied)."""
    ws = c.get("wild_shape")
    if isinstance(ws, dict):
        return ws
    cid = c.get("creature_id") or c.get("id")
    try:
        import creatures as C
        store = C.CreatureStore()
        if store.exists(cid):
            rec = store.get(cid).d
            if isinstance(rec.get("wild_shape"), dict):
                return rec["wild_shape"]
    except Exception:
        pass
    return None


def _cr(x):
    try:
        return Fraction(str(x))
    except Exception:
        return Fraction(0)


def forms(c):
    ws = sheet_data(c) or {}
    return list(ws.get("forms") or [])


def find_form(c, option):
    opt = str(option or "").strip().lower()
    fl = forms(c)
    for f in fl:
        if f["name"].lower() == opt:
            return f
    hits = [f for f in fl if opt and (opt in f["name"].lower() or opt in str(f.get("stat_block", "")).lower())]
    return hits[0] if len(hits) == 1 else None


def hours_for(c):
    return max(1, int(c.get("level") or 2) // 2)


def info(c):
    ws = sheet_data(c) or {}
    return {"forms": [f["name"] for f in forms(c)], "max_cr": ws.get("max_cr"), "uses_left": (c.get("uses") or {}).get("Wild Shape"), "shifted": c.get("wild_shape_active"),
            "restriction": ws.get("restriction"), "hours": hours_for(c), "temp_hp": int(c.get("level") or 2)}


# ------------------------------------------------------------------ the swap (idempotent, no costs)
def _beast(form):
    import monsters
    return monsters.get(form.get("stat_block") or form["name"])


def apply_form(c, form):
    """Replace the druid's game statistics with the Beast's.  No costs, no timing: callers spend uses / create the timed record."""
    m = _beast(form)
    base = c.pop("tfx_base", None)                         # timed AC/speed buffs are suspended while shifted (statusfx.timed_reconcile re-applies them on revert)
    if base:
        c["ac"], c["speed"] = base["ac"], base["speed"]
    if not c.get("ws_orig"):
        c["ws_orig"] = {"ac": c["ac"], "speed": copy.deepcopy(c["speed"]), "size": c.get("size"), "attacks": copy.deepcopy(c.get("attacks")),
                        "attacks_per_action": c.get("attacks_per_action"), "abilities": copy.deepcopy(c["abilities"]), "held": copy.deepcopy(c.get("held")),
                        "initiative_bonus": c.get("initiative_bonus")}
    c["ac"] = m["ac"]
    c["speed"] = dict(m["speed"])
    c["size"] = m["size"]
    c["attacks"] = [copy.deepcopy(a) for a in m["actions"] if a.get("kind") == "attack"]
    c["attacks_per_action"] = 1
    ab = c["abilities"]
    for k in ("str", "dex", "con"):                        # Str/Dex/Con from the Beast; saving-throw proficiency is kept (the higher of the two saves)
        mine, theirs = ab.get(k, {}), m["abilities"][k]
        prof = max(0, mine.get("save", mine.get("mod", 0)) - mine.get("mod", 0))
        ab[k] = {"score": theirs["score"], "mod": theirs["mod"], "save": max(theirs.get("save", theirs["mod"]), theirs["mod"] + prof)}
    c["held"] = []
    c["wild_shape_active"] = {"form": form["name"], "stat_block": m["name"], "cr": form.get("cr")}
    return m


def revert(c, why="ended"):
    """Back to the druid's own statistics.  -> facts (empty if not shifted).  Temporary HP already gained stay (they are the druid's, spent first as usual)."""
    ws = c.get("wild_shape_active")
    if not ws:
        return []
    o = c.pop("ws_orig", None) or {}
    for k in ("ac", "speed", "size", "attacks", "attacks_per_action", "abilities", "initiative_bonus"):
        if k in o and o[k] is not None:
            c[k] = o[k]
    if o.get("held") is not None:
        c["held"] = o["held"]
    c.pop("wild_shape_active", None)
    return [{"type": "WILD_SHAPE_ENDED", "who": c["id"], "who_name": c["name"], "form": ws["form"], "why": why,
             "note": f"{c['name']} returns to their own shape ({c['hp']}/{c['max_hp']} HP, {c.get('temp_hp', 0)} temp)"}]


def reapply(c, rec):
    """statusfx.timed_reconcile: the effect is running but this combatant is not in the form (fresh encounter): put it back.  Free."""
    form = next((f for f in forms(c) if f["name"] == (rec.get("data") or {}).get("form")), None) or {"name": (rec.get("data") or {}).get("form"), "stat_block": (rec.get("data") or {}).get("stat_block")}
    try:
        apply_form(c, form)
    except Exception:
        return []
    return [{"type": "WILD_SHAPE_ACTIVE", "who": c["id"], "form": form["name"], "note": "the form carries over into this encounter"}]


# ------------------------------------------------------------------ commands
def use(rules, c, option=None):
    """use-move <druid> wild_shape [--option <Form>|end].  -> {ok, facts, summary}"""
    import features as F
    import statusfx as SX
    ws = sheet_data(c)
    if not ws:
        return F.fail(c, {"type": "NOT_KNOWN", "fact": "NO_WILD_SHAPE", "by": c["id"], "note": "this creature has no wild_shape block (Druid level 2+)"})
    opt = (option or "").strip()
    if not opt or opt.lower() in ("status", "list", "forms"):
        i = info(c)
        left = None
        g = SX.tgame(rules.s)
        if g and c.get("wild_shape_active"):
            r = next((r for r in SX.timed_records(g, c["id"]) if r["key"] == "wild_shape"), None)
            left = SX.fmt_left(r["ends_t"] - g["t"]) if r and r.get("ends_t") is not None else None
        txt = (f"{c['name']} is shifted into {c['wild_shape_active']['form']}" + (f" ({left} left)" if left else "") if c.get("wild_shape_active") else f"{c['name']} is in their own shape") + \
              f"; Wild Shape uses left: {i['uses_left']}; forms: {', '.join(i['forms'])} (CR cap {i['max_cr']})"
        return {"ok": True, "facts": [{"type": "WILD_SHAPE_STATUS", "who": c["id"], **i, "left": left}], "summary": txt}
    if opt.lower() in ("end", "revert", "leave", "off"):
        return end(rules, c)
    form = find_form(c, opt)
    if form is None:
        return F.fail(c, {"type": "NOT_KNOWN", "fact": "UNKNOWN_FORM", "by": c["id"], "form": opt, "known_forms": [f["name"] for f in forms(c)],
                          "restriction": ws.get("restriction")})
    cap = _cr(ws.get("max_cr", "1/4"))
    if _cr(form.get("cr", 0)) > cap:
        return F.fail(c, {"type": "NOT_AVAILABLE", "fact": "FORM_ABOVE_CR_CAP", "by": c["id"], "form": form["name"], "cr": form.get("cr"), "cap": ws.get("max_cr")})
    try:
        m = _beast(form)
    except KeyError as e:
        return F.fail(c, {"type": "NOT_AVAILABLE", "fact": "NO_STAT_BLOCK", "by": c["id"], "form": form["name"], "error": str(e)})
    if "fly" in (m.get("speed") or {}) and not ws.get("fly_allowed"):
        return F.fail(c, {"type": "NOT_AVAILABLE", "fact": "NO_FLYING_FORMS_YET", "by": c["id"], "form": form["name"]})
    if rules.is_incapacitated(c) or c.get("hp", 1) <= 0:
        return F.fail(c, {"type": "NOT_AVAILABLE", "fact": "INCAPACITATED", "by": c["id"], "note": "cannot use Wild Shape while Incapacitated or at 0 HP"})
    if (c.get("uses") or {}).get("Wild Shape", 0) < 1:
        return F.fail(c, {"type": "NO_RESOURCE_LEFT", "fact": "NO_RESOURCE_LEFT", "by": c["id"], "resource": "Wild Shape", "left": 0, "note": "regain 1 on a Short Rest, all on a Long Rest"})
    blk = F.spend(rules, c, "bonus", "Wild Shape")
    if blk:
        return F.fail(c, blk)
    F.spend_resource(c, "Wild Shape")
    facts = []
    if c.get("wild_shape_active"):                             # using it again swaps forms (it costs another use)
        facts += revert(c, f"changed to {form['name']}")
    hours = hours_for(c)
    thp = int(c.get("level") or 2)
    data = {"form": form["name"], "stat_block": m["name"], "hours": hours, "temp_hp": thp}
    r = SX.timed_add(rules.s, c["id"], "wild_shape", caster=c["id"], source="Wild Shape", duration=hours * 3600, concentration=False, data=data, mech={})
    if r["ok"]:
        facts += [f for f in r["facts"] if f.get("type") != "info"]
    if not c.get("wild_shape_active"):                         # no world clock in this state (plain cli state / unit test): shift without a timer
        apply_form(c, form)
        c["ws_untimed"] = True
    facts.append(rules.add_temp_hp(c, thp)["facts"][0])
    facts.append({"type": "WILD_SHAPE", "who": c["id"], "who_name": c["name"], "form": form["name"], "stat_block": m["name"], "ac": c["ac"], "hp": f"{c['hp']}/{c['max_hp']}",
                  "temp_hp": c["temp_hp"], "speed": dict(c["speed"]), "hours": hours, "uses_left": c["uses"]["Wild Shape"],
                  "attacks": [a["name"] for a in c["attacks"]], "no_spellcasting": True,
                  "note": "game statistics are the Beast's; keeps HP/Int/Wis/Cha; no spellcasting; reverts at 0 HP, when Incapacitated, when the time runs out, or as a Bonus Action"})
    return {"ok": True, "facts": facts, "summary": f"{c['name']} shifts into a {form['name']} (AC {c['ac']}, {c['temp_hp']} temp HP, {hours} h, {c['uses']['Wild Shape']} use(s) left)"}


def end(rules, c, free=False):
    """Leave the form: a Bonus Action (free=True for engine-driven reverts)."""
    import features as F
    import statusfx as SX
    if not c.get("wild_shape_active"):
        return {"ok": True, "facts": [{"type": "info", "note": f"{c['name']} is not shifted"}], "summary": f"{c['name']} is not in a Wild Shape form"}
    if not free:
        blk = F.spend(rules, c, "bonus", "Leave Wild Shape")
        if blk:
            return F.fail(c, blk)
    r = SX.timed_end(rules.s, "wild_shape", c["id"], why="left the form") if SX.tgame(rules.s) else {"facts": []}
    facts = list(r.get("facts", []))
    facts += revert(c, "left the form")                        # no-op when the reconcile inside timed_end already reverted
    c.pop("ws_untimed", None)
    if not any(f.get("type") == "WILD_SHAPE_ENDED" for f in facts):
        facts.append({"type": "WILD_SHAPE_ENDED", "who": c["id"], "who_name": c["name"], "why": "left the form", "note": f"{c['name']} returns to their own shape"})
    return {"ok": True, "facts": facts, "summary": f"{c['name']} leaves the Wild Shape form ({c['hp']}/{c['max_hp']} HP, {c.get('temp_hp', 0)} temp)"}


def on_damage(rules, c):
    """Rules.apply_damage hook: at 0 HP the druid reverts (the HP pool is the druid's own, so damage past the Temporary HP is already carried over)."""
    if not c.get("wild_shape_active") or c.get("hp", 1) > 0:
        return []
    import statusfx as SX
    facts = []
    if SX.tgame(rules.s):
        facts += SX.timed_end(rules.s, "wild_shape", c["id"], why="dropped to 0 HP")["facts"]
    facts += revert(c, "dropped to 0 HP")
    return facts


def main(argv=None):
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
