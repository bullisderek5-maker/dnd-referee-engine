#!/usr/bin/env python3.11
"""pov.py (FB-57): POINT OF VIEW, SCENE-PER-CHARACTER, SPLIT PARTIES and KNOWLEDGE for 'the demo campaign' (scope demo_harbor ONLY).

The game is NOT 100% from the hero's point of view.  the DM can pivot into any member at will (`pov <id>`), including outside combat and during a split party.
Model (all in <scope dir>/party.json, shared with party.py):
  * each member has a SCENE (where they are, who is with them, what they can perceive); `main` = the boarding party together, `camp` = the ship, `s1`, `s2`.. = split groups;
  * the active POV character decides whose senses the narration uses: what THAT character sees and knows. DM-only information stays hidden;
  * KNOWLEDGE is per character + a SHARED pool for what the party has talked about; narration for a POV may use only that character's scene + personal + shared knowledge;
  * checks/rolls default to the POV character's sheet (give the actor as `pov`);
  * ONE global game clock; scenes run in parallel at the same time (the engine never keeps a clock per scene);
  * characters NOT in the POV scene are never dormant: their offscreen life runs (offscreen.py on_time, FB-42/FB-50) and is revealed when the POV meets them or switches to them.
PLAYER-SAFE: everything the POV brief carries was recorded by the narrator as known/perceived; nothing here reads a pack secret.
"""
import os, sys, time

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
import party as PT

NARRATION_RULES = ["Narrate ONLY what the POV character perceives and knows (scene notes + personal knowledge + shared pool). Never narrate another group's scene as seen by this character.",
                   "80-110 words per beat; PASS/FAIL only in chat; no option menus; capitalize proper names (000l).",
                   "DM-only information (pack secrets, hidden motives, enemy numbers) stays hidden unless this character could have learned it.",
                   "Checks and rolls use this character's sheet (actor token `pov`); the clock is the one global clock."]


def _scene_label(st, sid):
    sc = st["scenes"].get(sid) or {}
    return sc.get("label") or sid


def scene_of(st, cid):
    return PT.member(st, cid).get("scene") or "main"


def members_in(st, sid):
    return [i for i in st["order"] if i in st["members"] and st["members"][i].get("scene") == sid]


def present_ids(st):
    """Members in the POV scene (they perceive what the POV character perceives)."""
    return members_in(st, scene_of(st, st["pov"]["active"]))


def apart_sys_ids(st):
    """sys ids (a companion, companion, ...) of members NOT in the POV scene: their offscreen life must run."""
    here = set(present_ids(st))
    return [m["sys_id"] for i, m in st["members"].items() if i not in here]


def _hide_empty(st):
    for sid in list(st["scenes"]):
        if sid in ("main", "camp"):
            continue
        if not members_in(st, sid):
            st["scenes"].pop(sid)


def _name(st, i):
    return st["members"][i]["name"]


# ---------------------------------------------------------------- knowledge
def know_add(st, who, text, by="narrator", tags=None):
    who = "shared" if str(who).lower() in ("shared", "party", "all") else PT.member(st, who)["id"]
    k = st["knowledge"]
    k["seq"] = k.get("seq", 0) + 1
    e = {"n": k["seq"], "text": str(text).strip(), "at": time.strftime("%Y-%m-%d %H:%M:%S"), "by": by, "tags": tags or []}
    if not e["text"]:
        raise PT.PartyError("knowledge text is empty")
    (k["shared"] if who == "shared" else k["per"].setdefault(who, [])).append(e)
    PT._log(st, "know", f"{who}: {e['text'][:80]}")
    return {"to": who, "entry": e}


def know_share(st, cid, n):
    cid = PT.member(st, cid)["id"]
    lst = st["knowledge"]["per"].get(cid, [])
    e = next((x for x in lst if x["n"] == int(n)), None)
    if not e:
        raise PT.PartyError(f"{cid} has no knowledge entry #{n}")
    k = st["knowledge"]
    k["seq"] += 1
    e2 = dict(e, n=k["seq"], by=f"shared from {cid}")
    k["shared"].append(e2)
    return {"shared": e2}


def know_list(st, cid=None):
    k = st["knowledge"]
    if cid is None:
        return {"shared": k["shared"], "per": {i: v for i, v in k["per"].items() if v}}
    cid = PT.member(st, cid)["id"]
    return {"id": cid, "personal": k["per"].get(cid, []), "shared": k["shared"]}


# ---------------------------------------------------------------- scenes
def scene_set(st, sid=None, location=None, perceives=None, label=None):
    sid = sid or scene_of(st, st["pov"]["active"])
    sc = st["scenes"].get(sid)
    if not sc:
        raise PT.PartyError(f"no scene {sid!r}; scenes: {', '.join(st['scenes'])}")
    for k, v in (("location", location), ("perceives", perceives), ("label", label)):
        if v is not None:
            sc[k] = v
    PT._log(st, "scene", f"{sid}: location={sc.get('location')!r}")
    return scene_view(st, sid)


def scene_view(st, sid):
    sc = st["scenes"][sid]
    ids = members_in(st, sid)
    return {"id": sid, "label": sc.get("label"), "location": sc.get("location"), "perceives": sc.get("perceives"), "members": [{"id": i, "name": _name(st, i)} for i in ids]}


def split(st, ids, location, label=None, perceives=None, t=None):
    ids = [PT.member(st, i)["id"] for i in ids]
    if not ids:
        raise PT.PartyError("split needs at least one character id")
    if not location:
        raise PT.PartyError("split needs a location")
    srcs = {scene_of(st, i) for i in ids}
    if len(srcs) != 1:
        raise PT.PartyError("split: those characters are not all in the same scene now: " + ", ".join(f"{i}@{scene_of(st, i)}" for i in ids))
    src = srcs.pop()
    if len(members_in(st, src)) == len(ids) and src != "camp":
        raise PT.PartyError("split would move everyone in that scene: that is a relocation, use `pov scene --location` instead")
    st["scene_seq"] = st.get("scene_seq", 0) + 1
    sid = f"s{st['scene_seq']}"
    st["scenes"][sid] = {"id": sid, "label": label or location, "location": location, "perceives": perceives or "", "created": time.strftime("%Y-%m-%d %H:%M:%S"), "created_t": t}
    for i in ids:
        st["members"][i]["scene"] = sid
        if st["members"][i]["control"] == "camp":
            PT._log(st, "note", f"{_name(st, i)} was at camp; now with the {sid} group (control stays camp until the DM says)")
    PT._log(st, "split", f"{', '.join(_name(st, i) for i in ids)} split off to {location} ({sid})", ids=ids)
    return {"scene": scene_view(st, sid), "left_behind": scene_view(st, src) if src in st["scenes"] else None,
            "note": "ONE clock; both groups run in parallel. Those not in the POV scene are on engine autopilot (offscreen). `pov <id>` swaps whose senses the narration uses."}


def rejoin(st, ids=None, to=None):
    target = to or scene_of(st, st["pov"]["active"])
    if target not in st["scenes"]:
        raise PT.PartyError(f"no scene {target!r}")
    movers = [PT.member(st, i)["id"] for i in ids] if ids else [i for i in st["order"] if scene_of(st, i) != target and scene_of(st, i) != "camp"]
    moved = []
    for i in movers:
        if scene_of(st, i) != target:
            st["members"][i]["scene"] = target
            moved.append(i)
    _hide_empty(st)
    reveal = []
    try:
        import offscreen as OS
        if OS.gated():
            os_ = OS.load(create=False)
            if os_:
                reveal = [{"id": st["members"][i]["sys_id"], "pending": len(OS.pending(os_, st["members"][i]["sys_id"]))} for i in moved if st["members"][i]["sys_id"] in os_["profiles"]]
    except Exception:
        pass
    PT._log(st, "rejoin", f"{', '.join(_name(st, i) for i in moved) or 'nobody'} rejoined {target}", ids=moved)
    return {"scene": scene_view(st, target), "moved": moved, "offscreen_to_reveal": reveal,
            "note": "for each id with pending events run `offscreen reveal all <id>` and voice what happened while they were apart (000e/000c)." if any(r["pending"] for r in reveal) else ""}


# ---------------------------------------------------------------- POV
def switch(st, cid, t=None):
    m = PT.member(st, cid)
    if m["control"] == "camp" and scene_of(st, m["id"]) == "camp" and False:
        pass
    prev = st["pov"]["active"]
    st["pov"]["active"] = m["id"]
    st["pov"]["since_t"] = t
    st["pov"].setdefault("history", []).append({"from": prev, "to": m["id"], "t": t, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    st["pov"]["history"] = st["pov"]["history"][-60:]
    PT._log(st, "pov", f"POV {prev} -> {m['id']}", t=t)
    for i in (prev, m["id"]):
        PT._sync_reactive(st, i)
    return brief(st, m["id"], t, switched_from=prev)


def brief(st, cid=None, t=None, switched_from=None, dm=False):
    cid = PT.member(st, cid or st["pov"]["active"])["id"]
    m = st["members"][cid]
    sid = scene_of(st, cid)
    here = [i for i in members_in(st, sid) if i != cid]
    apart = [{"id": i, "name": _name(st, i), "where": _scene_label(st, scene_of(st, i)), "location": (st["scenes"].get(scene_of(st, i)) or {}).get("location")}
             for i in st["order"] if scene_of(st, i) != sid]
    k = st["knowledge"]
    out = {"type": "POV_BRIEF", "pov": cid, "name": m["name"], "controller": m["owner"] if m["control"] == "player" else "the DM (pivoted)", "control": m["control"],
           "scene": scene_view(st, sid), "with": [{"id": i, "name": _name(st, i), "control": st["members"][i]["control"]} for i in here], "apart": apart,
           "knows": {"personal": [e["text"] for e in k["per"].get(cid, [])], "shared": [e["text"] for e in k["shared"]]},
           "default_actor": cid, "actor_token": "use `pov` as the actor/target in check, turn, resolve-attack, cast, save (it resolves to " + cid + ")",
           "clock": "ONE global clock; do not keep time per scene", "rules": NARRATION_RULES}
    if switched_from and switched_from != cid:
        out["switched_from"] = switched_from
    pend = 0
    try:
        import offscreen as OS
        if OS.gated():
            os_ = OS.load(create=False)
            if os_ and m["sys_id"] in os_["profiles"]:
                pend = len(OS.pending(os_, m["sys_id"]))
    except Exception:
        pass
    out["offscreen_pending"] = {"dm_only": True, "count": pend, "how": f"`offscreen reveal all {m['sys_id']}` then voice what happened to {m['name']} while apart (000c voice)"} if pend else None
    if out["offscreen_pending"] is None:
        out.pop("offscreen_pending")
    return out


# ---------------------------------------------------------------- player view (board / stats card)
def caption(st):
    """One PLAYER-SAFE line for the board: whose eyes, and where each group is. Names and locations only."""
    pv = st["pov"]["active"]
    groups = []
    for sid, sc in st["scenes"].items():
        ids = members_in(st, sid)
        if ids:
            groups.append(f"{' + '.join(_name(st, i) for i in ids)} at {sc.get('location') or sc.get('label')}")
    return f"POV: {_name(st, pv)}" + (" | " + " ; ".join(groups) if len(groups) > 1 else "")


def player_card(st, enc=None):
    """Everything the player view / stats card may carry for the party. No mood, approval, agenda, offscreen events, knowledge or DM notes."""
    card = PT.stats_card(st, enc)
    card["pov"] = st["pov"]["active"]
    card["pov_name"] = _name(st, st["pov"]["active"])
    card["caption"] = caption(st)
    card["groups"] = [{"id": sid, "label": sc.get("label"), "location": sc.get("location"), "members": [_name(st, i) for i in members_in(st, sid)]}
                      for sid, sc in st["scenes"].items() if members_in(st, sid)]
    return card


def status(st, dm=False):
    return {"pov": brief(st, dm=dm), "groups": [scene_view(st, sid) for sid in st["scenes"] if members_in(st, sid)], "party": PT.list_view(st)}
