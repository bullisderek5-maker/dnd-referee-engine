"""wildcast.py: the WILD CASTER's casting gate (the DM 2026-11-20, FB-165; GENERAL, all campaigns; the shifter in the Gatekeep).

Workflow (the DM's design):
  1. INTENT. The caster means to conjure something ("a distraction so my mates can move"). The intent is read on three axes
     (purpose / flavor / shape) from free text plus any explicit tags the narrator adds.
  2. MASTERED shortcut. A spell he has MASTERED (spellprep: retained by use, from level 6) that matches the intent well
     (score >= threshold) is cast directly: no contest. That is the small slice of the pie he truly owns.
  3. TUG-OF-WAR. Otherwise two plain d20s: the caster vs his ANTI-MASTERY. No modifiers. Higher wins; a tie rerolls both.
  4. WIN  -> every castable spell he has today is graded 0..1 against the intent and sorted on ONE number line (1..N, no tiers,
            no buckets). He casts #1: the closest representation, not necessarily an exact match (ask for A, get A-minus or B).
            Exact ties at the top are broken by a die.
     LOSE -> fully random: a die picks any castable spell. No control.
  5. The cast then resolves NORMALLY (`cast`): targets save / attacks roll; he still points it. A spell whose shape does not fit
     (touch at range) fires anyway and fizzles; a self-centred area spell catches whoever stands around him.
Castable = his cantrips + prepared spells that a remaining slot can power (upcasting allowed). Out of slots = cantrips only,
so he is never prevented from casting. Mastery credit: only a WON or MASTERED cast counts toward mastery (see cli._spellprep_count_cast).
DM-only (FB-101): the dice, the grades and the list are never shown to the table. Data: data/tables/wildcast_intent_tags.json.
"""
import json
import os
import re

import common

TAGS = os.path.join(common.ENGINE_DIR, "data", "tables", "wildcast_intent_tags.json")
AXES = ("purpose", "flavor", "shape")
DEFAULT_THRESHOLD = 0.6


def table(path=None):
    return json.load(open(path or TAGS, encoding="utf8"))


def _rel(tbl):
    out = {}
    for ax in AXES:
        m = {}
        for a, b, v in tbl.get("related", {}).get(ax, []):
            m[(a, b)] = m[(b, a)] = float(v)
        out[ax] = m
    return out


def read_intent(text, tbl=None, purpose=None, flavor=None, shape=None):
    """Free text -> {axis: [tags]} with the words that triggered each tag (shown in the trace). Explicit tags are added on top."""
    tbl = tbl or table()
    low = " " + " ".join(str(text or "").lower().replace("'", "").split()) + " "
    found = {ax: [] for ax in AXES}
    why = []
    for ax in AXES:
        for tag, words in tbl["keywords"][ax].items():
            for w in words:
                if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", low):
                    if tag not in found[ax]:
                        found[ax].append(tag)
                    why.append({"axis": ax, "tag": tag, "heard": w})
                    break
    for phrase, adds in (tbl.get("implies") or {}).items():
        if phrase.startswith("_") or not re.search(r"(?<![a-z])" + re.escape(phrase) + r"(?![a-z])", low):
            continue
        for ax, tags in adds.items():
            for t in tags:
                if t not in found[ax]:
                    found[ax].append(t)
                    why.append({"axis": ax, "tag": t, "heard": f"{phrase} (implied)"})
    for ax, extra in (("purpose", purpose), ("flavor", flavor), ("shape", shape)):
        for t in (extra or []):
            t = t.strip().lower()
            if t and t not in found[ax]:
                found[ax].append(t)
                why.append({"axis": ax, "tag": t, "heard": "(narrator tag)"})
    return {"tags": found, "why": why}


def _axis_score(want, have, rel):
    if not want:
        return None
    tot = 0.0
    for w in want:
        best = 0.0
        for h in have:
            best = max(best, 1.0 if w == h else rel.get((w, h), 0.0))
        tot += best
    return tot / len(want)


def grade(intent_tags, spell_name, tbl=None, rel=None):
    tbl = tbl or table()
    rel = rel or _rel(tbl)
    tags = tbl["spells"].get(spell_name)
    if not tags:
        return {"spell": spell_name, "score": 0.0, "axes": {}, "untagged": True}
    W = tbl.get("weights", {"purpose": 3, "flavor": 2, "shape": 1})
    num = den = 0.0
    axes = {}
    for ax in AXES:
        s = _axis_score(intent_tags.get(ax) or [], tags.get(ax) or [], rel[ax])
        if s is None:
            continue
        axes[ax] = round(s, 3)
        num += W[ax] * s
        den += W[ax]
    # beta fix 3: COVERAGE. A spell close on several axes beats one that is perfect on a single axis and blank elsewhere.
    floor = float(tbl.get("coverage_floor", 1.0))
    cover = (sum(1 for v in axes.values() if v > 0) / len(axes)) if axes else 0
    base = num / den if den else 0.0
    return {"spell": spell_name, "score": round(base * (floor + (1 - floor) * cover), 3), "axes": axes, "tags": tags, "coverage": round(cover, 2)}


def entry_level_name(entry):
    """Kit entries: '2|Levitate|PHB' (prepared, level first) or 'Sword Burst|SCAG' (cantrip)."""
    p = str(entry).split("|")
    if len(p) >= 2 and p[0].isdigit():
        return int(p[0]), p[1]
    return 0, p[0]


def castable(kit, slots, tbl=None):
    """His cantrips + prepared spells a remaining slot can power (upcast allowed). No slots left -> cantrips only.
    Beta fix 4: a spell with a COSTLY material component (table `components`) is out unless the kit lists it in `components_held`."""
    have = {int(k): int(v) for k, v in (slots or {}).items() if str(k).isdigit()}
    top_free = max([lv for lv, n in have.items() if n > 0], default=0)
    out = []
    for e in kit.get("cantrips", []):
        out.append({"entry": e, "level": 0, "name": entry_level_name(e)[1]})
    for e in kit.get("prepared", []):
        lv, nm = entry_level_name(e)
        if lv <= top_free:
            out.append({"entry": e, "level": lv, "name": nm, "slot": min(l for l, n in have.items() if n > 0 and l >= lv)})
    comps = {k: v for k, v in ((tbl or {}).get("components") or {}).items() if not k.startswith("_")}
    held = {str(x).lower() for x in (kit.get("components_held") or [])}
    seen, uniq, blocked = set(), [], []
    for s in out:
        c = comps.get(s["name"])
        if c and s["name"].lower() not in held and str(c.get("item", "")).lower() not in held:
            blocked.append({"spell": s["name"], "needs": f"{c['item']} ({c['gp']} gp{', consumed' if c.get('consumed') else ''})"})
            continue
        if s["name"] not in seen:
            seen.add(s["name"]); uniq.append(s)
    if not uniq:                                                                   # never prevented: fall back to cantrips
        uniq = [s for s in out if s["level"] == 0]
    return uniq, {"slots": have, "highest_free_slot": top_free, "cantrips_only": top_free == 0, "missing_components": blocked}


def _d(roller, sides, who, ctx):
    return roller.roll(f"1d{sides}", who=who, context=ctx)["total"]


def fit_notes(intent_tags, spell_tags):
    """Shape mismatch notes: the cast still fires (the DM: 'it would just cast anyways')."""
    want, have = set(intent_tags.get("shape") or []), set((spell_tags or {}).get("shape") or [])
    notes = []
    if "ranged" in want and ("touch" in have or "melee" in have) and "ranged" not in have:
        notes.append("OUT OF REACH: a touch/melee spell aimed at range fires and fizzles unless the target is adjacent")
    if "self" in have and "area" in have:
        notes.append("CENTRED ON THE CASTER: everyone around him, friend or foe, is inside it")
    if "loud" in have:
        notes.append("LOUD: it is heard well beyond the scene")
    return notes


def attempt(intent_text, kit, slots, roller, who="shifter", purpose=None, flavor=None, shape=None, mastered=None,
            threshold=DEFAULT_THRESHOLD, tbl=None, d20=None):
    """One wild cast. Returns the full DM-only trace: intent read, castable list, the number line, the gate dice, the outcome."""
    tbl = tbl or table()
    rel = _rel(tbl)
    it = read_intent(intent_text, tbl, purpose, flavor, shape)
    spells, slot_info = castable(kit, slots, tbl)
    trace = {"type": "WILDCAST", "dm_only": True, "who": who, "intent_text": intent_text, "intent": it["tags"], "intent_read": it["why"],
             "slot_info": slot_info, "castable_count": len(spells)}
    if not spells:
        return {**trace, "ok": False, "error": "nothing castable (no cantrips, no slots)"}
    if not any(it["tags"].values()):
        trace["warning"] = "intent read as nothing: every spell grades 0, so the number line is a pure die order. Add --purpose/--flavor/--shape."
    graded = []
    for s in spells:
        g = grade(it["tags"], s["name"], tbl, rel)
        graded.append({**s, "score": g["score"], "axes": g.get("axes", {}), "coverage": g.get("coverage"), "untagged": g.get("untagged", False)})
    # one number line: score high -> low; exact ties ordered by dice (logged)
    graded.sort(key=lambda x: -x["score"])
    line, i = [], 0
    while i < len(graded):
        grp = [g for g in graded[i:] if g["score"] == graded[i]["score"]]
        order = list(grp)
        if len(order) > 1:
            shuffled = []
            while order:
                k = _d(roller, len(order), who, f"wildcast: tie order at score {grp[0]['score']}") if len(order) > 1 else 1
                shuffled.append(order.pop(k - 1))
            order = shuffled
        line += order
        i += len(grp)
    for n, g in enumerate(line, 1):
        g["rank"] = n
    trace["number_line"] = [{"rank": g["rank"], "spell": g["name"], "level": g["level"], "score": g["score"], "axes": g["axes"], "coverage": g.get("coverage")} for g in line]
    # 2. mastered shortcut
    mset = {entry_level_name(m)[1] for m in (mastered or [])}
    mhits = [g for g in line if g["name"] in mset and g["score"] >= threshold]
    if mhits:
        pick = mhits[0]
        trace.update({"gate": {"skipped": True, "reason": f"MASTERED spell matches the intent (score {pick['score']} >= {threshold})"},
                      "outcome": "MASTERED", "control": "full"})
    else:
        # 3. tug-of-war
        rolls = []
        forced = list(d20 or [])
        while True:
            a = forced.pop(0) if forced else _d(roller, 20, who, "wildcast: tug-of-war, caster")
            b = forced.pop(0) if forced else _d(roller, 20, who, "wildcast: tug-of-war, anti-mastery")
            rolls.append({"caster": a, "anti_mastery": b})
            if a != b:
                break
        won = rolls[-1]["caster"] > rolls[-1]["anti_mastery"]
        trace["gate"] = {"skipped": False, "rolls": rolls, "rerolls_for_ties": len(rolls) - 1, "winner": "caster" if won else "anti-mastery"}
        if won:
            pick = line[0]
            trace.update({"outcome": "WON", "control": "partial: the closest thing he has (number line #1)"})
        else:
            k = _d(roller, len(line), who, f"wildcast: wild pick 1d{len(line)} (no control)")
            pick = line[k - 1]
            trace.update({"outcome": "LOST", "control": "none: random", "wild_die": k})
    trace["cast"] = {"spell": pick["name"], "entry": pick["entry"], "level": pick["level"], "slot": pick.get("slot"), "rank_on_line": pick["rank"],
                     "score": pick["score"], "fit_notes": fit_notes(it["tags"], tbl["spells"].get(pick["name"]))}
    trace["mastery_credit"] = trace["outcome"] in ("WON", "MASTERED")
    trace["ok"] = True
    trace["next"] = (f"resolve normally: cast {who} \"{pick['name']}\" --targets <ids>" + (f" --slot {pick['slot']}" if pick.get("slot") else "")
                     + ". Narrate only what the table sees (FB-101).")
    return trace


def remember(game, trace):
    """Store the outcome so `cast` counts mastery only for won/mastered casts."""
    if trace.get("ok"):
        game["wildcast_last"] = {"spell": trace["cast"]["spell"], "credit": bool(trace["mastery_credit"]), "outcome": trace["outcome"]}
        log = game.setdefault("wildcast_log", [])
        log.append({"t": int(game.get("t", 0)), "intent": trace["intent_text"], "outcome": trace["outcome"], "spell": trace["cast"]["spell"],
                    "rank": trace["cast"]["rank_on_line"], "gate": trace.get("gate")})
        del log[:-50]


def credit_for_cast(game, spell):
    """Called by cli._spellprep_count_cast. True = count toward mastery. A cast right after a LOST wild cast of that spell does not count."""
    last = game.get("wildcast_last")
    if not last or str(last.get("spell", "")).lower() != str(spell).lower():
        return True
    game.pop("wildcast_last", None)
    return bool(last.get("credit"))


def caster_slots(st, who, creature_path=None):
    """Slots from the live encounter combatant if he is in one, else his creature record."""
    try:
        cb = ((st or {}).get("encounter") or {}).get("combatants") or {}
        for c in cb.values():
            if str(c.get("id", "")).lower().startswith(who) and not c.get("fled") and c.get("slots") is not None:
                return c["slots"], "encounter"
    except Exception:
        pass
    try:
        if creature_path and os.path.exists(creature_path):
            return json.load(open(creature_path, encoding="utf8")).get("slots") or {}, "creature record"
    except Exception:
        pass
    return {}, "none"


def parse_slots(s):
    out = {}
    for part in str(s or "").split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = int(v)
    return out
