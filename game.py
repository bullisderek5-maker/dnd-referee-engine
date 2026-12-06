#!/usr/bin/env python3.11
"""game.py: the SESSION orchestrator: activation (pregame checklist), the OODA turn loop, time, scenes, XP, steering.  The CLI and the tests both drive this.

State layout (event-sourced through state.Store -> STATE deltas): st['campaign']['game'] = {mode: normal|DM|live, campaign, session, t, weather, clocks, schedule,
flags, scene, checkpoint, director{...}, xp{...}, party[], dice_mode{}, opening{...}, board{...}}.  Creature records live in the creature DB (world/creatures).
"""
import copy, json, os, re, time
from contextlib import contextmanager

import common, dice, state as S, rules as R, ai as AI, features as F, creatures as C, pc_records as P, npc, moves, mood as M, eventlog, clock, weather as W, scenes
import intent, resolve as RS, triggers as TG, director as D, xp as XP, route, budget, campaign_builder as CB, monsters, pack as PK
import beats, aftermath as AF, social, settings, transcript, timecost, planner
from session_v21 import V21Mixin


def redact_for_narrator(fact):
    """Remove every DM-only field from a fact (keys ending _dm_only, dm_only, and any listed in dm_only_fields)."""
    if isinstance(fact, list):
        return [redact_for_narrator(f) for f in fact]
    if not isinstance(fact, dict):
        return fact
    hide = set(fact.get("dm_only_fields", [])) | {"dm_only", "dm_only_fields"}
    return {k: redact_for_narrator(v) for k, v in fact.items() if k not in hide and not k.endswith("_dm_only")}


AMBIENT_D20 = 10


def ambient_band(rec):
    """Mood of an NPC who is not in a fight: no dice, just the lean around a mid roll (10 + lean). A rolled/pinned mood wins."""
    m = rec["mood"]
    if m.get("current"):
        return m["current"]
    if m.get("fixed"):
        return m["fixed"]
    return M.band_for_score(AMBIENT_D20 + (m.get("lean") or 0))


class GameError(Exception):
    pass


class Session(V21Mixin):
    def __init__(self, home=None, seed=None, campaigns_root=None, attach=True, test_status_path=None, report=True, extra_roots=(), manifest_path=None, report_dir=None, require_dice_mode=False):
        self.require_dice_mode = require_dice_mode        # FB-27: the CLI sets True: `activate` refuses until dice mode / no-dice mode is chosen explicitly
        if home:
            os.environ["DND_ENGINE_HOME"] = home
        self.store = S.Store()
        self.creatures = C.CreatureStore()
        self.events = self.store.events()
        self.roller = dice.Roller(seed=seed)
        self.campaigns_root = campaigns_root
        self.test_status_path = test_status_path
        self.report_on_activate = report
        self.extra_roots = tuple(extra_roots)
        self.manifest_path = manifest_path or os.path.join(common.ENGINE_DIR, "reports", "activation_manifest.json")
        self.report_dir = report_dir
        self._attach = attach
        if attach:
            eventlog.attach(self.events)

    def use_scope(self, campaign, legacy=False):
        """FB-33: select the campaign-scoped store for `campaign` (copy-migrating the legacy mountain store on first use) and rebind store / creature DB / event log to it."""
        import scope
        scope.require_scope(campaign, legacy)          # Phase 0 (FB-81): unregistered campaign -> ScopeRefused unless the explicit legacy flag is set
        info = scope.use(campaign) if scope.scope_for(campaign) else (scope.clear() or {"scope": None, "copied": [], "dir": None})
        self.store = S.Store()
        self.creatures = C.CreatureStore()
        self.events = self.store.events()
        if getattr(self, "_attach", False):
            eventlog.attach(self.events)
        return info

    def close(self):
        eventlog.detach()

    # ---------------------------------------------------------------- state helpers
    @contextmanager
    def mutate(self, label=""):
        S.Store.label = label
        with self.store.mutate() as st:
            g = self.game(st)
            eventlog.set_game_clock(lambda: g["t"])
            eventlog.set_day_anchor(lambda: clock.anchor_day(g))
            yield st
        S.Store.label = ""

    def game(self, st):
        c = st.setdefault("campaign", {})
        if "game" not in c:
            c["game"] = clock.new_game()
        return c["game"]

    def peek(self):
        st = self.store.load()
        return st, self.game(st)

    def rules(self, st):
        r = R.Rules(st, self.roller)
        AI.AI(r, self.roller)
        r.fallback = npc.make_fallback(r, self.creatures)
        return r

    def log(self, kind, actor=None, data=None, dm=False, encounter=None):
        return self.events.log(kind, actor=actor, data=data, dm=dm, encounter=encounter)

    def ensure_encounter(self, st, g, name="Scene"):
        if not st.get("encounter"):
            st["encounter"] = S.new_encounter(name)
            st["encounter"]["footprints"] = True
        enc = st["encounter"]
        for pid in g.get("party", []):
            if pid not in enc["combatants"] and self.creatures.exists(pid):
                cr = self.creatures.get(pid)
                if cr.d["stats"]:
                    c = cr.to_combatant(enc)
                    c["id"] = pid
                    enc["combatants"][pid] = c
        return enc

    # ================================================================ ACTIVATION
    def activate(self, campaign, party=None, new=False, template="mountain_pass", dice_mode=None, seed_world=True, pressure=None, make_report=None, open_pdf=False, want_pdf=True, dice=None):
        """FB-27: dice='player'|'engine' sets every character; dice_mode={id: mode} or 'id=player,id2=engine' sets (or overrides) individual ones."""
        from activate import run_activation
        self.scope_info = self.use_scope(campaign)          # FB-33: playing one campaign never changes another
        return run_activation(self, campaign, party, new, template, dice_mode, seed_world, pressure=pressure, make_report=make_report, open_pdf=open_pdf, want_pdf=want_pdf, dice_all=dice)

    def set_dice_mode(self, dice=None, pairs=None, reason=""):
        """FB-27 `dice-mode`: view (no arguments) or switch the dice mode mid-session.  Logged, with the transition written into the transcript."""
        import dicemode
        with self.mutate("dice-mode") as st:
            g = self.game(st)
            ids = list(g.get("party") or [])
            cur = dict(g.get("dice_mode_by_id") or {})
            if not dice and not pairs:
                return {"ok": True, "summary": dicemode.summary_text(g), "facts": [{"type": "DICE_MODE", "modes": cur, "chosen": bool(g.get("dice_mode_chosen"))}] + ([] if g.get("dice_mode_chosen") else [{"type": "ASK_DICE_MODE", "question": dicemode.QUESTION}]),
                        "question": None if g.get("dice_mode_chosen") else dicemode.QUESTION}
            if not ids:
                return {"ok": False, "summary": "no party: activate a campaign first", "facts": []}
            players = {i: (self.creatures.get(i).d.get("player") if self.creatures.exists(i) else None) for i in ids}
            try:
                chosen, missing = dicemode.resolve(dice, pairs, ids, players)
            except ValueError as e:
                return {"ok": False, "summary": str(e), "facts": []}
            new = {**cur, **chosen}
            for i in ids:
                new.setdefault(i, "player")
            changes = [f"{i}: {cur.get(i, 'unset')} -> {new[i]}" for i in ids if cur.get(i) != new[i]]
            g["dice_mode_by_id"] = new
            g["dice_mode"] = {players.get(i) or i: m for i, m in new.items()}
            g["dice_mode_chosen"] = True
            self.log("SESSION", data={"event": "DICE_MODE", "modes": new, "changes": changes, "reason": reason})
            try:
                import transcript
                transcript.log_strip(self, "dice-mode", ["DICE MODE CHANGE: " + ("; ".join(changes) if changes else "no change") + (f" ({reason})" if reason else "")])
            except Exception:
                pass
            return {"ok": True, "summary": dicemode.summary_text(g) + ("" if changes else " (unchanged)"),
                    "facts": [{"type": "DICE_MODE_CHANGED", "modes": new, "changes": changes, "narrator_note": "no-dice (engine) characters: never ask them to roll; dice (player) characters roll physical dice"}]}

    def status(self):
        from activate import run_activation
        st, g = self.peek()
        if g.get("campaign") is None:
            return {"ok": False, "summary": "no game activated: `activate <campaign>`", "board": None}
        return run_activation(self, g["campaign"], g.get("party"), False, None, None, False, status_only=True, make_report=False)

    def go(self):
        with self.mutate("go") as st:
            g = self.game(st)
            if g["mode"] == "normal":
                self.log("RULING", data={"rejected": "go before activate"})
                return {"ok": False, "summary": "REJECTED: the game is not activated. Run `activate <campaign>` first.", "facts": [{"type": "GO_REJECTED", "reason": "not activated"}]}
            if g["mode"] == "live":
                return {"ok": False, "summary": "the game is already live", "facts": [{"type": "GO_REJECTED", "reason": "already live"}]}
            if self.require_dice_mode and not g.get("dice_mode_chosen"):
                import dicemode
                return {"ok": False, "summary": "REJECTED: dice mode is not chosen. Ask the table: " + dicemode.QUESTION, "question": dicemode.QUESTION,
                        "facts": [{"type": "GO_REJECTED", "reason": "dice mode not chosen"}, {"type": "ASK_DICE_MODE", "question": dicemode.QUESTION}]}
            board = g.get("board") or {}
            if board.get("status") != "GREEN":
                return {"ok": False, "summary": "REJECTED: the activation board is not all green; fix the failures first (`status`).", "facts": [{"type": "GO_REJECTED", "reason": "board not green", "fails": board.get("fails", [])}]}
            g["mode"] = "live"
            pkt = g.get("opening")
            self.log("SESSION", data={"event": "GAME_START", "session": g["session"], "campaign": g["campaign"]})
            self.log("FACT", data=redact_for_narrator(pkt))
            return {"ok": True, "summary": "GAME_START: the DM moves first. Narrate the opening fact packet, then ask 'What do you do?'", "facts": [pkt]}

    def deactivate(self):
        from activate import run_deactivate
        return run_deactivate(self)

    # ================================================================ TIME
    TIME_KIND = {"TIME": "TIME", "PART_OF_DAY": "TIME", "WEATHER": "WEATHER", "DAY_ROLL": "TIME", "weather_shift": "WEATHER", "SCHEDULED_EVENT": "TRIG", "WORLD_TURN": "DIRECTOR"}

    def log_time_facts(self, facts):
        """Every clock movement is an event: TIME / WEATHER / CLOCK / TRIG, with the reason (the TIME fact carries `why`)."""
        for f in facts:
            kind = self.TIME_KIND.get(f["type"]) or ("CLOCK" if f["type"].startswith("CLOCK") else "TIME")
            self.log(kind, data={k: v for k, v in f.items() if k != "type"} | {"ft": f["type"]}, dm=bool(f.get("dm_only")))

    def charge(self, st, g, seconds, why, in_fight=False, roller=None):
        """Advance the clock for a beat.  In a fight the effects are tracked by rounds, so the encounter is not handed to the clock (no double counting of Rage rounds)."""
        if seconds <= 0:
            return []
        ctx = self.world_ctx(st, g)
        if in_fight:
            ctx["enc"] = None
        tf = clock.advance(g, int(seconds), why, roller or self.roller, ctx)
        self.log_time_facts(tf)
        tf = tf + planner.auto(roller or self.roller, st, g)          # FB-18.3: DM-only lookahead (opt-in per game)
        return tf

    def charge_rounds(self, st, g, upto_round):
        """Charge 6 s for each combat round that has COMPLETED since the last charge."""
        enc = st.get("encounter") or {}
        done = enc.get("charged_rounds", 0)
        n = max(0, int(upto_round) - done)
        if n <= 0 or not timecost.active(st):
            return []
        enc["charged_rounds"] = done + n
        return self.charge(st, g, n * timecost.table()["combat_round_s"], f"combat: {n} round(s) of 6 s", in_fight=True)

    def advance_time(self, amount, why="time passes"):
        secs = clock.parse_amount(amount) if isinstance(amount, str) else int(amount)
        with self.mutate("advance-time") as st:
            g = self.game(st)
            g.pop("scene_pause", None)
            ctx = self.world_ctx(st, g)
            facts = clock.advance(g, secs, why, self.roller, ctx)
            self.log_time_facts(facts)
            facts = facts + planner.auto(self.roller, st, g)
            narr = redact_for_narrator([f for f in facts if not f.get("dm_only")])
            self.log("FACT", data={"time_passes": narr[:12]})
            return {"ok": True, "summary": narr[0]["now"] if narr else "", "facts": narr}

    def world_ctx(self, st, g):
        ctx = {"enc": st.get("encounter"), "store": self.creatures}
        cp = self.current_checkpoint(g)
        if cp:
            ctx["event_table"] = [[e[1], 1] for e in cp["event_table"]["entries"]]
            g["wander"]["chance"] = cp.get("wander", {}).get("chance", g["wander"].get("chance", 0.1))
            g["wander"]["interval_s"] = cp.get("wander", {}).get("interval_s", g["wander"].get("interval_s", 3600))
        ctx["town_table"] = g.get("town_events") or []
        ps = (st.get("campaign") or {}).get("pack")
        if ps:
            ctx["alert"] = ps.get("alert", 0)
        return ctx

    def spine(self, g):
        if not g.get("campaign"):
            return None
        d = CB.load(g["campaign"], self.campaigns_root)
        return d["spine"]

    def current_checkpoint(self, g):
        sp = self.spine(g)
        if not sp:
            return None
        return next((c for c in route.checkpoints(sp) if c["n"] == g.get("checkpoint", 1)), None)

    # ================================================================ SCENES
    def scene(self, kind, place=None, force_level=None):
        with self.mutate("scene") as st:
            g = self.game(st)
            sp = self.spine(g)
            rumors = [r for r in (sp or {}).get("rumors", [])] if sp else []
            sc = scenes.generate(kind, g, self.roller, self.creatures, place=place, rumors=rumors, session=g.get("session"), **({"force_level": force_level} if force_level else {})) if kind in ("tavern", "inn") else scenes.generate(kind, g, self.roller, self.creatures, place=place)
            g["scene"] = sc
            g["scene_started_t"] = g["t"]; g.pop("scene_pause", None)
            try:                                             # FB-156: a tracked save follows the new scene unless the environment was pinned by hand (legacy saves: no-op)
                import environment as _env
                _env.auto_update(g)
            except Exception:
                pass
            if sp:
                dr = D.Director(sp, g, self.roller, log=lambda k, **kw: self.log(k, **kw)); dr.store = self.creatures
                dr.new_scene(node=(self.current_checkpoint(g) or {}).get("node"))
            self.log("SCENE", data={"type": sc["type"], "place": sc.get("place"), "occupancy": sc.get("occupancy"), "npcs": sc.get("npc_ids")})
            facts = [{"type": "SCENE", **scenes.facts_for_narrator(sc)}]
            try:                                             # FB-156: DM-ONLY pool hint (tracked saves only; key ends _dm_only so redact_for_narrator strips it)
                import environment as _env
                _h = _env.hint(g)
                if _h:
                    facts[0]["encounter_pool_dm_only"] = _h
            except Exception:
                pass
            try:                                             # Creature Arc Director (2026-12-05): DM-ONLY monster pressure + due signs; table setting bestiary_seams=off silences it
                import settings as _ts
                if str(_ts.load().get("bestiary_seams", "on")).lower() != "off":
                    import bestiary_director as _bd
                    _bh = _bd.hint(g)
                    if _bh:
                        facts[0]["bestiary_dm_only"] = _bh
            except Exception:
                pass
            self.log("FACT", data={"facts": redact_for_narrator(facts)})
            return {"ok": True, "summary": f"{sc['type']} at {sc.get('place')}: {sc.get('occupancy', '')}", "facts": facts, "scene": sc}

    # ================================================================ XP
    def xp_award(self, source, tier=None, tag="on-route", note="", base_xp=None, skill=None, force=False):
        with self.mutate("xp-award") as st:
            g = self.game(st)
            led = g.setdefault("xp", XP.new_ledger(self.party_level(g)))
            if source == "combat" and not force and st.get("encounter"):       # v2.1: combat XP is awarded once per encounter (encounter-end does it automatically)
                key = AF.enc_key(st["encounter"])
                if key in led.setdefault("combat_awarded", []):
                    ev = {"type": "XP", "awarded": 0, "source": "combat", "reason": "combat XP for this encounter was already awarded (once per encounter; --force to override)", "total": led["xp"]}
                    return {"ok": True, "summary": "+0 XP (combat already awarded for this encounter)", "facts": [ev]}
                led["combat_awarded"].append(key)
            ev = XP.award(led, self.party_level(g), source, tier=tier, tag=tag, note=note, base_xp=base_xp, session_skill=skill)
            self.log("FACT", data=ev)
            return {"ok": True, "summary": f"+{ev['awarded']} XP ({source}, {tag})", "facts": [ev]}

    def party_level(self, g):
        lv = []
        for pid in g.get("party", []):
            if self.creatures.exists(pid):
                l = self.creatures.get(pid).d["stats"].get("level")
                if l:
                    lv.append(l)
        return int(round(sum(lv) / len(lv))) if lv else (g.get("party_level") or 1)

    # ================================================================ THE OODA TURN
    def parse_context(self, st, g, actor):
        creatures_here, seen = [], set()

        def add(cid, name, side=None):
            if cid not in seen:
                seen.add(cid); creatures_here.append({"id": cid, "name": name, "side": side})
        enc = st.get("encounter")
        if enc:
            for c in enc["combatants"].values():
                if not c["dead"]:
                    add(c["id"], c["name"], c["side"])
        for nid in (g.get("scene") or {}).get("npc_ids", []):
            if self.creatures.exists(nid):
                add(nid, self.creatures.get(nid).name, "npc")
        attacks, spells = [], []
        a = enc["combatants"].get(actor) if enc else None
        if a:
            attacks = [x["name"] for x in a.get("attacks", [])]
            spells = list(a.get("spells", {}))
        return {"creatures": creatures_here, "attacks": attacks, "spells": spells, "last_target": g.get("last_target")}

    def intent_parse(self, text, actor):
        with self.mutate("intent-parse") as st:
            g = self.game(st)
            self.log("INPUT", actor=actor, data={"text": text, "ts": int(time.time())})
            parsed = intent.parse(text, actor, self.parse_context(st, g, actor))
            self.log("PARSE", actor=actor, data={"top": [(c["move"], c["confidence"], c["missing"]) for c in parsed["candidates"][:3]], "tags": parsed["tags"]})
            return parsed

    def classify(self, move_id, tags, enc, target_rec):
        mv = moves.get(move_id) if move_id else None
        if enc and enc.get("active") and enc.get("order") and not RS and False:
            pass
        active = bool(enc and enc.get("active") and enc.get("order"))
        if active and (mv is None or mv["kind"] not in ("skill_check",) or "violence" in tags):
            return "combat"
        if mv is None:
            return "conversation" if "social" in tags else "exploration" if ("travel" in tags or "exploring" in tags) else "conversation"
        if mv["id"] in ("attack", "grapple", "shove", "rage", "reckless_attack") or mv["kind"] in ("weapon_attack",) or "violence" in tags:
            return "combat"
        lad = RS.ladder()
        if mv["id"] in lad["contests"] and target_rec is not None:
            return "contested"
        if mv["id"] in lad["social_skills"] or mv["id"] in ("influence",):
            return "conversation"
        if mv["id"] in ("short_rest", "long_rest", "study"):
            return "downtime"
        if mv["id"] in ("search", "investigation", "perception", "survival", "athletics", "acrobatics", "stealth", "hide", "utilize"):
            return "exploration"
        return "check"

    def _pre_turn(self, text, actor, move, target, words, roleplay, plan_exec):
        """v2.1 gates that must run BEFORE anything is rolled: social checks aimed at an NPC need the player's spoken words (NEEDS_WORDS), or are graded by `say` when given."""
        if roleplay or move is None or move not in social.SOCIAL_SKILLS:
            return None
        st, g = self.peek()
        tgt = target
        if tgt is None:
            parsed = intent.parse(text, actor, self.parse_context(st, g, actor))
            tgt = next((c["params"].get("target") for c in parsed["candidates"] if c["move"] == move), None) or (parsed["candidates"][0]["params"].get("target") if parsed["candidates"] else None)
        if not tgt:
            return None
        is_npc = self.creatures.exists(tgt) and self.creatures.get(tgt).d["role"] in ("npc", "boss")
        cb = (st.get("encounter") or {}).get("combatants", {}).get(tgt)
        is_captive = bool(cb and cb["side"] != "party" and (cb.get("surrendered") or cb.get("npc_id")))
        if not (is_npc or is_captive):
            return None
        quoted = " ".join(re.findall(r"[\"\u201c]([^\"\u201d]+)[\"\u201d]", text or ""))
        spoken = (words or quoted).strip()
        if spoken:
            res = self._beat_time(social.say(self, actor, tgt, spoken, skill=move), timecost.dialogue_s(spoken), f"conversation with {tgt}")
            return {**res, "situation": "conversation", "tags": [], "triggers": [], "parsed": {"status": "SAID"}, "narrator_facts": self.redact([f for f in res["facts"] if not f.get("dm_only")])}
        if settings.get("require_words"):
            f = social.needs_words_fact(actor, tgt, move)
            return {"ok": False, "summary": "NEEDS_WORDS: the player has not said the words yet; nothing was rolled", "situation": "conversation", "tags": [], "triggers": [], "facts": [f],
                    "parsed": {"status": "NEEDS_WORDS"}, "narrator_facts": [f]}
        return None

    def turn(self, text, actor, move=None, target=None, tier=None, official=None, raw_dc=None, kind=None, d20=None, spell=None, option=None, time_cost=None,
             roleplay=False, clue=None, attack=None, reckless=False, push=False, mode=None, xp_tag=None, dmg=None, hew=False, words=None, stun=False, harm=False, plan_exec=False):
        """One OODA turn = exactly ONE beat. Without --move/--roleplay it only parses (no dice) and returns candidates for Claude to confirm."""
        self.capture(words or text, "turn", actor)
        pre = self._pre_turn(text, actor, move, target, words, roleplay, plan_exec)
        if pre is not None:
            return pre
        with self.mutate("turn") as st:
            g = self.game(st)
            enc = self.ensure_encounter(st, g)
            sp = self.spine(g)
            ctxp = self.parse_context(st, g, actor)
            # ---- OBSERVE
            self.log("INPUT", actor=actor, data={"text": text, "ts": int(time.time())})
            d = clock.date_of(g["t"])
            obs = {"t": d["label"], "scene": (g.get("scene") or {}).get("place"), "mode": g["mode"], "alert": g["flags"].get("alert", 0), "checkpoint": g.get("checkpoint"),
                   "drift": (g.get("director") or {}).get("last_drift", 0), "clocks": {k: f"{v['filled']}/{v['segments']}" for k, v in g["clocks"].items()}}
            self.log("OBSERVE", actor=actor, data=obs)
            # ---- ORIENT
            parsed = intent.parse(text, actor, ctxp)
            beat_list = [text] if plan_exec else beats.split_beats(text)
            if len(beat_list) > 1:
                parsed["beats"] = beat_list
                parsed["beat_gating"] = "only the FIRST beat is resolved; the rest is stored as a plan and never auto-executed"
            self.log("PARSE", actor=actor, data={"top": [(c["move"], c["confidence"], c["missing"]) for c in parsed["candidates"][:3]], "tags": parsed["tags"]})
            if move is None and not roleplay:
                self.log("SITUATION", actor=actor, data={"pending": "needs confirmation"})
                parsed["status"] = "NEEDS_CONFIRMATION"
                return {"ok": True, "summary": "parsed; confirm a move with the player, then call `turn --move <id>`", "parsed": parsed, "facts": []}
            chosen = move
            tags = list(parsed["tags"])
            if chosen:
                mv = moves.get(chosen)
                chosen = mv["id"]
                for t in intent.tag_text(text, [chosen]):
                    if t not in tags:
                        tags.append(t)
            needs_t = bool(chosen) and (moves.get(chosen)["kind"] == "weapon_attack" or chosen in ("attack", "grapple", "shove", "opportunity_attack", "persuasion", "intimidation", "deception", "insight", "sleight_of_hand"))
            if target is None and parsed.get("ambiguous_targets") and needs_t:
                fact = {"type": "AMBIGUOUS_TARGET", "candidates": parsed["ambiguous_targets"], "question": "which one do you mean?"}
                self.log("SITUATION", actor=actor, data={"pending": "ambiguous target"})
                return {"ok": False, "summary": "ambiguous target: ask the player which one", "parsed": parsed, "facts": [fact], "situation": "pending", "tags": tags, "triggers": []}
            if target is None:
                target = next((c["params"].get("target") for c in parsed["candidates"] if c["move"] == chosen), None) or parsed["candidates"][0]["params"].get("target") if parsed["candidates"] else None
            target_rec = self.creatures.get(target).d if (target and self.creatures.exists(target)) else None
            situation = self.classify(chosen, tags, enc, target_rec)
            self.log("SITUATION", actor=actor, data={"situation": situation, "move": chosen, "tags": tags, "target": target})
            # ---- triggers (every trigger evaluated and logged each turn)
            trig_results = self.evaluate_triggers(st, g, sp, tags, actor, target_rec)
            # ---- director tagging
            facts = []
            dr = None
            xp_tagname = xp_tag
            if sp:
                dr = D.Director(sp, g, self.roller, log=lambda k, **kw: self.log(k, **kw)); dr.store = self.creatures
                if dr.d.get("node") is None:
                    dr.new_scene(node=(self.current_checkpoint(g) or {}).get("node"))
                head = dr.tag_action(tags, text)
                xp_tagname = xp_tagname or head["distance"]
                self.log("DIRECTOR", actor=actor, data={"topic": head["topic"], "relates_to": head["relates_to"], "distance": head["distance"]})
            xp_tagname = xp_tagname or "on-route"
            # ---- DECIDE + ACT
            res = self.decide_and_act(st, g, enc, actor, chosen, target, target_rec, situation, tier, official, raw_dc, kind, d20, spell, option, time_cost, attack, reckless, push, mode, dmg, hew, text, stun=stun, harm=harm)
            facts += res["facts"]
            fired = [t for t in trig_results if t["fired"]]
            for t in fired:
                facts += self.apply_trigger_effect(st, g, t, target_rec, actor)
            if situation in ("exploration", "downtime", "check") and not roleplay:
                g.pop("scene_pause", None)
            # discovery / clue progress
            if clue and dr:
                beat, idx = clue.split(":") if ":" in clue else (clue, None)
                ok = res.get("success") is not False
                if ok:
                    dr.progress(beat, int(idx) if idx is not None else None)
                    facts.append({"type": "CLUE", "beat": beat, "index": idx, "text": self.clue_text(sp, beat, idx)})
                    led = g.setdefault("xp", XP.new_ledger(self.party_level(g)))
                    facts.append(XP.award(led, self.party_level(g), "discovery", tier="minor", tag=xp_tagname, note=f"clue {clue}"))
            # v2.1 (bug 8): a successful search registers the area's clue by itself (pack mode)
            if res.get("success") and chosen in ("search", "investigation", "perception") and (st.get("campaign") or {}).get("pack"):
                ps_, pk_ = AF.pack_of(st)
                via_ = "bodies" if re.search(r"\b(bod(y|ies)|corpses?|loot(ing)?|purses?|pockets?|the dead)\b", (text or "").lower()) else "scene"
                facts += AF.reveal_clue(self, st, g, pk_, AF.current_area(st, enc, pk_), via_, actor)
            # skill-use XP: first success of each skill per session
            if res.get("success") and chosen and moves.get(chosen)["kind"] == "skill_check":
                led = g.setdefault("xp", XP.new_ledger(self.party_level(g)))
                ev = XP.award(led, self.party_level(g), "skill_use", tier="minor", tag=xp_tagname, session_skill=chosen)
                if ev["awarded"]:
                    facts.append(ev)
                    self.log("FACT", actor=actor, data={"xp": ev})
            if res.get("success") and "theft" in tags:
                led = g.setdefault("xp", XP.new_ledger(self.party_level(g)))
                facts.append(XP.award(led, self.party_level(g), "own_initiative", tier="minor", tag=xp_tagname, note="theft"))
            if target:
                g["last_target"] = target
            # director evaluation at end of turn
            if dr:
                ev = dr.evaluate(scene=g.get("scene"))
                if ev["band"] != "none":
                    facts.append({"type": "DIRECTOR", **{k: v for k, v in ev.items() if k != "pivot"}})
                if ev.get("pivot"):
                    facts.append(ev["pivot"])
            # ---- BEAT GATING: the rest of a multi-beat statement is STORED, never run; a failure / trigger / scene change cancels what is left
            if len(beat_list) > 1 and not plan_exec:
                g["plan"] = beats.new_plan(text, actor, beat_list[1:], ctxp)
                self.log("PLAN", actor=actor, data={"event": "stored-from-turn", "detail": " | ".join(beat_list[1:])})
                facts.append({"type": "PLAN_STORED", "actor": actor, "beats": [{"i": b["i"], "text": b["text"]} for b in g["plan"]["beats"]], "executed": "only the first beat was resolved"})
            waiting = any((f or {}).get("type") in ("NEEDS_TIER", "NEEDS_TARGET", "AMBIGUOUS_TARGET", "NEEDS_WORDS", "LADDER_REFUSED") for f in facts)
            if plan_exec and beats.pending(g.get("plan")) and not waiting:          # the beat that just ran is spent, whatever its outcome
                p_ = g["plan"]
                p_["beats"][p_["cursor"]]["state"] = "done"; p_["cursor"] += 1
                if p_["cursor"] >= len(p_["beats"]):
                    p_["status"] = "done"
            reason = beats.interrupt_reason(res.get("ok", True), res.get("success"), [f for f in facts if f], [{"outcome": t["outcome"]} for t in trig_results])
            if reason and not (plan_exec and False):
                itr = beats.cancel(g, reason)
                if itr:
                    self.log("PLAN", actor=actor, data={"event": "interrupted", "detail": reason})
                    facts.append(itr)
            facts = [f for f in facts if f]
            narr = redact_for_narrator([f for f in facts if not f.get("dm_only")])
            self.log("FACT", actor=actor, data={"facts": narr})
            return {"ok": res.get("ok", True), "summary": res.get("summary", ""), "situation": situation, "tags": tags, "triggers": [{k: t[k] for k in ("id", "source", "outcome")} for t in trig_results],
                    "facts": facts, "parsed": parsed, "narrator_facts": narr}

    def clue_text(self, sp, beat, idx):
        for b in sp["beats"]:
            if b["id"] == beat and idx is not None:
                c = b["clues"][int(idx)]
                return c["text"] if isinstance(c, dict) else c
        return None

    def evaluate_triggers(self, st, g, sp, tags, actor, target_rec):
        results = []
        base = {"tags": tags, "flags": g["flags"], "scene_type": (g.get("scene") or {}).get("type"), "part": clock.date_of(g["t"])["part"],
                "stats": {"alert": g["flags"].get("alert", 0) if isinstance(g["flags"].get("alert", 0), int) else 0, "drift": (g.get("director") or {}).get("last_drift", 0)}}

        def logger(res):
            self.log("TRIG", actor=actor, data={"id": res["id"], "src": res["source"], "outcome": res["outcome"], "odds": res.get("odds"), "why": res["why"]}, dm=True)
        sources = []
        sc = g.get("scene")
        if sc:
            sources.append((f"scene:{sc.get('place_id', sc['type'])}", sc.get("triggers", []), {}))
        cp = self.current_checkpoint(g)
        if cp:
            sources.append((f"checkpoint:{cp['id']}", cp.get("triggers", []), {}))
        for nid in (sc or {}).get("npc_ids", []) + [n for n in (cp or {}).get("cast", []) if n not in (sc or {}).get("npc_ids", [])]:
            if self.creatures.exists(nid):
                rec = self.creatures.get(nid).d
                if rec["triggers"]:
                    sources.append((f"npc:{nid}", rec["triggers"], {"mood_band": ambient_band(rec), "attitude": rec["agenda"].get("attitude_to_party")}))
        for src, trs, extra in sources:
            ctx = {**base, **extra}
            if src.startswith("scene") or src.startswith("checkpoint"):
                present = [self.creatures.get(n).d for n in (sc or {}).get("npc_ids", []) if self.creatures.exists(n)]
                if present and "mood_band" not in ctx:
                    ctx["mood_band"] = max((ambient_band(r) for r in present), key=lambda b: M.bands().index(b))
            for r in TG.evaluate(trs, ctx, self.roller, src, log=logger):
                r["npc"] = src.split(":", 1)[1] if src.startswith("npc:") else None
                results.append(r)
        return results

    def apply_trigger_effect(self, st, g, tr, target_rec, actor):
        eff = tr.get("effect") or {}
        out = [{"type": "TRIGGER_FIRED", "id": tr["id"], "source": tr["source"], "note": eff.get("note")}]
        if eff.get("alert"):
            g["flags"]["alert"] = (g["flags"].get("alert", 0) if isinstance(g["flags"].get("alert", 0), int) else 0) + eff["alert"]
            out.append({"type": "ALERT", "level_dm_only": g["flags"]["alert"]})
        if eff.get("flag"):
            g["flags"][eff["flag"]] = True
        if eff.get("fight"):
            out.append({"type": "FIGHT_STARTS", "cause": tr["id"], "next": "new-encounter / add-combatant / initiative (moods roll at initiative)"})
        npc_id = tr.get("npc") or (target_rec or {}).get("id")
        if npc_id and self.creatures.exists(npc_id):
            rec = self.creatures.get(npc_id).d
            if eff.get("mood_shift"):
                base = ambient_band(rec)
                new = M.shift_band(base, eff["mood_shift"])
                rec["mood"]["current"] = new
                rec["mood"]["history"].append({"event": f"trigger {tr['id']}", "from": base, "to": new})
                self.creatures.save(rec)
                out.append({"type": "MOOD_SHIFT", "who": npc_id, "from": base, "to": new, "dm_only": True})
                self.log("MOOD", actor=npc_id, data={"trigger": tr["id"], "from": base, "to": new}, dm=True)
            if eff.get("attitude_step"):
                order = C.ATTITUDES
                cur = rec["agenda"].get("attitude_to_party", "neutral")
                new = order[max(0, min(len(order) - 1, order.index(cur) + eff["attitude_step"]))]
                rec["agenda"]["attitude_to_party"] = new
                self.creatures.save(rec)
                out.append({"type": "ATTITUDE_SHIFT", "who": npc_id, "from": cur, "to": new})
        if eff.get("clock") and eff["clock"] in g["clocks"]:
            g["clocks"][eff["clock"]]["filled"] = min(g["clocks"][eff["clock"]]["segments"], g["clocks"][eff["clock"]]["filled"] + 1)
        return out

    def _hydrate_skills_prof(self, c):
        """FB-172: a companion/NPC combatant cached before its skills_prof was known rolls trained
        skills UNTRAINED. Prefer the canonical creature record: fold its skills_prof into the cached
        combatant once (max() keeps any expertise already baked in). A negative result is cached as []
        so the record is read at most once per combatant."""
        if "skills_prof" in c or not c.get("creature_id") or c.get("creature_role") == "pc":
            return c
        try:
            cid = c["creature_id"]
            rec = self.creatures.get(cid).d if self.creatures.exists(cid) else None
        except Exception:
            rec = None
        sp = (rec or {}).get("skills_prof") if rec else None
        if not sp:
            c["skills_prof"] = []
            return c
        c["skills_prof"] = list(sp)
        pb = c.get("pb") or ((rec.get("stats") or {}).get("pb") or 0)
        sk = c.setdefault("skills", {})
        for s in sp:
            ab2 = C.SKILL_ABILITY.get(s)
            if ab2 and c.get("abilities", {}).get(ab2):
                m = c["abilities"][ab2]["mod"]
                sk[s] = max(sk.get(s, m), m + pb)
        return c

    def subject(self, st, g, enc, cid):
        if cid in enc["combatants"]:
            return self._hydrate_skills_prof(enc["combatants"][cid])
        if self.creatures.exists(cid):
            cr = self.creatures.get(cid)
            if cr.d["stats"] is None:
                cr, _ = npc.hydrate(self.creatures, cid)
            c = cr.to_combatant(enc)
            c["id"] = cid
            enc["combatants"][cid] = c
            return c
        raise GameError(f"unknown creature {cid!r}")

    def decide_and_act(self, st, g, enc, actor, move_id, target, target_rec, situation, tier, official, raw_dc, kind, d20, spell, option, time_cost, attack, reckless, push, mode, dmg, hew, text, stun=False, harm=False):
        rules = self.rules(st)
        if move_id is None:
            rf = [{"type": "ROLEPLAY", "note": "pure roleplay: no roll"}]
            if not timecost.in_combat(st):
                rf.append(self.charge(st, g, timecost.table()["roleplay_turn_s"], "roleplay exchange")[0])
            return {"ok": True, "facts": rf, "summary": "no roll"}
        mv = moves.get(move_id)
        a = self.subject(st, g, enc, actor)
        if hasattr(a, "get") and a.get("dead"):
            raise GameError(f"{actor} is dead")
        self.log("DECIDE", actor=actor, data={"procedure": situation, "move": move_id, "tier": tier, "official": official, "target": target}, dm=True)
        facts = []
        eng = mv.get("engine")
        if mv["kind"] == "skill_check":
            ck = kind or ("contested" if (situation == "contested") else "dc")
            counter = RS.ladder()["contests"].get(move_id, "")
            if ck == "contested" and counter.startswith("passive") and not kind:
                ck = "passive" if not (tier or official) else "dc"          # Stealth / Sleight of Hand are set against the target's passive Perception
            if raw_dc is not None:
                return {"ok": False, "facts": [{"type": "LADDER_REFUSED", "reason": f"a raw DC ({raw_dc}) cannot be passed by the narrator: propose a tier ({', '.join(RS.ladder()['tiers'])}) or an official fixed DC"}], "summary": "raw DC refused"}
            if ck == "dc" and not (tier or official):
                return {"ok": False, "facts": [{"type": "NEEDS_TIER", "fact": "NEEDS_DIFFICULTY_TIER", "move": move_id, "choose_from": list(RS.ladder()["tiers"]),
                                                "note": "name a difficulty tier; the ladder fixes the DC"}], "summary": "propose a difficulty tier"}
            if ck in ("passive", "contested") and target_rec and target_rec["stats"] is None:
                npc.hydrate(self.creatures, target_rec["id"]); target_rec = self.creatures.get(target_rec["id"]).d
                self.log("NPC", actor=target_rec["id"], data={"event": "hydrate", "why": "social/skill contest"})
            try:
                r = RS.skill_check(rules, a, move_id, tier=tier, official=official, target=target, target_rec=target_rec, kind=ck, d20=[int(x) for x in d20.split(",")] if isinstance(d20, str) else d20,
                                   tags=[], reason=text[:40])
            except RS.LadderError as e:
                return {"ok": False, "facts": [{"type": "LADDER_REFUSED", "reason": str(e)}], "summary": str(e)}
            self.log("CHECK", actor=actor, data={"skill": move_id, "nat": r["natural"], "total": r["total"], "ok": r["success"], "tier": r["tier"]})
            facts += r["facts"]
            self.exploration_time(g, move_id, time_cost, st, facts)
            return {"ok": True, "success": r["success"], "facts": facts, "summary": r["summary"]}
        if eng in ("short_rest", "long_rest"):
            return self.do_rest(st, g, enc, eng.split("_")[0], time_cost)
        # everything else is a rules action on the combatants
        kw = {}
        if eng in ("attack", "opportunity_attack", "two_weapon") or mv["kind"] == "weapon_attack":
            kw = {"attack": attack, "reckless": reckless, "push": push, "mode": mode}
        d20l = [int(x) for x in d20.split(",")] if isinstance(d20, str) else d20
        if (eng in ("attack",) or mv["kind"] == "weapon_attack") and dmg:
            kw["dmg_rolls"] = [int(x) for x in dmg.split(",")]
        if eng in ("attack", "opportunity_attack", "two_weapon") or mv["kind"] == "weapon_attack":
            if not target:
                return {"ok": False, "facts": [{"type": "NEEDS_TARGET", "fact": "TARGET_REQUIRED"}], "summary": "needs a target"}
            t = self.subject(st, g, enc, target)
            opt = str(option or "").lower()
            res = rules.resolve_attack(a, t, attack=attack or (mv["name"] if mv["kind"] == "weapon_attack" else None), reckless=reckless, push=push, mode=mode, d20=d20l,
                                       dmg_rolls=kw.get("dmg_rolls"), hew=hew, opportunity=(eng == "opportunity_attack"), bonus_action=(eng == "two_weapon"),
                                       stun=bool(stun or "stun" in opt), harm=bool(harm or "harm" in opt))
        else:
            res = F.use_move(rules, a, move_id, target=target, option=option, d20=d20l, targets=[target] if target else None, push=push)
        for f in res.get("facts", []):
            facts.append(f)
        if not timecost.in_combat(st):                  # an action outside initiative costs one round (6 s); in a fight the round pays for it
            tf = self.charge(st, g, timecost.table()["out_of_combat_action_s"], f"{move_id} (out of combat)")
            facts.append(tf[0])
        for f in res.get("facts", []):
            k = f.get("type")
            if k in ("attack",):
                self.log("DMG" if False else "CHECK", actor=actor, data={"attack": f.get("attack"), "hit": f.get("hit"), "total": f.get("total"), "t": f.get("target")}, encounter=None)
            if k == "damage_applied":
                self.log("DMG", actor=f.get("source"), data={"t": f["target"], "amt": f["total"]})
        return {"ok": res.get("ok", True), "success": res.get("success", res.get("hit")), "facts": facts, "summary": res.get("summary", "")}

    def exploration_time(self, g, move_id, time_cost, st, facts):
        """The skill check's own time (data/time_costs.json, or the narrator's --time).  In a fight the round pays for it."""
        fight = timecost.in_combat(st)
        if fight and not time_cost:
            return
        secs = clock.parse_amount(time_cost) if time_cost else timecost.skill_s(move_id)
        tf = self.charge(st, g, secs, f"{move_id}", in_fight=fight)
        facts.append(tf[0])
        facts += [f for f in tf[1:] if f["type"] in ("WANDER", "CLOCK", "CLOCK_FULL", "WEATHER", "SCHEDULED_EVENT", "SUPPLY", "TOWN_EVENT", "weather_shift")]

    def sync_party_to_records(self, st, g):
        enc = st.get("encounter")
        if not enc:
            return
        for pid in g.get("party", []):
            if pid in enc["combatants"] and self.creatures.exists(pid):
                cr = self.creatures.get(pid)
                cr.sync_from_combatant(enc["combatants"][pid])
                self.creatures.save(cr.d)

    def do_rest(self, st, g, enc, kind, time_cost):
        facts = []
        self.sync_party_to_records(st, g)
        try:                                                       # FB-144: a rest restores everyone traveling with the party (joined companions and allies), not only game['party']
            import restcare as _RC
            _allies = _RC.traveling_ids(g)
        except Exception:
            _RC, _allies = None, []
        for pid in list(g.get("party", [])) + _allies:
            if not self.creatures.exists(pid):
                continue
            rec = self.creatures.get(pid).d
            hd = rec["resources"].get("Hit Dice", {}).get("cur", 0) if kind == "short" else 0
            spend = min(hd, 2) if kind == "short" and rec["stats"]["hp"]["current"] < rec["stats"]["hp"]["max"] else 0
            facts += F.rest_record(rec, kind, self.roller, hd=spend)
            self.creatures.save(rec)
            if pid in enc["combatants"]:
                c = enc["combatants"][pid]
                c["hp"] = rec["stats"]["hp"]["current"]; c["temp_hp"] = rec["stats"]["hp"]["temp"]
                c["uses"] = {k: v["cur"] for k, v in rec["resources"].items()}
                c["slots"] = copy.deepcopy(rec.get("slots", {}))
                if kind == "long":
                    c["rage"] = None; c["effects"] = {}; c["concentrating"] = None
                    # FB-171: a long rest clears transient conditions on the RECORD (rest_record keeps only
                    # exhaustion); mirror that onto the combatant so a manual 'poisoned' (drunk) does not
                    # survive the night. Matches to_combatant's record->combatant condition conversion.
                    c["conditions"] = {cn["name"]: {k: v for k, v in cn.items() if k != "name"} for cn in rec["conditions"]}
                    if c.get("orig_size"):
                        F.shrink(None, c)
        if _RC:
            try:
                _bs = _RC.rest_beasts(g, kind)
                if _allies or _bs:
                    facts.append({"type": "ALLIES_RESTED", "allies": _allies, "beasts": _bs})
            except Exception:
                pass
        tbl = timecost.table()
        secs = clock.parse_amount(time_cost) if time_cost else (tbl["short_rest_s"] if kind == "short" else tbl["long_rest_s"])
        tf = self.charge(st, g, secs, f"{kind} rest")
        facts.insert(0, tf[0])
        facts += [f for f in tf[1:] if f["type"] in ("WANDER", "CLOCK", "CLOCK_FULL", "WEATHER", "SCHEDULED_EVENT", "SUPPLY", "TOWN_EVENT", "EFFECT_ENDED", "WILD_SHAPE_ENDED")]
        try:                                                      # FB-76: effects that last 'until a rest' end now; hour-long ones already ended with the clock
            import statusfx
            facts += statusfx.timed_on_rest(st, kind)
        except Exception:
            pass
        if _RC:
            try:
                facts += _RC.supply_facts(g, enc)                      # FB-144: low-food warnings at 3 days and 1 day, prisoners line
            except Exception:
                pass
        return {"ok": True, "facts": facts, "summary": f"the party takes a {kind} rest"}
