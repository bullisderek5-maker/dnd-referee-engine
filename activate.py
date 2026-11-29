#!/usr/bin/env python3.11
"""activate.py: the PREGAME CHECK-OFF (BLUEPRINT 3e/3f; PDF 'DM Pre-Game Check-Off').  `activate <campaign> [--party NAMES]` runs the A-F checklist, each item
PASS / FAIL / WARN and logged; any FAIL blocks `go`.  `activate --new <name>` is BUILD mode: it generates the missing world/route/tables/cast first.
Nothing is narrated before `go`; the first output is the OPENING FACT PACKET built from the authored strong start + the rolled world seed.
"""
import copy, json, os, time

import common, dice, creatures as C, pc_records as P, npc, moves, mood as M, eventlog, clock, weather as W, scenes, director as D, xp as XP, route, budget
import campaign_builder as CB, monsters, pack as PK, ai as AI, features as F, report as RP, timecost, transcript

# Optional external references. Point these at your own rules library / house-rulings file via env vars;
# both are OPTIONAL and the check-off degrades gracefully (WARN, not FAIL) when they are absent.
LIBRARY_INDEX = os.environ.get("DND_LIBRARY_INDEX", os.path.join(common.ENGINE_DIR, "house_rules", "LIBRARY_INDEX.md"))
RULINGS = os.environ.get("DND_RULINGS", os.path.join(common.ENGINE_DIR, "house_rules", "table_standing_rulings.md"))
TEST_STATUS = os.path.join(common.ENGINE_DIR, "reports", "test_status.json")


class Board:
    def __init__(self, session):
        self.items, self.s = [], session

    def add(self, cid, title, status, detail="", fix=""):
        self.items.append({"id": cid, "title": title, "status": status, "detail": detail, "fix": fix})
        self.s.log("SESSION", data={"check": cid, "status": status, "detail": detail[:240], "fix": fix[:160]}, dm=True)

    @property
    def fails(self):
        return [i for i in self.items if i["status"] == "FAIL"]

    def render(self):
        mark = {"PASS": "[PASS]", "FAIL": "[FAIL]", "WARN": "[WARN]"}
        lines = []
        try:                                     # FB-170: show the campaign's two-word codename atop the board
            import scope
            cn = scope.codename()
            if cn:
                lines.append(f"=== {cn} ===")
        except Exception:
            pass
        for i in self.items:
            lines.append(f"{mark[i['status']]} {i['id']:<3} {i['title']}" + (f" -- {i['detail']}" if i["detail"] else "") + (f"\n        FIX: {i['fix']}" if i["status"] == "FAIL" and i["fix"] else ""))
        return "\n".join(lines)


def _pc_core(rec):
    st = rec["stats"]
    return {"ac": st["ac"], "hp_max": st["hp"]["max"], "pb": st["pb"], "level": st.get("level"), "abilities": {a: st["abilities"][a]["score"] for a in C.ABIL},
            "attack_bonus": [a["bonus"] for a in rec["attacks"]], "resources_max": {k: v["max"] for k, v in rec["resources"].items()}, "speed": st["speed"]}


def run_activation(sess, campaign, party, new, template, dice_mode, seed_world, status_only=False, pressure=None, make_report=None, open_pdf=False, want_pdf=True, dice_all=None):
    import dicemode
    if not status_only and getattr(sess, "require_dice_mode", False) and not dice_all and not dice_mode:
        # FB-27: refuse BEFORE anything changes: the DM must ask the table first
        return {"ok": False, "board": "REFUSED", "items": [], "fails": [], "report": None, "needs": "dice_mode", "question": dicemode.QUESTION,
                "text": "DICE MODE NOT CHOSEN. Ask the table: " + dicemode.QUESTION + "\nThen re-run: activate <campaign> --dice player   (dice mode: players roll)  |  --dice engine   (no-dice mode: the engine rolls everything)  |  --dice-mode sample_a=player,sample_c=engine",
                "summary": "ACTIVATION REFUSED: dice mode not chosen. Ask the table: " + dicemode.QUESTION}
    st0 = sess.store.load()
    root = sess.campaigns_root
    # FB-148: a progressed save is never reseeded or cleared by a plain activate. A scope id is translated to the pack id the
    # save belongs to (`activate demo_pass` == `activate demo_build_test`); any other name on a progressed save is refused.
    g0 = ((st0 or {}).get("campaign") or {}).get("game") or {}
    progressed = (not status_only and not new and g0.get("t") is not None and (g0.get("session_no") or 0) >= 1)
    if progressed and g0.get("campaign") and g0.get("campaign") != campaign:
        try:
            import scope as SC
            ent = SC.registry().get(campaign)
            if isinstance(ent, dict) and ent.get("pack") == g0.get("campaign"):
                campaign = g0["campaign"]
        except Exception:
            pass
    is_pack = (not os.path.isdir(CB.campaign_dir(campaign, root))) and os.path.exists(os.path.join(PK.pack_dir(campaign), "pack.json")) and not new
    if progressed and g0.get("campaign") and g0.get("campaign") != campaign:      # the FB-148 wipe: a progressed save under ANOTHER name gets g.clear()
        why = f"this save belongs to campaign '{g0.get('campaign')}', not '{campaign}'"
        return {"ok": False, "board": "REFUSED", "items": [], "fails": [], "report": None, "needs": "resume",
                "text": f"ACTIVATION REFUSED (FB-148): {why} (session {g0.get('session_no')}, clock already running). Nothing was changed.\n"
                        f"To carry on: `campaign open <scope>` then `resume-brief` / `resume-brief ack`, or `activate {g0.get('campaign')}`.\n"
                        "To deliberately start over: `activate <campaign> --new` (a snapshot is taken first).",
                "summary": f"ACTIVATION REFUSED (FB-148): {why}; nothing changed"}
    if not status_only:
        pre_activation_backup(sess)                       # FB-49: the whole scope dir is copied aside BEFORE anything can change
        try:                                              # FB-148: plus an event-log snapshot of the exact state, restorable by index
            sess.events.snapshot(json.loads(json.dumps(st0)), label=f"pre-activate {campaign}{' --new' if new else ''}")
        except Exception:
            pass
    with sess.mutate("activate" if not status_only else "status") as st:
        g = sess.game(st)
        # FB-49: re-activating a campaign that is already seeded RESUMES it (clock, XP, flags, clocks, weather, pack state are kept); only `--new` or a first activation seeds a world
        resuming = bool(not status_only and not new and is_pack and g.get("campaign") == campaign and g.get("t") is not None and (g.get("opening") is not None or (g.get("xp") or {}).get("events") or (g.get("weather") or {}).get("today") and isinstance(g.get("xp"), dict))   # FB-112: a seeded world (clock + weather + XP ledger) resumes even before the first XP event or after `opening` was cleared
                        and g.get("session_no", 0) >= 1 and (st.get("campaign", {}).get("pack") or {}).get("id") == campaign)
        board = Board(sess)
        # ---------------------------------------------------------------- M1 MODE
        if not status_only:
            if g.get("campaign") != campaign:
                keep = {"mode": g["mode"]}
                g.clear(); g.update(clock.new_game())
            g["mode"] = "DM" if g["mode"] != "live" else "live"
            g["session_no"] = g.get("session_no", 0) + 1
            g["session"] = f"G{g['session_no']:03d}"
            g["campaign"] = campaign
            sess.log("SESSION", data={"event": "SESSION_START", "session": g["session"], "campaign": campaign, "new": bool(new)})
            g["board"] = None
            g.pop("opening", None)
        board.add("M1", "Mode DM, new session id, SESSION_START logged", "PASS", f"session {g['session']} (control passes to the narrator contract + engine)")
        built = []
        # ---------------------------------------------------------------- BUILD mode
        if new and not status_only:
            built = CB.build(campaign, template or "mountain_pass", root)
            made = CB.create_cast_records(campaign, sess.creatures, root=root)
            board.add("B3", "BUILD mode: what had to be generated", "PASS", f"{len(built)} campaign parts, {len(made)} cast records generated (flavour still to author: generated=true)")
        camp = CB.load(campaign, root) if not is_pack else {"campaign": pack_campaign_def(PK.load(campaign)), "spine": None, "cast": None}
        cdef = camp["campaign"] or {}
        # ---------------------------------------------------------------- A WHO IS PLAYING
        names = party or g.get("party") or cdef.get("party") or []
        if isinstance(names, str):
            names = [n.strip() for n in names.split(",") if n.strip()]
        ids, levels, a_fail = [], [], False
        if not names:
            board.add("A1", "Players present, characters chosen, party size and level", "FAIL", "no party given", "pass --party sample_a,sample_b (or set campaign.party)")
            a_fail = True
        for nm in names:
            try:
                fresh = P.build(nm)
            except KeyError as e:
                if sess.creatures.exists(nm):
                    fresh = sess.creatures.get(nm).d
                else:
                    board.add("A2", f"Record for {nm}", "FAIL", str(e), "build a PC record generator or import a character data module")
                    a_fail = True
                    continue
            cid = fresh["id"]
            sheet = P.sheet_for(nm) if nm in ("sample_a", "sample_b", "sample_b") else None
            probs = P.verify_against_sheet(fresh, sheet) if sheet else []
            if sess.creatures.exists(cid):
                stored = sess.creatures.get(cid).d
                if _pc_core(stored) != _pc_core(fresh):
                    diffs = [k for k, v in _pc_core(fresh).items() if _pc_core(stored).get(k) != v]
                    probs.append(f"stored record differs from the data module in: {', '.join(diffs)}")
            if probs:
                board.add("A2", f"{cid} record matches its sheet/data module", "FAIL", "; ".join(probs)[:300], f"rebuild the record from the data module: `pc-import {nm} --force`")
                a_fail = True
            else:
                if not sess.creatures.exists(cid):
                    sess.creatures.save(fresh)
                board.add("A2", f"{cid} record matches its sheet/data module", "PASS", f"attack {fresh['attacks'][0]['bonus']:+d}, AC {fresh['stats']['ac']}, HP {fresh['stats']['hp']['max']}" if fresh["attacks"] else "")
            found, rdiffs = P.reconcile_with_pcs_json(fresh)
            if found:
                board.add("A2", f"{cid} agrees with engine/pcs/*.json (simulator schema)", "WARN" if rdiffs else "PASS", "; ".join(rdiffs)[:240] if rdiffs else "level, abilities, AC, HP, speed, saves, attack bonuses identical")
            ids.append(cid); levels.append(fresh["stats"].get("level") or 1)
        if names and not a_fail:
            lvl = int(round(sum(levels) / len(levels)))
            spread = max(levels) - min(levels)
            board.add("A1", "Players present, characters chosen, party size and level", "WARN" if spread > 2 else "PASS",
                      f"{len(ids)} PCs: {', '.join(ids)}; party level {lvl}" + (f" (spread {spread}: encounters scale to the average; consider levelling)" if spread > 2 else ""))
            dm_fail = None
            if not status_only:
                g["party"] = ids; g["party_level"] = lvl
                players_ = {i: sess.creatures.get(i).d.get("player") for i in ids}
                try:
                    chosen_, missing_ = dicemode.resolve(dice_all, dice_mode, ids, players_)
                except ValueError as e:
                    chosen_, missing_, dm_fail = {}, list(ids), str(e)
                if chosen_ and not missing_:
                    g["dice_mode_by_id"] = {i: chosen_[i] for i in ids}
                    g["dice_mode"] = {players_.get(i) or i: chosen_[i] for i in ids}
                    g["dice_mode_chosen"] = True
                    sess.log("SESSION", data={"event": "DICE_MODE", "modes": g["dice_mode_by_id"], "at": "activate"})
                    try:
                        import transcript
                        transcript.log_strip(sess, "activate", ["DICE MODE CHOSEN: " + ", ".join(f"{i}={'dice (player rolls)' if m == 'player' else 'no-dice (engine rolls)'}" for i, m in g["dice_mode_by_id"].items())])
                    except Exception:
                        pass
                else:
                    for k_ in ("dice_mode", "dice_mode_by_id", "dice_mode_chosen"):
                        g.pop(k_, None)
                    dm_fail = dm_fail or (f"dice mode missing for {', '.join(missing_)}" if chosen_ else "")
            board.add("A3", "Starting HP, resources, conditions; dice mode per player", "PASS",
                      "; ".join(f"{i}: HP {sess.creatures.get(i).d['stats']['hp']['current']}/{sess.creatures.get(i).d['stats']['hp']['max']}" for i in ids) + f"; {dicemode.summary_text(g)}")
            if g.get("dice_mode_chosen"):
                board.add("A4", "Dice mode or no-dice mode chosen explicitly (DM asked the table)", "PASS", dicemode.summary_text(g))
            elif getattr(sess, "require_dice_mode", False):
                board.add("A4", "Dice mode or no-dice mode chosen explicitly (DM asked the table)", "FAIL", (dm_fail + "; " if dm_fail else "") + "ask the table: " + dicemode.QUESTION,
                          "`dice-mode --dice player|engine` (or --dice-mode id=player,id2=engine), then `status`")
            else:
                board.add("A4", "Dice mode or no-dice mode chosen explicitly (DM asked the table)", "WARN", "not chosen (library default: dice mode behaviour, supplied dice honoured)")
        elif a_fail:
            board.add("A3", "Starting HP, resources, conditions; dice mode per player", "FAIL", "blocked by A1/A2", "fix the party first")
        # ---------------------------------------------------------------- B GAME EXISTS
        spine, cast = camp.get("spine"), camp.get("cast")
        b_probs = []
        if is_pack:
            p = PK.load(campaign)
            b_probs = PK.validate(p)
            board.add("B1", "Campaign/one-shot file exists and validates", "FAIL" if b_probs else "PASS", f"pack {campaign}: " + (f"{len(b_probs)} problems: {b_probs[:3]}" if b_probs else "pack-validate clean"), "fix pack.json (pack-validate)")
        else:
            gp = CB.gaps(campaign, root)
            sp_probs = D.validate_spine(spine) if spine else ["no spine"]
            b_probs = gp + sp_probs
            board.add("B1", "Campaign/one-shot file exists and validates", "FAIL" if b_probs else "PASS", (f"{len(b_probs)} problems: {b_probs[:3]}" if b_probs else f"{campaign}: spine valid"),
                      f"run `activate --new {campaign}` (BUILD mode) to generate the missing parts")
        ok_ev, msg_ev = sess.events.verify()
        ok_au, msg_au = dice.AuditLog().verify()
        carry = bool(sess.events.meta()["n"] > 5 and st0 and (st0.get("campaign", {}).get("game") or {}).get("opening"))
        board.add("B2", "New, or carrying on? snapshot + campaign log found; hash chain verifies", "PASS" if (ok_ev and ok_au) else "FAIL", f"event log: {msg_ev}; audit log: {msg_au}; " + ("carrying on" if carry and status_only else "fresh start / new session"),
                  "restore the last good snapshot (events snapshot index) or start fresh")
        if not new:
            gp2 = CB.gaps(campaign, root) if not is_pack else []
            board.add("B3", "How much has to be built? (gap report)", "FAIL" if gp2 else "PASS", f"{len(gp2)} gaps: {gp2}" if gp2 else "nothing missing", f"`activate --new {campaign}`")
        # ---------------------------------------------------------------- C WORLD
        region = cdef.get("region", "mountain")
        c1 = region in W.profiles()
        board.add("C1", "World built: region, locations, calendar, weather profile", "PASS" if c1 else "FAIL", f"region {region}; " + (f"{len(spine['graph'])} locations" if spine else "pack areas"),
                  f"add a weather profile named {region!r} in data/weather_profiles.json or change campaign.region")
        # ---------------------------------------------------------------- D ROUTE
        cast_ids = {n["id"] for n in (cast or {}).get("npcs", [])}
        cur = g.get("checkpoint", 1)
        if is_pack:
            for cid_, ttl in (("D1", "Main azimuth"), ("D2", "Checkpoints with gate/tables/NPCs/triggers/clues/rewards"), ("D3", "Two checkpoints ahead")):
                board.add(cid_, ttl, "PASS", "pack mode: areas, encounters, clocks and secrets in pack.json are the route")
        else:
            d1 = bool(spine and spine.get("azimuth", {}).get("destination"))
            board.add("D1", "Main azimuth: start, destination, direction", "PASS" if d1 else "FAIL", "azimuth defined: start, destination and direction present (contents sealed)" if d1 else "", "author spine.azimuth")
            allp = []
            for cp in route.checkpoints(spine or {"checkpoints": []}):
                allp += route.missing_parts(cp, cast_ids)
            board.add("D2", "Checkpoints 1..N each with gate, event table, enemy table, NPC list, triggers, clues, rewards", "FAIL" if allp else "PASS",
                      (f"{len(allp)} problems: {allp[:3]}" if allp else f"{len(route.checkpoints(spine))} checkpoints complete"), "generate from templates (BUILD mode), then author flavour")
            ok_la, la = route.lookahead(spine or {"checkpoints": []}, cur, cast_ids)
            board.add("D3", f"DM is two checkpoints ahead (checkpoint {cur}, {cur + 1}, {cur + 2} complete)", "PASS" if ok_la else "FAIL", f"{len(la)} problems: {la[:3]}" if la else "look-ahead satisfied", "build the next two checkpoints now")
        # ---------------------------------------------------------------- E CAST
        if is_pack:
            board.add("E1", "Every planned NPC and enemy has a record", "PASS", "pack mode: monsters come from the 2024 stat blocks + tactics profiles")
            board.add("E2", "Enemy plans: who fights where, triggers, escape/parley", "PASS", "pack encounters + parley table")
            board.add("E3", "Scaled to party level", "PASS", "pack level scaling (`pack-load --level`)")
        else:
            missing, bad = [], []
            for n in (cast or {}).get("npcs", []):
                if not sess.creatures.exists(n["id"]):
                    missing.append(n["id"]); continue
                rec = sess.creatures.get(n["id"]).d
                if rec["tier"] in ("T1", "T2") and not rec["stats"]:
                    bad.append(f"{n['id']} has no sheet")
                if rec["mood"].get("lean") is None or not rec["agenda"].get("wants"):
                    bad.append(f"{n['id']} lacks mood lean/agenda")
                if "triggers" not in rec or (n.get("role") == "boss" and not rec["triggers"]):
                    bad.append(f"{n['id']} lacks triggers")
            enemies_missing = []
            for cp in route.checkpoints(spine or {"checkpoints": []}):
                for e in cp.get("enemy_table", {}).get("entries", []):
                    for u in e["units"]:
                        try:
                            monsters.get(u["monster"])
                        except Exception:
                            enemies_missing.append(u["monster"])
            e1 = missing + bad + [f"enemy {m} not in monster DB" for m in enemies_missing]
            board.add("E1", "Every planned NPC and enemy has a record: health, moves, equipment, mood lean, agenda, triggers", "FAIL" if e1 else "PASS", f"{len(e1)} problems: {e1[:4]}" if e1 else f"{len((cast or {}).get('npcs', []))} cast records + enemy stat blocks OK",
                      "hydrate from templates: `activate --new` (stored, never re-rolled)")
            plans, rating_bad, e2 = [], [], []
            size = max(2, min(5, len(ids) or 2))
            lvl = g.get("party_level") or cdef.get("party_level", 5)
            for cp in route.checkpoints(spine or {"checkpoints": []}):
                if not cp.get("triggers"):
                    e2.append(f"{cp['id']}: no triggers")
                try:
                    for e in cp["enemy_table"]["entries"]:
                        pl = budget.apply_dials(budget.build(e, lvl, size, band=cp["enemy_table"].get("band", "moderate"), boss=bool(e.get("boss"))), "high")
                        plans.append((cp["id"], e["id"], pl["xp"], pl["rating"], pl["dials"]))
                        if pl["rating"] == "over budget":
                            rating_bad.append(f"{cp['id']}/{e['id']}")
                        for u in pl["units"]:
                            if monsters.cr_value(monsters.get(u["monster"])["cr"]) > budget.cr_cap(lvl):
                                rating_bad.append(f"{cp['id']}/{e['id']}: {u['monster']} above the boss CR cap")
                except Exception as ex:
                    e2.append(f"{cp['id']}: enemy plan failed: {ex}")
            board.add("E2", "Enemy plans: who fights where, what starts a fight, escape/parley", "FAIL" if e2 else "PASS", f"{len(e2)} problems: {e2[:3]}" if e2 else f"{len(plans)} enemy plans built from the budget table", "build from the budget table")
            board.add("E3", f"Scaled to party level {lvl}, size {size}", "FAIL" if rating_bad else "PASS", f"over budget / above CR cap: {rating_bad}" if rating_bad else f"all {len(plans)} plans at or under High; boss cap CR <= {budget.cr_cap(lvl)}", "apply the scaling dials")
        # ---------------------------------------------------------------- F RULES AND TRACKING
        pre = RP.prepare(campaign, getattr(sess, "extra_roots", ()), root, getattr(sess, "manifest_path", RP.MANIFEST))
        f1_ok = os.path.exists(LIBRARY_INDEX) and os.path.exists(RULINGS)
        sec = []
        for i in ids:
            for mid in sess.creatures.get(i).d.get("features", []):
                if moves.exists(mid) and not moves.get(mid)["verified"]:
                    sec.append(mid)
        board.add("F1", "Full rule sets loaded (2024 + legacy + books), standing rulings, house rules", "PASS" if f1_ok else "FAIL",
                  f"library index + table rulings found; rulings applied: DM-permission questions = YES, all rule sets open" + (f"; NOT in the library (secondary text, unverified): {sorted(set(sec))}" if sec else ""),
                  "the rules library is not configured (set DND_LIBRARY_INDEX / DND_RULINGS)")
        try:
            probs = moves.validate()
            AI.load_profiles(); mat = M.matrix()
            f2 = probs + ([] if set(mat["categories"]) == set(mat["matrix"]["STEADY"]) else ["mood matrix categories"])
            board.add("F2", "Move database, tactics profiles and mood matrix load", "FAIL" if f2 else "PASS", f"{len(moves.all_moves())} moves ({sum(1 for m in moves.all_moves().values() if m['verified'])} verified), {len(AI.load_profiles()[0])} tactics profiles, mood matrix {len(mat['bands'])} bands" if not f2 else str(f2),
                      "python3.11 engine/build_moves.py")
        except Exception as ex:
            board.add("F2", "Move database, tactics profiles and mood matrix load", "FAIL", str(ex), "rebuild from the rules library")
        smoke = _tracker_smoke(sess)
        board.add("F3", "Trackers alive: dice, action economy, conditions, concentration, clocks, XP, event log", "FAIL" if smoke else "PASS", str(smoke) if smoke else "all trackers answered their self-test", "block: repair the failing tracker")
        tp = sess.test_status_path or TEST_STATUS
        try:
            ts = RP.run_tests(pre["chash"], status_path=tp, trust=bool(sess.test_status_path), reuse_only=True)        # reuses the recorded run only when the code hash is identical; else runs the suite NOW
            f4_tests = ts.get("ok") and ts.get("count", 0) > 0
            t_detail = f"{ts.get('count')} tests {'passed' if ts.get('ok') else 'FAILED'} ({ts.get('when', '?')}{', code changed since this run' if ts.get('stale') else ', same code hash' if ts.get('reused') else ', run now'})"
        except Exception as ex:
            f4_tests, t_detail = False, f"test run failed to start: {ex}"
        bk = os.path.isdir(sess.store.bdir) and len(os.listdir(sess.store.bdir)) > 0
        board.add("F4", "Tests pass; backups exist; log chain verifies", "PASS" if (f4_tests and bk and ok_ev and ok_au) else "FAIL",
                  f"{t_detail}; backups {'present' if bk else 'MISSING'}; log chain {'ok' if ok_ev and ok_au else 'BROKEN'}", "python3.11 engine/cli.py selftest")
        # ---------------------------------------------------------------- F5 / F6: new-or-changed items validate; live proofs (SOP-106)
        d_ = pre["diff"]
        if pre["bad_new"]:
            board.add("F5", "New or changed scripts, tables, packs and sheets validate before entering the game", "FAIL",
                      f"{len(pre['bad_new'])} failed: " + "; ".join(f"{p}: {m}" for p, m in pre["bad_new"][:3]), "fix or remove the new/changed item, then `status`")
        else:
            board.add("F5", "New or changed scripts, tables, packs and sheets validate before entering the game", "PASS",
                      ("first activation: baseline validated" if d_["baseline"] else f"{len(d_['new'])} new, {len(d_['changed'])} changed since {d_['last']}") + f"; {len(pre['ok_new'])} validated")
        prf = RP.proofs(g.get("party_level") or cdef.get("party_level", 5), max(1, len(ids)) if ids else 2, ids, cache_s=(300 if sess.test_status_path else 0))
        badp = [n for n, ok, _ in prf if not ok]
        board.add("F6", "Live proofs: fair dice, seeded replay, mood/trigger odds, intent sample, XP, log round trip, budget", "FAIL" if badp else "PASS",
                  f"failed: {badp}" if badp else f"{len(prf)} proofs passed", "the dice service or a table is broken: do not play")
        # ---------------------------------------------------------------- WORLD SEED + OPENING (only if everything above is not FAIL)
        packet = None
        if status_only and g.get("opening"):
            packet = g["opening"]
            board.add("C2", "Date, season, time of day, weather and 3-day forecast set", "PASS", clock.date_of(g["t"])["label"])
            board.add("W1", "World seed: scene tables rolled, NPC records created", "PASS", "seeded earlier this session")
            board.add("O1", "Opening fact packet built", "PASS", "stored")
        elif board.fails or not seed_world:
            for cid_, ttl in (("C2", "Date, season, time of day, weather and 3-day forecast set"), ("W1", "World seed"), ("O1", "Opening fact packet")):
                board.add(cid_, ttl, "FAIL", "blocked by earlier failures" if board.fails else "world seed not requested", "fix the failures above, then `status`")
        else:
            packet = _seed_world(sess, st, g, campaign, cdef, spine, cast, is_pack, board, root, resume=resuming)
        if pressure is not None:
            g["pressure"] = {"on": bool(pressure)}
        report_info = None
        do_report = sess.report_on_activate if make_report is None else make_report
        if do_report:
            try:
                report_info = RP.build(sess, campaign, board.items, g, pdf=want_pdf, open_pdf=open_pdf, campaigns_root=root, tests_status_path=sess.test_status_path,
                                       pre=pre, proof_results=prf, trust_tests=bool(sess.test_status_path), extra_roots=getattr(sess, "extra_roots", ()),
                                       update_manifest=False, manifest_path=getattr(sess, "manifest_path", RP.MANIFEST), out_dir=getattr(sess, "report_dir", None))
                board.add("R1", "Human-verifiable activation report written (markdown + PDF)", "PASS" if (report_info["pdf"] or not want_pdf) else "FAIL",
                          os.path.basename(report_info["md"]) + (" + " + os.path.basename(report_info["pdf"]) if report_info["pdf"] else " (PDF not produced)"), "check Chrome headless")
            except Exception as ex:
                board.add("R1", "Human-verifiable activation report written (markdown + PDF)", "FAIL", f"{type(ex).__name__}: {ex}"[:200], "repair engine/report.py")
        status_ = "GREEN" if not board.fails and packet else "RED"
        if status_ == "GREEN" and do_report and not status_only:
            RP.save_manifest(pre["ev"], getattr(sess, "manifest_path", RP.MANIFEST))     # remember what this GREEN activation validated
        g["board"] = {"status": status_, "fails": [i["id"] for i in board.fails], "items": board.items, "campaign": campaign}
        if packet:
            g["opening"] = packet
        sess.log("SESSION", data={"board": status_, "fails": [i["id"] for i in board.fails]})
        out = {"ok": status_ == "GREEN", "board": status_, "items": board.items, "text": board.render(), "fails": board.fails, "report": report_info,
               "summary": f"ACTIVATION BOARD {status_}: " + (f"{len(board.fails)} failing: {', '.join(i['id'] for i in board.fails)}" if board.fails else "all green; say `go`")}
        _canon_warn(out)                                  # FB-61: canon registry drift (warn only; never changes ok/board)
        return out


def _canon_warn(out):
    """FB-61: attach canon-registry drift warnings (names/ships/races/roles that disagree with canon_registry.json).  Warn only: never blocks, never raises."""
    try:
        import canon
        w = canon.warn_lines()
        if w:
            out["canon_warnings"] = w
            out["summary"] = out.get("summary", "") + f" | CANON DRIFT: {len(w)} warning(s), run `canon check`"
    except Exception:
        pass


def _tracker_smoke(sess):
    errs = []
    try:
        r = dice.Roller(seed=1, log_enabled=False)
        if not 1 <= r.roll("1d20")["total"] <= 20:
            errs.append("dice")
        c = {"id": "x", "name": "x", "strict_economy": True}
        class _R:
            s = {}
        first = F.spend(_R, c, "bonus", "a")
        second = F.spend(_R, c, "bonus", "b")
        if first is not None or not second or second.get("fact") != "BONUS_ACTION_ALREADY_USED":
            errs.append("action economy")
        g = clock.new_game(_selftest=True)                      # FB-53: scratch clock (starts 12 Marpenoth) must not advance live crew pay / offscreen
        g["weather"]["today"] = {"state": "clear"}
        clock.advance(g, 1, "self-test", r, {})
        L = XP.new_ledger(5)
        if XP.award(L, 5, "quest_objective", "standard", "on-route")["awarded"] != int(round(XP.xp_needed_for_next(5) * XP.config()["tiers"]["standard"])):      # FB-139: 375 under the SRD table; follows a campaign's retuned table when Pursuit XP is on
            errs.append("xp")
        eventlog.EventLog(os.path.join(common.runtime_dir("selftest"))).log("ACT", actor="x", data={"m": "ping"})
    except Exception as e:
        errs.append(f"{type(e).__name__}: {e}")
    return errs


def pre_activation_backup(sess, keep=6):
    """FB-49: copy the whole campaign scope dir (except backups/) to <data>/world/_scope_backups/<scope>/pre-activation-<stamp>/ ; keep the newest `keep`."""
    import shutil, glob
    try:
        src = os.path.dirname(sess.store.path)
        if not os.path.isdir(src) or os.path.basename(os.path.dirname(src)) != "campaigns":
            return None
        base = os.path.join(os.path.dirname(os.path.dirname(src)), "_scope_backups", os.path.basename(src))
        dst = os.path.join(base, "pre-activation-" + time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}")
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("backups", "*.tmp"))
        for old in sorted(glob.glob(os.path.join(base, "pre-activation-*")))[:-keep]:
            shutil.rmtree(old, ignore_errors=True)
        return dst
    except Exception:
        return None


def _seed_world(sess, st, g, campaign, cdef, spine, cast, is_pack, board, root, resume=False):
    r = sess.roller
    if resume and is_pack:
        # FB-49: RESUME. Nothing is re-seeded: the clock, weather, XP, flags, clocks, supplies, wander accumulator and pack state stay exactly as the last session left them.
        p = PK.load(campaign)
        PK.register_customs(p)
        today = g["weather"]["today"]
        d = clock.date_of(g["t"])
        board.add("C2", "Date, season, time of day, weather and 3-day forecast set", "PASS", d["label"] + " (resumed; clock, weather, XP and flags kept)")
        board.add("W1", "World seed: pack loaded, clocks set", "PASS", f"pack {campaign} RESUMED (not re-seeded)")
        packet = {"type": "OPENING_FACT_PACKET", "campaign": campaign, "strong_start": None, "place": p["title"], "running_triggers": [], "resumed": True}
        scene, auth = g.get("scene"), (g.get("authored_start") or {})
        sess.ensure_encounter(st, g)
        party = [{"name": sess.creatures.get(i).d["name"], "hp": f"{sess.creatures.get(i).d['stats']['hp']['current']}/{sess.creatures.get(i).d['stats']['hp']['max']}", "ac": sess.creatures.get(i).d["stats"]["ac"]} for i in g.get("party", [])]
        packet.update(time=d["label"], weekday=d["weekday"], season=d["season"], weather=W.sentence_facts(today), scene=None, present=[], party=party,
                      visible_clocks=[{"name": c["name"], "filled": f"{c['filled']}/{c['segments']}"} for c in g["clocks"].values() if c.get("visible")], ask="What do you do?")
        packet = redact_packet(packet)
        board.add("O1", "Opening fact packet built (resumed state)", "PASS", "packet assembled from the saved state (contents sealed until `go`)")
        return packet
    start = cdef.get("start") or {"year": 1, "month": "Marpenoth", "day": 12, "hour": 9}
    ss = (spine or {}).get("strong_start", {})
    if ss.get("time"):
        start = ss["time"]
    g["t"] = clock.to_t(start.get("year", 1), start["month"], start["day"], start.get("hour", 9), start.get("minute", 0))
    g["region"] = cdef.get("region", "mountain")
    auth = authored_start(PK.load(campaign)) if is_pack else {}          # v2.1 (bug 3): the pack's authored time of day / weather / lighting win; the engine rolls only what is unspecified
    if auth.get("hour") is not None:
        g["t"] = clock.to_t(start.get("year", 1), start["month"], start["day"], auth["hour"], auth.get("minute", 0))
    today = clock.init_weather(g, r)
    d = clock.date_of(g["t"])
    if auth.get("weather"):
        import weather as W_
        today = W_.day_weather(r, g["region"], d["season"], auth["weather"])
        fc, last = [], auth["weather"]
        for _ in range(3):
            last = W_.next_state(r, g["region"], d["season"], last)
            fc.append(W_.day_weather(r, g["region"], d["season"], last))
        g["weather"] = {"today": today, "forecast": fc, "prev_state": auth["weather"], "day": d["day_index"]}
    g["authored_start"] = {k: v for k, v in auth.items() if v is not None}
    g["hourly_weather"] = True
    g["scene_started_t"] = g["t"]
    sess.log("WEATHER", data={"state": today["state"], "temp": today["temp_f"], "forecast": [f["state"] for f in g["weather"]["forecast"]], "region": g["region"]}, dm=True)
    board.add("C2", "Date, season, time of day, weather and 3-day forecast set", "PASS", "date, season, time of day, weather and a stored 3-day forecast set (values sealed until `go`)")
    g["xp"] = XP.new_ledger(g.get("party_level") or 1)
    g["checkpoint"] = 1
    g["supplies"] = {"rations": 10, "torches": 10, "party_size": len(g.get("party", [])) or 2, "eating": True}
    g["flags"] = {}
    g["director"] = None
    g["consumables"] = {"torch": {"burning": False, "left_s": 3600, "duration_s": 3600}}
    g["wander"] = {"interval_s": 3600, "chance": 0.1, "table": [], "check_every_s": timecost.table()["wander_check_every_s"]}
    g["clocks"] = {}
    packet = {"type": "OPENING_FACT_PACKET", "campaign": campaign}
    scene = None
    if not is_pack:
        for dr in spine["drivers"]:
            c = dr["clock"]
            g["clocks"][dr["id"]] = {"name": dr["name"], "segments": c["segments"], "filled": c.get("filled", 0), "acc": 0, "every_s": clock.parse_amount(c["every"]) if c.get("every") else None,
                                     "on_full": c.get("on_full"), "player_cue": c.get("player_cue"), "sets_flag": c.get("sets_flag"), "visible": False}
        cp1 = route.checkpoints(spine)[0]
        g["wander"].update(interval_s=cp1.get("wander", {}).get("interval_s", 3600), chance=cp1.get("wander", {}).get("chance", 0.1), table=[[e[1], 1] for e in cp1["event_table"]["entries"]])
        for ev in spine.get("schedule", []):
            clock.schedule(g, g["t"] + clock.parse_amount(ev["after"]), ev["id"], text=ev.get("text"), kind=ev.get("kind", "event"), effect=ev.get("effect"), flag=ev.get("flag"))
        dr_ = D.Director(spine, g, r, log=lambda k, **kw: sess.log(k, **kw)); dr_.store = sess.creatures
        dr_.new_scene(node=ss.get("node") or cp1["node"])
        # the scene tables (tavern first) are rolled BEFORE any text; notable NPCs are created as records with lean/agenda/triggers
        if ss.get("scene_type"):
            scene = scenes.generate(ss["scene_type"], g, r, sess.creatures, place=ss.get("place"), rumors=spine.get("rumors", []), session=g["session"],
                                    skip_keeper=bool(ss.get("present_cast")), **({"force_level": ss["occupancy"]} if ss.get("occupancy") else {}))
            present = []
            for nid in ss.get("present_cast", []):
                if sess.creatures.exists(nid):
                    rec = sess.creatures.get(nid).d
                    scene["npc_ids"].append(nid)
                    scene["notable"].append({"id": nid, "name": rec["name"], "look": rec["template"].replace("_", " ") if rec["template"] else "a local", "role_dm_only": rec["template"], "attitude": rec["agenda"].get("attitude_to_party"), "doing": "here, as the story begins"})
            g["scene"] = scene
        sess.log("SCENE", data={"type": (scene or {}).get("type"), "place": ss.get("place"), "npcs": (scene or {}).get("npc_ids")})
        board.add("W1", "World seed: scene tables rolled, NPCs created as records with lean, agenda, triggers", "PASS",
                  f"{(scene or {}).get('type', 'no scene')} scene tables rolled (results sealed until `go`); {len((scene or {}).get('npc_ids', []))} NPC records created")
        running = [{"id": t["id"], "note": (t.get("effect") or {}).get("note")} for cp in [cp1] for t in cp.get("triggers", []) if t["id"] in ss.get("running_triggers", [])]
        packet.update(strong_start=ss.get("text"), place=ss.get("place"), running_triggers=running)
    else:
        p = PK.load(campaign)
        PK.activate(st, campaign, p)
        wp = p.get("wandering") or {}
        ev_ = timecost.table()["wander_check_every_s"]
        g["wander"] = {"interval_s": ev_, "check_every_s": ev_, "chance": wp.get("base_chance", 0.0), "per_alert": wp.get("per_alert", 0.0),
                       "table": [[e.get("player_cue") or e["id"], e.get("weight", 1)] for e in wp.get("table", [])], "acc": 0}
        board.add("W1", "World seed: pack loaded, clocks set", "PASS", f"pack {campaign} loaded")
        packet.update(strong_start=PK.brief(campaign), place=p["title"], running_triggers=[])
    sess.ensure_encounter(st, g)
    if auth.get("lighting") and st.get("encounter"):
        st["encounter"]["lighting"] = auth["lighting"]
    party = [{"name": sess.creatures.get(i).d["name"], "hp": f"{sess.creatures.get(i).d['stats']['hp']['current']}/{sess.creatures.get(i).d['stats']['hp']['max']}", "ac": sess.creatures.get(i).d["stats"]["ac"]} for i in g.get("party", [])]
    present = [{"name": n["name"], "look": n.get("look"), "doing": n.get("doing") or "present in the room", "attitude": n.get("attitude")} for n in (scene or {}).get("notable", [])]
    packet.update(time=d["label"], weekday=d["weekday"], season=d["season"], weather=W.sentence_facts(today), scene={k: v for k, v in scenes.facts_for_narrator(scene).items() if k in ("type", "place", "occupancy", "patrons", "room_mood", "prices")} if scene else None,
                  present=present, party=party, visible_clocks=[{"name": c["name"], "filled": f"{c['filled']}/{c['segments']}"} for c in g["clocks"].values() if c.get("visible")], ask="What do you do?")
    packet = redact_packet(packet)
    board.add("O1", "Opening fact packet built (authored strong start + rolled facts)", "PASS", f"packet assembled: {len(present)} present, weather and time set (contents sealed until `go`)")
    return packet


def pack_campaign_def(p):
    """FB-33: a pack declares its OWN world: `region` (weather profile; `weather.profile` / `weather.region` override), `start.date` {year, month, day, hour}
    (calendar date; month names come from the campaign calendar (clock.py)), and `start.time` / `start.weather` / `start.lighting` (handled by authored_start).
    A pack that says nothing keeps the old default (mountain, Marpenoth 12)."""
    wx = p.get("weather") or {}
    region = wx.get("profile") or wx.get("region") or p.get("region") or "mountain"
    d = {"kind": "pack", "party": [], "region": region, "party_level": 3}
    sd = (p.get("start") or {}).get("date")
    if isinstance(sd, dict) and sd.get("month"):
        d["start"] = {"year": sd.get("year", 1), "month": sd["month"], "day": sd.get("day", 1), "hour": sd.get("hour", 9), "minute": sd.get("minute", 0)}
    return d


def authored_start(pack):
    """The pack's authored start: structured `start.time`/`start.weather`/`start.lighting`, else read from `start.text_for_narrator` ("Dusk, sleet.").  -> {hour, minute, weather, lighting}."""
    st = pack.get("start") or {}
    words = timecost.table()["start_words"]
    out = {"hour": None, "minute": 0, "weather": None, "lighting": None}
    tm = st.get("time")
    if isinstance(tm, dict) and tm.get("hour") is not None:
        out["hour"], out["minute"] = tm["hour"], tm.get("minute", 0)
    elif isinstance(tm, str) and tm.lower() in words["part_of_day"]:
        out["hour"] = words["part_of_day"][tm.lower()]
    if st.get("weather") in words["weather"].values():
        out["weather"] = st["weather"]
    elif isinstance(st.get("weather"), str) and st["weather"].lower() in words["weather"]:
        out["weather"] = words["weather"][st["weather"].lower()]
    if st.get("lighting") in words["lighting"].values():
        out["lighting"] = st["lighting"]
    text = " ".join(str(st.get(k, "")) for k in ("text_for_narrator",)).lower()
    import re
    first = re.split(r"[.!?]", text)[0]                      # the opening clause: "Dusk, sleet"
    for w, h in words["part_of_day"].items():
        if out["hour"] is None and re.search(r"\b" + w + r"\b", first):
            out["hour"] = h
    for w, wx in words["weather"].items():
        if out["weather"] is None and re.search(r"\b" + w + r"\b", first):
            out["weather"] = wx
    return out


def redact_packet(p):
    import game
    return game.redact_for_narrator(p)


def run_deactivate(sess):
    import game
    with sess.mutate("deactivate") as st:
        g = sess.game(st)
        if g["mode"] == "normal":
            return {"ok": False, "summary": "no game is active", "facts": []}
        sess.sync_party_to_records(st, g)
        snap = sess.events.snapshot(json.loads(json.dumps(st)), label=f"deactivate {g.get('session')}")
        recap = sess.events.recap(narrator=True)
        open_clocks = {k: f"{v['filled']}/{v['segments']}" for k, v in g["clocks"].items() if v["filled"] < v["segments"]}
        flags = {k: v for k, v in g["flags"].items() if v}
        xp = g.get("xp") or {}
        sess_id = g.get("session") or "G000"
        import scope as _scope
        d = _scope.logs_dir(sess_id)                     # FB-45
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "recap.md")
        dr = g.get("director") or {}
        with open(path, "w", encoding="utf8") as f:
            f.write(f"# Session recap {sess_id} ({g.get('campaign')})\n\nEnded: {clock.date_of(g['t'])['label']}\n\n## Open clocks\n" + ("\n".join(f"- {k}: {v}" for k, v in open_clocks.items()) or "- none") +
                    "\n\n## Flags\n" + ("\n".join(f"- {k}" for k in flags) or "- none") + f"\n\n## XP\n- total {xp.get('xp')}, by source {xp.get('by_source')}\n- mix: {XP.mix(xp) if xp.get('by_source') else 'n/a'}\n\n## Director\n- scenes {dr.get('scene_no')}, last drift {dr.get('last_drift')}, pivots {len(dr.get('pivots', []))}\n\n" + transcript.digest(sess))
        g["mode"] = "normal"
        sess.log("SESSION", data={"event": "SESSION_END", "session": sess_id, "recap": path})
        try:
            import chatlog
            transcript.write(sess); chatlog.write(sess)
        except Exception as e:
            sess.log("RULING", data={"transcript_refresh_failed": str(e)})
        try:
            import chronicle                      # FB-44: regenerate the private chronicle at close-out (never raises, writes only under <scope>/chronicle/)
            chronicle.auto_on_close(sess)
        except Exception:
            pass
        out = {"ok": True, "summary": f"game deactivated: snapshot written, recap at {path}; back to normal chat", "recap_path": path, "snapshot": snap["d"]["file"],
                "open_clocks": open_clocks, "flags": list(flags), "mode": "normal", "facts": []}
        _canon_warn(out)                                  # FB-61: canon registry drift (warn only)
        return out
