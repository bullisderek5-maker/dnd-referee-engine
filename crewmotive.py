#!/usr/bin/env python3.11
"""crewmotive.py (FB-41): WHY each person is aboard and WHERE their LOYALTIES lie, for the campaign 'the demo campaign' ONLY (scope demo_harbor).

Classes: pc_companion (a player-run companion: unpaid, AUTOPILOT when the owner is absent) | inseparable (no pay concerns) | hired (see crewpay.py) | declined (not crew).
Data: <scope dir>/crew_motives.json (DM-ONLY, marked dm_only; seeded from packs/demo_harbor/_dm_only/crew_motives_seed.json).
Loyalty 0-10 toward the member's loyalty_target.  Events adjust it by a fixed table (NO dice here; the engine's logged draws live in npc-act / crew-pay).
Mood: a member's 'current band' is advisory (baseline band shifted by 1 per 3 loyalty points gained or lost) using mood.shift_band; it never touches a dice roll.
crewpay.json is read-only here (if present).  PLAYER-SAFE API: player_roster() / player_view() return ONLY id, name, class label and stated motive.
"""
import os, sys, json, time, shutil

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
FILE = "crew_motives.json"
SEED = os.path.join(ENGINE_DIR, "packs", SCOPE_ID, "_dm_only", "crew_motives_seed.json")
CLASS_LABEL = {"pc_companion": "player-character companion (unpaid)", "inseparable": "inseparable friend", "hired": "hired hand", "declined": "declined (not crew)"}
PLAYER_FIELDS = ("id", "name", "class_label", "stated_motive")


class CrewMotiveError(Exception):
    pass


def _scope():
    import scope
    return scope


def gated(sid=None):
    return _scope().campaign_cfg(sid or _scope().active()).enabled("crewmotive")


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
        _log(st, "init", "crew motives created from the pack seed")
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


def member(st, mid):
    for m in st["members"]:
        if m["id"] == mid:
            return m
    raise CrewMotiveError(f"unknown crew id {mid!r}; known: {', '.join(m['id'] for m in st['members'])}")


# ---------------------------------------------------------------- status and mood
def status_of(m):
    if m["class"] == "declined":
        return "not crew"
    if m["class"] == "pc_companion":
        return "devoted" if m["loyalty"] >= 8 else ("steady" if m["loyalty"] >= 6 else "strained")
    L, b = m["loyalty"], m.get("break_at", 0)
    if L <= b:
        return "breaking"
    if L <= b + 2:
        return "wavering"
    return "loyal" if L >= 8 else ("steady" if L >= 6 else "strained")


def mood_now(m):
    import mood
    base = (m.get("mood") or {}).get("baseline", "STEADY")
    if m["class"] == "declined":
        return base
    return mood.shift_band(base, int((m["loyalty"] - m["start"]) / 3))


def crewpay_view(mid, sid=None):
    """read-only peek at crewpay.json; None if absent."""
    try:
        import crewpay
        st = crewpay.load(sid, create=False)
        if not st:
            return None
        for cm in st["members"]:
            if cm["id"] == mid:
                return {"pay_class": cm["class"], "wage_sp_per_day": cm["wage"], "paid_through": cm["paid_through"], "grievance": cm["grievance"], "pay_loyalty": cm["loyalty"], "pay_status": cm["status"]}
    except Exception:
        return None
    return None


# ---------------------------------------------------------------- DM-only views
def dm_view(st, mid, sid=None):
    m = member(st, mid)
    v = {k: m[k] for k in m if k not in ("autopilot",)}
    v["status"] = status_of(m)
    v["mood_band_now"] = mood_now(m)
    v["pay"] = crewpay_view(mid, sid)
    if v["pay"] and v["pay"]["pay_class"] != m["class"] and m["class"] in ("hired", "inseparable"):
        v["pay"]["class_mismatch"] = f"crewpay says {v['pay']['pay_class']!r}, crew-motives says {m['class']!r}"
    v["dm_only"] = True
    return v


def dm_roster(st):
    return [{"id": m["id"], "name": m["name"], "class": m["class"], "loyalty": m["loyalty"], "target": m["loyalty_target"], "status": status_of(m), "mood_band_now": mood_now(m)}
            for m in st["members"]]


# ---------------------------------------------------------------- PLAYER-SAFE API (whitelist only)
def player_view(st, mid):
    m = member(st, mid)
    return {"id": m["id"], "name": m["name"], "class_label": CLASS_LABEL[m["class"]], "stated_motive": m["stated_motive"]}


def player_roster(st):
    return [player_view(st, m["id"]) for m in st["members"]]


# ---------------------------------------------------------------- events
def apply_event(st, mid, kind, delta=None, note="", day=None):
    m = member(st, mid)
    if m["class"] == "declined":
        raise CrewMotiveError(f"{m['name']} is not crew; no loyalty is tracked")
    ev = st["event_kinds"].get(kind)
    if ev is None:
        raise CrewMotiveError(f"unknown event kind {kind!r}; known: {', '.join(sorted(st['event_kinds']))}")
    applies, why = True, ""
    if ev.get("classes") and m["class"] not in ev["classes"]:
        applies, why = False, f"'{kind}' only matters to {'/'.join(ev['classes'])} members"
    if ev.get("only") and mid not in ev["only"]:
        applies, why = False, f"'{kind}' is specific to {', '.join(ev['only'])}"
    if kind == "custom":
        if delta is None:
            raise CrewMotiveError("custom events need --delta N")
        d = int(delta)
    else:
        d = int(delta) if delta is not None else int(ev.get("per", {}).get(mid, ev["delta"]))
    before, sb = m["loyalty"], status_of(m)
    if not applies:
        d = 0
    m["loyalty"] = max(0, min(10, before + d))
    sa = status_of(m)
    m["last_event"] = kind
    r = {"id": mid, "name": m["name"], "kind": kind, "delta": d, "applied": applies, "why_not": why, "from": before, "to": m["loyalty"], "status_from": sb, "status_to": sa,
         "crew_morale_advisory": ev.get("morale"), "crossed_into": sa if sa != sb and sa in ("wavering", "breaking") else None}
    if sa == "breaking" and sb != "breaking":
        r["breaking_point"] = m["breaking_point"]
    _log(st, "event", f"{m['name']}: {kind} {d:+d} ({before}->{m['loyalty']}, {sa}){' - ' + note if note else ''}", id=mid, event=kind, delta=d, day=day)
    return r


# ---------------------------------------------------------------- playable-companion autopilot
def autopilot_brief(st, who="", situation=None):
    m = member(st, who)
    ap = m.get("autopilot")
    if not ap:
        raise CrewMotiveError(f"{m['name']} has no autopilot profile (only player-character companions do)")
    brief = {"id": m["id"], "name": m["name"], "player": m.get("player"), "codm_present": bool(st.get("codm_present")), "active": not st.get("codm_present"),
             "active_when": ap["active_when"], "stated_motive": m["stated_motive"], "loyalty_target": m["loyalty_target"], "voice": ap["voice"], "narrator_rule": ap["narrator_rule"],
             "identity": ap["identity"], "refuses": ap["refuses"], "when_he_defers": ap["when_he_defers"], "tells": m["tells"], "dice": "engine-rolled and logged (dice mode companion=engine); autopilot never touches dice", "dm_only": True}
    for k in ("profile_layer", "combat_rule", "reactive_note"):          # FB-50: the reactive profile layer (twin, family affliction, likes/dislikes) rides on the brief
        if ap.get(k):
            brief[k] = ap[k]
    keys = {"explore": "exploration", "exploration": "exploration", "social": "social", "downtime": "downtime", "combat": "combat_order", "position": "positioning", "resources": "resources"}
    if situation:
        s = situation.lower()
        if s in ("danger", "fear"):
            brief["situation"] = {"danger": ap["danger_reaction"]}
        elif s in keys:
            brief["situation"] = {keys[s]: ap["default_behavior"][keys[s]]}
        else:
            raise CrewMotiveError(f"unknown situation {situation!r}; use danger|combat|social|exploration|downtime|position|resources")
    else:
        brief["default_behavior"] = ap["default_behavior"]; brief["danger_reaction"] = ap["danger_reaction"]
    return brief


def set_codm(st, present):
    st["codm_present"] = bool(present)
    _log(st, "codm", "the owner present: autopilot OFF" if present else "the owner absent: the companion on AUTOPILOT")
