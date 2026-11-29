#!/usr/bin/env python3.11
"""npc_act.py: FB-17. An NPC DECISION runs through the real pipeline, not narrator improv.
  npc-act <npc_id> --situation "<text>" [--exit-ft N] [--watched] [--intimidated]
      tier hydration (T0 -> T1 when a template exists) -> mood band (rolled/pinned/ambient) -> agenda (wants / fears vs the situation) -> trust (attitude) and fear (band + intimidation)
      -> captive rules (restrained, recently intimidated, distance to exits, watched) -> priority filter weight = base x mood_matrix[band][category] x mods
      -> ONE logged weighted draw (the dice service) -> obey | stall | bargain | bolt | cry_out | attack | freeze, with a short rationale and the matrix row used.
  npc-act <npc_id> --opportunity slip_bonds [--bonds loose|ordinary|tight|expert] [--watched]
      the table-driven unprompted move (table T7, data/tables/npc_decisions.json): a logged d6 + modifiers -> row.  Replaces the narrator's bare d6.
Every fact carries provenance (prov_dm_only) so the strip prints [mood PANIC row 1] / [T7 d6=4].  All numbers live in data/tables/npc_decisions.json."""
import re
import common, creatures as C, mood as M, npc, social, game as G, abuse as AB

_STOP = {"the", "and", "you", "your", "with", "that", "this", "have", "will", "they", "them", "for", "are", "was", "his", "her", "him", "not", "but", "from", "what", "into", "out"}


def tbl():
    return common.load_static("tables/npc_decisions.json")


def _stems(text):
    return {w[:5] for w in re.findall(r"[a-z']+", (text or "").lower()) if len(w) > 3 and w not in _STOP}


def _has(rec, name):
    return any((c.get("name") if isinstance(c, dict) else c) == name for c in rec.get("conditions", []))


def _intimidated(rec):
    return any("intimidation" in str(h.get("event", "")) and h.get("to") != h.get("from") for h in (rec.get("mood") or {}).get("history", []))


def decision_tag(band, row):
    return {"src": "matrix", "short": f"mood {band} row {row}", "long": f"ENGINE:matrix {band} row {row}"}


def table_tag(tid, die, value, row):
    return {"src": "table", "short": f"{tid} {die}={value}", "long": f"ENGINE:table {tid} {die}={value} row {row}"}


def _free_hands(rec, c):
    return not _has(rec, "restrained") and not (c and "restrained" in (c.get("conditions") or {}))


def _combatant_of(st, rec):
    for c in (st.get("encounter") or {}).get("combatants", {}).values():
        if c.get("npc_id") == rec["id"] or c["id"] == rec["id"]:
            return c
    return None


def weigh(rec, band, situation="", exit_ft=None, watched=False, intimidated=None, can_attack=True, abuse_stage=None, extra=None):
    """-> (weights {option: w}, notes [(text, public)], inputs). Pure: no dice."""
    T = tbl()
    mx = M.matrix()["matrix"][band]
    ag = rec.get("agenda") or {}
    restrained = _has(rec, "restrained")
    captive = _has(rec, "captive") or rec.get("status") == "captured"
    ab = abuse_stage or "fear"                                   # FB-18.2: fear-based cooperation fades once the NPC is numb / snapping
    intim = _intimidated(rec) if intimidated is None else bool(intimidated)
    if intimidated is None and AB.tbl()["stage_idx"][ab] >= 2:
        intim = False
    att = ag.get("attitude_to_party", "neutral")
    trust = C.ATTITUDES.index(att) - 2 if att in C.ATTITUDES else 0
    fear = T["fear_by_band"][band] + (1 if intim else 0)
    exit_ft = T["default_exit_ft"] if exit_ft is None else exit_ft
    sit = _stems(situation)
    fears_hit = bool(sit & _stems(ag.get("fears")))
    wants_hit = bool(sit & (_stems(ag.get("wants")) | _stems(ag.get("price"))))
    notes = [(f"mood {band} row {M.bands().index(band) + 1}: " + ", ".join(f"{k} x{mx[v['cat']]}" for k, v in T["options"].items() if mx[v["cat"]] != 1.0), False)]
    active = []
    if restrained: active.append("restrained")
    if captive: active.append("captive")
    if intim: active.append("intimidated")
    if watched: active.append("watched")
    if ab != "fear": active.append("abuse_" + ab)
    if fears_hit: active.append("fears_hit")
    if wants_hit: active.append("wants_hit")
    if not can_attack: active.append("no_attacks")
    pub = {"abuse_resigned": "worn down by rough treatment", "abuse_numb": "numb from rough treatment", "abuse_snap": "past breaking point", "restrained": "bound hand and foot", "captive": "a prisoner", "intimidated": "recently threatened", "watched": "under watch", "fears_hit": "the words touch a fear",
           "wants_hit": "the words touch what they want", "no_attacks": "no weapon to hand"}
    for a in active:
        notes.append((f"{a}: " + ", ".join(f"{k} x{v}" for k, v in T["mods"][a].items()), True))
    if trust:
        notes.append((f"trust {trust:+d} ({att})", True))
    if "bolt" in T["options"]:
        em = next(m for lim, m in T["exit_ft"] if exit_ft <= lim)
        notes.append((f"exit {exit_ft} ft: bolt x{em}", True))
    w = {}
    opts, mods = dict(T["options"]), T["mods"]
    if extra:                                                    # A6: the challenge ladder joins the draw (opt-in; authority NPC that noticed an intruder)
        import challenge as _CH
        opts.update(extra)
        mods = {**mods, **{k: {**mods.get(k, {}), **v} for k, v in _CH.extra_mods().items()}}
    for k, o in opts.items():
        x = o["base"] * mx[o["cat"]]
        for a in active:
            x *= mods[a].get(k, 1.0)
        x *= max(0.1, 1 + trust * T["mods"]["trust_per_step"].get(k, 0.0))
        if k == "bolt":
            x *= next(m for lim, m in T["exit_ft"] if exit_ft <= lim)
        w[k] = round(x, 4)
    return w, notes, {"band": band, "row": M.bands().index(band) + 1, "restrained": restrained, "captive": captive, "intimidated": intim, "trust": trust, "fear": fear, "exit_ft": exit_ft,
                      "pub": [pub[a] for a in active if a in pub], "abuse": ab}


def act(sess, ref, situation="", exit_ft=None, watched=False, intimidated=None, acts=(), noticed=False):
    if not situation or not situation.strip():
        return {"ok": False, "summary": "npc-act needs --situation \"<what is happening to them>\" (or --opportunity slip_bonds)", "facts": [{"type": "NEEDS_SITUATION"}]}
    T = tbl()
    with sess.mutate("npc-act") as st:
        g = sess.game(st)
        rec, created, err = social.resolve_npc(sess, st, g, ref)
        if err:
            return {"ok": False, "summary": err["type"], "facts": [err]}
        if rec.get("role") == "pc":
            return {"ok": False, "summary": f"{rec['name']} is a player character: players decide for themselves", "facts": [{"type": "NOT_AN_NPC", "target": rec["id"]}]}
        tier0 = rec.get("tier") or "T0"
        hydrated_now = False
        if not rec.get("hydrated") and rec.get("template"):
            rec = npc.hydrate_record(rec)
            rec["tier"] = "T1" if tier0 in (None, "T0") else tier0
            hydrated_now = True
        ab_facts = []
        for act_ in list(acts) + [x for x in AB.acts_in(situation) if x not in acts]:     # FB-18.2: --act slap|grab|throw|threat|kindness, or detected in the situation text
            f_, pv = AB.bump(rec, act_, g["t"], sess.roller, who=rec["id"])
            ab_facts.append(f_)
        band = social.band_of(sess, st, rec)
        import challenge as _CH
        _extra = _CH.extra_options(rec, noticed)
        w, notes, inp = weigh(rec, band, situation, exit_ft, watched, intimidated, can_attack=bool(rec.get("attacks")), abuse_stage=AB.stage(rec, g["t"]), extra=_extra)
        if _extra:
            T = {**T, "options": {**T["options"], **_extra}}
        pick, x, tot = sess.roller.draw(w, who=rec["id"], context=f"npc-act: {situation[:60]}")
        sess.creatures.save(rec)
        tag = decision_tag(band, inp["row"])
        pub_why = ("; ".join(inp["pub"]) or "no special pressure")
        facts = [{"type": "NPC_DECISION", "target": rec["id"], "name": rec["name"], "decision": pick, "does": T["options"][pick]["says"], "tier": rec["tier"] or "T0", "because": pub_why,
                  "source": "ENGINE:matrix", "prov_dm_only": tag, "band_dm_only": band, "matrix_row_dm_only": inp["row"], "category_dm_only": T["options"][pick]["cat"],
                  "weights_dm_only": w, "draw_dm_only": {"x": round(x, 4), "of": round(tot, 4)}, "rationale_dm_only": [n for n, _ in notes], "trust_dm_only": inp["trust"],
                  "fear_dm_only": inp["fear"], "agenda_dm_only": {"wants": rec["agenda"].get("wants"), "fears": rec["agenda"].get("fears")}, "hydrated_now_dm_only": hydrated_now, "abuse_dm_only": inp["abuse"]}]
        if _extra and pick in _extra:
            facts[0]["challenge_dm_only"] = _CH.follow_up(pick)
        facts += ab_facts[-1:]
        sess.log("NPC", actor=rec["id"], data={"event": "npc-act", "decision": pick, "band": band, "row": inp["row"], "situation": situation[:120], "draw": round(x, 4)})
    return {"ok": True, "summary": f"{rec['name']} {T['options'][pick]['says']} ({pub_why})", "facts": facts}


def opportunity(sess, ref, move="slip_bonds", bonds="ordinary", watched=False):
    T = tbl()["opportunity"]["T7"]
    mv = T["moves"].get(move)
    if not mv:
        return {"ok": False, "summary": f"unknown opportunity {move!r}; known: {', '.join(T['moves'])}", "facts": [{"type": "BAD_OPPORTUNITY", "move": move}]}
    with sess.mutate("npc-act") as st:
        g = sess.game(st)
        rec, created, err = social.resolve_npc(sess, st, g, ref)
        if err:
            return {"ok": False, "summary": err["type"], "facts": [err]}
        c = _combatant_of(st, rec)
        if _free_hands(rec, c) and move == "slip_bonds":
            return {"ok": True, "summary": f"{rec['name']} is not bound: nothing to slip", "facts": [{"type": "NPC_OPPORTUNITY", "target": rec["id"], "move": move, "result": "not bound", "rolled": False}]}
        band = social.band_of(sess, st, rec)
        state = rec.setdefault("dm_only", {}).setdefault("npc_state", {})
        prog = state.get("bond_progress", 0)
        M_ = mv["mods"]
        mods = [(f"bonds {bonds}", M_["bonds"].get(bonds, 0))]
        if watched: mods.append(("watched", M_["watched"]))
        if M_.get(band): mods.append((f"mood {band}", M_[band]))
        if prog: mods.append(("earlier progress", M_["per_progress"] * prog))
        r = sess.roller.roll(T["dice"], who=rec["id"], context=f"T7 {move} ({bonds}{', watched' if watched else ''})")
        nat = r["total"]
        total = nat + sum(m for _, m in mods)
        row_i, row = 0, mv["rows"][0]
        for i, rw in enumerate(mv["rows"]):
            if total >= rw[0]:
                row_i, row = i, rw
        outcome = row[2]
        if outcome == "progress":
            state["bond_progress"] = prog + 1
        elif outcome == "free":
            state["bond_progress"] = 0
            rec["conditions"] = [x for x in rec.get("conditions", []) if (x.get("name") if isinstance(x, dict) else x) != "restrained"]
            if c is not None:
                c.get("conditions", {}).pop("restrained", None)
        sess.creatures.save(rec)
        die = T["dice"].lstrip("1")
        tag = table_tag("T7", die, nat, row_i + 1)
        facts = [{"type": "NPC_OPPORTUNITY", "target": rec["id"], "name": rec["name"], "move": move, "result": row[1], "outcome": outcome, "rolled": True, "source": "ENGINE:table", "prov_dm_only": tag,
                  "table_dm_only": {"id": "T7", "name": T["name"], "die": die, "natural": nat, "mods": [list(m) for m in mods], "total": total, "row": row_i + 1}}]
        sess.log("NPC", actor=rec["id"], data={"event": "opportunity", "move": move, "natural": nat, "total": total, "outcome": outcome})
    return {"ok": True, "summary": f"{rec['name']} tries to {mv['label']}: {row[1]}", "facts": facts}


# ------------------------------------------------------------------ FB-24: combat turn of a JOINED ALLY
def combat_weigh(rec, c, band, rules, abuse_stage, intimidated, can_attack):
    """-> (weights, notes, inputs). Pure: no dice."""
    T = tbl()["combat"]
    mx = M.matrix()["matrix"][band]
    att = (rec.get("agenda") or {}).get("attitude_to_party", "neutral")
    trust = C.ATTITUDES.index(att) - 2 if att in C.ATTITUDES else 0
    fear = tbl()["fear_by_band"][band] + (1 if intimidated else 0)
    sidx = AB.tbl()["stage_idx"][abuse_stage]
    active = []
    if intimidated: active.append("threatened")
    if c["hp"] * 2 <= c["max_hp"]: active.append("hurt")
    if abuse_stage != "fear": active.append("abuse_" + abuse_stage)
    if sidx >= 1 and intimidated: active.append("threatened_abused")
    if not can_attack: active.append("no_attacks")
    if any(0 < o["hp"] * 2 <= o["max_hp"] or o["hp"] <= 0 and not o["dead"] for o in rules.allies_of(c)): active.append("ally_hurt")
    w, notes = {}, [(f"mood {band}: " + ", ".join(f"{k} x{mx[v['cat']]}" for k, v in T["options"].items() if mx[v["cat"]] != 1.0), False)]
    for a in active:
        notes.append((f"{a}: " + ", ".join(f"{k} x{v}" for k, v in T["mods"][a].items()), True))
    notes.append((f"trust {trust:+d} ({att}), fear {fear}", True))
    for k, o in T["options"].items():
        x = o["base"] * mx[o["cat"]]
        for a in active:
            x *= T["mods"][a].get(k, 1.0)
        x *= max(0.1, 1 + trust * T["mods"]["trust_per_step"].get(k, 0.0))
        w[k] = round(x, 4)
    sn = T["snap_weight"][abuse_stage] * (T["snap_threatened_mult"] if intimidated else 1.0)
    if sn > 0:
        w["snap"] = round(sn, 4)
        notes.append((f"snap chance from abuse stage {abuse_stage}" + (" while recently threatened" if intimidated else ""), True))
    return w, notes, {"band": band, "row": M.bands().index(band) + 1, "trust": trust, "fear": fear, "stage": abuse_stage, "active": active, "threatened": bool(intimidated)}


def order_choice(words):
    W = tbl()["combat"]["order"]["words"]
    t = (words or "").lower()
    hits = {k: min((t.find(w) for w in ws if w in t), default=None) for k, ws in W.items()}
    hits = {k: v for k, v in hits.items() if v is not None}
    return min(hits, key=hits.get) if hits else None


def combat_turn(sess, ref, situation="", order=None, threatened=None, execute=True, end_turn=False):
    import ai as AI, grid
    T = tbl()["combat"]
    with sess.mutate("npc-act") as st:
        g = sess.game(st)
        rules = sess.rules(st)
        try:
            c = rules.c(ref)
        except Exception as e:
            return {"ok": False, "summary": str(e), "facts": [{"type": "NOT_FOUND", "target": ref}]}
        if not c.get("ally"):
            return {"ok": False, "summary": f"{c['name']} is not a joined ally: `npc-join {c['id']}` first", "facts": [{"type": "NOT_AN_ALLY", "target": c["id"]}]}
        rid = c.get("npc_id") or c.get("creature_id")
        rec = sess.creatures.get(rid).d
        if c["dead"] or c["fled"] or c["hp"] <= 0 or rules.is_incapacitated(c):
            return {"ok": True, "summary": f"{c['name']} cannot act (down or incapacitated)", "facts": [{"type": "turn_skipped", "who": c["id"], "reason": "down or incapacitated"}]}
        ally = c["ally"]
        order = order or (ally.get("order") or {}).get("words")
        band = social.band_of(sess, st, rec)
        stage = AB.stage(rec, g["t"])
        intim = _intimidated(rec) if threatened is None else bool(threatened)
        w, notes, inp = combat_weigh(rec, c, band, rules, stage, intim, bool(c.get("attacks")))
        facts, graded = [], None
        pick = None
        if order and ally["controller"] != "none":
            want = order_choice(order)
            if want:
                O = T["order"]
                p = O["obey_base"] + inp["trust"] * O["per_trust"] + inp["fear"] * O["per_fear"]
                if want == "fight" and inp["fear"] >= 2: p -= O["fight_fear_penalty"]
                if stage == "snap": p -= O["snap_penalty"]
                p = max(O["floor"], min(O["cap"], p))
                res, x, tot = sess.roller.draw({"obey": p, "balk": 1 - p}, who=c["id"], context=f"ally obeys order '{order[:40]}'")
                graded = {"order": order, "wants": want, "p_obey": round(p, 3), "draw": round(x, 4), "result": res}
                if res == "obey":
                    pick = want
        src = "order" if pick else "matrix"
        x = tot = 0
        if pick is None:
            pick, x, tot = sess.roller.draw(w, who=c["id"], context=f"ally combat turn: {(situation or 'combat')[:60]}")
        ally.pop("order", None)
        tag = decision_tag(band, inp["row"])
        if src == "order":
            tag = {"src": "order", "short": f"order p={graded['p_obey']}", "long": f"ENGINE:order obey p={graded['p_obey']}"}
        says = T["options"][pick]["says"] if pick in T["options"] else "snaps: refuses and lashes out at whoever is near"
        pub = "; ".join(inp["active"]) or "no special pressure"
        facts.append({"type": "ALLY_DECISION", "target": c["id"], "name": c["name"], "decision": pick, "does": says, "because": pub, "source": "ENGINE:order" if src == "order" else "ENGINE:matrix", "prov_dm_only": tag,
                      "weights_dm_only": w, "draw_dm_only": {"x": round(x, 4), "of": round(tot, 4)}, "rationale_dm_only": [n for n, _ in notes], "order_dm_only": graded, "abuse_dm_only": stage,
                      "controller": ally["controller"]})
        out = {"who": c["id"], "name": c["name"], "facts": facts, "reasoning": [], "tables": {}, "public": []}
        summary = f"{c['name']} {says} ({pub})"
        if execute:
            ai_ = AI.AI(rules, sess.roller)
            prof = ai_.profile(c)
            foes = ai_.enemies(c, include_down=True)
            cells = rules.reachable(c) if c["pos"] else {None: (0, [])}
            if pick == "fight":
                if not foes:
                    summary = f"{c['name']} has no foes to fight"
                else:
                    ctx_ = ai_.context(c, foes, cells)
                    opts = [a for a in c["attacks"] if a.get("kind", "attack") == "attack"]
                    n = int(c.get("attacks_per_action") or 1)
                    if opts:
                        r_ = ai_.do_attacks(c, prof, opts, n, foes, cells, ctx_, out)
                        summary = f"{c['name']} fights: " + "; ".join(out["public"] or [r_.get("summary", "")])
                    else:
                        summary = f"{c['name']} has no weapon to hand"
            elif pick == "defend":
                c["dodging"] = True; c["action_used"] = True
                facts.append({"type": "dodge", "who": c["id"]})
            elif pick == "cower":
                c["action_used"] = True
                facts.append({"type": "cower", "who": c["id"]})
            elif pick == "flee":
                ai_.flee(c, prof, out)
                summary = out.get("summary") or summary
            elif pick == "help":
                hurt = sorted([o for o in rules.allies_of(c) if (0 < o["hp"] < o["max_hp"]) or (o["hp"] <= 0 and not o["dead"])], key=lambda o: (o["hp"] > 0, o["hp"] / max(1, o["max_hp"])))
                c["action_used"] = True
                if hurt and hurt[0]["hp"] <= 0 and not hurt[0].get("stable"):
                    r_ = rules.stabilize(hurt[0])
                    facts += r_["facts"]; summary = f"{c['name']} reaches {hurt[0]['name']} and steadies them (stabilized)"
                elif hurt:
                    facts.append({"type": "HELP_ACTION", "who": c["id"], "target": hurt[0]["id"], "note": "Help action: the ally has Advantage on their next attack roll against a foe within 5 ft of him, or on a check (narrator applies)"})
                    summary = f"{c['name']} moves to help {hurt[0]['name']}"
                else:
                    summary = f"{c['name']} looks for someone to help"
            elif pick == "snap":
                c["action_used"] = True
                near = sorted([o for o in rules.allies_of(c) if o["pos"] and c["pos"]], key=lambda o: grid.dist_ft(c["pos"], o["pos"], rules.mode()))
                facts.append({"type": "ALLY_SNAPS", "who": c["id"], "name": c["name"], "nearest": near[0]["id"] if near else None,
                              "note": "he breaks: the narrator decides what he does (shouts, shoves, refuses); no attack was made by the engine"})
            facts += out["facts"] if out["facts"] is not facts else []
        if end_turn and rules.current() and rules.current()["id"] == c["id"]:
            nxt = rules.end_turn(); facts += nxt["facts"]
        sess.creatures.save(rec)
        sess.log("NPC", actor=rec["id"], data={"event": "ally-turn", "decision": pick, "src": src, "band": band, "draw": round(x, 4)})
    return {"ok": True, "summary": summary, "facts": facts}
