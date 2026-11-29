#!/usr/bin/env python3.11
"""rest.py (FB-47): THE REST ENGINE for 'the demo campaign' (scope demo_harbor ONLY; inert in every other scope, so the mountain campaign is unaffected).

RESTS ARE NOT SAFE.  `rest short|long` still gives the normal 2024 benefits (hit dice, slots, healing, features) through game.do_rest, but first the engine
draws what the sleep is like from a weighted table (data/tables/rest_events.json + packs/<pack>/_dm_only/rest_events.json):
  nothing | a dream or nightmare | a visitor | a watch event | a crew moment | the weather or the place | boarders | a sea event | sabotage | a gift or omen.

NARRATOR ESCAPE-HATCH (clockfix 2026-11-28): `rest short|long --safe` (aliases --peaceful / --quiet) forces ONE guaranteed clean rest - it
bypasses the event draw for that rest only (equivalent to a DM-forced 'none'): the quiet "nothing stirs / the night passes" outcome, FULL
benefits, and the clock advances the full duration. Use it when the fiction clearly warrants it (a safe harbor, a trusted watch standing
guard, a capstone beat). It is OPT-IN: without the flag the default is unchanged and rests are still NOT safe. (--no-event does the same thing
with a plainer name; --safe is the narrator-facing, intention-revealing spelling.)
Every draw goes through the dice service (logged weighted draws).  Weights depend on WHERE the party sleeps, the pack's threat clocks, crew unrest (crewpay) and
wavering loyalty (crewmotive), a posted watch, the ship camp's threat report (ship_camp, read-only), and a BG3 cooldown (never every night, never a long silence).

2024 SRD 5.2.1 'Interrupting the Rest' (verified with rules_lookup / the SRD text): a Long Rest is stopped by Initiative, a spell above a cantrip, any damage, or 1 hour of
exertion; if you rested at least 1 hour before the interruption you gain the benefits of a SHORT rest, less than 1 hour gives nothing.  HOUSE (the DM, 'unless resumed'):
`rest long --resume` credits the hours already slept after a peaceful interruption (resume.enabled in the table; false = strict RAW).

OUTPUT: a player-safe REST_EVENT fact (what the player perceives) and a dm_only REST_EVENT_DM fact (truth, checks, encounter hint, crew picked, advisories).
Nothing here starts an encounter, ticks a clock or changes loyalty by itself: it hands the narrator the fact and the exact command to run.

HOOKS FOR OTHER MODULES (ship camp etc.):  rest.get_where()/set_where(loc) | rest.set_external(source, {category: multiplier}) | rest.roll_event(...) | rest.odds(...)
| rest.add_listener(fn(record)) called after every rest/sleep draw.
COMPANION HOOK NOTE (FB-48b, not wired in code): if a companion introduction is due while the hero sleeps, the rest event must CARRY it.  Before drawing, the caller may ask
`companion.rest_carry(st, now_t)` (read-only; None or {carry, id, seed, category_hint}); if it returns a dict, force the `visitor` or `watch event` category, stage the seed, then
run `cli.py companion cue --rung 2` so the escalation ladder records that rung 2 happened.  Nothing in rest.py imports companion.
"""
import os, sys, json, re, time

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
PACK_ID = "demo_harbor"
FILE = "rest.json"
SECTIONS = "ABCDEFGHIJKLMNOP"
LISTENERS = []
SLEEP_WORDS = re.compile(r"\b(sleep|sleeps|sleeping|slumber|nap|bed|turn(?:s|ing)? in|retire|camp(?:s|ing)? for the night|overnight|asleep|doss)\b", re.I)


class RestError(Exception):
    pass


def _scope():
    import scope
    return scope


def _sid():
    """The ACTIVE campaign scope (falls back to the primary scope id only when none is active): FB-100, no sea-only data in other campaigns."""
    try:
        return _scope().active() or SCOPE_ID
    except Exception:
        return SCOPE_ID


def _pack():
    """The active campaign's pack id from its config (falls back to the primary pack)."""
    try:
        return _scope().campaign_cfg().get("pack") or PACK_ID
    except Exception:
        return PACK_ID


def gated(sid=None):
    try:
        return _scope().campaign_cfg(sid or _scope().active()).enabled("rest")
    except Exception:
        return False


def path(sid=None):
    return os.path.join(_scope().scope_dir(sid or _sid()), FILE)


def add_listener(fn):
    if fn not in LISTENERS:
        LISTENERS.append(fn)


# ---------------------------------------------------------------- tables
_T = {"mt": None, "d": None}


def tables():
    import common
    gp = common.static_path("tables", "rest_events.json")
    pp = os.path.join(ENGINE_DIR, "packs", _pack(), "_dm_only", "rest_events.json")
    mt = (os.path.getmtime(gp), os.path.getmtime(pp) if os.path.exists(pp) else 0)
    if _T["mt"] != mt:
        gen = json.load(open(gp, encoding="utf8"))
        entries = [dict(e, src="engine") for e in gen.get("generic_entries", [])]
        if os.path.exists(pp):
            _pk = json.load(open(pp, encoding="utf8"))
            if _pk.get("exclude_generic"):                                         # FB-142: a campaign with its own table drops the ship-flavored generic entries
                ex = _pk["exclude_generic"]
                entries = [e for e in entries if ex is not True and e["id"] not in ex]
            entries += [dict(e, src="pack") for e in _pk.get("entries", [])]
            import rest_tables; rest_tables.merge_pack(gen, _pk)                 # FB-142: pack locations / categories / pity timer / default place
        seen, out = set(), []
        for e in entries:
            if e["id"] in seen:
                continue
            seen.add(e["id"]); out.append(e)
        gen["entries"] = out
        _T["d"], _T["mt"] = gen, mt
    return _T["d"]


def entry_by_id(eid):
    return next((e for e in tables()["entries"] if e["id"] == eid), None)


def _pack_clock_segments():
    p = os.path.join(ENGINE_DIR, "packs", _pack(), "_dm_only", "clock_table.json")
    try:
        return {c["id"]: c.get("segments", 0) for c in json.load(open(p, encoding="utf8")).get("clocks", [])}
    except Exception:
        return {}


# ---------------------------------------------------------------- state
def new_state():
    return {"schema": 1, "scope": _sid(), "dm_only": True, "where": tables().get("default_where", "ship_anchor"), "watch": [], "armed": None, "interrupted": None, "history": [],
            "quiet_streak": 0, "last_night_event": False, "used_once": [], "external": {}, "last_long_t": None, "log": []}


def load(sid=None, create=True):
    p = path(sid)
    try:
        with open(p, encoding="utf8") as fh:
            st = json.load(fh)
    except FileNotFoundError:
        if not create:
            return None
        st = new_state()
        save(st, sid)
        return st
    for k, v in new_state().items():
        st.setdefault(k, v)
    return st


def save(st, sid=None):
    p = path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def _log(st, kind, text, **kw):
    st["log"].append({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, "text": text, **kw})
    del st["log"][:-300]


def get_where():
    return load()["where"]


def set_where(loc):
    t = tables()
    if loc not in t["locations"]:
        raise RestError(f"unknown location {loc!r}; use {', '.join(t['locations'])}")
    st = load(); st["where"] = loc; _log(st, "where", f"resting place set to {loc}"); save(st)
    return loc


def set_external(source, mults):
    """Hook for the ship camp (or anyone): {category: multiplier} applied to category weights until replaced. {} clears. Persisted."""
    st = load()
    if mults:
        st["external"][source] = {k: float(v) for k, v in mults.items()}
    else:
        st["external"].pop(source, None)
    _log(st, "external", f"{source}: {mults or 'cleared'}"); save(st)
    return st["external"]


# ---------------------------------------------------------------- context (read-only)
def section_letter(xp_now):
    try:
        import xpledger
        s = xpledger.section_for(xp_now)
        return s["id"] if s else None
    except Exception:
        return None


def _pack_flags(st):
    return (((st or {}).get("campaign") or {}).get("pack") or {}).get("flags") or {}


def context(sess, pst, g, rst=None):
    """Everything the weights read. Never raises; every source degrades to 'nothing known'."""
    rst = rst or load()
    cx = {"section": None, "clocks": {}, "flags": {}, "unrest": [], "wavering": [], "camp": {}, "watch": list(rst.get("watch") or []), "where": rst["where"],
          "day": int(g.get("t", 0) // 86400), "t": g.get("t", 0)}
    try:
        cx["section"] = section_letter((g.get("xp") or {}).get("xp", 0))
    except Exception:
        pass
    try:
        import rest_tables; cx["quests"] = rest_tables.quest_states(_sid())
    except Exception:
        cx["quests"] = {}
    try:
        seg = _pack_clock_segments()
        cl = ((pst.get("campaign") or {}).get("pack") or {}).get("clocks") or {}
        cx["clocks"] = {k: (min(1.0, v / seg[k]) if seg.get(k) else 0.0) for k, v in cl.items() if isinstance(v, (int, float))}
        cx["flags"] = _pack_flags(pst)
    except Exception:
        pass
    try:
        import crewpay as CP
        cp = CP.load(_sid(), create=False)
        for m in (cp or {}).get("members", []):
            if m["class"] == "hired" and m["status"] == "active" and m["grievance"] != "content":
                cx["unrest"].append({"id": m["id"], "name": m["name"], "stage": m["grievance"], "loyalty": m["loyalty"]})
    except Exception:
        pass
    try:
        import crewmotive as CM
        ms = CM.load(_sid(), create=False)
        for m in (ms or {}).get("members", []):
            if m["class"] in ("inseparable", "hired") and CM.status_of(m) in ("wavering", "breaking"):
                cx["wavering"].append({"id": m["id"], "name": m["name"], "status": CM.status_of(m)})
    except Exception:
        pass
    try:
        import ship_camp as SC
        scs = SC.load(_sid(), create=False)
        if scs:
            rep = SC.threat_report(scs, clocks=_camp_clocks(pst), sid=_sid())
            tb = tables()
            step = tb.get("camp_threat_step", 0.25)
            for tid, t in rep["threats"].items():
                cat = tb["camp_threat_map"].get(tid)
                if cat and t["level"]:
                    cx["camp"][cat] = max(cx["camp"].get(cat, 1.0), 1.0 + step * t["level"])
    except Exception:
        pass
    return cx


def _camp_clocks(pst):
    seg = _pack_clock_segments()
    cl = ((pst.get("campaign") or {}).get("pack") or {}).get("clocks") or {}
    return {k: {"segments": seg.get(k, 0), "filled": v} for k, v in cl.items()}


# ---------------------------------------------------------------- weights
def cat_weights(kind, rst, cx, hours_scale=1.0):
    """-> ({category|'none': weight}, explain). kind = short | long | sleep."""
    t = tables()
    loc = t["locations"][cx["where"]]
    explain = {}
    w = {}
    cd = t["cooldown"]
    streak_bonus = 1.0 + cd["quiet_nights_bonus"] * min(rst.get("quiet_streak", 0), cd["quiet_nights_cap"])
    after = cd["after_event_mult"] if rst.get("last_night_event") else 1.0
    posted = bool(cx.get("watch"))
    for cat, c in t["categories"].items():
        base = float(c["base"])
        parts = [f"base {base:g}"]
        if kind == "short":
            base *= c.get("short", 0.0); parts.append(f"short x{c.get('short', 0.0):g}")
        m = loc.get("cat_mult", {}).get(cat, 1.0)
        if m != 1.0:
            base *= m; parts.append(f"{cx['where']} x{m:g}")
        boost = 1.0 + sum(k * cx["clocks"].get(cid, 0.0) for cid, k in c.get("clocks", []))
        if boost != 1.0:
            base *= boost; parts.append(f"clocks x{boost:.2f}")
        if cat == "crew" and cx["unrest"]:
            f = 1.0 + 0.35 * min(3, len(cx["unrest"])); base *= f; parts.append(f"crew unrest x{f:.2f}")
        if cat == "crew" and cx["wavering"]:
            f = 1.0 + 0.15 * min(3, len(cx["wavering"])); base *= f; parts.append(f"wavering loyalty x{f:.2f}")
        if cat in cx["camp"]:
            base *= cx["camp"][cat]; parts.append(f"ship camp threat x{cx['camp'][cat]:.2f}")
        for src, mm in (rst.get("external") or {}).items():
            if cat in mm:
                base *= mm[cat]; parts.append(f"{src} x{mm[cat]:g}")
        if posted and cat in t["watch"]["posted_mult"]:
            base *= t["watch"]["posted_mult"][cat]; parts.append(f"watch posted x{t['watch']['posted_mult'][cat]:g}")
        if streak_bonus != 1.0 or after != 1.0:
            base *= streak_bonus * after; parts.append(f"cooldown x{streak_bonus * after:.2f}")
        base *= hours_scale
        if base > 0:
            w[cat] = round(base, 4)
        explain[cat] = "; ".join(parts)
    none = float(loc["none"]) * (t["short_rest"]["none_mult"] if kind == "short" else 1.0)
    w["none"] = round(none, 4)
    explain["none"] = f"quiet night at {cx['where']}: {none:g}"
    import rest_tables
    w = rest_tables.apply_pity(w, explain, rst, cx, kind, t, entry_weights)            # FB-142: a pack may set a pity timer (no-op otherwise)
    return w, explain


def _sec_idx(letter):
    return SECTIONS.index(letter) if letter and letter in SECTIONS else -1


def eligible(entry, cat, kind, rst, cx):
    """Entry-level filters. Returns the weight (0 = excluded) with the reasons not tracked."""
    w = float(entry.get("w", 1))
    loc = entry.get("locs", {}).get(cx["where"], 1.0)
    w *= loc
    if w <= 0:
        return 0.0
    if entry.get("min") and _sec_idx(cx["section"]) < _sec_idx(entry["min"]) and cx["section"] is not None:
        return 0.0
    if entry.get("once") and entry["id"] in rst["used_once"]:
        return 0.0
    if entry.get("flag") and not cx["flags"].get(entry["flag"]):
        return 0.0
    if entry.get("quest"):
        import rest_tables
        if not rest_tables.quest_ok(entry, cx):                                   # FB-142: quest-linked entries
            return 0.0
    if entry.get("needs") == "unpaid":
        if not cx["unrest"]:
            return 0.0
        w *= 3.0
    if entry.get("needs_clock") and cx["clocks"].get(entry["needs_clock"], 0.0) < 0.4:
        return 0.0
    if kind == "short" and entry.get("cat") in ("dream", "nightmare"):
        return 0.0
    return w


def entry_weights(cat, kind, rst, cx):
    out = {}
    for e in tables()["entries"]:
        if e["cat"] != cat:
            continue
        w = eligible(e, cat, kind, rst, cx)
        if w > 0:
            out[e["id"]] = w
    return out


def odds(kind, rst, cx, hours_scale=1.0):
    """No dice: the probability table the next draw will use (DM-only)."""
    w, why = cat_weights(kind, rst, cx, hours_scale)
    tot = sum(w.values())
    cats = {}
    for c, x in sorted(w.items(), key=lambda kv: -kv[1]):
        ew = entry_weights(c, kind, rst, cx) if c != "none" else {}
        et = sum(ew.values()) or 1
        cats[c] = {"p": round(x / tot, 4), "why": why.get(c), "entries": {k: round(v / et, 3) for k, v in sorted(ew.items(), key=lambda kv: -kv[1])} if ew else {}}
    return {"kind": kind, "where": cx["where"], "section": cx["section"], "p_event": round(1 - w.get("none", 0.0) / tot, 4), "categories": cats}


# ---------------------------------------------------------------- the draw
def roll_event(roller, kind, rst, cx, forced=None, hours_scale=1.0, who="rest"):
    """Draw one night's (or hour's) event. forced = entry id | 'none' (a DM-forced draw, logged). Returns the draw record."""
    t = tables()
    rec = {"kind": kind, "where": cx["where"], "section": cx["section"], "forced": bool(forced)}
    if forced:
        if forced == "none":
            rec.update(cat="none", entry=None, why="forced quiet night")
            return rec
        e = entry_by_id(forced)
        if not e:
            raise RestError(f"unknown rest event {forced!r}; `rest-events list` shows the ids")
        rec.update(cat=e["cat"], entry=e, why="forced by the DM")
        roller.draw({forced: 1}, who=who, context=f"rest event FORCED by the DM: {forced}")
        return rec
    w, _ = cat_weights(kind, rst, cx, hours_scale)
    cat = roller.draw(w, who=who, context=f"{kind} rest at {cx['where']}: what does the night bring? (category)")[0]
    rec["cat"] = cat
    if cat == "none":
        rec["entry"] = None
        return rec
    ew = entry_weights(cat, kind, rst, cx)
    if not ew:
        rec["cat"], rec["entry"], rec["why"] = "none", None, f"no eligible {cat} entry here"
        return rec
    eid = roller.draw(ew, who=who, context=f"{kind} rest: which {cat} event")[0]
    rec["entry"] = entry_by_id(eid)
    return rec


def pick_crew(roller, entry, cx):
    """For crew events: who. Grievance -> the unpaid; loyalty -> the wavering first, else any crew. Logged draw."""
    mode = entry.get("crew")
    if not mode:
        return None
    try:                                   # FB-132: outside the sea, "crew" means this campaign's own engine-run companions, never the ship's people
        sc = _scope()
        if sc.active() and sc.active() != SCOPE_ID:
            names = {r["id"]: r.get("name", r["id"]) for r in (sc.campaign_cfg().get("party_roster") or []) if r.get("control") == "engine"}
            if not names:
                return None
            pick = roller.draw({k: 1 for k in names}, who="rest", context=f"rest moment: which companion ({mode})")[0]
            return {"id": pick, "name": names[pick]}
    except Exception:
        pass
    if mode == "grievance" and cx["unrest"]:
        pool = {m["id"]: {"ultimatum": 4, "demanding": 3, "grumbling": 2}.get(m["stage"], 1) for m in cx["unrest"]}
        names = {m["id"]: m["name"] for m in cx["unrest"]}
    elif mode == "loyalty" and cx["wavering"]:
        pool = {m["id"]: (2 if m["status"] == "breaking" else 1) for m in cx["wavering"]}
        names = {m["id"]: m["name"] for m in cx["wavering"]}
    elif mode == "grievance":
        names = {f"hand_{i}": f"Deckhand {i}" for i in range(1, 7)}
        pool = {k: 1 for k in names}
    else:
        names = {f"hand_{i}": f"Deckhand {i}" for i in range(1, 7)}
        pool = {k: 1 for k in names}
    pick = roller.draw(pool, who="rest", context=f"rest crew moment: which crew member ({mode})")[0]
    return {"id": pick, "name": names.get(pick, pick)}


# ---------------------------------------------------------------- outcome of a draw
def outcome(roller, kind, draw, rst, cx, resume_hours=0):
    """What the event does to the rest. -> dict(benefit, hours, minutes, interrupted, restless, resumable)."""
    t = tables()
    e = draw["entry"]
    base = {"benefit": "full" if kind == "long" else "short", "hours": 8 if kind == "long" else 1, "minutes": 60 if kind == "short" else 480, "interrupted": False, "restless": False,
            "resumable": False, "hour_roll": None}
    if resume_hours:
        base["resumed_from_hours"] = resume_hours
    if not e:
        return base
    wake = e.get("wake", "none")
    if wake == "restless":
        base["restless"] = kind == "long"
        return base
    if wake != "wake":
        return base
    base["interrupted"] = True
    if kind == "short":
        r = roller.roll(t["short_rest"]["interrupt_minutes_dice"], who="rest", context="short rest interrupted: minutes in")["total"] * 10
        base.update(benefit="none", minutes=r, hours=0, resumable=False, hour_roll=r)
        return base
    hr = roller.roll(t["long_rest"]["interrupt_hour_dice"], who="rest", context="long rest interrupted: hours slept before waking")["total"]
    total = hr + resume_hours
    base.update(hour_roll=hr, hours=min(total, 7))
    if e.get("timing") == "dawn":
        base["interrupted"] = False
        return base
    if total >= 1:
        base.update(benefit="short", minutes=max(10, int(hr * 60)))
    else:
        base.update(benefit="none", minutes=10)
    base["resumable"] = bool(e.get("resumable")) and t["resume"]["enabled"]
    return base


def _hours_text(h):
    return f"{h} hour{'s' if h != 1 else ''}"


# ---------------------------------------------------------------- packets (narrator-ready)
def packet(entry, rec, oc, crew, cx, kind):
    """-> (player_safe_fact, dm_only_fact). The player fact carries NOTHING but what the character perceives."""
    if not entry:
        ptxt = "The night passes. Nothing stirs." if kind == "long" else "The hour passes quietly."
        pl = {"type": "REST_EVENT", "kind": kind, "outcome": "quiet", "what": ptxt, "rest_result": "full benefits" if kind == "long" else "short-rest benefits"}
        dm = {"type": "REST_EVENT_DM", "dm_only": True, "kind": kind, "outcome": "quiet", "where": rec["where"], "forced": rec.get("forced", False), "why": rec.get("why")}
        return pl, dm
    if oc["interrupted"]:
        res = ("the rest was interrupted before an hour passed: no benefits" if oc["benefit"] == "none" else
               f"the long rest was interrupted after {_hours_text(oc['hours'])}: SHORT-REST benefits only" if kind == "long" else "the short rest was interrupted: no benefits")
    elif oc["restless"]:
        res = "a restless night: the long rest completes, but Exhaustion is not reduced and no Hit Dice are regained"
    else:
        res = "full benefits" if kind == "long" else "short-rest benefits"
    pl = {"type": "REST_EVENT", "kind": kind, "outcome": "event", "event_kind": tables()["categories"][entry["cat"]]["label"], "what": entry["player"], "rest_result": res,
          "interrupted": oc["interrupted"], "resumable": oc["resumable"], "at": f"{_hours_text(oc['hours'])} in" if oc["interrupted"] and kind == "long" else ("at waking" if entry.get("timing") == "dawn" else None)}
    if entry.get("gift"):
        pl["gift"] = entry["gift"]
    sugg = []
    if crew:
        if entry.get("crew") == "grievance":
            sugg += [f"crew-pay status", f"crew-pay pay {crew['id']}"]
        sugg.append(f"crew-motives show {crew['id']}")
        if entry.get("motive"):
            sugg.append(f"crew-motives event {crew['id']} {entry['motive']}")
    if entry.get("encounter"):
        sugg.append(f"pack-spawn {entry['encounter']}   (suggested; start it only if the narrator rules the encounter happens)")
    dm = {"type": "REST_EVENT_DM", "dm_only": True, "kind": kind, "outcome": "event", "id": entry["id"], "cat": entry["cat"], "where": rec["where"], "section": rec.get("section"),
          "forced": rec.get("forced", False), "truth": entry.get("dm"), "checks": entry.get("checks"), "clue": entry.get("clue"), "encounter_hint": entry.get("encounter"),
          "crew": crew, "gift": entry.get("gift"), "interrupted": oc["interrupted"], "hours_slept": oc["hours"] if kind == "long" else None, "benefit_applied": oc["benefit"],
          "restless": oc["restless"], "resumable": oc["resumable"], "suggested_commands": sugg,
          "voice": "Narrate the event in the 000c voice; the dream text is the character's own experience, never explain it. Do not confirm any DM-only truth. Run no clock or loyalty change unless the narrator rules it."}
    return pl, dm


def _record_listeners(record):
    try:                                                            # FB-64: the fatigue model learns every sleep block (inert outside the primary scope; never raises)
        import fatigue
        fatigue.on_rest_record(record)
    except Exception:
        pass
    for fn in list(LISTENERS):
        try:
            fn(record)
        except Exception:
            pass


# ---------------------------------------------------------------- the rest command
def _snapshot_restless(sess, party):
    snap = {}
    for pid in party:
        if sess.creatures.exists(pid):
            rec = sess.creatures.get(pid).d
            hd = rec["resources"].get("Hit Dice", {})
            snap[pid] = {"exh": [dict(c) for c in rec["conditions"] if c["name"] == "exhaustion"], "hd": hd.get("cur")}
    return snap


def _apply_restless(sess, snap):
    notes = []
    for pid, s0 in snap.items():
        rec = sess.creatures.get(pid).d
        rec["conditions"] = [c for c in rec["conditions"] if c["name"] != "exhaustion"] + s0["exh"]
        if s0["hd"] is not None and "Hit Dice" in rec["resources"]:
            rec["resources"]["Hit Dice"]["cur"] = min(rec["resources"]["Hit Dice"]["cur"], s0["hd"])
        sess.creatures.save(rec)
        notes.append(pid)
    return notes


def run_rest(ctx, sess, a, out):
    """Called from cli_v2.cmd_rest when gated. Returns out(...)."""
    import xpledger as XL
    t = tables()
    kind = a.kind
    rst = load()
    if getattr(a, "where", None):
        if a.where not in t["locations"]:
            return out(ctx, "rest", {"ok": False, "summary": f"unknown resting place {a.where!r}; use {', '.join(t['locations'])}", "facts": []})
        rst["where"] = a.where
    if getattr(a, "watch", None) is not None:
        rst["watch"] = [w.strip() for w in a.watch.split(",") if w.strip()] if a.watch.lower() not in ("none", "off", "") else []
    pst, g = sess.peek()
    cx = context(sess, pst, g, rst)
    hook_facts = []
    try:
        import rest_hooks; hook_facts += rest_hooks.before(sess, rst, g, cx, kind)         # A5 (opt-in): ecology multipliers into the draw
    except Exception:
        pass
    forced = getattr(a, "event", None)
    forced_by = "--event" if forced else None
    if getattr(a, "no_event", False):
        forced, forced_by = "none", "--no-event"
    if getattr(a, "safe", False):                        # narrator escape-hatch (clockfix 2026-11-28): a GUARANTEED clean rest.
        forced, forced_by = "none", "--safe"             # overrides any event draw/arming -> forced 'none' => quiet night, FULL benefits, full clock (run_rest's full-benefit path). One rest only; default stays "rests are not safe".
    if not forced and rst.get("armed"):
        forced, forced_by = rst["armed"], "rest-events force"
        rst["armed"] = None
    resume_hours = 0
    if getattr(a, "resume", False):
        itr = rst.get("interrupted")
        if kind != "long" or not itr or not itr.get("resumable") or not t["resume"]["enabled"]:
            return out(ctx, "rest", {"ok": False, "summary": "nothing to resume (resume is for a Long Rest that was interrupted peacefully, house rule; strict RAW starts anew)", "facts": []})
        if g["t"] - itr["t"] > t["resume"]["window_hours"] * 3600:
            rst["interrupted"] = None; save(rst)
            return out(ctx, "rest", {"ok": False, "summary": "the interrupted rest is too old to resume (start a new Long Rest)", "facts": []})
        resume_hours = itr["hours"]
    draw = roll_event(sess.roller, kind, rst, cx, forced=forced)
    if forced_by:
        _log(rst, "forced", f"{kind} rest event forced via {forced_by}: {forced}")
        sess.log("FACT", data={"rest_forced": forced, "by": forced_by}, dm=True)
    oc = outcome(sess.roller, kind, draw, rst, cx, resume_hours)
    crew = pick_crew(sess.roller, draw["entry"], cx) if draw["entry"] else None
    # ---- apply the rest
    facts = []
    snap = None
    with sess.mutate("rest") as st:
        g = sess.game(st); enc = sess.ensure_encounter(st, g)
        if oc["benefit"] in ("full", "short"):
            real = "long" if oc["benefit"] == "full" else "short"
            if oc["restless"]:
                snap = _snapshot_restless(sess, g.get("party", []))
            minutes = (480 - resume_hours * 60) if (real == "long" and resume_hours) else (oc["minutes"] if oc["interrupted"] else None)
            res = sess.do_rest(st, g, enc, real, f"{max(10, int(minutes))} minutes" if minutes else None)
            facts += res["facts"]
            if real == "long":                                                       # B1: night-camp travel encounter roll (opt-in; [] unless campaign_cfg travel_encounters.enabled)
                import travel_enc as _TE
                _te = _TE.on_camp(sess.roller, g)
                if _TE.config():
                    facts = _TE.strip_wander(facts, _TE.config()) + _te
            try:
                import rest_hooks, clock as _ck; hook_facts += rest_hooks.in_mutation(sess, g, real, cx["where"], _ck.date_of(g["t"])["label"])    # A5: temp_kit restore, loot to storerooms
            except Exception:
                pass
            if real == "long" and oc["benefit"] == "full":
                try:
                    import spellprep                                                # FB-162: a shifter companion's random kit rotates on every FULL long rest (in the mutation so the log persists)
                    sp = spellprep.after_long_rest(g, sess.roller)
                    if sp:
                        hook_facts.append(sp)
                except Exception as e:
                    hook_facts.append({"type": "SPELLPREP_ERROR", "dm_only": True, "error": str(e)})
        else:
            tf = sess.charge(st, g, int(oc["minutes"]) * 60, f"{kind} rest interrupted")
            facts += tf[:1] + [f for f in tf[1:] if f["type"] in ("WANDER", "CLOCK", "CLOCK_FULL", "WEATHER", "SCHEDULED_EVENT", "SUPPLY", "TOWN_EVENT")]
        if snap:
            _apply_restless(sess, snap)
        g_t = g["t"]
    # ---- bookkeeping
    pl, dm = packet(draw["entry"], draw, oc, crew, cx, kind)
    nxt_interrupted = None
    if oc["interrupted"] and kind == "long" and oc["resumable"]:
        nxt_interrupted = {"hours": oc["hours"], "t": g_t, "entry": draw["entry"]["id"], "resumable": True}
    ev_night = bool(draw["entry"])
    rst["interrupted"] = nxt_interrupted if kind == "long" else rst.get("interrupted")
    if kind == "long" and oc["benefit"] == "full":
        rst["interrupted"] = None
        rst["last_long_t"] = g_t
    if kind == "long":
        rst["quiet_streak"] = 0 if ev_night else rst.get("quiet_streak", 0) + 1
        rst["last_night_event"] = ev_night
    if draw["entry"] and draw["entry"].get("once"):
        rst["used_once"].append(draw["entry"]["id"])
    hist = {"t": g_t, "day": int(g_t // 86400), "kind": kind, "where": cx["where"], "cat": draw["cat"], "entry": draw["entry"]["id"] if draw["entry"] else None, "benefit": oc["benefit"],
            "hours": oc["hours"], "interrupted": oc["interrupted"], "restless": oc["restless"], "forced": bool(forced), "crew": crew["id"] if crew else None}
    rst["history"].append(hist); del rst["history"][:-80]
    _log(rst, "rest", f"{kind} rest at {cx['where']}: {draw['cat']}{' ' + draw['entry']['id'] if draw['entry'] else ''} -> {oc['benefit']}")
    save(rst)
    _record_listeners(hist)
    # ---- the XP conversion (applied AT the rest)
    xfacts = []
    if oc["benefit"] in ("full", "short"):
        xfacts = XL.convert(sess, "long" if (kind == "long" and oc["benefit"] == "full") else "short", rest_id=f"{cx['day']}-{kind}-{len(rst['history'])}")
    # ---- narrator packet
    sess.log("FACT", data={"rest_event": pl})
    try:
        import rest_hooks; hook_facts += rest_hooks.after(sess, g, rst, kind, oc["benefit"])       # A5 (opt-in): companion rest_carry + affinity rest offer (dm_only advice)
    except Exception:
        pass
    allf = [pl, dm] + facts + xfacts + hook_facts
    if pl["outcome"] == "quiet":
        summ = f"{kind} rest: a quiet night, full benefits" if kind == "long" else "short rest: a quiet hour"
    else:
        summ = f"{kind} rest: {pl['event_kind']}; {pl['rest_result']}"
    return out(ctx, "rest", {"ok": True, "summary": summ, "facts": allf})


# ---------------------------------------------------------------- sleep via advance-time
def sleep_hook(sess, secs, why):
    """advance-time that is SLEEP (>= 4 hours, a sleep word in the reason): draw the night's event in the span. Gives NO rest benefits (use `rest long`). Returns facts."""
    if not gated() or secs < 4 * 3600 or not SLEEP_WORDS.search(why or ""):
        return []
    rst = load()
    pst, g = sess.peek()
    cx = context(sess, pst, g, rst)
    scale = min(1.0, secs / 28800.0)
    draw = roll_event(sess.roller, "sleep", rst, cx, hours_scale=scale)
    oc = outcome(sess.roller, "long", draw, rst, cx)
    oc["resumable"] = False
    crew = pick_crew(sess.roller, draw["entry"], cx) if draw["entry"] else None
    pl, dm = packet(draw["entry"], draw, oc, crew, cx, "long")
    pl["note"] = "advance-time sleep: no rest benefits are granted by advance-time; use `rest long` to claim a Long Rest"
    dm["note"] = pl["note"]
    if oc["interrupted"]:
        pl["at"] = f"{_hours_text(oc['hours'])} in"
    ev_night = bool(draw["entry"])
    rst["quiet_streak"] = 0 if ev_night else rst.get("quiet_streak", 0) + 1
    rst["last_night_event"] = ev_night
    if draw["entry"] and draw["entry"].get("once"):
        rst["used_once"].append(draw["entry"]["id"])
    hist = {"t": g["t"], "day": int(g["t"] // 86400), "kind": "sleep", "where": cx["where"], "cat": draw["cat"], "entry": draw["entry"]["id"] if draw["entry"] else None,
            "benefit": "none (advance-time)", "hours": oc["hours"], "interrupted": oc["interrupted"], "restless": oc["restless"], "forced": False, "crew": crew["id"] if crew else None}
    rst["history"].append(hist); del rst["history"][:-80]
    _log(rst, "sleep", f"advance-time sleep at {cx['where']}: {draw['cat']}")
    save(rst)
    _record_listeners(hist)
    sess.log("FACT", data={"rest_event": pl})
    return [pl, dm]


# ---------------------------------------------------------------- rest-events command
def cmd_rest_events(ctx, a):
    import cli_v2
    out = cli_v2.out
    sess = cli_v2.sess_of(ctx)

    def res(ok, summary, facts=None, **kw):
        return out(ctx, "rest-events", {"ok": ok, "summary": summary, "facts": facts or [], **kw})
    if not gated():
        import scope
        return res(False, f"rest-events is only available in the campaign scope {SCOPE_ID!r} (active scope: {scope.active()!r})")
    t = tables()
    act = a.action
    rst = load()
    try:
        if act == "list":
            rows = [{"id": e["id"], "cat": e["cat"], "w": e.get("w"), "wake": e.get("wake"), "min": e.get("min")} for e in t["entries"]]
            return res(True, f"{len(rows)} rest events in {len(t['categories'])} categories (DM-only detail in facts)", [{"type": "rest_events_list", "dm_only": True, "events": rows}])
        if act in ("status", "where", "watch"):
            if act == "where" and a.value:
                set_where(a.value); rst = load()
            if act == "watch" and a.value is not None:
                rst["watch"] = [] if a.value.lower() in ("none", "off") else [w.strip() for w in a.value.split(",") if w.strip()]
                _log(rst, "watch", f"watch set to {rst['watch']}"); save(rst)
            return res(True, f"resting place {rst['where']}; watch {', '.join(rst['watch']) or 'none posted'}; armed: {rst['armed'] or 'no'}; quiet nights in a row: {rst['quiet_streak']}",
                       [{"type": "rest_state", "dm_only": True, "where": rst["where"], "watch": rst["watch"], "armed": rst["armed"], "interrupted": rst["interrupted"], "quiet_streak": rst["quiet_streak"],
                         "last_night_event": rst["last_night_event"], "external": rst["external"], "locations": list(t["locations"]), "recent": rst["history"][-6:]}])
        pst, g = sess.peek()
        cx = context(sess, pst, g, rst)
        if act == "preview":
            kind = a.kind or "long"
            if a.value:
                cx["where"] = a.value
            return res(True, f"{kind} rest odds at {cx['where']} (no dice rolled; DM-only detail in facts)", [dict(odds(kind, rst, cx), type="rest_odds", dm_only=True,
                       context={k: cx[k] for k in ("section", "unrest", "wavering", "camp", "watch")}, clocks_active={k: round(v, 2) for k, v in cx["clocks"].items() if v})])
        if act == "force":
            if not a.value:
                return res(False, "usage: rest-events force <event id|none> [--kind short|long]  (arms the NEXT rest; logged; `rest-events unforce` cancels)")
            if a.value != "none" and not entry_by_id(a.value):
                return res(False, f"unknown event {a.value!r}; `rest-events list`")
            rst["armed"] = a.value; _log(rst, "armed", f"next rest forced to {a.value} by the DM"); save(rst)
            sess.log("FACT", data={"rest_event_armed": a.value}, dm=True)
            return res(True, f"the next rest will play {a.value} (DM-forced and logged)")
        if act == "unforce":
            rst["armed"] = None; _log(rst, "armed", "cleared"); save(rst)
            return res(True, "forced rest event cleared")
        if act == "packet":
            e = entry_by_id(a.value or "")
            if not e:
                return res(False, "usage: rest-events packet <event id>  (shows the narrator packet; draws nothing, changes nothing)")
            rec = {"where": cx["where"], "section": cx["section"], "forced": True}
            oc = {"benefit": "full", "hours": 8, "minutes": 480, "interrupted": e.get("wake") == "wake", "restless": e.get("wake") == "restless", "resumable": bool(e.get("resumable"))}
            if oc["interrupted"]:
                oc.update(benefit="short", hours=3, minutes=180)
            kind = a.kind or "long"
            pl, dm = packet(e, rec, oc, ({"id": "?", "name": "(drawn at the rest)"} if e.get("crew") else None), cx, kind)
            return res(True, f"packet preview for {e['id']} (nothing drawn; DM-only detail in facts)", [pl, dm])
        if act == "history":
            return res(True, f"{len(rst['history'])} rests/sleeps on record", [{"type": "rest_history", "dm_only": True, "history": rst["history"][-20:], "log": rst["log"][-15:]}])
        if act == "draw":
            kind = a.kind or "long"
            draw = roll_event(sess.roller, kind, rst, cx, forced=a.value if a.value else None)
            oc = outcome(sess.roller, kind, draw, rst, cx)
            crew = pick_crew(sess.roller, draw["entry"], cx) if draw["entry"] else None
            pl, dm = packet(draw["entry"], draw, oc, crew, cx, kind)
            dm["note"] = "DRAW ONLY (rest-events draw): no rest was taken, no time passed, state unchanged; the dice are logged"
            return res(True, f"drawn (logged, nothing applied): {draw['cat']} {draw['entry']['id'] if draw['entry'] else ''}", [pl, dm])
    except RestError as e:
        return res(False, f"ERROR: {e}")
    return res(False, f"unknown rest-events action {act}")
