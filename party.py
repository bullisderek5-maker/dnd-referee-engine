#!/usr/bin/env python3.11
"""party.py (FB-57): PARTY CONTROL, THE BOARDING PARTY (BG3 active party, max 4 player-controlled slots, LEADER the hero), TAG-ALONGS and the ship-camp roster for 'the demo campaign' (scope demo_harbor ONLY).

One per-character switch `control`:
  player  a human plays this character (the DM, or the co-DM for a companion).  The engine does NOT act or speak for him (no interjections, no offscreen autopilot while he is in the POV scene).
  engine  autopilot with the owner's agenda + reactive hooks (the current default for a companion and a companion).
  camp    at the ship camp: not one of the combat-active slots; his own offscreen life runs (never dormant).
Combat (the DM, 2026-11-03): the DM plays EVERY active character himself, BG3 style.  `enemy-turn` stops on a party member whose combat controller is `player` (PLAYER_TURN fact) and
runs the member's turn itself only when the member is on autopilot in combat (`combat auto`, or `engine` while the table setting engine_auto_in_combat is on).  Cap: 4 active slots;
the rest are at camp (the ship) or are followers (autopilot, outside the slots, max_followers).
State: <scope dir>/party.json (DM-ONLY; created on first use).  Scenes / POV / knowledge live in the same file and are driven by pov.py.  Inert in every other scope.
Everything here is bookkeeping: NO dice except the autopilot's attacks (fair engine dice through the live roller, like any combatant).
"""
import os, sys, json, time

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
FILE = "party.json"
CAP = 4
CONTROLS = ("player", "engine", "camp")
ALIASES = {"pc": "pc"}
SYS_ID = {}                 # map an id to the system id other modules use, per campaign cfg (sys_ids)
DEFAULT_MEMBERS = [
    {"id": "pc", "name": "the hero", "kind": "pc", "owner": "player", "control": "player", "pinned": True, "permanent": True},
]        # fallback single-PC roster; a campaign defines its own via cfg party_roster
DEFAULT_SETTINGS = {"cap": CAP, "engine_auto_in_combat": False, "max_followers": 4}


class PartyError(Exception):
    pass


# ---------------------------------------------------------------- files
def _scope():
    import scope
    return scope


def gated(sid=None):
    try:
        return _scope().campaign_cfg(sid or _scope().active()).enabled("party")
    except Exception:
        return False


def _sid():
    """The active campaign when it enables the party module, else the primary scope (old default)."""
    try:
        a = _scope().active()
        if a and _scope().campaign_cfg(a).enabled("party"):
            return a
    except Exception:
        pass
    return SCOPE_ID


def path(sid=None):
    return os.path.join(_scope().scope_dir(sid or _sid()), FILE)


def lead_id(st=None):
    """The party leader: state first, then the pinned roster member (cfg), then the hero."""
    if st and st.get("leader"):
        return st["leader"]
    for d in _cfg_members():
        if d.get("pinned"):
            return d["id"]
    return "pc"


def lead_name(st=None):
    i = lead_id(st)
    if st and i in (st.get("members") or {}):
        return st["members"][i]["name"]
    for d in _cfg_members():
        if d["id"] == i:
            return d["name"]
    return "the hero"


def _sys_ids():
    try:
        return {**SYS_ID, **(_scope().campaign_cfg().get("sys_ids") or {})}
    except Exception:
        return SYS_ID


def _aliases():
    try:
        return {**ALIASES, **(_scope().campaign_cfg().get("party_aliases") or {})}
    except Exception:
        return ALIASES


def exists(sid=None):
    try:
        return os.path.exists(path(sid))
    except Exception:
        return False


def _cfg_members():
    """Phase 1 (FB-92): the starting roster comes from the active campaign cfg (party_roster); the module constant is the fallback."""
    try:
        r = _scope().campaign_cfg().get("party_roster")
        if r:
            return [dict(x) for x in r]
    except Exception:
        pass
    return DEFAULT_MEMBERS


def _cfg_strip_names():
    try:
        r = _scope().campaign_cfg().get("strip_names")
        if r is not None:
            return r
    except Exception:
        pass
    return STRIP_NAMES


def _new_state():
    _lead = lead_id()
    st = {"dm_only": True, "schema": 1, "scope": _sid(), "settings": dict(DEFAULT_SETTINGS), "leader": _lead, "members": {}, "order": [],
          "pov": {"active": _lead, "since_t": None, "history": []},
          "scenes": {"main": {"id": "main", "label": "the main party", "location": "", "perceives": "", "created": time.strftime("%Y-%m-%d %H:%M:%S")}},
          "scene_seq": 0, "knowledge": {"shared": [], "per": {}, "seq": 0}, "log": []}
    for d in _cfg_members():
        _put_member(st, d)
    _log(st, "init", "party roster created: " + ", ".join(f"{d['name']} ({d.get('control', 'engine')})" for d in _cfg_members()) + "; cap 4")
    return st


def _put_member(st, d):
    m = {"id": d["id"], "name": d["name"], "sys_id": _sys_ids().get(d["id"], d["id"]), "kind": d.get("kind", "pc"), "owner": d.get("owner", "the DM"),
         "control": d.get("control", "engine"), "prev_control": None, "combat": d.get("combat"), "follower": False, "pinned": bool(d.get("pinned")),
         "permanent": bool(d.get("permanent")), "scene": "camp" if d.get("control") == "camp" else "main", "camp_station": None, "added": time.strftime("%Y-%m-%d %H:%M:%S")}
    st["members"][d["id"]] = m
    if d["id"] not in st["order"]:
        st["order"].append(d["id"])
    return m


def load(sid=None, create=True):
    try:
        with open(path(sid), encoding="utf8") as fh:
            st = json.load(fh)
        for k, v in DEFAULT_SETTINGS.items():
            st.setdefault("settings", {}).setdefault(k, v)
        return st
    except Exception:
        if not create:
            return None
    st = _new_state()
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
    st["log"] = st["log"][-300:]


def canon(x):
    s = str(x or "").strip().lower()
    return _aliases().get(s, s)


def member(st, cid):
    cid = canon(cid)
    m = st["members"].get(cid)
    if not m:
        raise PartyError(f"unknown party member {cid!r}; known: {', '.join(st['members'])}")
    return m


# ---------------------------------------------------------------- roster queries
def slot_of(m):
    if m["control"] == "camp":
        return "camp"
    return "tag-along" if m.get("follower") else "active"


def active_ids(st):
    return [i for i in st["order"] if i in st["members"] and slot_of(st["members"][i]) == "active"]


def camp_ids(st):
    return [i for i in st["order"] if i in st["members"] and slot_of(st["members"][i]) == "camp"]


def follower_ids(st):
    return [i for i in st["order"] if i in st["members"] and slot_of(st["members"][i]) == "tag-along"]


def slots_free(st):
    return int(st["settings"].get("cap", CAP)) - len(active_ids(st))


def combat_handler(st, cid):
    """Who picks this member's combat action: 'player' (prompt the front agent / the DM) or 'auto' (the engine runs the turn)."""
    m = st["members"].get(canon(cid))
    if not m:
        return None
    if m["control"] == "camp" or m.get("follower"):
        return "auto"
    if m["control"] == "player":
        return "player"
    if m.get("combat") in ("auto", "owner"):
        return "auto" if m["combat"] == "auto" else "player"
    return "auto" if st["settings"].get("engine_auto_in_combat") else "player"


def view_member(st, m, enc=None):
    out = {"id": m["id"], "name": m["name"], "owner": m["owner"], "control": m["control"], "slot": slot_of(m), "combat_handler": combat_handler(st, m["id"]),
           "scene": m.get("scene"), "pov": st["pov"]["active"] == m["id"]}
    if m.get("camp_station"):
        out["camp_station"] = m["camp_station"]
    return out


def list_view(st, enc=None):
    act, camp, fol = active_ids(st), camp_ids(st), follower_ids(st)
    return {"leader": lead_id(st), "boarding_party_cap": st["settings"]["cap"], "cap": st["settings"]["cap"], "boarding_party": [view_member(st, st["members"][i]) for i in act], "slots_used": len(act), "slots_free": slots_free(st),
            "tag_alongs": [view_member(st, st["members"][i]) for i in fol], "camp": [view_member(st, st["members"][i]) for i in camp],
            "pov": st["pov"]["active"], "settings": st["settings"],
            "who_comes_along": WHO_COMES_ALONG, "mortality": MORTALITY_RULE}


WHO_COMES_ALONG = ("BOARDING PARTY = the BG3 active party: max 4 player-controlled slots, LEADER the hero, who is never camped.  Crew and companions outside it WAIT at the ship (camp) under the engine, or TAG ALONG (engine-controlled, mood/affinity/reactive systems, not a slot).  the hero always (the protagonist is never camped).  Then, in the order added, up to 4 active slots.  Anyone beyond 4 is at camp (the ship) unless the DM swaps "
                   "(`party add <id> --swap <active id>` sends that one to camp) or makes them a follower (`party tag <id>`: a TAG-ALONG, controlled by the engine, outside the 4 slots).  Camp members "
                   "keep their own offscreen life and rejoin by `party add`.  the DM decides who goes ashore; the engine never reshuffles on its own.")


def roster_line(st, enc=None):
    """The 'combat-roster' strip line: who is player / engine / camp (and who commands them in a fight)."""
    parts = []
    for i in active_ids(st):
        m = st["members"][i]
        h = combat_handler(st, i)
        tag = m["control"] if m["control"] == "player" else (f"engine/{'auto' if h == 'auto' else 'the DM'}")
        parts.append(f"{m['name']}={tag}" + (" LEADER" if st.get("leader") == i else "") + ("*" if st["pov"]["active"] == i else ""))
    for i in follower_ids(st):
        parts.append(f"{st['members'][i]['name']}=tag-along/engine")
    camp = [st["members"][i]["name"] for i in camp_ids(st)]
    line = "combat-roster (boarding party): " + ", ".join(parts) + f" | slots {len(active_ids(st))}/{st['settings']['cap']} | camp: " + (", ".join(camp) if camp else "-")
    if enc:
        cbs = enc.get("combatants") or {}

        def _in(i):                                  # FB-164: match the member id, its system id (e.g. id / id_place) or its name; fled / absent = not in the fight
            m = st["members"][i]
            return next((c for k, c in cbs.items() if k in (i, m.get("sys_id")) or (c.get("name") or "").lower() == (m.get("name") or "").lower()), None)
        here = {i: _in(i) for i in st["members"]}
        miss = [st["members"][i]["name"] for i in active_ids(st) + follower_ids(st) if not here[i] or here[i].get("fled") or here[i].get("absent")]
        wrong = [st["members"][i]["name"] for i in camp_ids(st) if here[i] and here[i].get("side") == "party" and not here[i].get("fled") and not here[i].get("absent")]
        if enc.get("active") and miss:
            line += " | NOT IN FIGHT: " + ", ".join(miss)
        if wrong:
            line += " | CAMP BUT IN FIGHT: " + ", ".join(wrong)
    return line + "  (*=POV)"


# ---------------------------------------------------------------- mutations
def _sync_reactive(st, cid):
    """control player / being the POV character => reactive pivot ON (the DM commands, no interjections); else OFF.  Soft: never raises."""
    try:
        import reactive as RX
        m = st["members"][cid]
        if not RX.gated() or not RX.exists() or m["id"] == lead_id(st):
            return None
        rs = RX.load(create=False)
        if m["sys_id"] not in rs["companions"]:
            return None
        want = m["control"] == "player" or st["pov"]["active"] == cid
        if bool(rs["companions"][m["sys_id"]].get("pivot")) != want:
            RX.pivot(rs, m["sys_id"], want, by="party")
            RX.save(rs)
        return want
    except Exception:
        return None


def set_control(st, cid, ctl, swap=None, force=False, combat=None, by="owner"):
    m = member(st, cid)
    ctl = str(ctl).lower()
    if ctl not in CONTROLS:
        raise PartyError(f"control must be one of {', '.join(CONTROLS)}")
    cid = m["id"]
    if ctl == "camp" and m.get("pinned") and not force:
        raise PartyError(f"{m['name']} is the protagonist and is never camped (use --force if the DM rules otherwise)")
    before = m["control"]
    if before == "camp" and ctl != "camp":
        if slots_free(st) <= 0:
            if swap:
                sw = member(st, swap)
                if slot_of(sw) != "active" or sw["id"] == cid:
                    raise PartyError(f"--swap {sw['id']} is not an active member")
                _to_camp(st, sw)
            else:
                raise PartyError(f"the {st['settings']['cap']} combat slots are full ({', '.join(st['members'][i]['name'] for i in active_ids(st))}); use --swap <active id> to send one to camp")
        m["scene"] = _pov_scene(st) if m["scene"] == "camp" else m["scene"]
    m["prev_control"] = before if before != ctl else m.get("prev_control")
    if ctl == "camp":
        _to_camp(st, m)
    else:
        m["control"] = ctl
        m["follower"] = False
    if combat in ("auto", "owner"):
        m["combat"] = combat
    elif combat == "default":
        m["combat"] = None
    _log(st, "control", f"{m['name']}: {before} -> {m['control']}" + (f" (combat {m['combat']})" if m.get("combat") else ""), id=cid, by=by)
    return {"id": cid, "name": m["name"], "control": m["control"], "was": before, "slot": slot_of(m), "combat_handler": combat_handler(st, cid), "reactive_pivot": _sync_reactive(st, cid),
            "rule": CONTROL_RULES[m["control"]]}


CONTROL_RULES = {
    "player": "A human plays this character (the DM, or the co-DM for a companion). The engine does NOT act or speak for him: no interjections, no offscreen autopilot while he is with the POV character. In combat the front agent is prompted for his action on his initiative.",
    "engine": "Autopilot: the owner's agenda and reactive hooks run (interjections, offscreen events). In combat the DM still commands him (BG3) unless he is set to `combat auto`.",
    "camp": "At the ship camp: not in the combat slots, not on the away team. His own offscreen life runs; bring him back with `party add` / `control <id> engine|player`.",
}


def _pov_scene(st):
    return (st["members"].get(st["pov"]["active"]) or {}).get("scene") or "main"


def _to_camp(st, m):
    if m["control"] != "camp":
        m["prev_control"] = m["control"]
    m["control"] = "camp"
    m["follower"] = False
    m["scene"] = "camp"
    st["scenes"].setdefault("camp", {"id": "camp", "label": "the ship (camp)", "location": "the ship", "perceives": "", "created": time.strftime("%Y-%m-%d %H:%M:%S")})
    if st["pov"]["active"] == m["id"]:           # the POV cannot sit at camp unobserved: hand it to the hero
        st["pov"]["active"] = lead_id(st)
        _log(st, "pov", f"POV returned to {lead_name(st)} because {m['name']} went to camp")


def add_member(st, cid, name=None, owner="the DM", control="engine", swap=None, follow=False, kind="companion"):
    cid = canon(cid)
    m = st["members"].get(cid)
    if m is None:
        m = _put_member(st, {"id": cid, "name": name or cid.replace("_", " ").title(), "kind": kind, "owner": owner, "control": "camp"})
        m["scene"] = "camp"
        m["control"] = "camp"
    if control not in ("player", "engine"):
        raise PartyError("party add control must be player or engine")
    if follow:
        if len(follower_ids(st)) >= int(st["settings"].get("max_followers", 2)) and m["id"] not in follower_ids(st):
            raise PartyError(f"tag-alongs are full (max {st['settings']['max_followers']})")
        if m["control"] == "camp":
            m["scene"] = _pov_scene(st)
        m["control"], m["follower"], m["combat"] = "engine", True, "auto"
        _log(st, "add", f"{m['name']} tags along with the boarding party (engine-controlled, outside the slots)")
        return {"placed": "tag-along", "member": view_member(st, m)}
    if m["control"] != "camp" and slot_of(m) == "active":
        m["control"] = control
        return {"placed": "active (already)", "member": view_member(st, m)}
    if slots_free(st) <= 0 and not swap:
        _to_camp(st, m)
        _log(st, "add", f"{m['name']} joined the roster but the {st['settings']['cap']} slots are full: at camp (the ship)")
        return {"placed": "camp", "why": f"the {st['settings']['cap']} combat slots are full; he waits at the ship. `--swap <active id>` puts him in a slot instead.", "member": view_member(st, m)}
    if m["control"] == "camp":
        r = set_control(st, cid, control, swap=swap)
        return {"placed": "active", "member": view_member(st, m), "control_result": r}
    m["control"] = control
    return {"placed": "active", "member": view_member(st, m)}


def tag_member(st, cid, name=None, kind="companion", owner="the DM"):
    """party tag: an extra companion or NPC comes along; the ENGINE controls them (mood / affinity / reactive), they take no slot."""
    cid = canon(cid)
    if cid == lead_id(st):
        raise PartyError(f"{lead_name(st)} leads the boarding party; he cannot be a tag-along")
    return add_member(st, cid, name=name, owner=owner, follow=True, kind=kind)


def untag_member(st, cid, to="camp"):
    m = member(st, cid)
    if not m.get("follower"):
        raise PartyError(f"{m['name']} is not a tag-along")
    m["follower"] = False
    m["combat"] = None
    _to_camp(st, m)
    _log(st, "untag", f"{m['name']} stays behind at the ship (camp)")
    return {"id": m["id"], "now": "camp"}


def stats_card(st, enc=None, rules_state=None):
    """PLAYER-SAFE boarding-party card for the board: leader marked, slots 1-4 with control mode and HP/AC/status, tag-alongs and camp listed separately.
    Reads HP/AC/conditions from the encounter combatant when present, else from the creature record. No DM data (no mood, approval, agenda, notes)."""
    def vitals(i):
        c = ((enc or {}).get("combatants") or {}).get(i)
        v = {}
        if c:
            v = {"hp": f"{c['hp']}/{c['max_hp']}", "ac": c.get("ac"), "status": ("dead" if c.get("dead") else "down" if c["hp"] <= 0 else "ok"),
                 "conditions": sorted(str(k).lower() for k in (c.get("conditions") or {}) if str(k).lower() != "invisible")}
        else:
            try:
                import creatures as CR
                d = CR.CreatureStore().get(i).d
                stt = d.get("stats") or {}
                hp = (stt.get("hp") if isinstance(stt.get("hp"), dict) else None) or d.get("hp") or {}
                v = {"hp": f"{hp.get('current', hp.get('cur', '?'))}/{hp.get('max', '?')}" if isinstance(hp, dict) else None, "ac": stt.get("ac") or d.get("ac"), "status": "ok", "conditions": []}
            except Exception:
                v = {"hp": None, "ac": None, "status": "ok", "conditions": []}
        return v
    def row(slot, i):
        m = st["members"][i]
        r = {"slot": slot, "id": i, "name": m["name"], "control": m["control"], "leader": st.get("leader") == i, "pov": st["pov"]["active"] == i}
        r.update(vitals(i))
        return r
    bp = [row(n + 1, i) for n, i in enumerate(active_ids(st))]
    for n in range(len(bp), int(st["settings"]["cap"])):
        bp.append({"slot": n + 1, "open": True})
    return {"leader": lead_id(st), "boarding_party": bp, "tag_alongs": [row("tag", i) for i in follower_ids(st)],
            "at_camp": [{"id": i, "name": st["members"][i]["name"]} for i in camp_ids(st)]}


MORTALITY_RULE = ("MORTALITY (the DM, 2026-11-03): EVERY companion can die, to force the story forward. No plot armor and no automatic rescue: death saves and dying rules apply "
                  "to a companion, a companion, tag-alongs and NPCs exactly as to anyone. The engine may offer story consequences and later resurrection HOOKS only through play. "
                  "(The separate, disclosed crew-rescues-the hero safety valve is a PC ruling and is unchanged.)")


def remove_member(st, cid, force=False):
    m = member(st, cid)
    if m.get("pinned"):
        raise PartyError(f"{m['name']} is the protagonist and cannot be removed")
    if m.get("permanent") and not force:
        raise PartyError(f"{m['name']} is a PERMANENT companion (never leaves unless the DM rules it): `party camp {m['id']}` keeps him, or add --force on the DM's say")
    st["members"].pop(m["id"])
    st["order"] = [i for i in st["order"] if i != m["id"]]
    if st["pov"]["active"] == m["id"]:
        st["pov"]["active"] = lead_id(st)
    for sc in list(st["scenes"].values()):
        pass
    _log(st, "remove", f"{m['name']} removed from the roster", id=m["id"])
    return {"removed": m["id"]}


def camp_member(st, cid, area=None, force=False):
    r = set_control(st, cid, "camp", force=force)
    if area:
        try:
            import ship_camp as SC
            if SC.gated():
                sst = SC.load()
                SC.assign(sst, st["members"][canon(cid)]["sys_id"], area, task="camp")
                SC.save(sst)
                st["members"][canon(cid)]["camp_station"] = area
                r["camp_station"] = area
        except Exception as e:
            r["camp_station_error"] = str(e)[:140]
    return r


def sync_game_party(st, sess_mutate_state):
    """Align campaign.game.party with the roster (active + followers + camp all keep their place in the adventuring party for XP/levels). Returns what changed."""
    g = (sess_mutate_state.get("campaign") or {}).get("game") or {}
    cur = list(g.get("party") or [])
    changed = []
    for i in st["order"]:
        if i not in cur:
            cur.append(i); changed.append(i)
            dm = g.setdefault("dice_mode_by_id", {})
            dm.setdefault(i, "engine")
    g["party"] = cur
    try:
        g.setdefault("supplies", {})["party_size"] = len(cur)
    except Exception:
        pass
    return changed


# ---------------------------------------------------------------- combat gating (used by cli.py enemy-turn / end-turn / initiative)
def combat_state():
    """-> party state if this scope is gated (creating the file on first use), else None."""
    try:
        if not gated():
            return None
        return load(create=True)
    except Exception:
        return None


def gate_for(st, c):
    """Combat gate for the CURRENT combatant dict c.  -> None (not ours: legacy behaviour) | {'mode': 'player'|'auto', ...}"""
    if st is None or not c or c.get("side") != "party":
        return None
    m = st["members"].get(canon(c["id"]))
    if m is None:
        return None
    return {"mode": combat_handler(st, c["id"]), "id": c["id"], "name": c["name"], "control": m["control"], "owner": m["owner"]}


def player_turn_fact(rules, c, gate, st):
    hp = f"{c['hp']}/{c['max_hp']}"
    dying = c["hp"] <= 0 and not c.get("dead")
    f = {"type": "PLAYER_TURN", "who": c["id"], "name": c["name"], "controller": gate["owner"] if gate["control"] == "player" else "the DM", "control": gate["control"], "hp": hp,
         "conditions": sorted(c.get("conditions") or []), "pos": c.get("pos"),
         "prompt": f"It is {c['name']}'s turn. Ask the DM what {c['name']} does (he commands every active character), resolve it with the engine (resolve-attack / cast / use-move / move), then `end-turn`.",
         "after": "end-turn, then enemy-turn (it runs the foes and any autopilot members and stops at the next player-commanded turn)"}
    if dying:
        f["death_save_due"] = True
        f["prompt"] = f"{c['name']} is down at 0 HP: roll the death save (`death-save {c['id']}`) then `end-turn`."
    return f


def autopilot_turn(rules, ai_, roller, c):
    """Run one PC/companion's turn on autopilot with the live engine dice.  Simple, honest: stabilize a dying adjacent ally, else attack the best reachable foe with a weapon attack, else Dodge.
    No spell slots, no limited resources (the front agent plays those). -> {'who','name','facts','summary','reasoning'}"""
    facts, reasoning = [], ["autopilot (party control)"]
    out = {"who": c["id"], "name": c["name"], "facts": facts, "reasoning": reasoning, "tables": {}, "public": []}
    if c["dead"] or c["fled"]:
        out["summary"] = f"{c['name']} is out of the fight"; return out
    if c["hp"] <= 0:
        if c.get("stable") or not c.get("death_saves_enabled", True):
            out["summary"] = f"{c['name']} lies stable at 0 HP"; facts.append({"type": "turn_skipped", "who": c["id"], "reason": "stable at 0"}); return out
        r = rules.death_save(c)
        facts += r["facts"]; out["summary"] = r["summary"]; return out
    if rules.is_incapacitated(c):
        out["summary"] = f"{c['name']} is incapacitated and loses the turn"
        facts.append({"type": "turn_skipped", "who": c["id"], "reason": "incapacitated"}); return out
    import grid
    pal = [o for o in rules.allies_of(c) if o["hp"] <= 0 and not o["dead"] and not o.get("stable") and o.get("pos") and c.get("pos")]
    pal = [o for o in pal if grid.dist_ft(c["pos"], o["pos"], rules.mode()) <= 5]
    if pal:
        r = rules.stabilize(pal[0])
        c["action_used"] = True
        facts += r["facts"]; facts.append({"type": "HELP_ACTION", "who": c["id"], "target": pal[0]["id"], "note": "autopilot stabilizes the dying ally"})
        out["summary"] = f"{c['name']} kneels and steadies {pal[0]['name']} (stable)"; return out
    foes = ai_.enemies(c, include_down=True)
    live = [e for e in foes if e["hp"] > 0]
    opts = [a for a in (c.get("attacks") or []) if a.get("kind", "attack") == "attack"]
    if not live or not opts:
        c["dodging"] = True; c["action_used"] = True
        facts.append({"type": "dodge", "who": c["id"]})
        out["summary"] = f"{c['name']} takes the Dodge action" if live else f"{c['name']} has no foe to act against"
        return out
    import ai as AI
    prof = AI.default_profile(c)
    cells = rules.reachable(c) if c.get("pos") else {None: (0, [])}
    ctx_ = ai_.context(c, live, cells)
    n = int(c.get("attacks_per_action") or 1)
    ai_.do_attacks(c, prof, opts, n, live, cells, ctx_, out)
    out.setdefault("summary", "")
    if not out.get("summary"):
        out["summary"] = f"{c['name']} fights: " + "; ".join(out["public"] or ["attacks"])
    return out


def run_party_phase(ctx, results, st=None):
    """After the enemy auto-run stopped on a party-side combatant: let autopilot members act, keep running foes, and STOP on the first player-commanded party turn.
    -> (results_extra, extra_facts, stop) ; stop = {'gate','combatant'} or None.  Legacy (unrostered ids, no party state): no change."""
    import ai as AI
    st = st if st is not None else combat_state()
    R_, A_ = ctx.rules, ctx.ai
    enc = R_.enc
    extra_results, extra_facts, stop = [], [], None
    if st is None:
        return extra_results, extra_facts, stop
    for _ in range(60):
        if enc.get("pending_oa"):
            break
        cur = R_.current()
        if cur is None:
            break
        g = gate_for(st, cur)
        if g is None:
            break
        if g["mode"] == "player":
            stop = {"gate": g, "combatant": cur}
            extra_facts.append(player_turn_fact(R_, cur, g, st))
            break
        res = autopilot_turn(R_, A_, ctx.roller, cur)
        try:
            ctx.roller.log.append({"kind": "ai", "who": res["who"], "reasoning": res["reasoning"], "tables": res.get("tables", {}), "dm_only": True, "party_autopilot": True})
        except Exception:
            pass
        extra_results.append(res)
        if enc.get("pending_oa"):
            break
        nxt = R_.end_turn()
        res["advance"] = nxt["facts"]
        if any(f.get("type") == "ENCOUNTER_OVER" for f in nxt["facts"]):
            break
        more = AI.run_enemy_turns(A_, until_pc=True)
        extra_results += more
        if more and more[-1].get("paused"):
            break
        if any(f.get("type") == "ENCOUNTER_OVER" for r in more for f in r.get("advance", [])):
            break
    return extra_results, extra_facts, stop


def oa_split(st, threats):
    """Split an opportunity-attack offer into (ask: player-commanded ids, auto: autopilot ids that strike by themselves)."""
    ask, auto = [], []
    for t in threats:
        g = combat_handler(st, t) if st is not None else None
        (auto if g == "auto" else ask).append(t)
    return ask, auto


def turn_control_fact(st, rules):
    """A small fact appended to end-turn / initiative: who is up and who handles it."""
    cur = rules.current()
    if not cur:
        return None
    g = gate_for(st, cur)
    if cur["side"] == "enemy":
        return {"type": "TURN_CONTROL", "who": cur["id"], "side": "enemy", "handler": "engine", "next": "run `enemy-turn`"}
    if g is None:
        return {"type": "TURN_CONTROL", "who": cur["id"], "side": cur["side"], "handler": "narrator", "next": "legacy: resolve it, then `end-turn`"}
    if g["mode"] == "player":
        return {"type": "TURN_CONTROL", "who": cur["id"], "side": "party", "handler": "player", "controller": g["owner"] if g["control"] == "player" else "the DM",
                "next": f"ask the DM what {cur['name']} does, resolve it, `end-turn`"}
    return {"type": "TURN_CONTROL", "who": cur["id"], "side": "party", "handler": "engine (autopilot)", "next": "run `enemy-turn` (it plays this member's turn)"}


def annotate_order(st, order_rows, enc):
    for r in order_rows:
        m = st["members"].get(canon(r.get("id"))) if st else None
        if m and enc["combatants"].get(r["id"], {}).get("side") == "party":
            r["control"] = m["control"]; r["handler"] = combat_handler(st, m["id"])
        elif enc["combatants"].get(r.get("id"), {}).get("side") == "enemy":
            r["handler"] = "engine"
    return order_rows


# ---------------------------------------------------------------- CLI token substitution
POV_FIELDS = ("target", "attacker", "caster", "actor", "speaker", "id", "who", "monk", "character")


def resolve_pov_tokens(args):
    """`pov` (or `me`) given as a character argument means the active POV character. Only when the scope is gated and a party file exists."""
    if not getattr(args, "cmd", None) or args.cmd in ("pov", "party", "control", "split", "rejoin", "know"):
        return
    hit = [f for f in POV_FIELDS if str(getattr(args, f, "") or "").lower() in ("pov", "me")]
    if not hit or not gated() or not exists():
        return
    act = (load(create=False) or {}).get("pov", {}).get("active")
    if act:
        for f in hit:
            setattr(args, f, act)

# ---------------------------------------------------------------- FB-58: party HP strip
STRIP_NAMES = {}          # hpfix: id -> display name override for the HP strip, per campaign


def _record_vitals(cid, m):
    """(hp, max_hp) from the creature record (the sheet-derived source of truth for max HP), or (None, None)."""
    try:
        import creatures as CR
        store = CR.CreatureStore()
        for rid in (cid, m.get("sys_id", cid)):
            if store.exists(rid):
                d = store.get(rid).d
                hp = (d.get("stats") or {}).get("hp") or d.get("hp") or {}
                return hp.get("current", hp.get("cur")), hp.get("max")
    except Exception:
        pass
    return None, None


def _vitals_for(cid, m, enc):
    """-> (hp, max_hp, dead). Consistent source rule (hpfix): the creature record owns MAX HP; a LIVE encounter combatant owns current HP only while its
    max agrees with the record (a stale / over-levelled combatant is ignored for max and its hp is clamped).  No live encounter -> the record."""
    c = ((enc or {}).get("combatants") or {}).get(cid) or ((enc or {}).get("combatants") or {}).get(m.get("sys_id", cid))
    rhp, rmax = _record_vitals(cid, m)
    live = bool(c) and c.get("max_hp") is not None and bool((enc or {}).get("active", True))
    if live and (rmax is None or c.get("max_hp") == rmax):
        return c.get("hp"), c.get("max_hp"), bool(c.get("dead"))
    if rmax is not None:
        hp = rhp
        if live and c.get("hp") is not None:
            hp = min(c["hp"], rmax)
        elif hp is not None:
            hp = min(hp, rmax)
        return hp, rmax, bool(c and c.get("dead"))
    if c and c.get("max_hp") is not None:
        return c.get("hp"), c.get("max_hp"), bool(c.get("dead"))
    return None, None, False


def hp_line(st, enc=None):
    """FB-58 'party_hp' strip line: current/max HP for every boarding-party member, leader first, tag-alongs omitted.
    'the hero 15/16 HP · Ally 17/17 · Ally 18/18'; a status word follows a downed member (down / dying / stable / dead)."""
    ids = list(active_ids(st))
    lead = lead_id(st)
    if lead in ids:
        ids.remove(lead); ids.insert(0, lead)
    parts = []
    for n, i in enumerate(ids):
        m = st["members"][i]
        hp, mx, dead = _vitals_for(i, m, enc)
        nm = _cfg_strip_names().get(i, m["name"])
        txt = f"{nm} {hp}/{mx}" if (hp is not None and mx is not None) else f"{nm} ?/?"
        if n == 0:
            txt += " HP"
        c = ((enc or {}).get("combatants") or {}).get(i) or {}
        if dead:
            txt += " dead"
        elif hp is not None and hp <= 0:
            txt += " stable" if c.get("stable") else (" dying" if c else " down")
        parts.append(txt)
    return " \u00b7 ".join(parts)
