#!/usr/bin/env python3.11
"""ship_camp.py (FB-46): THE SHIP AS CAMP (Baldur's-Gate-style) + THREAT MODEL + WATER COMPANIONS, for 'the demo campaign' ONLY (scope demo_harbor).

The ship is the party's permanent camp.  Every crew member has a station (area); camp events (rest, mess, crew moments, pay day, repairs, song night, water parleys)
happen there.  The ship is NOT safe: a THREAT MODEL reads the pack clocks (storm_front, hull, rigging, supplies, the free city_hunt, admirals_reach, crew_morale, ...) plus
crew-pay unrest and crew-motive loyalty and reports, per threat (grounding, storm, boarders, siege, sabotage, mutiny, desertion, starvation) and for MAROONING, a level
calm | uneasy | pressed | perilous | critical.  ADVISORY ONLY: no dice are rolled and no clock or loyalty changes here (the narrator/DM acts on it with the existing commands).
State: <scope dir>/shipcamp.json (DM-ONLY, seeded from packs/demo_harbor/_dm_only/shipcamp_seed.json).
PLAYER-SAFE API: player_view() / player_threat() return whitelisted fields only (labels, descriptions, who stands where, built interfaces, omens), never loyalty,
true motives, DM notes, threat numbers or unmet water companions.  Inert in every other scope.
Links: crewpay.py (read-only: unrest, desertions; camp event 'pay_day' only HINTS the crew-pay command), crewmotive.py (read-only status; event --apply may call apply_event),
pack.json ship / sailing / rungs (rung gates which areas exist), underwater.py (dive planning).
"""
import os, sys, json, time

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
FILE = "shipcamp.json"
SEED = os.path.join(ENGINE_DIR, "packs", SCOPE_ID, "_dm_only", "shipcamp_seed.json")
PLAYER_AREA_FIELDS = ("id", "label", "deck", "player_desc", "water_access")


class CampError(Exception):
    pass


def _scope():
    import scope
    return scope


def gated(sid=None):
    return _scope().campaign_cfg(sid or _scope().active()).enabled("ship_camp")


def path(sid=None):
    return os.path.join(_scope().scope_dir(sid or SCOPE_ID), FILE)


def load(sid=None, create=True):
    p = path(sid)
    try:
        with open(p, encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        if not create:
            return None
        with open(SEED, encoding="utf8") as fh:
            st = json.load(fh)
        _log(st, "init", "ship camp created from the pack seed")
        save(st, sid)
        return st


def save(st, sid=None):
    p = path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def _log(st, kind, text, **kw):
    st.setdefault("log", []).append(dict({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": text}, **kw))


# ---------------------------------------------------------------- names (read-only peeks at the sister systems)
def _names(sid=None):
    names = {"pc": "the hero"}
    try:
        import crewmotive as CM
        ms = CM.load(sid, create=False)
        if ms is None:                                           # no live file yet: the pack seed has the same names
            with open(CM.SEED, encoding="utf8") as fh:
                ms = json.load(fh)
        for m in (ms or {}).get("members", []):
            names[m["id"]] = m["name"]
    except Exception:
        pass
    try:
        import crewpay as CP
        cp = CP.load(sid, create=False)
        for m in (cp or {}).get("members", []):
            names[m["id"]] = m["name"]
    except Exception:
        pass
    return names


def _declined(sid=None):
    try:
        import crewmotive as CM
        ms = CM.load(sid, create=False)
        if ms is None:
            with open(CM.SEED, encoding="utf8") as fh:
                ms = json.load(fh)
        return {m["id"] for m in (ms or {}).get("members", []) if m["class"] == "declined"}
    except Exception:
        return set()


def _gone(sid=None):
    """crew who left (crewpay status != active)."""
    try:
        import crewpay as CP
        cp = CP.load(sid, create=False)
        return {m["id"] for m in (cp or {}).get("members", []) if m.get("status") not in (None, "active")}
    except Exception:
        return set()


# ---------------------------------------------------------------- areas, assignment
def area_ok(st, aid):
    a = st["areas"].get(aid)
    if a is None:
        raise CampError(f"unknown area {aid!r}; known: {', '.join(sorted(st['areas']))}")
    return a


def available(st, aid):
    a = st["areas"][aid]
    return bool(a["built"]) and a["min_rung"] <= st["ship"]["rung"]


def occupants(st, aid):
    return [w for w, v in st["assignments"].items() if v["area"] == aid]


def assign(st, who, area, task=None, force=False, sid=None):
    who = who.lower()
    known = set(_names(sid)) | set(st["assignments"]) | set(st["water_roster"])
    if who not in known:
        raise CampError(f"unknown person {who!r}; known: {', '.join(sorted(known))}")
    if who in _declined(sid):
        raise CampError(f"{who} is not crew (declined); they have no station")
    if area in ("none", "off", "-"):
        old = st["assignments"].pop(who, None)
        _log(st, "assign", f"{who} unassigned" + (f" (was {old['area']})" if old else ""), who=who)
        return {"who": who, "area": None}
    a = area_ok(st, area)
    if not force and not available(st, area):
        raise CampError(f"{a['label']} is not built yet (rung {a['min_rung']}, built={a['built']}); use `camp build {area}` or --force")
    if who in st["water_roster"] and a["water_access"] in ("none", None):
        raise CampError(f"{who} is a water companion and can only be placed where the ship touches the water: {', '.join(k for k, v in st['areas'].items() if v['water_access'] not in ('none', None))}")
    if not force and who not in occupants(st, area) and len(occupants(st, area)) >= a["capacity"]:
        raise CampError(f"{a['label']} is full ({a['capacity']}); free a place or use --force")
    t = task or (st["assignments"].get(who) or {}).get("task") or (a["stations"][0] if a["stations"] else "crew")
    st["assignments"][who] = {"area": area, "task": t}
    _log(st, "assign", f"{who} -> {area} ({t})", who=who, area=area)
    return {"who": who, "area": area, "task": t}


def set_rung(st, rung):
    rung = int(rung)
    if not 1 <= rung <= 4:
        raise CampError("rung must be 1 to 4 (pack ship.progression)")
    st["ship"]["rung"] = rung
    for aid, a in st["areas"].items():
        if a["min_rung"] <= rung and a["min_rung"] > 1:
            a["built"] = True                                  # a refit brings the standard rooms of that rung; special builds still need `camp build`
    for iid, i in st["interfaces"].items():
        if i["min_rung"] <= rung and i["min_rung"] > 1:
            i["built"] = True
    _log(st, "rung", f"ship rung set to {rung}; areas of rung <= {rung} marked built")
    return {"rung": rung}


def build(st, key):
    if key in st["areas"]:
        st["areas"][key]["built"] = True
        if key in st["interfaces"]:
            st["interfaces"][key]["built"] = True
    elif key in st["interfaces"]:
        st["interfaces"][key]["built"] = True
    else:
        raise CampError(f"unknown area or interface {key!r}")
    _log(st, "build", f"{key} built")
    return {"built": key}


def set_flag(st, flag, value=True):
    if flag not in st["flags"]:
        raise CampError(f"unknown flag {flag!r}; known: {', '.join(st['flags'])}")
    st["flags"][flag] = bool(value)
    _log(st, "flag", f"{flag}={bool(value)}")
    return {flag: bool(value)}


# ---------------------------------------------------------------- events
def record_event(st, kind, area=None, who=None, motive=None, note="", apply=False, day=None, sid=None):
    ev = st["events"].get(kind)
    if ev is None:
        raise CampError(f"unknown camp event {kind!r}; known: {', '.join(sorted(st['events']))}")
    if area is None:
        area = next((a for a in ev["areas"] if a in st["areas"] and available(st, a)), None)
    elif area not in st["areas"]:
        raise CampError(f"unknown area {area!r}")
    elif not available(st, area):
        raise CampError(f"{st['areas'][area]['label']} is not available yet")
    warn = []
    if area and area not in ev["areas"]:
        warn.append(f"'{kind}' usually happens at {', '.join(ev['areas'])}")
    mev = ev.get("motive_event") if motive is None else (None if motive == "none" else motive)
    applied = None
    if apply:
        if not who or not mev:
            raise CampError("--apply needs --who <crew id> and a motive event (the event's default or --motive KIND)")
        import crewmotive as CM
        ms = CM.load(sid)
        applied = CM.apply_event(ms, who, mev, note=note or f"camp: {kind}", day=day)
        CM.save(ms, sid)
    rec = {"day": day, "kind": kind, "area": area, "who": who, "motive_event": mev, "applied": bool(applied), "note": note}
    _log(st, "event", f"{kind} at {area}" + (f" with {who}" if who else "") + (f" [{mev} applied]" if applied else ""), event=kind, area=area, who=who, motive_event=mev, applied=bool(applied), day=day)
    st.setdefault("recent_events", []).append(rec)
    st["recent_events"] = st["recent_events"][-20:]
    area_label = st["areas"][area]["label"].lower() if area else "the ship"
    return {"kind": kind, "label": ev["label"], "area": area, "who": who, "time": ev["time"], "morale": ev.get("morale"), "motive_event": mev, "motive_applied": applied, "hints": ev["hints"],
            "warnings": warn, "player_line": ev["player_line"].replace("{area}", area_label)}


# ---------------------------------------------------------------- threat model (advisory; no dice, nothing changed)
def _clock_frac(clocks, cid):
    c = (clocks or {}).get(cid)
    if not c:
        return 0.0
    seg = c.get("segments") or 0
    if isinstance(c.get("filled"), str):
        return 0.0
    return min(1.0, max(0.0, (c.get("filled", 0) or 0) / seg)) if seg else 0.0


def _factor(src, st, clocks, sid):
    kind, _, key = src.partition(":")
    if kind == "clock":
        return _clock_frac(clocks, key)
    if kind == "flag":
        return 1.0 if st["flags"].get(key) else 0.0
    if kind == "crewpay":
        try:
            import crewpay as CP
            cp = CP.load(sid, create=False)
            hired = [m for m in (cp or {}).get("members", []) if m["class"] == "hired"]
            if not hired:
                return 0.0
            if key == "unrest":
                act = [m for m in hired if m["status"] == "active"]
                return sum(1 for m in act if m["grievance"] != "content") / len(act) if act else 1.0
            if key == "desertions":
                return sum(1 for m in hired if m["status"] != "active") / len(hired)
        except Exception:
            return 0.0
    if kind == "motive" and key == "wavering":
        try:
            import crewmotive as CM
            ms = CM.load(sid, create=False)
            crew = [m for m in (ms or {}).get("members", []) if m["class"] in ("inseparable", "hired")]
            if not crew:
                return 0.0
            w = {"wavering": 0.5, "breaking": 1.0}
            return min(1.0, sum(w.get(CM.status_of(m), 0.0) for m in crew) / max(1, len(crew)) * 3)
        except Exception:
            return 0.0
    return 0.0


def level_of(st, score):
    th = st["threats"]["thresholds"]
    return sum(1 for t in th if score >= t)


def threat_report(st, clocks=None, sid=None):
    """-> {'threats': {id: {score, level, level_name, factors:[(src, weight, value)]}}, 'marooning': {...}}  DM view; see player_threat() for the safe one."""
    out = {}
    for tid, t in st["threats"]["kinds"].items():
        fs = [(src, w, _factor(src, st, clocks, sid)) for src, w in t["factors"]]
        total_w = sum(w for _, w, _ in fs) or 1.0
        score = min(1.0, sum(w * v for _, w, v in fs) / max(1.0, 0.5 * total_w))
        lv = level_of(st, score)
        out[tid] = {"label": t["label"], "score": round(score, 3), "level": lv, "level_name": st["threats"]["levels"][lv], "factors": [(s, w, round(v, 3)) for s, w, v in fs],
                    "areas": t["areas"], "consequence": t["consequence"]}
    m = st["threats"]["marooning"]
    ms = min(1.0, 2.0 * sum(w * out[k]["score"] for k, w in m["weights"].items() if k in out))
    ml = level_of(st, ms)
    return {"threats": out, "marooning": {"label": m["label"], "score": round(ms, 3), "level": ml, "level_name": st["threats"]["levels"][ml], "note": m["note"]}}


def player_threat(st, report):
    """Omens only: no numbers, names of threats or causes. At most two, the most severe."""
    items = sorted(((v["level"], tid) for tid, v in report["threats"].items() if v["level"] >= 1), reverse=True)[:2]
    omens = [st["threats"]["kinds"][tid]["signs"][min(lv, 4) - 1] for lv, tid in items]
    mood = st["threats"]["levels"][max([v["level"] for v in report["threats"].values()] + [0])]
    ship_mood = {"calm": "The ship is easy.", "uneasy": "The ship feels a little uneasy.", "pressed": "The ship feels pressed.", "perilous": "The ship is in real danger.", "critical": "The ship is in grave danger."}[mood]
    return {"ship_mood": ship_mood, "omens": omens}


# ---------------------------------------------------------------- views
def _crew_line(st, names, who):
    return {"id": who, "name": names.get(who) or st["water_roster"].get(who, {}).get("name") or who, "task": st["assignments"][who]["task"]}


def player_view(st, sid=None):
    """WHITELIST ONLY."""
    names = _names(sid)
    gone = _gone(sid)
    areas = []
    for aid, a in st["areas"].items():
        if not available(st, aid):
            continue
        row = {"id": aid, **{k: a[k] for k in PLAYER_AREA_FIELDS if k != "id"}}
        row["crew"] = [{"name": c["name"], "task": c["task"]} for c in (_crew_line(st, names, w) for w in occupants(st, aid) if w not in gone and (w not in st["water_roster"] or st["water_roster"][w]["status"] in ("met", "aboard")))]
        areas.append(row)
    guests = [{"name": w["name"], "creature": w["creature"].split(" (")[0], "description": w["player_desc"], "stated_motive": w["stated_motive"]} for w in st["water_roster"].values() if w["status"] in ("met", "aboard")]
    ifaces = [{"label": i["label"], "how": i["how"]} for iid, i in st["interfaces"].items() if i["built"] and i["min_rung"] <= st["ship"]["rung"]]
    return {"ship": st["ship"]["name"], "areas": areas, "water_guests": guests, "water_interfaces": ifaces}


def dm_view(st, clocks=None, sid=None):
    names = _names(sid)
    rows = []
    for aid, a in st["areas"].items():
        rows.append({"id": aid, "label": a["label"], "min_rung": a["min_rung"], "built": a["built"], "available": available(st, aid), "capacity": a["capacity"], "dm_note": a["dm_note"],
                     "exposed_to": a["exposed_to"], "water_access": a["water_access"], "crew": [_crew_line(st, names, w) for w in occupants(st, aid)]})
    loy = None
    try:
        import crewmotive as CM
        ms = CM.load(sid, create=False)
        loy = CM.dm_roster(ms) if ms else None
    except Exception:
        pass
    return {"ship": st["ship"], "areas": rows, "unassigned": sorted(set(names) - set(st["assignments"]) - _declined(sid)), "water_roster": st["water_roster"], "interfaces": st["interfaces"],
            "dive_kit": st["dive_kit"], "flags": st["flags"], "threats": threat_report(st, clocks, sid), "loyalty_roster": loy, "rollout_stage": next((r for r in st["rollout"] if r["stage"] == st["ship"].get("stage")), None),
            "recent_events": st.get("recent_events", [])}


def dive_plan(st, depth_ft, minutes, sid=None):
    """Who can go on this dive and by what method.  Potions go to non-sea-born divers first while the stock lasts (1 hour each); then the shared air barrel (kit); else breath-holding."""
    import underwater as UW
    kit = dict(st["dive_kit"])
    pot, bar = kit.get("potions_water_breathing", 0), kit.get("air_barrels", 0)
    names, gone, plan = _names(sid), _gone(sid), []
    for who, d in st["crew_dive"].items():
        if who in gone:
            continue
        p = dict(d, id=who)
        if not (p.get("water_breathing") or p.get("sea_born")) and pot > 0 and minutes <= 60:
            p["potion"] = True
            pot -= 1
        r = UW.dive_check(p, depth_ft, minutes, {"air_barrel": bar > 0})
        r["name"] = names.get(who, who)
        plan.append(r)
    return {"depth_ft": depth_ft, "minutes": minutes, "band": UW.band_of(depth_ft)["id"], "kit": kit, "plan": plan,
            "potions_used": kit.get("potions_water_breathing", 0) - pot}


# ---------------------------------------------------------------- text
def player_text(view, threat=None):
    L = [f"{view['ship']}"]
    for a in view["areas"]:
        who = ", ".join(f"{c['name']} ({c['task']})" for c in a["crew"]) or "empty"
        L.append(f"- {a['label']} [{a['deck']}]: {who}")
    if view["water_guests"]:
        L.append("Water guests: " + "; ".join(g["name"] for g in view["water_guests"]))
    if view["water_interfaces"]:
        L.append("Ways to the water: " + ", ".join(i["label"] for i in view["water_interfaces"]))
    if threat:
        L.append(threat["ship_mood"] + (" " + " ".join(threat["omens"]) if threat["omens"] else ""))
    return "\n".join(L)
