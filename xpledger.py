#!/usr/bin/env python3.11
"""xpledger.py (FB-47): the ACTION LEDGER -> WEIGHTED XP, converted AT REST (scope demo_harbor ONLY; inert elsewhere).

Kingdom-Come-style growth through use, intent and risk: what the player ATTEMPTS accrues as weighted 'units' while he plays (a social win against a hard DC, a clever plan,
exploration, stealth, crafting/trading, a failure that taught something, a roleplay beat, an objective step, a solved mystery, a paid and loyal crew, a natural 20).
At a rest the pending units are CONVERTED and APPLIED to the party XP: short rest = a small chunk, long rest = the main chunk.  The narrator gets a 'You learned from:' summary.

PACE GUARANTEE (the normal 5e progression, from the pack's xp.plan; see DESIGN_RESTS_AND_XP.md):
  1 unit = one MINOR award = 2 percent of the XP gap to the next level (data/xp_config.json), so awards scale with the level by themselves.
  The pack's xp.plan splits the whole campaign into sections (A=324 XP, B=308, C=814 ...), each ending at a planned level.  The ledger is capped, per section_total:
    one short rest <= 3 percent | one long rest <= 10 percent | one game day <= 12 percent | the whole section <= 22 percent,
  and it can NEVER push total XP past the end of the current section, nor (level_up_from_ledger false) past one XP below the next level threshold: levels still come from
  milestone / objective awards.  Diminishing returns: 1st action of a group since the last long rest counts in full, 2nd half, 3rd a quarter, 4th+ nothing; the same key twice counts once.
  Combat and hazard XP are NEVER accrued here (encounter-end awards them once per encounter, halved once); quest milestones stay on `xp-award`.
Everything is logged; a conversion can be REVERSED (a correction event) and a pending action VOIDED.

HOOKS: xpledger.log_action(kind, ...) | xpledger.on_emit(ctx, command, raw_facts, out) (called from cli.emit) | xpledger.convert(sess, 'short'|'long') | xpledger.status().
"""
import os, sys, json, time

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
FILE = "xpledger.json"


class LedgerError(Exception):
    pass


def _scope():
    import scope
    return scope


def gated(sid=None):
    try:
        return _scope().campaign_cfg(sid or _scope().active()).enabled("xpledger")
    except Exception:
        return False


def _sid():
    try:
        a = _scope().active()
        if a and _scope().campaign_cfg(a).enabled("xpledger"):
            return a
    except Exception:
        pass
    return SCOPE_ID


def path(sid=None):
    return os.path.join(_scope().scope_dir(sid or _sid()), FILE)


def cfg():
    import common
    return common.load_static("tables/xp_ledger.json")


def plan():
    """The pack's xp.plan as an ordered list of sections {id, before, after, total, level_after}."""
    pl = None
    try:                                     # FB-132: a campaign may carry its own plan (cfg xp_plan); otherwise the pack's
        pl = _scope().campaign_cfg(_sid()).get("xp_plan")
    except Exception:
        pass
    if not pl:
        p = os.path.join(ENGINE_DIR, "packs", cfg().get("plan_pack", SCOPE_ID), "pack.json")
        pl = json.load(open(p, encoding="utf8"))["xp"]["plan"]
    return [{"id": k, "before": v["xp_before"], "after": v["xp_after"], "total": v["section_total"], "level_after": v["level_after"]} for k, v in pl.items()]


def section_for(xp):
    for s in plan():
        if s["before"] <= xp < s["after"]:
            return s
    pl = plan()
    return pl[0] if xp < pl[0]["before"] else None


def new_state():
    return {"schema": 1, "scope": _sid(), "entries": [], "conversions": [], "next_id": 1, "next_conv": 1, "window": 1, "day_applied": {}, "section_applied": {},
            "fail_forward_day": {}, "log": []}


def load(sid=None, create=True):
    p = path(sid)
    try:
        with open(p, encoding="utf8") as fh:
            st = json.load(fh)
    except FileNotFoundError:
        if not create:
            return None
        st = new_state(); save(st, sid)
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
    del st["log"][:-400]


# ---------------------------------------------------------------- weights
def dc_mult(dc):
    if dc is None:
        return 1.0
    m = 0.0
    for lo, mult in cfg()["dc_scale"]:
        if dc >= lo:
            m = mult
    return m


def minor_xp(level):
    import xp as XP
    return XP.tier_xp(level, "minor")


def _lead():
    try:
        for r in _scope().campaign_cfg().get("party_roster") or []:
            if r.get("pinned"):
                return r["id"]
    except Exception:
        pass
    return "pc"


def log_action(st, kind, day, key="", note="", dc=None, actor=None, source="manual", units=None):
    """Record one action. Returns {'ok', 'entry'|None, 'reason'}. Diminishing returns are applied now (visible in the entry)."""
    c = cfg()
    k = c["kinds"].get(kind)
    if not k:
        raise LedgerError(f"unknown action kind {kind!r}; use {', '.join(c['kinds'])}")
    base = float(units) if units is not None else k["units"] * dc_mult(dc)
    if base <= 0:
        return {"ok": True, "entry": None, "reason": "too easy to teach anything (DC below the scale)"}
    live = [e for e in st["entries"] if e["window"] == st["window"] and e["status"] in ("pending", "applied", "partial")]
    key = (key or "").strip().lower()
    if key and c["diminish"].get("same_key_zero") and any(e.get("key") == key and e["kind"] == kind for e in live):
        return {"ok": True, "entry": None, "reason": f"already counted this window ({key})"}
    seq = c["diminish"]["per_group_per_window"]
    n = sum(1 for e in live if c["kinds"].get(e["kind"], {}).get("group") == k["group"])
    f = seq[min(n, len(seq) - 1)]
    if f <= 0:
        return {"ok": True, "entry": None, "reason": f"diminishing returns: nothing more to learn from '{k['group']}' before the next long rest"}
    e = {"id": f"A{st['next_id']}", "kind": kind, "label": k["label"], "day": day, "window": st["window"], "key": key, "note": note, "dc": dc, "actor": actor or _lead(), "source": source,
         "base_units": round(base, 3), "factor": f, "units": round(base * f, 3), "remaining": round(base * f, 3), "status": "pending"}
    st["next_id"] += 1
    st["entries"].append(e)
    mx = c["pending"]["max_entries"]
    pend = [x for x in st["entries"] if x["status"] == "pending"]
    for x in pend[:max(0, len(pend) - mx)]:
        x["status"] = "faded"
    _log(st, "log", f"{e['id']} {kind} {e['units']}u ({note or key})", id=e["id"])
    return {"ok": True, "entry": e, "reason": ""}


# ---------------------------------------------------------------- caps (the pace guarantee)
def caps(st, level, xp_now, day, kind):
    import xp as XP
    c = cfg()["caps"]
    sec = section_for(xp_now)
    if not sec:
        return {"section": None, "avail": 0, "binding": "past the end of the plan", "per_rest": 0}
    tot = sec["total"]
    per_rest = int(tot * (c["short_pct_of_section"] if kind == "short" else c["long_pct_of_section"]))
    day_rem = int(tot * c["day_pct_of_section"]) - st["day_applied"].get(str(day), 0)
    sec_rem = int(tot * c["section_pct_of_section"]) - st["section_applied"].get(sec["id"], 0)
    ceil = sec["after"]
    if not c.get("level_up_from_ledger"):
        nxt = next((x for x in XP.table() if x > xp_now), None)
        if nxt:
            ceil = min(ceil, nxt - 1)
    ceil_rem = ceil - xp_now
    opts = {"per-rest cap": per_rest, "day cap": day_rem, "section cap": sec_rem, "plan ceiling": ceil_rem}
    binding = min(opts, key=opts.get)
    return {"section": sec["id"], "section_total": tot, "per_rest": per_rest, "day_remaining": max(0, day_rem), "section_remaining": max(0, sec_rem), "ceiling": ceil,
            "ceiling_remaining": max(0, ceil_rem), "avail": max(0, min(opts.values())), "binding": binding}


def _pending(st, kind):
    c = cfg()
    out = [e for e in st["entries"] if e["status"] in ("pending", "partial") and e["remaining"] > 0]
    if kind == "short" and c.get("short_rest_kinds_only"):
        out = [e for e in out if c["kinds"].get(e["kind"], {}).get("short")]
    return sorted(out, key=lambda e: int(e["id"][1:]))


def plan_conversion(st, level, xp_now, day, kind):
    """-> dict(award, lines, used:[(entry, units_used, xp)], caps, pending_total_xp) without changing anything."""
    cp = caps(st, level, xp_now, day, kind)
    pend = _pending(st, kind)
    mi = minor_xp(level)
    total_raw = sum(e["remaining"] for e in pend) * mi
    award = min(int(total_raw), cp["avail"])
    used, left = [], award
    cum = 0.0
    for e in pend:
        if left <= 0:
            break
        want = e["remaining"] * mi
        take = min(want, left + 0.0)
        xp_i = int(round(take))
        if xp_i <= 0:
            break
        used.append((e, round(take / mi, 3), xp_i))
        left -= take
    # rounding: make the shown lines add to the award
    if used:
        diff = award - sum(x for _, _, x in used)
        e0, u0, x0 = used[-1]
        used[-1] = (e0, u0, max(0, x0 + diff))
    return {"award": award, "used": used, "caps": cp, "pending_xp": int(total_raw), "minor": mi}


def _lesson(e):
    t = e["note"] or e["label"]
    return t[0].upper() + t[1:] if t else e["label"]


def book(st, pc, kind, day, conv_id, rest_id="", total_after=0):
    """Bookkeeping of one applied conversion (pure state change; the XP itself is applied by the caller). Used by convert() and by the pace simulation in the tests."""
    sec_id = pc["caps"].get("section")
    award = pc["award"]
    conv = {"id": conv_id, "rest": rest_id, "kind": kind, "day": day, "section": sec_id, "xp": award, "reversed": False,
            "entries": [{"id": e["id"], "units": u, "xp": x} for e, u, x in pc["used"]], "total_after": total_after}
    st["conversions"].append(conv); st["next_conv"] += 1
    st["day_applied"][str(day)] = st["day_applied"].get(str(day), 0) + award
    st["section_applied"][sec_id] = st["section_applied"].get(sec_id, 0) + award
    for e, u, x in pc["used"]:
        e["remaining"] = round(e["remaining"] - u, 3)
        e["status"] = "applied" if e["remaining"] <= 0.001 else "partial"
        e["remaining"] = max(0.0, e["remaining"])
        e.setdefault("conv", []).append(conv_id)
    _log(st, "convert", f"{conv_id} {kind} rest: +{award} XP ({pc['caps']['binding']} bound)", id=conv_id)
    return conv


# ---------------------------------------------------------------- conversion (called by the rest command)
def convert(sess, kind, rest_id=""):
    """Apply the pending ledger as XP at a rest. kind short|long. Returns narrator facts (player-safe REST_XP + dm_only REST_XP_DM)."""
    import xp as XP
    if not gated():
        return []
    st = load()
    pst, g = sess.peek()
    level = sess.party_level(g)
    day = int(g["t"] // 86400)
    led0 = g.get("xp") or {"xp": 0}
    xp_now = led0["xp"]
    faded = []
    if kind == "long":                        # expire stale pending entries (older than N long rests)
        ex = cfg()["pending"]["expire_after_long_rests"]
        for e in st["entries"]:
            if e["status"] in ("pending", "partial") and e["window"] <= st["window"] - ex:
                e["status"] = "faded"; faded.append(e["id"])
    pc = plan_conversion(st, level, xp_now, day, kind)
    award = pc["award"]
    ev = None
    if award > 0:
        with sess.mutate("rest-xp") as s2:
            g2 = sess.game(s2)
            led = g2.setdefault("xp", XP.new_ledger(level))
            conv_id = f"RX{st['next_conv']}"
            ev = XP.award_amount(led, level, cfg()["source"], award, note=f"{kind} rest {rest_id}: " + "; ".join(_lesson(e) for e, _, _ in pc["used"])[:200])
            sess.log("FACT", data=ev)
    sec_id = pc["caps"].get("section")
    conv = book(st, pc, kind, day, conv_id, rest_id, ev["total"]) if award > 0 else None
    if kind == "long":
        st["window"] += 1
    save(st)
    lessons = [{"learned": _lesson(e), "xp": x} for e, _, x in pc["used"]]
    if award > 0:
        pl = {"type": "REST_XP", "kind": kind, "heading": "You learned from:", "lessons": lessons, "total": award,
              "text": "You learned from: " + "; ".join(f"{l['learned']} (+{l['xp']})" for l in lessons) + f". Total +{award} XP."}
        if ev.get("LEVEL_UP_AVAILABLE"):
            pl["LEVEL_UP_AVAILABLE"] = ev["LEVEL_UP_AVAILABLE"]
    else:
        pend_n = len(_pending(st, kind))
        pl = {"type": "REST_XP", "kind": kind, "heading": "You learned from:", "lessons": [], "total": 0,
              "text": "You turn the day over in your mind, but nothing new settles yet." if pend_n else ""}
    dm = {"type": "REST_XP_DM", "dm_only": True, "kind": kind, "awarded": award, "conversion": conv["id"] if conv else None, "section": sec_id, "caps": pc["caps"],
          "pending_after_xp": int(sum(e["remaining"] for e in _pending(st, "long")) * pc["minor"]), "faded": faded, "binding": pc["caps"]["binding"],
          "xp_total": (ev or {}).get("total", xp_now), "note": "Voice the lessons; never read the caps aloud. Wrong award? `xp-ledger reverse <conv id>`."}
    return [pl, dm] if (pl["text"] or award) else [dm]


# ---------------------------------------------------------------- reverse / void
def reverse(sess, conv_id, note=""):
    import xp as XP
    st = load()
    conv = next((c for c in st["conversions"] if c["id"] == conv_id), None)
    if not conv:
        raise LedgerError(f"no conversion {conv_id!r}; `xp-ledger status` lists them")
    if conv["reversed"]:
        raise LedgerError(f"{conv_id} was already reversed")
    pst, g = sess.peek()
    level = sess.party_level(g)
    with sess.mutate("rest-xp-correct") as s2:
        g2 = sess.game(s2)
        led = g2.setdefault("xp", XP.new_ledger(level))
        ev = XP.correct(led, level, cfg()["source"], conv["xp"], note=f"reverse {conv_id}: {note}")
        sess.log("FACT", data=ev)
    conv["reversed"] = True
    st["day_applied"][str(conv["day"])] = max(0, st["day_applied"].get(str(conv["day"]), 0) + ev["awarded"])
    st["section_applied"][conv["section"]] = max(0, st["section_applied"].get(conv["section"], 0) + ev["awarded"])
    for it in conv["entries"]:
        e = next((x for x in st["entries"] if x["id"] == it["id"]), None)
        if e:
            e["status"] = "reversed"
    _log(st, "reverse", f"{conv_id} reversed ({ev['awarded']} XP) {note}", id=conv_id)
    save(st)
    return ev


def void(entry_id, note=""):
    st = load()
    e = next((x for x in st["entries"] if x["id"] == entry_id), None)
    if not e:
        raise LedgerError(f"no entry {entry_id!r}")
    if e["status"] not in ("pending", "partial"):
        raise LedgerError(f"{entry_id} is {e['status']}; only pending entries can be voided (an applied one: `xp-ledger reverse <conversion>`)")
    e["status"] = "void"; e["void_note"] = note
    _log(st, "void", f"{entry_id} voided {note}", id=entry_id)
    save(st)
    return e


# ---------------------------------------------------------------- auto accrual (called from cli.emit)
def on_emit(ctx, command, raw_facts, out=None):
    """Tag actions from the existing check / crew flows. Never raises. Adds out['xp_ledger_accrued'] when something is recorded."""
    try:
        if not gated():
            return
        c = cfg()
        au = c["auto"]
        if not au.get("enabled"):
            return
        stt = getattr(ctx, "st", None) or {}
        g = ((stt.get("campaign") or {}).get("game")) or {}
        if not g:
            try:
                g = (ctx.store.load().get("campaign") or {}).get("game") or {}
            except Exception:
                g = {}
        party = set(g.get("party") or [_lead()])
        day = int(g.get("t", 0) // 86400)
        a = getattr(ctx, "args", None)
        st = None
        got = []

        def rec(kind, **kw):
            nonlocal st
            if st is None:
                st = load()
            r = log_action(st, kind, day, **kw)
            if r.get("entry"):
                got.append({"id": r["entry"]["id"], "kind": kind, "units": r["entry"]["units"]})
            return r
        if command in ("crew-pay", "crew-motives"):
            ok = (out or {}).get("ok", True)
            if not ok:
                return
            if command == "crew-pay" and getattr(a, "action", "") == "pay":
                rec("crew_paid", key=f"pay-day{day}", note="kept the crew paid", source="crew-pay")
            elif command == "crew-motives" and getattr(a, "action", "") == "event":
                k = au["crew_commands"]["crew-motives.event"].get(getattr(a, "kind", ""))
                if k:
                    rec(k, key=f"{getattr(a, 'target', '')}:{getattr(a, 'kind', '')}", note=f"{getattr(a, 'target', 'a crewmate')}: {getattr(a, 'kind', '').replace('_', ' ')}", source="crew-motives")
        else:
            tgt = getattr(a, "target", None) or getattr(a, "ref", None) or getattr(a, "text", None) or ""
            for f in raw_facts or []:
                if not isinstance(f, dict) or f.get("type") not in ("CHECK", "check") or f.get("who") not in party:
                    continue
                skill = (f.get("skill") or "").lower()
                dc = f.get("dc_dm_only") if f.get("dc_dm_only") is not None else f.get("dc")
                if f.get("success") is None or not isinstance(dc, int) or not skill:
                    continue
                key = f"{skill}:{str(tgt)[:40].lower()}"
                kind = c["skill_kind"].get(skill)
                if f["success"] is True and kind and dc >= au["success_min_dc"]:
                    rec(kind, key=key, dc=dc, note=f"{skill.replace('_', ' ')} that held when it mattered", source=command)
                    if au.get("critical_extra") and f.get("natural") == 20:
                        rec("critical", key=f"nat20:{skill}:{day}", note=f"a flawless {skill.replace('_', ' ')}", source=command)
                elif f["success"] is False and dc >= au["fail_forward_min_dc"] and f.get("natural") != 1:
                    st = st or load()
                    n = st["fail_forward_day"].get(str(day), 0)
                    if n < au["fail_forward_per_day"]:
                        r = rec("failing_forward", key=key, dc=dc, note=f"a failed {skill.replace('_', ' ')} attempt that taught something", source=command)
                        if r.get("entry"):
                            st["fail_forward_day"][str(day)] = n + 1
        if st is not None and got:
            save(st)
        if got and out is not None:
            out["xp_ledger_accrued"] = got
    except Exception:
        pass


# ---------------------------------------------------------------- status
def status(sess):
    st = load()
    pst, g = sess.peek()
    level = sess.party_level(g)
    xp_now = (g.get("xp") or {}).get("xp", 0)
    day = int(g["t"] // 86400)
    sec = section_for(xp_now)
    out = {"xp_now": xp_now, "level": level, "minor_xp": minor_xp(level), "section": sec, "window": st["window"], "day": day}
    for k in ("short", "long"):
        pc = plan_conversion(st, level, xp_now, day, k)
        out[k] = {"would_award": pc["award"], "lines": [{"id": e["id"], "learned": _lesson(e), "xp": x} for e, _, x in pc["used"]], "caps": pc["caps"], "pending_xp": pc["pending_xp"]}
    out["pending"] = [{"id": e["id"], "kind": e["kind"], "units": e["remaining"], "note": e["note"], "dc": e["dc"], "window": e["window"], "status": e["status"]} for e in _pending(st, "long")]
    out["conversions"] = st["conversions"][-8:]
    out["pace"] = {"section_applied": st["section_applied"], "day_applied_today": st["day_applied"].get(str(day), 0)}
    return out


def cmd_xp_ledger(ctx, a):
    import cli_v2
    out = cli_v2.out
    sess = cli_v2.sess_of(ctx)

    def res(ok, summary, facts=None, **kw):
        return out(ctx, "xp-ledger", {"ok": ok, "summary": summary, "facts": facts or [], **kw})
    if not gated():
        import scope
        return res(False, f"xp-ledger is only available in the campaign scope {SCOPE_ID!r} (active scope: {scope.active()!r})")
    act = a.action
    try:
        if act == "kinds":
            c = cfg()
            return res(True, f"{len(c['kinds'])} action kinds (1 unit = one Minor award)", [{"type": "xp_ledger_kinds", "kinds": c["kinds"], "caps": c["caps"], "diminish": c["diminish"], "dc_scale": c["dc_scale"]}])
        if act in ("status", "preview"):
            s = status(sess)
            kind = a.rest if act == "preview" else None
            if act == "preview":
                p = s[kind]
                lines = "; ".join(f"{l['learned']} (+{l['xp']})" for l in p["lines"]) or "nothing yet"
                return res(True, f"a {kind} rest now would convert: {lines} = +{p['would_award']} XP ({p['caps']['binding']} bound); NOTHING applied",
                           [{"type": "REST_XP_PREVIEW", "dm_only": True, "kind": kind, **p, "section": s["section"], "xp_now": s["xp_now"]}])
            return res(True, f"{len(s['pending'])} pending actions; short rest would give +{s['short']['would_award']}, long rest +{s['long']['would_award']} XP (section {s['section']['id'] if s['section'] else '-'}, xp {s['xp_now']})",
                       [dict(s, type="xp_ledger_status", dm_only=True)])
        if act == "log":
            if not a.kind:
                return res(False, "usage: xp-ledger log <kind> [--note TEXT] [--key K] [--dc N] [--units U] [--actor pc]  (kinds: xp-ledger kinds)")
            pst, g = sess.peek()
            st = load()
            r = log_action(st, a.kind, int(g["t"] // 86400), key=a.key or "", note=a.note or "", dc=a.dc, actor=a.actor, source="manual", units=a.units)
            save(st)
            if not r["entry"]:
                return res(True, f"nothing recorded: {r['reason']}")
            e = r["entry"]
            return res(True, f"recorded {e['id']}: {e['kind']} {e['units']} unit(s) (x{e['factor']} diminishing); applied at the next rest", [{"type": "XP_LEDGER_ENTRY", "dm_only": True, **e}])
        if act == "void":
            e = void(a.kind or "", a.note or "")
            return res(True, f"{e['id']} voided")
        if act == "reverse":
            ev = reverse(sess, a.kind or "", a.note or "")
            return res(True, f"{a.kind} reversed: {ev['awarded']} XP (correction event logged), total {ev['total']}", [dict(ev, dm_only=True)])
    except LedgerError as e:
        return res(False, f"ERROR: {e}")
    return res(False, f"unknown xp-ledger action {act}")
