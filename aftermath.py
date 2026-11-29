#!/usr/bin/env python3.11
"""aftermath.py: the scene AFTER a fight (v2.1 item B, SOP-107): encounter-end reset + once-only combat XP + the POST_COMBAT_SCENE packet, then STOP.
`loot-options` lists what a search could involve; `search` is one narrated beat the player commits to (check, time, finds, clue registered on success).
Nothing here advances time or loots by itself.  Dice come from the session roller (logged, fair)."""
import json, os
import common, clock, features as F, xp as XP, monsters, npc, resolve as RS, weather as W, settings, timecost
import pack as PK


def tables():
    return common.load_static("tables/loot_tables.json")


# ------------------------------------------------------------------ reset (bug 1)
def reset_combatant(rules, c):
    """Out of combat: action economy, reactions, per-turn flags and Rage maintenance state are reset (they stuck after the fight in beta #1)."""
    facts = []
    c.update(reaction_used=False, action_used=False, bonus_used=False, moved_ft=0, disengaged=False, dashed=False, dodging=False, extra_move_ft=0)
    F.reset_turn(c)
    for k in ("reckless_pending", "helping", "sapped_by", "adv_next_attack_by", "shield_bonus", "hew", "vex", "slowed_by", "jump_doubled", "pending_mood"):
        c.pop(k, None)
    c["speed_penalty"] = 0
    if c.get("rage"):
        c["rage"]["maintained"] = False; c["rage"]["turns_ended"] = 0
        facts += F.rage_end(rules, c, "the fight is over: no turns left to keep it burning (engine convention; Rage lasts no longer than the fight)")
    for name, rec in list(c["conditions"].items()):
        if (rec.get("rounds") is not None and rec.get("ends") in ("start_of_turn", "end_of_turn")) or name == "stunned":
            del c["conditions"][name]
            facts.append({"type": "condition_removed", "target": c["id"], "condition": name, "why": "round-counted effect: the combat clock has stopped"})
    return facts


def combat_xp_total(sess, enc):
    """Monster XP of everything defeated, routed or surrendered (the engine halves it once, in xp.award)."""
    tot, n = 0, 0
    for c in enc["combatants"].values():
        if c["side"] == "party" or not (c["dead"] or c["fled"] or c.get("surrendered") or (c.get("knocked_out") and c["hp"] <= 0)):      # FB-164: knocked out = defeated
            continue
        x = c.get("xp") or 0
        if not x and c.get("creature_id") and sess.creatures.exists(c["creature_id"]):
            x = ((sess.creatures.get(c["creature_id"]).d.get("stats") or {}).get("xp")) or 0
        tot += x; n += 1
    return tot, n


def enc_key(enc):
    return f"{enc.get('name')}@{enc.get('created')}"


def award_combat_xp(sess, g, enc, force=False):
    led = g.setdefault("xp", XP.new_ledger(sess.party_level(g)))
    done = led.setdefault("combat_awarded", [])
    key = enc_key(enc)
    if key in done and not force:
        return {"type": "XP", "awarded": 0, "source": "combat", "reason": "combat XP for this encounter was already awarded (once per encounter)", "total": led["xp"]}
    base, n = combat_xp_total(sess, enc)
    ev = XP.award(led, sess.party_level(g), "combat", base_xp=base, tag="on-route", note=f"{enc.get('name')}: {n} defeated, routed or surrendered (monster XP {base} x 0.5)")
    if key not in done:
        done.append(key)
    return ev


# ------------------------------------------------------------------ the post-combat packet
def _state_word(c):
    return "dead" if c["dead"] else "down" if c["hp"] <= 0 else "bloodied" if c["hp"] <= c["max_hp"] // 2 else "wounded" if c["hp"] < c["max_hp"] else "unhurt"


def pack_of(st):
    ps = (st.get("campaign") or {}).get("pack")
    if not ps:
        return None, None
    try:
        return ps, PK.load(ps["id"])
    except Exception:
        return ps, None


def current_area(st, enc, pk, area=None):
    if area:
        return str(area)
    ps = (st.get("campaign") or {}).get("pack")
    if not ps or not pk:
        return None
    for c in reversed(list((enc or {}).get("combatants", {}).values())):
        e = c.get("pack_encounter")
        if e and e in pk["encounters"]:
            return str(pk["encounters"][e]["area"])
    sp = ps.get("spawned") or []
    if sp and sp[-1] in pk["encounters"]:
        return str(pk["encounters"][sp[-1]]["area"])
    if ps.get("visited"):
        return str(ps["visited"][-1])
    return None


def post_combat_packet(sess, st, g, enc):
    """What the characters can PERCEIVE and nothing else.  No suggestions, no hidden data, no numbers for enemies."""
    ps, pk = pack_of(st)
    cb = list(enc["combatants"].values())
    bodies = [{"id": c["id"], "name": c["name"]} for c in cb if c["side"] != "party" and c["dead"] and not c.get("hidden_form")]
    prisoners = [{"id": c["id"], "name": c["name"], "state": _state_word(c), "posture": "has thrown down their weapon"} for c in cb if c["side"] != "party" and c.get("surrendered") and not c["dead"]]
    prisoners += [{"id": c["id"], "name": c["name"], "state": "unconscious", "posture": "is out cold (knocked out, stable)"} for c in cb
                  if c["side"] != "party" and c.get("knocked_out") and c["hp"] <= 0 and not c["dead"] and not c.get("surrendered")]          # FB-164
    fled = [c["name"] for c in cb if c["side"] != "party" and c["fled"] and not c["dead"]]
    party = [{"id": c["id"], "name": c["name"], "hp": f"{c['hp']}/{c['max_hp']}", "conditions": sorted(c["conditions"])} for c in cb if c["side"] == "party"]
    d = clock.date_of(g["t"])
    w = (g.get("weather") or {}).get("today")
    area = current_area(st, enc, pk)
    place = None
    exits = []
    if pk:
        a = (pk["map"].get("areas") or {}).get(area or "")
        place = a and {"name": a.get("name"), "description": a.get("public")}
        exits = [e["name"] for e in (pk["map"].get("egress") or {}).values() if not e.get("secret")]
    worth = []
    if bodies:
        worth.append({"where": "the bodies", "seen": tables()["bodies"]["visible_hint"]})
    if pk:
        for k, v in (pk.get("loot") or {}).items():
            if isinstance(v, dict) and v.get("visible") and str(v.get("area")) == str(area):
                worth.append({"where": k, "seen": v.get("visible_hint") or "something worth searching"})
    pkt = {"type": "POST_COMBAT_SCENE", "encounter": enc.get("name"), "place": place, "bodies": bodies, "prisoners": prisoners, "fled_from_sight": fled, "party": party,
           "something_worth_searching": worth, "exits": exits or (["an exit lies at the edge of the area"] if enc.get("exits") else []),
           "time": d["label"], "part_of_day": d["part"], "weather": W.sentence_facts(w) if w else None, "lighting": enc.get("lighting"),
           "scene_paused": True, "stop": "the engine has stopped: nothing has been searched or taken, and no time passes until the player commits to a beat", "prompt": "What do you do?"}
    return pkt


# ------------------------------------------------------------------ encounter-end
def encounter_end(sess):
    facts = []
    with sess.mutate("encounter-end") as st:
        g = sess.game(st)
        sess.sync_party_to_records(st, g)
        enc = st.get("encounter") or {}
        name = enc.get("name", "encounter")
        if enc:
            if enc.get("initiative_done"):         # the round in progress counts once someone has acted in it (turn_index > 0); a fight that ends at the top of a round is charged up to the last full round
                facts += sess.charge_rounds(st, g, enc.get("round", 0) if enc.get("turn_index", 0) > 0 else max(0, enc.get("round", 1) - 1))
            enc["active"] = False; enc["status"] = "ended"
            g["scene_started_t"] = g["t"]
            rules = sess.rules(st)
            try:                                   # one-time rescue (rescue.py): still here at the end -> revive the fallen, then leave
                import rescue as _RS
                facts += _RS.at_encounter_end(rules)
            except Exception as _e:
                facts.append({"type": "engine_hook_error", "error": str(_e)[:160]})
            try:                                   # FB-104: fled creatures are remembered (HP, mood, when), heal over time and may come back
                import pursuit as _PU
                for _c in enc["combatants"].values():
                    if _c.get("side") != "party" and _c.get("fled") and not _c.get("dead"):
                        _PU.register(g, _c)
            except Exception as _e:
                facts.append({"type": "engine_hook_error", "error": str(_e)[:160]})
            for c in enc["combatants"].values():
                facts += reset_combatant(rules, c)
            for c in enc["combatants"].values():
                if c.get("creature_id") and c["side"] != "party" and sess.creatures.exists(c["creature_id"]):
                    cr = sess.creatures.get(c["creature_id"]); cr.sync_from_combatant(c); sess.creatures.save(cr.d)
            sess.sync_party_to_records(st, g)
            ev = award_combat_xp(sess, g, enc)
            facts.append(ev)
            sess.log("FACT", data={"xp": ev})
            if settings.get("post_combat_pause"):
                g["scene_pause"] = True
            pkt = post_combat_packet(sess, st, g, enc)
            facts.insert(0, pkt)
            if ev.get("LEVEL_UP_AVAILABLE"):
                facts.append({"type": "LEVEL_UP_AVAILABLE", "level": ev["LEVEL_UP_AVAILABLE"]})
        sess.log("SCENE", data={"encounter_end": name}, encounter=name)
        sess.log("FACT", data={"facts": [f for f in sess.redact(facts)][:12]})
    jp = mp = None
    try:
        jp, mp = sess.events.export_encounter(name)
    except Exception:
        pass
    return {"ok": True, "summary": f"encounter '{name}' ended; the scene is paused (no time passes until the player commits to a beat)", "facts": facts, "log_files": [jp, mp]}


# ------------------------------------------------------------------ loot options / search
def template_for(monster_key):
    if not monster_key:
        return None
    for k, v in npc.templates().items():
        if v["base"].lower() == str(monster_key).lower():
            return k
    return None


def clue_via(clue):
    if clue.get("via"):
        return clue["via"]
    txt = clue.get("text", "").lower()
    return "bodies" if any(w in txt for w in tables()["clue_via_words"]["bodies"]) else "scene"


def reveal_clue(sess, st, g, pk, area, via, found_by):
    """Register the first unrevealed clue for this area/via (pack mode).  Returns facts ([] if none)."""
    ps = (st.get("campaign") or {}).get("pack")
    if not ps or not pk or area is None:
        return []
    for sec in pk.get("secrets", []):
        for j, cl in enumerate(sec.get("clues", [])):
            flag = f"{sec['id']}_clue_{j + 1}"
            if str(cl.get("where")) == str(area) and clue_via(cl) in (via, "any") and not ps["flags"].get(flag):
                ps["flags"][flag] = True
                ps.setdefault("revealed_clues", []).append({"secret": sec["id"], "index": j, "where": str(area), "by": found_by})
                led = g.setdefault("xp", XP.new_ledger(sess.party_level(g)))
                xp = XP.award(led, sess.party_level(g), "discovery", tier="minor", tag="on-route", note=f"clue {flag}")
                sess.log("FACT", actor=found_by, data={"clue": flag})
                return [{"type": "CLUE", "secret": sec["id"], "index": j, "text": cl["text"], "flag": flag, "registered": True}, xp]
    return []


def loot_options(sess, area=None):
    st, g = sess.peek()
    enc = st.get("encounter") or {}
    ps, pk = pack_of(st)
    area = current_area(st, enc, pk, area)
    T = tables()
    searched = g.get("searched", {})
    opts = []
    bodies = [c for c in enc.get("combatants", {}).values() if c["side"] != "party" and c["dead"]]
    left = [c for c in bodies if searched.get(c["id"], {}).get("status") != "done"]
    if left:
        opts.append({"id": "bodies", "what": f"{len(left)} body/bodies not yet searched", "takes": f"{timecost.table()['search']['body_s'] * len(left) // 60} minutes", "skill": T["bodies"]["skill"], "targets": [c["id"] for c in left]})
    for c in enc.get("combatants", {}).values():
        if c["side"] != "party" and c.get("surrendered") and not c["dead"] and searched.get(c["id"], {}).get("status") != "done":
            opts.append({"id": c["id"], "what": f"{c['name']}'s person (a prisoner)", "takes": f"{timecost.table()['search']['prisoner_s'] // 60} minutes", "skill": T["frisk"]["skill"]})
    if searched.get("area:" + str(area), {}).get("status") != "done":
        opts.append({"id": "area", "what": "the surroundings", "takes": f"{timecost.table()['search']['room_min_s'] // 60} to {timecost.table()['search']['room_max_s'] // 60} minutes", "skill": T["scene"]["skill"]})
    unrevealed = 0
    if pk and area is not None:
        for sec in pk.get("secrets", []):
            for j, cl in enumerate(sec.get("clues", [])):
                if str(cl.get("where")) == str(area) and not ps["flags"].get(f"{sec['id']}_clue_{j + 1}"):
                    unrevealed += 1
    return {"ok": True, "summary": f"{len(opts)} search options", "facts": [{"type": "SEARCHABLE", "present": opts, "clues_here_dm_only": unrevealed}]}


def _hunt(sess, c, tpl_key, T):
    tpl = npc.templates().get(tpl_key) if tpl_key else None
    coin_spec = (tpl or T["generic_template"])["coin"]
    n, unit = coin_spec.split()
    coin = max(0, sess.roller.roll(n, who="loot", context=f"coin on {c['id']}")["total"])
    gear_tab = (tpl or T["generic_template"])["gear"]
    pick = sess.roller.draw({str(i): float(w) for i, (_, w) in enumerate(gear_tab)}, who="loot", context=f"gear on {c['id']}")[0]
    gear = gear_tab[int(pick)][0]
    weapons = [a["name"] for a in c.get("attacks", [])][:1]
    return {"id": c["id"], "name": c["name"], "coin": f"{coin} {unit}", "gear": gear, "weapon": weapons[0] if weapons else None}


def search(sess, actor, target, time_amt=None, skill=None, tier=None, d20=None, area=None):
    T = tables()
    facts = []
    with sess.mutate("search") as st:
        g = sess.game(st)
        enc = sess.ensure_encounter(st, g)
        ps, pk = pack_of(st)
        area = current_area(st, enc, pk, area)
        a = sess.subject(st, g, enc, actor)
        tgt = (target or "area").lower()
        kind = "bodies" if tgt in ("bodies", "body", "corpses") else "area" if tgt in ("area", "scene", "room", "here") else "one"
        searched = g.setdefault("searched", {})
        if kind == "one":
            cbt = enc["combatants"].get(target)
            if not cbt:
                return {"ok": False, "summary": f"no such body or prisoner {target!r}", "facts": [{"type": "NOT_FOUND", "target": target}]}
            conf = T["bodies"] if cbt["dead"] else T["frisk"]
            keys = [cbt["id"]]; bodies = [cbt]; via = "bodies" if cbt["dead"] else "scene"
        elif kind == "bodies":
            bodies = [c for c in enc["combatants"].values() if c["side"] != "party" and c["dead"] and searched.get(c["id"], {}).get("status") != "done"]
            keys = [c["id"] for c in bodies]; conf = T["bodies"]; via = "bodies"
            if not bodies:
                return {"ok": True, "summary": "no unsearched bodies", "facts": [{"type": "NOTHING_TO_SEARCH", "target": "bodies"}]}
        else:
            keys = ["area:" + str(area)]; bodies = []; conf = T["scene"]; via = "scene"
            if searched.get(keys[0], {}).get("status") == "done":
                return {"ok": True, "summary": "this area was already searched", "facts": [{"type": "ALREADY_SEARCHED", "target": "area"}]}
        skill = skill or conf["skill"]
        tier = tier or conf["tier"]
        if time_amt:
            secs_ = clock.parse_amount(time_amt)
        elif kind == "area":
            secs_ = timecost.room_search_s(tier)
        elif kind == "one" and not bodies[0]["dead"]:
            secs_ = timecost.table()["search"]["prisoner_s"]
        else:
            secs_ = timecost.table()["search"]["body_s"] * max(1, len(bodies))
        amount = secs_
        rules = sess.rules(st)
        r = RS.skill_check(rules, a, skill, tier=tier, kind="dc", d20=[int(x) for x in d20.split(",")] if isinstance(d20, str) else d20, reason="search")
        sess.log("CHECK", actor=actor, data={"skill": skill, "nat": r["natural"], "total": r["total"], "ok": r["success"], "tier": r["tier"]})
        facts += r["facts"]
        # the committed time passes (one beat)
        secs = int(amount)
        tf = sess.charge(st, g, secs, f"search ({tgt})", in_fight=timecost.in_combat(st))
        facts.append(tf[0])
        extra = [f for f in tf[1:] if f["type"] in ("WANDER", "CLOCK", "CLOCK_FULL", "WEATHER", "SCHEDULED_EVENT", "SUPPLY", "TOWN_EVENT", "weather_shift")]
        facts += extra
        g.pop("scene_pause", None)
        found = []
        if r["success"]:
            for c in bodies:
                tk = npc.templates()
                h = _hunt(sess, c, template_for(c.get("monster_key")), T)
                found.append(h)
                searched[c["id"]] = {"status": "done", "by": actor, "found": h}
                st["campaign"].setdefault("loot", []).append({"from": c["id"], "coin": h["coin"], "item": h["gear"], "found_by": actor})
            for k in keys:
                if k.startswith("area:"):
                    searched[k] = {"status": "done", "by": actor}
            facts.append({"type": "SEARCH_RESULT", "target": tgt, "success": True, "found": found, "minutes": secs // 60})
            facts += reveal_clue(sess, st, g, pk, area, via, actor)
        else:
            for k in keys:
                searched.setdefault(k, {"status": "failed"})["status"] = "failed"
            facts.append({"type": "SEARCH_RESULT", "target": tgt, "success": False, "found": [], "minutes": secs // 60, "text": T["failure_text"], "can_try_again": True})
        intr = None
        from beats import cancel
        if extra:
            intr = cancel(g, "time passing brought something into the scene")
        if intr:
            facts.append(intr)
        sess.log("SEARCH", actor=actor, data={"target": tgt, "ok": r["success"], "found": len(found)})
        narr = sess.redact([f for f in facts if not f.get("dm_only")])
        sess.log("FACT", actor=actor, data={"facts": narr})
    return {"ok": True, "success": r["success"], "summary": f"{a['name']} searches {tgt}: {'finds something' if r['success'] else 'nothing worth taking'} ({secs // 60} min)", "facts": facts}
