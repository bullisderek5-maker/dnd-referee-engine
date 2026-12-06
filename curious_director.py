#!/usr/bin/env python3.11
"""curious_director.py (DM Engine #8, the Curious Director; GENERAL, every campaign): THE MIX GOVERNOR, TIER 2 STRETCH SCENES, PACING, THE DEBRIEF.

W3. Choosing the next beat (scene, hook or encounter):
  slot(g, roller)        known (25%) / stretch (45%) / wild (30%) by default (director_mix.json `mix`; table setting `director_mix`).
                         NEVER A FUNNEL: over the rolling `window`, a slot under its FLOOR is forced; `known` over its CEILING is excluded;
                         never `max_same_slot_run`+1 of the same slot in a row.  Otherwise a logged draw weighted by target x deficit.
  pillar(g, roller)      combat / social / exploration for the beat: never 3 in a row, and every session touches all three.
  beat(g, sid, roller, player)   the whole beat: slot + pillar + content:
     known    the player's top lens (their profile's comfort zone) in that pillar
     stretch  Tier 1 (the war council: a companion proposes the plan, see war_council.py) or Tier 2 (a scene designed around UNDERUSED
              abilities from the kit index, any party member, where fighting is the weakest answer, entered through the player's own
              doorway (campaign flavor `doorways` per player, e.g. a fight won by terrain, tricks or talk, or a wider solution space)).
              Every designed obstacle passes the cleverness check (3+ viable approaches, 2+ non-combat).
     wild     the world's agenda: a jolt / source system (bestiary rare tier, envelopes, fortune, adaptive opposition) via boredom's menu
  The boredom alarm overrides the slot: past `alarm` the next beat is a jolt.
W7. report(g, sid)       the debrief: what was tested, what each player bit on, the mix used, stretch abilities surfaced, council advice taken,
                         novelty trend.
director_items(g)        DM-only one-liners for director-status (only when the mode is not `off`).
STATE: game['curious']['governor'] = {history: [{slot, pillar, tier, player, t, forced}], session: {...}}"""
import json

import curious_profile as CP
import kit_index as KI

PILLARS = ("combat", "social", "exploration")


def _gov(g):
    return CP.state(g, "governor")


def shares(hist, window):
    h = hist[-window:]
    n = len(h) or 1
    return {s: round(sum(1 for x in h if x["slot"] == s) / n, 3) for s in CP.SLOTS}


def slot(g, roller, prof=None, sid=None, record=True, player=None, boredom_level=None):
    """-> {slot, forced, why, weights}.  Logged draw; the floors make the mix a promise, not a tendency."""
    prof = prof or CP.load(sid)
    mix, floor, ceil = prof["mix"], prof.get("mix_floor") or {}, prof.get("mix_ceiling") or {}
    W = int(prof.get("window", 20))
    run_max = int((prof.get("pacing") or {}).get("max_same_slot_run", 2))
    hist = (CP.peek(g, "governor").get("history") or [])
    sh = shares(hist, W)
    allowed = set(CP.SLOTS)
    last = [x["slot"] for x in hist[-run_max:]]
    if len(last) == run_max and len(set(last)) == 1:
        allowed.discard(last[0])
    for s, c in ceil.items():
        if len(hist) >= 5 and sh.get(s, 0) >= c:
            allowed.discard(s)
    forced, why = None, None
    if boredom_level == "alarm" and "wild" in allowed:
        forced, why = "wild", "boredom alarm: a jolt"
    elif len(hist) >= 5:
        under = sorted(((sh[s] - floor.get(s, 0), s) for s in allowed if sh[s] < floor.get(s, 0)))
        if under:
            forced, why = under[0][1], f"{under[0][1]} under its floor ({sh[under[0][1]]:.0%} < {floor[under[0][1]]:.0%})"
    if forced:
        pick, w = forced, {forced: 1}
    else:
        w = {s: round(mix[s] * max(0.2, 1 + (mix[s] - sh[s]) * 4), 4) for s in allowed}
        pick, _, _ = roller.draw(w, who="curious_director", context="beat slot (known/stretch/wild)")
        why = "weighted draw"
    rec = {"slot": pick, "forced": bool(forced), "why": why, "t": int((g or {}).get("t") or 0), "player": player}
    if record:
        st = _gov(g)
        st.setdefault("history", []).append(rec)
        del st["history"][:-400]
    return dict(rec, weights=w, shares_before=sh)


def pillar(g, roller, prof=None, sid=None, prefer=None):
    """Never 3 of the same pillar in a row; a pillar the session hasn't touched yet gets first call."""
    prof = prof or CP.load(sid)
    pac = prof.get("pacing") or {}
    hist = CP.peek(g, "governor").get("history") or []
    ses = (CP.peek(g, "governor").get("session") or {})
    seen = set(ses.get("pillars") or [])
    last = [x["pillar"] for x in hist if x.get("pillar")][-int(pac.get("max_same_pillar_run", 2)):]
    allowed = [p for p in PILLARS if not (len(last) == int(pac.get("max_same_pillar_run", 2)) and len(set(last)) == 1 and last[0] == p)]
    missing = [p for p in allowed if p not in seen]
    if prefer in allowed and (not missing or prefer in missing):
        return prefer
    if missing:
        w = {p: 1.0 for p in missing}
    else:
        w = {p: 1.0 for p in allowed}
    k, _, _ = roller.draw(w, who="curious_director", context="beat pillar")
    return k


def _note_pillar(g, p):
    st = _gov(g)
    if st.get("history"):
        st["history"][-1]["pillar"] = p
    ses = st.setdefault("session", {"pillars": []})
    if p not in ses["pillars"]:
        ses["pillars"].append(p)


def new_session(g):
    st = _gov(g)
    st["session"] = {"pillars": [], "t": int((g or {}).get("t") or 0)}
    return st["session"]


# ------------------------------------------------------------------ content
def known(sid, player, p):
    prof = CP.player_profile(player)
    ln = prof.get("lens") or {}
    topics = list((ln.get("topic_share") or {}).keys())
    return {"kind": "known", "player": player, "pillar": p, "lens": ln.get("comfort_zone") or topics[:2],
            "brief": f"Feed {player.title()}'s comfort zone in {'an' if p[0] in 'aeiou' else 'a'} {p} beat: " + ", ".join((ln.get("comfort_zone") or topics[:2]) or ["their favorite play"])}


FRAMES = {
    "combat": [("a fight on ground that hates the strong", "the enemy holds a position no straight charge can take"),
               ("a brawl where killing loses", "the crowd, the law or the prize is ruined if anyone dies")],
    "social": [("a room where the truth is the weapon", "everyone present is lying about one thing"),
               ("a deal with a clock", "the offer is only good until a bell rings")],
    "exploration": [("a place that answers questions", "a ruin, a wreck or a reef that rewards the right sense"),
                    ("a lock with no keyhole", "a mechanism, a beast or a tide that opens for the right trick")],
}


def stretch_scene(sid, roller, player, p, g=None, idx=None):
    """Tier 2: a problem built around 1-2 UNDERUSED abilities (any party member, companions included) where fighting is the weakest answer,
    entered through the player's doorway.  Passes the cleverness check (3+ approaches, 2+ non-combat)."""
    import cleverness as CL
    idx = idx or KI.build(sid, g)
    pool = [e for e in KI.underused(idx, n=24) if e["kind"] in ("spell", "cantrip", "feature", "form", "skill")]
    if not pool:
        return None
    w = {str(i): round(1.0 + 3.0 / (1 + e["uses"]), 3) for i, e in enumerate(pool)}
    a = pool[int(roller.draw(w, who="curious_director", context="stretch: featured ability")[0])]
    rest = [e for e in pool if e["who"] != a["who"]] or [e for e in pool if e is not a]
    w2 = {str(i): round(1.0 + 3.0 / (1 + e["uses"]), 3) for i, e in enumerate(rest)}
    b = rest[int(roller.draw(w2, who="curious_director", context="stretch: second ability")[0])] if rest else None
    fr = FRAMES[p][int(roller.draw({"0": 1, "1": 1}, who="curious_director", context="stretch frame")[0])]
    door = (CP.flavor(sid).get("doorways") or {}).get(player) or ("a fight won by terrain, tricks or talk" if player == "guest" else "a wider solution space")
    nm = lambda e: (idx["members"].get(e["who"]) or {}).get("name", e["who"]).split(" ")[0]
    approaches = [{"name": f"{nm(a)}: {KI._clean(a['name'])}", "pillar": "exploration" if "scout" in a["tags"] else "social" if set(a["tags"]) & {"social", "deceive"} else "exploration" if a["kind"] != "attack" else "combat", "who": a["who"], "ability": a["name"]}]
    if b:
        approaches.append({"name": f"{nm(b)}: {KI._clean(b['name'])}", "pillar": "social" if set(b["tags"]) & {"social", "deceive", "insight"} else "exploration", "who": b["who"], "ability": b["name"]})
    approaches.append({"name": "talk: someone here wants something the party can give", "pillar": "social"})
    approaches.append({"name": "force: possible, costly, and the worst answer", "pillar": "combat"})
    chk = CL.check(approaches, sid)
    return {"kind": "stretch", "tier": 2, "player": player, "pillar": p, "frame": fr[0], "premise": fr[1], "doorway": door,
            "featured": [{"who": e["who"], "name": nm(e), "ability": e["name"], "uses": e["uses"]} for e in (a, b) if e],
            "approaches": approaches, "cleverness": chk,
            "brief": f"{fr[0].capitalize()} ({fr[1]}), entered through {door}. Built so {nm(a)}'s {KI._clean(a['name'])}"
                     + (f" and {nm(b)}'s {KI._clean(b['name'])}" if b else "") + " shine; fighting is the weakest answer."}


def council_stretch(sid, roller, p, g=None, idx=None):
    """Tier 1: hand the moment to a companion's war council (the advisor is a logged draw over present driven companions)."""
    import war_council as WC
    idx = idx or KI.build(sid, g)
    comps = [m for m, pr in idx["members"].items() if pr.get("kind") == "companion" and pr.get("control") not in ("camp",) and pr.get("scene") != "camp"
             and any(e["who"] == m for e in idx["kit"])]
    if not comps:
        return None
    adv = roller.draw({c: 1 for c in sorted(comps)}, who="curious_director", context="stretch tier 1: advisor")[0]
    kind = {"combat": "combat", "social": "social", "exploration": "explore"}[p]
    res = WC.consult(sid, adv, kind=kind, g=g, roller=roller, idx=idx)
    return {"kind": "stretch", "tier": 1, "pillar": p, "advisor": adv, "council": res,
            "brief": f"Let {res['name']} propose the plan ({res['options'][0]['label'] if res['options'] else 'no option'}): " + (res["options"][0]["plan"] if res["options"] else "")}


def _blocked_pillar(g, prof):
    run = int((prof.get("pacing") or {}).get("max_same_pillar_run", 2))
    last = [x["pillar"] for x in (CP.peek(g, "governor").get("history") or []) if x.get("pillar")][-run:]
    return last[0] if len(last) == run and len(set(last)) == 1 else None


def wild(sid, roller, g=None, prof=None, prefer=None):
    import boredom as BO
    prof = prof or CP.load(sid)
    j = BO.pick_jolt(g if g is not None else {}, sid, roller, prof, record=g is not None, prefer_pillar=prefer,
                     blocked_pillar=_blocked_pillar(g or {}, prof))
    return {"kind": "wild", "pillar": j["pillar"], "jolt": j, "brief": f"The world moves: {j['text']}" + (f" [source {j['source']}: {j['source_status']}]" if j.get("source") else "")}


def beat(g, sid, roller, player=None, prof=None, boredom_level=None, idx=None):
    """W3 end to end -> {slot, pillar, content, ...}.  Writes the governor history (additive save state)."""
    prof = prof or CP.load(sid)
    player = player or _leader_player(sid)
    s = slot(g, roller, prof, sid, player=player, boredom_level=boredom_level)
    p = pillar(g, roller, prof, sid)
    if s["slot"] == "known":
        content = known(sid, player, p)
    elif s["slot"] == "stretch":
        tiers = prof.get("stretch_tiers") or {"tier1_council": 0.5, "tier2_scene": 0.5}
        tier = roller.draw(tiers, who="curious_director", context="stretch tier")[0]
        content = (council_stretch(sid, roller, p, g, idx) if tier == "tier1_council" else None) or stretch_scene(sid, roller, player, p, g, idx)
    else:
        content = wild(sid, roller, g, prof, prefer=p)
        p = content.get("pillar") or p
    _note_pillar(g, p)
    st = _gov(g)
    if st.get("history"):
        st["history"][-1]["tier"] = (content or {}).get("tier")
        if content and content.get("featured"):
            st.setdefault("surfaced", []).extend([[f["who"], f["ability"]] for f in content["featured"]])
            del st["surfaced"][:-200]
    return {"slot": s["slot"], "forced": s["forced"], "why": s["why"], "pillar": p, "player": player, "content": content, "dm_only": True}


def _leader_player(sid):
    lead = CP.leader(sid)
    return next((m["owner"] for m in CP.party(sid) if m["id"] == lead), None) or "host"


# ------------------------------------------------------------------ debrief + director-status
def report(g, sid=None):
    import cleverness as CL
    prof = CP.load(sid)
    gov = CP.peek(g, "governor")
    hist = gov.get("history") or []
    pr = CP.peek(g, "probes")
    council = CP.peek(g, "council")
    out = {"mode": CP.mode(prof), "mix_target": prof["mix"], "mix_used": shares(hist, len(hist) or 1) if hist else {}, "beats": len(hist),
           "forced": sum(1 for x in hist if x.get("forced")), "pillars_this_session": ((gov.get("session") or {}).get("pillars") or []),
           "stretch_abilities_surfaced": (gov.get("surfaced") or [])[-10:],
           "probes": {pl: {t: f"{r.get('bit', 0)}/{r.get('offered', 0)}" for t, r in rows.items()} for pl, rows in (pr.get("players") or {}).items()},
           "council_asked": sum(1 for e in council.get("log") or [] if e.get("kind") == "asked"),
           "council_taken": sum(1 for e in council.get("log") or [] if e.get("kind") == "outcome" and e.get("taken")),
           "council_worked": sum(1 for e in council.get("log") or [] if e.get("kind") == "outcome" and e.get("worked")),
           "companion_adaptations": (council.get("pref_log") or [])[-5:],
           "novelty": CL.trend(g), "jolts": (CP.peek(g, "jolts").get("log") or [])[-5:]}
    out["players"] = {p: (CP.player_profile(p).get("lens") or {}).get("comfort_zone") for p in ("host", "guest")}
    return out


def preview(g, sid=None, prof=None):
    """Read-only, no draw: the beat kind the governor would FORCE next (floor, run rule, boredom alarm) and the recent mix.  None unless the
    mode is `steer` (the director.py / planner.py seams call this)."""
    prof = prof or CP.load(sid)
    if not CP.steering(prof):
        return None
    hist = CP.peek(g, "governor").get("history") or []
    W = int(prof.get("window", 20))
    sh = shares(hist, W) if hist else {s: 0.0 for s in CP.SLOTS}
    floor = prof.get("mix_floor") or {}
    due = [s for s in CP.SLOTS if len(hist) >= 5 and sh[s] < floor.get(s, 0)]
    run_max = int((prof.get("pacing") or {}).get("max_same_slot_run", 2))
    last = [x["slot"] for x in hist[-run_max:]]
    blocked = last[0] if len(last) == run_max and len(set(last)) == 1 else None
    out = {"mode": "steer", "recent_mix": sh, "target": prof["mix"], "due": due, "blocked": blocked,
           "hint": "run `curious beat --dm` to draw the next beat (known / stretch / wild)"}
    try:
        import boredom as BO
        b = BO.score(BO.live_turns(40, sid), sid, prof)
        out["boredom"] = b["level"]
        if b["level"] == "alarm":
            out["hint"] = "boredom alarm: make the next beat a jolt (`curious beat --dm` forces wild)"
    except Exception:
        pass
    return out


def director_items(g=None, sid=None):
    try:
        prof = CP.load(sid)
        if CP.mode(prof) == "off":
            return []
        hist = CP.peek(g, "governor").get("history") or []
        sh = shares(hist, int(prof.get("window", 20))) if hist else {}
        line = f"curious director ({CP.mode(prof)}): mix target {int(prof['mix']['known'] * 100)}/{int(prof['mix']['stretch'] * 100)}/{int(prof['mix']['wild'] * 100)}"
        if sh:
            line += f", recent {int(sh['known'] * 100)}/{int(sh['stretch'] * 100)}/{int(sh['wild'] * 100)} over {min(len(hist), prof.get('window', 20))} beats"
        items = [line]
        try:
            import boredom as BO
            b = BO.score(BO.live_turns(40, sid), sid, prof)
            if b["level"] != "calm":
                items.append(f"boredom {b['level']} ({b['score']}): " + ", ".join(k for k, v in b["signals"].items() if not k.startswith("_") and v)
                             + ("; next beat should be a jolt (`curious beat`)" if b["level"] == "alarm" else "; drop a light probe (`curious probe`)"))
        except Exception:
            pass
        return items
    except Exception:
        return []
