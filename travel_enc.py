#!/usr/bin/env python3.11
"""travel_enc.py (B1): the TRAVEL ENCOUNTER GENERATOR.  One roll per travel leg and one per night camp, typed entries
(sign, creature, weather, npc, landmark, hazard), repeat memory, a day-based pity timer, decoupled from the pack alert meter.

OPT-IN, OFF BY DEFAULT: campaign_cfg `travel_encounters: {"enabled": true, ...}`.  Absent or disabled = every hook returns [] and the
game dict is untouched.  State lives in game["travel_enc"].  Every roll is the engine's logged weighted draw (roller.draw).

Output rule: each beat yields TWO facts.  TRAVEL_ENCOUNTER is player-safe (sensory text only).  TRAVEL_ENCOUNTER_DM is dm_only
(DC, skill, creature pool, hostility, follow-up).  Nothing player-visible names a DC, a timer or a meter.

Acceptance numbers (Journey Encounter Simulation report 2026-11-08, section 8): 9-day trip, mean ~4.6 beats, P(0)=0,
P(3..5) ~85%, ~1.0 hostile per trip (P>=1 ~66%), P(deadly) ~6%, never 3 consecutive quiet days.
"""
import json, math, os

DEFAULTS = {
    "enabled": False,
    "base": 0.35,              # chance that a given travel day carries a beat
    "pity_step": 0.25,         # added per consecutive quiet day
    "force_after": 2,          # after this many quiet days the next day's first roll is a certain beat
    "rolls_per_day": 3,        # 2 legs + 1 camp: the per-roll chance is spread so a normal day totals `base`
    "daily_cap": 1,            # at most this many beats per game day
    "repeat_mult": 0.3,        # weight multiplier for an entry seen in the last `repeat_window` beats
    "repeat_window": 6,
    "follow_mult": 4.0,        # weight multiplier for the follow_up of the previous beat
    "type_weights": {"creature": 28, "hazard": 20, "weather": 10, "npc": 18, "sign": 15, "landmark": 15},
    "band_weights": {"trivial": 10, "low": 36, "moderate": 30, "high": 18, "deadly": 6},   # FB-137 mix
    "deadly_cap_days": 8,      # at most one deadly hostile beat per this many days (redrawn as high)
    "replace_wander": True,    # drop the clock's hourly one-line WANDER facts from travel and rest output while this is on
    "camp_offset_s": 8 * 3600, # a night camp is dated by the time the rest began (rest end minus this)
    "leg_seconds": 5 * 3600,   # a travel call longer than this is split into several legs
    "max_legs": 12,
}
KINDS = ("leg", "camp")


def _static_table():
    import common
    with open(common.static_path("tables", "travel_encounters.json"), encoding="utf8") as fh:
        return json.load(fh)["entries"]


def config(cfg=None):
    """-> merged config dict, or None when the campaign has not opted in.  `cfg` may be a CampaignCfg, a dict, or None (= active scope)."""
    raw = None
    try:
        if cfg is None:
            import scope
            cfg = scope.campaign_cfg()
        raw = cfg.get("travel_encounters") if hasattr(cfg, "get") else None
    except Exception:
        raw = None
    if not isinstance(raw, dict) or not raw.get("enabled"):
        return None
    c = {**DEFAULTS, **{k: v for k, v in raw.items() if k != "table"}}
    c["type_weights"] = {**DEFAULTS["type_weights"], **(raw.get("type_weights") or {})}
    c["band_weights"] = {**DEFAULTS["band_weights"], **(raw.get("band_weights") or {})}
    c["_table_inline"] = raw.get("table")
    return c


def table(c):
    if c.get("_table_inline"):
        return list(c["_table_inline"])
    try:                                                    # a scope's own table beats the engine default
        import scope
        p = os.path.join(scope.scope_dir(scope.active()), "travel_table.json")
        if os.path.exists(p):
            with open(p, encoding="utf8") as fh:
                return json.load(fh)["entries"]
        import common
        reg = (scope.registry().get(scope.active()) or {})
        pp = os.path.join(common.ENGINE_DIR, "packs", reg.get("pack") or scope.active(), "_dm_only", "travel_table.json")
        if os.path.exists(pp):                                  # a pack may ship its own table (the primary pack does)
            with open(pp, encoding="utf8") as fh:
                return json.load(fh)["entries"]
    except Exception:
        pass
    return _static_table()


def new_state():
    return {"schema": 1, "day": None, "rolls_today": 0, "beats_today": 0, "quiet_days": 0, "recent": [], "last": None,
            "deadly_day": None, "beats": 0, "history": []}


def state_of(g):
    st = g.setdefault("travel_enc", new_state())
    for k, v in new_state().items():
        st.setdefault(k, v)
    return st


def _day(t):
    return int(t // 86400)


def _roll_day(st, day):
    """Move the day counter; a day with rolls and no beat is a quiet day."""
    if st["day"] == day:
        return
    if st["day"] is not None and st["rolls_today"] > 0:
        st["quiet_days"] = 0 if st["beats_today"] > 0 else st["quiet_days"] + 1
    st["day"], st["rolls_today"], st["beats_today"] = day, 0, 0


def per_roll_chance(c, quiet_days):
    p_day = min(1.0, c["base"] + c["pity_step"] * quiet_days)
    return 1.0 - (1.0 - p_day) ** (1.0 / max(1, c["rolls_per_day"]))


def _eligible(entries, kind, terrain):
    out = []
    for e in entries:
        if kind not in (e.get("when") or KINDS):
            continue
        tr = e.get("terrain") or ["any"]
        if "any" not in tr and terrain not in tr:
            continue
        out.append(e)
    return out


def _weights(c, st, pool):
    recent = st["recent"][-c["repeat_window"]:]
    follow = st.get("pending_follow")
    w = {}
    for e in pool:
        x = float(e.get("w", 1))
        if e["id"] in recent:
            x *= c["repeat_mult"]
        if follow and e["id"] == follow:
            x *= c["follow_mult"]
        w[e["id"]] = x
    return w


def roll_point(roller, st, c, kind, t, entries=None, terrain="road", who="travel_enc"):
    """One roll point (a leg or a night camp) at game time t.  Mutates `st`; returns a list of beat dicts (0 or 1 normally).
    The pure core: no game dict, no scope, no I/O besides the supplied table."""
    entries = entries if entries is not None else _static_table()
    day = _day(t)
    _roll_day(st, day)
    st["rolls_today"] += 1
    if st["beats_today"] >= c["daily_cap"]:
        return []
    forced = st["quiet_days"] >= c["force_after"] and st["beats_today"] == 0 and st["rolls_today"] == 1
    if forced:
        hit = True
    else:
        p = per_roll_chance(c, st["quiet_days"])
        hit = roller.draw({"event": p, "none": 1.0 - p}, who=who, context=f"travel encounter ({kind})")[0] == "event"
    if not hit:
        return []
    pool = _eligible(entries, kind, terrain)
    if not pool:
        return []
    tw = {}
    for e in pool:
        tw[e["type"]] = c["type_weights"].get(e["type"], 10)
    typ = roller.draw(tw, who=who, context="travel encounter type")[0]
    cand = [e for e in pool if e["type"] == typ]
    eid = roller.draw(_weights(c, st, cand), who=who, context=f"travel encounter entry ({typ})")[0]
    e = next(x for x in cand if x["id"] == eid)
    band = None
    if e.get("hostile"):
        bw = dict(c["band_weights"])
        if st.get("deadly_day") is not None and day - st["deadly_day"] < c["deadly_cap_days"]:
            bw["high"] = bw.get("high", 0) + bw.pop("deadly", 0)       # at most one deadly per trip window
        band = roller.draw(bw, who=who, context="travel encounter band")[0]
        if band == "deadly":
            st["deadly_day"] = day
    beat = {"id": e["id"], "type": e["type"], "kind": kind, "day": day, "t": int(t), "band": band, "hostile": bool(e.get("hostile")),
            "player": e["player"], "dm": dict(e.get("dm") or {}), "follow_up": e.get("follow_up")}
    st["beats_today"] += 1
    st["beats"] += 1
    st["recent"].append(e["id"]); del st["recent"][:-24]
    st["last"] = e["id"]
    st["pending_follow"] = e.get("follow_up")
    st["history"].append({k: beat[k] for k in ("id", "type", "kind", "day", "band")}); del st["history"][:-60]
    return [beat]


def facts_of(beat):
    pl = {"type": "TRAVEL_ENCOUNTER", "kind": beat["kind"], "beat": beat["type"], "text": beat["player"]}
    dm = {"type": "TRAVEL_ENCOUNTER_DM", "dm_only": True, "id": beat["id"], "beat": beat["type"], "hostile": beat["hostile"], "band": beat["band"],
          "detail": beat["dm"], "follow_up": beat["follow_up"],
          "hint": ("run encounter-plan at this band" if beat["hostile"] else None)}
    return [pl, dm]


def strip_wander(facts, c):
    return [f for f in facts if f.get("type") != "WANDER"] if (c and c.get("replace_wander")) else facts


# ---------------------------------------------------------------- hooks (kept tiny; called from session_v21.travel and rest.run_rest)
def on_travel(roller, g, t0, secs, terrain="road", cfg=None):
    """After a `travel` call that took `secs` starting at t0.  Returns facts ([] when the campaign has not opted in)."""
    c = config(cfg)
    if not c:
        return []
    st = state_of(g)
    ents = table(c)
    legs = max(1, min(c["max_legs"], int(round(secs / float(c["leg_seconds"])))))
    out = []
    for i in range(legs):
        t = t0 + (i + 0.5) * secs / legs
        for b in roll_point(roller, st, c, "leg", t, ents, terrain):
            out += facts_of(b)
    return out


def on_camp(roller, g, cfg=None):
    """After a long rest (the night camp).  Dated by the time the rest began (g['t'] is the rest END)."""
    c = config(cfg)
    if not c:
        return []
    st = state_of(g)
    out = []
    for b in roll_point(roller, st, c, "camp", g["t"] - c["camp_offset_s"], table(c)):
        out += facts_of(b)
    return out


def enabled(cfg=None):
    return config(cfg)


def summary(g):
    st = (g or {}).get("travel_enc") or new_state()
    return {"beats": st["beats"], "quiet_days": st["quiet_days"], "recent": st["recent"][-6:]}
