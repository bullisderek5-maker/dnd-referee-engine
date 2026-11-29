"""shiftclock.py: involuntary shapechanger clock (the shifter companion; design note/101/102).

DM-ONLY and SILENT: every fact it returns is flagged dm_only; the narrator describes only what the characters see.
State lives in game["shift_clock"][who] so it is part of the campaign state (event-logged STATE deltas).

What it does
 - on_time(game, t0, t1, roller, in_combat): when the world clock passes his next due time, he makes a COMPOSURE roll
   (d20 + WIS mod + composure bonus (+3 while Sample Monk is near) vs DC 10 + fear). Success: the shift is held (re-roll the
   interval, fear -1). Failure: he shifts (form chosen by engine dice from the species list), fear +1. In combat a shift also
   rolls the wild-magic table. The next interval is picked by dice (unit by weight, dice count by weight, then the dice), and the
   fear band compresses or stretches it.
 - control(game, who, want, roller): a VOLUNTARY shift. The player announces a species. The check never prevents the shift:
   d20 + WIS mod + composure bonus vs the level DC. PASS = the chosen species, FAIL = a random species.
Inert unless the active scope has _dm_only/shifter_shift_species.json (so the primary campaign is untouched).
"""
import json
import os

import common

TABLE = os.path.join(common.ENGINE_DIR, "data", "tables", "shifter_shift_clock.json")
COMBAT = os.path.join(common.ENGINE_DIR, "data", "tables", "companion_combat_shift.json")
UNIT_SECONDS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
DIE = {"seconds": 20, "minutes": 20, "hours": 12, "days": 6}
BAND_ORDER = [("CALM(0-2)", 0, 2), ("WARY(3-4)", 3, 4), ("TENSE(5-6)", 5, 6), ("AFRAID(7-8)", 7, 8), ("PANIC(9-10)", 9, 10)]


def _scope_dm_dir():
    import scope
    return os.path.join(scope.scope_dir(scope.active()), "_dm_only")


def load_cfg():
    """Read the active scope's the shifter files; None when the scope has none (inert)."""
    try:
        d = _scope_dm_dir()
        sp = os.path.join(d, "shifter_shift_species.json")
        if not os.path.exists(sp):
            return None
        species = [s["species"] for s in json.load(open(sp, encoding="utf8"))["species"]]
        prog = json.load(open(os.path.join(d, "shifter_progression.json"), encoding="utf8"))
        st = {}
        stp = os.path.join(d, "shifter_shift_state.json")
        if os.path.exists(stp):
            st = json.load(open(stp, encoding="utf8"))
        import scope
        cp = os.path.join(scope.scope_dir(scope.active()), "creatures", "shifter.json")
        rec = json.load(open(cp, encoding="utf8")) if os.path.exists(cp) else {}
        return {
            "who": "shifter", "species": species, "table": json.load(open(TABLE, encoding="utf8")),
            "combat": json.load(open(COMBAT, encoding="utf8")), "progression": prog, "seed_state": st,
            "level": int(rec.get("level") or 5), "wis_mod": int(((rec.get("abilities") or {}).get("wis") or {}).get("mod", 2)),
            "forms": _forms_cfg(),                                    # B3: None unless campaign_cfg shifter_forms.enabled
        }
    except Exception:
        return None


def _forms_cfg():
    try:
        import shifter_forms
        return shifter_forms.load_cfg()
    except Exception:
        return None


def band_name(fear, anchor_near=True):
    f = max(0, fear - 2) if anchor_near else fear          # near Sample Monk the interval counts as one band calmer
    for name, lo, hi in BAND_ORDER:
        if lo <= f <= hi:
            return name
    return BAND_ORDER[-1][0]


def composure_bonus(cfg, st):
    """+1 per level above 5 (cap +5) from the DM's improvement ramp, plus +3 while the anchor (Sample Monk) is near."""
    lvl = max(5, cfg["level"])
    return min(5, lvl - 5) + (3 if st.get("anchor_near", True) else 0)


def control_dc(cfg):
    lvl = cfg["level"]
    return max(0, 25 - 5 * (lvl - 5))


def ensure(game, cfg):
    sc = game.setdefault("shift_clock", {})
    who = cfg["who"]
    if who not in sc:
        seed = cfg.get("seed_state") or {}
        sc[who] = {"fear": int(seed.get("fear", 8)), "next_t": seed.get("next_shift_t") or game["t"] + 780, "form": "true form",
                   "anchor_near": True, "log": []}
    return sc[who]


def _interval(cfg, st, roller):
    band = cfg["table"]["bands"][band_name(st["fear"], st.get("anchor_near", True))]
    unit = roller.draw({k: w for k, w in band["unit"].items() if w > 0}, who=cfg["who"], context="shift clock: unit")[0]
    n = int(roller.draw(band["dice"], who=cfg["who"], context="shift clock: how many dice")[0])
    total = sum(roller.roll(f"1d{DIE[unit]}", who=cfg["who"], context=f"shift clock: {unit} die")["total"] for _ in range(n))
    return unit, n, total, total * UNIT_SECONDS[unit]


def _wild_magic(cfg, form, roller):
    forms = cfg["combat"]["forms"]
    row = next((f for f in forms if f["race"].lower() == form.lower()), None)
    donor = None
    if row is None:
        idx = roller.roll("1d20", who=cfg["who"], context="shift wild magic: donor form (species not on the combat table)")["total"]
        row = forms[idx - 1]
        donor = row["race"]
    eff = row["effects"]
    e = roller.roll(f"1d{len(eff)}", who=cfg["who"], context=f"shift wild magic: {row['race']} effect")["total"]
    tgt = roller.roll("1d6", who=cfg["who"], context="shift wild magic: target")["total"]
    where = "centered on him" if tgt <= 3 else ("the nearest enemy" if tgt <= 5 else "a random creature within 30 ft")
    return {"effect": eff[e - 1], "donor": donor, "target": where, "save_dc": cfg["combat"]["roll"]["save_dc"]}


def on_time(game, t0, t1, roller, in_combat=False, cfg=None):
    cfg = cfg or load_cfg()
    if not cfg:
        return []
    st = ensure(game, cfg)
    facts = []
    guard = 0
    while st["next_t"] <= t1 and guard < 20:
        guard += 1
        due = st["next_t"]
        dc = 10 + st["fear"]
        r = roller.roll("1d20", who=cfg["who"], context=f"composure (DC {dc})")["total"]
        total = r + cfg["wis_mod"] + composure_bonus(cfg, st)
        if total >= dc:
            st["fear"] = max(0, st["fear"] - 1)
            facts.append({"type": "SHIFT_CLOCK", "dm_only": True, "who": cfg["who"], "event": "held", "roll": r, "total": total, "dc": dc, "fear": st["fear"]})
        else:
            form = cfg["species"][roller.roll(f"1d{len(cfg['species'])}", who=cfg["who"], context="involuntary shift: species")["total"] - 1]
            st["fear"] = min(10, st["fear"] + 1)
            st["form"] = form
            f = {"type": "SHIFT_CLOCK", "dm_only": True, "who": cfg["who"], "event": "shifted", "form": form, "roll": r, "total": total, "dc": dc,
                 "fear": st["fear"], "in_combat": bool(in_combat)}
            if in_combat:
                f["wild_magic"] = _wild_magic(cfg, form, roller)
            facts.append(f)
        unit, n, tot, sec = _interval(cfg, st, roller)
        st["next_t"] = due + sec
        st["log"] = (st.get("log") or [])[-20:] + [{"t": due, "event": facts[-1]["event"], "next_in": f"{tot} {unit}"}]
        if cfg.get("forms") and facts[-1]["event"] == "shifted":      # B3: a full random look for the new form (adds `look`; timing, composure and wild magic are untouched)
            import shifter_forms
            shifter_forms.on_shift(game, st, cfg, roller, facts[-1], due, "involuntary", in_combat)
    return facts


def control(game, want, roller, in_combat=False, cfg=None):
    """Voluntary shift: announce a species; the check decides WHICH form, never WHETHER he shifts."""
    cfg = cfg or load_cfg()
    if not cfg:
        return {"ok": False, "error": "no shapechanger in this scope"}
    st = ensure(game, cfg)
    names = {s.lower(): s for s in cfg["species"]}
    if want.lower() not in names:
        return {"ok": False, "error": f"'{want}' is not on the species list", "hint": "shifter_shift_species.json"}
    dc = control_dc(cfg)
    r = roller.roll("1d20", who=cfg["who"], context=f"control check to become {names[want.lower()]} (DC {dc})")["total"]
    total = r + cfg["wis_mod"] + composure_bonus(cfg, st)
    ok = total >= dc
    if ok:
        form = names[want.lower()]
        st["fear"] = max(0, st["fear"] - 1)
    else:
        form = cfg["species"][roller.roll(f"1d{len(cfg['species'])}", who=cfg["who"], context="failed control: random species")["total"] - 1]
        st["fear"] = min(10, st["fear"] + 1)
    st["form"] = form
    fact = {"type": "SHIFT_CONTROL", "dm_only": True, "who": cfg["who"], "wanted": names[want.lower()], "became": form, "passed": ok,
            "roll": r, "total": total, "dc": dc, "fear": st["fear"], "in_combat": bool(in_combat)}
    if in_combat:
        fact["wild_magic"] = _wild_magic(cfg, form, roller)
    if cfg.get("forms"):                                              # B3: full random look (the species he named is kept when the check passes)
        import shifter_forms
        shifter_forms.on_shift(game, st, cfg, roller, fact, game.get("t", 0), "control", in_combat, forced_species=form if ok else None)
    return {"ok": True, "fact": fact}


def fear_event(game, delta, why, cfg=None):
    cfg = cfg or load_cfg()
    if not cfg:
        return None
    st = ensure(game, cfg)
    st["fear"] = max(0, min(10, st["fear"] + int(delta)))
    return {"type": "SHIFT_CLOCK", "dm_only": True, "who": cfg["who"], "event": "fear", "delta": delta, "why": why, "fear": st["fear"]}


def status(game, cfg=None):
    cfg = cfg or load_cfg()
    if not cfg:
        return None
    st = ensure(game, cfg)
    return {"who": cfg["who"], "form": st["form"], "fear": st["fear"], "band": band_name(st["fear"], st.get("anchor_near", True)),
            "next_in_s": max(0, st["next_t"] - game["t"]), "control_dc": control_dc(cfg), "composure_bonus": composure_bonus(cfg, st),
            "anchor_near": st.get("anchor_near", True)}
