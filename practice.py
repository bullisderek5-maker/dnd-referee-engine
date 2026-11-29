#!/usr/bin/env python3.11
"""practice.py (FB-139, Agent C): PER-CHARACTER PRACTICE MARKS for Pursuit XP.  OPT-IN (inert unless pursuit_xp.enabled).

A mark is earned by the CHARACTER who rolled: a successful use of a skill against a hidden DC 10+ (DC 15+ = 2 marks), or a failed DC 12+ attempt that taught something (one per skill per day).
Anti-farm: at most 3 marks per skill per day, and the same skill+target counts once per day.  Marks never reset.  Marks convert to pooled XP AT REST (Practice channel);
the pooled XP still drives class level.  Companions (including engine-run ones) earn marks exactly like PCs.

Unlocks (data/tables/practice_catalog.json): three SMALL perks per skill at 8, 20 and 40 marks (mostly once-per-rest conveniences, at most +1), and a TOP step at 75 marks:
a PROFICIENCY if the character lacks it, or EXPERTISE-LITE (+1 flat on top of proficiency, never a doubled bonus) if proficient.  The engine records and announces the unlock; it NEVER edits a sheet.
"""
import json
import common
import xp_channels as XC


def catalog():
    return XC._read(common.static_path("tables", "practice_catalog.json"))


def companion_ids():
    ids = set()
    try:
        import scope
        sid = scope.active()
        cc = scope.campaign_cfg(sid)
        for r in cc.get("party_roster") or []:
            if r.get("id"):
                ids.add(r["id"])
    except Exception:
        pass
    return ids


def _rec(px, who, skill):
    pr = px["practice"].setdefault(who, {})
    return pr.setdefault(skill, {"marks": 0, "perks": [], "top": None, "today": {}, "keys": {}, "ff_day": None})


def _unlocks(rec, skill, had_prof=None):
    cat = catalog()["skills"].get(skill)
    out = []
    if not cat:
        return out
    for p in cat["perks"]:
        if rec["marks"] >= p["marks"] and p["name"] not in rec["perks"]:
            rec["perks"].append(p["name"])
            out.append({"kind": "perk", "name": p["name"], "text": p["text"], "marks": p["marks"]})
    if rec["marks"] >= catalog()["top_threshold"] and not rec["top"]:
        rec["top"] = "pending-dm"                    # the DM decides proficiency vs expertise-lite from the sheet; the engine never edits it
        out.append({"kind": "top", "name": "Mastery step", "text": cat["top"]["grant"], "marks": catalog()["top_threshold"]})
    return out


def add_marks(g, c, who, skill, n, key="", day=None):
    """Add up to n marks honouring the per-skill daily cap and same-key-once-per-day.  Returns (marks_added, unlocks)."""
    px = XC.state(g)
    day = str(day if day is not None else XC.day_of(g))
    rec = _rec(px, who, skill)
    pc = c["practice"]
    rec["today"] = {d: v for d, v in rec["today"].items() if d == day}
    rec["keys"] = {k: v for k, v in rec["keys"].items() if v == day}
    if pc["same_key_once_per_day"] and key and key in rec["keys"]:
        return 0, []
    room = max(0, pc["max_marks_per_skill_per_day"] - rec["today"].get(day, 0))
    n = min(n, room)
    if n <= 0:
        return 0, []
    rec["marks"] += n
    rec["today"][day] = rec["today"].get(day, 0) + n
    if key:
        rec["keys"][key] = day
    px["practice_pending"] = px.get("practice_pending", 0) + n
    return n, _unlocks(rec, skill)


def on_check(g, c, f, target=""):
    """From a CHECK fact (who/skill/success/natural/dc).  Returns a PRACTICE fact when a mark or an unlock happened, else None."""
    who = f.get("who")
    skill = (f.get("skill") or "").lower().replace(" ", "_")
    dc = f.get("dc_dm_only") if f.get("dc_dm_only") is not None else f.get("dc")
    if not who or skill not in catalog()["skills"] or not isinstance(dc, int) or f.get("success") is None:
        return None
    pc = c["practice"]
    key = f"{skill}:{str(target)[:40].lower()}"
    n = 0
    if f["success"] is True and dc >= pc["min_dc"]:
        n = 1 + (pc["hard_bonus"] if dc >= pc["hard_dc"] else 0)
        if pc.get("critical_extra") and f.get("natural") == 20:
            n += 1
    elif f["success"] is False and dc >= pc["fail_forward_min_dc"] and f.get("natural") != 1:
        rec = _rec(XC.state(g), who, skill)
        if rec["ff_day"] == XC.day_of(g):
            return None
        rec["ff_day"] = XC.day_of(g)
        n = 1
    if not n:
        return None
    added, un = add_marks(g, c, who, skill, n, key=key)
    if not added:
        return None
    rec = _rec(XC.state(g), who, skill)
    return {"type": "PRACTICE", "who": who, "skill": skill, "marks_added": added, "marks": rec["marks"], "unlocked": un}


def convert_at_rest(g, c, kind):
    """Convert pending practice marks into Practice-channel XP.  Long rest: all pending; short rest: half (the rest carries over)."""
    px = XC.state(g)
    pend = px.get("practice_pending", 0)
    if pend <= 0 or not c["practice"].get("xp_enabled", True):          # xp_enabled false: marks and perks still accrue, but they stop paying XP (e.g. where the FB-47 rest-learning ledger is the only Practice payer)
        return []
    frac = c["practice"]["rest_convert"][kind]
    n = pend if frac >= 1 else int(pend * frac)
    if n <= 0:
        return []
    px["practice_pending"] = pend - n
    led = g["xp"]
    amount = n * c["practice"]["xp_per_mark_pct"] * XC.gap_for(led)[1]
    fact = XC.grant(g, "practice", amount, note=f"{n} practice marks at a {kind} rest", label=f"practice ({n} marks)", c=c)
    fact["marks_converted"] = n
    return [fact]


def status(g, who=None):
    px = XC.state(g)
    out = {}
    for pid, skills in px["practice"].items():
        if who and pid != who:
            continue
        out[pid] = {s: {"marks": r["marks"], "perks": list(r["perks"]), "top": r["top"], "next": _next(r, s)} for s, r in skills.items() if r["marks"]}
    return {"characters": out, "pending_marks": px.get("practice_pending", 0)}


def _next(rec, skill):
    cat = catalog()["skills"].get(skill) or {}
    for p in cat.get("perks", []):
        if rec["marks"] < p["marks"]:
            return {"at": p["marks"], "name": p["name"]}
    if rec["marks"] < catalog()["top_threshold"]:
        return {"at": catalog()["top_threshold"], "name": "Mastery step"}
    return None


def bonus(g, who, skill):
    """The flat bonus the narrator should add for earned 'expertise-lite' (only once the DM has marked the top step as expertise_lite)."""
    r = (XC.state(g)["practice"].get(who) or {}).get(skill)
    return catalog()["expertise_lite_bonus"] if r and r.get("top") == "expertise_lite" else 0


def set_top(g, who, skill, grant):
    if grant not in ("proficiency", "expertise_lite"):
        raise ValueError("grant must be proficiency or expertise_lite")
    r = (XC.state(g)["practice"].get(who) or {}).get(skill)
    if not r or not r["top"]:
        raise ValueError(f"{who} has not reached the mastery step in {skill}")
    r["top"] = grant
    return r
