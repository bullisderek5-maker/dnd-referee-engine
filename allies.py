"""allies.py (FB-77): RECURRING ALLIES and CREATURE COMPANIONS memory. Every helper who matters (animal, NPC, spirit, pet, mount, mascot, monstrous young)
is recorded once and can recur.  Consult `allies list` before inventing a new helper; register names via `canon`.
Modes (Baldur's Gate Scratch / owlbear cub rule):  ally (helps now and then) -> tagalong (follows; flavour + occasional helpful acts; no stat role)
 -> companion (engine-controlled ally with a stat block) -> joined (full party member through npc-join).  Status: active/away/dead/joined.
Capacity is data-driven (config): ship creature slots, tagalong ration fraction, boarding party cap (4; tagalongs never count toward it).
PURE ADVISORY: nothing here rolls dice, spends, or touches campaign.json.  `call` only says whether/what to roll.  State: <scope dir>/allies.json.
`dm_notes` is NEVER in the player view.  usage: allies list|show|add|log|bond|call|status|mode|due|pay|capacity|promote|retire"""
import os, json
import scope

KINDS = ("animal", "npc", "spirit", "pet", "mount", "mascot", "monstrous_young")
MODES = ("ally", "tagalong", "companion", "joined")
STATUSES = ("active", "away", "dead", "joined")
REQUESTS = ("scout", "fight", "carry", "guide")
DEFAULT_CFG = {"ship_creature_slots": 6, "tagalong_ration_fraction": 0.25, "companion_ration_fraction": 1.0, "boarding_cap": 4, "call_cooldown_hours": 24, "call_cost": "a handful of food or a favour"}
MOODS = {0: "wary", 1: "curious", 2: "friendly", 3: "trusting", 4: "devoted", 5: "bonded"}


def path():
    sid = scope.active()
    import dice
    base = scope.scope_dir(sid) if sid else dice.data_dir()
    return os.path.join(base, "allies.json")


def load():
    try:
        with open(path(), encoding="utf8") as fh:
            d = json.load(fh)
    except Exception:
        d = {}
    d.setdefault("schema", 1); d.setdefault("allies", {}); d.setdefault("config", {})
    for k, v in DEFAULT_CFG.items():
        d["config"].setdefault(k, v)
    return d


def save(d):
    os.makedirs(os.path.dirname(path()), exist_ok=True)
    tmp = path() + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(d, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path())


def _get(d, aid):
    if aid not in d["allies"]:
        raise KeyError(f"no ally {aid!r}")
    return d["allies"][aid]


def add(aid, name, kind="animal", monster=None, habitat=(), first_met="", bonded_by=None, how="", bond=1, mood=None, mode="ally", willing=None,
        status="active", cooldown_hours=None, dm_notes="", ecology=None, history=None, promises=None):
    d = load()
    if aid in d["allies"]:
        raise ValueError(f"ally {aid!r} already exists (use log/bond/status)")
    if kind not in KINDS: raise ValueError(f"kind must be one of {KINDS}")
    if mode not in MODES: raise ValueError(f"mode must be one of {MODES}")
    bond = max(0, min(5, int(bond)))
    a = {"id": aid, "name": name, "kind": kind, "monster": monster, "habitat": [h.lower() for h in habitat], "ecology": ecology, "first_met": first_met,
         "bonded_by": bonded_by, "how": how, "promises": [p if isinstance(p, dict) else {"id": i + 1, "text": p, "due": "", "made": first_met, "paid": False, "paid_how": None} for i, p in enumerate(promises or [])], "history": list(history or []), "bond": bond, "mood": mood or MOODS[bond],
         "willing": willing or {r: True for r in REQUESTS}, "home_only": True, "cooldown_hours": cooldown_hours, "last_called": None,
         "status": status, "mode": mode, "promotion": {"tagalong": "follows, no stat role", "companion": "engine-controlled ally with the stat block",
                                                       "joined": "full party member via npc-join", "canon_npc": "npc-promote"},
         "dm_notes": dm_notes}
    d["allies"][aid] = a; save(d)
    return a


def log(aid, text, when=""):
    d = load(); a = _get(d, aid)
    a["history"].append({"when": when, "text": text}); save(d); return a


def bond(aid, delta, why="", when=""):
    d = load(); a = _get(d, aid)
    a["bond"] = max(0, min(5, a["bond"] + int(delta))); a["mood"] = MOODS[a["bond"]]
    a["history"].append({"when": when, "text": f"bond {delta:+d} -> {a['bond']} ({a['mood']}): {why}"}); save(d); return a


def set_status(aid, status, why="", when=""):
    if status not in STATUSES: raise ValueError(f"status must be one of {STATUSES}")
    d = load(); a = _get(d, aid); a["status"] = status
    a["history"].append({"when": when, "text": f"status -> {status}: {why}"}); save(d); return a


def set_mode(aid, mode, when="", force=False):
    """Promote/demote ally<->tagalong<->companion<->joined.  Checks capacity; returns (ally, capacity)."""
    if mode not in MODES: raise ValueError(f"mode must be one of {MODES}")
    d = load(); a = _get(d, aid)
    old = a["mode"]; a["mode"] = mode
    d["allies"][aid] = a
    cap = capacity(None, d=d)
    if not force and not cap["ok"]:
        raise ValueError("capacity: " + "; ".join(cap["problems"]))
    if mode == "joined": a["status"] = "joined"
    a["history"].append({"when": when, "text": f"mode {old} -> {mode}"}); save(d)
    return a, cap


def retire(aid, why="", when=""):
    return set_status(aid, "away", why or "retired from the party", when)


def add_promise(aid, text, due="", when=""):
    d = load(); a = _get(d, aid)
    p = {"id": len(a["promises"]) + 1, "text": text, "due": due, "made": when, "paid": False, "paid_how": None}
    a["promises"].append(p); save(d); return p


def pay(aid, pid, how="", when=""):
    d = load(); a = _get(d, aid)
    for p in a["promises"]:
        if p["id"] == int(pid):
            p["paid"] = True; p["paid_how"] = how
            a["history"].append({"when": when, "text": f"paid promise #{pid}: {p['text']} ({how})"}); save(d); return p
    raise KeyError(pid)


def due():
    """Unpaid promises; the narrator pays or the ally sours."""
    out = []
    for a in load()["allies"].values():
        for p in a["promises"]:
            if not p["paid"]:
                out.append({"ally": a["id"], "name": a["name"], "promise": p["text"], "id": p["id"], "due": p.get("due"), "bond": a["bond"], "if_unpaid": "mood sours; bond may fall"})
    return out


def in_habitat(a, place):
    p = (place or "").lower()
    return any(h in p for h in a["habitat"]) if a["habitat"] else True


def call(aid, caller, place, now_hours=None, request="scout", caller_skills=()):
    """Advisory only: can the ally answer, and what should the narrator roll?  No dice, no spend, no write."""
    d = load(); a = _get(d, aid); cfg = d["config"]; why = []
    if a["status"] != "active": why.append(f"status is {a['status']}")
    followed = a["mode"] in ("tagalong", "companion", "joined")
    if not followed and a.get("home_only") and not in_habitat(a, place): why.append("outside its home range")
    cd = a["cooldown_hours"] if a["cooldown_hours"] is not None else cfg["call_cooldown_hours"]
    if now_hours is not None and a.get("last_called") is not None and not followed and now_hours - a["last_called"] < cd:
        why.append(f"cooldown: {round(cd - (now_hours - a['last_called']), 1)}h left")
    if not a["willing"].get(request, False): why.append(f"unwilling to {request}")
    if a["bond"] == 0: why.append("bond 0: it will not come")
    owed = [p for p in a["promises"] if not p["paid"]]
    dc = 15 - 2 * a["bond"] + (2 * len(owed)) + (0 if a["mood"] not in ("wary",) else 2)
    skill = "Animal Handling" if a["kind"] in ("animal", "pet", "mount", "monstrous_young") else "Persuasion" if a["kind"] == "npc" else "Arcana"
    bonus = any(s.lower() in ("speak with animals", "animal handling") for s in caller_skills)
    return {"ally": aid, "caller": caller, "can_answer": not why, "denied_because": why, "request": request, "roll": {"skill": skill, "dc": max(5, dc), "note": "narrator rolls; Speak with Animals gives advantage" if bonus else "narrator rolls"},
            "unpaid_promises": [p["text"] for p in owed], "cost": cfg["call_cost"], "mode": a["mode"], "rolled": False, "spent": False}


def mark_called(aid, now_hours):
    d = load(); _get(d, aid)["last_called"] = now_hours; save(d)


def capacity(headcount, d=None):
    """Ship/rations check.  Tagalongs eat a fraction and never count toward the boarding cap; companions and joined count at 1.0."""
    d = d or load(); cfg = d["config"]
    live = [a for a in d["allies"].values() if a["status"] in ("active", "joined") and a["mode"] != "ally"]
    tag = [a for a in live if a["mode"] == "tagalong"]; comp = [a for a in live if a["mode"] in ("companion", "joined")]
    ration = len(tag) * cfg["tagalong_ration_fraction"] + len(comp) * cfg["companion_ration_fraction"]
    prob = []
    if len(live) > cfg["ship_creature_slots"]: prob.append(f"{len(live)} followers exceed ship slots {cfg['ship_creature_slots']}")
    if len(comp) > cfg["boarding_cap"]: prob.append(f"{len(comp)} fighting followers exceed the boarding cap {cfg['boarding_cap']}")
    return {"ok": not prob, "problems": prob, "tagalongs": [a["id"] for a in tag], "fighters": [a["id"] for a in comp], "slots_used": len(live),
            "slots": cfg["ship_creature_slots"], "boarding_cap": cfg["boarding_cap"], "boarding_used_by_allies": len(comp),
            "extra_headcount_for_rations": round(ration, 2), "headcount": headcount}


def recurrence(place, limit=3):
    """Read-only advisory for wander/director: active allies whose home range matches `place` and who are not already with the party."""
    if not place: return []
    return [{"id": a["id"], "name": a["name"], "bond": a["bond"], "mood": a["mood"], "monster": a.get("monster")}
            for a in load()["allies"].values() if a["status"] == "active" and a["mode"] == "ally" and a["habitat"] and in_habitat(a, place)][:limit]


def player_view(a):
    keep = ("id", "name", "kind", "mode", "status", "bond", "mood", "first_met", "bonded_by", "willing")
    v = {k: a[k] for k in keep}
    v["owed"] = [p["text"] for p in a["promises"] if not p["paid"]]
    v["history"] = [h["text"] for h in a["history"]]
    return v


def _flags(rest):
    pos, fl, i = [], {}, 0
    while i < len(rest):
        if rest[i].startswith("--"):
            k = rest[i][2:].replace("-", "_")
            if i + 1 < len(rest) and not rest[i + 1].startswith("--"): fl.setdefault(k, []).append(rest[i + 1]); i += 2
            else: fl.setdefault(k, []).append("1"); i += 1
        else: pos.append(rest[i]); i += 1
    return pos, {k: v[-1] if k not in ("habitat", "promise") else v for k, v in fl.items()}


def run(rest, dm=False, label="", hours=None, headcount=None):
    """CLI dispatcher.  Returns {'ok','summary','data'}; player view (dm=False) never carries dm_notes."""
    rest = list(rest); verb = rest.pop(0) if rest else "list"
    pos, f = _flags(rest)
    try:
        if verb == "list":
            al = list(load()["allies"].values()); data = al if dm else [player_view(a) for a in al]
            return {"ok": True, "summary": f"{len(al)} allies", "data": data}
        if verb == "show":
            a = _get(load(), pos[0]); return {"ok": True, "summary": f"{a['name']} ({a['mode']}, bond {a['bond']}, {a['mood']})", "data": a if dm else player_view(a)}
        if verb == "add":
            a = add(pos[0], f.get("name", pos[0]), f.get("kind", "animal"), f.get("monster"), f.get("habitat", []), f.get("first_met", label), f.get("bonded_by"), f.get("how", ""),
                    int(f.get("bond", 1)), f.get("mood"), f.get("mode", "ally"), None, f.get("status", "active"), None, f.get("dm_notes", ""), f.get("ecology"))
            for p in f.get("promise", []): add_promise(a["id"], p, when=label)
            return {"ok": True, "summary": f"ally {a['id']} recorded", "data": load()["allies"][a["id"]] if dm else player_view(load()["allies"][a["id"]])}
        if verb == "log":
            log(pos[0], " ".join(pos[1:]), label); return {"ok": True, "summary": "logged", "data": None}
        if verb == "bond":
            a = bond(pos[0], int(pos[1]), " ".join(pos[2:]), label); return {"ok": True, "summary": f"bond {a['bond']} ({a['mood']})", "data": None}
        if verb == "call":
            r = call(pos[0], f.get("caller", "?"), f.get("place", ""), hours, f.get("request", "scout"), (f.get("skills") or "").split(","))
            return {"ok": True, "summary": "can answer" if r["can_answer"] else "cannot answer: " + "; ".join(r["denied_because"]), "data": r}
        if verb == "status":
            a = set_status(pos[0], pos[1], " ".join(pos[2:]), label); return {"ok": True, "summary": f"{a['id']} {a['status']}", "data": None}
        if verb == "mode":
            a, cap = set_mode(pos[0], pos[1], label, force="force" in f); return {"ok": True, "summary": f"{a['id']} is now {a['mode']}", "data": cap}
        if verb == "promote":
            tgt = pos[1]
            if tgt in ("tagalong", "companion"):
                a, cap = set_mode(pos[0], tgt, label); return {"ok": True, "summary": f"{a['id']} promoted to {tgt}", "data": cap}
            a = _get(load(), pos[0])
            if tgt == "joined":
                return {"ok": True, "summary": "joined = full party member: run `npc-join <combatant id>` (spawn it with its stat block first), then `allies mode %s joined`" % a["id"], "data": {"monster": a["monster"]}}
            if tgt == "canon_npc":
                return {"ok": True, "summary": "canon NPC: run `npc-from-combatant` then `npc-promote <id> --class ... --level ...`; keep the canon id %s" % a["id"], "data": {"monster": a["monster"]}}
            raise ValueError("promote <id> tagalong|companion|joined|canon_npc")
        if verb == "retire":
            a = retire(pos[0], " ".join(pos[1:]), label); return {"ok": True, "summary": f"{a['id']} retired (away)", "data": None}
        if verb == "promise":
            p = add_promise(pos[0], " ".join(pos[1:]), when=label); return {"ok": True, "summary": f"promise #{p['id']} recorded", "data": p}
        if verb == "pay":
            p = pay(pos[0], pos[1], " ".join(pos[2:]), label); return {"ok": True, "summary": "paid", "data": p}
        if verb == "due":
            r = due(); return {"ok": True, "summary": f"{len(r)} unpaid promises", "data": r}
        if verb == "capacity":
            r = capacity(headcount); return {"ok": True, "summary": "ok" if r["ok"] else "over capacity: " + "; ".join(r["problems"]), "data": r}
        raise ValueError("usage: allies list|show|add|log|bond|call|status|mode|promote|retire|promise|pay|due|capacity")
    except (KeyError, ValueError, IndexError) as e:
        return {"ok": False, "summary": f"allies: {e}", "data": None}
