#!/usr/bin/env python3.11
"""ai.py: enemy turns from tactics profiles (tactics/*.json). Decisions are WEIGHTED DRAWS from the logged RNG, never LLM judgment.

Flow per enemy turn:  skip checks -> morale (triggered checks, each a logged draw) -> hidden-form reveal -> action table (profile
weights x situational multipliers) -> draw action -> target table (profile factor weights) -> draw target -> movement by intent
(deterministic path scoring, no randomness) -> resolve attacks through rules.py.  Every turn returns a `reasoning` list that names
the tables and the draws, and is written to the audit log as kind='ai' (DM-ONLY: never narrate it to players).

Profile schema (see SOP_engine_tactics_profiles.md):
 {id, applies_to[], source, actions{Name:{weight, when:[{if,mult}]}}, target_weights{base, nearest, lowest_ac, lowest_hp, bloodied,
  healer, caster, isolated, focus, downed_multiplier}, movement{intent, preferred_range, flank_weight, trigger_ft},
  morale{...}, group{leader, tags}, reactions{...}, ambush{...}}
"""
import glob, json, math, os, re, copy

import dice, grid, rules as R, mood

HERE = os.path.dirname(os.path.abspath(__file__))
TACTICS_DIR = os.path.join(HERE, "tactics")

DEFAULT_TARGET_W = {"base": 1.0, "nearest": 3.0, "lowest_ac": 0.5, "lowest_hp": 0.5, "bloodied": 1.0, "healer": 0.0, "caster": 0.0,
                    "isolated": 0.5, "focus": 0.5, "downed_multiplier": 0.1}
def common_clamp(x, lo, hi):
    return max(lo, min(hi, x))


DEFAULT_MORALE = {"flee_hp_pct": 0, "flee_chance": 0.0, "leader_dies_chance": 0.0, "allies_fallen_pct": 100, "allies_fallen_chance": 0.0,
                  "surrender_chance": 0.0, "fearless": False}


def load_profiles(extra_dirs=()):
    profs, by_name = {}, {}
    for d in (TACTICS_DIR, *extra_dirs):
        for p in sorted(glob.glob(os.path.join(d, "*.json"))):
            try:
                pr = dice.read_json(p)
            except Exception as e:
                raise SystemExit(f"bad tactics profile {p}: {e}")
            pr["_path"] = p
            profs[pr["id"]] = pr
            for n in pr.get("applies_to", []):
                by_name[n.lower()] = pr["id"]
    return profs, by_name


def default_profile(c):
    acts = {}
    has_multi = any(a["kind"] == "multiattack" for a in c.get("monster_actions", []))
    for a in c.get("monster_actions", []):
        if a["kind"] == "multiattack":
            acts[a["name"]] = {"weight": 10 if a.get("supported") else 0}
        elif a["kind"] == "attack":
            w = 1 if has_multi else 10
            when = [{"if": "adjacent_enemy", "mult": 0.2}] if a.get("attack_kind") == "ranged" else []
            acts[a["name"]] = {"weight": w, "when": when}
        elif a["kind"] == "save":
            acts[a["name"]] = {"weight": 8 if a.get("supported") else 0, "when": [{"if": "recharged", "mult": 1}]}
    return {"id": f"default:{c.get('monster_key', c['id'])}", "auto": True, "actions": acts, "target_weights": {},
            "movement": {"intent": "close_in"}, "morale": {}, "group": {}}



def _ma_count(mu):
    """Multiattack count; unparsed blocks (e.g. Thug: parsed false, only raw text) fall back to the number word in the text, else 1."""
    if mu.get("count"):
        return int(mu["count"])
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
    for w in re.findall(r"[a-z]+", (mu.get("raw") or "").lower()):
        if w in words:
            return words[w]
    return 1


def _ma_opts(c, mu):
    opts = [a for a in c["attacks"] if a["name"] in mu.get("options", [])]
    if opts:
        return opts
    raw = (mu.get("raw") or "").lower()
    melee = [a for a in c["attacks"] if a.get("attack_kind") == "melee"]
    ranged = [a for a in c["attacks"] if a.get("attack_kind") == "ranged"]
    return (ranged if "ranged" in raw and "melee" not in raw else melee) or list(c["attacks"])

class AI:
    def __init__(self, rules, roller, profiles=None, by_name=None):
        self.R, self.r = rules, roller
        if profiles is None:
            profiles, by_name = load_profiles()
        self.profiles, self.by_name = profiles, by_name or {}
        rules.profile_lookup = self.profile

    # ---------------------------------------------------------------- profile access
    def profile(self, c):
        pid = c.get("profile")
        if pid and pid in self.profiles:
            return self.profiles[pid]
        pid = self.by_name.get(str(c.get("monster_key", "")).lower())
        if pid:
            return self.profiles[pid]
        return default_profile(c)

    def tw(self, prof):
        return {**DEFAULT_TARGET_W, **prof.get("target_weights", {})}

    # ---------------------------------------------------------------- situation predicates
    def enemies(self, c, include_down=True):
        return [e for e in self.R.enemies_of(c) if not e.get("surrendered") and (include_down or e["hp"] > 0)]

    def cond(self, c, name, arg, ctx):
        R_ = self.R
        if name == "any_enemy_in_reach": return bool(ctx["in_reach"])
        if name == "no_enemy_in_reach": return not ctx["in_reach"]
        if name == "adjacent_enemy": return bool(ctx["adjacent"])
        if name == "no_adjacent_enemy": return not ctx["adjacent"]
        if name == "self_bloodied": return R_.bloodied(c)
        if name == "self_hp_pct_lt": return c["hp"] * 100 < float(arg) * c["max_hp"]
        if name == "self_hp_pct_ge": return c["hp"] * 100 >= float(arg) * c["max_hp"]
        if name == "allies_alive_ge": return len([a for a in R_.allies_of(c) if a["hp"] > 0]) >= int(arg)
        if name == "allies_alive_le": return len([a for a in R_.allies_of(c) if a["hp"] > 0]) <= int(arg)
        if name == "enemies_ge": return len([e for e in self.enemies(c, False)]) >= int(arg)
        if name == "round_ge": return R_.enc["round"] >= int(arg)
        if name == "round_le": return R_.enc["round"] <= int(arg)
        if name == "recharged": return True  # availability handled elsewhere
        if name == "ally_hurt": return any(a["hp"] > 0 and a["hp"] * 2 <= a["max_hp"] for a in R_.allies_of(c))
        if name == "pc_downed": return any(e["hp"] == 0 and not e["dead"] for e in self.enemies(c))
        if name == "leader_alive": return any(a.get("is_leader") and a["hp"] > 0 for a in R_.allies_of(c))
        if name == "leader_dead": return not any(a.get("is_leader") and a["hp"] > 0 for a in R_.allies_of(c)) and any(a.get("is_leader") for a in R_.enc["combatants"].values())
        if name == "in_lighting": return R_.enc.get("lighting") == arg
        raise R.RulesError(f"tactics profile uses unknown condition {name!r}")

    def mult(self, c, spec, ctx):
        m = 1.0
        for w in spec.get("when", []):
            nm, _, arg = w["if"].partition(":")
            if self.cond(c, nm, arg, ctx):
                m *= w.get("mult", 1)
        return m

    # ---------------------------------------------------------------- geometry helpers
    def dist(self, a, b):
        return self.R.dist(a, b)

    def can_attack_from(self, c, atk, e, cells):
        """Best candidate cell from which `atk` can hit e, or None."""
        reach = (atk.get("reach") or 5) if atk.get("attack_kind", "").startswith("melee") else None
        rng = atk.get("range")[0] if atk.get("range") else None
        out = []
        for cell, (cost, path) in cells.items():
            d = self.R.fdist_cell(c, cell, e)
            if reach is not None and atk.get("attack_kind") == "melee" and d <= reach + c.get("reach_bonus", 0):
                out.append((cell, cost, d))
            elif atk.get("attack_kind") == "ranged" and rng and d <= rng and not grid.line_of_effect_blocked(cell, e["pos"], self.R.enc.get("terrain")):
                out.append((cell, cost, d))
            elif atk.get("attack_kind") == "melee_or_ranged":
                if d <= (atk.get("reach") or 5) or (atk.get("range") and d <= atk["range"][0] and not grid.line_of_effect_blocked(cell, e["pos"], self.R.enc.get("terrain"))):
                    out.append((cell, cost, d))
        return out

    # ---------------------------------------------------------------- the turn
    def take_turn(self, cid):
        R_ = self.R
        c = R_.c(cid)
        prof = self.profile(c)
        reasoning = [f"profile={prof['id']}"]
        public, facts = [], []
        out = {"who": c["id"], "name": c["name"], "facts": facts, "reasoning": reasoning, "tables": {}, "public": public}
        if c["dead"] or c["fled"] or c.get("surrendered"):
            out["summary"] = f"{c['name']} is out of the fight"; return out
        if c.get("stand_down"):                                         # FB-51: talked down; holds until a further hostile act (hostile.py clears the flag)
            out["summary"] = f"{c['name']} holds, weapon lowered (stood down)"
            facts.append({"type": "turn_skipped", "who": c["id"], "reason": "stood down (de-escalation)"}); return out
        if R_.is_incapacitated(c) or c["hp"] <= 0:
            out["summary"] = f"{c['name']} is incapacitated and loses the turn"
            facts.append({"type": "turn_skipped", "who": c["id"], "reason": "incapacitated"}); return out
        foes = self.enemies(c, include_down=True)
        if not foes:
            out["summary"] = f"{c['name']} has no enemies to act against"; return out
        # ---- grappled escape etc. are PC-driven; speed 0 handled by move_budget
        # ---- mood (v2): triggers re-check the creature's band; non-STEADY bands replace the legacy morale thresholds
        band = None
        if c.get("mood"):
            for mf in mood.update_triggers(R_, self.r, c):
                facts.append(mf)
            band = c["mood"]["current"]
        # ---- morale
        mres = self.morale(c, prof, reasoning) if band in (None, "STEADY") else None
        if mres == "surrender":
            c["surrendered"] = True
            facts.append({"type": "SURRENDER", "who": c["id"], "name": c["name"]})
            public.append(f"{c['name']} throws down their weapon and begs for mercy.")
            out["summary"] = public[-1]; return out
        if mres == "flee" or (c.get("fleeing") and band in (None, "STEADY")):
            return self.flee(c, prof, out)
        # ---- hidden form (ambush)
        amb = prof.get("ambush")
        if c.get("hidden_form") and amb:
            near = [e for e in foes if e["hp"] > 0 and e["pos"] and c["pos"] and self.dist(c, e) <= amb.get("reveal_when_pc_within_ft", 5)]
            if not near:
                reasoning.append("hidden: no creature within trigger distance; holds still")
                out["summary"] = f"{c['name']} remains motionless."
                facts.append({"type": "hidden_holds", "who": c["id"]}); return out
            pick, x, tot = self.r.draw({"reveal": amb.get("reveal_chance", 1.0), "wait": 1 - amb.get("reveal_chance", 1.0)}, who=c["id"], context="ambush reveal")
            reasoning.append(f"hidden: creature within {amb.get('reveal_when_pc_within_ft', 5)} ft; draw -> {pick}")
            if pick == "wait":
                out["summary"] = f"{c['name']} remains motionless."; return out
            c["hidden_form"] = False
            c["bonus_used"] = True
            facts.append({"type": "REVEALED", "who": c["id"], "name": c["name"], "note": "true form revealed (Shape-Shift as bonus action)"})
            public.append(f"The {c['monster_key']} drops its disguise!")
        # ---- bonus action: Divine Aid heal (priests) before the main action
        self.bonus_heal(c, prof, out)
        # ---- position info
        cells = R_.reachable(c) if c["pos"] else {None: (0, [])}
        ctx = self.context(c, foes, cells)
        # ---- action table
        pick, table, notes, extra, x, tot = self.plan_action(c, prof, foes, cells, ctx)
        out["tables"]["actions"] = {k: round(v, 3) for k, v in table.items()}
        reasoning += notes
        reasoning.append("action weights: " + ", ".join(f"{k}={v:.2f}" for k, v in table.items()))
        reasoning.append(f"action draw x={x:.3f}/{tot:.3f} -> {pick}")
        # ---- execute
        if pick == "Flee":
            reasoning.append(f"mood {band}: flee drawn")
            return self.flee(c, prof, out)
        if pick == "Parley":
            c["surrendered"] = True
            facts.append({"type": "SURRENDER", "who": c["id"], "name": c["name"]})
            public.append(f"{c['name']} throws down their weapon and begs for mercy.")
            out["summary"] = public[-1]; return out
        if pick == "Dodge":
            c["dodging"] = True; c["action_used"] = True
            facts.append({"type": "dodge", "who": c["id"]})
            out["summary"] = f"{c['name']} drops into a defensive stance."; return out
        if pick == "Focus":
            act = next(a for a in c["monster_actions"] if a["name"] == extra["focus_of"])
            opts = [act] if act["kind"] == "attack" else _ma_opts(c, act["multiattack"])
            count = 1 if act["kind"] == "attack" else _ma_count(act["multiattack"])
            return self.do_attacks(c, prof, opts, count, foes, cells, ctx, out, force_target=extra["focus_target"])
        if pick == "Hold":
            out["summary"] = f"{c['name']} holds its ground."; facts.append({"type": "hold", "who": c["id"]})
            return out
        if pick in ("Dash", "Disengage"):
            return self.do_reposition(c, prof, foes, pick, out)
        act = next((a for a in c["monster_actions"] if a["name"] == pick), None)
        if act is None:
            out["summary"] = f"{c['name']} hesitates."; return out
        if act["kind"] == "save":
            return self.do_area(c, prof, act, foes, cells, out)
        attacks = []
        if act["kind"] == "multiattack":
            mu = act["multiattack"]
            opts = _ma_opts(c, mu)
            count = _ma_count(mu)
        else:
            opts = [act]; count = 1
        return self.do_attacks(c, prof, opts, count, foes, cells, ctx, out)

    # ---------------------------------------------------------------- context & tables
    def context(self, c, foes, cells):
        R_ = self.R
        ctx = {"in_reach": [], "adjacent": []}
        for e in foes:
            if e["hp"] <= 0 or not e["pos"] or not c["pos"]:
                continue
            d = self.dist(c, e)
            if d <= 5: ctx["adjacent"].append(e)
            reach = max([a.get("reach") or 5 for a in c["attacks"] if a.get("attack_kind", "").startswith("melee")] or [5])
            if d <= reach: ctx["in_reach"].append(e)
        return ctx

    def action_table(self, c, prof, foes, cells, ctx):
        table, notes = {}, []
        acts = prof.get("actions", {})
        have_pos = bool(c["pos"])
        # feasibility of each attack action
        live = [e for e in foes if e["hp"] > 0 or True]
        for a in c["monster_actions"]:
            spec = acts.get(a["name"])
            if spec is None:
                continue
            w = float(spec.get("weight", 0))
            if w <= 0:
                continue
            if not a.get("supported", False):
                notes.append(f"{a['name']}: unsupported in engine (NEEDS_DM_RULING), excluded")
                continue
            if a.get("recharge") and not c["recharge_ready"].get(a["name"], True):
                continue
            if a.get("uses_per_day") is not None and c["uses"].get(a["name"], 0) <= 0:
                continue
            w *= self.mult(c, spec, ctx)
            if w <= 0:
                continue
            # feasibility
            if a["kind"] in ("attack", "multiattack"):
                opts = [a] if a["kind"] == "attack" else [x for x in c["attacks"] if x["name"] in a["multiattack"].get("options", [])]
                ok = False
                for e in foes:
                    if e.get("surrendered") or e["dead"] or not e["pos"] and have_pos: continue
                    if not have_pos:
                        ok = True; break
                    if any(self.can_attack_from(c, o, e, cells) for o in opts):
                        ok = True; break
                if not ok:
                    notes.append(f"{a['name']}: no target reachable this turn, weight 0")
                    continue
            if a["kind"] == "save":
                cell, hits, allies = self.best_area_cell(c, a, foes, cells)
                if not hits:
                    notes.append(f"{a['name']}: no cell reachable that catches enemies without catching more allies, weight 0")
                    continue
            table[a["name"]] = w
        # pseudo actions: Dash/Disengage/Hold apply when no attack is feasible; a profile may set "weight_if_attack" to use them anyway
        attack_ok = bool(table)
        ctx["attack_ok"] = attack_ok
        for pa in ("Dash", "Disengage", "Hold"):
            spec = acts.get(pa)
            if spec:
                w = float(spec.get("weight", 0) if not attack_ok else spec.get("weight_if_attack", 0))
                w *= self.mult(c, spec, ctx)
                if w > 0:
                    table[pa] = w
        if not table and c["pos"]:
            table["Dash"] = 1.0   # nothing in the profile is usable: close distance
            notes.append("no usable action in profile: defaulting to Dash toward nearest enemy")
        elif not attack_ok and c["pos"] and "Hold" not in table and "Dash" not in table:
            table["Dash"] = 1.0
            notes.append("no attack feasible: defaulting to Dash toward nearest enemy")
        return table, notes

    def best_area_cell(self, c, act, foes, cells):
        """Reposition for a breath/area attack: the reachable cell catching the most enemies (never more allies than enemies)."""
        orig = c["pos"]
        best = (None, [], [])
        scored = []
        try:
            for cell, (cost, path) in cells.items():
                if cell is None:
                    continue
                if cell != orig and cell in self.R.occupied(exclude=c["id"]):
                    continue
                c["pos"] = cell
                hits, allies, origin = self.area_targets(c, act, foes)
                if hits and len(allies) < len(hits):
                    scored.append((len(hits) - 0.5 * len(allies), -cost, cell, hits, allies))
        finally:
            c["pos"] = orig
        if not scored:
            return None, [], []
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        top = scored[0]
        return top[2], top[3], top[4]

    def area_targets(self, c, act, foes):
        """Approximate shape: returns (enemy_hits, ally_hits, origin_target)."""
        area = act.get("area", "")
        if not c["pos"]:
            return foes, [], None
        m = re.search(r"(\d+)-foot(?:-long)?(?:, (\d+)-foot-wide)? (Cone|Line|Emanation|Sphere|Cube|Cylinder)", area)
        if not m:
            return [], [], None
        length, width, shape = int(m.group(1)), int(m.group(2) or 5), m.group(3)
        best = (None, [], [])
        for tgt in foes:
            if tgt["hp"] <= 0 or not tgt["pos"] or tgt.get("surrendered"): continue
            d = self.dist(c, tgt)
            if d > length: continue
            (c0, r0), (c1, r1) = grid.parse(c["pos"]), grid.parse(tgt["pos"])
            vx, vy = c1 - c0, r1 - r0
            norm = math.hypot(vx, vy) or 1
            hits, ally = [], []
            for o in self.R.enc["combatants"].values():
                if o["dead"] or o["fled"] or not o["pos"] or o["id"] == c["id"]: continue
                (x, y) = grid.parse(o["pos"])
                wx, wy = x - c0, y - r0
                proj = (wx * vx + wy * vy) / norm * 5
                if proj < 0 or proj > length: continue
                if shape == "Line":
                    perp = abs(wx * vy - wy * vx) / norm * 5
                    inside = perp <= width / 2 + 2.5
                else:
                    ang = math.degrees(math.acos(max(-1, min(1, (wx * vx + wy * vy) / (norm * (math.hypot(wx, wy) or 1)))))) if (wx or wy) else 0
                    inside = ang <= 31 if shape == "Cone" else True
                if inside and not o.get("surrendered"):
                    (hits if o["side"] != c["side"] else ally).append(o)
            if len(hits) > len(best[1]) and len(ally) <= len(hits) - 1 + (0):
                best = (tgt, hits, ally)
        return best[1], best[2], best[0]

    # ---------------------------------------------------------------- target selection
    def target_table(self, c, prof, cands, atk_hint=None):
        tw = self.tw(prof)
        if not cands:
            return {}, {}
        pos = [e for e in cands if e["pos"] and c["pos"]]
        dists = {e["id"]: self.dist(c, e) if (c["pos"] and e["pos"]) else 0 for e in cands}
        maxd = max(dists.values()) or 1
        acs = sorted(e["ac"] for e in cands)
        hps = sorted(e["hp"] for e in cands)
        dmg = self.R.enc["round_flags"].get("damaged", {})
        table, why = {}, {}
        for e in cands:
            f = {}
            f["nearest"] = 1 - dists[e["id"]] / (maxd + 5)
            f["lowest_ac"] = 1 - (acs.index(e["ac"]) / max(1, len(acs) - 1)) if len(acs) > 1 else 0.5
            f["lowest_hp"] = 1 - (hps.index(e["hp"]) / max(1, len(hps) - 1)) if len(hps) > 1 else 0.5
            f["bloodied"] = 1.0 if self.R.bloodied(e) else 0.0
            cls = str(e.get("class") or "").lower()
            f["healer"] = 1.0 if cls in R.HEALER_CLASSES else 0.0
            f["caster"] = 1.0 if cls in R.CASTER_CLASSES else 0.0
            near_allies = [a for a in self.R.allies_of(e) if a["pos"] and e["pos"] and grid.dist_ft(a["pos"], e["pos"], self.R.mode()) <= 10 and a["hp"] > 0]
            f["isolated"] = 1.0 if not near_allies else 0.0
            f["focus"] = 1.0 if dmg.get(e["id"]) else 0.0
            w = tw["base"] + sum(tw.get(k, 0) * v for k, v in f.items())
            if e["hp"] == 0:
                w *= tw["downed_multiplier"]
            if c.get("mood"):
                mf = self.mood_target_factor(c, e, cands, dists)
                w *= mf; f["mood_x"] = mf
            w = max(0.01, w)
            table[e["id"]] = round(w, 3)
            why[e["id"]] = {k: round(v, 2) for k, v in f.items() if v}
        return table, why

    def plan_action(self, c, prof, foes, cells, ctx):
        """Build the action weight table (profile x mood x situation x EV) and make ONE logged weighted draw. No side effects on the world."""
        band = c["mood"]["current"] if c.get("mood") else None
        table, notes = self.action_table(c, prof, foes, cells, ctx)
        extra = {}
        if band:
            table, extra = self.apply_mood(c, prof, foes, cells, ctx, table, notes, band)
        if not table:
            table = {"Hold": 1.0}
        pick, x, tot = self.r.draw(table, who=c["id"], context="enemy action")
        return pick, table, notes, extra, x, tot

    def decide(self, cid):
        """Decision only (for tests / DM previews): returns (pick, table, category)."""
        c = self.R.c(cid)
        prof = self.profile(c)
        foes = self.enemies(c, include_down=True)
        cells = self.R.reachable(c) if c["pos"] else {None: (0, [])}
        ctx = self.context(c, foes, cells)
        pick, table, notes, extra, x, tot = self.plan_action(c, prof, foes, cells, ctx)
        kind = {a["name"]: a["kind"] for a in c.get("monster_actions", [])}
        cat = "FOCUS" if pick == "Focus" else mood.category_of(pick, kind.get(pick))
        return pick, table, cat

    def decide_many(self, cid, n):
        """n independent decisions from the same situation (geometry computed once). Returns a Counter of categories."""
        import collections
        c = self.R.c(cid)
        prof = self.profile(c)
        foes = self.enemies(c, include_down=True)
        cells = self.R.reachable(c) if c["pos"] else {None: (0, [])}
        ctx = self.context(c, foes, cells)
        kind = {a["name"]: a["kind"] for a in c.get("monster_actions", [])}
        cnt = collections.Counter()
        for _ in range(n):
            pick = self.plan_action(c, prof, foes, cells, dict(ctx, adjacent=list(ctx["adjacent"])))[0]
            cnt["FOCUS" if pick == "Focus" else mood.category_of(pick, kind.get(pick))] += 1
        return cnt

    # ---------------------------------------------------------------- mood: the PRIORITY FILTER (BLUEPRINT_v2 section 3b)
    def mood_target_factor(self, c, e, cands, dists):
        band = c["mood"]["current"]
        pref = mood.matrix()["target_preference"][band]
        d = dists.get(e["id"], 0)
        if pref == "blockers_only":
            return 1.0 if d <= 5 else 0.02
        if pref == "weakest_or_isolated":
            pct = e["hp"] / max(1, e["max_hp"])
            near = [a for a in self.R.allies_of(e) if a["pos"] and e["pos"] and grid.dist_ft(a["pos"], e["pos"], self.R.mode()) <= 10 and a["hp"] > 0]
            return 1 + 2.5 * (1 - pct) + (2.0 if not near else 0.0)
        if pref == "nearest_ranged":
            ranged = any(a.get("attack_kind") in ("ranged", "melee_or_ranged") for a in e.get("attacks", []))
            return 1 + 2.0 * (1 - d / (max(dists.values() or [5]) + 5)) + (0.7 if ranged else 0.0)
        if pref == "lowest_hp_pct_then_casters":
            pct = e["hp"] / max(1, e["max_hp"])
            cls = str(e.get("class") or "").lower()
            return 1 + 3.0 * (1 - pct) + (1.5 if cls in R.CASTER_CLASSES else 0.0) + 0.1 * self.avg_damage_of(e)
        if pref == "last_attacker_else_biggest_threat":
            if c.get("last_hurt_by") == e["id"]:
                return 6.0
            return 1 + 0.15 * self.avg_damage_of(e) + e["max_hp"] / 100.0
        return 1.0

    @staticmethod
    def avg_damage_of(e):
        best = 0.0
        for a in e.get("attacks", []):
            tot = 0.0
            for p in a.get("damage", []):
                if p.get("alt") or p.get("cond"):
                    continue
                try:
                    tot += dice.average(p.get("dice") or str(p.get("avg") or 0))
                except Exception:
                    pass
            best = max(best, tot)
        return best

    def ev_attack(self, c, a, foes):
        """Expected damage of one attack option against the mean AC of reachable-ish foes."""
        live = [e for e in foes if e["hp"] > 0 and not e.get("surrendered")] or foes
        if not live:
            return 0.0
        ac = sum(e["ac"] for e in live) / len(live)
        p = common_clamp((21 - (ac - a.get("bonus", 0))) / 20, 0.05, 0.95)
        return p * self.avg_damage_of({"attacks": [a]})

    def ev_action(self, c, name, foes, cells):
        a = next((x for x in c["monster_actions"] if x["name"] == name), None)
        if a is None:
            return 0.0
        if a["kind"] == "attack":
            return self.ev_attack(c, a, foes)
        if a["kind"] == "multiattack":
            opts = [x for x in c["attacks"] if x["name"] in a["multiattack"].get("options", [])] or c["attacks"][:1]
            return a["multiattack"]["count"] * (sum(self.ev_attack(c, o, foes) for o in opts) / max(1, len(opts)))
        if a["kind"] == "save":
            try:
                cell, hits, allies = self.best_area_cell(c, a, foes, cells)
                d = a["fail_damage"][0]
                return dice.average(d["dice"]) * 0.65 * max(1, len(hits))
            except Exception:
                return 0.0
        return 0.0

    def is_cornered(self, c, foes, cells):
        """True when no reachable cell gets the creature farther from the nearest enemy (nowhere to run)."""
        pos = [e for e in foes if e["pos"] and e["hp"] > 0]
        if not c["pos"] or not pos:
            return False
        here = min(grid.dist_ft(c["pos"], e["pos"], self.R.mode()) for e in pos)
        best = max(min(grid.dist_ft(cell, e["pos"], self.R.mode()) for e in pos) for cell in cells if cell)
        return best <= here

    def apply_mood(self, c, prof, foes, cells, ctx, table, notes, band):
        """weight = base x mood_multiplier(category) x situation x expected_value, one weighted draw afterwards (done by the caller).
        Returns (final_table, extra). The hidden reasoning line records band, category multipliers and final weights."""
        M = mood.matrix()
        bw = M["base_weights"]
        mult, mnotes = mood.category_multipliers(c, self.R)
        kind = {a["name"]: a["kind"] for a in c.get("monster_actions", [])}
        base = dict(table)
        extra = {}
        have_pos = bool(c["pos"])
        cornered = self.is_cornered(c, foes, cells) if have_pos else False
        pct = c["hp"] / max(1, c["max_hp"])
        snap = mood._snapshot(self.R, c)
        side = [a for a in self.R.enc["combatants"].values() if a["side"] == c["side"]]
        frac_fallen = snap["allies_down"] / max(1, len(side) - 1)
        # pseudo actions
        attack_names = [n for n in base if mood.category_of(n, kind.get(n)) == "ATTACK"]
        if attack_names and band != "STEADY":
            pass
        if band != "STEADY" and band != "FANATIC":
            fb = bw["flee"] * (0.5 + (1 - pct) + frac_fallen)
            if cornered:
                fb = 0.0; notes.append("cornered: nowhere to run, FLEE weight 0")
            base["Flee"] = fb
        sur = prof.get("morale", {}).get("surrender_chance", 0.0)
        pb = sur if sur > 0 else 0.0
        if cornered:
            pb = max(pb, bw["parley"])
        if band not in ("FANATIC",) and pb > 0:
            base["Parley"] = pb
        if have_pos and foes:
            base["Dodge"] = bw["dodge"]
        if attack_names:
            wounded = [e for e in foes if 0 < e["hp"] * 2 <= e["max_hp"] and not e.get("surrendered") and (not e["pos"] or not have_pos or True)]
            if wounded:
                best_attack = max(attack_names, key=lambda n: base[n])
                base["Focus"] = base[best_attack] * bw["focus_share"]
                tgt = min(wounded, key=lambda e: e["hp"] / e["max_hp"])
                extra.update(focus_of=best_attack, focus_target=tgt["id"])
        if band == "PANIC" and not cornered:
            final = {"Flee": max(base.get("Flee", 0.0), 1e-6) * mult["FLEE"]}
            notes.append("PANIC and not cornered: every action is a flee attempt")
        else:
            cats = {n: ("FOCUS" if n == "Focus" else mood.category_of(n, kind.get(n))) for n in base}
            evs = {n: self.ev_action(c, n if n != "Focus" else extra["focus_of"], foes, cells) for n in base if cats[n] in ("ATTACK", "FOCUS", "CONTROL")}
            best_ev = max(evs.values() or [0.0]) or 1.0
            evf = M["ev_factor"]
            final, parts = {}, []
            for n, w in base.items():
                cat = cats[n]
                if w <= 0:
                    continue
                sit = 1.0
                if cat == "DEFEND" and snap["bloodied"]:
                    sit *= 1.5
                if cat == "POSITION" and not ctx["adjacent"]:
                    sit *= 1.5
                ev = evf["min"] + (evf["max"] - evf["min"]) * (evs[n] / best_ev) if n in evs else 1.0
                fw = w * mult[cat] * sit * ev
                if fw > 0:
                    final[n] = fw
                parts.append(f"{n}[{cat}] {w:.2f}x{mult[cat]:.2f}x{sit:.2f}x{ev:.2f}={fw:.2f}")
            notes.append("mood weights (base x mood x situation x ev): " + "; ".join(parts))
        if not final:
            final = {"Hold": 1.0}
        notes.insert(0, f"mood={band} (baseline {c['mood']['baseline']}, score {c['mood'].get('score')}) category multipliers: " +
                     ", ".join(f"{k} x{v:.2f}" for k, v in mult.items()) + ("; " + "; ".join(mnotes) if mnotes else ""))
        return final, extra

    # ---------------------------------------------------------------- movement
    def choose_cell(self, c, prof, atk, tgt, cells):
        """Deterministic positioning from intent. Returns (cell, note)."""
        mv = prof.get("movement", {})
        intent = mv.get("intent", "close_in")
        if intent == "volley_flank":
            near = min([grid.dist_ft(c["pos"], e["pos"], self.R.mode()) for e in self.enemies(c, False) if e["pos"]] or [99])
            intent = "kite" if self.R.enc["round"] <= mv.get("volley_rounds", 1) and near > 10 else "flank"
        cand = self.can_attack_from(c, atk, tgt, cells)
        if not cand:
            return None, "no cell in range"
        # score cells
        def score(item):
            cell, cost, d = item
            s = -cost / 5 * 0.15
            allies_near = len([a for a in self.R.allies_of(c) if a["pos"] and grid.dist_ft(a["pos"], tgt["pos"], self.R.mode()) <= 5 and a["id"] != c["id"] and a["hp"] > 0])
            if intent == "flank":
                s += mv.get("flank_weight", 1.0) * allies_near
                # prefer the side of the target opposite an ally already adjacent
                for a in self.R.allies_of(c):
                    if a["pos"] and grid.dist_ft(a["pos"], tgt["pos"], self.R.mode()) <= 5:
                        ac_, ar_ = grid.parse(a["pos"]); tc, tr = grid.parse(tgt["pos"]); cc, cr = grid.parse(cell)
                        if (cc - tc, cr - tr) == (tc - ac_, tr - ar_): s += 0.5
            if intent == "kite":
                pref = mv.get("preferred_range", 30)
                s += -abs(d - pref) / 5 * 0.5
                nearest_enemy = min([grid.dist_ft(cell, e["pos"], self.R.mode()) for e in self.enemies(c, False) if e["pos"]] or [99])
                if nearest_enemy <= 5: s -= 3
            if intent in ("close_in", "rush"):
                s += 0
            if intent == "hold":
                s -= cost / 5 * 2
            # tie-break: avoid leaving reach of enemies (opportunity attacks) a little
            return (s, -cost, cell)
        best = max(cand, key=score)
        return best[0], f"intent={intent}; chose {best[0]} ({best[1]} ft move, {best[2]} ft from target)"

    def approach_cell(self, c, tgt, cells):
        best = min(cells.items(), key=lambda kv: (self.R.fdist_cell(c, kv[0], tgt), kv[1][0]))
        return best[0]

    # ---------------------------------------------------------------- executions
    def do_attacks(self, c, prof, opts, count, foes, cells, ctx, out, force_target=None):
        R_, reasoning, facts = self.R, out["reasoning"], out["facts"]
        have_pos = bool(c["pos"])
        acts = prof.get("actions", {})
        # candidate targets feasible for any option
        cands = [e for e in foes if not e["dead"] and not e.get("surrendered") and (not have_pos or (e["pos"] and any(self.can_attack_from(c, o, e, cells) for o in opts)))]
        if not cands:
            return self.do_reposition(c, prof, foes, "Dash", out)
        ttab, why = self.target_table(c, prof, cands)
        if force_target and force_target in ttab:
            ttab = {force_target: 1.0}; out["reasoning"].append(f"mood FOCUS: target forced to wounded {force_target}")
        out["tables"]["targets"] = ttab
        reasoning.append("target weights: " + ", ".join(f"{k}={v}" for k, v in ttab.items()))
        tid, x, tot = self.r.draw(ttab, who=c["id"], context="enemy target")
        tgt = R_.c(tid)
        reasoning.append(f"target draw x={x:.3f}/{tot:.3f} -> {tid} (factors {why.get(tid)})")
        # Nimble Escape (bonus Disengage) when adjacent and kiting
        if have_pos and ctx["adjacent"] and any(b["name"] == "Nimble Escape" for b in c.get("bonus_actions", [])) and not c["bonus_used"]:
            chance = prof.get("movement", {}).get("nimble_escape_chance", 0.0)
            if chance:
                pk, _, _ = self.r.draw({"use": chance, "no": 1 - chance}, who=c["id"], context="Nimble Escape (Disengage)")
                if pk == "use":
                    c["bonus_used"] = True; c["disengaged"] = True
                    facts.append({"type": "bonus_action", "who": c["id"], "action": "Nimble Escape: Disengage"})
                    reasoning.append("Nimble Escape drawn: Disengage as bonus action")
        # choose the first attack option and move
        results = []
        for i in range(count):
            if tgt["dead"] or tgt.get("surrendered") or (tgt["hp"] <= 0 and i > 0 and False):
                rem = [e for e in foes if not e["dead"] and e["hp"] >= 0 and e["pos"] and c["pos"] and e is not tgt and
                       any(self.dist(c, e) <= (o.get("reach") or 5) or (o.get("range") and self.dist(c, e) <= o["range"][0]) for o in opts)]
                if not rem: break
                tab2, _ = self.target_table(c, prof, rem)
                tid2, x2, t2 = self.r.draw(tab2, who=c["id"], context="enemy retarget")
                tgt = R_.c(tid2); reasoning.append(f"retarget -> {tid2}")
            # option feasibility vs current positions
            d = self.dist(c, tgt) if have_pos else None
            opt_w = {}
            for o in opts:
                spec = acts.get(o["name"], {"weight": 1})
                w = float(spec.get("weight", 1)) or 0.0
                w = w if w > 0 else 1.0
                w *= self.mult(c, spec, ctx) or 1.0
                if have_pos:
                    cells_here = {c["pos"]: (0, [])} if i > 0 else cells
                    if not self.can_attack_from(c, o, tgt, cells_here):
                        continue
                opt_w[o["name"]] = max(w, 0.01)
            if not opt_w:
                break
            if i == 0 and have_pos:
                # draw the option first, then position for it
                pass
            on, ox, ot = self.r.draw(opt_w, who=c["id"], context="attack option") if len(opt_w) > 1 else (list(opt_w)[0], 0, 1)
            if len(opt_w) > 1:
                reasoning.append(f"option weights {opt_w} -> {on}")
            atk = next(o for o in opts if o["name"] == on)
            if have_pos and i == 0:
                cell, note = self.choose_cell(c, prof, atk, tgt, cells)
                reasoning.append(note)
                if cell and cell != c["pos"]:
                    mv = R_.move(c, cell, auto_oa=True)
                    facts += mv["facts"]; out.setdefault("public", []).append(mv["summary"])
                    if mv.get("paused"):
                        R_.enc["pending_oa"]["resume"] = {"kind": "attack", "attack": atk["name"], "target": tgt["id"], "count": count}
                        out["paused"] = True; out["summary"] = mv["summary"]; return out
            res = R_.resolve_attack(c, tgt, attack=atk["name"], apply=True)
            facts += res["facts"]
            results.append(res)
            if res.get("ok") and res.get("damage_applied"):
                R_.enc["round_flags"].setdefault("damaged", {})
                R_.enc["round_flags"]["damaged"][tgt["id"]] = R_.enc["round_flags"]["damaged"].get(tgt["id"], 0) + res["damage_applied"]
            out["public"].append(res["summary"])
            if c["hp"] <= 0 or c["dead"]:
                break
        c["action_used"] = True
        out["summary"] = " | ".join(out["public"]) if out["public"] else f"{c['name']} cannot reach anyone."
        return out

    def do_area(self, c, prof, act, foes, cells, out):
        R_ = self.R
        cell, hits, allies = self.best_area_cell(c, act, foes, cells)
        if cell and cell != c["pos"]:
            mv = R_.move(c, cell, auto_oa=True)
            out["facts"] += mv["facts"]; out["public"].append(mv["summary"])
            if mv.get("paused"):
                R_.enc["pending_oa"]["resume"] = {"kind": "none"}
                out["paused"] = True; out["summary"] = mv["summary"]; return out
            hits, allies, _ = self.area_targets(c, act, foes)
        out["reasoning"].append(f"{act['name']}: positioned at {c['pos']}; area hits {[h['id'] for h in hits]}; allies caught {[a['id'] for a in allies]}")
        if not hits:
            return self.do_reposition(c, prof, foes, "Dash", out)
        dmg = act["fail_damage"][0]
        res = R_.save_effect([h["id"] for h in hits], act["save_ability"], act["dc"], damage=dmg["dice"], half_on_success=act["half_on_success"],
                             damage_type=dmg["type"], source=f"{c['id']}:{act['name']}")
        out["facts"] += res["facts"]
        if act.get("recharge"):
            c["recharge_ready"][act["name"]] = False
        c["action_used"] = True
        out["public"].append(f"{c['name']} uses {act['name']}!\n" + res["summary"])
        out["summary"] = out["public"][-1]
        return out

    def do_reposition(self, c, prof, foes, kind, out):
        R_ = self.R
        if not c["pos"]:
            out["summary"] = f"{c['name']} {kind.lower()}es."; return out
        tgts = [e for e in foes if e["pos"] and e["hp"] > 0] or [e for e in foes if e["pos"]]
        if not tgts:
            out["summary"] = f"{c['name']} waits."; return out
        near = min(tgts, key=lambda e: self.dist(c, e))
        if kind == "Dash":
            c["dashed"] = True; c["action_used"] = True
        if kind == "Disengage":
            c["disengaged"] = True; c["action_used"] = True
        cells = R_.reachable(c)
        intent = prof.get("movement", {}).get("intent", "close_in")
        if kind == "Disengage" or intent == "kite" and kind == "Dash" and False:
            far = max(cells.items(), key=lambda kv: (grid.dist_ft(kv[0], near["pos"], R_.mode()), -kv[1][0]))
            dest = far[0]
        else:
            dest = self.approach_cell(c, near, cells)
        mv = R_.move(c, dest, auto_oa=True)
        out["facts"] += mv["facts"]
        if mv.get("paused"):
            R_.enc["pending_oa"]["resume"] = {"kind": "none"}
            out["paused"] = True; out["summary"] = mv["summary"]; return out
        out["reasoning"].append(f"{kind}: moves toward/away from {near['id']} -> {dest}")
        out["public"].append(f"{c['name']} {'dashes' if kind == 'Dash' else 'falls back'}: {mv['summary']}")
        out["summary"] = out["public"][-1]
        return out

    def bonus_heal(self, c, prof, out):
        for b in c.get("bonus_actions", []):
            if b["name"].startswith("Divine Aid") and not c["bonus_used"] and c["uses"].get("Divine Aid", 3) > 0:
                hurt = [a for a in self.R.allies_of(c, include_self=True) if 0 < a["hp"] * 2 <= a["max_hp"]]
                spec = prof.get("actions", {}).get("Divine Aid", {"weight": 0})
                if hurt and spec.get("weight", 0) > 0:
                    sm = mood.category_multipliers(c, self.R)[0]["SUPPORT"] if c.get("mood") else 1.0
                    pk, _, _ = self.r.draw({"heal": spec["weight"] * sm, "skip": 1.0}, who=c["id"], context="Divine Aid: Healing Word")
                    out["reasoning"].append(f"Divine Aid considered for {[h['id'] for h in hurt]} -> {pk}")
                    if pk == "heal":
                        tgt = min(hurt, key=lambda a: a["hp"])
                        mod = c["abilities"]["wis"]["mod"]
                        hr = self.r.roll(f"2d4{mod:+d}", who=c["id"], context="Healing Word")
                        res = self.R.heal(tgt, hr["total"], source=c["id"])
                        c["bonus_used"] = True; c["uses"]["Divine Aid"] = c["uses"].get("Divine Aid", 3) - 1
                        out["facts"] += res["facts"]; out["public"].append(f"{c['name']} speaks a word of healing over {tgt['name']}.")
                        return

    # ---------------------------------------------------------------- morale / fleeing
    def morale(self, c, prof, reasoning):
        try:                                                                # DMG-2024 area 6: a creature with a MOTIVATION fills the gaps its tactics profile leaves
            import encounter_run as _ER
            mot = _ER.morale_overrides(c)
        except Exception:
            mot = {}
        m = {**DEFAULT_MORALE, **mot, **prof.get("morale", {})}
        if mot.get("fearless"):
            m["fearless"] = True
        if m["fearless"]:
            return None
        trig = []
        pct = c["hp"] * 100 / c["max_hp"]
        if m["flee_hp_pct"] and pct <= m["flee_hp_pct"] and m["flee_chance"] > 0:
            trig.append(("hp<=%d%%" % m["flee_hp_pct"], m["flee_chance"]))
        flags = c.setdefault("morale_flags", {})
        leaders = [a for a in self.R.enc["combatants"].values() if a.get("is_leader") and a["side"] == c["side"]]
        if leaders and all(l["dead"] or l["fled"] for l in leaders) and m["leader_dies_chance"] and not flags.get("leader"):
            trig.append(("leader fell", m["leader_dies_chance"])); flags["leader"] = True
        side = [a for a in self.R.enc["combatants"].values() if a["side"] == c["side"]]
        fallen = len([a for a in side if a["dead"] or a["fled"]]) * 100 / max(1, len(side))
        if m["allies_fallen_chance"] and fallen >= m["allies_fallen_pct"]:
            trig.append((f"{fallen:.0f}% of group fallen", m["allies_fallen_chance"]))
        for name, ch in trig:
            pk, x, tot = self.r.draw({"flee": ch, "stay": max(0.0, 1 - ch)}, who=c["id"], context=f"morale: {name}")
            reasoning.append(f"morale trigger '{name}' chance {ch}: draw -> {pk}")
            if pk == "flee":
                if m["surrender_chance"]:
                    p2, _, _ = self.r.draw({"surrender": m["surrender_chance"], "flee": 1 - m["surrender_chance"]}, who=c["id"], context="surrender or flee")
                    reasoning.append(f"surrender draw -> {p2}")
                    if p2 == "surrender":
                        return "surrender"
                c["fleeing"] = True
                return "flee"
        return None

    def finish_oa(self, take):
        """Answer to OPPORTUNITY_ATTACK_OFFER: the named PCs strike (or none), the interrupted move completes, then the enemy finishes what it meant to do."""
        R_ = self.R
        pend = R_.enc.get("pending_oa")
        if not pend:
            return []
        mover = R_.c(pend["mover"])
        facts, info = R_.resume_oa(take)
        if info and not (mover["dead"] or mover["hp"] <= 0 or mover["fled"]):
            if info["kind"] == "attack":
                for _ in range(info.get("count", 1)):
                    tgt = R_.c(info["target"])
                    if tgt["dead"] or tgt["fled"] or mover["dead"]:
                        break
                    res = R_.resolve_attack(mover, tgt, attack=info["attack"], apply=True)
                    facts += res["facts"]
            elif info["kind"] == "flee":
                foes = [e for e in self.enemies(mover, False) if e["pos"]]
                edge = grid.parse(mover["pos"])
                away = min([grid.dist_ft(mover["pos"], e["pos"], R_.mode()) for e in foes] or [999])
                if (mover["pos"] in (R_.enc.get("exits") or [])) or edge[0] in (0, grid.COLS - 1) or edge[1] in (0, grid.ROWS - 1) or away >= 60:
                    mover["fled"] = True
                    facts.append({"type": "FLED", "who": mover["id"]})
            mover["action_used"] = True
        return facts

    def flee(self, c, prof, out):
        R_ = self.R
        c["dashed"] = True; c["action_used"] = True
        foes = [e for e in self.enemies(c, False) if e["pos"]]
        out["reasoning"].append("fleeing: dash away from enemies")
        if not c["pos"] or not foes:
            c["fled"] = True
            out["facts"].append({"type": "FLED", "who": c["id"]})
            out["summary"] = f"{c['name']} flees from the fight."
            win = R_.open_flee_oa_window(c)          # FB-164: no board, so reach is unknown: offer the opportunity attack instead of silently losing it
            if win:
                out["facts"].append(win)
                out["summary"] += " (it did not Disengage: ask " + ", ".join(win["who_may_strike_names"]) + " whether to spend a reaction on an opportunity attack)"
            return out
        cells = R_.reachable(c)
        far = max(cells.items(), key=lambda kv: (min(grid.dist_ft(kv[0], e["pos"], R_.mode()) for e in foes), -kv[1][0]))
        c["disengaged"] = False
        mv = R_.move(c, far[0], auto_oa=True)
        out["facts"] += mv["facts"]
        if mv.get("paused"):
            R_.enc["pending_oa"]["resume"] = {"kind": "flee"}
            out["paused"] = True; out["summary"] = mv["summary"]; return out
        edge = grid.parse(c["pos"])
        away = min(grid.dist_ft(c["pos"], e["pos"], R_.mode()) for e in foes)
        exitc = R_.enc.get("exits") or []
        if (c["pos"] in exitc) or edge[0] in (0, grid.COLS - 1) or edge[1] in (0, grid.ROWS - 1) or away >= 60:
            c["fled"] = True
            out["facts"].append({"type": "FLED", "who": c["id"]})
            out["summary"] = f"{c['name']} breaks and runs off into the dark."
        else:
            out["summary"] = f"{c['name']} flees: {mv['summary']}"
        out["public"].append(out["summary"])
        return out


def run_enemy_turns(ai, until_pc=True, max_turns=60):
    """Run consecutive enemy turns, advancing initiative via rules.end_turn, until a PC is up (or the encounter ends)."""
    R_ = ai.R
    results = []
    for _ in range(max_turns):
        cur = R_.current()
        if cur is None or (cur["side"] != "enemy" and not cur.get("ai_controlled")):   # ai_controlled: engine-run party-side NPC (rescue.py)
            break
        res = ai.take_turn(cur["id"])
        if cur.get("rescuer"):
            cur["rescue_turns"] = cur.get("rescue_turns", 0) + 1
        results.append(res)
        if res.get("paused"):                    # v2.1: an opportunity-attack offer is waiting for the player
            break
        nxt = R_.end_turn()
        res["advance"] = nxt["facts"]
        if any(f.get("type") == "ENCOUNTER_OVER" for f in nxt["facts"]) or not until_pc:
            break
    return results
