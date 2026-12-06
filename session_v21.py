#!/usr/bin/env python3.11
"""session_v21.py: Session methods added in v2.1 (mixed into game.Session): stored plan, post-combat, search, reads, say, transcript capture."""
import time
import beats, aftermath as AF, social, transcript, settings, timecost


class V21Mixin:
    # ---------------------------------------------------------------- helpers
    def redact(self, facts):
        import game
        return game.redact_for_narrator(facts)

    def capture(self, text, src, actor=None):
        return transcript.capture(self, text, src, actor)

    # ---------------------------------------------------------------- A: the stored plan
    def plan_set(self, text, actor):
        self.capture(text, "plan-set", actor)
        with self.mutate("plan-set") as st:
            g = self.game(st)
            bl = beats.split_beats(text)
            g["plan"] = beats.new_plan(text, actor, bl, self.parse_context(st, g, actor))
            self.log("PLAN", actor=actor, data={"event": "stored", "detail": " | ".join(bl)})
            view = beats.view(g["plan"])
        return {"ok": True, "summary": f"plan stored ({len(view['beats'])} beats); nothing was executed and no time has passed", "facts": [
            {"type": "PLAN_STORED", "actor": actor, "beats": [{"i": b["i"], "text": b["text"], "likely_move": b["likely_move"]} for b in view["beats"]],
             "executed": "nothing: a plan is intent; `plan-next --confirm` runs one beat at a time"}]}

    def plan_show(self):
        st, g = self.peek()
        v = beats.view(g.get("plan"))
        return {"ok": True, "summary": "no plan stored" if not v else f"plan {v['status']}: beat {v['cursor'] + 1} of {len(v['beats'])} is next", "facts": [{"type": "PLAN", "plan": v}] if v else []}

    def plan_cancel(self, reason="the player changed their mind"):
        with self.mutate("plan-cancel") as st:
            g = self.game(st)
            f = beats.cancel(g, reason)
            if f:
                self.log("PLAN", data={"event": "cancelled", "detail": reason})
        return {"ok": True, "summary": "plan cancelled" if f else "no plan to cancel", "facts": [f] if f else []}

    def plan_next(self, confirm=False, **kw):
        st, g = self.peek()
        plan = g.get("plan")
        if not beats.pending(plan):
            return {"ok": False, "summary": "no stored plan with beats left", "facts": [{"type": "NO_PLAN"}]}
        b = plan["beats"][plan["cursor"]]
        actor = kw.pop("actor", None) or plan["actor"]
        if not confirm:
            return {"ok": True, "summary": f"beat {b['i'] + 1}: '{b['text']}' is next; run again with --confirm once the player agrees", "facts": [
                {"type": "PLAN_NEXT_PREVIEW", "beat": b["text"], "likely_move": b["hint"]["move"], "executed": "nothing yet"}]}
        res = self.turn(b["text"], actor, plan_exec=True, **kw)
        self.log("PLAN", actor=actor, data={"event": "beat-run", "detail": b["text"]})
        return res

    # ---------------------------------------------------------------- B: after the fight
    def encounter_end(self):
        return AF.encounter_end(self)

    def loot_options(self, area=None):
        return AF.loot_options(self, area)

    def search(self, actor, target, time_amt=None, skill=None, tier=None, d20=None, area=None):
        return AF.search(self, actor, target, time_amt, skill, tier, d20, area)

    # ---------------------------------------------------------------- C, D, E
    def _beat_time(self, res, secs, why):
        """Every beat costs time (item M): charge it and hand the TIME fact back with the beat's facts."""
        if not res.get("ok", True) and not res.get("success") and any(f.get("type") in ("NEEDS_WORDS", "NOT_FOUND", "NEEDS_NPC_RECORD", "BAD_SKILL") for f in res.get("facts", [])):
            return res
        with self.mutate("beat-time") as st:
            g = self.game(st)
            if not timecost.active(st):
                pf = timecost.paused_fact(st)                                  # FB-151: never skip silently
                if pf:
                    res["facts"] = list(res.get("facts", [])) + [pf]
                return res
            tf = self.charge(st, g, secs, why, in_fight=timecost.in_combat(st))
        res["facts"] = list(res.get("facts", [])) + [tf[0]] + [f for f in tf[1:] if f["type"] in ("WANDER", "CLOCK_FULL", "WEATHER", "SCHEDULED_EVENT", "SUPPLY", "TOWN_EVENT", "weather_shift")]
        return res

    def read(self, actor, ref, skill="perception", tier=None, d20=None):
        self.capture(f"read {ref} ({skill})", "read", actor)
        res = social.read(self, actor, ref, skill, tier, d20)
        return self._beat_time(res, timecost.table()["read_s"].get(skill, 60), f"read {ref} ({skill})")

    def say(self, actor, ref, words, skill=None, tier=None, d20=None, long=False, no_quirk=False):
        self.capture(words, "say", actor)
        res = social.say(self, actor, ref, words, skill, tier, d20, no_quirk=no_quirk)
        try:                                                                      # FB-24: an order to a joined ally is stored for his next combat turn
            import ally
            f_ = ally.record_order(self, ref, words, actor) if res.get("ok") else None
            if f_:
                res["facts"] = list(res.get("facts", [])) + [f_]
        except Exception:
            pass
        return self._beat_time(res, timecost.dialogue_s(words, long), f"conversation with {ref}")

    def npc_from_combatant(self, cid, name=None, culture=None, template=None, bound=False):
        return social.npc_from_combatant(self, cid, name, culture, template, bound)

    def captive_scene(self, ref, place=None, bound=False):
        return social.captive_scene(self, ref, place, bound)

    # ---------------------------------------------------------------- M: overland travel by pace and terrain
    def travel(self, miles, pace="normal", terrain="road", why=None):
        with self.mutate("travel") as st:
            g = self.game(st)
            secs = timecost.travel_s(float(miles), pace, terrain)
            g.pop("scene_pause", None)
            _t0 = g["t"]                                                             # B1: travel encounters (opt-in; [] unless campaign_cfg travel_encounters.enabled)
            tf = self.charge(st, g, secs, why or f"travel {miles} mi ({pace}, {terrain})")
            g["scene_started_t"] = g["t"]
            import travel_enc as _TE
            _te = _TE.on_travel(self.roller, g, _t0, secs, terrain)
        facts = [tf[0]] + [f for f in tf[1:] if f["type"] in ("WANDER", "CLOCK", "CLOCK_FULL", "WEATHER", "SCHEDULED_EVENT", "SUPPLY", "TOWN_EVENT", "weather_shift")]
        if _TE.config():
            facts = _TE.strip_wander(facts, _TE.config()) + _te
        res = {"ok": True, "summary": f"travelled {miles} mi ({pace}, {terrain}): {secs // 3600}h {(secs % 3600) // 60}m", "facts": facts}
        try:                                                                         # DMG-2024 area 8: the pace's check effects + the terrain's pace cap (extra key, facts unchanged)
            import exploration as _X
            res["pace_effects"] = _X.pace(pace, terrain)
        except Exception:
            pass
        return res
