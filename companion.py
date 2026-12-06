#!/usr/bin/env python3.11
"""companion.py (FB-48): BALDUR'S-GATE-STYLE COMPANIONS for 'the demo campaign' (scope demo_harbor ONLY).

The starting crew (deckhands and named NPCs) stay simple NPCs (crewpay / crewmotive).  This module is for the CAMPAIGNABLE companions: each has their own
PROFILE SHEET (engine pcs/ json in the companion format, built by companion_build.py from the SRD 5.2.1 class tables), a leveling table L3-L8 that tracks the lead PC's level, a mood,
an agenda, a secret and a BOND meter (0-10).  They are introduced SOFTLY: the narrator voices ONE bold cue line ("**Something about this person ...**") and the engine
tracks whether the DM picks it up (UPTAKE) and how the bond develops, so the DM's own interest decides who becomes a companion.

State: <scope dir>/companions.json (DM-ONLY, seeded from packs/demo_harbor/_dm_only/companions_seed.json).  Sections: `pool` (concepts + secrets, DM-only), `state` (status,
bond, mood, flags, events per candidate), `ab_test` (the A/B draw, schedule, cue, uptake, verdict), `roster` (the PLAYER-SAFE view, whitelisted fields only), `rolls`/`log`.
Dice: a private hash-chained log <scope dir>/companion_dice.jsonl (never the live game's audit log); every draw, schedule and hidden cue roll is also copied into `rolls`.
PLAYER-SAFE API: player_roster(), cue lines (bold).  Everything else is DM-only.  Inert in every other scope.
"""
import os, sys, json, time, re

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
FILE = "companions.json"
SEED = os.path.join(ENGINE_DIR, "packs", SCOPE_ID, "_dm_only", "companions_seed.json")


def _sid():
    """FB-114: the active scope when its config enables companions (their own roster file), else the primary scope. Never crosses campaigns."""
    try:
        import scope
        cur = scope.active()
        if cur and scope.campaign_cfg(cur).enabled("companion"):
            return cur
    except Exception:
        pass
    return SCOPE_ID


DRAFT_DIR = os.path.join(ENGINE_DIR, "pcs", "companions_draft")
DAY = 86400
UNDERWAY_T = None            # filled lazily: 6 Eleint year 1, 06:00 (the Resolve casts off)
MOODS = ["cold", "wary", "neutral", "warm", "glad"]          # index - 2 = numeric lean -2..+2
BOND_WORDS = [(0, "a stranger"), (2, "an acquaintance"), (4, "a friend"), (6, "a trusted friend"), (8, "a devoted friend"), (10, "bound to you")]
STATUSES = ["pool", "drawn", "scheduled", "introduced", "noticed", "engaged", "invested", "promotable", "companion", "lapsed", "left"]
PLAYER_FIELDS = ("id", "name", "blurb", "status_word", "aboard", "water_bound", "bond_word", "mood_word", "level")
GENERIC_FAINT = [
    "**Something about this person holds your eye a moment longer than it should.**",
    "**You can't say why, but you find yourself wanting to know this person's name.**",
    "**A small, unplaceable pull: this one is worth a second look.**",
]
BOND_EVENTS = {   # delta to bond (0-10), mood step (-1/0/+1), engage = counts as the DM paying attention, one bond change per kind per in-game day
    "asked_about": dict(delta=1, mood=0, engage=True, note="the DM asked about them / spoke to them"),
    "spent_time": dict(delta=1, mood=0, engage=True, note="a scene of time together (talk, watch, task)"),
    "shared_meal": dict(delta=1, mood=1, engage=True, note="ate or drank together"),
    "helped": dict(delta=2, mood=1, engage=True, note="the hero helped with their problem"),
    "gift": dict(delta=1, mood=1, engage=True, note="a fitting gift or kindness"),
    "shared_secret": dict(delta=1, mood=0, engage=True, note="the hero trusted them with something real"),
    "kept_promise": dict(delta=1, mood=1, engage=True, note="a promise kept"),
    "defended": dict(delta=2, mood=1, engage=True, note="the hero stood up for them"),
    "saved_life": dict(delta=3, mood=1, engage=True, note="saved from death or ruin"),
    "honored_agenda": dict(delta=2, mood=1, engage=True, note="advanced what they care about"),
    "praised": dict(delta=1, mood=0, engage=True, note="sincere praise"),
    "ignored_plea": dict(delta=-1, mood=-1, engage=False, note="a request for help went unanswered"),
    "insulted": dict(delta=-1, mood=-1, engage=True, note="slighted or mocked"),
    "threatened": dict(delta=-2, mood=-1, engage=True, note="threatened or coerced"),
    "broke_promise": dict(delta=-2, mood=-1, engage=True, note="a promise broken"),
    "endangered": dict(delta=-1, mood=0, engage=True, note="put at needless risk"),
    "lied_caught": dict(delta=-2, mood=-1, engage=True, note="caught in a lie"),
    "abandoned": dict(delta=-3, mood=-1, engage=True, note="left behind or handed over"),
    "join_condition_met": dict(delta=0, mood=0, engage=True, flag="join_condition_met", note="their join condition is satisfied (DM judgement)"),
    "secret_learned": dict(delta=0, mood=0, engage=True, flag="secret_learned", note="the hero learned their secret"),
}


RUNGS = ["scene", "crew_report", "rest_event", "arrival", "forced"]      # FB-48b: the escalation ladder; the introduction is INEVITABLE
LADDER_WINDOWS = [3, 3, 4, 4]                                              # hours each rung gets (from its delivery) before the next fires; rung 4 never expires


class CompanionError(Exception):
    pass


# ---------------------------------------------------------------- files
def _scope():
    import scope
    return scope


def gated(sid=None):
    return _scope().campaign_cfg(sid or _scope().active()).enabled("companion")


def path(sid=None):
    return os.path.join(_scope().scope_dir(sid or _sid()), FILE)


def dice_log_path(sid=None):
    return os.path.join(_scope().scope_dir(sid or _sid()), "companion_dice.jsonl")


ROLLER_FACTORY = None        # tests inject a seeded Roller


def roller(sid=None):
    if ROLLER_FACTORY:
        return ROLLER_FACTORY()
    import dice
    os.makedirs(os.path.dirname(dice_log_path(sid)), exist_ok=True)
    return dice.Roller(log=dice.AuditLog(dice_log_path(sid)))


def underway_t():
    import clock
    return clock.to_t(1, "Eleint", 6, 6, 0)


def load(sid=None, create=True, rl=None):
    p = path(sid)
    try:
        with open(p, encoding="utf8") as fh:
            st = json.load(fh)
        for k, dv in (("roster", {}), ("state", {}), ("rolls", []), ("log", []), ("ab_test", {"status": "unset", "events": []})):    # FB-161: older/other-scope files lack keys (KeyError 'roster')
            st.setdefault(k, dv)
        merge_permanent(st)
        return st
    except Exception:
        if not create:
            return None
    st = fresh(rl or roller(sid))
    save(st, sid)
    return st


def save(st, sid=None):
    p = path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def _log(st, kind, text, **kw):
    st.setdefault("log", []).append(dict({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": text}, **kw))


def _roll_rec(st, rl, kind, what, **kw):
    st.setdefault("rolls", []).append(dict({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "what": what}, **kw))


def _seed_path():
    """FB-171 scope isolation: a new companions.json is seeded from the ACTIVE scope's OWN companion seed,
    never unconditionally from the sea pool. The sea scope (and any context with no land scope active) keeps
    the primary seed; a land scope uses packs/<scope>/_dm_only/companions_seed.json if it ships one, else starts
    EMPTY (the sea roster never bleeds into another campaign via (re)creation)."""
    sid = _sid()
    if sid == SCOPE_ID:
        return SEED
    p = os.path.join(ENGINE_DIR, "packs", sid, "_dm_only", "companions_seed.json")
    return p if os.path.exists(p) else None


def fresh(rl):
    """New companions.json from the seed.  Pool generation: each concept's mood baseline is JITTERED by a logged d6 (1 = one step colder, 6 = one step warmer)."""
    sp = _seed_path()
    if sp:
        with open(sp, encoding="utf8") as fh:
            seed = json.load(fh)
    else:
        seed = {"warning": "DM-ONLY companion pool (empty: this scope ships no companion seed).", "pool": []}
    st = {"schema": 1, "scope": _sid(), "dm_only": True, "warning": seed.get("warning", "DM-ONLY companion pool"), "names_provisional": True,
          "settings": {"underway_t": underway_t(), "window_hours": 24, "level_offset": 0, "promote_bond": 7, "perk_bond": 3, "perk_mood": 1, "uptake_window_hours": 24},
          "bond_events": BOND_EVENTS, "pool": {c["id"]: c for c in seed.get("pool", [])}, "state": {}, "ab_test": {"status": "unset", "events": []}, "roster": {}, "rolls": [], "log": []}
    for cid, c in st["pool"].items():
        base = MOODS.index(c["mood_baseline"]) - 2
        r = rl.roll("1d6", who="companion", context=f"pool generation: mood jitter for {cid}")
        jit = -1 if r["total"] == 1 else 1 if r["total"] == 6 else 0
        _roll_rec(st, rl, "pool_mood_jitter", cid, d6=r["total"], jitter=jit, log_seq=r.get("log_seq"))
        st["state"][cid] = {"status": "pool", "bond": 0, "mood_baseline": max(-2, min(2, base + jit)), "mood": max(-2, min(2, base + jit)), "flags": {}, "events": [], "perk_used_day": None, "last_bond_day": {}, "level": 2}
    _log(st, "init", "companions created from the pool seed (8 concepts, mood jitter rolled)")
    merge_permanent(st)
    return st


def merge_permanent(st):
    """FB-55: add any PERMANENT promoted companion from the seed that the file lacks (idempotent; never touches the A/B pool, draw, schedule or ladder).
    a companion starts at bond 8 ('a devoted friend': 250 years of history) with a neutral, guarded mood, status 'companion', aboard."""
    try:
        with open(SEED, encoding="utf8") as fh:
            seed = json.load(fh)
    except Exception:
        return []
    added = []
    if st.get("scope", SCOPE_ID) != SCOPE_ID:      # FB-114: the sea roster never enters another campaign
        return added
    for c in seed.get("permanent", []):
        if c["id"] in st.setdefault("permanent", {}) or c["id"] in st.get("pool", {}) or c["id"] in st.get("_permanent_retired", {}):
            continue                                  # a promoted companion lives in the pool, not the permanent list
        st["permanent"][c["id"]] = {"concept": c, "state": {"status": "companion", "bond": 8, "mood_baseline": 0, "mood": 0, "flags": {"aboard": True, "permanent": True, "join_condition_met": True, "secret_learned": False,
                                    "romance": "romanceable (the DM): VERY high starting thresholds; decided by the affinity system (crew_motives.json affinity block); default response is dry deflection (temperament), not a lock"}, "events": [], "perk_used_day": None, "last_bond_day": {}, "level": 2, "sheet": c.get("hand_sheet"), "met_t": None}}
        _log(st, "permanent", f"{c['id']} registered as a PERMANENT promoted companion (bond 8, level-linked; FB-55: additional, the A/B test is untouched)")
        added.append(c["id"])
    return added


# ---------------------------------------------------------------- helpers
def _c(st, cid):
    cid = (cid or "").lower()
    if cid in st.get("permanent", {}):                       # FB-55: permanent promoted companions (a companion) live beside the A/B pool, never in it
        pm = st["permanent"][cid]
        return pm["concept"], pm["state"]
    if cid not in st["pool"]:
        raise CompanionError(f"unknown companion {cid!r}; pool: {', '.join(st['pool'])}")
    return st["pool"][cid], st["state"][cid]


def mood_word(n):
    return MOODS[max(-2, min(2, n)) + 2]


def bond_word(b):
    w = BOND_WORDS[0][1]
    for lo, t in BOND_WORDS:
        if b >= lo:
            w = t
    return w


def day_of(t):
    return int(t // DAY)


def label(t):
    import clock
    return clock.date_of(t)["label"]


def clean_name(n):
    return re.sub(r"\s*\(provisional\)\s*$", "", n)


def _eligible_tag(sub, status):
    return STATUSES.index(status) >= STATUSES.index(sub)


def companion_level(pc_level, offset=0):
    return max(2, min(8, int(pc_level) - int(offset)))


def pc_level_now(sid=None):
    try:
        d = _scope().sheets_dir(sid or _sid())
        with open(os.path.join(d, "pc_l2.json"), encoding="utf8") as fh:
            return int(json.load(fh).get("level", 2))
    except Exception:
        return 2


# ---------------------------------------------------------------- pool / draw / schedule
def pool_view(st, dm=False):
    rows = []
    for cid, c in st["pool"].items():
        s = st["state"][cid]
        r = {"id": cid, "name": c["name"], "species": c["build"]["species"].split(" (")[0], "class": c["build"]["class"], "subclass_plan": c["build"]["subclass"], "vibe": c["vibe"], "water_bound": c["water_bound"],
             "intro_kind": c["intro"]["kind"], "intro_window_h": c["intro"]["window"], "status": s["status"]}
        if dm:
            r.update(hook=c["intro"]["scene"], bond_cue=c["bond_cue"], mood_baseline=mood_word(s["mood_baseline"]), secret=c["secret"], agenda=c["agenda"], join_condition=c["join_condition"], perk=c["perk"], links=c["links"], bond=s["bond"], mood=mood_word(s["mood"]))
        rows.append(r)
    return rows


ABOARD = ("engaged", "companion", "permanent", "aboard", "joined")


def can_go_under(st, cid):
    """Underwater-capable now: breathes water (water_bound) OR has a temporary means unlocked at its current level
    (pool[cid].underwater_temp = {"level": N, "how": "..."}: Water Breathing spell, an aquatic form, a potion habit...)."""
    c = st["pool"].get(cid, {})
    if c.get("water_bound"):
        return True
    t = c.get("underwater_temp")
    return bool(t) and st["state"].get(cid, {}).get("level", 0) >= t.get("level", 99)


def breath_weights(st, cands):
    """BREATH BALANCE (GENERAL, off unless settings.breath_balance is on; built for water-heavy campaigns). A SOFT nudge, never a
    filter: while fewer than settings.breath_balance_min (default 4) of everyone aboard (the PCs in settings.breath_balance_pcs plus
    every aboard companion) can operate underwater, water-capable candidates weigh settings.breath_balance_boost (default 3) in the
    draw; once the minimum is met, everyone weighs 1. Returns {candidate: weight}."""
    cfg = st.get("settings", {})
    w = {c: 1 for c in cands}
    if not cfg.get("breath_balance"):
        return w
    pcs = cfg.get("breath_balance_pcs", {})
    aboard = [cid for cid, s in st["state"].items() if s.get("status") in ABOARD and cid in st["pool"]]
    under = sum(1 for v in pcs.values() if v) + sum(1 for cid in aboard if can_go_under(st, cid))
    if under < cfg.get("breath_balance_min", 4):
        if cfg.get("breath_balance_mode") == "alternate":
            # ALTERNATE: until the core is met, arrivals go back and forth. The type of the most recent
            # arrival (latest activated intro-clock slot) decides: after an air-breather -> water-capable only; after a water-capable
            # -> air-breather only. Never empties the draw (falls back to everyone at weight 1).
            last = last_arrival(st)
            want_water = True if last is None else not can_go_under(st, last)
            pick = {c: 1 for c in cands if can_go_under(st, c) == want_water}
            return pick or w
        boost = cfg.get("breath_balance_boost", 3)
        for c in cands:
            if can_go_under(st, c):
                w[c] = boost
    return w


def last_arrival(st):
    """The most recently arrived companion (latest activated intro-clock slot), or None."""
    slots = [s for s in (st.get("introclock") or {}).get("slots", []) if s.get("filled_by") and s.get("activated_t")]
    return max(slots, key=lambda s: s["activated_t"])["filled_by"] if slots else None


def draw(st, rl, force=None, redraw=False):
    ab = st["ab_test"]
    if ab.get("draw") and not redraw:
        raise CompanionError("the A/B draw already exists (DM-only); use --redraw to redo it (logged)")
    if ab.get("draw") and redraw:
        old = ab["draw"]["id"]
        if st["state"][old]["status"] in ("drawn", "scheduled"):
            st["state"][old]["status"] = "pool"
        _log(st, "redraw", f"previous draw {old} discarded", prev=ab["draw"])
        st["ab_test"] = ab = {"status": "unset", "events": [], "previous": (ab.get("previous") or []) + [ab.get("draw")]}
    cands = [cid for cid, s in st["state"].items() if s["status"] == "pool"]
    if not cands:
        raise CompanionError("no candidate left in the pool")
    if force:
        cid = force.lower()
        if cid not in cands:
            raise CompanionError(f"{force!r} is not drawable (status {st['state'].get(cid, {}).get('status')})")
        rec = {"id": cid, "forced": True, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    else:
        pick, x, tot = rl.draw(breath_weights(st, cands), who="companion", context="A/B test: which companion is introduced")
        rec = {"id": pick, "forced": False, "x": round(x, 4), "of": tot, "candidates": cands, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    ab["draw"], ab["status"] = rec, "drawn"
    st["state"][rec["id"]]["status"] = "drawn"
    _roll_rec(st, rl, "ab_draw", rec["id"], **{k: v for k, v in rec.items() if k != "id"})
    _log(st, "draw", "A/B candidate drawn (DM-only)", id=rec["id"])
    return rec


def schedule(st, rl, underway=None, hour=None):
    ab = st["ab_test"]
    if not ab.get("draw"):
        raise CompanionError("draw first: companion draw")
    cid = ab["draw"]["id"]
    c = st["pool"][cid]
    u = int(underway if underway is not None else st["settings"]["underway_t"])
    lo, hi = c["intro"]["window"]
    hi = min(hi, st["settings"]["window_hours"])
    if hour is not None:
        off = float(hour)
        r = None
    else:
        n = max(2, int((hi - lo) * 4))
        r = rl.roll(f"1d{n}", who="companion", context=f"A/B test: introduction time within {lo}-{hi}h of getting underway")
        off = lo + (r["total"] - 1) / 4.0
    t = u + int(off * 3600)
    if not (u <= t <= u + st["settings"]["window_hours"] * 3600):
        raise CompanionError("scheduled time falls outside one in-game day of getting underway")
    ab["schedule"] = {"t": t, "label": label(t), "offset_hours": off, "kind": c["intro"]["kind"], "place": c["intro"]["place"], "underway_t": u, "forced_hour": hour is not None}
    ab["status"] = "scheduled"
    st["state"][cid]["status"] = "scheduled"
    _roll_rec(st, rl, "ab_schedule", cid, offset_hours=off, t=t, d=(r or {}).get("total"), log_seq=(r or {}).get("log_seq"))
    _log(st, "schedule", f"introduction scheduled {label(t)} (DM-only)", id=cid)
    return ab["schedule"]


def ladder_words(st=None):
    """FB-161: the escalation ladder speaks the ACTIVE campaign's language. The sea scope keeps its ship text (the hero, a companion, cabin, rail); any other scope
    uses land staging and its own hub, from companions.json settings `hub_name` / `messenger` (defaults are generic)."""
    st = st or {}
    sc = st.get("scope", SCOPE_ID)
    se = st.get("settings") or {}
    if sc == SCOPE_ID:
        return None
    return {"hub": se.get("hub_name") or "the party", "messenger": se.get("messenger") or "a companion or a familiar local"}


def _land_seed(c, r, nm, pl, w):
    hub, msg = w["hub"], w["messenger"]
    if r == 1:
        return (f"WORD REACHES THEM (rung 1): the introduction reaches {hub} wherever they are (their table, their room, the road). {msg[0].upper() + msg[1:]} reports: someone matching this "
                f"description has been asking after them ({pl}). {c['blurb']} If they are asleep the word waits at their door; if they are fighting it is passed in the first lull; it is never dropped.")
    if r == 2:
        return (f"REST / DREAM CARRY (rung 2): if {hub} are asleep or resting at or after the due time, the introduction rides the rest event (force the 'visitor' or 'watch event' category): "
                f"the watch, the innkeeper or a knock wakes them because {nm} is at their door, asking for them by name. Awake instead: {msg} repeats it, plainly worried it will be missed. {c['blurb']}")
    if r == 3:
        return (f"THE PERSON COMES TO THEM (rung 3): {nm} finds {hub} wherever they are: across the room, falling into step on the street, waiting at the next door they open. "
                f"Whatever {hub} are doing, this reaches them. Original setting: {pl}. {c['blurb']}")
    return (f"FIAT, NO SKIP (rung 4): place {nm} DIRECTLY in front of {hub} in their very next scene: at their table, in their path, at their elbow. In combat wait for the first lull of the round order, "
            f"never skip it. Give a first exchange they must react to and no exit. Run the normal introduction (who they are, the stage line); voice the bold cue if it has not yet been voiced. {c['blurb']}")


def rung_seed(c, r, words=None):
    """DM-only staging text for ladder rung r (0..4) of candidate concept c. `words` (from ladder_words(st)) switches to the active scope's land staging."""
    nm, wb, pl = clean_name(c["name"]).split()[0].strip("'\""), c["water_bound"], c["intro"]["place"]
    if r == 0:
        return c["intro"]["scene"]
    if words:
        return _land_seed(c, r, nm, pl, words)
    if r == 1:
        return (f"CREW REPORT (rung 1): the introduction reaches the hero through the crew, wherever he is (helm, cabin, mess, at work). A hand or a companion reports: {pl}. {c['blurb']} "
                f"The crew has already looked them over and asks what the hero wants done. If he is asleep the report waits at his door; if he is fighting it is passed in the first lull; it is never dropped.")
    if r == 2:
        return (f"REST / DREAM CARRY (rung 2): if the hero is asleep or resting at or after the due time, the introduction rides the rest event (force the 'visitor' or 'watch event' category): the watch wakes him because {nm} is " +
                ("at the porthole / hull under his berth, asking for him by name" if wb else "at his cabin door, or already aboard and asking for him by name") + f". Awake instead: a companion repeats it, plainly worried it will be missed. {c['blurb']}")
    if r == 3:
        return (f"THE PERSON COMES TO HIM (rung 3): " + (f"{nm} surfaces at the rail or porthole nearest wherever the hero is, calls his name, and will not go away; or Brine or the swell delivers a sea-glass token with a message."
                if wb else f"the ship is hailed and {nm} is rowed alongside / climbs aboard / is brought up by a rescue he is the only one placed to answer (a flare, a call across the water). Original setting: {pl}.") +
                f" Whatever the hero is doing, this reaches him. {c['blurb']}")
    return (f"FIAT, NO SKIP (rung 4): place {nm} DIRECTLY in front of the hero in his very next scene: " + ("at the nearest rail or porthole to him, in plain sight, speaking to him" if wb else "at his cabin door, on the quarterdeck in his path, at his elbow at the helm") +
            f". In combat wait for the first lull of the round order, never skip it. Give a first exchange he must react to and no exit. Run the normal introduction (who they are, the stage line); voice the bold cue if it has not yet been voiced. {c['blurb']}")


def ladder_windows(st):
    return list((st.get("settings") or {}).get("ladder_windows") or LADDER_WINDOWS)


def ladder_state(st, now_t):
    """The active escalation rung for the drawn candidate, or None (not drawn/scheduled, not yet due, or already engaged).  Pure; writes nothing.
    Rung r+1 fires when rung r was DELIVERED (cue) and not engaged within its window, or, if rung r was never delivered, when the schedule says so."""
    ab = st["ab_test"]
    sc = ab.get("schedule")
    if not sc or not ab.get("draw") or ab.get("first_engagement") or ab.get("status") not in ("scheduled", "cued"):
        return None
    if now_t < sc["t"]:
        return None
    w = ladder_windows(st)
    d = {}
    for x in ab.get("rungs", []):
        d.setdefault(x["rung"], x["t"])
    starts = [sc["t"]]
    for r in range(1, len(RUNGS)):
        start = d[r - 1] + w[r - 1] * 3600 if (r - 1) in d else sc["t"] + sum(w[:r]) * 3600
        starts.append(start)
    reached = 0
    for r in range(1, len(RUNGS)):
        if starts[r] <= now_t:
            reached = r
        else:
            break
    cid = ab["draw"]["id"]
    nxt = starts[reached + 1] if reached + 1 < len(RUNGS) else None
    return {"id": cid, "rung": reached, "name": RUNGS[reached], "seed": rung_seed(st["pool"][cid], reached, ladder_words(st)), "delivered": sorted(d), "due_t": sc["t"], "due_label": sc["label"],
            "next_escalation_t": nxt, "next_escalation": label(nxt) if nxt else None, "next_rung": RUNGS[reached + 1] if nxt else None,
            "windows_h": w, "final": reached == len(RUNGS) - 1}


def due(st, now_t):
    ls = ladder_state(st, now_t)
    return ls["id"] if ls else None


def next_due(st):
    sc = st["ab_test"].get("schedule")
    return {"t": sc["t"], "label": sc["label"]} if sc and st["ab_test"].get("status") == "scheduled" else None


def rest_carry(st, now_t):
    """REST HOOK (read-only advice for rest.py / the narrator): if the introduction is due and the hero is asleep, the rest event must CARRY it.  Returns None or
    {carry, rung, id, seed}.  After staging it, deliver it with `companion cue --rung 2` so the ladder knows rung 2 happened."""
    ls = ladder_state(st, now_t)
    if not ls:
        return None
    return {"carry": True, "id": ls["id"], "rung": 2, "active_rung": ls["rung"], "seed": rung_seed(st["pool"][ls["id"]], 2, ladder_words(st)), "category_hint": "visitor|watch_event (forced)",
            "after": "companion cue --rung 2"}


# ---------------------------------------------------------------- cue (soft introduction)
def cue(st, rl, cid, now_t, insight_mod=0, rung=None):
    c, s = _c(st, cid)
    first = s["status"] in ("pool", "drawn", "scheduled")
    ab = st["ab_test"]
    is_ab = ab.get("draw", {}).get("id") == cid
    if rung is None:
        ls = ladder_state(st, now_t) if is_ab else None
        rung = ls["rung"] if ls else 0
    rung = max(0, min(len(RUNGS) - 1, int(rung)))
    if is_ab:
        ab.setdefault("rungs", []).append({"rung": rung, "name": RUNGS[rung], "t": now_t, "label": label(now_t)})
    if not first:                                       # already introduced: the bold cue is voiced ONCE; a later rung only restages the scene
        _log(st, "cue", f"rung {rung} ({RUNGS[rung]}) delivered; no new bold line", id=cid, t=now_t)
        return {"cue_line": None, "strength": "repeat", "neutral_line": c["intro"]["neutral_line"], "first": False, "scene_seed": rung_seed(c, rung, ladder_words(st)), "place": c["intro"]["place"], "rung": rung, "rung_name": RUNGS[rung],
                "watch_for": watch_list(c), "perk_preview": c["perk"], "roll": None}
    adj = {-2: 2, -1: 1, 0: 0, 1: -1, 2: -2}[s["mood"]]
    dc = 10 + adj + int(c.get("cue_dc_mod", 0))
    r = rl.roll(f"1d20{insight_mod:+d}" if insight_mod else "1d20", who="companion", context=f"hidden Insight (passive-style) for the bond cue: {cid}")
    nat = r.get("natural")
    ok = r["total"] >= dc or nat == 20
    if nat == 1:
        ok = False
    if ok:
        strength, line = ("uncanny" if nat == 20 else "clear"), c["bond_cue"]
    else:
        strength = "faint"
        pick, _, _ = rl.draw({str(i): 1 for i in range(len(GENERIC_FAINT))}, who="companion", context="generic faint cue wording")
        line = GENERIC_FAINT[int(pick)]
    if first:
        s["status"] = "introduced"
        s["met_t"] = now_t
        s["bond"] = max(s["bond"], 1 if ok else 0)
        st.setdefault("roster", {})[cid] = roster_entry(st, cid)
    s.setdefault("cues", []).append({"t": now_t, "label": label(now_t), "strength": strength, "total": r["total"], "dc": dc, "natural": nat})
    rec = {"t": now_t, "label": label(now_t), "strength": strength, "line": line, "total": r["total"], "dc": dc, "natural": nat}
    if is_ab and "cue" not in ab:
        ab["cue"], ab["status"] = dict(rec, rung=rung), "cued"
    _roll_rec(st, rl, "cue", cid, total=r["total"], dc=dc, natural=nat, strength=strength, log_seq=r.get("log_seq"))
    _log(st, "cue", f"cue voiced ({strength}); bold line issued", id=cid, t=now_t)
    return {"cue_line": line, "strength": strength, "neutral_line": c["intro"]["neutral_line"], "first": first, "scene_seed": rung_seed(c, rung, ladder_words(st)), "place": c["intro"]["place"], "rung": rung, "rung_name": RUNGS[rung],
            "watch_for": watch_list(c), "perk_preview": c["perk"], "roll": {"total": r["total"], "dc": dc, "natural": nat}}


def watch_list(c):
    return ["the DM asks the narrator about them or addresses them (asked_about)", "he spends a scene with them: talks, shares a meal, works beside them (spent_time / shared_meal)",
            "he helps with their problem or defends them (helped / defended)", f"keywords that count as a mention: {', '.join(c.get('keywords', []))}", "the introduction is INEVITABLE: if he does not engage, `companion due` escalates (crew report, rest/dream, arrival, forced); log engagement the moment it happens so the ladder stops"]


# ---------------------------------------------------------------- bond, mood, uptake
def roster_entry(st, cid):
    c, s = _c(st, cid)
    comp = s["status"] == "companion"
    return {"id": cid, "name": clean_name(c["name"]), "blurb": c["blurb"], "status_word": "companion" if comp else "met", "aboard": s["status"] in ("companion",) or bool(s["flags"].get("aboard")),
            "water_bound": c["water_bound"], "bond_word": bond_word(s["bond"]) if comp else None, "mood_word": mood_word(s["mood"]) if comp else None, "level": s.get("level") if comp else None}


def player_roster(st):
    """PLAYER-SAFE: only candidates the narrator has introduced; whitelisted fields; no bond numbers, secrets or draw."""
    out = []
    for cid, s in st["state"].items():
        if s["status"] in ("pool", "drawn", "scheduled"):
            continue
        e = roster_entry(st, cid)
        out.append({k: e.get(k) for k in PLAYER_FIELDS})
    return out


def _recompute_status(st, cid):
    c, s = _c(st, cid)
    if s["status"] in ("pool", "drawn", "scheduled", "companion", "lapsed", "left"):
        return
    n_eng = len({e["kind"] + str(day_of(e["t"])) for e in s["events"] if e.get("engage")})
    promotable = s["bond"] >= st["settings"]["promote_bond"] and s["flags"].get("join_condition_met")
    s["status"] = "promotable" if promotable else "invested" if s["bond"] >= 5 else "engaged" if n_eng >= 2 else "noticed" if n_eng >= 1 else "introduced"


def bond_event(st, cid, kind, now_t, note="", delta=None):
    c, s = _c(st, cid)
    if s["status"] in ("pool", "drawn", "scheduled"):
        raise CompanionError(f"{cid} has not been introduced yet; run `companion cue {cid}` first")
    tick(st, now_t)
    ev = st["bond_events"].get(kind)
    if not ev:
        raise CompanionError(f"unknown bond event {kind!r}; known: {', '.join(st['bond_events'])}")
    d, day = (ev["delta"] if delta is None else int(delta)), day_of(now_t)
    capped = False
    if d and s["last_bond_day"].get(kind) == day:
        d, capped = 0, True                                                    # no bond farming: one change per kind per in-game day
    elif d:
        s["last_bond_day"][kind] = day
    b0, m0 = s["bond"], s["mood"]
    s["bond"] = max(0, min(10, b0 + d))
    if ev["mood"] and not capped:
        s["mood"] = max(-2, min(2, m0 + ev["mood"]))
    if ev.get("flag"):
        s["flags"][ev["flag"]] = True
    rec = {"t": now_t, "label": label(now_t), "kind": kind, "delta": s["bond"] - b0, "capped": capped, "engage": bool(ev["engage"]), "note": note or ev["note"], "bond": s["bond"], "mood": mood_word(s["mood"])}
    s["events"].append(rec)
    ab = st["ab_test"]
    if ab.get("draw", {}).get("id") == cid:
        ab.setdefault("events", []).append(dict(rec, who=cid))
        if ev["engage"] and "cue" in ab and "first_engagement" not in ab:
            rg = (ab.get("rungs") or [{}])[-1]
            ab["first_engagement"] = {"t": now_t, "label": label(now_t), "kind": kind, "latency_s": now_t - ab["cue"]["t"], "latency_h": round((now_t - ab["cue"]["t"]) / 3600, 2),
                                      "rung": rg.get("rung"), "rung_name": rg.get("name"), "forced": rg.get("rung") == len(RUNGS) - 1, "rungs_delivered": [x["rung"] for x in ab.get("rungs", [])]}
            ab["status"] = "engaged"
    prev = s["status"]
    _recompute_status(st, cid)
    if s["status"] != prev:
        _log(st, "status", f"{cid}: {prev} -> {s['status']}", t=now_t)
    return dict(rec, status=s["status"], status_from=prev, bond_word=bond_word(s["bond"]), promotable=s["status"] == "promotable", blockers=promote_blockers(st, cid))


def mention(st, text, now_t):
    """Scan player text for keywords of introduced candidates; log asked_about once per day per candidate.  Returns the events logged."""
    out, low = [], text.lower()
    pairs = [(cid, c, st["state"][cid]) for cid, c in st["pool"].items()] + [(cid, pm["concept"], pm["state"]) for cid, pm in st.get("permanent", {}).items()]
    for cid, c, s in pairs:
        if s["status"] in ("pool", "drawn", "scheduled", "left", "lapsed"):
            continue
        keys = [k.lower() for k in c.get("keywords", [])] + [clean_name(c["name"]).lower().split()[0].strip("'")]
        if any(re.search(rf"\b{re.escape(k)}\b", low) for k in keys if len(k) > 2):
            out.append(bond_event(st, cid, "asked_about", now_t, note="auto: player text mentions them"))
    return out


def tick(st, now_t):
    """Daily housekeeping: mood drifts one step toward baseline per day; (FB-48b: there is no `missed`; an unengaged introduction ESCALATES, see ladder_state)."""
    last = st.get("last_tick_day")
    day = day_of(now_t)
    if last is None:
        st["last_tick_day"] = day
    elif day > last:
        for s in list(st["state"].values()) + [pm["state"] for pm in st.get("permanent", {}).values()]:
            if s["status"] in ("pool", "drawn", "scheduled"):
                continue
            for _ in range(min(3, day - last)):
                if s["mood"] != s["mood_baseline"]:
                    s["mood"] += 1 if s["mood_baseline"] > s["mood"] else -1
        st["last_tick_day"] = day


def perk(st, cid, now_t, use=False):
    c, s = _c(st, cid)
    st_ = st["settings"]
    if s["status"] in ("pool", "drawn", "scheduled"):
        return {"available": False, "why": "not introduced"}
    if s["status"] in ("lapsed", "left"):                                       # 2026-12-02 outward gravity: a lapsed companion is cold; the perk is off until the party comes back for them
        return {"available": False, "why": [f"{s['status']}: their pleas went unanswered"], "perk": c.get("perk")}
    why = []
    if s["bond"] < st_["perk_bond"]:
        why.append(f"bond {s['bond']} < {st_['perk_bond']}")
    if s["mood"] < st_["perk_mood"]:
        why.append(f"mood {mood_word(s['mood'])} (needs warm+)")
    if s.get("perk_used_day") == day_of(now_t):
        why.append("already used today")
    ok = not why
    if ok and use:
        s["perk_used_day"] = day_of(now_t)
        _log(st, "perk", f"{cid} perk used", t=now_t)
    return {"available": ok, "used": bool(ok and use), "why": why, "perk": c["perk"]}


# ---------------------------------------------------------------- promotion and leveling
def promote_blockers(st, cid):
    c, s = _c(st, cid)
    if c.get("permanent"):
        return []
    out = []
    if s["status"] in ("pool", "drawn", "scheduled"):
        out.append("not introduced")
    if s["bond"] < st["settings"]["promote_bond"]:
        out.append(f"bond {s['bond']} < {st['settings']['promote_bond']}")
    if not s["flags"].get("join_condition_met"):
        out.append("join condition not met: " + c["join_condition"])
    return out


def sheet_path(cid, level, sid=None):
    d = _scope().sheets_dir(sid or _sid())
    if not d:
        raise CompanionError("scope has no sheets dir")
    return os.path.join(d, f"{cid}_l{level}.json")


def promote(st, cid, pc_level, force=False, sid=None):
    import companion_build as B
    c, s = _c(st, cid)
    if c.get("permanent"):
        raise CompanionError(f"{cid} is already a PERMANENT promoted companion (FB-55); nothing to promote")
    bl = promote_blockers(st, cid)
    if bl and not force:
        raise CompanionError(f"cannot promote {cid}: " + "; ".join(bl) + " (use --force only on the DM's explicit say-so)")
    lv = companion_level(pc_level, st["settings"]["level_offset"])
    p = sheet_path(cid, lv, sid)
    B.write_sheet(c["build"], lv, p, status="COMPANION (promoted)", player="the DM (companion)")
    s["status"], s["level"], s["sheet"] = "companion", lv, p
    s["flags"]["aboard"] = True
    st["roster"][cid] = roster_entry(st, cid)
    if st["ab_test"].get("draw", {}).get("id") == cid:
        st["ab_test"]["promoted"] = {"label": time.strftime("%Y-%m-%d %H:%M:%S"), "level": lv, "forced": bool(bl)}
        st["ab_test"]["status"] = "promoted"
    _log(st, "promote", f"{cid} promoted to companion at level {lv}" + (" (FORCED past: " + "; ".join(bl) + ")" if bl else ""), pc_level=pc_level)
    return {"id": cid, "level": lv, "sheet": p, "forced": bool(bl), "bypassed": bl, "needs": ["tide cage / moon pool (water-bound)"] if c["water_bound"] else []}


def relevel(st, pc_level, sid=None):
    import companion_build as B
    out = []
    for cid, s in st["state"].items():
        if s["status"] != "companion":
            continue
        lv = companion_level(pc_level, st["settings"]["level_offset"])
        if lv == s.get("level"):
            out.append({"id": cid, "level": lv, "changed": False})
            continue
        if (st["pool"].get(cid) or {}).get("level_linked"):         # hand-built, level-LINKED companions level through
            out.append({"id": cid, "level": lv, "from": s.get("level"), "changed": True, "linked": True})     # their own level-up flow on their
            s["level"] = lv                                          # hand sheets; never overwrite them with an SRD projection here
            st["roster"][cid] = roster_entry(st, cid)
            _log(st, "relevel", f"{cid} -> level {lv} (level-linked: sheet via relevel_linked)", pc_level=pc_level)
            continue
        old = s.get("sheet")
        new = sheet_path(cid, lv, sid)
        B.write_sheet(st["pool"][cid]["build"], lv, new, status="COMPANION (promoted)", player="the DM (companion)")
        if old and os.path.exists(old) and old != new:
            os.replace(old, old + ".superseded")
        out.append({"id": cid, "level": lv, "from": s.get("level"), "changed": True, "sheet": new})
        s["level"], s["sheet"] = lv, new
        st["roster"][cid] = roster_entry(st, cid)
        _log(st, "relevel", f"{cid} -> level {lv}", pc_level=pc_level)
    return out


# ---------------------------------------------------------------- status
def verdict(st, now_t=None):
    ab = st["ab_test"]
    if ab.get("status") == "unset":
        return {"verdict": "no draw yet"}
    cid = ab["draw"]["id"]
    s = st["state"][cid]
    out = {"candidate": cid, "name": clean_name(st["pool"][cid]["name"]), "phase": ab["status"], "bond": s["bond"], "mood": mood_word(s["mood"]), "status": s["status"],
           "scheduled": ab.get("schedule", {}).get("label"), "cue": ab.get("cue"), "first_engagement": ab.get("first_engagement"), "n_events": len(s["events"]), "n_engaging_events": sum(1 for e in s["events"] if e.get("engage"))}
    out["rungs"] = ab.get("rungs", [])
    fe = ab.get("first_engagement")
    if ab.get("status") == "missed":                                  # legacy files only
        out["verdict"] = "MISSED (legacy, pre-ladder): the cue went unnoticed; no engagement within the window"
    elif fe:
        r = fe.get("rung")
        how = "UNFORCED, on his own at the first rung" if r == 0 else f"ESCALATED: only engaged at rung {r} ({fe.get('rung_name')})" if r is not None else "engaged before any rung was delivered"
        out["verdict"] = f"NOTICED in {fe['latency_h']} h ({fe['kind']}); {how}; bond {s['bond']}/10"
    elif "cue" in ab:
        ls = ladder_state(st, now_t) if now_t is not None else None
        out["verdict"] = f"PENDING: cue given ({ab['cue']['strength']}), no engagement yet" + (f"; ladder at rung {ls['rung']} ({ls['name']}), next {ls['next_rung']} at {ls['next_escalation']}" if ls and ls["next_rung"] else "; ladder at the FINAL rung" if ls else "")
    else:
        out["verdict"] = "PENDING: not yet cued"
    return out


def permanent_roster(st):
    """PLAYER-SAFE view of the permanent companions (whitelisted fields; no bond number, secret or romance flag)."""
    out = []
    for cid in st.get("permanent", {}):
        e = roster_entry(st, cid)
        out.append({k: e.get(k) for k in PLAYER_FIELDS})
    return out


def permanent_view(st, now_t=None):
    """DM-ONLY view of the permanent companions: bond, mood, perk, level link, ab_test relationship."""
    rows = []
    for cid, pm in st.get("permanent", {}).items():
        c, s = pm["concept"], pm["state"]
        rows.append({"id": cid, "name": c["name"], "status": s["status"], "bond": s["bond"], "bond_word": bond_word(s["bond"]), "mood": mood_word(s["mood"]), "level": s.get("level"), "sheet": s.get("sheet"),
                     "flags": s["flags"], "perk": c["perk"], "agenda": c["agenda"], "secret": c["secret"], "n_events": len(s["events"]), "level_link": "tracks the hero (companion level / level-check)",
                     "ab_test_note": "ADDITIONAL permanent companion (FB-55): not part of the A/B draw, schedule, ladder or verdict; her bond events never count as the candidate's uptake"})
    return rows


def status_view(st, now_t, dm=False):
    pv = {"roster": player_roster(st), "permanent_roster": permanent_roster(st)}
    if not dm:
        return pv
    return dict(pv, ab_test=verdict(st, now_t), ladder=ladder_state(st, now_t), next_due=next_due(st), pool=pool_view(st, dm=True), permanent=permanent_view(st, now_t), settings=st["settings"], recent_log=st["log"][-12:])


# ---------------------------------------------------------------- FB-55: LEVEL LINK (the hero, a companion and a companion are ALWAYS the same level)
LINK_SHEETS = {}        # id -> level-linked PC sheet file (engine/pcs/); configure per campaign


def _sheet_file(sheets_dir, who):
    return os.path.join(sheets_dir, LINK_SHEETS[who])


def level_link_check(sheets_dir=None, sid=None, store_root=None, st=None):
    """Read-only. Compare the level of the hero, a companion and a companion in (a) the campaign sheet files, (b) the live creature records (if present), (c) companions.json permanent state.
    Returns {ok, levels, diverged[]}; ok is False the moment any two linked characters differ. Missing files are reported, not guessed."""
    d = sheets_dir or _scope().sheets_dir(sid or _sid())
    levels, diverged, missing = {}, [], []
    for who in LINK_SHEETS:
        try:
            with open(_sheet_file(d, who), encoding="utf8") as fh:
                levels[f"{who}.sheet"] = int(json.load(fh)["level"])
        except Exception:
            missing.append(f"{who}.sheet")
    try:
        import creatures as CR
        store = CR.CreatureStore(store_root) if store_root else CR.CreatureStore()
        for who in LINK_SHEETS:
            if store.exists(who):
                levels[f"{who}.record"] = int(store.get(who).d["stats"]["level"])
    except Exception:
        pass
    if st is not None:
        for cid, pm in st.get("permanent", {}).items():
            levels[f"{cid}.companion_state"] = int(pm["state"].get("level") or 0)
    vals = set(levels.values())
    if len(vals) > 1:
        lead = levels.get("pc.sheet")
        diverged = sorted(k for k, v in levels.items() if lead is not None and v != lead) or sorted(levels)
    return {"ok": len(vals) <= 1 and not missing, "levels": levels, "diverged": diverged, "missing": missing, "rule": "the hero, a companion and a companion are always the same level (the DM, FB-55)"}


def relevel_linked(st, pc_level, sheets_dir=None, sid=None, store_root=None):
    """Bring a companion and a companion to `pc_level`: rewrite their CAMPAIGN sheets from their own level_table (backup `.prelevel-N` once) and rebuild their creature records
    keeping play state (pc_records.relevel_record). A character with no level_table row for that level is reported in `blocked` (the link then fails the check; it is never faked)."""
    import state as S, pc_records as PR
    d = sheets_dir or _scope().sheets_dir(sid or _sid())
    out, blocked = [], []
    for who in PR.LINK_FOLLOWERS:
        f = _sheet_file(d, who)
        try:
            sheet = json.load(open(f, encoding="utf8"))
            old_level = int(sheet["level"])
            if old_level == int(pc_level):
                out.append({"id": who, "level": old_level, "changed": False}); continue
            new = S.apply_level(sheet, int(pc_level))
            bak = f + f".prelevel-{old_level}"
            if not os.path.exists(bak):
                os.replace(f, bak)
            tmp = f + ".tmp"
            with open(tmp, "w", encoding="utf8") as fh:
                json.dump(new, fh, indent=1, ensure_ascii=False)
            os.replace(tmp, f)
            out.append({"id": who, "level": int(pc_level), "from": old_level, "changed": True, "sheet": f})
        except ValueError as e:
            blocked.append({"id": who, "why": str(e)})
        except Exception as e:
            blocked.append({"id": who, "why": f"{type(e).__name__}: {e}"})
    try:
        import creatures as CR
        store = CR.CreatureStore(store_root) if store_root else CR.CreatureStore()
        for who in PR.LINK_FOLLOWERS:
            if any(b["id"] == who for b in blocked) or not store.exists(who):
                continue
            old = store.get(who).d
            if int(old["stats"]["level"]) == int(pc_level):
                continue
            store.save(CR.Creature.from_dict(PR.relevel_record(old, who, int(pc_level))))
    except Exception as e:
        blocked.append({"id": "records", "why": f"{type(e).__name__}: {e}"})
    for cid, pm in st.get("permanent", {}).items():
        if not any(b["id"] == cid for b in blocked):
            pm["state"]["level"] = int(pc_level)
    _log(st, "relevel_linked", f"a companion and a companion -> level {pc_level}" + (f" (BLOCKED: {blocked})" if blocked else ""), pc_level=pc_level)
    return {"changed": out, "blocked": blocked}
