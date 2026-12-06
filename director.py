#!/usr/bin/env python3.11
"""director.py: the DIRECTOR / STEERING layer ("keeping the azimuth").  The OUTER OODA loop over the whole campaign.

 - SPINE per campaign (spine.json): azimuth, STRONG START, DRIVERS (goal, method, countdown clock that ticks whether or not the players watch), CONSTRAINTS,
   BEATS (>= 3 clues each), PIVOT STOCK (authored cards), activity tags, ordered CHECKPOINTS (3f).
 - HEADING: every scene/action is tagged by topic (tavern-brawl, shopping, exploring, social, travel ...) and by which beat/driver it relates to; the same tag
   gives the XP distance tag (on-route / adjacent / tangent / off-route).
 - DRIFT = idle_scenes*w1 + days_behind_plan*w2 + distance_from_nearest_active_beat*w3 (weights editable in the spine).  Thresholds <4 nothing,
   4-7 soft nudge available, 8-11 pivot roll MANDATORY, 12+ the driver acts.
 - PIVOT ROLL (logged): weighted d8: 1 messenger/ally brings information  2 a driver makes a visible move (clock ticks)  3 forced-clue scene where the party is
   4 aligned opportunity/job  5 weather/time/terrain redirects  6 rival/faction reacts  7 a past consequence returns  8 a secret surfaces through a known NPC.
   THEN a CARRIER roll: which present NPC/place/event delivers it (weighted by NPC agenda and mood), so the pivot rides the current scene.
 - GUARDRAILS: never negate player choices, never contradict established facts, can be ignored at a price; two ignored pivots escalate the driver clock
   instead of repeating.  Every pivot logs drift value, roll, carrier.
"""
import copy, json, os
import common, mood as M, clock

DEFAULT_WEIGHTS = {"idle_scene": 2, "day_behind": 1, "distance": 1}
DEFAULT_THRESHOLDS = {"nudge": 4, "pivot": 8, "driver": 12}
DEFAULT_PIVOT_TABLE = [[1, 14], [2, 16], [3, 14], [4, 12], [5, 10], [6, 12], [7, 8], [8, 14]]
KIND_NAMES = {1: "messenger or ally brings information", 2: "a driver makes a visible move", 3: "forced-clue scene where the party already is", 4: "aligned opportunity or job",
              5: "weather, time or terrain turns and redirects", 6: "a rival or faction reacts", 7: "a past consequence returns", 8: "a secret surfaces through a known NPC"}
MOOD_CARRIER = {"PANIC": 0.2, "COWARD": 0.5, "WARY": 0.8, "STEADY": 1.0, "AGGRESSIVE": 1.0, "FANATIC": 1.2}
ATTITUDE_CARRIER = {"hostile": 0.5, "unfriendly": 0.8, "neutral": 1.0, "friendly": 1.3, "helpful": 1.5}
CARRIER_BIAS = {1: {"attitude": ("friendly", "helpful"), "mult": 2.0}, 6: {"tags": ("intrigue", "law", "crime"), "mult": 2.0}, 8: {"secret": True, "mult": 3.0},
                4: {"tags": ("trade", "road"), "mult": 1.5}, 2: {"mood": ("AGGRESSIVE", "FANATIC"), "mult": 1.5}}


def load_spine(path):
    return json.load(open(path, encoding="utf8"))


def validate_spine(sp):
    """Problems with a spine (used by activation checks D1-D3 and tests)."""
    probs = []
    for k in ("azimuth", "strong_start", "drivers", "beats", "pivot_stock", "checkpoints", "graph"):
        if k not in sp:
            probs.append(f"spine missing {k}")
    for b in sp.get("beats", []):
        if len(b.get("clues", [])) < 3:
            probs.append(f"beat {b.get('id')} has {len(b.get('clues', []))} clues (three-clue rule needs >= 3)")
    for d in sp.get("drivers", []):
        if "clock" not in d:
            probs.append(f"driver {d.get('id')} has no clock")
    stock = sp.get("pivot_stock", {})
    for k in range(1, 9):
        if not stock.get(str(k)):
            probs.append(f"pivot stock empty for kind {k} ({KIND_NAMES[k]})")
    return probs


class Director:
    """Works on the dicts game (campaign state) and spine; all mutations land in game['director'] so they are event-sourced."""

    def __init__(self, spine, game, roller, log=None):
        self.sp, self.g, self.r = spine, game, roller
        self.log = log or (lambda kind, **kw: None)
        if not game.get("director"):
            game["director"] = self.fresh()
        self.d = game["director"]

    @staticmethod
    def fresh():
        return {"scene_no": 0, "idle_scenes": 0, "node": None, "start_t": None, "heading": [], "ignored_streak": 0, "pivots": [], "revealed": [], "progress": [], "soft_nudges": 0,
                "used_cards": [], "consequences": [], "last_drift": 0}

    # ---------------------------------------------------------------- config
    def weights(self):
        return {**DEFAULT_WEIGHTS, **self.sp.get("drift", {}).get("weights", {})}

    def thresholds(self):
        return {**DEFAULT_THRESHOLDS, **self.sp.get("drift", {}).get("thresholds", {})}

    def pivot_table(self):
        return self.sp.get("drift", {}).get("pivot_table") or DEFAULT_PIVOT_TABLE

    # ---------------------------------------------------------------- tagging
    def topic_for(self, tags, text=""):
        m = self.sp.get("topic_from_tags", {})
        t = set(tags)
        best = None
        for rule in m.get("rules", []):
            if set(rule["all"]) <= t:
                best = rule["topic"]; break
        if best:
            return best
        for tg in m.get("priority", ["violence", "theft", "stealth", "social", "travel", "shopping", "exploring", "rest", "drink"]):
            if tg in t:
                return {"violence": "fighting", "theft": "theft", "stealth": "sneaking", "social": "social", "travel": "travel", "shopping": "shopping", "exploring": "exploring",
                        "rest": "downtime", "drink": "tavern"}.get(tg, tg)
        return "roleplay"

    def relation(self, topic, text="", beat_hint=None):
        """-> (distance_tag, beat_id or None). Beat keywords in the text beat the topic default."""
        low = text.lower()
        for b in self.sp["beats"]:
            if b["id"] == beat_hint or any(k.lower() in low for k in b.get("keywords", [])):
                if not self.beat_met(b):
                    return "on-route", b["id"]
        for dr in self.sp["drivers"]:
            if any(k.lower() in low for k in dr.get("keywords", [])):
                return "on-route", dr["id"]
        at = self.sp.get("activity_tags", {}).get(topic)
        if at:
            return at.get("distance", "tangent"), at.get("beat")
        return "tangent", None

    def tag_action(self, tags, text="", beat_hint=None):
        topic = self.topic_for(tags, text)
        dist, rel = self.relation(topic, text, beat_hint)
        rec = {"scene": self.d["scene_no"], "topic": topic, "relates_to": rel, "distance": dist, "tags": list(tags)}
        self.d["heading"].append(rec)
        self.d["heading"] = self.d["heading"][-40:]
        if dist == "on-route" and rel:
            self.d["idle_scenes"] = 0
        return rec

    # ---------------------------------------------------------------- beats, nodes, drift
    def beat_met(self, b):
        flag = b.get("met_flag")
        return bool(flag and self.g["flags"].get(flag)) or b["id"] in self.d["progress"]

    def active_beats(self):
        cp = self.g.get("checkpoint", 1)
        return [b for b in self.sp["beats"] if not self.beat_met(b) and b.get("active_from_checkpoint", 1) <= cp]

    def distance_to_nearest(self):
        beats = self.active_beats()
        if not beats or not self.d.get("node"):
            return 0
        graph = self.sp.get("graph", {})
        seen, frontier, dist = {self.d["node"]}, [self.d["node"]], 0
        targets = {b["node"] for b in beats}
        while frontier:
            if targets & set(frontier):
                return dist
            nxt = []
            for n in frontier:
                for m in graph.get(n, []):
                    if m not in seen:
                        seen.add(m); nxt.append(m)
            frontier, dist = nxt, dist + 1
        return dist

    def days_behind(self):
        plan = self.sp.get("drift", {}).get("plan_days", {})
        cp = str(self.g.get("checkpoint", 1))
        if cp not in plan or self.d.get("start_t") is None:
            return 0
        elapsed = (self.g["t"] - self.d["start_t"]) / clock.DAY
        return max(0, int(elapsed - plan[cp]))

    def drift(self):
        w = self.weights()
        parts = {"idle_scenes": self.d["idle_scenes"], "days_behind": self.days_behind(), "distance": self.distance_to_nearest()}
        val = parts["idle_scenes"] * w["idle_scene"] + parts["days_behind"] * w["day_behind"] + parts["distance"] * w["distance"]
        self.d["last_drift"] = val
        return val, parts

    def band(self, val):
        th = self.thresholds()
        return "driver" if val >= th["driver"] else "pivot" if val >= th["pivot"] else "nudge" if val >= th["nudge"] else "none"

    def new_scene(self, node=None, progressed=False):
        """Call when the scene changes. A scene with no beat/clue progress counts as idle."""
        if self.d["scene_no"] > 0 and not progressed and not self.d.get("scene_progress"):
            self.d["idle_scenes"] += 1
        self.d["scene_no"] += 1
        self.d["scene_progress"] = False
        if node:
            self.d["node"] = node
        if self.d.get("start_t") is None:
            self.d["start_t"] = self.g["t"]

    def progress(self, beat_id, clue=None):
        if beat_id not in self.d["progress"] and clue is None:
            self.d["progress"].append(beat_id)
        self.d["scene_progress"] = True
        self.d["idle_scenes"] = 0
        if clue is not None:
            self.d["revealed"].append({"beat": beat_id, "clue": clue})
            b = next((b for b in self.sp["beats"] if b["id"] == beat_id), None)
            if b and len([c for c in self.d["revealed"] if c["beat"] == beat_id]) >= 1 and b.get("met_when") == "any_clue" and beat_id not in self.d["progress"]:
                self.d["progress"].append(beat_id)

    # ---------------------------------------------------------------- evaluation each turn
    def evaluate(self, scene=None):
        val, parts = self.drift()
        band = self.band(val)
        out = {"drift": val, "parts": parts, "band": band}
        self.log("DIRECTOR", actor="director", data={"drift": val, "parts": parts, "band": band})
        try:                                                    # DMG-2024 area 4: the active ADVENTURE object (next situation, open routes, untaken hooks as carriers)
            import adventure as _ADV
            av = _ADV.director_view(self.g)
            if av:
                out["adventure"] = av
        except Exception:
            pass
        try:                                                    # Curious Director #8: which beat kind is due (known/stretch/wild, floors, boredom); only when curious_director=steer; read-only, no draw
            import curious_director as _CUR
            cv = _CUR.preview(self.g)
            if cv:
                out["curious"] = cv
        except Exception:
            pass
        if band == "nudge":
            out["soft_nudge_available"] = self.soft_nudge()
        elif band in ("pivot", "driver"):
            if self.d.get("pivot_scene") == self.d["scene_no"]:
                out["pivot_pending"] = True          # one pivot (or driver move) per scene; the next scene rolls again
            else:
                self.d["pivot_scene"] = self.d["scene_no"]
                out["pivot"] = self.pivot(scene or {}, force_driver=(band == "driver"), store=getattr(self, "store", None))
        return out

    def soft_nudge(self):
        beats = self.active_beats()
        b = beats[0] if beats else None
        return {"type": "SOFT_NUDGE_AVAILABLE", "toward": b["id"] if b else None, "idea": (b or {}).get("nudge") or "let the world drop one clue in passing (an overheard line, a notice board, a rumor)"}

    # ---------------------------------------------------------------- pivot roll + carrier roll
    def _kind_roll(self):
        table = self.pivot_table()
        key = self.r.draw({str(k): w for k, w in table}, who="director", context="pivot roll (d8 weighted)")
        return int(key[0]), key[1]

    def carriers(self, kind, scene, store=None):
        cands = {}
        why = {}
        for nid in scene.get("npc_ids", []):
            wgt = 1.0
            note = []
            if store is not None and store.exists(nid):
                rec = store.get(nid).d
                att = rec["agenda"].get("attitude_to_party", "neutral")
                wgt *= ATTITUDE_CARRIER.get(att, 1.0); note.append(f"attitude {att}")
                band = (rec["mood"].get("current") or "STEADY")
                wgt *= MOOD_CARRIER.get(band, 1.0); note.append(f"mood {band}")
                bias = CARRIER_BIAS.get(kind, {})
                if bias.get("attitude") and att in bias["attitude"]:
                    wgt *= bias["mult"]; note.append("agenda/attitude fits")
                if bias.get("secret") and rec["dm_only"].get("secret"):
                    wgt *= bias["mult"]; note.append("holds a secret")
                if bias.get("mood") and band in bias["mood"]:
                    wgt *= bias["mult"]; note.append("mood fits")
                plan = (rec["agenda"].get("current_plan") or "") + " " + (rec["agenda"].get("wants") or "")
                if any(k in plan.lower() for k in self.sp.get("pivot_keywords", {}).get(str(kind), [])):
                    wgt *= 2.0; note.append("agenda matches the pivot")
                if rec["status"] != "alive":
                    wgt = 0
            cands[f"npc:{nid}"] = wgt; why[f"npc:{nid}"] = ", ".join(note)
        if scene.get("place"):
            cands["place"] = 1.0 if kind in (3, 5) else 0.4; why["place"] = scene["place"]
        cands["event"] = 0.5 if kind in (2, 5, 7) else 0.2; why["event"] = "something in the scene happens"
        if not any(w > 0 for w in cands.values()):
            cands["outside"] = 1.0; why["outside"] = "arrives from outside the scene"
        return {k: v for k, v in cands.items() if v > 0}, why

    def pivot(self, scene, force_driver=False, store=None):
        th = self.thresholds()
        val = self.d["last_drift"]
        # two ignored pivots in a row: escalate the driver clock instead of repeating
        if self.d["ignored_streak"] >= 2 or force_driver:
            res = self.driver_acts(reason="two ignored pivots" if self.d["ignored_streak"] >= 2 else f"drift {val} >= {th['driver']}")
            self.d["ignored_streak"] = 0
            return res
        kind, x = self._kind_roll()
        cands, why = self.carriers(kind, scene, store)
        key = self.r.draw(cands, who="director", context=f"pivot carrier (kind {kind})")[0]
        card = self.pick_card(kind)
        pid = f"P{len(self.d['pivots']) + 1}"
        piv = {"id": pid, "kind": kind, "kind_name": KIND_NAMES[kind], "carrier": key, "carrier_weights": {k: round(v, 3) for k, v in cands.items()}, "card": card, "drift": val,
               "scene": self.d["scene_no"], "status": "open"}
        if kind == 2:
            piv["driver_move"] = self.tick_driver_visible()
        if kind == 7 and self.d["consequences"]:
            piv["consequence"] = self.d["consequences"].pop(0)
        if kind == 8:
            piv["secret_clue"] = self.next_unrevealed_clue()
        if kind == 3:
            piv["forced_clue"] = self.next_unrevealed_clue()
        self.d["pivots"].append({k: v for k, v in piv.items() if k != "carrier_weights"})
        self.log("DIRECTOR", actor="director", data={"pivot": pid, "kind": kind, "carrier": key, "drift": val, "roll_x": round(x, 3)})
        if kind in (2, 5, 6):                                # FB-156: a visible driver move / terrain turn / rival reaction may need a creature: DM-ONLY, tracked saves only
            try:
                import environment as _env
                _h = _env.hint(self.g)
                if _h:
                    piv["pool_dm_only"] = _h
            except Exception:
                pass
        return {"type": "PIVOT", **piv, "guardrails": "never negate player choices; never contradict established facts; the party may ignore it and pay the price"}

    def pick_card(self, kind):
        stock = self.sp["pivot_stock"].get(str(kind), [])
        used = set(self.d["used_cards"])
        fresh = [c for c in stock if c["id"] not in used] or stock
        if not fresh:
            return {"id": f"none-{kind}", "text": f"NEEDS_AUTHORING: no pivot card for kind {kind}", "price": ""}
        key = self.r.draw({str(i): 1 for i in range(len(fresh))}, who="director", context=f"pivot card (kind {kind})")[0]
        c = fresh[int(key)]
        self.d["used_cards"].append(c["id"])
        return c

    def next_unrevealed_clue(self):
        got = {(c["beat"], c["clue"]) for c in self.d["revealed"]}
        for b in self.active_beats():
            for i, cl in enumerate(b["clues"]):
                if (b["id"], i) not in got:
                    return {"beat": b["id"], "clue_index": i, "text": cl.get("text") if isinstance(cl, dict) else cl}
        return None

    def tick_driver_visible(self):
        return self.driver_acts(reason="pivot kind 2", quiet=True)

    def driver_acts(self, reason="", quiet=False):
        dr = self.sp["drivers"][0] if self.sp["drivers"] else None
        if not dr:
            return {"type": "DRIVER_ACTS", "note": "no driver defined"}
        clk = self.g["clocks"].setdefault(dr["id"], {"name": dr.get("name"), "segments": dr["clock"]["segments"], "filled": dr["clock"].get("filled", 0), "acc": 0,
                                                       "on_full": dr["clock"].get("on_full"), "player_cue": dr["clock"].get("player_cue"), "sets_flag": dr["clock"].get("sets_flag")})
        before = clk["filled"]
        clk["filled"] = min(clk["segments"], clk["filled"] + 1)
        res = {"type": "DRIVER_ACTS", "driver": dr["id"], "driver_name": dr.get("name"), "method": dr.get("method"), "clock": f"{clk['filled']}/{clk['segments']}", "reason": reason,
               "ticked": clk["filled"] > before, "player_cue": dr.get("visible_move") or f"{dr.get('name')} makes a visible move."}
        if clk["filled"] >= clk["segments"] and clk.get("sets_flag"):
            self.g["flags"][clk["sets_flag"]] = True
            res["CLOCK_FULL"] = clk.get("on_full")
        self.log("DIRECTOR", actor="director", data={"driver_acts": dr["id"], "reason": reason, "clock": res["clock"]})
        return res

    # ---------------------------------------------------------------- the party's response
    def respond(self, pivot_id, followed):
        for p in self.d["pivots"]:
            if p["id"] == pivot_id:
                p["status"] = "followed" if followed else "ignored"
                if followed:
                    self.d["ignored_streak"] = 0
                    self.d["idle_scenes"] = 0
                    self.d["scene_progress"] = True
                else:
                    self.d["ignored_streak"] += 1
                self.log("DIRECTOR", actor="director", data={"respond": pivot_id, "followed": followed, "streak": self.d["ignored_streak"]})
                price = (p.get("card") or {}).get("price") or "the opportunity passes; the driver's clock does not wait"
                return {"type": "PIVOT_RESPONSE", "pivot": pivot_id, "followed": followed, "price_if_ignored": None if followed else price, "ignored_streak": self.d["ignored_streak"]}
        raise KeyError(f"no pivot {pivot_id}")
