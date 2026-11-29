#!/usr/bin/env python3.11
"""rules.py: the 2024 combat rules, applied to the state dict. Every function returns FACTS (dicts) + a one-line summary.

IMPLEMENTED: initiative (individual or grouped), attack rolls (adv/dis stacking, nat 1/20, crit, auto-crit vs Paralyzed/Unconscious
within 5 ft, cover, ranged-in-melee and long-range disadvantage, Pack Tactics, Sunlight Sensitivity, Aura of Authority, Parry,
Redirect Attack), conditional damage riders (adv / grappled / bloodied), saving throws (condition auto-fails, adv/dis), ability checks,
save-based area effects, damage (resistance -> vulnerability, immunity, temp HP, instant death, massive damage, death-save failures at
0 HP), healing, death saves, stabilizing, 2024 conditions (derived effects), turn start/end bookkeeping, recharge, movement with
pathfinding + difficult terrain + opportunity attacks, grid distance (simple or 5-10-5), cover, line of effect.

NOT IMPLEMENTED (raises/returns a NEEDS_DM_RULING fact instead of guessing): multi-square footprints for Large+ creatures;
spellcasting by monsters (Priest Spirit Guardians etc.); PC class features (Sneak Attack, Rage, smites...: supply them as
--extra-damage / --adv / --dis flags from the player's report); reactions other than Parry/Redirect/OA; grappling/shoving as
contested actions (use `check`); hiding/stealth/surprise; mounts; flying/3-D positions; lair actions; legendary actions;
exhaustion beyond the d20/speed penalties; weapon mastery properties; conditions from riders other than Prone/Grappled.
"""
import math, re, copy

import grid, monsters
import features as F
import boardfeat as BFT          # FB-33: board feature layer hooks (reachable / move / round tick / cover / dist); every hook is a no-op when the encounter has no features

CONDITION_LIST = ["blinded", "charmed", "deafened", "exhaustion", "frightened", "grappled", "incapacitated", "invisible",
                  "paralyzed", "petrified", "poisoned", "prone", "restrained", "stunned", "unconscious"]
IMPLIES = {"paralyzed": {"incapacitated"}, "stunned": {"incapacitated"}, "unconscious": {"incapacitated", "prone"},
           "petrified": {"incapacitated"}}
SPEED_ZERO = {"grappled", "restrained", "paralyzed", "stunned", "unconscious", "petrified"}
AUTOFAIL_STR_DEX = {"paralyzed", "stunned", "unconscious", "petrified"}
SIZES = ["Tiny", "Small", "Medium", "Large", "Huge", "Gargantuan"]
HEALER_CLASSES = {"cleric", "druid", "bard", "paladin"}
CASTER_CLASSES = {"wizard", "sorcerer", "warlock", "cleric", "druid", "bard", "artificer"}

NOT_IMPLEMENTED = [
    "Large+ creature multi-square footprints (treated as 1 square)", "monster spellcasting (e.g. Priest Spirit Guardians)",
    "PC class features (Sneak Attack, Rage, smites, etc.): pass --extra-damage/--adv/--dis from the player's report",
    "reactions other than Parry, Redirect Attack, Opportunity Attack", "grapple/shove as contested actions (use `check`)",
    "hiding, stealth, surprise rounds", "mounts, flying and 3-D positions", "lair/legendary actions",
    "weapon mastery properties", "condition riders other than Prone/Grappled",
]


def ruling(topic, detail, blocking=True, **extra):
    return {"type": "NEEDS_DM_RULING", "topic": topic, "detail": detail, "blocking": blocking, **extra}


class RulesError(Exception):
    pass


def hit_shield_check(rules, a, t, nat, total, ac, facts):
    """Shield (reaction): a defender who readied it (auto_shield) casts it when the +5 would turn this hit into a miss. SRD: +5 AC including against the triggering attack."""
    if not t.get("auto_shield") or t.get("shield_bonus") or nat == 20 or nat is None or not F.has(t, "shield_spell") or t["side"] == a["side"]:
        return False
    if not (total >= ac and total < ac + 5):
        return False
    if t.get("reaction_used") or t.get("slots", {}).get("1", 0) <= 0 or rules.is_incapacitated(t):
        return False
    t["slots"]["1"] -= 1; t["reaction_used"] = True; t["shield_bonus"] = 5
    facts.append({"type": "reaction", "who": t["id"], "reaction": "Shield", "ac_bonus": 5, "slot_left": t["slots"]["1"]})
    return True


def pcs_skill_table(name):
    """Skill table of the PC named `name` in engine/pcs/*.json, or None."""
    import glob, json, os
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pcs")
    for p in sorted(glob.glob(os.path.join(here, "*.json"))):
        try:
            d = json.load(open(p, encoding="utf8"))
        except Exception:
            continue
        if d.get("name") == name and isinstance(d.get("skills"), dict):
            return d["skills"]
    return None


class Rules:
    oa_prompt = False        # v2.1 (bug 6): when True, an enemy leaving a PC's reach PAUSES for the player's opportunity-attack decision (cli enemy-turn sets it)

    def __init__(self, state, roller):
        self.s = state
        self.r = roller
        self.profile_lookup = None  # set by cli: combatant -> tactics profile (for Redirect Attack gating)
        self.fallback = None        # BUG-10: ref -> combatant for promoted NPCs / creature records that are not in the encounter (set by cli / Session.rules)
        try:
            roller.mode_of = self.dice_mode_of      # FB-27: the Roller asks which mode a character is in (NO-DICE MODE = the engine rolls the PC's dice too)
        except Exception:
            pass

    # ------------------------------------------------------------ FB-27 dice mode
    def dice_mode_of(self, who):
        """'player' | 'engine' | None (nothing recorded = legacy behaviour) for a combatant dict or an id/player name."""
        import dicemode
        try:
            g = (self.s.get("campaign") or {}).get("game")
        except Exception:
            return None
        if not g:
            return None
        if isinstance(who, dict):
            return dicemode.mode_in_game(g, who.get("id"), who.get("player"))
        who = str(who).split(":")[0]                  # spell sources look like "sample_c:burning_hands"
        return dicemode.mode_in_game(g, who, who)

    def pc_engine(self, c):
        """True when this character is in NO-DICE MODE: the engine rolls all of its dice."""
        return self.dice_mode_of(c) == "engine"

    # ------------------------------------------------------------ access
    @property
    def enc(self):
        if not self.s.get("encounter"):
            raise RulesError("no encounter: run `new-encounter` first")
        return self.s["encounter"]

    def c(self, ref):
        cb = self.enc["combatants"]
        if ref in cb:
            return cb[ref]
        low = ref.lower().replace(" ", "_")
        if low in cb:
            return cb[low]
        hits = [v for v in cb.values() if v["name"].lower() == ref.lower() or v["id"].startswith(low)]
        if len(hits) == 1:
            return hits[0]
        if not hits and self.fallback:
            got = self.fallback(ref)
            if got:
                return got
        raise RulesError(f"combatant {ref!r}: " + ("ambiguous: " + ", ".join(h["id"] for h in hits[:8]) if hits else "not found"))

    def alive(self, c):
        return not c["dead"] and not c["fled"] and (c["hp"] > 0 or c["death_saves_enabled"])

    def standing(self, c):
        """Can act at all: alive, above 0 HP, not incapacitated."""
        return not c["dead"] and not c["fled"] and c["hp"] > 0 and not self.is_incapacitated(c)

    def conds(self, c):
        s = set(c["conditions"])
        for k in list(s):
            s |= IMPLIES.get(k, set())
        return s

    def has(self, c, cond):
        return cond in self.conds(c)

    def is_incapacitated(self, c):
        return "incapacitated" in self.conds(c)

    def bloodied(self, c):
        return 0 < c["hp"] <= c["max_hp"] // 2

    def mode(self):
        return self.enc.get("diagonal", "simple")

    # ---- footprints (Large+ creatures occupy NxN squares when enabled) and elevation
    def fp_enabled(self, c):
        return bool(c.get("footprint") or (self.s.get("encounter") or {}).get("footprints"))

    def size_n(self, c):
        return grid.SIZE_N.get(c.get("size", "Medium"), 1) if self.fp_enabled(c) else 1

    def fp(self, c, origin=None):
        origin = origin or c["pos"]
        if not origin:
            return []
        n = self.size_n(c)
        return grid.footprint(origin, n) if n > 1 else [origin]

    def dist(self, a, b):
        if not a["pos"] or not b["pos"]:
            return None
        if self.size_n(a) == 1 and self.size_n(b) == 1:
            h = grid.dist_ft(a["pos"], b["pos"], self.mode())
        else:
            h = grid.min_dist_ft(self.fp(a), self.fp(b), self.mode())
        dz = abs(a.get("elevation", 0) + a.get("board_elev", 0) - b.get("elevation", 0) - b.get("board_elev", 0))          # FB-33 hook 6: standing on a table / rigging counts
        return max(h, dz) if dz else h        # engine convention (not printed text): 3-D distance = the larger of horizontal and vertical feet

    def fdist_cell(self, c, cell, e):
        """Distance from creature c standing at `cell` (origin) to creature e (footprint-aware)."""
        n = self.size_n(c)
        cells = grid.footprint(cell, n) if n > 1 else [cell]
        h = grid.min_dist_ft(cells, self.fp(e), self.mode())
        dz = abs(c.get("elevation", 0) + c.get("board_elev", 0) - e.get("elevation", 0) - e.get("board_elev", 0))
        return max(h, dz) if dz else h

    def enemies_of(self, c):
        return [o for o in self.enc["combatants"].values() if o["side"] != c["side"] and not o["dead"] and not o["fled"] and not o.get("absent")]      # FB-164: absent = not in this fight

    def allies_of(self, c, include_self=False):
        return [o for o in self.enc["combatants"].values() if o["side"] == c["side"] and not o["dead"] and not o["fled"] and not o.get("absent")
                and (include_self or o["id"] != c["id"])]

    def occupied(self, exclude=None, elevation=None):
        """{square: creature id} for every square a creature occupies (footprints included). Airborne creatures only block airborne movers."""
        out = {}
        for o in self.enc["combatants"].values():
            if not o["pos"] or o["dead"] or o["fled"] or o["id"] == exclude:
                continue
            if elevation is not None and (o.get("elevation", 0) > 0) != (elevation > 0):
                continue
            for cell in self.fp(o):
                out[cell] = o["id"]
        return out

    def log_event(self, kind, **kw):
        ev = {"round": self.enc["round"], "kind": kind, **kw}
        self.enc["log"].append(ev)
        self.enc["log"] = self.enc["log"][-500:]
        return ev

    # ------------------------------------------------------------ conditions
    def add_condition(self, c, name, source=None, rounds=None, ends="end_of_turn", **extra):
        name = name.lower()
        if name not in CONDITION_LIST:
            raise RulesError(f"unknown condition {name!r}; known: {', '.join(CONDITION_LIST)}")
        if name in c["condition_immunities"]:
            return [{"type": "condition_immune", "target": c["id"], "condition": name}]
        rec = {"source": source, "rounds": rounds, "ends": ends, **extra}
        if name == "exhaustion":
            rec["level"] = c["conditions"].get("exhaustion", {}).get("level", 0) + extra.get("level", 1)
        c["conditions"][name] = rec
        facts = [{"type": "condition_added", "target": c["id"], "condition": name, "source": source, "rounds": rounds}]
        if c.get("elevation", 0) > 0 and not c["dead"]:
            facts += F.check_fall(self, c)
        return facts

    def remove_condition(self, c, name):
        name = name.lower()
        if name in c["conditions"]:
            del c["conditions"][name]
            return [{"type": "condition_removed", "target": c["id"], "condition": name}]
        return []

    def exhaustion(self, c):
        return c["conditions"].get("exhaustion", {}).get("level", 0)

    def speed_of(self, c, kind="walk"):
        if self.conds(c) & SPEED_ZERO:
            return 0
        base = c["speed"].get(kind, c["speed"].get("walk", 30) if kind == "walk" else 0)
        base -= 5 * self.exhaustion(c) if self.exhaustion(c) else 0
        base -= c.get("speed_penalty", 0)
        return max(0, base)

    # ------------------------------------------------------------ initiative
    def roll_initiative(self, group_enemies=False, player_rolls=None):
        """player_rolls: {combatant_id: total_or_d20_face}. Physical rolls are the d20 FACE (modifier added here)."""
        enc = self.enc
        facts, groups = [], {}
        player_rolls = {k: v for k, v in (player_rolls or {}).items() if self.dice_mode_of(k) != "engine"}      # FB-27: NO-DICE MODE PCs always roll on the engine
        for c in enc["combatants"].values():
            if c["dead"] or c["fled"] or c.get("absent"):
                continue
            key = c.get("group") if group_enemies and c["side"] == "enemy" else c["id"]
            if key in groups:
                c["initiative"] = groups[key]["initiative"]
                c["init_tiebreak"] = groups[key]["tb"]
                facts.append({"type": "initiative", "who": c["id"], "total": c["initiative"], "grouped_with": groups[key]["lead"]})
                continue
            mod = c["initiative_bonus"] - 2 * self.exhaustion(c)
            adv = "adv" if ("invisible" in self.conds(c)) else None
            if c["id"] in player_rolls:
                res = self.r.player_roll(f"d20{mod:+d}" if mod else "d20", [player_rolls[c["id"]]], who=c["id"], context="initiative", adv=None)
            else:
                res = self.r.d20(mod, adv=adv, who=c["id"], context="initiative")
            c["initiative"] = res["total"]
            c["init_tiebreak"] = c["abilities"]["dex"]["score"] * 100 + int(self.r.uniform() * 99)
            if group_enemies and c["side"] == "enemy":
                groups[key] = {"initiative": c["initiative"], "tb": c["init_tiebreak"], "lead": c["id"]}
            facts.append({"type": "initiative", "who": c["id"], "d20": res.get("natural"), "mod": mod, "total": c["initiative"],
                          "source": res["source"]})
        order = sorted([c for c in enc["combatants"].values() if not c["dead"] and not c["fled"] and not c.get("absent")],
                       key=lambda c: (-c["initiative"], -c.get("init_tiebreak", 0)))
        enc["order"] = [c["id"] for c in order]
        enc["round"], enc["turn_index"], enc["active"], enc["initiative_done"], enc["status"] = 1, 0, True, True, "running"
        for c_ in enc["combatants"].values():
            facts += F.on_initiative(self, c_)
        facts.append({"type": "order", "order": [(i, enc["combatants"][i]["initiative"]) for i in enc["order"]]})
        self._start_turn_reset(self.current())
        return {"ok": True, "facts": facts, "summary": "Initiative: " + ", ".join(
            f"{enc['combatants'][i]['name']} {enc['combatants'][i]['initiative']}" for i in enc["order"])}

    def current(self):
        enc = self.enc
        if not enc["order"]:
            return None
        return enc["combatants"][enc["order"][enc["turn_index"] % len(enc["order"])]]

    def _start_turn_reset(self, c):
        if not c:
            return
        c.update(reaction_used=False, action_used=False, bonus_used=False, moved_ft=0, disengaged=False, dashed=False, dodging=False)
        F.reset_turn(c)
        c["extra_move_ft"] = 0

    # ------------------------------------------------------------ turn flow
    def start_turn_effects(self, c):
        """Start-of-turn bookkeeping: recharge rolls, start-of-turn condition expiry, death save prompts."""
        facts = []
        self._start_turn_reset(c)
        facts += F.on_turn_start(self, c)
        for name, rec in list(c["conditions"].items()):
            if rec.get("ends") == "start_of_turn" and rec.get("rounds") is not None:
                rec["rounds"] -= 1
                if rec["rounds"] <= 0:
                    facts += self.remove_condition(c, name)
        if c["kind"] == "monster":
            for act in c.get("monster_actions", []):
                if act.get("recharge") and not c["recharge_ready"].get(act["name"], True):
                    lo = act["recharge"][0]
                    res = self.r.roll("1d6", who=c["id"], context=f"recharge {act['name']}")
                    ok = res["total"] >= lo
                    c["recharge_ready"][act["name"]] = ok
                    facts.append({"type": "recharge", "who": c["id"], "action": act["name"], "roll": res["total"], "needs": lo, "ready": ok})
        if c["hp"] == 0 and c["death_saves_enabled"] and not c["dead"] and not c["stable"]:
            facts.append({"type": "DEATH_SAVE_DUE", "who": c["id"], "note": "roll a death save: `death-save <id>` (engine) or `player-roll` for physical dice"})
        if c.get("concentrating") and self.is_incapacitated(c):
            facts.append({"type": "concentration_ended", "who": c["id"], "spell": c["concentrating"]})
            c["concentrating"] = None
        return facts

    def end_turn_effects(self, c):
        facts = F.on_turn_end(self, c)
        for name, rec in list(c["conditions"].items()):
            if rec.get("ends") == "end_of_turn" and rec.get("rounds") is not None:
                rec["rounds"] -= 1
                if rec["rounds"] <= 0:
                    facts += self.remove_condition(c, name)
        return facts

    def open_flee_oa_window(self, c):
        """FB-164: a creature that flees WITHOUT Disengaging and without a board position (theatre of the mind) leaves an opportunity-attack window:
        conscious party members with a reaction left may `resolve-attack <pc> <fleer> --opportunity` until the end of the next turn (ask the player first, FB-143).
        Returns the OPPORTUNITY_ATTACK_WINDOW fact or None."""
        if c.get("disengaged") or c["side"] == "party":
            return None
        who = [o for o in self.enemies_of(c) if o["side"] == "party" and o["hp"] > 0 and not o.get("reaction_used") and not self.is_incapacitated(o)
               and not o.get("absent") and not o.get("surrendered")]
        if not who:
            return None
        c["fled_oa"] = {"eligible": [o["id"] for o in who], "turn_ends": 0, "round": self.enc.get("round")}
        return {"type": "OPPORTUNITY_ATTACK_WINDOW", "mover": c["id"], "mover_name": c["name"], "who_may_strike": [o["id"] for o in who],
                "who_may_strike_names": [o["name"] for o in who],
                "answer_with": f"resolve-attack <pc> {c['id']} --opportunity (uses that PC's reaction; ask the player first)",
                "note": "theatre of the mind: the engine cannot see reach; offer it only to those within 5 ft. The window closes when the next party turn ends."}

    def end_turn(self):
        enc = self.enc
        cur = self.current()
        facts = self.end_turn_effects(cur) if cur else []
        for o in enc["combatants"].values():           # FB-164: a flee opportunity-attack window closes when the next PARTY turn ends (or a full round later)
            w = o.get("fled_oa")
            if w:
                if cur and cur["side"] == "party":
                    w["turn_ends"] = w.get("turn_ends", 0) + 1
                if w.get("turn_ends", 0) >= 1 or not w.get("eligible") or (enc.get("round") or 0) - (w.get("round") or 0) >= 2:
                    o.pop("fled_oa", None)
        n = len(enc["order"])
        if n == 0:
            return {"ok": False, "facts": [ruling("no initiative order", "run `initiative` first")], "summary": "no initiative order"}
        for _ in range(n + 1):
            enc["turn_index"] += 1
            if enc["turn_index"] >= n:
                enc["turn_index"] = 0
                enc["round"] += 1
                enc["round_flags"] = {}
                facts.append({"type": "new_round", "round": enc["round"]})
                try:                                                                   # FB-76: each completed combat round moves the WORLD clock 6 s (timed effects tick during fights)
                    import statusfx
                    facts += statusfx.combat_round_clock(self)
                except Exception as _e:
                    facts.append({"type": "info", "note": f"combat clock: {_e}", "dm_only": True})
                facts += self.board_round_tick()                                       # FB-33 hook 4
            nxt = enc["combatants"][enc["order"][enc["turn_index"]]]
            if not nxt["dead"] and not nxt["fled"] and not nxt.get("absent"):
                break
        facts += self.start_turn_effects(nxt)
        status = self.encounter_status()
        if status["over"]:
            facts.append({"type": "ENCOUNTER_OVER", **status})
        facts.append({"type": "turn", "who": nxt["id"], "name": nxt["name"], "side": nxt["side"], "round": enc["round"]})
        return {"ok": True, "facts": facts, "summary": f"Round {enc['round']}: {nxt['name']}'s turn"}

    def end_turn_checked(self, extend=None, let_lapse=False):
        """v2.1 (FB-1): offer the player what can still be kept alive before the turn ends.  Blocks (turn NOT ended) until answered with extend=[...] or let_lapse=True."""
        if self.enc.get("pending_oa"):
            return {"ok": False, "facts": [{"type": "OPPORTUNITY_ATTACK_OFFER", "mover": self.enc["pending_oa"]["mover"], "who_may_strike": self.enc["pending_oa"]["threats"], "paused": "answer with enemy-turn --take-oa / --skip-oa first"}],
                    "summary": "an opportunity-attack offer is waiting"}
        cur = self.current()
        facts = []
        if cur and self.enc.get("order"):
            prompts = F.end_turn_prompts(self, cur)
            try:
                import combatflow as _CF
                prompts = prompts + _CF.unused_prompts(self, cur)               # FB-143 (opt-in combat_flow): unused movement / bonus action / reaction
            except Exception:
                pass
            if prompts and not (extend or let_lapse):
                return {"ok": False, "facts": prompts, "summary": f"{cur['name']}: the turn is NOT ended; " + " / ".join(p["text"] for p in prompts), "blocked": True}
            for key in (extend or []):
                r = F.apply_extend(self, cur, key)
                facts += r["facts"]
                if not r.get("ok", True):
                    return {"ok": False, "facts": facts, "summary": r.get("summary", "could not extend"), "blocked": True}
            if let_lapse and prompts:
                facts.append({"type": "LAPSE_ACCEPTED", "who": cur["id"], "effects": [p["kind"] for p in prompts]})
        res = self.end_turn()
        res["facts"] = facts + res["facts"]
        return res

    def encounter_status(self):
        cb = self.enc["combatants"].values()
        foes = [c for c in cb if c["side"] == "enemy" and not c["dead"] and not c["fled"] and not c.get("surrendered") and not (c.get("knocked_out") and c["hp"] <= 0)]
        pcs = [c for c in cb if c["side"] == "party" and not c["dead"] and not c.get("ai_controlled") and not c.get("absent") and not c["fled"]]
        standing_pcs = [c for c in pcs if c["hp"] > 0]
        if not foes:
            return {"over": True, "result": "party_victory", "survivors": [c["id"] for c in pcs]}
        if not standing_pcs:
            try:                                                   # one-time rescue (rescue.py): a fighting rescuer, or one about to arrive, keeps it open
                import rescue as _RS
                if _RS.holds_fight_open(self.enc):
                    return {"over": False, "foes": len(foes), "pcs_standing": 0}
            except Exception:
                pass
            return {"over": True, "result": "party_defeated", "dead": [c["id"] for c in cb if c["side"] == "party" and c["dead"]]}
        return {"over": False, "foes": len(foes), "pcs_standing": len(standing_pcs)}

    # ------------------------------------------------------------ attacks
    def _norm_attack(self, atk):
        return atk

    def pick_attack(self, c, name=None, mode=None):
        atks = c["attacks"]
        if not atks:
            raise RulesError(f"{c['id']} has no attacks defined")
        if name is None:
            return atks[0]
        for a in atks:
            if a["name"].lower() == name.lower():
                return a
        hits = [a for a in atks if name.lower() in a["name"].lower()]
        if len(hits) == 1:
            return hits[0]
        if name.strip().lower() in ("unarmed strike", "unarmed", "punch", "kick"):          # FB-164: every creature has an Unarmed Strike (2024 PHB)
            return self.default_unarmed(c)
        raise RulesError(f"{c['id']} has no attack {name!r}; has: {', '.join(a['name'] for a in atks)} (and the universal Unarmed Strike)")

    def subdual_intent(self, a):
        """FB-164: True when this attacker declared subdual / non-lethal intent in the CURRENT encounter (`hostile declare <a> <t> --kind subdual|--nonlethal`)."""
        return bool((self.enc.get("subdual") or {}).get(a["id"]))

    def knockout_intent(self, a, mode, nonlethal=False, lethal=False):
        """FB-164 (2024 PHB, Knocking Out a Creature): when a MELEE attack reduces a creature to 0 HP, the attacker may knock it out instead
        (0 HP, Unconscious, Stable).  Source of the choice: --nonlethal on the attack, or the attacker's declared subdual intent; --lethal overrides.
        -> (knock_out: bool, facts)."""
        if lethal:
            return False, []
        declared = not nonlethal and self.subdual_intent(a)
        if not (nonlethal or declared):
            return False, []
        if mode != "melee":
            return False, [{"type": "NONLETHAL_NOT_AVAILABLE", "who": a["id"], "mode": mode,
                            "note": "the 2024 knock-out choice needs a MELEE attack; this ranged attack is lethal" + (" (declared subdual intent ignored)" if declared else "")}]
        return True, ([{"type": "SUBDUAL_INTENT", "who": a["id"], "note": "declared subdual intent: this melee attack knocks out instead of killing (--lethal overrides)"}] if declared else [])

    @staticmethod
    def default_unarmed(c):
        """FB-164: the universal 2024 Unarmed Strike, synthesized (never written to the record): attack = STR mod + Proficiency Bonus, damage = 1 + STR mod
        Bludgeoning (Tavern Brawler: 1d4 + STR), no weapon mastery.  An explicit Unarmed Strike on the record (a monk's Martial Arts) always wins."""
        st = int(((c.get("abilities") or {}).get("str") or {}).get("mod", 0))
        pb = int(c.get("pb") or 2)
        dice_ = f"1d4{st:+d}" if "tavern_brawler" in (c.get("features") or []) else str(max(0, 1 + st))
        return {"name": "Unarmed Strike", "kind": "attack", "attack_kind": "melee", "bonus": st + pb, "reach": 5, "range": None,
                "damage": [{"avg": None, "dice": dice_, "type": "bludgeoning", "cond": None, "alt": False}], "on_hit_conditions": [], "supported": True,
                "section": "Actions", "text": "Unarmed Strike (2024 PHB, universal): STR + PB to hit, 1 + STR Bludgeoning", "bonus_note": None,
                "unarmed": True, "synthesized": True, "ability": "str"}

    def attack_mode(self, atk, dist_ft, mode=None):
        k = atk.get("attack_kind", "melee")
        if k == "melee_or_ranged":
            if mode:
                return mode
            reach = atk.get("reach") or 5
            return "melee" if dist_ft is None or dist_ft <= reach else "ranged"
        return k

    def attack_adv_sources(self, a, t, atk, mode, dist_ft, extra_adv=False, extra_dis=False, reasons_in=None):
        """Return (adv_list, dis_list) of reason strings."""
        adv, dis = [], []
        ca, ct = self.conds(a), self.conds(t)
        if extra_adv: adv.append("caller-supplied advantage")
        if extra_dis: dis.append("caller-supplied disadvantage")
        if "blinded" in ca: dis.append("attacker Blinded")
        if "poisoned" in ca: dis.append("attacker Poisoned")
        if "frightened" in ca: dis.append("attacker Frightened")
        if "restrained" in ca: dis.append("attacker Restrained")
        if "prone" in ca: dis.append("attacker Prone")
        if "invisible" in ca: adv.append("attacker Invisible")
        if "blinded" in ct: adv.append("target Blinded")
        if "restrained" in ct: adv.append("target Restrained")
        if "paralyzed" in ct: adv.append("target Paralyzed")
        if "stunned" in ct: adv.append("target Stunned")
        if "unconscious" in ct: adv.append("target Unconscious")
        if "petrified" in ct: adv.append("target Petrified")
        if "invisible" in ct and not t.get("faerie_fire"): dis.append("target Invisible")
        if t.get("dodging") and not self.is_incapacitated(t): dis.append("target Dodging")
        if "prone" in ct:
            if dist_ft is not None and dist_ft <= 5 and mode == "melee": adv.append("target Prone, attacker within 5 ft")
            else: dis.append("target Prone, attacker beyond 5 ft or ranged")
        # ranged attack with a hostile (non-incapacitated) creature within 5 ft of the attacker
        spell_rule_off = atk.get("section") == "Spell" and (a.get("table_rulings") or {}).get("ranged_spell_in_melee_disadvantage") is False
        if mode == "ranged" and a["pos"] and not spell_rule_off:
            for o in self.enemies_of(a):
                if o["pos"] and o["id"] != t["id"] or o["id"] == t["id"]:
                    d = self.dist(a, o)
                    if d is not None and d <= 5 and not self.is_incapacitated(o) and o["hp"] > 0:
                        dis.append(f"ranged attack with hostile {o['id']} within 5 ft"); break
        if mode == "ranged" and atk.get("range") and dist_ft is not None and dist_ft > atk["range"][0]:
            dis.append(f"long range ({dist_ft} ft > {atk['range'][0]})")
        # traits
        if "Pack Tactics" in a["traits"]:
            for al in self.allies_of(a):
                if t["pos"] and al["pos"] and grid.dist_ft(al["pos"], t["pos"], self.mode()) <= 5 and not self.is_incapacitated(al) and al["hp"] > 0:
                    adv.append(f"Pack Tactics (ally {al['id']} within 5 ft of target)"); break
        if "Sunlight Sensitivity" in a["traits"] and self.enc.get("lighting") == "sunlight":
            dis.append("Sunlight Sensitivity (in sunlight)")
        for al in self.allies_of(a, include_self=True):
            if "Aura of Authority" in al["traits"] and not self.is_incapacitated(al) and al["hp"] > 0 and al["pos"] and a["pos"] \
                    and grid.dist_ft(al["pos"], a["pos"], self.mode()) <= 10:
                adv.append(f"Aura of Authority ({al['id']})"); break
        fa, fd = F.adv_sources(self, a, t, atk, mode)
        adv += fa; dis += fd
        # attack-specific advantage text
        note = (atk.get("bonus_note") or "")
        if "Advantage if the target is Grappled" in note and ct & {"grappled"} and t["conditions"].get("grappled", {}).get("source") == a["id"]:
            adv.append("target Grappled by attacker (stat block)")
        return adv, dis

    def resolve_attack(self, *args, **kw):
        """FB-24: a dry run (apply=False) must not consume anything (attacks_left, action, reckless, ...): the attacker is restored afterwards. Dice are unchanged."""
        apply_ = kw.get("apply", args[13] if len(args) > 13 else True)
        if apply_:
            return self._resolve_attack(*args, **kw)
        att = args[0] if args else kw["attacker"]
        att = self.c(att) if isinstance(att, str) else att
        snap = copy.deepcopy(att)              # the ATTACKER's economy only (defender reactions such as Parry still resolve and are kept, as before)
        try:
            return self._resolve_attack(*args, **kw)
        finally:
            att.clear(); att.update(snap)

    def _resolve_attack(self, attacker, target, attack=None, mode=None, adv=False, dis=False, cover=None, d20=None, dmg_rolls=None,
                       extra_damage=None, attack_bonus_extra=None, ac_bonus=0, ignore_range=False, apply=True, opportunity=False,
                       force_crit=False, reason="", reckless=False, bonus_action=False, hew=False, push=False, martial=False, free=False, stun=False, harm=False, nonlethal=False, harm_dmg=None, d20_reroll=None,
                       lethal=False):
        """Full attack resolution. d20 = list of physical d20 faces (1 or 2); dmg_rolls = list of physical damage dice faces."""
        a, t = self.c(attacker) if isinstance(attacker, str) else attacker, self.c(target) if isinstance(target, str) else target
        facts = []
        engine_pc = a.get("kind") == "pc" and self.pc_engine(a)
        if engine_pc and (d20 or dmg_rolls or harm_dmg or d20_reroll):          # FB-27 NO-DICE MODE: supplied dice are ignored, the engine rolls everything
            facts.append({"type": "DICE_MODE_NOTE", "who": a["id"], "mode": "engine", "note": "no-dice mode: the supplied dice were ignored; the engine rolled this attack and its damage"})
        if engine_pc:
            d20, dmg_rolls, harm_dmg, d20_reroll = None, None, None, None
        if opportunity and t["fled"] and not t["dead"] and a["id"] in ((t.get("fled_oa") or {}).get("eligible") or []):
            facts.append({"type": "OPPORTUNITY_ATTACK_ON_FLEER", "attacker": a["id"], "target": t["id"],
                          "note": "FB-164: it fled this turn without Disengaging; the opportunity attack lands as it breaks away"})
            t["fled_oa"]["eligible"] = [x for x in t["fled_oa"]["eligible"] if x != a["id"]]
        elif t["dead"] or (t["fled"] and t["side"] != a["side"]):          # v2.1 (bug 4): never resolve an attack on something that is already dead or gone
            why = "dead" if t["dead"] else "fled"
            return {"ok": False, "facts": [{"type": "TARGET_DEAD", "attacker": a["id"], "target": t["id"], "reason": why}], "summary": f"{t['name']} is already {why}: no attack was made"}
        if a["dead"] or (a["hp"] <= 0 and a["kind"] == "pc"):
            return {"ok": False, "facts": [{"type": "cannot_attack", "who": a["id"], "reason": "dead or down"}], "summary": f"{a['name']} cannot attack (down)"}
        if a.get("surrendered") or a.get("fled") or "captive" in (a.get("conditions") or {}):          # FB-143: surrendered, fled and captive creatures never act or react
            return {"ok": False, "facts": [{"type": "cannot_attack", "who": a["id"], "reason": "surrendered, fled or captive"}], "summary": f"{a['name']} has surrendered, fled or is a captive: no attack"}
        if self.is_incapacitated(a) and not force_crit:
            return {"ok": False, "facts": [{"type": "cannot_attack", "who": a["id"], "reason": "Incapacitated"}],
                    "summary": f"{a['name']} is Incapacitated and cannot attack"}
        reckless = reckless or bool(a.get("reckless_pending"))
        if hew and attack is None and a.get("hew"):
            attack = a["hew"]
        atk = self.pick_attack(a, attack) if not isinstance(attack, dict) else attack
        if bonus_action and not hew:
            atk = F.strip_positive_mod(atk)
        self._cur_opportunity = opportunity
        blk = F.check_attack_allowed(self, a, t, atk, opportunity=opportunity, bonus_action=bonus_action, hew=hew, reckless=reckless, martial=martial, free=free)
        if blk:
            return blk
        dist = self.dist(a, t)
        m = self.attack_mode(atk, dist, mode)
        nonlethal, nl_facts = self.knockout_intent(a, m, nonlethal, lethal)      # FB-164: 2024 knock-out (explicit --nonlethal, or the attacker's declared subdual intent)
        facts += nl_facts
        reach = atk.get("reach") or 5
        if m == "melee":
            reach += a.get("reach_bonus", 0)
        if dist is not None and not ignore_range:
            if m == "melee" and dist > reach:
                return {"ok": False, "facts": [{"type": "OUT_OF_RANGE", "attacker": a["id"], "target": t["id"], "distance_ft": dist, "reach_ft": reach}],
                        "summary": f"{t['name']} is {dist} ft away; {atk['name']} reach is {reach} ft"}
            if m == "ranged":
                rng = atk.get("range") or [reach, reach]
                if dist > rng[1]:
                    return {"ok": False, "facts": [{"type": "OUT_OF_RANGE", "attacker": a["id"], "target": t["id"], "distance_ft": dist, "range_ft": rng}],
                            "summary": f"{t['name']} is {dist} ft away; beyond max range {rng[1]} ft"}
        # Redirect Attack (Goblin Boss) before the roll
        redirected_from = None
        if "Redirect Attack" in [r for r in t.get("reactions", [])] and not t["reaction_used"] and not self.is_incapacitated(t) and self.profile_lookup:
            prof = self.profile_lookup(t) or {}
            chance = prof.get("reactions", {}).get("Redirect Attack", 0)
            ally = None
            for al in self.allies_of(t):
                if al["pos"] and t["pos"] and grid.dist_ft(al["pos"], t["pos"], self.mode()) <= 5 and al["size"] in ("Small", "Medium") and al["hp"] > 0 and not self.is_incapacitated(al):
                    ally = al; break
            if ally and chance > 0:
                pick, x, tot = self.r.draw({"redirect": chance, "decline": 1 - chance}, who=t["id"], context="reaction: Redirect Attack")
                if pick == "redirect":
                    t["pos"], ally["pos"] = ally["pos"], t["pos"]
                    t["reaction_used"] = True
                    facts.append({"type": "reaction", "who": t["id"], "reaction": "Redirect Attack", "swapped_with": ally["id"]})
                    redirected_from, t = t, ally
                    dist = self.dist(a, t)
        # cover
        cov = cover
        if cov is None and a["pos"] and t["pos"]:
            occ = [p for p, i in self.occupied().items() if i not in (a["id"], t["id"])]
            if BFT.feats(self.enc):                                              # FB-33 hook 5: cover / line of sight from the feature layer (height-aware, creatures included)
                sg = BFT.sight(self.enc, a["pos"], t["pos"], self, ignore=(a["id"], t["id"]), a_elev=a.get("board_elev"), b_elev=t.get("board_elev"))
                cov = sg["cover"]
                if sg["sources"]:
                    facts.append({"type": "board_cover", "attacker": a["id"], "target": t["id"], "cover": cov, "by": [s.get("type") for s in sg["sources"]][:4]})
            else:
                cov = grid.cover_between(a["pos"], t["pos"], self.enc.get("terrain"), occ)
        if cov == "total":
            return {"ok": False, "facts": [{"type": "TOTAL_COVER", "attacker": a["id"], "target": t["id"]}], "summary": f"{t['name']} has total cover"}
        cover_bonus = {"half": 2, "three_quarters": 5}.get(cov, 0)
        _snap = (copy.deepcopy(a.get("econ")), {k: a.get(k) for k in ("action_used", "bonus_used", "reaction_used", "reckless", "hew", "reckless_pending")})
        facts += F.commit_attack(self, a, atk, opportunity=opportunity, bonus_action=bonus_action, hew=hew, reckless=reckless, martial=martial, free=free)
        advs, diss = self.attack_adv_sources(a, t, atk, m, dist, adv, dis)
        net = "adv" if advs and not diss else "dis" if diss and not advs else None
        if d20 and len(d20) != (2 if net else 1):
            a["econ"] = _snap[0]
            for k_, v_ in _snap[1].items():
                if v_ is None: a.pop(k_, None)
                else: a[k_] = v_
            raise RulesError(f"this attack has {'Advantage' if net == 'adv' else 'Disadvantage'}: supply two d20 faces (--d20 a,b)" if net else "supply exactly one d20 face")
        # FB-20 HOUSE RULE pc_d20_nat1_reroll (OFF by default; per character; table_settings house_rules): a natural 1 on a PC's attack d20 may be rerolled ONCE.
        # The player rolls the new die (--d20-reroll N); the engine never rolls PC dice. Offer path changes nothing (economy restored) and asks for the reroll.
        hr_note = None
        if d20 and a.get("kind") == "pc" and F.house_rule_on(a, "pc_d20_nat1_reroll"):
            kept_ = min(d20) if net == "dis" else max(d20)
            if kept_ == 1:
                if d20_reroll is None:
                    a["econ"] = _snap[0]
                    for k_, v_ in _snap[1].items():
                        if v_ is None: a.pop(k_, None)
                        else: a[k_] = v_
                    return {"ok": False, "needs_reroll": True, "facts": [{"type": "HOUSE_RULE_REROLL_OFFER", "rule": "pc_d20_nat1_reroll", "who": a["id"], "natural": 1,
                            "note": "table house rule is ON for this character: roll the d20 again and re-run with --d20-reroll N (one reroll, must use the new roll)"}],
                            "summary": f"{a['name']} rolled a natural 1: house rule allows one reroll (supply --d20-reroll N); nothing was spent"}
                if not 1 <= int(d20_reroll) <= 20:
                    raise RulesError(f"--d20-reroll {d20_reroll}: a d20 shows 1..20")
                new_ = list(d20); new_[new_.index(1)] = int(d20_reroll)
                hr_note = {"type": "HOUSE_RULE_REROLL", "rule": "pc_d20_nat1_reroll", "who": a["id"], "original_faces": list(d20), "new_faces": new_, "source": "player",
                           "note": "table house rule (the DM, DM of record); NOT a Tavern Brawler feature"}
                if self.r.log_enabled:
                    self.r.log.append({"kind": "house_rule", "who": a["id"], "context": f"pc_d20_nat1_reroll attack {d20}->{new_}", "source": "player", "rng": "physical"})
                d20 = new_
        ac = t["ac"] + cover_bonus + ac_bonus + t.get("shield_bonus", 0)
        bonus = atk["bonus"] - 2 * self.exhaustion(a)
        bl = (a.get("effects") or {}).get("bless")
        if bl:
            br = self.r.roll("1d4", who=a["id"], context="Bless (attack roll)")
            bonus += br["total"]; extras_bless = br["total"]
        else:
            extras_bless = None
        extras = []
        for ex in (attack_bonus_extra or []):
            er = self.r.roll(ex, who=a["id"], context=f"attack bonus die ({ex})")
            bonus += er["total"]; extras.append({"expr": ex, "total": er["total"]})
        expr = f"d20{bonus:+d}" if bonus else "d20"
        if d20:
            res = self.r.player_roll(expr, d20, who=a["id"], context=f"attack {atk['name']} vs {t['id']}", adv=net)
        else:
            res = self.r.roll(expr, who=a["id"], context=f"attack {atk['name']} vs {t['id']}", adv=net)
            if engine_pc and F.house_rule_on(a, "pc_d20_nat1_reroll") and res.get("natural") == 1:          # FB-27: the house-rule reroll, rolled by the engine in no-dice mode
                faces = list(res.get("d20_all") or [1])
                i1 = faces.index(1)
                nr = self.r.roll("d20", who=a["id"], context=f"attack reroll (house rule pc_d20_nat1_reroll) {atk['name']}")
                old = list(faces); faces[i1] = nr["natural"]
                kept_ = min(faces) if net == "dis" else max(faces)
                res = dict(res, natural=kept_, total=kept_ + bonus, d20_all=faces)
                hr_note = {"type": "HOUSE_RULE_REROLL", "rule": "pc_d20_nat1_reroll", "who": a["id"], "original_faces": old, "new_faces": faces, "source": "engine",
                           "note": "table house rule (the DM, DM of record); no-dice mode: the engine rolled the reroll"}
        nat = res["natural"]
        total = res["total"]
        if hr_note:
            facts.append(hr_note)
        crit_auto = False
        if hit_shield_check(self, a, t, nat, total, ac, facts):
            ac += 5
        if ({"paralyzed", "unconscious"} & self.conds(t)) and (dist is None or dist <= 5):
            crit_auto = True
        hit = nat == 20 or (nat != 1 and total >= ac) or (nat is not None and nat >= a.get("crit_min", 20))
        crit = (nat >= a.get("crit_min", 20) or crit_auto or force_crit) and hit
        # Parry
        parried = False
        if hit and not crit and m == "melee" and "Parry" in t.get("reactions", []) and not t["reaction_used"] and not self.is_incapacitated(t) \
                and nat != 20 and total < ac + 2:
            hit, parried, t["reaction_used"] = False, True, True
            facts.append({"type": "reaction", "who": t["id"], "reaction": "Parry", "ac_bonus": 2})
        if crit and t.get("mood") and t["side"] != "party":
            t.setdefault("pending_mood", []).append("big_crit")
        atk_fact = {"type": "attack", "attacker": a["id"], "target": t["id"], "attack": atk["name"], "mode": m, "dist_ft": dist,
                    "d20_all": res.get("d20_all"), "natural": nat, "bonus": bonus, "total": total, "target_ac": ac,
                    "cover": cov, "advantage": net, "adv_reasons": advs, "dis_reasons": diss, "hit": hit, "crit": crit,
                    "roll_source": res["source"], "extras": extras, "parried": parried}
        if redirected_from:
            atk_fact["redirected_from"] = redirected_from["id"]
        facts.append(atk_fact)
        a["action_used"] = True if not opportunity else a["action_used"]
        out = {"ok": True, "facts": facts, "hit": hit, "crit": crit, "natural": nat, "total": total, "target": t["id"]}
        if not hit:
            summary = f"{a['name']} attacks {t['name']} with {atk['name']}: {total} (nat {nat})" + (f" vs AC {ac}" if t["side"] == "party" else "") + ": MISS" + (" (natural 1)" if nat == 1 else "") + (" (Parried)" if parried else "")
            out["summary"] = summary
            facts += F.after_attack(self, a, t, atk, {"hit": False, "crit": False, "dealt": 0, "mode": m, "push": push, "opportunity": opportunity, "nonlethal": nonlethal,
                                                     "bonus_action": bonus_action, "hew": hew, "had_vex_adv": any("Vex" in x for x in advs) and net == "adv"})
            return out
        # damage
        parts = self._damage_parts(a, t, atk, res)
        parts += F.damage_parts(self, a, t, atk, is_attack_action_hit=True, opportunity=opportunity, bonus_action=bonus_action, hew=hew)
        F.tavern_brawler_dice(a, atk, parts)
        for ex in (extra_damage or []):
            mm = re.match(r"^\s*([0-9d+\-\s!kKhHlLrRmM]+?)\s+([A-Za-z]+)\s*$", ex)
            if not mm:
                raise RulesError(f"--extra-damage {ex!r}: want '<dice> <type>' e.g. '2d6 radiant'")
            parts.append({"dice": mm.group(1).replace(" ", ""), "type": mm.group(2).lower(), "label": "extra"})
        dmg_vals = list(dmg_rolls) if dmg_rolls else None
        rolled = []
        total_by_type = {}
        neg = []
        for p in parts:
            if p.get("skip"):
                continue
            ctx = f"damage {atk['name']} -> {t['id']}" + (" (CRIT)" if crit else "")
            if dmg_vals is not None:
                terms, _ = __import__("dice").parse(p["dice"])
                n = sum((tt["n"] * (2 if crit else 1)) for tt in terms if tt["kind"] == "dice")
                chunk, dmg_vals = dmg_vals[:n], dmg_vals[n:]
                if "ro1" in p["dice"] and chunk and chunk[0] == 1:
                    facts.append({"type": "TAVERN_BRAWLER_REROLL_NOTE", "who": a["id"], "note": "the Unarmed Strike die shows 1: Tavern Brawler lets the player reroll it once and use the new roll (re-run with the new face if not already done)"})
                r2 = self.r.player_roll(p["dice"], chunk, who=a["id"], context=ctx, crit=crit)
            else:
                r2 = self.r.roll(p["dice"], who=a["id"], context=ctx, crit=crit)
            tot = max(0, r2["total"])
            if p.get("negative"):
                neg.append((p["type"], tot)); rolled.append({"dice": "-" + p["dice"], "type": p["type"], "total": -tot, "label": p.get("label")}); continue
            rolled.append({"dice": p["dice"], "type": p["type"], "total": tot, "label": p.get("label")})
            total_by_type[p["type"]] = total_by_type.get(p["type"], 0) + tot
        for typ_, n_ in neg:                      # Reduce: -1d4 weapon damage, but never below 1 (SRD Enlarge/Reduce)
            total_by_type[typ_] = max(1 if total_by_type.get(typ_, 0) > 0 else 0, total_by_type.get(typ_, 0) - n_)
        facts.append({"type": "damage_rolled", "attacker": a["id"], "target": t["id"], "parts": rolled, "crit": crit})
        # riders
        for rid in atk.get("on_hit_conditions", []):
            if SIZES.index(t["size"]) <= SIZES.index(rid["if_size_le"]):
                if rid["condition"] == "prone":
                    facts += self.add_condition(t, "prone", source=a["id"], rounds=None, ends="manual")
                elif rid["condition"] == "grappled":
                    facts += self.add_condition(t, "grappled", source=a["id"], rounds=None, ends="manual", escape_dc=rid.get("escape_dc") or 10)
                    facts.append({"type": "grapple_escape", "target": t["id"], "dc": rid.get("escape_dc"), "note": "escape by Athletics/Acrobatics check vs DC (use `check`); mimic grapples give Disadvantage"})
                else:
                    facts.append(ruling("on-hit condition", f"{rid['condition']} not automated", blocking=False))
        txt = (atk.get("hit_text") or "")
        unknown = []
        for kw in ("saving throw", "Saving Throw"):
            if kw in txt:
                unknown.append("hit text mentions a saving throw")
        if unknown:
            facts.append(ruling("hit rider", f"{atk['name']}: {unknown[0]} -- resolve with `save-effect`", blocking=False))
        if apply:
            self._deflect_ctx = {"mode": m, "dist": dist}
            total_by_type, dfacts = F.deflect_attacks(self, t, total_by_type, a)
            facts += dfacts
            dres = self.apply_damage(t, total_by_type, crit=crit, source=a["id"], melee_within_5=(dist is None or dist <= 5), **({"nonlethal": True} if nonlethal else {}))
            facts += dres["facts"]
            out["damage_applied"] = dres["applied"]
        facts += F.after_attack(self, a, t, atk, {"hit": True, "crit": crit, "dealt": out.get("damage_applied", sum(total_by_type.values())), "mode": m, "push": push,
                                                 "opportunity": opportunity, "bonus_action": bonus_action, "hew": hew, "stun": stun, "harm": harm, "harm_dmg": harm_dmg, "nonlethal": nonlethal,
                                                 "attack_action": not (martial or free or opportunity or bonus_action or hew),
                                                 "had_vex_adv": any("Vex" in x for x in advs) and net == "adv"})
        out["facts"] = facts
        out["damage_by_type"] = total_by_type
        out["summary"] = (f"{a['name']} attacks {t['name']} with {atk['name']}: {total} (nat {nat})" + (f" vs AC {ac}" if t["side"] == "party" else "") + ": " +
                          ("CRIT! " if crit else "HIT. ") + ", ".join(f"{r['total']} {r['type']}" for r in rolled) +
                          (f" -> {t['name']} {self._hp_str(t)}" if apply else ""))
        return out

    def _damage_parts(self, a, t, atk, atk_roll):
        """Resolve conditional damage parts into rollable [{dice,type}] with clear handling of alt/cond clauses."""
        parts = []
        had_adv = atk_roll.get("adv") == "adv"
        for i, p in enumerate(atk["damage"]):
            dice_expr = p.get("dice") or str(p.get("avg"))
            cond = p.get("cond")
            if cond:
                lc = cond.lower()
                if "advantage" in lc:
                    ok = had_adv
                elif "grappled" in lc:
                    ok = t["conditions"].get("grappled", {}).get("source") == a["id"]
                elif "bloodied" in lc:
                    ok = self.bloodied(a)
                else:
                    ok = None
                if ok is None:
                    return parts + [{"dice": "0", "type": p["type"], "skip": True}] if False else self._unknown_cond(parts, p, cond)
                if p.get("alt"):
                    if ok:
                        # replace the most recent non-alt part with this one
                        for j in range(len(parts) - 1, -1, -1):
                            if parts[j].get("base_idx") is not None and not parts[j].get("alt_replaced"):
                                parts[j] = {"dice": dice_expr, "type": p["type"], "alt_replaced": True, "base_idx": parts[j]["base_idx"], "label": "alt"}
                                break
                    continue
                if not ok:
                    continue
            elif p.get("alt"):
                continue
            parts.append({"dice": dice_expr, "type": p["type"], "base_idx": i})
        return parts

    def _unknown_cond(self, parts, p, cond):
        # Unknown damage condition: do NOT guess. Skip the part; the caller sees a ruling fact via self._pending_rulings.
        self._pending = getattr(self, "_pending", [])
        self._pending.append(ruling("conditional damage", f"damage clause '{cond}' not automated; part skipped", blocking=False))
        return parts

    def _hp_str(self, c):
        """Narrator-safe: exact HP only for party members; enemies get a status word (hp numbers live in the facts, DM-only)."""
        if c["dead"]:
            return "is DEAD"
        if c["side"] != "party":
            if c["hp"] == 0: return "is down"
            if self.bloodied(c): return "is bloodied"
            return "is wounded" if c["hp"] < c["max_hp"] else "is unhurt"
        if c["hp"] == 0:
            return "is at 0 HP (down)"
        return f"HP {c['hp']}/{c['max_hp']}" + (" (bloodied)" if self.bloodied(c) else "")

    # ------------------------------------------------------------ damage / healing
    def apply_damage(self, t, by_type, crit=False, source=None, melee_within_5=True, nonlethal=False):
        """by_type: {type: amount}. Resistance (halve, down) then Vulnerability (double). Temp HP first. Returns facts."""
        facts, total, detail = [], 0, []
        for typ, amt in by_type.items():
            amt = int(amt)
            note = None
            if typ in t["damage_immunities"] or any(typ in i for i in t["damage_immunities"]):
                amt, note = 0, "immune"
            else:
                if any(typ in r for r in t["damage_resistances"]) or (t.get("rage") and typ in ("bludgeoning", "piercing", "slashing")):
                    amt, note = amt // 2, "resistant"
                if any(typ in v for v in t["damage_vulnerabilities"]):
                    amt, note = amt * 2, (note + "+vulnerable" if note else "vulnerable")
            total += amt
            detail.append({"type": typ, "amount": amt, "note": note})
        if t["dead"]:
            return {"facts": [{"type": "already_dead", "target": t["id"]}], "applied": 0}
        before_hp, before_temp = t["hp"], t["temp_hp"]
        remaining = total
        if t["temp_hp"]:
            absorbed = min(t["temp_hp"], remaining)
            t["temp_hp"] -= absorbed; remaining -= absorbed
        if t["hp"] == 0 and t["death_saves_enabled"] and remaining > 0:
            # damage while at 0 HP = death-save failure(s); crit (or melee hit within 5 ft of unconscious) = 2
            fails = 2 if crit else 1
            t["death_saves"]["fail"] += fails
            t["stable"] = False
            facts.append({"type": "death_save_failure", "target": t["id"], "added": fails, "total_failures": t["death_saves"]["fail"]})
            if remaining >= t["max_hp"] or t["death_saves"]["fail"] >= 3:
                t["dead"] = True
                facts.append({"type": "DEAD", "target": t["id"], "cause": "massive damage" if remaining >= t["max_hp"] else "3 death save failures"})
        elif nonlethal:
            # FB-164 (2024 PHB, Knocking Out a Creature; replaces BUG-10's 1-HP floor): a blow that drops the target leaves it at 0 HP, Unconscious and Stable.
            # Never dead, no death saves.  A creature already knocked out stays knocked out.
            t["hp"] = max(0, t["hp"] - remaining)
            if t["hp"] == 0 and before_hp > 0:
                t["knocked_out"] = True
                t["stable"] = True
                t["death_saves"] = {"success": 0, "fail": 0}
                facts += self.add_condition(t, "unconscious", source="knocked out (nonlethal)", ends="manual")
                facts.append({"type": "KNOCKED_OUT", "target": t["id"], "hp": 0, "stable": True,
                              "note": "knocked out (2024 PHB): 0 HP, Unconscious, Stable, not dying; regains 1 HP after 1d4 hours, or wakes when healed"})
        else:
            t["hp"] = max(0, t["hp"] - remaining)
            overflow = remaining - before_hp
            if before_hp == 0 and remaining > 0 and not t["death_saves_enabled"] and not t["dead"]:
                t["dead"] = True                     # FB-164: lethal damage to a knocked-out (0 HP) creature without death saves kills it
                t["knocked_out"] = False
                facts.append({"type": "DEAD", "target": t["id"], "cause": "lethal damage while knocked out at 0 HP"})
                self._release_grapples(t)
            if t["hp"] == 0 and before_hp > 0:
                if t["death_saves_enabled"]:
                    if overflow >= t["max_hp"]:
                        t["dead"] = True
                        facts.append({"type": "DEAD", "target": t["id"], "cause": "instant death (damage overflow >= max HP)"})
                    else:
                        facts += self.add_condition(t, "unconscious", source="0 HP", ends="manual")
                        t["death_saves"] = {"success": 0, "fail": 0}
                        t["stable"] = False
                        facts.append({"type": "DOWN", "target": t["id"], "note": "at 0 HP: Unconscious + Prone, begins death saves"})
                else:
                    t["dead"] = True
                    facts.append({"type": "DEAD", "target": t["id"], "cause": "reduced to 0 HP"})
                    self._release_grapples(t)
        if source and total > 0:
            t["last_hurt_by"] = source
        if total > 0 and t.get("rage"):
            t["rage"]["hurt"] = True                     # 2014 Rage: "taken damage since your last turn"
        facts.append({"type": "damage_applied", "target": t["id"], "source": source, "detail": detail, "total": total,
                      "temp_absorbed": before_temp - t["temp_hp"], "hp_before": before_hp, "hp_after": t["hp"], "temp_hp": t["temp_hp"],
                      "bloodied": self.bloodied(t), "dead": t["dead"]})
        if getattr(self, "_pending", None):
            facts += self._pending; self._pending = []
        if t.get("wild_shape_active") and t["hp"] <= 0:                                  # FB-76: 0 HP ends Wild Shape (the HP pool is the druid's, so the overflow already carried over)
            import wildshape
            facts += wildshape.on_damage(self, t)
        if t.get("concentrating") and not t["dead"] and total > 0:
            dc = max(10, total // 2)
            if t.get("auto_concentration") or t.get("strict_economy"):
                if t["hp"] <= 0:
                    facts += F.end_concentration(self, t, "dropped to 0 HP")
                else:
                    sv = self.save(t, "con", dc, context="concentration")
                    facts += sv["facts"]
                    if not sv["success"]:
                        facts += F.end_concentration(self, t, "failed the Concentration save")
            else:
                facts.append({"type": "CONCENTRATION_CHECK_DUE", "who": t["id"], "spell": t["concentrating"], "dc": dc, "note": "call `save <id> con <dc>`"})
        return {"facts": facts, "applied": total}

    def _release_grapples(self, dead):
        for o in self.enc["combatants"].values():
            g = o["conditions"].get("grappled")
            if g and g.get("source") == dead["id"]:
                del o["conditions"]["grappled"]

    def heal(self, t, amount, source=None):
        if t["dead"]:
            return {"ok": False, "facts": [{"type": "already_dead", "target": t["id"]}], "summary": f"{t['name']} is dead; healing alone cannot help"}
        if "Swarm" in t["traits"]:
            return {"ok": False, "facts": [], "summary": f"{t['name']} cannot regain HP"}
        before = t["hp"]
        t["hp"] = min(t["max_hp"], t["hp"] + int(amount))
        ko = []
        if t.get("knocked_out") and int(amount) > 0:
            t["knocked_out"] = False
            ko = self.remove_condition(t, "unconscious")
        facts = ko + [{"type": "healed", "target": t["id"], "amount": t["hp"] - before, "hp_after": t["hp"], "source": source}]
        if before == 0 and t["hp"] > 0:
            t["death_saves"] = {"success": 0, "fail": 0}; t["stable"] = False
            facts += self.remove_condition(t, "unconscious")
            facts.append({"type": "REVIVED", "target": t["id"], "note": "back on feet? Still Prone; standing costs half movement"})
        return {"ok": True, "facts": facts, "summary": f"{t['name']} regains {t['hp'] - before} HP ({self._hp_str(t)})"}

    def add_temp_hp(self, t, amount):
        t["temp_hp"] = max(t["temp_hp"], int(amount))
        return {"ok": True, "facts": [{"type": "temp_hp", "target": t["id"], "temp_hp": t["temp_hp"]}], "summary": f"{t['name']} has {t['temp_hp']} temp HP"}

    def death_save(self, t, d20=None):
        if not t["death_saves_enabled"] or t["hp"] != 0 or t["dead"]:
            return {"ok": False, "facts": [], "summary": f"{t['name']} does not need a death save"}
        mod = 0
        if d20 and self.pc_engine(t):
            d20 = None                                              # FB-27: no-dice mode, the engine rolls the death save
        if d20:
            res = self.r.player_roll("d20", d20, who=t["id"], context="death save")
        else:
            res = self.r.roll("d20", who=t["id"], context="death save")
        nat = res["natural"]
        facts = [{"type": "death_save", "who": t["id"], "natural": nat, "source": res["source"]}]
        ds = t["death_saves"]
        if nat == 20:
            t["hp"] = 1; ds["success"] = ds["fail"] = 0
            facts += self.remove_condition(t, "unconscious")
            facts.append({"type": "REVIVED", "target": t["id"], "note": "natural 20: regains 1 HP"})
            summ = f"{t['name']} rolls a natural 20 on the death save and wakes with 1 HP"
        elif nat == 1:
            ds["fail"] += 2; summ = f"{t['name']} natural 1: two death save failures ({ds['fail']}/3)"
        elif nat >= 10:
            ds["success"] += 1; summ = f"{t['name']} death save {nat}: success ({ds['success']}/3)"
        else:
            ds["fail"] += 1; summ = f"{t['name']} death save {nat}: failure ({ds['fail']}/3)"
        if ds["fail"] >= 3:
            t["dead"] = True; facts.append({"type": "DEAD", "target": t["id"], "cause": "3 death save failures"}); summ += " -- DEAD"
        elif ds["success"] >= 3:
            t["stable"] = True; ds["success"] = ds["fail"] = 0
            facts.append({"type": "STABLE", "target": t["id"]}); summ += " -- STABLE (unconscious at 0 HP)"
        return {"ok": True, "facts": facts, "summary": summ}

    def stabilize(self, t):
        if t["hp"] == 0 and not t["dead"]:
            t["stable"] = True; t["death_saves"] = {"success": 0, "fail": 0}
            return {"ok": True, "facts": [{"type": "STABLE", "target": t["id"]}], "summary": f"{t['name']} is stable"}
        return {"ok": False, "facts": [], "summary": f"{t['name']} is not dying"}

    # ------------------------------------------------------------ saves & checks
    @staticmethod
    def _faces(x):
        return None if x is None else ([x] if isinstance(x, int) else list(x))

    def save(self, t, ability, dc, adv=False, dis=False, d20=None, reason="", auto_half_info=None, context=""):
        ability = ability.lower()[:3]
        d20 = self._faces(d20)
        if d20 and self.pc_engine(t):
            d20 = None                                              # FB-27: no-dice mode
        ct = self.conds(t)
        if ability in ("str", "dex") and ct & AUTOFAIL_STR_DEX:
            return {"ok": True, "success": False, "natural": None, "total": None, "facts": [
                {"type": "save", "who": t["id"], "ability": ability, "dc": dc, "auto_fail": sorted(ct & AUTOFAIL_STR_DEX), "success": False}],
                "summary": f"{t['name']} automatically fails the {ability.upper()} save ({', '.join(sorted(ct & AUTOFAIL_STR_DEX))})"}
        advs, diss = [], []
        if adv: advs.append("caller-supplied")
        if dis: diss.append("caller-supplied")
        if ability == "dex" and "restrained" in ct: diss.append("Restrained")
        fa_, fd_ = F.save_adv(self, t, ability)
        advs += fa_; diss += fd_
        for al in self.allies_of(t, include_self=True):
            if "Aura of Authority" in al["traits"] and not self.is_incapacitated(al) and al["hp"] > 0 and al["pos"] and t["pos"] \
                    and grid.dist_ft(al["pos"], t["pos"], self.mode()) <= 10:
                advs.append("Aura of Authority"); break
        net = "adv" if advs and not diss else "dis" if diss and not advs else None
        mod = t["abilities"][ability]["save"] - 2 * self.exhaustion(t)
        if (t.get("effects") or {}).get("bless"):
            mod += self.r.roll("1d4", who=t["id"], context="Bless (saving throw)")["total"]
        expr = f"d20{mod:+d}" if mod else "d20"
        res = self.r.player_roll(expr, d20, who=t["id"], context=f"{ability.upper()} save DC {dc} {context}", adv=net) if d20 else \
            self.r.roll(expr, who=t["id"], context=f"{ability.upper()} save DC {dc} {context}", adv=net)
        nat = res["natural"]
        success = (res["total"] >= dc) if nat not in (1, 20) or True else None
        # 2024: nat 1/20 have no special effect on saves
        fact = {"type": "save", "who": t["id"], "ability": ability, "dc": dc, "natural": nat, "mod": mod, "total": res["total"],
                "advantage": net, "success": success, "source": res["source"]}
        return {"ok": True, "success": success, "natural": nat, "total": res["total"], "facts": [fact],
                "summary": f"{t['name']} {ability.upper()} save: {res['total']} (nat {nat}) vs DC {dc}: {'SUCCESS' if success else 'FAIL'}"}

    def check(self, t, ability, dc=None, skill_bonus=0, adv=False, dis=False, d20=None, reason="", skill=None, extra_adv=(), extra_dis=(), intimidation=False, use_sheet_skill=False):
        ability = ability.lower()[:3]
        d20 = self._faces(d20)
        player_die = False                                          # FB-151 hook, OFF: FB-27 (the DM's locked ruling) = no-dice mode ignores supplied faces. the DM to decide.
        if d20 and self.pc_engine(t):
            d20 = None                                              # FB-27: no-dice mode (also lets Guidance be rolled by the engine below)
        fa, fd, bdice = F.check_adv(self, t, ability, skill=skill, intimidation=intimidation)
        advl = (["caller"] if adv else []) + fa + list(extra_adv)
        disl = (["caller"] if dis else []) + fd + list(extra_dis)
        mod = t["abilities"][ability]["mod"] + skill_bonus - 2 * self.exhaustion(t)
        sheet_mod = None
        if use_sheet_skill and skill:                       # BUG-10: the PC sheet's skill modifier (proficiency included) REPLACES the bare ability mod: the player gives a raw d20
            sheet_mod = self.sheet_skill(t, skill)
            import creatures
            mod += sheet_mod - t["abilities"][creatures.SKILL_ABILITY[skill.lower().replace(" ", "_")]]["mod"]    # skill bonus (proficiency etc.) on top of the ability asked for
        guid = None
        if bdice and not d20:
            gr = self.r.roll(bdice[0][0], who=t["id"], context="Guidance"); mod += gr["total"]; guid = gr["total"]
            t["effects"]["guidance"]["used"] = True; F.remove_effect(self, t, "guidance")
        net = "adv" if advl and not disl else "dis" if disl and not advl else None
        expr = f"d20{mod:+d}" if mod else "d20"
        res = self.r.player_roll(expr, d20, who=t["id"], context=f"{ability.upper()} check {reason}", adv=net, force_player=player_die) if d20 else \
            self.r.roll(expr, who=t["id"], context=f"{ability.upper()} check {reason}", adv=net)
        ok = None if dc is None else res["total"] >= dc
        return {"ok": True, "success": ok, "total": res["total"], "natural": res["natural"],
                "facts": [{"type": "check", "who": t["id"], "ability": ability, "natural": res["natural"], "total": res["total"], "dc": dc, "success": ok,
                           "advantage": net, "adv_reasons": advl, "dis_reasons": disl, "guidance": guid, "source": res["source"],
                           **({"player_die_in_no_dice_mode": True} if player_die else {}),
                           **({"skill": skill, "skill_mod": sheet_mod, "modifier_total": mod} if sheet_mod is not None else {})}],
                "summary": f"{t['name']} {ability.upper()} check: {res['total']} (nat {res['natural']})" + ("" if dc is None else f" vs DC {dc}: {'SUCCESS' if ok else 'FAIL'}")}

    def sheet_skill(self, t, skill):
        """Total modifier for a skill from the PC sheet: engine/pcs/*.json `skills` (authoritative) -> the combatant's own table -> the bare ability mod."""
        skill = skill.lower().replace(" ", "_")
        tab = pcs_skill_table(t.get("name"))
        if tab and skill in tab:
            return int(tab[skill])
        if (t.get("skills") or {}).get(skill) is not None:
            return int(t["skills"][skill])
        import creatures
        return t["abilities"][creatures.SKILL_ABILITY[skill]]["mod"]

    def save_effect(self, targets, ability, dc, damage=None, half_on_success=True, damage_type=None, conditions_on_fail=None,
                    source="effect", crit=False, player_saves=None, player_damage=None):
        """Area/save effect (spell, breath weapon, trap). damage = dice string; ONE damage roll shared by all targets (2024 rule)."""
        facts, lines = [], []
        dmg_total = 0
        if damage:
            if player_damage:
                dr = self.r.player_roll(damage, self._faces(player_damage), who=source, context=f"{source} damage")
            else:
                dr = self.r.roll(damage, who=source, context=f"{source} damage")
            dmg_total = dr["total"]
            facts.append({"type": "damage_rolled", "source": source, "dice": damage, "total": dmg_total, "damage_type": damage_type})
        for tid in targets:
            t = self.c(tid)
            pr = (player_saves or {}).get(t["id"])
            sv = self.save(t, ability, dc, d20=pr, context=f"vs {source}")
            facts += sv["facts"]
            lines.append(sv["summary"])
            if damage:
                amt = dmg_total if not sv["success"] else (dmg_total // 2 if half_on_success else 0)
                if amt:
                    dres = self.apply_damage(t, {damage_type or "force": amt}, source=source)
                    facts += dres["facts"]
                    lines.append(f"  -> {amt} {damage_type or ''} damage; {t['name']} {self._hp_str(t)}")
            if not sv["success"]:
                for cn in conditions_on_fail or []:
                    facts += self.add_condition(t, cn, source=source, rounds=None, ends="manual")
        return {"ok": True, "facts": facts, "summary": "\n".join(lines)}

    # ------------------------------------------------------------ movement
    def move_budget(self, c, kind="walk"):
        spd = self.speed_of(c, kind)
        mult = 2 if c.get("dashed") else 1
        stand_cost = spd // 2 if "prone" in c["conditions"] and c["hp"] > 0 else 0
        return spd * mult + c.get("extra_move_ft", 0) - c["moved_ft"] - stand_cost

    def reachable(self, c, budget=None, flying=False):
        n = self.size_n(c)
        elev = c.get("elevation", 0)
        occ = self.occupied(exclude=c["id"], elevation=elev if elev > 0 or flying else 0)
        cb = self.enc["combatants"]
        hostile = {p for p, i in occ.items() if cb[i]["side"] != c["side"]}
        allies = {p for p, i in occ.items() if cb[i]["side"] == c["side"]}
        terr = self.enc.get("terrain")
        if flying and terr:
            terr = {k: v for k, v in terr.items() if v.get("type") != "difficult"}
        bud = budget if budget is not None else self.move_budget(c, "fly" if flying else "walk")
        if F.grapple_drag_cost(self, c):
            bud //= 2
        blocked = hostile if n == 1 else hostile | grid.blocked_origins(n, hostile, terr)
        if BFT.feats(self.enc):                                                  # FB-33 hook 2: statues, masts, cannons, hearths block movement
            bf_blocked = BFT.blocked_cells(self.enc) - {c["pos"]}
            blocked = set(blocked) | bf_blocked
            if n > 1:
                blocked |= grid.blocked_origins(n, bf_blocked, terr)
        res = grid.dijkstra(c["pos"], bud, terr, blocked, self.mode())
        if n == 1:
            return {k: v for k, v in res.items() if k not in allies or k == c["pos"]}
        return {k: v for k, v in res.items() if k == c["pos"] or not (set(grid.footprint(k, n)) & allies)}

    def threatened_by(self, mover, from_cell, to_cell):
        """Enemies that get an opportunity attack as `mover` leaves from_cell for to_cell (leaves their reach)."""
        out = []
        n = self.size_n(mover)
        fcells = grid.footprint(from_cell, n) if n > 1 else [from_cell]
        tcells = grid.footprint(to_cell, n) if n > 1 else [to_cell]
        for o in self.enemies_of(mover):
            if not o["pos"] or o["hp"] <= 0 or self.is_incapacitated(o) or o["reaction_used"]:
                continue
            if o.get("surrendered") or o.get("fled") or "captive" in (o.get("conditions") or {}):      # FB-143: a surrendered, fled or captive creature never reacts
                continue
            reach = max([a.get("reach") or 5 for a in o["attacks"] if a.get("attack_kind", "").startswith("melee")] or [0])
            if reach <= 0:
                continue
            reach += o.get("reach_bonus", 0)
            ocells = self.fp(o)
            if grid.min_dist_ft(ocells, fcells, self.mode()) <= reach and grid.min_dist_ft(ocells, tcells, self.mode()) > reach:
                out.append(o)
        return out

    def move(self, c, dest, dash=False, disengage=False, auto_oa=True, path=None, free=False, fly=False, altitude=None, land=False):
        """Move to dest along the cheapest path. Opportunity attacks: enemy AI creatures resolve automatically (auto_oa);
        PC opportunity attacks are returned as OPPORTUNITY_ATTACK_AVAILABLE facts for the narrator to offer.
        fly=True uses the Fly Speed (ground Difficult Terrain ignored); altitude = feet above ground to end at; land=True ends on the ground."""
        if not c["pos"]:
            raise RulesError(f"{c['id']} has no position; set one with `place`")
        facts = []
        if self.is_incapacitated(c) or c["hp"] <= 0:
            return {"ok": False, "facts": [{"type": "cannot_move", "who": c["id"], "reason": "incapacitated or down"}], "summary": f"{c['name']} cannot move"}
        elev = c.get("elevation", 0)
        if elev > 0 and not fly and not land:
            return {"ok": False, "facts": [{"type": "AIRBORNE", "who": c["id"], "elevation_ft": elev, "note": "use --fly to keep flying or --land to come down"}],
                    "summary": f"{c['name']} is {elev} ft in the air: move with --fly or --land"}
        if fly or land:
            if not F.can_fly(c) or self.speed_of(c, "fly") <= 0:
                return {"ok": False, "facts": [{"type": "CANNOT_FLY", "who": c["id"], "reason": "no usable Fly Speed (grappled/0 speed, or Medium/Heavy armor on a Fairy)"}],
                        "summary": f"{c['name']} cannot fly right now"}
        if dash:
            c["dashed"] = True; c["action_used"] = True; facts.append({"type": "dash", "who": c["id"]})
        if disengage:
            c["disengaged"] = True; c["action_used"] = True; facts.append({"type": "disengage", "who": c["id"]})
        new_elev = 0 if land else (altitude if altitude is not None else (elev if elev > 0 else (10 if fly else 0)))
        vert = abs(new_elev - elev)
        kind = "fly" if (fly or land) else "walk"
        budget = self.move_budget(c, kind) - vert
        if c["pos"] == dest and not vert:
            return {"ok": True, "facts": facts, "summary": f"{c['name']} stays put"}
        reach = self.reachable(c, budget, flying=(kind == "fly")) if budget >= 0 else {}
        if dest not in reach:
            return {"ok": False, "facts": facts + [{"type": "CANNOT_REACH", "who": c["id"], "dest": dest, "budget_ft": max(0, budget), "vertical_ft": vert}],
                    "summary": f"{c['name']} cannot reach {dest} with {max(0, budget)} ft of movement"}
        cost, route = reach[dest]
        if self.size_n(c) == 1 and dest in self.occupied(exclude=c["id"], elevation=new_elev):
            return {"ok": False, "facts": [{"type": "OCCUPIED", "dest": dest}], "summary": f"{dest} is occupied"}
        if self.size_n(c) > 1 and set(self.fp(c, dest)) & set(self.occupied(exclude=c["id"], elevation=new_elev)):
            return {"ok": False, "facts": [{"type": "OCCUPIED", "dest": dest}], "summary": f"{dest} is occupied"}
        drag = F.grapple_drag_cost(self, c)
        old_pos = c["pos"]
        cur = c["pos"]
        stopped = False
        stepped = []
        for cell in route:
            threats = [] if (c["disengaged"] or free) else self.threatened_by(c, cur, cell)
            pcs_threat = [o for o in threats if o["side"] == "party"] if (self.oa_prompt and c["side"] == "enemy") else []
            if pcs_threat:
                self.enc["pending_oa"] = {"mover": c["id"], "threats": [o["id"] for o in pcs_threat], "from": cur, "dest": dest}
                facts.append({"type": "OPPORTUNITY_ATTACK_OFFER", "mover": c["id"], "mover_name": c["name"], "who_may_strike": [o["id"] for o in pcs_threat], "when_leaving": cur,
                              "answer_with": "enemy-turn --take-oa [ids] | --skip-oa", "paused": "the enemy has not finished moving; the enemy phase is on hold"})
                stopped = True
                break
            for o in threats:
                if o["side"] == "enemy" and auto_oa:
                    ev = self.resolve_attack(o, c, mode="melee", opportunity=True, ignore_range=True, reason="opportunity attack")      # FB-76: spend the reaction after, not before
                    if ev.get("ok", True):
                        o["reaction_used"] = True
                    facts.append({"type": "OPPORTUNITY_ATTACK", "by": o["id"], "against": c["id"], "when_leaving": cur})
                    facts += ev["facts"]
                    if c["hp"] <= 0 or c["dead"]:
                        stopped = True; break
                else:
                    facts.append({"type": "OPPORTUNITY_ATTACK_AVAILABLE", "who": o["id"], "against": c["id"], "when_leaving": cur,
                                  "note": "player may spend their reaction: use `resolve-attack` with --opportunity"})
            if stopped:
                break
            cur = cell
            stepped.append(cell)
            if BFT.feats(self.enc):                                                  # FB-33 hook 3: pits, ledges, fire, water, traps, planks trigger on entry
                bf_stop, bf_facts = self._board_enter(c, cell, dash, stepped[-2] if len(stepped) > 1 else old_pos)
                facts += bf_facts
                if bf_stop:
                    stopped = True
                    break
        spent = (reach[cur][0] if cur in reach else 0) * (2 if drag else 1) + vert
        c["moved_ft"] += spent
        c["pos"] = cur
        if self.enc.get("pending_oa") and self.enc["pending_oa"]["mover"] == c["id"]:
            self.enc["pending_oa"]["spent_ft"] = spent
            return {"ok": True, "paused": True, "facts": facts, "summary": f"{c['name']} starts to move away; the player may take an opportunity attack first"}
        if fly or land:
            c["elevation"] = new_elev
            facts.append({"type": "elevation", "who": c["id"], "feet": new_elev})
        if drag and old_pos != cur:
            facts += F.drag_grappled(self, c, old_pos)
        facts.append({"type": "moved", "who": c["id"], "to": cur, "cost_ft": spent, "path": stepped, "remaining_ft": self.move_budget(c, kind)})
        return {"ok": True, "facts": facts, "summary": f"{c['name']} moves to {cur} ({spent} ft, {self.move_budget(c, kind)} ft left)"}

    def _board_enter(self, c, cell, dash, prev):
        """FB-33 hook 3. -> (stop, facts). A PC in player-dice mode who must save returns a BOARD_FEATURE_ROLL_PENDING fact and the move stops on that cell (nothing rolled);
        re-run `feature-enter <id> <cell> --save-d20 id=N` with the player's d20."""
        ctx = BFT.Ctx(self.enc, self.r, self)
        try:
            stop = BFT.enter_cell(ctx, c, cell, dash=dash, prev=prev)
        except BFT.NeedsRoll as e:
            return True, [{"type": "BOARD_FEATURE_ROLL_PENDING", "who": c["id"], "cell": cell, "needs": e.items, "how": f"feature-enter {c['id']} {cell} --save-d20 {c['id']}=N"}]
        BFT.sync_terrain(self.enc)
        return bool(stop), ctx.facts

    def board_round_tick(self):
        """FB-33 hook 4: once per new round, fire spreads/burns and (on a ship) the sea rolls. -> facts. Needs-roll items for player-dice PCs come back as BOARD_TICK_ROLL_PENDING (nothing changed)."""
        if not BFT.feats(self.enc):
            return []
        facts = []
        ctx = BFT.Ctx(self.enc, self.r, self)
        try:
            if BFT.burning_cells(self.enc):
                BFT.fire_tick(ctx)
        except BFT.NeedsRoll as e:
            facts.append({"type": "BOARD_TICK_ROLL_PENDING", "tick": "fire", "needs": e.items, "how": "board-fire-tick --save-d20 id=N"})
        ctx2 = BFT.Ctx(self.enc, self.r, self)
        try:
            if BFT.meta(self.enc).get("ship"):
                BFT.sea_tick(ctx2)
        except BFT.NeedsRoll as e:
            facts.append({"type": "BOARD_TICK_ROLL_PENDING", "tick": "sea", "needs": e.items, "how": "board-sea-tick --sea-roll D --tilt T --save-d20 id=N (reuse values are in needs[].reuse)"})
        BFT.sync_terrain(self.enc)
        return facts + ctx.facts + ctx2.facts

    def resume_oa(self, take=None):
        """Resolve a pending opportunity-attack offer: `take` = list of PC ids that strike (None/[] = skip), then finish the interrupted move.  Returns (facts, resume_info)."""
        pend = self.enc.pop("pending_oa", None)
        if not pend:
            return [], None
        mover = self.c(pend["mover"])
        facts = []
        for pid in (take or []):
            if pid not in pend["threats"]:
                facts.append({"type": "OA_NOT_OFFERED", "who": pid})
                continue
            o = self.c(pid)
            if mover["dead"] or mover["hp"] <= 0:
                break
            ev = self.resolve_attack(o, mover, mode="melee", opportunity=True, ignore_range=True, reason="opportunity attack")     # FB-76: the reaction is spent only
            if ev.get("ok", True):                                                                                                  # AFTER a successful resolve (it used to be marked first,
                o["reaction_used"] = True                                                                                           # so the strike itself was refused: REACTION_ALREADY_USED)
                facts.append({"type": "OPPORTUNITY_ATTACK", "by": o["id"], "against": mover["id"], "when_leaving": pend["from"], "taken": True})
            else:
                facts.append({"type": "OPPORTUNITY_ATTACK_FAILED", "by": o["id"], "against": mover["id"], "when_leaving": pend["from"], "taken": False, "summary": ev.get("summary")})
            facts += ev["facts"]
        if not take:
            facts.append({"type": "OPPORTUNITY_ATTACK_SKIPPED", "mover": mover["id"]})
        if not (mover["dead"] or mover["hp"] <= 0):
            mv = self.move(mover, pend["dest"], free=True)
            facts += mv["facts"]
        return facts, pend.get("resume")

    def place(self, c, pos):
        c["pos"] = pos
        grid.parse(pos)
        return {"ok": True, "facts": [{"type": "placed", "who": c["id"], "pos": pos}], "summary": f"{c['name']} placed at {pos}"}

    # ------------------------------------------------------------ spells (data-driven, from the PC's `spells` map)
    def cast(self, caster, spell, targets=None, slot=None, d20=None, player_saves=None, option=None):
        """Resolve a spell listed in caster['spells']. Unlisted spells -> NEEDS_DM_RULING (use save-effect/attack/heal manually).
        FB-76: a spell that has a duration (data/tables/timed_effects.json, or the spell's own `duration`) also starts a TIMED EFFECT on the world clock."""
        res = self._cast(caster, spell, targets=targets, slot=slot, d20=d20, player_saves=player_saves, option=option)
        c = self.c(caster) if isinstance(caster, str) else caster
        key = next((k for k in c.get("spells", {}) if k.lower() == spell.lower()), None)
        if key is not None and isinstance(res, dict) and res.get("ok", True):
            import statusfx
            res = statusfx.after_cast(self, c, key, c["spells"][key], targets, res)
        return res

    def _cast(self, caster, spell, targets=None, slot=None, d20=None, player_saves=None, option=None):
        c = self.c(caster) if isinstance(caster, str) else caster
        spells = c.get("spells", {})
        key = next((k for k in spells if k.lower() == spell.lower()), None)
        if key is None:
            return {"ok": False, "facts": [ruling("spell not defined", f"{spell}: not in {c['id']}'s spell map; resolve with attack/save-effect/heal and a stated DM ruling")],
                    "summary": f"{spell} is not defined for {c['name']} (NEEDS_DM_RULING)"}
        sp = spells[key]
        if c.get("wild_shape_active"):
            return {"ok": False, "facts": [{"type": "ECONOMY", "fact": "WILD_SHAPE_BLOCKS_SPELLS", "by": c["id"], "spell": key, "form": c["wild_shape_active"].get("form"),
                                            "rule": "SRD Wild Shape: you can't cast spells while shifted; leave the form first (`wild-shape end`)"}],
                    "summary": f"{c['name']} cannot cast {key} while in Wild Shape ({c['wild_shape_active'].get('form')})"}
        if c.get("rage"):
            return {"ok": False, "facts": [{"type": "ECONOMY", "fact": "RAGE_BLOCKS_SPELLS", "by": c["id"], "spell": key, "rule": "SRD Rage: you can't cast spells"}],
                    "summary": f"{c['name']} cannot cast {key} while Raging"}
        if sp.get("type") == "feature":
            return F.cast_feature(self, c, key, sp, targets or [], slot=slot, d20=d20, player_saves=player_saves, option=option)
        blk = F.check_slot(self, c, "action", f"Cast {key}")
        if blk:
            return F.fail(c, blk)
        lvl = sp.get("slot", 0)
        facts = []
        if lvl:
            use = slot or lvl
            have = c.get("slots", {}).get(str(use), 0)
            if have <= 0:
                return {"ok": False, "facts": [{"type": "NO_SLOT", "who": c["id"], "level": use}], "summary": f"{c['name']} has no level-{use} slots left"}
            c["slots"][str(use)] = have - 1
            facts.append({"type": "slot_spent", "who": c["id"], "level": use, "left": c["slots"][str(use)]})
            extra_levels = use - lvl
        else:
            extra_levels = 0
        F.spend(self, c, "action", f"Cast {key}")
        if sp.get("concentration"):
            facts += F.begin_concentration(self, c, key)
        tg = [self.c(t) for t in (targets or [])]
        t = sp["type"]
        if t == "attack":
            if not tg:
                raise RulesError("attack spell needs a target")
            atk = {"name": key, "kind": "attack", "attack_kind": "ranged" if sp.get("range") else "melee", "bonus": sp["bonus"],
                   "reach": 5, "range": [sp.get("range", 5), sp.get("range", 5)] if sp.get("range") else None,
                   "damage": [{"dice": sp["damage"].rsplit(" ", 1)[0], "type": sp["damage"].rsplit(" ", 1)[1], "avg": None, "cond": None, "alt": False}],
                   "on_hit_conditions": [], "section": "Spell"}
            res = self.resolve_attack(c, tg[0], attack=atk, d20=d20)
            res["facts"] = facts + res["facts"]
            return res
        if t == "save":
            dmg = sp["damage"]
            if extra_levels and sp.get("per_slot_extra"):
                dmg += "+" + "+".join([sp["per_slot_extra"]] * extra_levels)
            res = self.save_effect([x["id"] for x in tg], sp["ability"], sp.get("dc", c.get("spell_dc", 10)), damage=dmg, half_on_success=sp.get("half", True),
                                   damage_type=sp.get("damage_type"), conditions_on_fail=sp.get("conditions_on_fail"), source=f"{c['id']}:{key}", player_saves=player_saves)
            res["facts"] = facts + res["facts"]
            return res
        if t == "auto":
            lines = []
            darts = sp["darts"] + extra_levels
            for i in range(darts):
                tgt = tg[i % len(tg)]
                if tgt.get("shield_bonus"):
                    lines.append(f"dart {i + 1}: blocked by Shield"); continue
                dr = self.r.roll(sp["damage"], who=c["id"], context=f"{key} dart {i + 1} -> {tgt['id']}")
                res = self.apply_damage(tgt, {sp["damage_type"]: dr["total"]}, source=c["id"])
                facts += res["facts"]; lines.append(f"dart {i + 1}: {dr['total']} {sp['damage_type']} to {tgt['name']} ({self._hp_str(tgt)})")
            return {"ok": True, "facts": facts, "summary": f"{c['name']} casts {key}: " + "; ".join(lines)}
        if t == "heal":
            tgt = tg[0] if tg else c
            dice_expr = sp["dice"] + ("+" + "+".join([sp["per_slot_extra"]] * extra_levels) if extra_levels and sp.get("per_slot_extra") else "")
            hr = self.r.roll(dice_expr, who=c["id"], context=f"{key} healing")
            res = self.heal(tgt, hr["total"], source=c["id"])
            res["facts"] = facts + res["facts"]
            return res
        facts.append(ruling("spell effect", f"{key}: type {t} is descriptive only; DM adjudicates", blocking=False))
        return {"ok": True, "facts": facts, "summary": f"{c['name']} casts {key}: {sp.get('text', 'effect needs DM adjudication')}"}
