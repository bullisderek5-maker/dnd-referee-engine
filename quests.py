"""quests.py (FB-90): the LAYERED QUEST ARCHITECTURE.  A DM-ONLY quest graph per campaign scope, shaped as a pyramid (peak -> foundations -> long runs and companion arcs -> medium
quests -> quick jobs, with clues and events at the base), plus a PLAYER-SAFE journal.  Modeled on how a big CRPG interlocks its acts, companion quests, camp events and consequence flags.

  <scope dir>/quest_graph.json   DM-ONLY, authored.  nodes + edges + gates + surface rules.  Never edited by play.
  <scope dir>/quest_state.json   the only file `quests` writes: node states, flags, counters, history.  It never touches campaign.json, clocks, HP, encounters or events.

THE ENGINE SUGGESTS, THE PLAYER DECIDES.  `due`, `next`, `why`, `journal`, `check`, `canon` are READ-ONLY.  Only `mark`, `count`, `approve`, `flag`, `sweep` write quest_state.json, and only when the
narrator or the DM says that something actually happened in the fiction.  Nothing here ever resolves a quest by itself, rolls dice, advances time or spends anything.

Node types:  peak, foundation, arc (umbrella of a companion/long thread), quest, job, clue, event, gate.        Tiers:  peak, foundation, long, medium, quick.
Edges (per node):  requires (must be resolved), requires_active (must be underway), unlocks, interleaves_with (weave partners), blocks (mutually exclusive).
States:  hidden -> seeded (a hook exists) -> discoverable (the engine may surface it) -> offered -> active -> branched -> resolved | failed | missed.
Gates (JSON conditions, composable with all / any / not) read ONLY existing engine state: world time and campaign day, place/route/visited, flags, clocks, party level, companions.json bond and
mood, affinity.json measures, presence in party.json, knowledge buckets, loot/items, crew orders, ally bonds, weather, plus the quest file's own flags, counters and node states.
Discoverability: `surface_via` rules (companion conversation, port rumor, found clue, rest event, camp scene, npc meeting, arrival, watch) and `quietness` 0..3:
  0 loud (the engine may point at it any time)   1 natural (best when a surface rule matches)   2 quiet (only when a surface rule matches the scene)   3 whisper (only if the player goes to someone).
Dormant companions: a node whose `companion` is not yet introduced is DORMANT; it is excluded from every output and from the dormant-arc merge until the companion is active.
Hidden-roster arcs live only in packs/<scope>/_dm_only/quest_arcs_dormant.json and merge in when `companion_active` (introduced/enabled).  Owner-approval nodes (a player's own character, e.g. a companion)
never surface until `quests approve <id> --by <owner>`.

usage (CLI wrapper in cli_v2.cmd_quests): quests due|next|why <id>|journal [--dm]|show <id>|mark <id> <state>|count <name> <n>|flag <name>|approve <id> --by X|sweep|check|canon|arc-new <companion> <arc>|status
"""
import copy, json, os, re, time

import scope

SCHEMA = "dnd-quest-graph/1"
TYPES = ("peak", "foundation", "arc", "quest", "job", "clue", "event", "gate")
TIERS = ("peak", "foundation", "long", "medium", "quick")
STATES = ("hidden", "seeded", "discoverable", "offered", "active", "branched", "resolved", "failed", "missed")
LIVE = ("offered", "active", "branched")
DONE = ("resolved", "failed", "missed")
PLAYER_STATES = ("offered", "active", "branched", "resolved", "failed")
PLAYER_WORDS = {"offered": "Heard about", "active": "Under way", "branched": "Under way", "resolved": "Done", "failed": "Went wrong"}
DAY = 86400
MOODS = ["cold", "wary", "neutral", "warm", "glad"]
STATUS_ORDER = ["pool", "drawn", "scheduled", "introduced", "noticed", "engaged", "invested", "promotable", "companion", "lapsed", "left"]
DEFAULT_POLICY = {"max_open_hooks": 3, "max_offered_unanswered": 2, "min_gap_hours": 3.0, "max_new_per_day": 2, "pivot_band_defers": True, "deny_terms": []}
# The 8-step priority ladder `next` respects (the director keeps steps 1-2; quests fill 3-8).  Lower number = surfaces first.
PRIORITY = {1: "a companion pairing crisis (director/resonance owns it)", 2: "a mandatory director pivot or driver move (director owns it)", 3: "a hook already offered whose window is closing",
            4: "a main-plot beat that is due (peak, foundation, main long run)", 5: "a companion arc beat whose gate has opened (woven into a main-plot beat when one is near)",
            6: "a medium quest that fits the place or scene", 7: "a quick job that fits the place", 8: "an ambient clue or quiet event (only when the scene matches)"}
SURFACE_KINDS = ("companion_conversation", "port_rumor", "found_clue", "rest_event", "camp_scene", "npc_meeting", "arrival", "watch", "player_asks")


class QuestError(Exception):
    pass


# ---------------------------------------------------------------- files
ROOT_OVERRIDE = None          # tests may point both files at a throwaway directory


def _base(sid=None):
    if ROOT_OVERRIDE:
        return ROOT_OVERRIDE
    import dice
    s = sid or scope.active()
    return scope.scope_dir(s) if s else dice.data_dir()


def graph_path(sid=None):
    return os.path.join(_base(sid), "quest_graph.json")


def state_path(sid=None):
    return os.path.join(_base(sid), "quest_state.json")


def _rj(p, default=None):
    try:
        with open(p, encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        return default


def exists(sid=None):
    try:
        return os.path.exists(graph_path(sid))
    except Exception:
        return False


def _sid():
    try:
        return scope.active()
    except Exception:
        return None


DORMANT_OVERRIDE = None       # tests


def dormant_path(sid=None):
    if DORMANT_OVERRIDE:
        return DORMANT_OVERRIDE
    s = sid or _sid()
    eng = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(eng, "packs", s or "_none", "_dm_only", "quest_arcs_dormant.json")


def fresh_state():
    return {"schema": 1, "dm_only": True, "nodes": {}, "flags": {}, "counters": {}, "surfaced": [], "log": []}


def load_state(sid=None):
    st = _rj(state_path(sid)) or fresh_state()
    for k, v in fresh_state().items():
        st.setdefault(k, copy.deepcopy(v))
    return st


def save_state(st, sid=None):
    p = state_path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    st["log"] = st["log"][-300:]
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def load_graph(w=None, sid=None):
    """-> graph dict (nodes keyed by id).  Dormant-arc nodes merge in ONLY for companions that are active in `w`; the rest are counted, never listed."""
    g = _rj(graph_path(sid))
    if not g:
        return None
    g.setdefault("policy", {})
    g["policy"] = {**DEFAULT_POLICY, **g["policy"]}
    g["_dormant_hidden"] = 0
    dz = _rj(dormant_path(sid))
    if dz:
        for nid, n in (dz.get("nodes") or {}).items():
            comp = n.get("companion")
            if w is not None and comp and w.companion_active(comp):
                g["nodes"].setdefault(nid, n)
            else:
                g["_dormant_hidden"] += 1
    for nid, n in g["nodes"].items():
        n["id"] = nid
    return g


# ---------------------------------------------------------------- the world snapshot (read-only views of existing engine state)
class World:
    def __init__(self, g=None, st=None, base=None, qs=None):
        self.g = g or {}
        self.st = st or {}
        self.base = base or _base()
        self.qs = qs or fresh_state()
        self._c = {}
        self.t = int(self.g.get("t") or 0)
        camp = (self.st.get("campaign") or {})
        self.pack = camp.get("pack") or {}
        try:
            import clock
            self.day = clock.campaign_day(self.t, self.g)
            self.hour = clock.date_of(self.t)["hour"]
            self.label = clock.date_of(self.t)["label"]
        except Exception:
            self.day, self.hour, self.label = 1, 0, ""
        self.flags = {}
        for src in (camp.get("flags"), self.g.get("flags"), self.pack.get("flags"), self.qs.get("flags")):
            for k, v in (src or {}).items():
                if v:
                    self.flags[k] = v
        self.counters = dict(self.qs.get("counters") or {})
        cl = {}
        for src in (self.pack.get("clocks"), self.g.get("clocks")):
            for k, v in (src or {}).items():
                cl[k] = v.get("filled", 0) if isinstance(v, dict) else v
        self.clocks = cl

    def j(self, name):
        if name not in self._c:
            self._c[name] = _rj(os.path.join(self.base, name), {})
        return self._c[name]

    # companions
    def comp_state(self, cid):
        cm = self.j("companions.json") or {}
        s = (cm.get("state") or {}).get(cid)
        if s is None:
            s = (((cm.get("permanent") or {}).get(cid)) or {}).get("state")
        return s

    def permanent(self, cid):
        return cid in ((self.j("companions.json") or {}).get("permanent") or {})

    def party_ids(self):
        pj = self.j("party.json") or {}
        return set((pj.get("members") or {}).keys()) | {str(m.get("sys_id")) for m in (pj.get("members") or {}).values() if m.get("sys_id")}

    def is_pc(self, cid):
        m = ((self.j("party.json") or {}).get("members") or {})
        for k, v in m.items():
            if cid in (k, v.get("sys_id")):
                return v.get("kind") == "pc"
        return False

    def companion_active(self, cid):
        """Introduced in play (or a party member / permanent).  Pool, drawn and scheduled candidates are DORMANT."""
        if cid in self.party_ids() or self.permanent(cid):
            return True
        s = self.comp_state(cid)
        if s is None:
            aff = (self.j("affinity.json") or {}).get("companions", {}).get(cid)
            return bool(aff and (aff.get("enabled") or (aff.get("tracking") and not aff.get("hidden"))))
        stat = s.get("status", "pool")
        return stat in STATUS_ORDER and STATUS_ORDER.index(stat) >= STATUS_ORDER.index("introduced") and stat not in ("lapsed", "left")

    def bond(self, cid):
        s = self.comp_state(cid)
        return None if s is None else int(s.get("bond", 0))

    def mood_idx(self, cid):
        s = self.comp_state(cid)
        if s is not None and s.get("mood") is not None:
            return max(0, min(4, int(s["mood"]) + 2))
        return None

    def affinity_measure(self, cid, measure):
        c = ((self.j("affinity.json") or {}).get("companions") or {}).get(cid)
        if not c or c.get("hidden") and not c.get("tracking"):
            return None
        return (c.get("measures") or {}).get(measure)

    def place_text(self):
        parts = [self.g.get("place"), self.g.get("location"), self.g.get("region")]
        r = self.g.get("route")
        if r:
            parts.append(json.dumps(r) if not isinstance(r, str) else r)
        parts += list(self.pack.get("visited") or [])[-1:]
        return " ".join(str(p) for p in parts if p).lower()

    def weather(self):
        try:
            return str(((self.g.get("weather") or {}).get("today") or {}).get("state") or "").lower()
        except Exception:
            return ""

    def level(self):
        return self.g.get("party_level")

    def items_text(self):
        loot = ((self.st.get("campaign") or {}).get("loot")) or []
        return json.dumps(loot).lower()

    def knowledge(self, who, topic):
        b = (((self.j("knowledge.json") or {}).get("buckets") or {}).get(who) or {}).get("topics") or []
        for t in b:
            if t.get("id") == topic and (t.get("status") in ("known", "revealed", "learned") or t.get("revealed")):
                return True
        return bool(self.flags.get(f"knows:{who}:{topic}"))


# ---------------------------------------------------------------- gates
def _cmp_why(ok, text):
    return (bool(ok), text)


def ev(cond, w, qs, graph=None, depth=0):
    """-> (ok, why).  Never raises: unknown or missing data is False with the reason."""
    try:
        return _ev(cond, w, qs, graph, depth)
    except Exception as e:
        return (False, f"gate error: {e}")


def _ev(cond, w, qs, graph, depth):
    if cond in (None, {}, True):
        return (True, "no gate")
    if cond is False:
        return (False, "closed")
    if isinstance(cond, list):
        cond = {"all": cond}
    if len(cond) != 1:
        return _ev({"all": [{k: v} for k, v in cond.items()]}, w, qs, graph, depth)
    (k, v), = cond.items()
    if k in ("all", "any"):
        res = [ev(c, w, qs, graph, depth + 1) for c in v]
        ok = all(r[0] for r in res) if k == "all" else any(r[0] for r in res)
        fails = [r[1] for r in res if not r[0]]
        return (ok, "ok" if ok else ((" AND ".join(fails)) if k == "all" else ("none of: " + "; ".join(fails))))
    if k == "not":
        ok, why = ev(v, w, qs, graph, depth + 1)
        return (not ok, f"not({why})")
    if k == "day_min":
        return _cmp_why(w.day >= v, f"campaign day {w.day} (needs >= {v})")
    if k == "day_max":
        return _cmp_why(w.day <= v, f"campaign day {w.day} (needs <= {v})")
    if k == "t_min":
        return _cmp_why(w.t >= v, f"world time {w.t} (needs >= {v})")
    if k == "hour":
        a, b = v
        ok = (a <= w.hour < b) if a <= b else (w.hour >= a or w.hour < b)
        return _cmp_why(ok, f"hour {w.hour} (needs {a}-{b})")
    if k == "flag":
        names = [v] if isinstance(v, str) else list(v)
        miss = [n for n in names if not w.flags.get(n)]
        return _cmp_why(not miss, "flag set" if not miss else f"flag not set: {', '.join(miss)}")
    if k == "flag_off":
        names = [v] if isinstance(v, str) else list(v)
        on = [n for n in names if w.flags.get(n)]
        return _cmp_why(not on, "flag clear" if not on else f"flag is set: {', '.join(on)}")
    if k == "counter":
        have = int(w.counters.get(v["name"], 0))
        return _cmp_why(have >= v.get("min", 1) and have <= v.get("max", 10 ** 9), f"counter {v['name']} = {have} (needs {v.get('min', 1)}..{v.get('max', 'inf')})")
    if k == "place":
        subs = [v] if isinstance(v, str) else list(v)
        txt = w.place_text()
        return _cmp_why(any(s.lower() in txt for s in subs), f"place {txt or '(unknown)'!r} (needs {subs})")
    if k == "visited":
        subs = [v] if isinstance(v, str) else list(v)
        vis = [str(x).lower() for x in (w.pack.get("visited") or [])]
        return _cmp_why(any(s.lower() in x for s in subs for x in vis), f"visited {vis or 'nothing yet'} (needs {subs})")
    if k == "not_visited":
        subs = [v] if isinstance(v, str) else list(v)
        vis = [str(x).lower() for x in (w.pack.get("visited") or [])]
        return _cmp_why(not any(s.lower() in x for s in subs for x in vis), f"not yet visited {subs}")
    if k == "region":
        return _cmp_why(str(w.g.get("region") or "").lower() == str(v).lower(), f"region {w.g.get('region')!r} (needs {v})")
    if k == "level":
        lv = w.level()
        return _cmp_why(lv is not None and lv >= v.get("min", 0) and lv <= v.get("max", 99), f"party level {lv} (needs {v})")
    if k == "bond":
        b = w.bond(v["who"])
        return _cmp_why(b is not None and b >= v["min"], f"{v['who']} bond {b} (needs >= {v['min']})")
    if k == "mood":
        mi = w.mood_idx(v["who"])
        need = MOODS.index(v["at_least"]) if isinstance(v["at_least"], str) else int(v["at_least"])
        return _cmp_why(mi is not None and mi >= need, f"{v['who']} mood {MOODS[mi] if mi is not None else 'unknown'} (needs >= {MOODS[need]})")
    if k == "affinity":
        m = w.affinity_measure(v["who"], v["measure"])
        return _cmp_why(m is not None and m >= v["min"], f"{v['who']} {v['measure']} {m} (needs >= {v['min']})")
    if k == "companion_active":
        return _cmp_why(w.companion_active(v), f"{v} {'is' if w.companion_active(v) else 'is not'} introduced")
    if k == "present":
        ids = [v] if isinstance(v, str) else list(v)
        pr = w.party_ids()
        return _cmp_why(all(i in pr for i in ids), f"present {sorted(i for i in ids if i in pr)} of {ids}")
    if k == "absent":
        return _cmp_why(v not in w.party_ids(), f"{v} {'is not' if v not in w.party_ids() else 'is'} with the party")
    if k == "knowledge":
        return _cmp_why(w.knowledge(v["who"], v["topic"]), f"{v['who']} knows {v['topic']}?")
    if k == "item":
        subs = [v] if isinstance(v, str) else list(v)
        txt = w.items_text()
        return _cmp_why(any(s.lower() in txt for s in subs) or any(w.flags.get("item:" + s.lower()) for s in subs), f"item {subs}")
    if k == "crew_order":
        orders = (w.j("crew_orders.json") or {}).get("orders") or []
        for o in orders:
            if v.get("kind") and o.get("kind") != v["kind"]:
                continue
            if v.get("who") and v["who"] not in (o.get("who") or []):
                continue
            if v.get("text") and v["text"].lower() not in (o.get("text") or "").lower():
                continue
            if v.get("status") and o.get("status") != v["status"]:
                continue
            return (True, f"crew order {v} found")
        return (False, f"no crew order matching {v}")
    if k == "ally":
        a = ((w.j("allies.json") or {}).get("allies") or {}).get(v["id"])
        return _cmp_why(a is not None and a.get("status") != "dead" and a.get("bond", 0) >= v.get("bond_min", 1), f"ally {v['id']} bond {a.get('bond') if a else None} (needs >= {v.get('bond_min', 1)})")
    if k == "weather":
        ws = [v] if isinstance(v, str) else list(v)
        return _cmp_why(w.weather() in [x.lower() for x in ws], f"weather {w.weather() or 'unknown'} (needs {ws})")
    if k == "clock":
        have = w.clocks.get(v["id"], 0) or 0
        return _cmp_why(have >= v.get("min", 1) and have <= v.get("max", 10 ** 9), f"clock {v['id']} = {have} (needs {v.get('min', 1)}..{v.get('max', 'inf')})")
    if k == "node":
        states = v.get("states") or [v.get("state", "resolved")]
        cur = qs["nodes"].get(v["id"], {}).get("state", "hidden")
        return _cmp_why(cur in states, f"node {v['id']} is {cur} (needs {states})")
    if k == "choice":
        got = qs["nodes"].get(v["node"], {}).get("choice")
        return _cmp_why(got == v["option"], f"choice at {v['node']} is {got} (needs {v['option']})")
    if k == "hours_since":
        e = qs["nodes"].get(v["id"], {})
        t0 = e.get("since_t") if e.get("state") == v.get("state", "resolved") else None
        return _cmp_why(t0 is not None and (w.t - t0) / 3600.0 >= v["hours"], f"{v['id']} {v.get('state', 'resolved')}: " + (f"{(w.t - t0) / 3600.0:.1f}h ago" if t0 is not None else "not yet") + f" (needs >= {v['hours']}h since)")
    if k == "days_since":
        e = qs["nodes"].get(v["id"], {})
        t0 = e.get("since_t") if e.get("state") == v.get("state", "resolved") else None
        return _cmp_why(t0 is not None and (w.t - t0) / DAY >= v["days"], f"{v['id']} {v.get('state', 'resolved')}: " + (f"{(w.t - t0) / DAY:.1f}d ago" if t0 is not None else "not yet") + f" (needs >= {v['days']}d since)")
    return (False, f"unknown gate kind {k!r}")


def first_failing(cond, w, qs):
    """Human text of what still blocks a gate (the first failing leaf)."""
    ok, why = ev(cond, w, qs)
    return None if ok else why


# ---------------------------------------------------------------- effective state
def stored_state(qs, nid):
    return (qs["nodes"].get(nid) or {}).get("state", "hidden")


def _requires_met(n, qs):
    return all(stored_state(qs, r) == "resolved" for r in n.get("requires", []))


def _requires_active(n, qs):
    return all(stored_state(qs, r) in LIVE + ("resolved",) for r in n.get("requires_active", []))


def _seed_ok(n, w, qs, graph):
    if "seed_when" in n:
        return ev(n["seed_when"], w, qs, graph)[0]
    reqs = list(n.get("requires", [])) + list(n.get("requires_active", []))
    return all(stored_state(qs, r) in LIVE + ("resolved",) for r in reqs)


def blocked_by(n, qs, graph):
    """-> (live_blocker, done_blocker) node ids that exclude this one."""
    live = done = None
    for oid, o in graph["nodes"].items():
        if n["id"] in o.get("blocks", []) or oid in n.get("blocked_by", []):
            s = stored_state(qs, oid)
            if s in LIVE:
                live = live or oid
            elif s == "resolved":
                done = done or oid
    return live, done


def dormant(n, w):
    c = n.get("companion")
    return bool(c) and not w.companion_active(c)


def effective(graph, qs, w, nid):
    n = graph["nodes"][nid]
    s = stored_state(qs, nid)
    if dormant(n, w):
        return "dormant"
    if s != "hidden":
        return s
    live, done = blocked_by(n, qs, graph)
    if done:
        return "missed"
    if live:
        return "hidden"
    if not _seed_ok(n, w, qs, graph):
        return "hidden"
    if not (_requires_met(n, qs) and _requires_active(n, qs)):
        return "seeded"
    if not ev(n.get("gate"), w, qs, graph)[0]:
        return "seeded"
    if n.get("owner_approval") and not (qs["nodes"].get(nid) or {}).get("approved_by"):
        return "seeded"
    return "discoverable"


def all_effective(graph, qs, w):
    return {nid: effective(graph, qs, w, nid) for nid in graph["nodes"]}


# ---------------------------------------------------------------- surfacing
def ctx_from(args):
    c = {}
    for k in ("talking", "at", "scene", "met", "found"):
        v = getattr(args, k, None) if not isinstance(args, dict) else args.get(k)
        if v:
            c[k] = str(v).lower()
    if (getattr(args, "asked", False) if not isinstance(args, dict) else args.get("asked")):
        c["asked"] = True
    return c


def via_match(n, ctx):
    """First surface_via rule that the scene context satisfies, or None."""
    for v in n.get("surface_via", []):
        kind = v.get("kind")
        if kind == "companion_conversation" and ctx.get("talking") == v.get("who", "").lower():
            return v
        if kind == "npc_meeting" and ctx.get("met") == v.get("npc", "").lower():
            return v
        if kind == "port_rumor" and (ctx.get("scene") == "port" or "port" in ctx.get("at", "")) and (not v.get("place") or v["place"].lower() in ctx.get("at", "port")):
            return v
        if kind == "arrival" and v.get("place", "").lower() and v["place"].lower() in ctx.get("at", ""):
            return v
        if kind == "found_clue" and ctx.get("found") and (not v.get("clue") or v["clue"].lower() == ctx["found"]):
            return v
        if kind == "rest_event" and ctx.get("scene") in ("rest", "camp_rest"):
            return v
        if kind == "camp_scene" and ctx.get("scene") in ("camp", "rest"):
            return v
        if kind == "watch" and ctx.get("scene") in ("watch", "sailing_night"):
            return v
        if kind == "player_asks" and ctx.get("asked"):
            return v
    return None


def _step_of(n):
    if n.get("step"):
        return int(n["step"])
    if n.get("main") and n.get("tier") in ("peak", "foundation", "long", "medium"):
        return 4
    if n.get("companion") or n.get("arc"):
        return 5
    tier = n.get("tier")
    if n.get("type") in ("clue", "event"):
        return 8
    return {"medium": 6, "quick": 7, "long": 5, "foundation": 4, "peak": 4}.get(tier, 8)


def _counts_as_open(n):
    return n.get("type") in ("quest", "job", "arc", "event", "clue") and not n.get("ambient") and n.get("tier") in ("long", "medium", "quick")


def open_hooks(graph, qs, w):
    out = []
    for nid, n in graph["nodes"].items():
        if dormant(n, w):
            continue
        if stored_state(qs, nid) in LIVE and _counts_as_open(n) and n.get("type") != "arc":
            out.append(nid)
    return out


def _director_notes(w):
    """Read-only look at the director's own priorities (steps 1 and 2)."""
    notes = {"pairing_crisis": False, "pivot_due": False, "drift": None}
    try:
        d = w.g.get("director") or {}
        val = d.get("last_drift")
        notes["drift"] = val
        th = {"pivot": 8, "driver": 12}
        if val is not None and val >= th["pivot"]:
            notes["pivot_due"] = True
    except Exception:
        pass
    try:
        import resonance as _rz
        items = _rz.director_hook() or []
        notes["pairing_crisis"] = any("crisis" in json.dumps(i).lower() for i in items)
    except Exception:
        pass
    return notes


def due(graph, qs, w, ctx=None, limit=3):
    """READ-ONLY.  -> {open, lapsing, recommend, alternates, quiet, owner_hooks, hold, notes}."""
    ctx = ctx or {}
    pol = graph["policy"]
    eff = all_effective(graph, qs, w)
    nodes = graph["nodes"]
    opened = open_hooks(graph, qs, w)
    lapsing = []
    for nid in opened:
        n = nodes[nid]
        e = qs["nodes"].get(nid, {})
        if n.get("expires_hours") and stored_state(qs, nid) == "offered" and e.get("since_t") is not None:
            left = n["expires_hours"] - (w.t - e["since_t"]) / 3600.0
            if left <= 0:
                lapsing.append({"id": nid, "title": n.get("title"), "status": "lapsed", "hint": "the window has closed: `quests mark %s missed` or extend it in the fiction" % nid})
            elif left <= 24:
                lapsing.append({"id": nid, "title": n.get("title"), "status": "closing", "hours_left": round(left, 1)})
    dnote = _director_notes(w)
    hold = None
    if ctx.get("scene") == "combat":
        hold = "combat: no new hooks during a fight"
    elif dnote["pairing_crisis"]:
        hold = "step 1: a companion pairing crisis is the director's top priority; do not stack a quest hook on it"
    elif pol.get("pivot_band_defers") and dnote["pivot_due"]:
        hold = "step 2: a director pivot or driver move is due; let its carrier deliver it, and only use a hook that rides the same carrier"
    recent = [t for t in qs.get("surfaced", []) if w.t - t < DAY]
    if hold is None and len(recent) >= pol["max_new_per_day"]:
        hold = f"pacing: {len(recent)} hooks already surfaced in the last 24 game hours (cap {pol['max_new_per_day']})"
    if hold is None and qs.get("surfaced") and (w.t - max(qs["surfaced"])) / 3600.0 < pol["min_gap_hours"]:
        hold = f"pacing: the last hook surfaced {round((w.t - max(qs['surfaced'])) / 3600.0, 1)} game hours ago (min gap {pol['min_gap_hours']}h)"
    pending = [nid for nid in opened if stored_state(qs, nid) == "offered"]
    if hold is None and len(pending) >= pol["max_offered_unanswered"]:
        hold = f"pacing: {len(pending)} offered hooks are still unanswered ({', '.join(pending)}); let the player pick one up or let one lapse"
    full = len(opened) >= pol["max_open_hooks"]
    arcs_busy = {nodes[i].get("arc") for i in opened if nodes[i].get("arc")}
    main_live = [nid for nid, n in nodes.items() if n.get("main") and (eff.get(nid) in LIVE or eff.get(nid) == "discoverable") and n.get("tier") in ("long", "medium")]
    cands, quiet, owner = [], [], []
    for nid, n in nodes.items():
        e = eff[nid]
        if e != "discoverable" or n.get("type") in ("peak", "foundation", "gate", "arc") or n.get("structural"):
            continue
        if n.get("owner_approval") and not (qs["nodes"].get(nid) or {}).get("approved_by"):
            continue
        if n.get("arc") and n["arc"] in arcs_busy and not n.get("main") and not n.get("parallel"):
            continue                                           # one beat of an arc open at a time
        q = int(n.get("quietness", 1))
        via = via_match(n, ctx)
        if q >= 2 and not via:
            quiet.append({"id": nid, "title": n.get("title"), "quietness": q, "only_if": n.get("surface_via", [])})
            continue
        if q >= 3 and not (ctx.get("talking") or ctx.get("met") or ctx.get("asked") or ctx.get("found")):
            quiet.append({"id": nid, "title": n.get("title"), "quietness": q, "only_if": n.get("surface_via", [])})
            continue
        step = _step_of(n)
        score = (9 - step) * 10
        notes = [f"step {step}: {PRIORITY[step]}"]
        if via:
            score += 45 if via.get("kind") in ("companion_conversation", "npc_meeting", "player_asks") else 25; notes.append(f"scene matches surface rule {via.get('kind')} (the player is already there)")
        weave = [m for m in n.get("interleaves_with", []) if eff.get(m) in LIVE + ("discoverable",)]
        if weave and step >= 5:
            score += 8; notes.append("weave into: " + ", ".join(weave))
        score -= 2 * q
        if n.get("expires_hours"):
            score += 4
        if full and step > 4:
            score -= 100
        cands.append({"id": nid, "title": n.get("title"), "type": n.get("type"), "tier": n.get("tier"), "step": step, "score": score, "quietness": q, "via": via, "weave_into": weave,
                      "player_offer": n.get("player_offer"), "notes": notes})
    for nid, n in nodes.items():
        if n.get("owner_approval") and not (qs["nodes"].get(nid) or {}).get("approved_by") and eff.get(nid) in ("seeded", "discoverable") and not dormant(n, w):
            owner.append({"id": nid, "title": n.get("title"), "owner": n.get("owner_approval"), "note": "NOT surfaced: awaiting the owner's approval (`quests approve %s --by <owner>`)" % nid})
    cands.sort(key=lambda c: (-c["score"], c["id"]))
    viable = [c for c in cands if c["score"] > -50]
    rec = None
    if viable and not hold:
        rec = viable[0]
    elif viable and hold and viable[0]["step"] <= 3:
        rec = viable[0]
    elif viable and full and viable[0]["step"] <= 4:
        rec = viable[0]
    reasons = []
    if full and not rec:
        reasons.append(f"pacing: {len(opened)} open hooks (cap {pol['max_open_hooks']}); resolve, drop or park one before adding another")
    return {"open": [{"id": i, "title": nodes[i].get("title"), "state": stored_state(qs, i)} for i in opened], "lapsing": lapsing, "recommend": rec,
            "alternates": [c for c in viable if rec is None or c["id"] != rec["id"]][:limit], "quiet": quiet, "owner_hooks": owner, "hold": hold or (reasons[0] if reasons else None),
            "director": dnote, "ladder": PRIORITY, "context": ctx}


def why(graph, qs, w, nid, ctx=None):
    if nid not in graph["nodes"]:
        raise QuestError(f"no quest node {nid!r}")
    n = graph["nodes"][nid]
    eff = effective(graph, qs, w, nid)
    ctx = ctx or {}
    gate_ok, gate_why = ev(n.get("gate"), w, qs, graph)
    seed_ok = _seed_ok(n, w, qs, graph)
    seed_why = ev(n.get("seed_when"), w, qs, graph)[1] if "seed_when" in n else ("prior steps underway" if seed_ok else "waiting on: " + ", ".join(list(n.get("requires", [])) + list(n.get("requires_active", []))))
    live, done = blocked_by(n, qs, graph)
    miss_req = [r for r in n.get("requires", []) if stored_state(qs, r) != "resolved"]
    miss_act = [r for r in n.get("requires_active", []) if stored_state(qs, r) not in LIVE + ("resolved",)]
    d = {"id": nid, "title": n.get("title"), "type": n.get("type"), "tier": n.get("tier"), "stored": stored_state(qs, nid), "effective": eff, "companion": n.get("companion"), "arc": n.get("arc"),
         "quietness": n.get("quietness", 1), "step": _step_of(n), "seed": {"ok": seed_ok, "why": seed_why}, "gate": {"ok": gate_ok, "why": gate_why}, "requires_unmet": miss_req, "requires_active_unmet": miss_act,
         "blocked_by_live": live, "blocked_by_done": done, "surface_via": n.get("surface_via", []), "would_surface_now": bool(via_match(n, ctx)) if ctx else None, "unlocks": n.get("unlocks", []),
         "interleaves_with": n.get("interleaves_with", []), "blocks": n.get("blocks", []), "owner_approval": n.get("owner_approval"), "approved": bool((qs["nodes"].get(nid) or {}).get("approved_by")),
         "dm_text": n.get("dm_text")}
    waiting = []
    if eff == "dormant":
        waiting.append(f"companion {n.get('companion')} is not introduced (dormant: stays hidden until introduced or `affinity enable`)")
    if live:
        waiting.append(f"excluded while {live} is underway")
    if done:
        waiting.append(f"closed because {done} was resolved")
    if miss_req:
        waiting.append("needs resolved: " + ", ".join(miss_req))
    if miss_act:
        waiting.append("needs underway: " + ", ".join(miss_act))
    if not gate_ok:
        waiting.append("gate: " + gate_why)
    if n.get("owner_approval") and not d["approved"]:
        waiting.append("awaiting the owner's approval")
    d["waiting_on"] = waiting
    return d


# ---------------------------------------------------------------- writes (quest_state.json only)
TRANSITIONS = {"hidden": ("offered", "active", "missed"), "seeded": ("offered", "active", "missed"), "discoverable": ("offered", "active", "missed"), "offered": ("active", "missed", "failed", "resolved"),
               "active": ("branched", "resolved", "failed", "missed"), "branched": ("resolved", "failed"), "resolved": (), "failed": (), "missed": ("offered",)}


def _hist(qs, nid, text, t, label=""):
    qs["nodes"].setdefault(nid, {}).setdefault("history", []).append({"t": t, "label": label, "text": text})
    qs["log"].append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "id": nid, "text": text})


def mark(graph, qs, w, nid, state, note="", player_note="", choice=None, force=False):
    """Record that something happened in the fiction.  Returns {changed, opened, closed, engine_hints, companion_change}."""
    if nid not in graph["nodes"]:
        raise QuestError(f"no quest node {nid!r}")
    if state not in STATES:
        raise QuestError(f"state must be one of {STATES}")
    n = graph["nodes"][nid]
    if dormant(n, w) and not force:
        raise QuestError(f"{nid} belongs to a dormant companion ({n.get('companion')}); introduce or enable them first")
    if n.get("owner_approval") and not (qs["nodes"].get(nid) or {}).get("approved_by") and state in ("offered", "active") and not force:
        raise QuestError(f"{nid} needs its owner's approval first (`quests approve {nid} --by {n['owner_approval']}`)")
    cur = stored_state(qs, nid)
    eff = effective(graph, qs, w, nid)
    if cur == state:
        raise QuestError(f"{nid} is already {state}")
    if state not in TRANSITIONS.get(cur, ()) and not force:
        raise QuestError(f"{nid}: {cur} -> {state} is not a normal step (allowed: {TRANSITIONS.get(cur)}); add --force to override (logged)")
    if state in ("offered", "active") and eff in ("hidden", "seeded") and not force and cur == "hidden" and not (qs["nodes"].get(nid) or {}).get("force_ok"):
        raise QuestError(f"{nid} is {eff}, not discoverable yet ({'; '.join(why(graph, qs, w, nid)['waiting_on'])}); add --force if the fiction already got there (logged)")
    opts = {o["id"]: o for o in (n.get("choice") or {}).get("options", [])}
    if choice and choice not in opts:
        raise QuestError(f"{nid} has no choice option {choice!r} (options: {sorted(opts)})")
    before = all_effective(graph, qs, w)
    e = qs["nodes"].setdefault(nid, {})
    e["state"], e["since_t"] = state, w.t
    if state in ("offered", "active", "branched", "resolved", "failed"):
        e["discovered"] = True
    if state == "offered":
        qs["surfaced"] = (qs.get("surfaced", []) + [w.t])[-60:]
        e["offered_t"] = w.t
    if player_note:
        e.setdefault("player_notes", []).append(player_note)
    hints, change = [], None
    sets = {}
    if choice:
        e["choice"] = choice
        sets.update(opts[choice].get("sets_flags") or {})
        for c, dlt in (opts[choice].get("counters") or {}).items():
            qs["counters"][c] = qs["counters"].get(c, 0) + dlt
        if opts[choice].get("hint"):
            hints.append(opts[choice]["hint"])
    if state in ("resolved", "failed") and n.get("resolve"):
        r = n["resolve"]
        if state == "resolved":
            sets.update(r.get("sets_flags") or {})
            for c, dlt in (r.get("counters") or {}).items():
                qs["counters"][c] = qs["counters"].get(c, 0) + dlt
            change = r.get("companion_change")
            hints += r.get("engine_hints", [])
        else:
            sets.update(r.get("fail_flags") or {})
    for f, v in sets.items():
        qs["flags"][f] = v
    _hist(qs, nid, f"{cur} -> {state}" + (f" [{choice}]" if choice else "") + (f": {note}" if note else ""), w.t, w.label)
    # umbrella arcs follow their beats
    if n.get("arc") and n["arc"] in graph["nodes"]:
        um = graph["nodes"][n["arc"]]
        us = stored_state(qs, n["arc"])
        if state in ("offered", "active") and us in ("hidden",):
            qs["nodes"].setdefault(n["arc"], {}).update(state="active", since_t=w.t, discovered=True)
            _hist(qs, n["arc"], "arc begins", w.t, w.label)
        if state == "resolved" and (n.get("final") or um.get("completes_when") == nid):
            qs["nodes"].setdefault(n["arc"], {}).update(state="resolved", since_t=w.t, discovered=True)
            _hist(qs, n["arc"], "arc complete", w.t, w.label)
    w.qs = qs
    w.flags = {**w.flags, **{k: v for k, v in qs["flags"].items() if v}}
    w.counters = dict(qs["counters"])
    auto = _auto_gates(graph, qs, w)
    after = all_effective(graph, qs, w)
    opened = [i for i in after if after[i] in ("seeded", "discoverable") and before.get(i) in ("hidden", "seeded", "missed") and after[i] != before.get(i)]
    closed = [i for i in after if after[i] == "missed" and before.get(i) != "missed"]
    return {"id": nid, "from": cur, "to": state, "choice": choice, "flags_set": sets, "opened": opened, "closed": closed, "gates_opened": auto, "engine_hints": hints, "companion_change_dm_only": change}


def _auto_gates(graph, qs, w):
    """A gate (or an auto_resolve foundation) opens by itself the moment everything it needs is resolved and its condition holds.  This is the ONLY automatic state change, and it only
    ever opens a door (a structural node); it never completes a quest, never touches the game state and is logged."""
    opened = []
    changed = True
    while changed:
        changed = False
        for nid, n in graph["nodes"].items():
            if not (n.get("type") == "gate" or n.get("auto_resolve")) or stored_state(qs, nid) != "hidden" or dormant(n, w):
                continue
            if not _requires_met(n, qs) or not ev(n.get("gate"), w, qs, graph)[0]:
                continue
            e = qs["nodes"].setdefault(nid, {})
            e["state"], e["since_t"] = "resolved", w.t
            for f, v in (n.get("resolve") or {}).get("sets_flags", {}).items():
                qs["flags"][f] = v
            w.flags = {**w.flags, **{k: v for k, v in qs["flags"].items() if v}}
            _hist(qs, nid, "gate opened (requirements met)", w.t, w.label)
            opened.append(nid)
            changed = True
    return opened


def sweep(graph, qs, w):
    """Persist lapses: offered hooks past their window become `missed` (explicit, logged)."""
    out = []
    for nid, n in graph["nodes"].items():
        e = qs["nodes"].get(nid, {})
        if stored_state(qs, nid) == "offered" and n.get("expires_hours") and e.get("since_t") is not None and (w.t - e["since_t"]) / 3600.0 > n["expires_hours"]:
            e["state"], e["since_t"] = "missed", w.t
            _hist(qs, nid, "offered -> missed (window closed)", w.t, w.label)
            out.append(nid)
    return out


def approve(graph, qs, w, nid, by):
    n = graph["nodes"].get(nid)
    if not n:
        raise QuestError(f"no quest node {nid!r}")
    owner = n.get("owner_approval")
    if not owner:
        raise QuestError(f"{nid} does not need an approval")
    if by.lower() != str(owner).lower():
        raise QuestError(f"{nid} can only be approved by its owner ({owner}), not {by!r}")
    qs["nodes"].setdefault(nid, {})["approved_by"] = by.lower()
    _hist(qs, nid, f"approved by {by}", w.t, w.label)
    return {"id": nid, "approved_by": by.lower()}


# ---------------------------------------------------------------- views
def deny_terms(graph, w):
    terms = set(t.lower() for t in graph["policy"].get("deny_terms", []))
    cm = w.j("companions.json") or {}
    for cid, p in (cm.get("pool") or {}).items():
        if not w.companion_active(cid):
            terms.add(cid.lower())
            for nm in (p.get("name"), (p.get("build") or {}).get("name")):
                if nm:
                    nm = re.sub(r"\s*\(provisional\)", "", nm).strip()
                    terms.add(nm.lower())
                    for q in re.findall(r"'([^']+)'", nm):
                        terms.add(q.lower())
                    words = [x for x in re.split(r"[\s']+", nm) if x]
                    if len(words) <= 3:
                        terms.update(x.lower() for x in (words[0], words[-1]) if len(x) > 3)
    aff = (w.j("affinity.json") or {}).get("companions") or {}
    for cid, c in aff.items():
        if c.get("hidden") and not c.get("tracking") and not w.companion_active(cid):
            terms.add(cid.lower())
            if c.get("name"):
                terms.add(c["name"].lower())
    terms.discard("")
    return sorted(terms, key=len, reverse=True)


def scrub(text, terms):
    hits = 0
    out = text or ""
    for t in terms:
        if len(t) < 3:
            continue
        pat = re.compile(r"\b" + re.escape(t) + r"\b", re.I)
        if pat.search(out):
            hits += 1
            out = pat.sub("[withheld]", out)
    return out, hits


def journal(graph, qs, w, dm=False):
    """Player-safe journal: ONLY nodes the narrator has offered/started/finished (stored state), with authored player text.  `dm=True` shows the whole graph with gates."""
    terms = deny_terms(graph, w)
    nodes = graph["nodes"]
    if not dm:
        groups = {"Under way": [], "Heard about": [], "Done": [], "Went wrong": []}
        scrubbed = 0
        for nid, n in nodes.items():
            e = qs["nodes"].get(nid) or {}
            s = e.get("state", "hidden")
            if s not in PLAYER_STATES or not e.get("discovered") or dormant(n, w) or n.get("journal") is False or n.get("type") == "arc" or n.get("type") in ("arc", "foundation", "gate", "peak") and not n.get("player_title"):
                continue
            title, a = scrub(n.get("player_title") or "", terms)
            summ, b = scrub(n.get("player_summary") or "", terms)
            notes = []
            for pn in e.get("player_notes", []):
                x, c = scrub(pn, terms)
                notes.append(x)
                scrubbed += c
            if s in ("resolved",) and n.get("player_done"):
                x, c = scrub(n["player_done"], terms); notes.append(x); scrubbed += c
            scrubbed += a + b
            if not title:
                continue
            groups[PLAYER_WORDS[s]].append({"title": title, "what_you_know": summ, "notes": notes})
        lines = []
        for head, items in groups.items():
            if not items:
                continue
            lines.append(head)
            for it in items:
                lines.append(f"  - {it['title']}: {it['what_you_know']}".rstrip(": "))
                for nt in it["notes"]:
                    lines.append(f"      {nt}")
        return {"text": "\n".join(lines) if lines else "Nothing in the journal yet.", "groups": groups, "count": sum(len(v) for v in groups.values()), "_scrubbed": scrubbed}
    eff = all_effective(graph, qs, w)
    rows = []
    for tier in TIERS:
        for nid, n in nodes.items():
            if n.get("tier") != tier:
                continue
            e = eff[nid]
            if e == "dormant":
                continue
            rows.append({"id": nid, "tier": tier, "type": n.get("type"), "title": n.get("title"), "state": e, "stored": stored_state(qs, nid), "companion": n.get("companion"), "arc": n.get("arc"),
                         "quietness": n.get("quietness", 1), "gate": gate_text(n.get("gate")), "requires": n.get("requires", []) + n.get("requires_active", []), "unlocks": n.get("unlocks", []),
                         "interleaves_with": n.get("interleaves_with", []), "blocks": n.get("blocks", [])})
    return {"rows": rows, "dormant_hidden": graph.get("_dormant_hidden", 0), "counters": qs["counters"], "flags": qs["flags"]}


def gate_text(c):
    if not c:
        return "open"
    if isinstance(c, list):
        c = {"all": c}
    if len(c) > 1:
        c = {"all": [{k: v} for k, v in c.items()]}
    (k, v), = c.items()
    if k in ("all", "any"):
        return "(" + (" AND " if k == "all" else " OR ").join(gate_text(x) for x in v) + ")"
    if k == "not":
        return "NOT " + gate_text(v)
    if isinstance(v, dict):
        return k + "(" + ", ".join(f"{a}={b}" for a, b in v.items()) + ")"
    return f"{k}({v})"


def validate(graph, w=None):
    """Structural problems with a graph (also run by tests)."""
    probs = []
    nodes = graph.get("nodes", {})
    for nid, n in nodes.items():
        if n.get("type") not in TYPES:
            probs.append(f"{nid}: type {n.get('type')!r} not in {TYPES}")
        if n.get("tier") not in TIERS:
            probs.append(f"{nid}: tier {n.get('tier')!r} not in {TIERS}")
        for k in ("requires", "requires_active", "unlocks", "interleaves_with", "blocks"):
            for r in n.get(k, []):
                if r not in nodes:
                    probs.append(f"{nid}: {k} -> unknown node {r}")
        if n.get("arc") and n["arc"] not in nodes:
            probs.append(f"{nid}: arc {n['arc']} is not a node")
        if n.get("type") not in ("foundation", "gate", "arc") and n.get("tier") in ("quick", "medium", "long") and not n.get("player_title"):
            if n.get("journal") is not False:
                probs.append(f"{nid}: no player_title (it could never appear in the journal; set journal:false if intentional)")
        if n.get("surface_via"):
            for v in n["surface_via"]:
                if v.get("kind") not in SURFACE_KINDS:
                    probs.append(f"{nid}: surface kind {v.get('kind')!r}")
    # cycles in requires
    seen, stack = set(), []

    def dfs(x):
        if x in stack:
            probs.append("requires cycle: " + " -> ".join(stack[stack.index(x):] + [x])); return
        if x in seen:
            return
        seen.add(x); stack.append(x)
        for r in nodes[x].get("requires", []) + nodes[x].get("requires_active", []):
            if r in nodes:
                dfs(r)
        stack.pop()
    for x in nodes:
        dfs(x)
    # arcs: skeleton rules
    for aid, a in nodes.items():
        if a.get("type") != "arc":
            continue
        beats = [i for i, n in nodes.items() if n.get("arc") == aid]
        nb = len([i for i in beats if nodes[i].get("beat")])
        if not 3 <= nb <= 5:
            probs.append(f"arc {aid}: {nb} beats (template wants 3 to 5; beats carry beat:true)")
        if not any(nodes[i].get("micro") for i in beats):
            probs.append(f"arc {aid}: no micro problem node (micro:true)")
        if not any(nodes[i].get("choice") for i in beats):
            probs.append(f"arc {aid}: no choice point")
        if not any(nodes[i].get("interlock") for i in beats):
            probs.append(f"arc {aid}: no interlock with the main plot (interlock:[...])")
        fin = [i for i in beats if nodes[i].get("final")]
        if not fin:
            probs.append(f"arc {aid}: no final node")
        else:
            r = nodes[fin[0]].get("resolve") or {}
            if not r.get("companion_change") or not r.get("plot_gate"):
                probs.append(f"arc {aid}: final {fin[0]} needs resolve.companion_change and resolve.plot_gate")
            elif r["plot_gate"] not in nodes:
                probs.append(f"arc {aid}: plot_gate {r['plot_gate']} is not a node")
    # player text leaks
    if w is not None:
        terms = deny_terms(graph, w)
        for nid, n in nodes.items():
            for f in ("player_title", "player_summary", "player_offer", "player_done"):
                _, h = scrub(n.get(f) or "", terms)
                if h:
                    probs.append(f"{nid}.{f}: contains a DM-only term")
    for nid, n in nodes.items():
        txt = " ".join(str(n.get(f) or "") for f in ("player_title", "player_summary", "player_offer", "player_done"))
        if re.search(r"\b(wife|kids?|children|daughters?)\b", txt, re.I):
            probs.append(f"{nid}: player text mentions family terms")
    return probs


def canon_report(graph, sid=None):
    """Which proper names the graph introduces are not in the canon registry yet (read-only; prints the `canon add` commands to run)."""
    try:
        import canon
        reg = canon.load(sid or _sid())
    except Exception as e:
        return {"error": str(e), "missing": []}
    miss = []
    for nid, n in graph["nodes"].items():
        for nm in n.get("names", []):
            hit = None
            try:
                hit = canon.find(reg, nm["id"]) or canon.find(reg, nm["name"])
            except Exception:
                hit = None
            if not hit:
                miss.append({"node": nid, "id": nm["id"], "name": nm["name"], "kind": nm.get("kind", "other"),
                             "cmd": f"python3.11 cli.py canon add {nm['id']} \"{nm['name']}\" --kind {nm.get('kind', 'other')} --provisional --by dm --reason \"quest graph (FB-90)\""})
    return {"missing": miss, "registered": sum(1 for n in graph["nodes"].values() for _ in n.get("names", [])) - len(miss)}


ARC_TEMPLATE = {
    "doc": "Companion arc skeleton (FB-90). One umbrella `arc` node + 3 to 5 beats. Beat 1 is the MICRO PROBLEM the player may choose to help with; each later beat is gated on bond/approval/place/time; "
           "one beat holds the CHOICE POINT (the player's, never the companion's); one beat INTERLOCKS with a main-plot node; the FINAL beat changes the companion's state and opens a PLOT GATE. "
           "Dormant companions' arcs live in packs/<scope>/_dm_only/quest_arcs_dormant.json and merge in only when the companion is introduced/enabled. Never force an oath-fall or take a decision from the player."
}


def arc_skeleton(companion, arc, main_node="peak", beats=4):
    """-> dict of node dicts for a new companion arc (PROVISIONAL placeholders).  Fill the TODO text, then add to quest_graph.json (or the dormant file)."""
    beats = max(3, min(5, beats))
    ids = [f"{arc}.b{i}" for i in range(1, beats + 1)]
    nodes = {arc: {"type": "arc", "tier": "long", "companion": companion, "title": f"TODO arc title ({companion})", "main": False, "completes_when": ids[-1], "dm_text": "TODO: what this arc is really about, and how it drives the main plot."}}
    for i, nid in enumerate(ids):
        n = {"type": "job" if i == 0 else ("quest" if i < beats - 1 else "event"), "tier": "quick" if i == 0 else "medium", "companion": companion, "arc": arc, "beat": True,
             "title": f"TODO beat {i + 1}", "player_title": "TODO player-safe title", "player_summary": "TODO plain words, no DM text", "dm_text": "TODO",
             "quietness": 1 if i == 0 else 2, "surface_via": [{"kind": "companion_conversation", "who": companion}], "gate": {"bond": {"who": companion, "min": 2 + i}}}
        if i == 0:
            n["micro"] = True
            n["seed_when"] = {"companion_active": companion}
        else:
            n["requires"] = [ids[i - 1]]
        if i == beats - 2:
            n["choice"] = {"id": f"{nid}.choice", "dm_text": "TODO: the player's decision; options never include 'the companion decides for you'.", "options": [
                {"id": "a", "label": "TODO", "sets_flags": {f"{arc}_choice_a": True}}, {"id": "b", "label": "TODO", "sets_flags": {f"{arc}_choice_b": True}}, {"id": "defer", "label": "Not yet", "sets_flags": {}}]}
        if i == 1:
            n["interlock"] = [{"with": main_node, "note": "TODO: how this beat feeds or is fed by the main plot"}]
            n["interleaves_with"] = [main_node]
        if i == beats - 1:
            n["final"] = True
            n["resolve"] = {"sets_flags": {f"{arc}_done": True}, "companion_change": "TODO: how the companion's state changes (a new trait, trust, ability, goal)", "plot_gate": f"{arc}.gate",
                            "engine_hints": [f"companion bond {companion} honored_agenda (or the matching bond event)"]}
        nodes[nid] = n
    nodes[f"{arc}.gate"] = {"type": "gate", "tier": "foundation", "companion": companion, "title": f"TODO plot gate opened by {arc}", "requires": [ids[-1]], "dm_text": "TODO: the main-plot door this arc opens", "unlocks": [main_node]}
    return {"_comment": ARC_TEMPLATE["doc"], "nodes": nodes}


# ---------------------------------------------------------------- director hook
def director_hook(g, st=None):
    """Guarded, read-only entry for director-status --dm: [] unless this scope has a quest graph."""
    try:
        if not exists():
            return []
        qs = load_state()
        w = World(g, st, qs=qs)
        gr = load_graph(w)
        if not gr:
            return []
        d = due(gr, qs, w)
        rec = d["recommend"]
        return {"advisory_only": True, "open": len(d["open"]), "next": ({"id": rec["id"], "title": rec["title"], "step": rec["step"], "weave_into": rec["weave_into"]} if rec else None),
                "hold": d["hold"], "lapsing": d["lapsing"], "see": "cli.py --dm quests next  |  quests why <id>"}
    except Exception:
        return []


# ---------------------------------------------------------------- CLI body (called by cli_v2.cmd_quests)
def _out(ok, summary, **kw):
    return {"ok": ok, "summary": summary, **kw}


def run(args, dm, g, st, opts=None):
    """args = the positional words after `quests`.  Returns a result dict {ok, summary, ...}.  DM-only actions refuse without dm."""
    opts = opts or {}
    act = (args[0] if args else "status").lower()
    rest = list(args[1:])
    sid = _sid()
    if act == "arc-new":
        if len(rest) < 2:
            return _out(False, "usage: quests arc-new <companion> <arc_id> [--main-node ID]")
        sk = arc_skeleton(rest[0], rest[1], opts.get("main_node") or "peak.tithe")
        if not dm:
            return _out(False, "(arc templates are DM-only; pass --dm)")
        return _out(True, f"arc skeleton for {rest[0]} ({len(sk['nodes'])} nodes); fill the TODOs and add it to quest_graph.json", arc=sk)
    qs = load_state(sid)
    w0 = World(g, st, qs=qs)
    gr = load_graph(w0, sid)
    if not gr:
        return _out(False, "no quest_graph.json for this scope (see engine/DESIGN_QUEST_PYRAMID.md)")
    w = w0
    ctx = ctx_from(opts)
    try:
        if act == "journal":
            j = journal(gr, qs, w, dm=bool(dm))
            if "text" in j:
                return _out(True, j["text"], journal=j["groups"], count=j["count"])
            return _out(True, f"{len(j['rows'])} nodes ({j['dormant_hidden']} dormant arcs withheld)", rows=j["rows"], counters=j["counters"], flags=j["flags"], dm_only=True)
        if act == "status":
            if not dm:
                j = journal(gr, qs, w)
                return _out(True, f"{j['count']} entries in the journal", count=j["count"])
            eff = all_effective(gr, qs, w)
            tally = {}
            for v in eff.values():
                tally[v] = tally.get(v, 0) + 1
            return _out(True, "quest graph: " + ", ".join(f"{k} {v}" for k, v in sorted(tally.items())), tally=tally, nodes=len(gr["nodes"]), dormant_hidden=gr.get("_dormant_hidden", 0), dm_only=True)
        if not dm and act in ("due", "next", "why", "show", "check", "canon", "mark", "count", "flag", "approve", "sweep"):
            return _out(True, "(quest planning is DM-only; the player sees `quests journal`. Pass --dm.)")
        if act in ("due", "next"):
            d = due(gr, qs, w, ctx)
            if act == "next":
                rec = d["recommend"]
                if rec:
                    line = f"suggest {rec['id']} ({rec['title']}); step {rec['step']}; advisory only, the player decides"
                else:
                    line = "no quest hook to surface now" + (f": {d['hold']}" if d["hold"] else "")
                return _out(True, line, next=rec, alternates=d["alternates"], hold=d["hold"], lapsing=d["lapsing"], quiet_count=len(d["quiet"]), open=d["open"], advisory_only=True, dm_only=True)
            return _out(True, f"{len(d['open'])} open, {len(d['alternates']) + (1 if d['recommend'] else 0)} candidates, {len(d['quiet'])} quiet", **d, advisory_only=True, dm_only=True)
        if act == "why":
            if not rest:
                return _out(False, "usage: quests why <id>")
            return _out(True, "why " + rest[0], why=why(gr, qs, w, rest[0], ctx), advisory_only=True, dm_only=True)
        if act == "show":
            n = gr["nodes"].get(rest[0]) if rest else None
            if not n:
                return _out(False, "usage: quests show <id>")
            return _out(True, f"{rest[0]}: {n.get('title')}", node=n, state=qs["nodes"].get(rest[0]), effective=effective(gr, qs, w, rest[0]), dm_only=True)
        if act == "check":
            probs = validate(gr, w)
            return _out(not probs, "graph OK" if not probs else f"{len(probs)} problems", problems=probs, nodes=len(gr["nodes"]), dm_only=True)
        if act == "canon":
            r = canon_report(gr, sid)
            return _out(not r.get("error"), f"{len(r['missing'])} names not yet in the canon registry (provisional adds listed)", **r, dm_only=True)
        if act == "mark":
            if len(rest) < 2:
                return _out(False, "usage: quests mark <id> <offered|active|branched|resolved|failed|missed> [--note T] [--player-note T] [--choice OPT] [--force]")
            r = mark(gr, qs, w, rest[0], rest[1], note=opts.get("note") or "", player_note=opts.get("player_note") or "", choice=opts.get("choice"), force=bool(opts.get("force")))
            save_state(qs, sid)
            return _out(True, f"{rest[0]}: {r['from']} -> {r['to']}" + (f"; opened {r['opened']}" if r["opened"] else ""), **r, dm_only=True)
        if act == "count":
            if len(rest) < 2:
                return _out(False, "usage: quests count <name> <+n|-n>")
            qs["counters"][rest[0]] = qs["counters"].get(rest[0], 0) + int(rest[1])
            _hist(qs, "_counters", f"{rest[0]} {rest[1]} {opts.get('note') or ''}", w.t, w.label)
            save_state(qs, sid)
            return _out(True, f"{rest[0]} = {qs['counters'][rest[0]]}", counters=qs["counters"], dm_only=True)
        if act == "flag":
            if not rest:
                return _out(False, "usage: quests flag <name> [off]")
            qs["flags"][rest[0]] = not (len(rest) > 1 and rest[1] in ("off", "0", "false"))
            _hist(qs, "_flags", f"flag {rest[0]} = {qs['flags'][rest[0]]}", w.t, w.label)
            save_state(qs, sid)
            return _out(True, f"flag {rest[0]} = {qs['flags'][rest[0]]}", dm_only=True)
        if act == "approve":
            if not rest or not opts.get("by"):
                return _out(False, "usage: quests approve <id> --by <owner>")
            r = approve(gr, qs, w, rest[0], opts["by"])
            save_state(qs, sid)
            return _out(True, f"{rest[0]} approved by {r['approved_by']}", **r, dm_only=True)
        if act == "sweep":
            r = sweep(gr, qs, w)
            if r:
                save_state(qs, sid)
            return _out(True, f"{len(r)} lapsed hooks marked missed", lapsed=r, dm_only=True)
    except QuestError as e:
        return _out(False, str(e))
    return _out(False, "usage: quests due|next|why <id>|journal [--dm]|show <id>|mark <id> <state>|count|flag|approve|sweep|check|canon|arc-new|status")
