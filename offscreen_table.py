#!/usr/bin/env python3.11
"""offscreen_table.py (Phase 3 #6, 2026-12-05, GENERAL, every campaign): THE OFF-SCREEN TABLE.  The world moves while the party isn't looking.

Generalises the idea of offscreen.py (FB-42: companions apart from the POV scene) to PROJECTS for any NPC, companion, faction or villain.  offscreen.py itself
is NOT touched and keeps running exactly as before from clock.py (it draws first; this module's hook runs later in the same time step), so the
companion off-screen agency is preserved byte for byte; `news` only READS its pending count.

  Project {id, owner, owner_kind, goal, kind, progress, needed, cost, obstacles[], place, visibility, clock, status, log}
  1 HOLD     companions, key NPCs, factions and villains hold projects (authored per campaign in phase3_profile.json offscreen_table.seeds;
             more with `offscreen-table add`).  Caps: max active overall and per owner.
  2 ADVANCE  every `cadence_days` of world time a LOGGED progress roll (data/tables/downtime_projects.json, kinds aligned with DMG 2024 downtime
             activities and bastion orders); a logged complication chance adds an obstacle (a setback of one roll).
  3 COMPLETE finished projects publish `project_completed` (the rumor economy carries it), tick the linked CAMPAIGN-LAYER conflict clock
             (DMG build area 5; big swings stay tied to campaign clocks) and leave NEWS at their place.
  4 DISCOVER `news <place>` (player-safe) tells the party what changed there since they last looked; the director surfaces the important ones.
Ticking is a STATE-CHANGING tick: the clock hook runs it only when the campaign's phase3.auto_tick is on (default off); `offscreen-table tick` by hand.
State: game['phase3']['offscreen_table'] = {seq, projects{id: p}, seeded, news_seen{place: t}}.
CLI: offscreen-table projects | tick [days] | add <owner> <kind> "<goal>" [--place P --clock C --kind-of npc|companion|faction|villain] | seed   (DM-only)
     news [place]   (player-safe)"""
import phase3profile as P3

SYS = "offscreen_table"
STATE_CHANGING_TICK = True


def T():
    return P3.table("downtime_projects")


def cfg(prof):
    return prof.get(SYS) or {}


def st(g):
    s = P3.state(g, SYS)
    s.setdefault("projects", {}); s.setdefault("seq", 0); s.setdefault("seeded", False); s.setdefault("news_seen", {})
    return s


def _active(g):
    return [p for p in st(g)["projects"].values() if p["status"] == "active"]


def add(g, owner, kind, goal, place=None, clock=None, owner_kind="npc", visibility="news", needed=None, prof=None, t=None):
    tb = T()
    if kind not in tb["kinds"]:
        raise ValueError(f"unknown project kind {kind!r}; one of {sorted(tb['kinds'])}")
    se = dict(tb["settings"]); se.update(cfg(prof or {}).get("settings") or {})
    if len(_active(g)) >= se["max_active"]:
        raise ValueError(f"the off-screen table is full ({se['max_active']} active projects)")
    if sum(1 for p in _active(g) if p["owner"] == owner) >= se["max_per_owner"]:
        raise ValueError(f"{owner} already holds {se['max_per_owner']} projects")
    s = st(g)
    pid = P3.next_id(s, "PRJ")
    t = P3.now(g) if t is None else t
    k = tb["kinds"][kind]
    p = {"id": pid, "owner": owner, "owner_kind": owner_kind, "goal": goal, "kind": kind, "progress": 0, "needed": int(needed or k["needed"]), "cost": k.get("cost"),
         "obstacles": [], "place": place, "visibility": visibility, "clock": clock, "status": "active", "started_t": t, "last_t": t, "log": [],
         "dmg_activity": k.get("dmg_activity"), "bastion_order": k.get("bastion_order")}
    s["projects"][pid] = p
    return p


def seed(g, prof=None):
    """The campaign's authored projects, once (companions, key NPCs, factions, villains)."""
    prof = prof or P3.load()
    s = st(g)
    if s["seeded"]:
        return []
    out = []
    for row in cfg(prof).get("seeds") or []:
        try:
            out.append(add(g, row["owner"], row["kind"], row["goal"], row.get("place"), row.get("clock"), row.get("owner_kind", "npc"), row.get("visibility", "news"), row.get("needed"), prof)["id"])
        except ValueError:
            continue
    s["seeded"] = True
    return out


def _complete(g, p, t, prof):
    p["status"] = "complete"; p["completed_t"] = t
    facts = [{"type": "PROJECT_COMPLETE", "dm_only": True, "id": p["id"], "owner": p["owner"], "goal": p["goal"]}]
    P3.publish(g, "project_completed", {"owner": p["owner"], "goal": p["goal"], "place": p.get("place"), "id": p["id"]}, prof=prof)
    if p.get("clock"):
        try:
            import campaign_layer as CL, dmgprofile as DP
            r = CL.tick(g, p["clock"], 1, DP.load(prof.get("scope")), why=f"off-screen project {p['id']} complete")
            facts.append({"type": "CAMPAIGN_CLOCK", "dm_only": True, **r})
        except Exception as e:
            facts.append({"type": "PHASE3_NOTE", "dm_only": True, "note": f"clock {p['clock']} not ticked: {e!r}"[:160]})
    return facts


def tick(g, roller, days=1.0, prof=None, t_end=None):
    """Advance every active project over `days` of world time (whole cadence steps only; partial steps carry over via last_t)."""
    prof = prof or P3.load()
    tb = T()
    se = dict(tb["settings"]); se.update(cfg(prof).get("settings") or {})
    t_end = P3.now(g) + float(days) * P3.DAY if t_end is None else t_end
    facts = []
    for p in sorted(_active(g), key=lambda x: x["id"]):
        k = tb["kinds"][p["kind"]]
        step = k["cadence_days"] * P3.DAY
        horizon = min(t_end, p["last_t"] + se["max_days_per_tick"] * P3.DAY)
        while p["status"] == "active" and p["last_t"] + step <= horizon:
            p["last_t"] += step
            gain = P3.roll_total(roller, k["progress"], f"off-screen {p['id']} {p['owner']} progress", who="offscreen_table")
            if P3.chance(roller, k["complication"], f"off-screen {p['id']} complication?", who="offscreen_table"):
                ob = P3.pick(roller, k["complications"], f"off-screen {p['id']} complication", who="offscreen_table")
                p["obstacles"].append({"t": p["last_t"], "what": ob}); gain = 0
                facts.append({"type": "PROJECT_SETBACK", "dm_only": True, "id": p["id"], "owner": p["owner"], "what": ob})
            p["progress"] = min(p["needed"], p["progress"] + gain)
            p["log"].append({"t": p["last_t"], "gain": gain, "progress": p["progress"]})
            p["log"] = p["log"][-30:]
            if p["progress"] >= p["needed"]:
                facts += _complete(g, p, p["last_t"], prof)
        if p["status"] == "active" and p["last_t"] < t_end - se["max_days_per_tick"] * P3.DAY:
            p["last_t"] = t_end - se["max_days_per_tick"] * P3.DAY          # a very long absence: the rest is lost time, not runaway change
    return facts


def on_time(g, t0, t1, roller=None, prof=None):
    if roller is None:
        return []
    prof = prof or P3.load()
    if not st(g)["seeded"]:
        seed(g, prof)
    return tick(g, roller, prof=prof, t_end=t1)


def news(g, place, prof=None, mark=True):
    """Player-safe: what changed at `place` since the party last looked (finished projects there with visibility news/player)."""
    prof = prof or P3.load()
    s = st(g)
    since = s["news_seen"].get(place, -1)
    tb = T()
    out = []
    for p in s["projects"].values():
        if p["status"] == "complete" and p.get("place") == place and p.get("visibility") in ("news", "player") and p["completed_t"] > since:
            txt = tb["kinds"][p["kind"]]["news"].replace("{owner}", (cfg(prof).get("names") or {}).get(p["owner"], p["owner"])).replace("{goal}", p["goal"])
            out.append({"id": p["id"], "line": txt})
    try:
        import offscreen
        if offscreen.gated():
            n = len(offscreen.pending(offscreen.load(create=False)))
            if n:
                out.append({"line": f"word of an absent friend: {n} thing(s) to hear about when you find them"})
    except Exception:
        pass
    if mark:
        s["news_seen"][place] = P3.now(g)
    return out


def director_items(g):
    out = []
    for p in (P3.peek_state(g, SYS).get("projects") or {}).values():
        if p.get("status") == "active" and (p["progress"] >= 0.75 * p["needed"] or p.get("owner_kind") == "villain"):
            out.append({"id": p["id"], "owner": p["owner"], "goal": p["goal"], "progress": f"{p['progress']}/{p['needed']}", "clock": p.get("clock")})
    return out


# ------------------------------------------------------------------ CLI
USAGE = ('offscreen-table projects | tick [days] | add <owner> <kind> "<goal>" [--place P --clock C --owner-kind npc|companion|faction|villain] | seed  (DM-only); '
         "news [place] (player-safe)")


def _body(g, a, prof, roller, dm):
    import cli_phase3 as C
    act, rest = (a.rest or ["projects"])[0], (a.rest or [])[1:]
    if act == "news":
        place = rest[0] if rest else (g.get("place") or (prof.get("rumors") or {}).get("default_place"))
        n = news(g, place, prof)
        return {"summary": f"{len(n)} piece(s) of news at {place}", "news": n}
    C.need_dm(dm, f"offscreen-table {act}")
    seed(g, prof)
    if act == "projects":
        return {"summary": f"{len(_active(g))} active project(s)", "projects": st(g)["projects"]}
    if act == "tick":
        f = tick(g, roller, float(rest[0]) if rest else 1.0, prof)
        return {"summary": f"{sum(1 for x in f if x['type'] == 'PROJECT_COMPLETE')} completed, {sum(1 for x in f if x['type'] == 'PROJECT_SETBACK')} setback(s)", "facts": f}
    if act == "add":
        p = add(g, rest[0], rest[1], " ".join(rest[2:]), a.place, a.clock, a.owner_kind or "npc", prof=prof)
        return {"summary": f"{p['id']}: {p['owner']} works on {p['goal']}", "project": p}
    if act == "seed":
        return {"summary": "seeded", "seeded": st(g)["seeded"]}
    raise ValueError("usage: " + USAGE)


def cmd(ctx, a):
    import cli_phase3 as C
    return C.run(ctx, "offscreen-table", _body)


def cmd_news(ctx, a):
    import cli_phase3 as C
    a.rest = ["news"] + list(a.rest or [])
    return C.run(ctx, "news", _body)


def register(add_):
    import cli_phase3 as C
    s = add_("offscreen-table", cmd, help="Phase 3 #6 the off-screen table (NPC, companion, faction and villain projects on world time): " + USAGE)
    s.add_argument("rest", nargs="*"); C.scope_arg(s)
    s.add_argument("--place"); s.add_argument("--clock"); s.add_argument("--owner-kind", dest="owner_kind")
    s = add_("news", cmd_news, help="Phase 3 #6: what changed at a place while the party was away (player-safe)")
    s.add_argument("rest", nargs="*"); C.scope_arg(s)
