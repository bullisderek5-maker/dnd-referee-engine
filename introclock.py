"""introclock.py (FB-168, the DM 2026-11-22): the COMPANION INTRODUCTION CLOCK. CORE module: no campaign names in code; per-scope values live in
companions.json -> "introclock" (DM-only, FB-152: nothing here is ever shown or counted down to players).

Model (Baldur's Gate 3 as the mirror):
  * ANCHOR: the campaign's start point (Gatekeep = arrival at the the gate; the demo setting = first departure from port).
  * OPENING WAVE ("off the beach"): about half the cast arrives inside the first `wave_days` (7 to 10 game days), STAGGERED, never flooded.
  * LATER SLOTS ("Act 2 / Act 3" arrivals): the rest are spread across the campaign at arbitrary clocks (`later_gap_days` apart, rolled),
    each editable by hand (`companion clock set <slot> <t>`).
  * Each slot is a POCKET of time around its target.  Priority rises as the target nears and, past it, follows Ask-Tell-Make (SOP-052):
        DORMANT  pocket not open yet
        ASK      pocket open (target - pocket_hours .. target): introduce at the first natural opening (rest, new area, town, after a fight)
        TELL     0 .. make_after_hours past target: the introduction is live; the companion ladder (rungs 1-2) pushes it into the scene
        MAKE     past make_after_hours: force it (ladder rungs 3-4, fiat, no skip)
        CRITICAL past critical_hours: the narrator places them at the very next scene, before anything else
  * Only ONE introduction ladder runs at a time (no flood).  The next slot activates when the current one is engaged; a waiting slot still
    ages, so a blocked queue shows as TELL/MAKE and is reported, never silently missed.
The micro-escalation inside a live introduction is the existing companion ladder (companion.py, rungs 0-4, hours); this module is the macro clock.
"""
import math

DAY = 86400
HOUR = 3600
MET = ("introduced", "noticed", "engaged", "promoted", "joined", "retired")
WAITING = ("pool", "drawn", "scheduled")
DEFAULTS = {"wave_share": 0.55, "wave_days": 10, "later_gap_days": [10, 21], "pocket_hours": 24, "make_after_hours": 12, "critical_hours": 48, "jitter": 0.3}


def cfg(st):
    return dict(DEFAULTS, **((st.get("introclock") or {}).get("config") or {}))


def _met(st):
    return [cid for cid, s in st["state"].items() if s["status"] in MET]


def _active_id(st):
    """The candidate whose introduction ladder is running (drawn/scheduled/cued, not yet engaged), or None."""
    ab = st.get("ab_test") or {}
    if ab.get("draw") and not ab.get("first_engagement") and ab.get("status") in ("drawn", "scheduled", "cued"):
        return ab["draw"]["id"]
    return None


def plan(st, rl, anchor_t, anchor_label="", now_t=None, **over):
    """Build (or rebuild) the slot plan from the anchor.  Met candidates fill the earliest slots; the running introduction keeps its own slot."""
    c = dict(DEFAULTS, **over)
    total = len(st["state"])
    n_wave = max(1, math.ceil(total * c["wave_share"]))
    met = _met(st)
    act = _active_id(st)
    span = c["wave_days"] * DAY
    step = span / n_wave
    slots = []
    for i in range(n_wave):
        base = anchor_t + step * (i + 0.5)
        j = rl.roll(f"1d{max(2, int(step * c['jitter'] * 2 // HOUR) + 1)}", who="companion", context=f"introclock: wave slot {i + 1} jitter (hours)")["total"]
        t = int(base - step * c["jitter"] + (j - 1) * HOUR)
        slots.append({"slot": f"W{i + 1}", "phase_group": "opening_wave", "target_t": max(anchor_t, t)})
    t = slots[-1]["target_t"] if slots else anchor_t
    lo, hi = c["later_gap_days"]
    for k in range(total - n_wave):
        g = rl.roll(f"1d{hi - lo + 1}", who="companion", context=f"introclock: later slot {k + 1} gap (days)")["total"] + lo - 1
        t = max(t + g * DAY, anchor_t + span + DAY)
        slots.append({"slot": f"L{k + 1}", "phase_group": "later", "target_t": int(t)})
    slots.sort(key=lambda s: s["target_t"])
    fill = sorted(met, key=lambda cid: _met_t(st, cid))
    for s in slots:
        s.update({"filled_by": None, "activated_t": None})
    for s, cid in zip(slots, fill):
        s["filled_by"], s["activated_t"], s["prefilled"] = cid, _met_t(st, cid), True
    if act:
        sc = (st["ab_test"].get("schedule") or {})
        free = [s for s in slots if not s["filled_by"]]
        if free:
            free[0]["filled_by"], free[0]["activated_t"] = act, sc.get("t")
            free[0]["target_t"] = int(sc.get("t") or free[0]["target_t"])
    slots.sort(key=lambda s: s["target_t"])
    _relabel(slots)
    st["introclock"] = {"schema": 1, "dm_only": True, "anchor_t": int(anchor_t), "anchor_label": anchor_label,
                        "config": {k: c[k] for k in DEFAULTS}, "slots": slots, "planned_at_t": now_t, "log": (st.get("introclock") or {}).get("log", [])}
    _log(st, "plan", f"{len(slots)} slots ({n_wave} opening wave over {c['wave_days']} days, {total - n_wave} later); {len(fill)} prefilled; active={bool(act)}", now_t)
    return st["introclock"]


def _relabel(slots):
    """Slot names follow time order inside each group (W1 = earliest opening-wave slot)."""
    n = {"opening_wave": 0, "later": 0}
    for s in sorted(slots, key=lambda x: x["target_t"]):
        n[s["phase_group"]] += 1
        s["slot"] = ("W" if s["phase_group"] == "opening_wave" else "L") + str(n[s["phase_group"]])


def _met_t(st, cid):
    ev = st["state"][cid].get("events") or []
    return min([e["t"] for e in ev if "t" in e] or [0])


def _log(st, kind, text, t=None):
    st.setdefault("introclock", {}).setdefault("log", []).append({"kind": kind, "text": text, "t": t})


def phase(slot, now_t, c):
    if slot.get("filled_by") and slot.get("engaged"):
        return "DONE"
    tt = slot["target_t"]
    if now_t < tt - c["pocket_hours"] * HOUR:
        return "DORMANT"
    if now_t < tt:
        return "ASK"
    late = (now_t - tt) / HOUR
    if late < c["make_after_hours"]:
        return "TELL"
    return "MAKE" if late < c["critical_hours"] else "CRITICAL"


def _sync(st):
    """Mark slots whose candidate is now met as engaged (DONE)."""
    ic = st.get("introclock") or {}
    for s in ic.get("slots", []):
        cid = s.get("filled_by")
        if cid and st["state"].get(cid, {}).get("status") in MET:
            s["engaged"] = True


def tick(st, rl, now_t, schedule_fn=None, draw_fn=None):
    """Advance the clock: if no introduction ladder is running and the earliest open slot's pocket is open, draw a candidate at random from the
    pool and schedule it at the slot target (a past target makes the ladder start already escalated).  Returns the activation record or None."""
    ic = st.get("introclock")
    if not ic:
        return None
    _sync(st)
    c = cfg(st)
    if _active_id(st):
        return None
    open_ = [s for s in ic["slots"] if not s.get("filled_by")]
    if not open_:
        return None
    s = min(open_, key=lambda x: x["target_t"])
    if phase(s, now_t, c) == "DORMANT":
        return None
    pool = [cid for cid, v in st["state"].items() if v["status"] == "pool"]
    if not pool:
        return None
    import companion as CP
    draw_fn = draw_fn or CP.draw
    schedule_fn = schedule_fn or CP.schedule
    redraw = bool((st.get("ab_test") or {}).get("draw"))       # the previous introduction is engaged; its record is archived, its status kept
    pick = draw_fn(st, rl, redraw=redraw)["id"]                   # the existing random A/B draw from the pool (logged, auditable)
    at = max(s["target_t"], now_t) if phase(s, now_t, c) == "ASK" else s["target_t"]
    schedule_fn(st, rl, underway=at, hour=0)
    s["filled_by"], s["activated_t"] = pick, now_t
    _log(st, "activate", f"slot {s['slot']} activated ({phase(s, now_t, c)})", now_t)
    return {"slot": s["slot"], "id": pick, "target_t": s["target_t"], "phase": phase(s, now_t, c)}


def fire_now(st, rl, now_t):
    """ASK-phase opportunity: the narrator found a natural opening; bring the next slot forward to now."""
    ic = st.get("introclock") or {}
    open_ = [s for s in ic.get("slots", []) if not s.get("filled_by")]
    if not open_ or _active_id(st):
        return None
    s = min(open_, key=lambda x: x["target_t"])
    s["target_t"] = int(now_t)
    _log(st, "fire", f"slot {s['slot']} brought forward to now (opportunity)", now_t)
    return tick(st, rl, now_t)


def status(st, now_t):
    """DM-only health report: pace vs plan, every slot's phase, the worst priority, and whether the queue is blocked."""
    ic = st.get("introclock")
    if not ic:
        return {"planned": False, "health": "NO CLOCK: run `companion clock plan --anchor <t>`"}
    _sync(st)
    c = cfg(st)
    rows = []
    for s in sorted(ic["slots"], key=lambda x: x["target_t"]):
        p = "DONE" if s.get("engaged") else ("LIVE " + phase(s, now_t, c)) if s.get("filled_by") else phase(s, now_t, c)
        rows.append({"slot": s["slot"], "group": s["phase_group"], "target_t": s["target_t"], "hours_to_target": round((s["target_t"] - now_t) / HOUR, 1), "phase": p,
                     "who": s.get("filled_by")})
    due_by_now = sum(1 for s in ic["slots"] if s["target_t"] <= now_t)
    done = sum(1 for s in ic["slots"] if s.get("engaged"))
    order = ["DONE", "DORMANT", "ASK", "TELL", "MAKE", "CRITICAL"]
    worst = max((r["phase"].replace("LIVE ", "") for r in rows if r["phase"] != "DONE"), key=order.index, default="DONE")
    blocked = bool(_active_id(st)) and any(phase(s, now_t, c) in ("TELL", "MAKE", "CRITICAL") for s in ic["slots"] if not s.get("filled_by"))
    health = "OK" if worst in ("DONE", "DORMANT", "ASK") else "PUSH" if worst == "TELL" else "FORCE"
    return {"planned": True, "anchor_t": ic["anchor_t"], "anchor_label": ic.get("anchor_label"), "elapsed_h": round((now_t - ic["anchor_t"]) / HOUR, 1),
            "due_by_now": due_by_now, "met": done, "pace": done - due_by_now, "worst": worst, "health": health, "queue_blocked": blocked, "slots": rows}
