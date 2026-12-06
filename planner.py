#!/usr/bin/env python3.11
"""planner.py: FB-18.3 LOOKAHEAD PLANNER.  `plan-ahead` runs at time thresholds (every 10 game minutes, or when the current section ends within 20 minutes) and pre-stages
the NEXT phase from packs/<id>/timeline.json into a sealed DM-ONLY buffer (game.next_phase): the next section, the tables it will need PRE-ROLLED (logged dice), the wave's units +
tactics profiles (NPC hydration list), and the checks to expect.  It never narrates.  No next phase / missing fields -> NEEDS_CONTENT listing what to ask the DM for.
Opt-in per game (`plan-ahead --anchor` turns it on and sets T+0 = now); once on, game.charge / advance_time call auto()."""
import os, re
import dice, pack as PK

EVERY_S = 600          # re-plan every 10 game minutes
LOOK_MIN = 20          # ... and when a section boundary is within 20 minutes
NEED_FIELDS = ("name", "goal", "checks", "ends_when")


def timeline(name):
    p = os.path.join(PK.pack_dir(name), "timeline.json")
    return dice.read_json(p) if os.path.exists(p) else None


def _mins(tok):
    """'T+1h30m' -> 90, 'T+30m' -> 30, 'T+0' -> 0, anything else -> None."""
    m = re.fullmatch(r"\s*T\+\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m?)?\s*", tok or "")
    if not m or (m.group(1) is None and m.group(2) is None):
        return None
    return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)


def span_of(sec):
    """-> (start_min|None, end_min|None) from 'T+0 to T+30m'; None where the text is event-driven ('about 10 rounds')."""
    sp = sec.get("span") or ""
    parts = re.split(r"\s+to\s+", sp)
    st = _mins(parts[0]) if re.match(r"\s*T\+\s*\d", parts[0]) else None
    en = _mins(parts[1]) if len(parts) > 1 and re.match(r"\s*T\+\s*\d", parts[1]) else None
    return st, en


def _state(g):
    return g.setdefault("plan", {"on": False, "anchor_t": g["t"], "section": None, "last_t": None, "staged_for": None})


def _stage(roller, tl, pk, nxt):
    text = " ".join(str(nxt.get(k, "")) for k in ("goal", "checks", "name"))
    pre, missing = {}, []
    for tid in sorted(set(re.findall(r"\bT(\d)\b", text))):
        key = next((k for k in tl.get("tables", {}) if k.startswith(f"T{tid}_")), None)
        if not key:
            missing.append(f"table T{tid} named in section {nxt['id']} is not in timeline.tables"); continue
        tb = tl["tables"][key]
        die = tb.get("die", "d8")
        r = roller.roll(die, who="planner", context=f"plan-ahead pre-roll {key} for section {nxt['id']}")
        pre[key] = {"die": die, "roll": r["total"], "row": tb["rows"].get(str(r["total"]))}
    waves = sorted(set(re.findall(r"wave[_ ](\d)", text.lower())))
    enc = {}
    for w in waves:
        e = (pk.get("encounters") or {}).get(f"wave_{w}")
        if e:
            enc[f"wave_{w}"] = {"name": e.get("name"), "units": [{"monster": u["monster"], "profile": u.get("profile")} for u in e.get("units", [])], "area": e.get("area"), "trigger": e.get("trigger")}
        else:
            missing.append(f"pack.encounters.wave_{w} (named in section {nxt['id']}) is not authored")
    expect = [x.strip() for x in re.split(r";", str(nxt.get("checks", ""))) if x.strip()]
    return {"section": nxt["id"], "name": nxt["name"], "span": nxt.get("span"), "goal": nxt["goal"], "ends_when": nxt["ends_when"], "time_costs": nxt.get("time_costs"), "tables_preroll": pre,
            "encounters": enc, "hydrate": sorted({u["monster"] for e in enc.values() for u in e["units"]}), "tactics_profiles": sorted({u["profile"] for e in enc.values() for u in e["units"] if u.get("profile")}),
            "expect_checks": expect}, missing


def plan(roller, st, g, force=False, enter=None, anchor=False):
    """-> one PLAN_AHEAD fact (dm_only).  status: not_due | staged | NEEDS_CONTENT | OFF."""
    pst = _state(g)
    name = ((st.get("campaign") or {}).get("pack") or {}).get("id")
    tl = timeline(name) if name else None

    def fact(status, **kw):
        out = {"type": "PLAN_AHEAD", "dm_only": True, "status": status, "pack": name, **kw}
        try:                                                    # Curious Director #8: the beat kind due next, staged with the phase (only when curious_director=steer; read-only)
            import curious_director as _CUR
            cv = _CUR.preview(g)
            if cv:
                out["curious"] = cv
        except Exception:
            pass
        return out
    if anchor:
        pst.update(on=True, anchor_t=g["t"], last_t=None, staged_for=None, section=None)
    if not pst["on"] and not force:
        return fact("OFF", note="`plan-ahead --anchor` turns the lookahead on (T+0 = now)")
    if not tl:
        return fact("NEEDS_CONTENT", missing=[f"packs/{name}/timeline.json (no timeline authored for this pack)"], ask="ask the DM what happens next")
    secs = tl["sections"]
    ids = [s["id"] for s in secs]
    if enter:
        if enter not in ids:
            return fact("NEEDS_CONTENT", missing=[f"section {enter!r} is not in the timeline ({','.join(ids)})"])
        pst["section"] = enter; pst["staged_for"] = None
    el = (g["t"] - pst["anchor_t"]) / 60.0
    i = ids.index(pst["section"]) if pst["section"] in ids else 0
    while i + 1 < len(secs) and (span_of(secs[i + 1])[0] is not None and el >= span_of(secs[i + 1])[0]):
        i += 1                                                            # time-driven sections advance themselves; event-driven ones via --enter
    pst["section"] = ids[i]
    cur = secs[i]
    en = span_of(cur)[1]
    near = en is not None and en - el <= LOOK_MIN
    due = force or bool(enter) or pst["last_t"] is None or g["t"] - pst["last_t"] >= EVERY_S or (near and pst["staged_for"] != (i + 1, "near"))
    if not due:
        return fact("not_due", current=cur["id"], elapsed_min=round(el, 1), next_check_in_s=int(EVERY_S - (g["t"] - pst["last_t"])))
    pst["last_t"] = g["t"]
    if i + 1 >= len(secs):
        g["next_phase"] = None
        return fact("NEEDS_CONTENT", current=cur["id"], missing=[f"no section after {cur['id']} in timeline.json"], ask="ask the DM where the story goes next")
    nxt = secs[i + 1]
    gaps = [f"section {nxt['id']}.{k}" for k in NEED_FIELDS if not nxt.get(k)]
    buf, miss = _stage(roller, tl, PK.load(name), nxt) if not gaps else ({}, [])
    miss = gaps + miss
    if near:
        pst["staged_for"] = (i + 1, "near")
    if miss:
        g["next_phase"] = {"sealed": True, "dm_only": True, **buf, "needs_content": miss} if buf else None
        return fact("NEEDS_CONTENT", current=cur["id"], next=nxt["id"], missing=miss, ask="narrator: ask the DM for this before the section opens", elapsed_min=round(el, 1))
    g["next_phase"] = {"sealed": True, "dm_only": True, "staged_t": g["t"], **buf}
    return fact("staged", current=cur["id"], next=nxt["id"], elapsed_min=round(el, 1), boundary_near=near, next_phase=g["next_phase"])


def auto(roller, st, g):
    """Called after time passes (game.charge / advance_time).  Opt-in, cheap, never raises."""
    try:
        if (g.get("plan") or {}).get("on"):
            f = plan(roller, st, g)
            return [] if f["status"] in ("not_due", "OFF") else [f]
    except Exception as e:
        return [{"type": "PLAN_AHEAD", "dm_only": True, "status": "error", "error": str(e)}]
    return []
