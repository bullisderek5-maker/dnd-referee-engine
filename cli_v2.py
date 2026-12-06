#!/usr/bin/env python3.11
"""cli_v2.py: the v2 commands (creature/NPC/move databases, intent filter + OODA turn, time/weather/scenes, director, XP, activation, running log).
Registered into cli.py by `register(...)`.  Every command prints the usual JSON {ok, command, summary, facts, needs_ruling, ...}.
"""
import json, os, subprocess, sys, time, datetime

import common, dice, creatures as C, pc_records as P, npc, moves, mood as M, eventlog, clock, weather as W, scenes, director as D, xp as XP, route, budget
import campaign_builder as CB, game as G, features as F, intent, state as S, rules as R
import settings, transcript, beats, social, aftermath as AF

H = {}      # helpers injected by cli.py: emit, Ctx


def sess_of(ctx):
    s = getattr(ctx, "_sess", None)
    if s is None:
        s = G.Session(seed=ctx.args.seed, require_dice_mode=True)       # FB-27: the narrator's CLI refuses to activate / go until the dice mode is chosen
        ctx._sess = s
    return s


def out(ctx, command, res, **extra):
    try:
        ctx.st = sess_of(ctx).store.load()
    except Exception:
        ctx.st = {}
    res = dict(res)
    res.setdefault("facts", [])
    res.setdefault("summary", "")
    facts = res["facts"]
    if not ctx.args.dm:
        facts = [f for f in facts if not (isinstance(f, dict) and f.get("dm_only"))]
    res["facts"] = facts
    if getattr(ctx, "_dmg_ref", None) and getattr(ctx.args, "dm", False):      # dmgwire 2026-12-05: DMG page pointer, DM mode only
        res.setdefault("dmg_ref", ctx._dmg_ref)
    return H["emit"](ctx, command, res, extra or {k: v for k, v in res.items() if k not in ("ok", "summary", "facts", "dm")}, ok=res.get("ok", True))


def narrator(ctx, obj):
    return obj if ctx.args.dm else G.redact_for_narrator(obj)


# ---------------------------------------------------------------- creatures / NPCs / moves
def cmd_pc_import(ctx, a):
    s = sess_of(ctx)
    rec = P.build(a.name, a.level)
    sheet = P.sheet_for(a.name.split("@")[0])
    probs = P.verify_against_sheet(rec, sheet) if sheet else []
    if probs:
        return out(ctx, "pc-import", {"ok": False, "summary": f"{rec['id']}: record disagrees with the sheet: {probs}", "facts": []})
    exists = s.creatures.exists(rec["id"])
    if exists and not a.force:
        return out(ctx, "pc-import", {"ok": True, "summary": f"{rec['id']} already in the creature DB (use --force to overwrite)", "facts": []})
    s.creatures.save(rec)
    s.log("NPC", actor=rec["id"], data={"event": "pc-import", "source": rec["source"]})
    return out(ctx, "pc-import", {"ok": True, "summary": f"{rec['id']}: record {'overwritten' if exists else 'created'} from {rec['source']}; matches the printed sheet" if sheet else f"{rec['id']}: record created from {rec['source']}",
                                  "facts": [], "record": {"id": rec["id"], "hp": rec["stats"]["hp"]["max"], "ac": rec["stats"]["ac"], "attack": rec["attacks"][0]["bonus"] if rec["attacks"] else None}})


def cmd_pc_verify(ctx, a):
    s = sess_of(ctx)
    rec = s.creatures.get(a.name).d if s.creatures.exists(a.name) else P.build(a.name, a.level)
    sheet = P.sheet_for(a.name.split("@")[0]) or (P.sheet_for(rec["id"]) if rec["id"] in ("sample_a",) else None)
    probs = P.verify_against_sheet(rec, sheet) if sheet else ["(no printed-sheet source for this PC)"]
    return out(ctx, "pc-verify", {"ok": not probs, "summary": f"{rec['id']}: " + ("record and printed sheet agree" if not probs else "; ".join(probs)), "facts": []})


def cmd_creature_list(ctx, a):
    s = sess_of(ctx)
    rows = [{"id": c.id, "name": c.name, "role": c.role, "tier": c.d["tier"], "template": c.d["template"], "status": c.d["status"], "hp": (c.d["stats"] or {}).get("hp", {}).get("max")} for c in s.creatures.all(a.role)]
    return out(ctx, "creature-list", {"ok": True, "summary": f"{len(rows)} creatures", "facts": [], "creatures": rows})


def cmd_creature_show(ctx, a):
    s = sess_of(ctx)
    d = s.creatures.get(a.id).to_dict()
    if not ctx.args.dm:
        d["agenda"] = {"attitude_to_party": d["agenda"].get("attitude_to_party")}
        d.pop("dm_only", None); d.pop("triggers", None); d["mood"] = {}
        if d["role"] != "pc" and d.get("stats"):
            d["stats"] = {"size": d["stats"]["size"]}; d["attacks"] = []
    return out(ctx, "creature-show", {"ok": True, "summary": f"{d['name']} ({d['role']})", "facts": [], "creature": d})


def cmd_npc_create(ctx, a):
    s = sess_of(ctx)
    with s.mutate("npc-create") as st:
        g = s.game(st)
        c = npc.create(s.creatures, a.name, template=a.template, tier=a.tier, agenda=a.agenda, attitude=a.attitude, location=a.location, lean=a.lean, secret=a.secret, role=a.role, culture=a.culture,
                       session=g.get("session"), first_seen=clock.date_of(g["t"])["label"])
        s.log("NPC", actor=c.id, data={"event": "create", "tier": a.tier, "template": a.template, "lean": c.d["mood"]["lean"]})
    return out(ctx, "npc-create", {"ok": True, "summary": f"{c.name} created ({a.tier}, template {a.template}, mood lean {c.d['mood']['lean']:+d})", "facts": [{"type": "NPC_CREATED", "id": c.id, "name": c.name, "tier": a.tier}], "id": c.id})


def cmd_npc_hydrate(ctx, a):
    s = sess_of(ctx)
    cr, fresh = npc.hydrate(s.creatures, a.id)
    s.log("NPC", actor=cr.id, data={"event": "hydrate", "fresh": fresh})
    st = cr.d["stats"]
    return out(ctx, "npc-hydrate", {"ok": True, "summary": f"{cr.name}: {'hydrated now' if fresh else 'already hydrated (stored, never re-rolled)'}; HP {st['hp']['max']}, AC {st['ac']}", "facts": []})


def cmd_npc_promote(ctx, a):
    s = sess_of(ctx)
    path, cr = npc.promote(s.creatures, a.id, cls=a.cls, level=a.level, player=a.player, as_pc=not a.companion)
    s.log("NPC", actor=cr.id, data={"event": "promote", "cls": a.cls, "level": a.level, "module": path})
    return out(ctx, "npc-promote", {"ok": True, "summary": f"{cr.name} promoted to a character data module ({a.cls} {a.level}): {path}", "facts": [], "module": path})


def cmd_moves(ctx, a):
    rows = moves.search(a.query, kinds=a.kind.split(",") if a.kind else None) if a.query else list(moves.all_moves().values())
    rows = [{"id": m["id"], "name": m["name"], "kind": m["kind"], "action": m["action_type"], "source": m["source"], "verified": m["verified"]} for m in rows]
    return out(ctx, "moves", {"ok": True, "summary": f"{len(rows)} moves", "facts": [], "moves": rows[:a.limit]})


def cmd_move_show(ctx, a):
    m = moves.get(a.id)
    return out(ctx, "move-show", {"ok": True, "summary": f"{m['name']} [{m['source_tier']}, {'verified' if m['verified'] else 'UNVERIFIED'}]", "facts": [], "move": m})


def cmd_mood_show(ctx, a):
    s = sess_of(ctx)
    st = s.store.load()
    c = (st.get("encounter") or {}).get("combatants", {}).get(a.id)
    if c and c.get("mood"):
        return out(ctx, "mood-show", {"ok": True, "summary": f"{c['name']}: {c['mood']['current']} (baseline {c['mood']['baseline']})", "facts": [], "mood": c["mood"]} if ctx.args.dm else {"ok": True, "summary": "(mood is DM-only; pass --dm)", "facts": []})
    rec = s.creatures.get(a.id).d
    return out(ctx, "mood-show", {"ok": True, "summary": f"{rec['name']}: ambient {G.ambient_band(rec)}, lean {rec['mood'].get('lean')}" if ctx.args.dm else "(mood is DM-only; pass --dm)", "facts": []})


def cmd_mood_event(ctx, a):
    s = sess_of(ctx)
    with s.mutate("mood-event") as st:
        c = st["encounter"]["combatants"][a.id]
        if not c.get("mood"):
            return out(ctx, "mood-event", {"ok": False, "summary": f"{a.id} has no mood yet (rolled at initiative)", "facts": []})
        f = M.apply_shift(s.roller, c, a.event)
        s.log("MOOD", actor=a.id, data=f or {"event": a.event}, dm=True)
    return out(ctx, "mood-event", {"ok": True, "summary": "mood event resolved" + (f": {f['from']} -> {f['to']}" if f else ""), "facts": [f] if f else []})


# ---------------------------------------------------------------- intent / turn / actions
def cmd_intent_parse(ctx, a):
    s = sess_of(ctx)
    p = s.intent_parse(a.text, a.actor)
    return out(ctx, "intent-parse", {"ok": True, "summary": (f"top: {p['candidates'][0]['move']} ({p['candidates'][0]['confidence']})" if p["candidates"] else "no rule trigger: roleplay"), "facts": [], "parsed": p})


def cmd_turn(ctx, a):
    s = sess_of(ctx)
    res = s.turn(a.text, a.actor, move=a.move, target=a.target, tier=a.tier, official=a.official, raw_dc=a.dc, kind=a.kind, d20=a.d20, spell=a.spell, option=a.option, time_cost=a.time,
                 roleplay=a.roleplay, clue=a.clue, attack=a.attack, reckless=a.reckless, push=a.push, mode=a.mode, xp_tag=a.xp_tag, dmg=a.dmg, hew=a.hew,
                 words=a.words, stun=a.stun, harm=a.harm)
    extra = {k: v for k, v in res.items() if k in ("parsed", "situation", "tags", "triggers")}
    if not ctx.args.dm:
        res["facts"] = res.get("narrator_facts", res["facts"]) if res.get("narrator_facts") is not None else res["facts"]
        extra.pop("triggers", None)
    return out(ctx, "turn", {"ok": res["ok"], "summary": res["summary"], "facts": res["facts"], **extra})


def _groups_arg(txt, flat_ok=True):
    """FB-20: 'a,b' = one face/value per strike or die; ':' joins the faces of ONE strike (Advantage pair, crit dice): '15:8,12' -> [[15, 8], [12]]. Empty slot = none."""
    if txt is None:
        return None
    out = []
    for part in str(txt).split(","):
        part = part.strip()
        out.append([int(x) for x in part.split(":")] if part else None)
    return out


def cmd_rule_coin(ctx, a):
    """FB-21: rule-conflict coin flip. `rule-coin <topic>` flips (logged d2) for ONE action; `--rule-pick a|b` overrides; `rule-coin list` shows the table."""
    import ruleconflict
    if a.topic == "list":
        return out(ctx, "rule-coin", {"ok": True, "summary": "rule-conflict topics", "facts": [], "topics": ruleconflict.table()})
    s = sess_of(ctx)
    with s.mutate("rule-coin") as st:
        g = s.game(st)
        rules = s.rules(st)
        try:
            rc = ruleconflict.resolve(rules.r, a.topic, who=a.actor or "table", pick=a.rule_pick, force_coin=True)
        except KeyError as e:
            return out(ctx, "rule-coin", {"ok": False, "summary": str(e), "facts": []})
    return out(ctx, "rule-coin", {"ok": True, "summary": f"{rc['tag']} -> {rc['option']}", "facts": [rc["fact"]], "winner": rc["winner"], "tag": rc["tag"]})


def cmd_house_rule(ctx, a):
    """FB-20: per-character table house rules (OFF by default), stored in table_settings.json. Rules: pc_d20_nat1_reroll."""
    if a.rule not in HOUSE_RULES:
        return out(ctx, "house-rule", {"ok": False, "summary": f"unknown house rule {a.rule!r}; known: {list(HOUSE_RULES)}", "facts": []})
    lst = settings.set_house_rule(a.character, a.rule, on=(a.state == "on"))
    return out(ctx, "house-rule", {"ok": True, "summary": f"{a.character}: house rules now {lst}", "facts": [], "settings": settings.load()})


HOUSE_RULES = {"pc_d20_nat1_reroll": "a natural 1 on the character's attack d20 may be rerolled once; the player rolls the new die (--d20-reroll N). Table opt-in; the DM decides."}


def cmd_use_move(ctx, a):
    s = sess_of(ctx)
    with s.mutate("use-move") as st:
        g = s.game(st); enc = s.ensure_encounter(st, g)
        rules = s.rules(st)
        c = s.subject(st, g, enc, a.actor)
        import moves as _mv
        is_flurry = _mv.get(a.move).get("engine") == "flurry"
        if is_flurry and not a.heal_target and not getattr(a, "no_heal", False):             # FB-143 (opt-in combat_flow): offer the free Hand of Healing swap before the strikes
            try:
                import combatflow as _CF
                _of = _CF.flurry_offer(rules, c)
                if _of:
                    return out(ctx, "use-move", {"ok": False, "blocked": True, "facts": [_of], "summary": _of["text"]})
            except Exception:
                pass
        if is_flurry:
            d20_ = _groups_arg(a.d20); dmg_ = _groups_arg(a.dmg); rr_ = _groups_arg(a.d20_reroll)
            rr_ = [x[0] if x else None for x in rr_] if rr_ else None
        else:
            d20_ = [int(x) for x in a.d20.split(",")] if a.d20 else None
            dmg_ = [int(x) for x in a.dmg.split(",")] if a.dmg else None
            rr_ = int(a.d20_reroll) if a.d20_reroll else None
        res = F.use_move(rules, c, a.move, target=a.target, option=a.option, d20=d20_, dmg=dmg_, d20_reroll=rr_, harm_dmg=[int(x) for x in a.harm_dmg.split(",")] if a.harm_dmg else None,
                         heal_target=a.heal_target, heal_dmg=[int(x) for x in a.heal_dmg.split(",")] if a.heal_dmg else None, push=a.push, reckless=a.reckless,
                         attack=a.attack, hew=a.hew, stun=bool(a.stun or "stun" in (a.option or "")), harm=bool(a.harm or "harm" in (a.option or "")),
                         nonlethal=bool(getattr(a, "nonlethal", False)), lethal=bool(getattr(a, "lethal", False)))          # FB-164: knock-out passes through to every strike
        for f in res.get("facts", []):
            s.log("ACT", actor=a.actor, data={k: v for k, v in f.items() if k != "type"} | {"ft": f.get("type")})
        s.log("FACT", actor=a.actor, data={"facts": G.redact_for_narrator(res.get("facts", []))})
    return out(ctx, "use-move", res)


def cmd_wield(ctx, a):
    s = sess_of(ctx)
    with s.mutate("wield") as st:
        g = s.game(st); enc = s.ensure_encounter(st, g)
        c = enc["combatants"][a.actor]
        if a.weapon.lower() in ("none", "stow"):
            F.set_held(c, [])
            held = "nothing (hands free)"
        else:
            atk = next((x for x in c["attacks"] if x["name"].lower() == a.weapon.lower()), None)
            if not atk:
                return out(ctx, "wield", {"ok": False, "summary": f"{a.actor} has no weapon {a.weapon!r}", "facts": []})
            F.set_held(c, [atk]); held = atk["name"]
        b = F.spend(s.rules(st), c, "free", f"wield {held}") if c.get("strict_economy") else None
        if b:
            return out(ctx, "wield", F.fail(c, b))
    return out(ctx, "wield", {"ok": True, "summary": f"{a.actor} now holds {held}", "facts": [{"type": "wield", "who": a.actor, "holding": held}]})


def cmd_rest(ctx, a):
    s = sess_of(ctx)
    try:                                                    # FB-47: the rest engine (scope demo_harbor ONLY; the mountain campaign never reaches it)
        import rest as RE
        if RE.gated():
            return RE.run_rest(ctx, s, a, out)
    except ImportError:
        pass
    with s.mutate("rest") as st:
        g = s.game(st); enc = s.ensure_encounter(st, g)
        res = s.do_rest(st, g, enc, a.kind, a.time)
        s.log("FACT", data={"facts": G.redact_for_narrator(res["facts"])[:10]})
    return out(ctx, "rest", res)


def cmd_encounter_end(ctx, a):
    s = sess_of(ctx)
    res = s.encounter_end()
    return out(ctx, "encounter-end", res, log_files=res.get("log_files"))


# ---------------------------------------------------------------- world: time / weather / scene / director / xp / route
def cmd_advance_time(ctx, a):
    s = sess_of(ctx)
    res = s.advance_time(a.amount, a.why)
    try:                                                    # FB-47: sleeping through advance-time can be interrupted too (sea scope only)
        import rest as RE
        if RE.gated():
            import clock as _ck
            res["facts"] = list(res.get("facts", [])) + RE.sleep_hook(s, _ck.parse_amount(a.amount) if isinstance(a.amount, str) else int(a.amount), a.why)
    except Exception:
        pass
    return out(ctx, "advance-time", res)


def cmd_time(ctx, a):
    s = sess_of(ctx)
    st, g = s.peek()
    d = clock.date_of(g["t"])
    w = (g.get("weather") or {}).get("today")
    fc = (g.get("weather") or {}).get("forecast", [])
    wd = g.get("wander") or {}
    every = wd.get("check_every_s") or wd.get("interval_s") or 3600
    nxt_sched = min([e["at"] for e in g.get("schedule", []) if not e.get("fired")] or [None], key=lambda x: (x is None, x))
    started = g.get("scene_started_t", g["t"])
    status = {"type": "TIME_STATUS", "now": d["label"], "campaign_day": clock.campaign_day(g["t"], g), "world_time": clock.world_time_words(d["hour"], d["minute"]), "elapsed_in_scene_s": g["t"] - started, "elapsed_in_scene": f"{(g['t'] - started) // 3600}h {((g['t'] - started) % 3600) // 60}m {(g['t'] - started) % 60}s",
              "next_check_due_s_dm_only": every - int(wd.get("acc", 0)), "check_every_s_dm_only": every,
              "next_scheduled_event_dm_only": clock.date_of(nxt_sched)["label"] if nxt_sched else None}
    status["now_world"] = clock.dm_label(g["t"])                                         # 2026-12-02: the world year for the DM (internal label unchanged)
    res = {"ok": True, "summary": clock.dm_label(g["t"]), "facts": [{"type": "TIME", **{k: d[k] for k in ("label", "part", "weekday", "season", "moon")}}, status], "weather_today": narrator(ctx, W.sentence_facts(w)) if w else None}
    if ctx.args.dm:
        res["forecast"] = [f["state"] for f in fc]
    return out(ctx, "time", res)


def cmd_captains_log(ctx, a):
    """FB-62: captains-log add "<text>" [--place P] | show | stamp.  Stamps come from the WORLD clock (Day N | date | world-time words | place)."""
    import campday
    s = sess_of(ctx)
    st, g = s.peek()
    if a.action == "stamp":
        return out(ctx, "captains-log", {"ok": True, "summary": clock.stamp(g, place=a.place), "facts": []})
    if a.action == "show":
        p = campday.log_path()
        return out(ctx, "captains-log", {"ok": True, "summary": f"{p}", "facts": [], "text": open(p, encoding="utf8").read() if os.path.exists(p) else ""})
    if not a.text:
        return out(ctx, "captains-log", {"ok": False, "summary": "captains-log add needs the entry text (what the captain knew AT THIS MOMENT)", "facts": []})
    entry = campday.add_entry(g, a.text, a.place)
    return out(ctx, "captains-log", {"ok": True, "summary": "logged: " + entry.strip().splitlines()[0], "facts": []})


def cmd_scene(ctx, a):
    s = sess_of(ctx)
    if a.kind == "captive":
        if not a.npc:
            return out(ctx, "scene", {"ok": False, "summary": "scene captive --npc <npc id or surrendered combatant id>", "facts": []})
        return out(ctx, "scene", s.captive_scene(a.npc, place=a.place))
    res = s.scene(a.kind, place=a.place, force_level=a.level)
    res = dict(res)
    if not ctx.args.dm:
        res.pop("scene", None)
    return out(ctx, "scene", res)


def cmd_schedule_add(ctx, a):
    s = sess_of(ctx)
    with s.mutate("schedule-add") as st:
        g = s.game(st)
        ev = clock.schedule(g, g["t"] + clock.parse_amount(a.after), a.id, text=a.text, flag=a.flag, visibility=getattr(a, "visibility", "dm_only") or "dm_only")
    when = clock.date_of(ev["at"])["label"]
    if ev["visibility"] == "player":
        return out(ctx, "schedule-add", {"ok": True, "summary": f"scheduled '{a.id}' for {when}", "facts": []})
    return out(ctx, "schedule-add", {"ok": True, "summary": f"scheduled '{a.id}' (DM-only; never announce or count down, FB-152)", "facts": [{"type": "SCHEDULED", "id": a.id, "at": when, "dm_only": True}]})


def cmd_director(ctx, a):
    s = sess_of(ctx)
    st, g = s.peek()
    sp = s.spine(g)
    if not sp:
        return out(ctx, "director-status", {"ok": False, "summary": "no spine loaded (activate a campaign)", "facts": []})
    dr = D.Director(sp, g, s.roller)
    val, parts = dr.drift()
    res = {"ok": True, "summary": f"drift {val} ({dr.band(val)})", "facts": [], "drift": val, "parts": parts, "band": dr.band(val), "heading": g["director"]["heading"][-5:]}
    try:
        import allies as _al
        _rec = _al.recurrence(g.get("place") or g.get("location") or "")
        if _rec: res["ally_recurrence"] = _rec
        _due = _al.due()
        if _due: res["ally_debts"] = _due
    except Exception:
        pass
    try:                                    # FB-82: pairing crises (top priority), even pairings, romantic interest, suitor conflicts (advisory; no-op without affinity.json)
        import resonance as _rz
        _pi = _rz.director_hook()
        if _pi: res["pairing_beats"] = _pi
    except Exception:
        pass
    try:                                    # Phase 3 (2026-12-05): envelopes due, owed fortune, contracts, rumors, planar pressure, adaptation, item heat, offscreen projects, ecology (advisory, DM-only)
        import phase3_hooks as _p3h
        _p3 = _p3h.director_items(g)
        if _p3: res["phase3"] = _p3
    except Exception:
        pass
    try:                                    # Curious Director #8 (2026-12-05): mix governor status + boredom watch/alarm (advisory, DM-only; [] when mode is off)
        import curious_director as _cdir
        _cd = _cdir.director_items(g)
        if _cd: res["curious"] = _cd
    except Exception:
        pass
    try:                                    # FB-90: quest pyramid advisory (read-only; [] unless this scope has quest_graph.json). The engine suggests, the player decides.
        import quests as _qs
        _qh = _qs.director_hook(g, st)
        if _qh: res["quest_hooks"] = _qh
    except Exception:
        pass
    if not ctx.args.dm:
        res = {"ok": True, "summary": "(director state is DM-only; pass --dm)", "facts": []}
    return out(ctx, "director-status", res)


def cmd_pivot_respond(ctx, a):
    s = sess_of(ctx)
    with s.mutate("pivot-respond") as st:
        g = s.game(st)
        dr = D.Director(s.spine(g), g, s.roller, log=lambda k, **kw: s.log(k, **kw))
        res = dr.respond(a.id, a.response == "followed")
    return out(ctx, "pivot-respond", {"ok": True, "summary": f"pivot {a.id} {a.response}", "facts": [res]})


def cmd_route(ctx, a):
    s = sess_of(ctx)
    st, g = s.peek()
    try:
        sp = s.spine(g)
    except Exception:
        sp = None
    import campday, scope as _SC                                  # FB-62: no spine -> graceful; primary campaigns print DM-only nav from the pack's sailing legs
    if not sp:
        try:
            ev = os.path.join(os.path.dirname(_SC.state_path()), "events")
        except Exception:
            ev = None
        nav = campday.nav_status(g, ev)
        return out(ctx, "route", {"ok": nav["ok"], "summary": nav["summary"], "facts": [], "route": nav["route"], "dm_only": True})
    cast_ids = {n["id"] for n in (CB.load(g["campaign"], s.campaigns_root)["cast"] or {}).get("npcs", [])}
    res = route.build_status(sp, g.get("checkpoint", 1), cast_ids)
    return out(ctx, "route", {"ok": res["lookahead_ok"], "summary": f"checkpoint {g.get('checkpoint', 1)}: look-ahead {res['board']}", "facts": [], "route": res})


def cmd_checkpoint(ctx, a):
    s = sess_of(ctx)
    with s.mutate("checkpoint") as st:
        g = s.game(st); sp = s.spine(g)
        if a.n:
            g["checkpoint"] = a.n
        cp = s.current_checkpoint(g)
        facts = [{"type": "CHECKPOINT", "n": cp["n"], "name": cp["name"], "setting": cp["setting"]}]
        dr = D.Director(sp, g, s.roller, log=lambda k, **kw: s.log(k, **kw)); dr.store = s.creatures
        val, _ = dr.drift()
        if a.gate:
            facts.append(route.resolve_gate(cp, g, s.roller, {"part": clock.date_of(g["t"])["part"], "drift": val}))
        if a.event:
            facts.append(route.pick_event(cp, s.roller))
        if a.enemies:
            size = max(2, min(5, len(g.get("party", [])) or 2))
            pl = route.plan_encounter(cp, s.party_level(g), size, s.roller)
            facts.append({"type": "ENEMY_PLAN", "plan_dm_only": pl})
        dr.new_scene(node=cp["node"])
        s.log("SCENE", data={"checkpoint": cp["id"]})
    return out(ctx, "checkpoint", {"ok": True, "summary": f"checkpoint {cp['n']}: {cp['name']}", "facts": facts})


def cmd_xp_award(ctx, a):
    s = sess_of(ctx)
    return out(ctx, "xp-award", s.xp_award(a.source, tier=a.tier, tag=a.tag, note=a.note, base_xp=a.base, skill=a.skill))


def cmd_xp_status(ctx, a):
    s = sess_of(ctx)
    st, g = s.peek()
    led = g.get("xp") or XP.new_ledger(s.party_level(g))
    lvl = s.party_level(g)
    return out(ctx, "xp-status", {"ok": True, "summary": f"party XP {led['xp']} (level {XP.level_for_xp(led['xp'])}); {XP.xp_needed_for_next(lvl)} to the next level", "facts": [], "ledger": {"xp": led["xp"], "by_source": led["by_source"], "mix": XP.mix(led)},
                                  "tiers": {t: XP.tier_xp(lvl, t) for t in XP.config()["tiers"]}})


# ---------------------------------------------------------------- activation
def cmd_activate(ctx, a):
    s = sess_of(ctx)
    if a.new:
        name, new = a.new, True
    else:
        name, new = a.campaign, False
    if not name:
        return out(ctx, "activate", {"ok": False, "summary": "activate <campaign> | activate --new <name>", "facts": []})
    pressure = None if a.pressure is None else (a.pressure == "on")
    try:
        r = s.activate(name, party=a.party, new=new, template=a.template, seed_world=True, pressure=pressure, make_report=True, open_pdf=not a.no_open, want_pdf=not a.no_pdf,
                       dice=a.dice, dice_mode=a.dice_mode)
    except ValueError as e:                                              # bad --dice / --dice-mode value
        return out(ctx, "activate", {"ok": False, "summary": str(e), "facts": []})
    if r.get("needs") == "dice_mode":
        return out(ctx, "activate", {"ok": False, "summary": r["summary"], "facts": [{"type": "ASK_DICE_MODE", "question": r["question"],
                  "how": "re-run activate with --dice player (dice mode) | --dice engine (no-dice mode) | --dice-mode id=player,id2=engine"},
                  {"type": "ASK_SHEET_MODE", "question": __import__("sheetmode").QUESTION, "how": "then: sheet-mode all on (no-sheet, hints) | sheet-mode all off (sheet in hand) | sheet-mode pc on"}], "board": [], "text": r["text"], "question": r["question"]})
    ctx.store = S.Store()                                                # FB-33: the activation may have switched the campaign scope
    try:
        eventlog.attach(ctx.store.events())
    except Exception:
        pass
    rep = r.get("report") or {}
    return out(ctx, "activate", {"ok": r["ok"], "summary": r["summary"] + (f"; report {rep.get('md')}" if rep else ""), "facts": [], "board": r["items"], "text": r["text"],
                                  "report_md": rep.get("md"), "report_pdf": rep.get("pdf")})


def cmd_dice_mode(ctx, a):
    """FB-27: view / switch the dice mode (player = dice mode, engine = no-dice mode), per character or for everyone."""
    s = sess_of(ctx)
    try:
        r = s.set_dice_mode(dice=a.dice, pairs=a.dice_mode, reason=a.reason or "")
    except ValueError as e:
        r = {"ok": False, "summary": str(e), "facts": []}
    return out(ctx, "dice-mode", r)


def cmd_sheet_mode(ctx, a):
    """FB-75: view / switch SHEET MODE per character or for everyone.  `on` = NO-SHEET mode (hints shown), `off` = sheet in hand (no hints)."""
    import sheetmode
    who, state = a.who, a.state
    if who and who.lower() in ("on", "off", "status", "sheet", "no-sheet", "nosheet") and not state:
        who, state = "all", who
    state = (state or "status").lower()
    s = sess_of(ctx)
    try:
        r = sheetmode.set_mode(s, who or "all", None if state == "status" else state, reason=a.reason or "")
    except ValueError as e:
        r = {"ok": False, "summary": str(e), "facts": []}
    return out(ctx, "sheet-mode", r)


def cmd_sheet_hint(ctx, a):
    """FB-75: DM-narrator tool.  One-line tracker + every currently legal move (by Action / Bonus / Reaction / Movement / Free) from the character's real sheet.  Read-only."""
    import sheetmode
    try:
        r = sheetmode.available_moves(a.char)
    except ValueError as e:
        return out(ctx, "sheet-hint", {"ok": False, "summary": str(e), "facts": []})
    return out(ctx, "sheet-hint", {"ok": True, "summary": r["tracker"], "facts": [], "tracker": r["tracker"], "mode": r["mode"], "in_combat": r["in_combat"],
                                   "legal_moves": r["legal_moves"], "categories": r.get("categories"), "rules": r["rules"], "lines": r["text"],
                                   "narrator_note": "hint line (one short sentence) allowed ONLY when mode is no-sheet; pick from legal_moves, never invent"})


def cmd_board(ctx, a):
    s = sess_of(ctx)
    r = s.status()
    return out(ctx, "status", {"ok": r.get("ok", False), "summary": r["summary"], "facts": [], "board": r.get("items"), "text": r.get("text")})


def cmd_go(ctx, a):
    return out(ctx, "go", sess_of(ctx).go())


def cmd_deactivate(ctx, a):
    return out(ctx, "deactivate", sess_of(ctx).deactivate())


def cmd_selftest(ctx, a):
    import report as RP
    ev = RP.evidence()
    st = RP.run_tests(RP.code_hash(ev), force=True)
    return out(ctx, "selftest", {"ok": st["ok"], "summary": f"{st['count']} tests {'OK' if st['ok'] else 'FAILED'} in {st['seconds']}s (code hash {st['code_hash']})", "facts": [], "tail": st.get("tail")})


def cmd_audit_rules(ctx, a):
    import audit_rules
    res = audit_rules.run(write=True)
    return out(ctx, "audit-rules", {"ok": True, "summary": f"{res['scenarios']} scenarios; {res['works']} work; {res['gaps']} NEEDS_DM_RULING gap kinds; report {res['path']}", "facts": [], "report": res["path"]})


# ---------------------------------------------------------------- running log
def cmd_events(ctx, a):
    s = sess_of(ctx)
    ev = s.events
    act = a.action
    if act == "verify":
        ok, msg = ev.verify()
        return out(ctx, "events", {"ok": ok, "summary": msg, "facts": []})
    if act == "tail":
        rows = ev.tail(a.last, narrator=not ctx.args.dm)
        return out(ctx, "events", {"ok": True, "summary": f"{len(rows)} events", "facts": [], "events": rows})
    if act == "query":
        rows = ev.query(actor=a.actor, kind=a.kind, encounter=a.encounter, text=a.text, narrator=not ctx.args.dm, last=a.last)
        return out(ctx, "events", {"ok": True, "summary": f"{len(rows)} events", "facts": [], "events": rows})
    if act == "summary":
        if a.encounter:
            md = ev.encounter_summary(a.encounter, narrator=not ctx.args.dm)
        else:
            md = ev.recap(narrator=not ctx.args.dm)
        return out(ctx, "events", {"ok": True, "summary": md, "facts": []})
    if act == "rotate":
        gz = ev.rotate()
        return out(ctx, "events", {"ok": bool(gz), "summary": f"session rotated to warm storage: {gz}", "facts": []})
    if act == "export":
        jp, mp = ev.export_encounter(a.encounter or ev.encounter_ids()[-1])
        return out(ctx, "events", {"ok": True, "summary": f"wrote {jp} and {mp}", "facts": []})
    if act == "snapshot":
        st = s.store.load()
        b = ev.snapshot(st)
        return out(ctx, "events", {"ok": True, "summary": f"snapshot {b['d']['file']}", "facts": []})
    if act == "replay":
        st = ev.replay(upto=a.upto)
        live = s.store.load()
        same = st == live if a.upto is None else None
        return out(ctx, "events", {"ok": True, "summary": f"replayed from the event log: {'EQUALS the live state' if same else 'differs from the live state' if same is False else 'state at event %s' % a.upto}", "facts": [], "equal": same})
    if act == "undo":
        st = ev.undo()
        if st is None:
            return out(ctx, "events", {"ok": False, "summary": "nothing to undo", "facts": []})
        s.store.save(st)
        return out(ctx, "events", {"ok": True, "summary": "last state change rolled back via the event log (snapshot + replay); the log keeps the history", "facts": []})
    return out(ctx, "events", {"ok": False, "summary": f"unknown action {act}", "facts": []})


def cmd_replay(ctx, a):
    a.action = "replay"; a.last = 20; a.actor = a.kind = a.encounter = a.text = None
    return cmd_events(ctx, a)


def cmd_snapshot(ctx, a):
    a.action = "snapshot"; a.last = 20; a.actor = a.kind = a.encounter = a.text = a.upto = None
    res = cmd_events(ctx, a)
    try:                                         # v2.1 (J4, L): a snapshot refreshes the transcript and the chat log
        import chatlog
        s = sess_of(ctx)
        transcript.write(s); chatlog.write(s)
    except Exception:
        pass
    return res


def cmd_travel(ctx, a):
    return out(ctx, "travel", sess_of(ctx).travel(a.miles, a.pace, a.terrain))


def cmd_chat_logs(ctx, a):
    import chatlog
    s = sess_of(ctx)
    p = chatlog.write(s, dm=bool(ctx.args.dm))
    return out(ctx, "chat-logs", {"ok": True, "summary": f"chat log rebuilt from the event log: {p}", "facts": [], "path": p, "lines": len(open(p, encoding="utf8").read().splitlines())})


# ---------------------------------------------------------------- v2.1 commands
def cmd_plan_set(ctx, a):
    return out(ctx, "plan-set", sess_of(ctx).plan_set(a.text, a.actor))


def cmd_plan_show(ctx, a):
    return out(ctx, "plan-show", sess_of(ctx).plan_show())


def cmd_plan_next(ctx, a):
    s = sess_of(ctx)
    res = s.plan_next(confirm=a.confirm, actor=a.actor, move=a.move, target=a.target, tier=a.tier, d20=a.d20, option=a.option, words=a.words, roleplay=a.roleplay)
    extra = {k: v for k, v in res.items() if k in ("parsed", "situation", "tags", "triggers")}
    if not ctx.args.dm and res.get("narrator_facts") is not None:
        res["facts"] = res["narrator_facts"]; extra.pop("triggers", None)
    return out(ctx, "plan-next", {"ok": res.get("ok", True), "summary": res.get("summary", ""), "facts": res.get("facts", []), **extra})


def cmd_plan_cancel(ctx, a):
    return out(ctx, "plan-cancel", sess_of(ctx).plan_cancel(a.reason))


def cmd_loot_options(ctx, a):
    return out(ctx, "loot-options", sess_of(ctx).loot_options(area=a.area))


def _actor_default(s, actor):
    if actor:
        return actor
    st, g = s.peek()
    return (g.get("party") or ["sample_a"])[0]


def cmd_search(ctx, a):
    s = sess_of(ctx)
    return out(ctx, "search", s.search(_actor_default(s, a.actor), a.target, time_amt=a.time, skill=a.skill, tier=a.tier, d20=a.d20, area=a.area))


def cmd_read(ctx, a):
    s = sess_of(ctx)
    return out(ctx, "read", s.read(a.actor, a.npc, skill=a.skill, tier=a.tier, d20=a.d20))


def cmd_say(ctx, a):
    s = sess_of(ctx)
    words = a.words if a.words is not None else a.text
    return out(ctx, "say", s.say(a.actor, a.npc, words or "", skill=a.skill, tier=a.tier, d20=a.d20, no_quirk=a.no_quirk))


def cmd_npc_from_combatant(ctx, a):
    s = sess_of(ctx)
    return out(ctx, "npc-from-combatant", s.npc_from_combatant(a.id, name=a.name, culture=a.culture, template=a.template, bound=a.bound))


def cmd_npc_join(ctx, a):
    import ally
    return out(ctx, "npc-join", ally.join(sess_of(ctx), a.id, side=a.side, controller=a.controller, pos=a.pos, weapon=a.weapon))


def cmd_transcript(ctx, a):
    s = sess_of(ctx)
    if a.action == "add":
        if not a.text or not a.who:
            return out(ctx, "transcript", {"ok": False, "summary": "transcript add --who player|narrator --text \"...\"", "facts": []})
        try:
            f = transcript.add(s, a.who, a.text, beat=a.beat, actor=a.actor, source=getattr(a, "source", None), ref=getattr(a, "ref", None))
        except ValueError as e:
            return out(ctx, "transcript", {"ok": False, "summary": str(e), "facts": []})
        return out(ctx, "transcript", {"ok": True, "summary": f"{a.who} text stored verbatim ({f['words']} words)" + (f" [{f['prov'].replace('NARRATOR:', '')}]" if f.get("prov") else "") + (" - OVER the 110-word limit" if f.get("over_limit") else ""), "facts": [f]})
    if a.action == "show":
        lines = transcript.show(s, a.last)
        return out(ctx, "transcript", {"ok": True, "summary": f"last {len(lines)} transcript entries", "facts": [], "entries": lines})
    p = transcript.write(s)
    return out(ctx, "transcript", {"ok": True, "summary": f"transcript rebuilt from the log: {p}", "facts": [], "path": p})


def cmd_npc_act(ctx, a):
    import npc_act
    s = sess_of(ctx)
    if getattr(a, "combat", False):
        return out(ctx, "npc-act", npc_act.combat_turn(s, a.npc, a.situation or "", order=a.order, threatened=True if a.intimidated else None, execute=not a.no_execute, end_turn=a.end_turn))
    if a.opportunity:
        return out(ctx, "npc-act", npc_act.opportunity(s, a.npc, a.opportunity, bonds=a.bonds, watched=a.watched))
    return out(ctx, "npc-act", npc_act.act(s, a.npc, a.situation or "", exit_ft=a.exit_ft, watched=a.watched, intimidated=True if a.intimidated else None, acts=a.act or (), noticed=getattr(a, "noticed", False)))


def cmd_plan_ahead(ctx, a):
    """FB-18.3: DM-only lookahead.  Output is DM view; the staged buffer lives in game.next_phase (sealed)."""
    import planner
    s = sess_of(ctx)
    with s.mutate("plan-ahead") as st:
        g = s.game(st)
        f = planner.plan(s.roller, st, g, force=a.force, enter=a.enter, anchor=a.anchor)
    return out(ctx, "plan-ahead", {"ok": f["status"] != "error", "summary": f"plan-ahead {f['status']}" + (": " + "; ".join(f["missing"]) if f.get("missing") else " (sealed, DM only)"), "facts": [f]})


def cmd_narrate_tag(ctx, a):
    """FB-17: log narration with its provenance: improv (touched no engine state) or --engine <ref> (restates an engine result)."""
    s = sess_of(ctx)
    _dg = None
    try:                                                                      # B9 (FB-140): narrator guard (opt-in; warns, or REFUSES with destinations.enforce)
        import destinations as _DS
        if _DS.enabled():
            _dg = _DS.guard(_DS.load(), a.text)
            if _DS.enforcing() and not _dg["ok"]:
                return out(ctx, "narrate-tag", {"ok": False, "summary": "REFUSED (FB-140): names place(s) the player does not know: " + ", ".join(_dg["violations"]) + "; ask the player or register the place first", "facts": [{"type": "DESTINATION_GUARD", "dm_only": True, **_dg}]})
    except Exception:
        _dg = None
    try:
        f = transcript.add(s, "narrator", a.text, beat=a.beat, actor=a.actor, source="engine" if a.engine else "narrator", ref=a.engine)
    except ValueError as e:
        return out(ctx, "narrate-tag", {"ok": False, "summary": str(e), "facts": []})
    tag = {"src": "improv", "short": "improv", "long": "NARRATOR:improv"} if not a.engine else {"src": "engine", "short": a.engine, "long": "ENGINE:" + a.engine}
    return out(ctx, "narrate-tag", {"ok": True, "summary": f"narration stored [{tag['short']}] ({f['words']} words)" + (" - OVER the 110-word limit" if f.get("over_limit") else ""),
                                    "facts": [{"type": "NARRATION_TAG", "words": f["words"], "prov": f["prov"], "prov_tag": tag}] + ([{"type": "DESTINATION_GUARD", "dm_only": True, **_dg}] if _dg and not _dg["ok"] else [])})


def cmd_fatigue(ctx, a):
    """FB-64: circadian fatigue and environment comfort (standalone fatigue.py CLI; read-only unless a write verb is used)."""
    import fatigue, io, contextlib
    import scope as _sc                                                       # 20261104: never let another campaign touch the sea fatigue state
    _sid = _sc.active()
    if _sid and not fatigue.gated(_sid):
        return out(ctx, "fatigue", {"ok": False, "summary": f"fatigue is not enabled for campaign {_sid!r} (the standalone tool reads and WRITES the sea game's state; turn the module on in the campaign cfg first)", "facts": [], "needs_ruling": []})
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fatigue.main(list(a.rest))
    return out(ctx, "fatigue", {"ok": True, "summary": buf.getvalue().strip()[:1500], "facts": [], "text": buf.getvalue()})


def cmd_supplies(ctx, a):
    """FB-73: ship supplies that follow the real headcount; add/spend rations with an audit log (status|add|add-days|use|guest)."""
    import supplies
    sess = sess_of(ctx); verb = (a.rest or ["status"])[0]; rest = a.rest[1:] if a.rest else []
    with sess.mutate("supplies") as st:
        g = sess.game(st)
        if verb == "status":
            res = supplies.status(g)
        elif verb == "add":
            res = supplies.add(g, int(rest[0]), " ".join(rest[1:]) or "income")
        elif verb == "add-days":
            hc = supplies.sync(g); res = supplies.add(g, round(float(rest[0]) * hc), " ".join(rest[1:]) or "income")
        elif verb == "use":
            res = supplies.use(g, int(rest[0]), " ".join(rest[1:]) or "spend")
        elif verb == "guest":
            res = supplies.guest(g, rest[0], rest[1])
        elif verb == "sync":                       # A2: re-derive the headcount from the live roster
            supplies.sync(g); res = supplies.status(g)
        elif verb == "exclude" and len(rest) >= 2:   # A2: caged / abandoned / absent people do not eat
            res = supplies.not_eating(g, rest[0], rest[1])
        else:
            res = {"error": "usage: supplies status|sync|add N why|add-days N why|use N why|guest add|remove NAME|exclude add|remove NAME"}
    return out(ctx, "supplies", {"ok": "error" not in res, "summary": f"supplies: {res.get('ship_days')} ship-days of food ({res.get('rations_person_days')} person-days, headcount {res.get('headcount')})" if "error" not in res else res["error"], "facts": [{"type": "SUPPLIES", **res}]})


def cmd_shift(ctx, a):
    """FB-101/102 (DM-ONLY): a shifter companion's involuntary shapechange clock. `shift status` | `shift want <species>` (a voluntary shift: PASS = that species, FAIL = random) | `shift fear <delta> [why]` | `shift near|far` (the anchor, Sample Monk, is near or far)."""
    import shiftclock
    sess = sess_of(ctx); verb = (a.rest or ["status"])[0]; rest = a.rest[1:] if a.rest else []
    cfg = shiftclock.load_cfg()
    if not cfg:
        return out(ctx, "shift", {"ok": False, "summary": "no shapechanger in this scope", "facts": []})
    with sess.mutate("shift") as st:
        g = sess.game(st)
        if verb == "status":
            res = {"status": shiftclock.status(g, cfg)}; fact = {"type": "SHIFT_STATUS", "dm_only": True, **res["status"]}
        elif verb == "want":
            res = shiftclock.control(g, " ".join(rest), sess.roller, in_combat=bool((st.get("encounter") or {}).get("active")), cfg=cfg)
            fact = res.get("fact") or {"type": "SHIFT_CONTROL", "dm_only": True, "error": res.get("error")}
        elif verb == "fear":
            fact = shiftclock.fear_event(g, int(rest[0]), " ".join(rest[1:]) or "event", cfg); res = {"ok": True}
        elif verb in ("near", "far"):
            shiftclock.ensure(g, cfg)["anchor_near"] = (verb == "near"); fact = {"type": "SHIFT_STATUS", "dm_only": True, "anchor_near": verb == "near"}; res = {"ok": True}
        else:
            fact = {"type": "SHIFT_STATUS", "dm_only": True, "error": "usage: shift status|want <species>|fear <delta> [why]|near|far"}; res = {"ok": False}
    return out(ctx, "shift", {"ok": bool(res.get("ok", True)), "summary": "shift (DM-only): " + json.dumps({k: v for k, v in fact.items() if k not in ("type", "dm_only")})[:300], "facts": [fact]})


def cmd_spellprep(ctx, a):
    """FB-101 (DM-ONLY): a shifter companion's random spell preparation with earned mastery. `spellprep status` | `spellprep use <spell>` | `spellprep rest` (after a long rest) | `spellprep levelup`."""
    import spellprep
    sess = sess_of(ctx); verb = (a.rest or ["status"])[0]; rest = a.rest[1:] if a.rest else []
    cfg = spellprep.load_cfg()
    if not cfg:
        return out(ctx, "spellprep", {"ok": False, "summary": "no random wizard in this scope", "facts": []})
    with sess.mutate("spellprep") as st:
        g = sess.game(st)
        if verb == "status":
            res = {"ok": True, **spellprep.status(g, cfg)}
        elif verb == "use":
            res = {"ok": True, **spellprep.use(g, spellprep.canonical(" ".join(rest)))}
        elif verb == "rest":                                                       # FB-162: manual catch-up = the full rotation (prepared + cantrips)
            r = spellprep.after_long_rest(g, sess.roller) or {}
            res = {"ok": bool(r), "prepared": r.get("prepared"), "cantrips": r.get("cantrips")}
        elif verb == "levelup":
            res = spellprep.levelup(sess.roller, cfg)
        else:
            res = {"ok": False, "error": "usage: spellprep status|use <spell>|rest|levelup"}
    return out(ctx, "spellprep", {"ok": bool(res.get("ok")), "summary": "spellprep (DM-only): " + json.dumps({k: v for k, v in res.items() if k != "ok"})[:400], "facts": [{"type": "SPELLPREP", "dm_only": True, **res}]})


def cmd_wildcast(ctx, a):
    """FB-165 (DM-ONLY, all campaigns): the wild caster's casting gate. `wildcast "<intent>" [--purpose a,b] [--flavor a,b] [--shape a,b] [--slots 1:4,2:3]`.
    Mastered match -> direct; else d20 vs d20 tug-of-war (ties reroll): WIN = number-line #1 closest to the intent, LOSE = random. Then run `cast` normally."""
    import spellprep, wildcast
    sess = sess_of(ctx)
    cfg = spellprep.load_cfg()
    if not cfg:
        return out(ctx, "wildcast", {"ok": False, "summary": "no wild caster in this scope", "facts": []})
    sp = lambda v: [x for x in (v or "").split(",") if x.strip()]
    with sess.mutate("wildcast") as st:
        g = sess.game(st)
        who = spellprep.caster_id(cfg)
        slots, src = (wildcast.parse_slots(a.slots), "--slots") if a.slots else wildcast.caster_slots(st, who, cfg.get("creature_path"))
        kit = cfg["kit"]
        tr = wildcast.attempt(" ".join(a.intent), kit, slots, sess.roller, who=who, purpose=sp(a.purpose), flavor=sp(a.flavor), shape=sp(a.shape),
                              mastered=list(kit.get("mastered", [])) + list(kit.get("cantrips_mastered", [])), threshold=a.threshold,
                              d20=[int(x) for x in sp(a.d20)] or None)
        tr["slot_source"] = src
        wildcast.remember(g, tr)
    summ = (f"wildcast (DM-only): {tr.get('outcome')} -> {tr['cast']['spell']} (#{tr['cast']['rank_on_line']} of {tr['castable_count']})" if tr.get("ok") else "wildcast: " + tr.get("error", "failed"))
    return out(ctx, "wildcast", {"ok": bool(tr.get("ok")), "summary": summ, "facts": [tr]})


def cmd_pursuit(ctx, a):
    """FB-104 (DM-ONLY): fled creatures. `pursuit list` | `pursuit chase <id> [--mod N]` (tracking check; a find generates its lair and exits) | `pursuit lair <id>` | `pursuit tick` (no-op; the clock ticks it)."""
    import pursuit
    sess = sess_of(ctx); verb = (a.rest or ["list"])[0]; rest = a.rest[1:] if a.rest else []
    with sess.mutate("pursuit") as st:
        g = sess.game(st)
        if verb == "list":
            res = {"ok": True, "fled": pursuit.listing(g)}
        elif verb == "chase" and rest:
            mod = int(rest[rest.index("--mod") + 1]) if "--mod" in rest else 0
            res = pursuit.chase(g, rest[0], sess.roller, mod)
        elif verb == "lair" and rest:
            res = pursuit.lair(g, rest[0], sess.roller)
        elif verb == "exits" and rest:
            mod = int(rest[rest.index("--mod") + 1]) if "--mod" in rest else 0
            res = pursuit.search_exits(g, rest[0], sess.roller, mod, current_draught=("--draught" in rest))
        else:
            res = {"ok": False, "error": "usage: pursuit list|chase <id> [--mod N]|lair <id>"}
    return out(ctx, "pursuit", {"ok": bool(res.get("ok")), "summary": "pursuit (DM-only): " + json.dumps({k: v for k, v in res.items() if k != "ok"})[:420], "facts": [{"type": "PURSUIT", "dm_only": True, **res}]})


def cmd_company(ctx, a):
    """FB-78/100: the company ladder. `company list [--dm]` | `company add <id> <name> <tier> [role]` | `company met <id>` | `company conference <id>` | `company promote <id> [--force]` | `company demote <id>` | `company leave <id>` | `company quarters`. Player view lists only people already met."""
    import company
    sess = sess_of(ctx); verb = (a.rest or ["list"])[0]; rest = a.rest[1:] if a.rest else []
    dm = bool(ctx.args.dm)
    d = company.load(); res = {"ok": True}
    try:
        if verb == "list":
            res = {"ok": True, "members": company.listing(d, dm)}
        elif verb == "add":
            m = company.add(d, rest[0], rest[1], rest[2], " ".join(rest[3:]), met=True); company.save(d); res = {"ok": True, "member": m["name"], "tier": m["tier"]}
        elif verb == "met":
            d["members"][rest[0]]["met"] = True; company.save(d); res = {"ok": True}
        elif verb == "conference":
            d["members"][rest[0]]["join_conference_held"] = True; company.save(d); res = {"ok": True}
        elif verb == "promote":
            res = company.promote(d, rest[0], " ".join(x for x in rest[1:] if x != "--force"), "--force" in rest); company.save(d)
        elif verb == "demote":
            res = company.demote(d, rest[0], " ".join(rest[1:])); company.save(d)
        elif verb == "leave":
            res = company.leave(d, rest[0], " ".join(rest[1:])); company.save(d)
        elif verb == "quarters":
            res = company.quarters(d, dm)
        else:
            res = {"ok": False, "error": "usage: company list|add|met|conference|promote|demote|leave|quarters"}
    except (KeyError, IndexError, ValueError) as e:
        res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return out(ctx, "company", {"ok": bool(res.get("ok")), "summary": "company: " + json.dumps({k: v for k, v in res.items() if k != "ok"})[:420], "facts": [{"type": "COMPANY", **res}]})


def cmd_effects(ctx, a):
    """FB-76: timed spell/ability effects on the WORLD clock.  `effects list [target]` | `effects add <target> <effect> [--duration '8 hours'] [--caster ID] [--note T] [--concentration] [--dm-only]` | `effects end <id|effect> [target]`.
    They survive new-encounter / encounter-end / travel / rests, show in `status`, and end by themselves when advance-time / travel / rests / combat rounds carry the clock past them."""
    import statusfx as SX
    s = sess_of(ctx); verb = (a.rest or ["list"])[0]; rest = list(a.rest[1:]) if a.rest else []
    if verb == "list":
        st, g = s.peek()
        who = None
        if rest:
            try:
                who = s.rules(st).c(rest[0])["id"] if st.get("encounter") else rest[0]
            except Exception:
                who = rest[0]
        rows = SX.timed_view(st, bool(ctx.args.dm), who)
        lines = SX.timed_lines(st, bool(ctx.args.dm), who)
        return out(ctx, "effects", {"ok": True, "summary": "\n".join(lines) or "no timed effects running", "facts": [{"type": "TIMED_EFFECTS", "effects": rows, "now": clock.date_of(g["t"])["label"]}], "effects": rows})
    if verb == "add":
        if len(rest) < 2:
            return out(ctx, "effects", {"ok": False, "summary": "usage: effects add <target> <effect> [--duration '8 hours'] [--caster ID] [--note T] [--concentration] [--dm-only]", "facts": []})
        with s.mutate("effects") as st:
            g = s.game(st); enc = s.ensure_encounter(st, g); rules = s.rules(st)
            c = rules.c(rest[0])
            caster = rules.c(a.caster)["id"] if a.caster else c["id"]
            r = SX.timed_add(st, c["id"], " ".join(rest[1:]), caster=caster, source="effects add", duration=a.duration, concentration=True if a.concentration else None, note=a.note, dm_only=a.dm_only)
            for f in r["facts"]:
                s.log("ACT", actor=c["id"], data={k: v for k, v in f.items() if k != "type"} | {"ft": f.get("type")}, dm=bool(f.get("dm_only")))
        fl = [f for f in r["facts"] if f.get("type") in ("EFFECT_STARTED", "EFFECT_REFRESHED")]
        return out(ctx, "effects", {"ok": r["ok"], "summary": (f"{fl[0]['name']} on {fl[0]['who_name']}: {fl[0]['duration']}" + (f", ends {fl[0]['ends_at']}" if fl[0].get("ends_at") else "")) if fl else (r.get("why") or ""), "facts": r["facts"]})
    if verb == "end":
        if not rest:
            return out(ctx, "effects", {"ok": False, "summary": "usage: effects end <id|effect> [target]", "facts": []})
        with s.mutate("effects") as st:
            g = s.game(st); tgt = None
            if len(rest) > 1:
                enc = s.ensure_encounter(st, g); tgt = s.rules(st).c(rest[1])["id"]
            r = SX.timed_end(st, rest[0], target=tgt, why="ended by the DM")
            for f in r["facts"]:
                s.log("ACT", actor=f.get("who"), data={k: v for k, v in f.items() if k != "type"} | {"ft": f.get("type")}, dm=bool(f.get("dm_only")))
        return out(ctx, "effects", {"ok": r["ok"], "summary": f"ended {r['ended']} effect(s)" if r["ok"] else r["why"], "facts": r["facts"]})
    return out(ctx, "effects", {"ok": False, "summary": "usage: effects list [target] | add <target> <effect> [--duration ..] | end <id|effect> [target]", "facts": []})


def cmd_wild_shape(ctx, a):
    """FB-76: `wild-shape end <druid>` | `wild-shape status <druid>` | `wild-shape start <druid> <Form>` (the same as `use-move <druid> wild_shape --option ...`)."""
    s = sess_of(ctx)
    with s.mutate("wild-shape") as st:
        g = s.game(st); enc = s.ensure_encounter(st, g)
        rules = s.rules(st)
        c = s.subject(st, g, enc, a.actor)
        res = F.use_move(rules, c, "wild_shape", option={"end": "end", "status": "status", "start": a.form}[a.action])
        for f in res.get("facts", []):
            s.log("ACT", actor=a.actor, data={k: v for k, v in f.items() if k != "type"} | {"ft": f.get("type")})
        s.log("FACT", actor=a.actor, data={"facts": G.redact_for_narrator(res.get("facts", []))})
    return out(ctx, "wild-shape", res)


def cmd_lore(ctx, a):
    """FB-87: LORE LOCK. list | show <id> | add <id> --fact "..." [--provisional] | confirm <id> <n> --by owner | check "<text>" | seed.  Narrate deities/patrons ONLY from lore/<id>.md. check is DM-only advisory."""
    import lore
    r = lore.dispatch(a.action, a.target, a.value, sid=getattr(a, "scope", None), fact=getattr(a, "fact", None), confirm=getattr(a, "confirm", False), by=getattr(a, "by", None))
    if a.action == "check":
        r = dict(r, dm_only=True)
    print(json.dumps(dict(r, command="lore", facts=[], needs_ruling=[]), ensure_ascii=False, default=str))
    return 0 if r.get("ok") else 2


def cmd_subclass(ctx, a):
    """FB-87: subclass progression for the four ACTIVE characters (player-safe). list | show <character>."""
    import subclass
    r = subclass.dispatch(a.action, a.target)
    print(json.dumps(dict(r, command="subclass", facts=[], needs_ruling=[]), ensure_ascii=False, default=str))
    return 0 if r.get("ok") else 2


def cmd_crew_orders(ctx, a):
    """FB-73: crew orders memory (add|close|list|due)."""
    import crew_orders as co
    rest = list(a.rest); verb = rest.pop(0) if rest else "list"
    if verb == "add":
        o = co.add(rest[0], rest[1].split(","), " ".join(rest[2:]), world_label=sess_of(ctx).peek()[1].get("label", "") if False else "")
        res = {"order": o}
    elif verb == "close":
        tone = rest[1] if len(rest) > 1 and rest[1] in ("good", "bad", "neutral") else "neutral"
        txt = rest[2:] if tone != "neutral" or (len(rest) > 1 and rest[1] == "neutral") else rest[1:]
        res = {"order": co.close(rest[0], " ".join(txt), tone)}
    elif verb == "due":
        res = {"orders": co.due()}
    else:
        res = {"orders": co.load()["orders"]}
    return out(ctx, "crew-orders", {"ok": True, "summary": f"crew orders: {len(res.get('orders', [res.get('order')]))} shown", "facts": [{"type": "CREW_ORDERS", "dm_only": True, **res}]})


def cmd_allies(ctx, a):
    """FB-77: recurring allies and creature companions (list|show|add|log|bond|call|status|mode|promote|retire|promise|pay|due|capacity)."""
    import allies, clock
    label, hours, hc = "", None, None
    try:
        st, g = sess_of(ctx).peek(); label = clock.date_of(g["t"])["label"]; hours = g["t"] / 3600.0
        import supplies; hc = supplies.headcount(g)
    except Exception:
        pass
    r = allies.run(a.rest, dm=bool(ctx.args.dm), label=label, hours=hours, headcount=hc)
    return out(ctx, "allies", {"ok": r["ok"], "summary": r["summary"], "facts": [{"type": "ALLIES", "data": r["data"]}]})


def cmd_resume_brief(ctx, a):
    """FB-60: print the DM-only scene-rebuild brief (real-time away gap); `ack` clears the flag after the narrator delivered the rebuild."""
    import resumegap
    if a.action == "ack":
        done = resumegap.ack()
        return out(ctx, "resume-brief", {"ok": True, "summary": "rebuild flag cleared; back to short beats" if done else "no rebuild flag was pending", "facts": [], "acked": done})
    text, flag = resumegap.brief(n_chat=a.n)
    facts = []
    try:                                                                      # FB-151: a resumed game left in 'normal' mode charges no beat time
        import timecost
        pf = timecost.paused_fact(sess_of(ctx).peek()[0])
        if pf:
            facts.append(pf); text = (text or "") + "\n\nCLOCK PAUSED: " + pf["note"]
    except Exception:
        pass
    summ = (resumegap.banner(flag) if flag else "no rebuild pending") + (" | CLOCK PAUSED: run `go` before playing" if facts else "")
    try:                                         # FB-170: lead the resume brief with the campaign codename
        import scope
        cn = scope.codename()
        if cn:
            summ = f"[{cn}] " + summ
            if text:
                text = f"=== {cn} ===\n" + text
    except Exception:
        pass
    return out(ctx, "resume-brief", {"ok": True, "summary": summ, "facts": facts, "pending": bool(flag), "away": (flag or {}).get("away"), "brief_dm_only": text, "text": text})


def cmd_quests(ctx, a):
    """FB-90: layered quest architecture. `quests journal` is PLAYER-SAFE; every other action is DM-only (pass --dm): due|next|why <id>|show <id>|mark|count|flag|approve|sweep|check|canon|arc-new|status."""
    import quests
    st, g = {}, {}
    try:
        st, g = sess_of(ctx).peek()
    except Exception:
        pass
    opts = {k: getattr(a, k, None) for k in ("note", "player_note", "choice", "by", "talking", "at", "scene", "met", "found", "main_node")}
    opts.update(asked=bool(getattr(a, "asked", False)), force=bool(getattr(a, "force", False)))
    r = quests.run(list(a.rest), bool(ctx.args.dm), g, st, opts)
    return out(ctx, "quests", r)


def cmd_purse(ctx, a):
    """FB-130: party purse and inventory, any campaign."""
    import purse
    sess = sess_of(ctx)
    try:
        with sess.mutate("purse") as st:
            r = purse.run(sess.game(st), list(a.rest))
    except (ValueError, IndexError) as e:
        return out(ctx, "purse", {"ok": False, "summary": str(e) or "usage: purse status|add|spend|break|item", "facts": []})
    return out(ctx, "purse", {"ok": True, "summary": "purse: " + r["purse"], "facts": [], **r})


def cmd_beast(ctx, a):
    """FB-128 DM-ONLY: tamed beasts, any campaign."""
    import beast
    sess = sess_of(ctx)
    try:
        rest = list(a.rest or [])
        if rest[:1] == ["away"] and not (len(rest) > 2 and rest[2].isdigit()):       # FB-146: no hours given -> the engine rolls 6-12 (DM-only)
            lo, hi = beast.PULL_HOURS
            a._rolled_hours = lo - 1 + sess.roller.roll(f"1d{hi - lo + 1}", who="dm", context="bond pull: hours until the beast returns")["total"]
        if rest[:1] == ["promote-by"] and not (len(rest) > 2 and rest[2].isdigit()):  # FB-159: no hours given -> the engine rolls 24-72 (DM-only)
            lo, hi = beast.PROMOTE_HOURS
            a._rolled_hours = lo - 1 + sess.roller.roll(f"1d{hi - lo + 1}", who="dm", context="bond deadline: hours until the beast becomes a full companion")["total"]
        with sess.mutate("beast") as st:
            r = beast.run(sess.game(st), a)
    except (ValueError, IndexError) as e:
        return out(ctx, "beast", {"ok": False, "summary": str(e) or "usage: beast list|add|trust|bond|hp|release", "facts": []})
    return out(ctx, "beast", {"ok": True, "summary": "; ".join(f"{b['name']} ({b['species']}) {b['hp']}/{b['max']}, {b['stage']}" + (", away (returns by bond pull; DM-only)" if b.get("away") else "") + (", full companion" if b.get("companion") else "") for b in r) or "no beasts", "facts": [], "beasts": r})


def cmd_gravity(ctx, a):
    """FB-122 DM-ONLY: Mission Gravity. status|due|focus <id>|beat|ack [ignored|obeyed]|check|fetch <npc> <place>|fetch-done <id>."""
    import gravity
    st, g = {}, {}
    try:
        st, g = sess_of(ctx).peek()
    except Exception:
        pass
    return out(ctx, "gravity", gravity.run(list(a.rest), g, st))


def cmd_tactical_hint(ctx, a):
    """B5 (FB-70): one-line suggestion + tracker for the other characters in a fight (opt-in campaign_cfg tactical_hints.enabled). Read-only."""
    import tacthint
    st, g = sess_of(ctx).peek()
    return out(ctx, "tactical-hint", tacthint.run(st, getattr(a, "char", None)))


def cmd_destination(ctx, a):
    """B9 (FB-140/141): player-known destinations registry. list | add NAME --by W --source S [--known] [--alias X] | route [set NAME [--next N] [--force]] | bind NODE [PLACE] [--allow P ...] | guard "TEXT" | lint. Opt-in cfg destinations.enabled."""
    import destinations as DS
    if not DS.enabled():
        return out(ctx, "destination", {"ok": False, "summary": "destinations are off for this campaign (campaign_cfg destinations.enabled)", "facts": []})
    t = None
    try:
        t = int(sess_of(ctx).peek()[1]["t"])
    except Exception:
        pass
    d = DS.load()
    act, rest = a.sub, list(a.rest or [])
    try:
        if act == "list":
            return out(ctx, "destination", {"ok": True, "summary": f"{len(d['places'])} places; heading: {DS.route_view(d, player=False)['heading']}", "facts": [{"type": "destinations_dm_only", "dm_only": True, "places": d["places"], "route": DS.route_view(d, player=False), "bindings": d["bindings"]}]})
        if act == "add":
            pid = DS.register(d, " ".join(rest), a.by, a.source, t=t, player_known=bool(a.known), aliases=a.alias or [], note=a.note or "")
            DS.save(d)
            return out(ctx, "destination", {"ok": True, "summary": f"{d['places'][pid]['name']}: {'player-known' if d['places'][pid]['player_known'] else 'DM-only'} (by {a.by}, {a.source})", "facts": []})
        if act == "route":
            if rest and rest[0] == "set":
                DS.set_route(d, " ".join(rest[1:]), a.by or "dm", t=t, next_place=a.next, force=a.force); DS.save(d)
            v = DS.route_view(d, player=True)
            return out(ctx, "destination", {"ok": True, "summary": f"heading: {v['heading'] or 'not established'}" + (f", then {v['next']}" if v["next"] else ""), "facts": [], "route": v})
        if act == "bind":
            if not rest:
                return out(ctx, "destination", {"ok": False, "summary": "destination bind NODE [PLACE] [--allow P ...]", "facts": []})
            b = DS.bind(d, rest[0], " ".join(rest[1:]) or None, allow=a.allow or [], note=a.note or "", by=a.by or "dm", t=t); DS.save(d)
            return out(ctx, "destination", {"ok": True, "summary": f"{rest[0]} bound to {b['place'] or 'TBD (the player decides)'}", "facts": []})
        if act == "guard":
            r = DS.guard(d, " ".join(rest))
            return out(ctx, "destination", {"ok": r["ok"], "summary": "no unregistered place named" if r["ok"] else "REFUSED: names place(s) the player does not know: " + ", ".join(r["violations"]), "facts": [{"type": "destination_guard_dm_only", "dm_only": True, **r}]})
        if act == "lint":
            import canon
            return out(ctx, "destination", {"ok": True, "summary": "route-name lint", "facts": [], "findings": canon.destination_lint()})
    except DS.DestError as e:
        return out(ctx, "destination", {"ok": False, "summary": f"REFUSED: {e}", "facts": []})
    return out(ctx, "destination", {"ok": False, "summary": "usage: destination list|add|route|bind|guard|lint", "facts": []})


def cmd_table(ctx, a):
    if a.action == "show":
        return out(ctx, "table-settings", {"ok": True, "summary": "table settings", "facts": [], "settings": settings.load()})
    try:
        v = settings.set_value(a.key, a.value)
    except ValueError as e:
        return out(ctx, "table-settings", {"ok": False, "summary": str(e), "facts": []})
    return out(ctx, "table-settings", {"ok": True, "summary": f"{a.key} = {v}", "facts": [], "settings": settings.load()})


def register(sp, add, helpers):
    H.update(helpers)
    s = add("pc-import", cmd_pc_import); s.add_argument("name"); s.add_argument("--level", type=int); s.add_argument("--force", action="store_true")
    s = add("pc-verify", cmd_pc_verify); s.add_argument("name"); s.add_argument("--level", type=int)
    s = add("creature-list", cmd_creature_list); s.add_argument("--role")
    s = add("creature-show", cmd_creature_show); s.add_argument("id")
    s = add("npc-create", cmd_npc_create); s.add_argument("name"); s.add_argument("--template", required=True); s.add_argument("--tier", default="T0", choices=["T0", "T1"])
    s.add_argument("--agenda"); s.add_argument("--attitude", choices=C.ATTITUDES); s.add_argument("--location"); s.add_argument("--lean", type=int); s.add_argument("--secret"); s.add_argument("--role", default="npc", choices=["npc", "boss"]); s.add_argument("--culture", help="name culture for 'auto' names (data/tables/names_cultures.json)")
    s = add("npc-hydrate", cmd_npc_hydrate); s.add_argument("id")
    s = add("npc-promote", cmd_npc_promote); s.add_argument("id"); s.add_argument("--class", dest="cls", required=True); s.add_argument("--level", type=int, default=1); s.add_argument("--player"); s.add_argument("--companion", action="store_true")
    s = add("moves", cmd_moves); s.add_argument("query", nargs="?"); s.add_argument("--kind"); s.add_argument("--limit", type=int, default=60)
    s = add("move-show", cmd_move_show); s.add_argument("id")
    s = add("mood-show", cmd_mood_show); s.add_argument("id")
    s = add("mood-event", cmd_mood_event); s.add_argument("id"); s.add_argument("event", choices=["ally_falls", "leader_dies", "self_bloodied", "big_crit", "party_member_drops", "rally", "intimidation_success", "surrender_offer"])
    s = add("intent-parse", cmd_intent_parse); s.add_argument("text"); s.add_argument("--actor", default="player")
    s = add("turn", cmd_turn); s.add_argument("text"); s.add_argument("--actor", required=True); s.add_argument("--move"); s.add_argument("--target"); s.add_argument("--tier"); s.add_argument("--official")
    s.add_argument("--dc", type=int, help="REFUSED unless an official fixed DC is named with --official"); s.add_argument("--kind", choices=["dc", "contested", "passive", "none"]); s.add_argument("--d20"); s.add_argument("--spell"); s.add_argument("--option")
    s.add_argument("--time"); s.add_argument("--roleplay", action="store_true"); s.add_argument("--clue", help="beat:index revealed by this action"); s.add_argument("--attack"); s.add_argument("--reckless", action="store_true"); s.add_argument("--push", action="store_true")
    s.add_argument("--mode", choices=["melee", "ranged"]); s.add_argument("--xp-tag", dest="xp_tag", choices=["on-route", "adjacent", "tangent", "off-route"]); s.add_argument("--dmg"); s.add_argument("--hew", action="store_true")
    s.add_argument("--words", help="the player's EXACT spoken words (social checks aimed at an NPC are rolled only after this; see `say`)")
    s.add_argument("--stun", action="store_true", help="Stunning Strike on the hit"); s.add_argument("--harm", action="store_true", help="Hand of Harm on the hit")
    s = add("use-move", cmd_use_move); s.add_argument("actor"); s.add_argument("move"); s.add_argument("--target"); s.add_argument("--option"); s.add_argument("--d20"); s.add_argument("--push", action="store_true")
    s.add_argument("--reckless", action="store_true"); s.add_argument("--attack"); s.add_argument("--hew", action="store_true")
    s.add_argument("--nonlethal", action="store_true", help="FB-164: 2024 knock-out on every melee strike (Flurry, Martial Arts, Attack): 0 HP, Unconscious, Stable, never dead")
    s.add_argument("--lethal", action="store_true", help="FB-164: override a declared subdual intent")
    s.add_argument("--stun", action="store_true"); s.add_argument("--harm", action="store_true"); s.add_argument("--no-hostile", action="store_true", help="FB-51: training/sparring/demo: never a combat trigger"); s.add_argument("--seen", action="store_true", help="FB-51: an enemy perceives this act"); s.add_argument("--unseen", action="store_true", help="FB-51: nobody can perceive it")
    s.add_argument("--dmg", help="physical damage faces. Flurry: comma between strikes, colon inside one strike (crit): 5,7  or  5:3,7"); s.add_argument("--harm-dmg", dest="harm_dmg", help="Hand of Harm die face(s)")
    s.add_argument("--no-heal", dest="no_heal", action="store_true", help="combat_flow: decline the Hand of Healing swap in Flurry"); s.add_argument("--heal-target", dest="heal_target", help="Flurry (Warrior of Mercy): swap one strike for Hand of Healing on this ally"); s.add_argument("--heal-dmg", dest="heal_dmg", help="Hand of Healing die face(s)")
    s.add_argument("--d20-reroll", dest="d20_reroll", help="house rule pc_d20_nat1_reroll: the player's NEW d20 after a natural 1 (Flurry: comma between strikes, empty slot = none)")
    s = add("rule-coin", cmd_rule_coin); s.add_argument("topic", help="topic id from data/tables/rule_conflicts.json, or 'list'"); s.add_argument("--actor"); s.add_argument("--rule-pick", dest="rule_pick", choices=["a", "b"], help="override the flip with a pinned reading (logged)")
    s = add("house-rule", cmd_house_rule); s.add_argument("character"); s.add_argument("rule"); s.add_argument("state", choices=["on", "off"])
    s = add("wield", cmd_wield); s.add_argument("actor"); s.add_argument("weapon", help="weapon name, or 'none' to free the hands")
    s = add("rest", cmd_rest); s.add_argument("kind", choices=["short", "long"]); s.add_argument("--time")
    s.add_argument("--where", help="FB-47 (sea scope): port_room|ship_anchor|ship_at_sea|wilderness|ruin; remembered"); s.add_argument("--watch", help="FB-47: who keeps watch (companion,the hand) or 'none'")
    s.add_argument("--event", help="FB-47 DM-FORCE (logged): a rest-event id, or 'none' for a quiet night"); s.add_argument("--no-event", action="store_true", help="FB-47: force a quiet night (logged)")
    s.add_argument("--resume", action="store_true", help="FB-47 house rule: resume a peacefully interrupted Long Rest, crediting the hours already slept")
    s.add_argument("--safe", "--peaceful", "--quiet", dest="safe", action="store_true", help="NARRATOR ESCAPE-HATCH (clockfix 2026-11-28): force ONE guaranteed clean rest - quiet night, FULL benefits, full clock - when the fiction clearly warrants it (safe harbor, a trusted watch standing guard, a capstone beat). Bypasses the event draw for this rest only; rests are NOT safe by default.")
    s = add("rest-events", lambda ctx, a: __import__("rest").cmd_rest_events(ctx, a), help="FB-47: rests are not safe - odds, forced events, narrator packets (demo_harbor only; DM detail in dm_only facts)")
    s.add_argument("action", choices=["status", "where", "watch", "preview", "force", "unforce", "list", "packet", "draw", "history"]); s.add_argument("value", nargs="?"); s.add_argument("--kind", choices=["short", "long"])
    s = add("xp-ledger", lambda ctx, a: __import__("xpledger").cmd_xp_ledger(ctx, a), help="FB-47: action ledger -> weighted XP applied at rests (demo_harbor only)")
    s.add_argument("action", choices=["status", "preview", "log", "void", "reverse", "kinds"]); s.add_argument("kind", nargs="?", help="log: action kind | void: entry id | reverse: conversion id"); s.add_argument("--rest", choices=["short", "long"], default="long")
    s.add_argument("--note", default=""); s.add_argument("--key", default=""); s.add_argument("--dc", type=int); s.add_argument("--units", type=float); s.add_argument("--actor", default="pc")
    s = add("encounter-end", cmd_encounter_end)
    s = add("advance-time", cmd_advance_time); s.add_argument("amount", help="'10 minutes', '1 hour', '3 days'"); s.add_argument("why", nargs="?", default="time passes")
    s = add("time", cmd_time)
    s = add("scene", cmd_scene); s.add_argument("kind", choices=["tavern", "inn", "road", "market", "dungeon_room", "town_reaction", "captive"]); s.add_argument("--place"); s.add_argument("--npc", help="captive scene: the NPC (or surrendered combatant) id"); s.add_argument("--level", choices=["empty", "nearly_empty", "quiet", "busy", "packed"])
    s = add("schedule-add", cmd_schedule_add); s.add_argument("id"); s.add_argument("after"); s.add_argument("--text"); s.add_argument("--flag"); s.add_argument("--visibility", choices=["dm_only", "player"], default="dm_only", help="FB-152: dm_only (default) is never announced or counted down")
    s = add("director-status", cmd_director)
    s = add("pivot-respond", cmd_pivot_respond); s.add_argument("id"); s.add_argument("response", choices=["followed", "ignored"])
    s = add("captains-log", cmd_captains_log); s.add_argument("action", choices=["add", "show", "stamp"]); s.add_argument("text", nargs="?"); s.add_argument("--place")
    s = add("route", cmd_route)
    s = add("checkpoint", cmd_checkpoint); s.add_argument("n", nargs="?", type=int); s.add_argument("--gate", action="store_true"); s.add_argument("--event", action="store_true"); s.add_argument("--enemies", action="store_true")
    s = add("xp-award", cmd_xp_award); s.add_argument("source"); s.add_argument("--tier"); s.add_argument("--tag", default="on-route", choices=["on-route", "adjacent", "tangent", "off-route"]); s.add_argument("--note", default="")
    s.add_argument("--base", type=int, help="combat/hazard: monster XP (x0.5 applied)"); s.add_argument("--skill")
    s = add("xp-status", cmd_xp_status)
    s = add("activate", cmd_activate); s.add_argument("campaign", nargs="?"); s.add_argument("--new", metavar="NAME"); s.add_argument("--party", help="sample_a,sample_c or test_fighter@5"); s.add_argument("--template", default="mountain_pass")
    s.add_argument("--report", action="store_true", help="(always on) write the human-verifiable verification report"); s.add_argument("--no-open", action="store_true", help="do not open the PDF on screen"); s.add_argument("--no-pdf", action="store_true")
    s.add_argument("--pressure", choices=["on", "off"], help="pressure/difficulty setting (only ON/OFF is disclosed in the report)")
    s.add_argument("--dice", choices=["player", "engine"], help="FB-27 REQUIRED: player = dice mode (players roll physical dice), engine = no-dice mode (the engine rolls everything); sets every character")
    s.add_argument("--dice-mode", dest="dice_mode", help="FB-27 per character: sample_a=player,sample_c=engine (overrides --dice for those characters)")
    s = add("dice-mode", cmd_dice_mode, help="FB-27: show or switch the dice mode mid-session (logged; transition recorded in the transcript)")
    s.add_argument("--dice", choices=["player", "engine"]); s.add_argument("--dice-mode", dest="dice_mode", help="id=player,id2=engine"); s.add_argument("--reason", default="")
    s = add("sheet-mode", cmd_sheet_mode, help="FB-75: sheet mode (sheet in hand, no hints) vs no-sheet mode (mobile: short tactical hints from the real sheet); `sheet-mode [character|all] [on|off|status]`, on = NO-SHEET")
    s.add_argument("who", nargs="?"); s.add_argument("state", nargs="?"); s.add_argument("--reason", default="")
    s = add("sheet-hint", cmd_sheet_hint, help="FB-75: tracker + legal moves for one character, from the real sheet and live action economy (read-only)")
    s.add_argument("char")
    s = add("board", cmd_board)
    s = add("go", cmd_go)
    s = add("deactivate", cmd_deactivate)
    __import__("campaign_cmd").register(sp, add, helpers)         # Phase 3 (FB-92): campaign list|new|open|close|save|import|fork|archive|validate
    s = add("selftest", cmd_selftest)
    s = add("audit-rules", cmd_audit_rules)
    s = add("plan-set", cmd_plan_set); s.add_argument("text", help="the player's stated plan (beats separated by commas, 'then', ';' or '|'); STORED, never executed"); s.add_argument("--actor", required=True)
    s = add("plan-show", cmd_plan_show)
    s = add("plan-next", cmd_plan_next); s.add_argument("--confirm", action="store_true", help="the player agreed: execute ONLY the next beat"); s.add_argument("--actor"); s.add_argument("--move"); s.add_argument("--target")
    s.add_argument("--tier"); s.add_argument("--d20"); s.add_argument("--option"); s.add_argument("--words"); s.add_argument("--roleplay", action="store_true")
    s = add("plan-cancel", cmd_plan_cancel); s.add_argument("--reason", default="the player changed their mind")
    s = add("loot-options", cmd_loot_options); s.add_argument("--area")
    s = add("search", cmd_search); s.add_argument("target", help="bodies | <body or prisoner id> | area"); s.add_argument("--actor"); s.add_argument("--time", help="the time the player commits, e.g. 10m / '10 minutes'")
    s.add_argument("--skill"); s.add_argument("--tier"); s.add_argument("--d20"); s.add_argument("--area")
    s = add("read", cmd_read); s.add_argument("actor"); s.add_argument("npc"); s.add_argument("--skill", default="perception", choices=["perception", "insight", "investigation", "medicine"]); s.add_argument("--tier"); s.add_argument("--d20")
    s = add("say", cmd_say); s.add_argument("actor"); s.add_argument("npc"); s.add_argument("words", nargs="?", help="the player's exact words"); s.add_argument("--text", help="same as the positional words")
    s.add_argument("--skill"); s.add_argument("--tier"); s.add_argument("--d20"); s.add_argument("--no-quirk", dest="no_quirk", action="store_true")
    s = add("npc-from-combatant", cmd_npc_from_combatant); s.add_argument("id"); s.add_argument("--name"); s.add_argument("--culture"); s.add_argument("--template"); s.add_argument("--bound", action="store_true", help="tied up (adds the Restrained condition)")
    s = add("npc-join", cmd_npc_join); s.add_argument("id"); s.add_argument("--side", default="party"); s.add_argument("--controller", default="narrator", help="narrator | player:<name>"); s.add_argument("--pos", help="the cell the story put him in"); s.add_argument("--weapon", help="weapon id from data/weapons.json, e.g. handaxe")
    s = add("transcript", cmd_transcript); s.add_argument("action", choices=["add", "show", "write", "rebuild"]); s.add_argument("--who", choices=["player", "narrator"]); s.add_argument("--text"); s.add_argument("--beat", type=int)
    s.add_argument("--source", choices=["engine", "narrator"], help="FB-17 provenance of a narrator line: narrator = improv (default); engine = restates an engine result"); s.add_argument("--ref", help="with --source engine: e.g. 'T7 d6=4'")
    s.add_argument("--actor"); s.add_argument("--last", type=int, default=20)
    s = add("npc-act", cmd_npc_act); s.add_argument("npc"); s.add_argument("--target", help="FB-135: who the NPC would attack; an ATTACK decision then opens combat on its own"); s.add_argument("--situation"); s.add_argument("--noticed", action="store_true", help="A6: an authority NPC noticed an intruder; the challenge ladder (cfg challenge_ladder) joins the draw"); s.add_argument("--exit-ft", dest="exit_ft", type=int); s.add_argument("--watched", action="store_true")
    s.add_argument("--combat", action="store_true", help="FB-24: a joined ally's combat turn (fight/defend/flee/cower/help, or snap)"); s.add_argument("--order"); s.add_argument("--no-execute", dest="no_execute", action="store_true"); s.add_argument("--end-turn", dest="end_turn", action="store_true")
    s.add_argument("--intimidated", action="store_true"); s.add_argument("--act", action="append", choices=["intimidation", "threat", "slap", "grab", "throw", "violence", "kindness"], help="FB-18 abuse counter: what was done to the NPC (repeatable)"); s.add_argument("--opportunity", choices=["slip_bonds"]); s.add_argument("--bonds", default="ordinary", choices=["loose", "ordinary", "tight", "expert"])
    s = add("plan-ahead", cmd_plan_ahead); s.add_argument("--force", action="store_true"); s.add_argument("--enter", help="the party is now in this timeline section id"); s.add_argument("--anchor", action="store_true", help="turn the lookahead on; T+0 = now")
    s = add("narrate-tag", cmd_narrate_tag); s.add_argument("text"); s.add_argument("--engine", help="the line restates an engine result, e.g. 'T7 d6=4'; omit for improv"); s.add_argument("--beat", type=int); s.add_argument("--actor")
    s = add("fatigue", cmd_fatigue, help="FB-64: fatigue/comfort (status|now|tell|strip|set|sleep|immerse|drink ...)"); s.add_argument("rest", nargs="*")
    s = add("purse", cmd_purse, help="FB-130: party purse and inventory (status|add 4gp|spend 12sp|break 9gp|item add|drop <who> <item>)"); s.add_argument("rest", nargs="*")
    s = add("beast", cmd_beast, help="FB-128 DM-ONLY: tamed beasts (list|add|trust|bond|hp|release|away|back|promote-by|promote)"); s.add_argument("rest", nargs="*"); s.add_argument("--hp", type=int); s.add_argument("--max", type=int); s.add_argument("--rideable", action="store_true")
    s = add("tactical-hint", cmd_tactical_hint, help="B5 FB-70: one-line tactical suggestion + tracker for the other characters (opt-in; read-only)"); s.add_argument("char", nargs="?")
    s = add("destination", cmd_destination, help="B9 FB-140: player-known destinations registry, route, quest binding, narrator guard (opt-in)"); s.add_argument("sub", choices=["list", "add", "route", "bind", "guard", "lint"]); s.add_argument("rest", nargs="*"); s.add_argument("--by"); s.add_argument("--source"); s.add_argument("--known", action="store_true"); s.add_argument("--alias", action="append"); s.add_argument("--allow", action="append"); s.add_argument("--next"); s.add_argument("--note"); s.add_argument("--force", action="store_true")
    s = add("gravity", cmd_gravity, help="FB-122 DM-ONLY: Mission Gravity, the quest ladder with Ask, Tell, Make"); s.add_argument("rest", nargs="*")
    s = add("supplies", cmd_supplies, help="FB-73: ship supplies by real headcount (status|add|add-days|use|guest)"); s.add_argument("rest", nargs="*")
    s = add("spellprep", cmd_spellprep, help="FB-101 DM-ONLY: a shifter companion's random spell preparation with earned mastery (status|use <spell>|rest|levelup)"); s.add_argument("rest", nargs="*")
    s = add("wildcast", cmd_wildcast, help="FB-165 DM-ONLY: wild caster gate (intent -> mastered | d20 tug-of-war -> closest spell or random)"); s.add_argument("intent", nargs="*")
    s.add_argument("--purpose"); s.add_argument("--flavor"); s.add_argument("--shape"); s.add_argument("--slots"); s.add_argument("--d20")
    s.add_argument("--threshold", type=float, default=0.6)
    s = add("pursuit", cmd_pursuit, help="FB-104 DM-ONLY: fled-creature ledger, recovery, return odds, lairs and chase (list|chase <id>|lair <id>)"); s.add_argument("rest", nargs="*")
    try:                                                    # FB-139 (Agent C): Pursuit XP + practice marks + bounty board. OPT-IN (pursuit_xp.enabled); new verbs pxp / practice / bounty (NOT `pursuit`, which is FB-104)
        import pxp_cli
        pxp_cli.register(add, sess_of, out)
    except Exception as _e:
        pass
    s = add("company", cmd_company, help="FB-78 company ladder: stray, camp_npc, crew, pinnacle, candidate, companion; promote with requirements; quarters view"); s.add_argument("rest", nargs="*")
    s = add("shift", cmd_shift, help="FB-101/102 DM-ONLY: involuntary shapechange clock (status|want <species>|fear <n>|near|far)"); s.add_argument("rest", nargs="*")
    s = add("effects", cmd_effects, help="FB-76: timed spell/ability effects on the world clock (list|add|end); they survive encounters and expire by themselves"); s.add_argument("rest", nargs="*")
    s.add_argument("--duration"); s.add_argument("--caster"); s.add_argument("--note"); s.add_argument("--concentration", action="store_true"); s.add_argument("--dm-only", dest="dm_only", action="store_true")
    s = add("wild-shape", cmd_wild_shape, help="FB-76: Druid Wild Shape: `wild-shape end|status|start <druid> [Form]` (shift with `use-move <druid> wild_shape --option <Form>`)")
    s.add_argument("action", choices=["end", "status", "start"]); s.add_argument("actor"); s.add_argument("form", nargs="?")
    s = add("crew-orders", cmd_crew_orders, help="FB-73: crew orders memory (add|close|list|due)"); s.add_argument("rest", nargs="*")
    s = add("lore", cmd_lore, help="FB-87: lore lock for deities/patrons (list|show|add|confirm|check|seed); narrate them ONLY from lore/<id>.md"); s.add_argument("action", choices=["list", "show", "add", "confirm", "check", "seed"]); s.add_argument("target", nargs="?"); s.add_argument("value", nargs="*")
    s.add_argument("--scope"); s.add_argument("--fact"); s.add_argument("--provisional", action="store_true"); s.add_argument("--confirm", action="store_true"); s.add_argument("--by")
    s = add("subclass", cmd_subclass, help="FB-87: subclass progression for the four active characters (list|show <character>)"); s.add_argument("action", choices=["list", "show"]); s.add_argument("target", nargs="?")
    s = add("allies", cmd_allies, help="FB-77: recurring allies and creature companions (list|show|add|log|bond|call|status|mode|promote|retire|promise|pay|due|capacity)"); s.add_argument("rest", nargs="...")
    s = add("resume-brief", cmd_resume_brief, help="FB-60: DM-only scene-rebuild brief after a real-time away gap (>= table setting resume_rebuild_hours, default 2); 'ack' clears the flag"); s.add_argument("action", nargs="?", choices=["show", "ack"], default="show"); s.add_argument("--n", type=int, default=6, help="how many recent player-visible chat entries")
    s = add("table-settings", cmd_table); s.add_argument("action", choices=["show", "set"]); s.add_argument("key", nargs="?"); s.add_argument("value", nargs="?")
    s = add("chat-logs", cmd_chat_logs)
    s = add("travel", cmd_travel); s.add_argument("miles", type=float); s.add_argument("--pace", default="normal", choices=["slow", "normal", "fast"])
    s.add_argument("--terrain", default="road", choices=["road", "open", "hills", "forest", "mountain", "swamp", "snow", "difficult"])
    s = add("events", cmd_events); s.add_argument("action", choices=["tail", "query", "verify", "summary", "rotate", "export", "snapshot", "replay", "undo"])
    s.add_argument("--last", type=int, default=20); s.add_argument("--actor"); s.add_argument("--kind"); s.add_argument("--encounter"); s.add_argument("--text"); s.add_argument("--upto", type=int)
    s = add("replay", cmd_replay); s.add_argument("--upto", type=int)
    s = add("snapshot", cmd_snapshot)
    s = add("quests", cmd_quests, help="FB-90: layered quest pyramid. `quests journal` = player-safe journal; DM-only (--dm): due|next|why <id>|show <id>|journal|mark <id> <state>|count <name> <n>|flag <name>|approve <id> --by X|sweep|check|canon|arc-new <companion> <arc>|status")
    s.add_argument("rest", nargs="*"); s.add_argument("--note"); s.add_argument("--player-note", dest="player_note"); s.add_argument("--choice"); s.add_argument("--by")
    s.add_argument("--talking", help="context: the player is talking to this character (companion conversation)"); s.add_argument("--at", help="context: place (port, quay, a landmark ...)")
    s.add_argument("--scene", help="context: rest|camp|port|sailing|watch|combat"); s.add_argument("--met", help="context: an NPC the party just met"); s.add_argument("--found", help="context: a clue id just found")
    s.add_argument("--asked", action="store_true", help="context: the player went and asked someone"); s.add_argument("--force", action="store_true"); s.add_argument("--main-node", dest="main_node")


def board_for_status(ctx, a):
    s = sess_of(ctx)
    r = s.status()
    return {"ok": r.get("ok", False), "summary": r["summary"] + "\n" + (r.get("text") or ""), "facts": [], "board": r.get("items")}
