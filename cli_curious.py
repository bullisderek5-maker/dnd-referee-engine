#!/usr/bin/env python3.11
"""cli_curious.py (DM Engine #8, the Curious Director, 2026-12-05): registers the Curious Director commands into cli.py (one guarded hook in
build_parser).  Uses the Phase 3 runner (cli_phase3.run: open the save, call the body, emit through cli_v2.out) so the save handling is the same.

  council <companion> [--situation ".."] [--kind K] [--player P]     W4: the companion's plan (player-safe plans; --dm adds the full read)
  council checkin <companion> [--player P]                            the companion asks "how am I doing?" (bond decides whether they ask)
  council answer <companion> --text ".." | --likes a,b --dislikes c   the player's answer: learned per companion per player, scaled by bond
  council took <companion> <style> [--worked yes|no]                  log which advice was taken and whether it worked
  curious status | beat | slot | stretch | probe | probe-result <type> bit|ignore | boredom | jolt | clever "<action>" | kit [--who] |
          lens [player] | report | session | mode off|observe|steer | mix K S W              (DM-only: add --dm)
  director-report                                                     W7 debrief (DM-only)
Everything is DM-only except the plans a companion speaks aloud.  Nothing here changes a die."""
import json

import curious_profile as CP


def _need_dm(a, what):
    if not getattr(a, "dm", False):
        raise PermissionError(f"{what} is DM-only: add --dm")


def _sid(a):
    return getattr(a, "scope", None) or CP.active_scope()


def _player(a, sid):
    if getattr(a, "player", None):
        return a.player.lower()
    import war_council as WC
    return WC._leader_player(sid)


# ------------------------------------------------------------------ council
def _council_body(g, a, prof, roller, dm):
    import war_council as WC
    sid = _sid(a)
    rest = list(a.rest or [])
    if not sid:
        raise ValueError("council needs an open campaign (campaign open <id>) or --scope <id>")
    if not rest:
        raise ValueError("council <companion> | council checkin|answer|took <companion> ...")
    sub = rest[0] if rest[0] in ("checkin", "answer", "took", "lean") else None
    who = rest[1] if sub and len(rest) > 1 else rest[0]
    player = _player(a, sid)
    if sub == "checkin":
        ident = WC.identity(sid, who, g, player=player)
        return {"summary": WC.checkin_line(ident), "bond": ident["bond"] if dm else None, "learned": WC.prefs_of(g, ident["id"], player) if dm else None}
    if sub == "answer":
        likes = [x for x in (a.likes or "").split(",") if x]
        dislikes = [x for x in (a.dislikes or "").split(",") if x]
        e = WC.record_feedback(g, sid, who, player, likes, dislikes, text=a.text)
        return {"summary": f"{who}: " + (", ".join(f"{k} {v[0]:+.2f}->{v[1]:+.2f}" for k, v in e["changes"].items()) or e.get("note", "no change")),
                "pref_change": e if dm else None}
    if sub == "took":
        style = rest[2] if len(rest) > 2 else None
        if not style:
            raise ValueError("council took <companion> <style> [--worked yes|no]")
        worked = None if a.worked is None else a.worked.lower() in ("yes", "y", "true", "1")
        e = WC.record_outcome(g, sid, who, style, True, worked, player)
        return {"summary": f"logged: {who}'s {style} plan taken" + ("" if worked is None else f", {'worked' if worked else 'failed'}"), "outcome": e}
    if sub == "lean":
        _need_dm(a, "council lean")
        return {"summary": "battle lean", "lean": WC.battle_lean(g, sid, who, player)}
    res = WC.consult(sid, who, a.situation or "", a.kind, g=g, roller=roller, player=player)
    WC.log_asked(g, res)
    spoken = [f"{i + 1}. {o['plan']}" + (" (they know you may refuse this one)" if o["refusable"] else "") for i, o in enumerate(res["options"])]
    out = {"summary": f"{res['name']} on the {res['situation']}: " + " | ".join(spoken), "advice": spoken,
           "note": "The players decide; the dice judge every attempt."}
    if dm:
        out["council_dm_only"] = res
    return out


def cmd_council(ctx, a):
    import cli_phase3 as C
    return C.run(ctx, "council", _council_body)


# ------------------------------------------------------------------ curious
def _curious_body(g, a, prof, roller, dm):
    import curious_director as CD
    sid = _sid(a)
    cp = CP.load(sid)
    rest = list(a.rest or ["status"])
    op = rest[0]
    _need_dm(a, f"curious {op}")
    player = _player(a, sid)
    if op == "status":
        return {"summary": "; ".join(CD.director_items(g, sid)) or "curious director off", "mode": CP.mode(cp), "mix": cp["mix"]}
    if op == "beat":
        import boredom as BO
        try:
            lvl = BO.score(BO.live_turns(40, sid), sid, cp)["level"]
        except Exception:
            lvl = None
        b = CD.beat(g, sid, roller, player, cp, boredom_level=lvl)
        return {"summary": f"{b['slot']} / {b['pillar']}: " + ((b["content"] or {}).get("brief") or ""), "beat": b, "boredom": lvl}
    if op == "slot":
        s = CD.slot(g, roller, cp, sid, player=player)
        return {"summary": f"next slot: {s['slot']} ({s['why']})", "slot": s}
    if op == "stretch":
        p = rest[1] if len(rest) > 1 else CD.pillar(g, roller, cp, sid)
        sc = CD.stretch_scene(sid, roller, player, p, g)
        return {"summary": (sc or {}).get("brief", "no underused abilities found"), "stretch": sc}
    if op == "probe":
        import probes as PR
        pr = PR.draw(g, sid, roller, player)
        return {"summary": f"probe ({pr['type']}): {pr['text']}", "probe": pr}
    if op == "probe-result":
        import probes as PR
        if len(rest) < 3:
            raise ValueError("curious probe-result <type> bit|ignore")
        r = PR.result(g, player, rest[1], rest[2].lower() in ("bit", "bite", "yes", "y"))
        return {"summary": f"{player}: {rest[1]} {r.get('bit', 0)}/{r.get('offered', 0)}"}
    if op == "boredom":
        import boredom as BO
        b = BO.score(BO.live_turns(40, sid), sid, cp)
        return {"summary": f"boredom {b['level']} ({b['score']})", "boredom": b}
    if op == "jolt":
        import boredom as BO
        j = BO.pick_jolt(g, sid, roller, cp)
        return {"summary": f"jolt ({j['kind']}): {j['text']}", "jolt": j}
    if op == "clever":
        import cleverness as CL, kit_index as KI
        txt = " ".join(rest[1:]) or (a.text or "")
        n = CL.novelty(txt, sid, a.kind or None, KI.build(sid, g))
        CL.record(g, n["score"], player, txt)
        return {"summary": f"novelty {n['score']}", "novelty": n}
    if op == "kit":
        import kit_index as KI
        idx = KI.build(sid, g)
        rows = KI.underused(idx, 15, a.who)
        return {"summary": f"{len(idx['kit'])} kit entries; least used shown", "underused": [f"{idx['members'][e['who']]['name']}: {e['name']} (used {e['uses']})" for e in rows],
                "members": {k: {x: v.get(x) for x in ("name", "kind", "owner", "class", "subclass", "level", "blend")} for k, v in idx["members"].items()}}
    if op == "lens":
        who = rest[1] if len(rest) > 1 else player
        return {"summary": f"{who} lens", "lens": CP.player_profile(who).get("lens") or {}}
    if op == "report":
        return {"summary": "Curious Director debrief", "report": CD.report(g, sid)}
    if op == "session":
        CD.new_session(g)
        import probes as PR
        PR.next_scene(g)
        return {"summary": "new session: pillar coverage reset"}
    if op in ("mode", "mix"):
        import settings as ST, common
        rp = ST.scope_table_path() if ST.scope_table_active() else ST.runtime_path()
        try:
            cur = json.load(open(rp, encoding="utf8"))
        except Exception:
            cur = {}
        if op == "mode":
            m = (rest[1] if len(rest) > 1 else "").lower()
            if m not in CP.MODES:
                raise ValueError("curious mode off|observe|steer")
            cur["curious_director"] = m
        else:
            if len(rest) != 4:
                raise ValueError("curious mix <known> <stretch> <wild>  (e.g. 25 45 30)")
            cur["director_mix"] = CP._norm_mix({"known": float(rest[1]), "stretch": float(rest[2]), "wild": float(rest[3])})
        common.atomic_write_json(rp, cur)
        return {"summary": f"{op} set", "settings_file": rp}
    raise ValueError("curious status|beat|slot|stretch|probe|probe-result|boredom|jolt|clever|kit|lens|report|session|mode|mix")


def cmd_curious(ctx, a):
    import cli_phase3 as C
    ro = (a.rest or ["status"])[0] in ("status", "boredom", "kit", "lens", "report", "mode", "mix")
    return C.run(ctx, "curious", _curious_body, write=not ro)


def cmd_report(ctx, a):
    import cli_phase3 as C
    a.rest = ["report"]
    return C.run(ctx, "director-report", _curious_body, write=False)


def register(sp, add, helpers=None):
    s = add("council", cmd_council, help="Curious Director #8 W4 WAR COUNCIL: ask a companion for the plan; checkin / answer / took (learning by bond)")
    s.add_argument("rest", nargs="*"); s.add_argument("--situation"); s.add_argument("--kind"); s.add_argument("--player")
    s.add_argument("--text"); s.add_argument("--likes"); s.add_argument("--dislikes"); s.add_argument("--worked"); s.add_argument("--scope")
    s = add("curious", cmd_curious, help="Curious Director #8 (DM-only): status|beat|slot|stretch|probe|probe-result|boredom|jolt|clever|kit|lens|report|session|mode|mix")
    s.add_argument("rest", nargs="*"); s.add_argument("--player"); s.add_argument("--who"); s.add_argument("--kind"); s.add_argument("--text"); s.add_argument("--scope")
    s = add("director-report", cmd_report, help="Curious Director #8 W7 debrief (DM-only)")
    s.add_argument("--player"); s.add_argument("--scope")
