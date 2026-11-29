#!/usr/bin/env python3.11
"""xp_channels.py (FB-139, Agent C): the CHANNEL layer of Pursuit XP.  OPT-IN and ADDITIVE.

Flag: data/xp_config.json  pursuit_xp.enabled  (default false).  A campaign overrides it in its campaign_cfg.json  "pursuit_xp": {...}  or in data/tables/pxp_campaigns.json[<scope id>]
(which also carries the per-campaign `xp_table`, the retuned level thresholds).  When the flag is off NOTHING here does anything and the engine behaves exactly as before.

Channels (shares of the XP of one level, enforced as SOFT caps): pursuit 30, practice 20, resolution 20, discovery 15, crew/camp/craft 10, bonds 5 percent.
Existing sources are COUNTED toward the channel they belong to (combat -> resolution, skill_use and rest_learning -> practice, ...) but are never reduced; only Pursuit-XP awards are capped.
Every award goes through the existing xp.award_amount (its own source name pxp_<channel>), so the ledger, events, by_source and LEVEL_UP flag are the ordinary ones.
"""
import json, os
import common

OVERRIDE = None            # tests: a dict merged over the config (e.g. {"enabled": True})
_FILES = {}


def _read(path):
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return {}
    hit = _FILES.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    try:
        d = json.load(open(path, encoding="utf8"))
    except Exception:
        d = {}
    _FILES[path] = (mt, d)
    return d


def _merge(a, b):
    out = dict(a)
    for k, v in (b or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _sid():
    try:
        import scope
        return scope.active()
    except Exception:
        return None


def _campaign_cfg_block(sid):
    if not sid:
        return {}
    d = {}
    try:
        import scope
        d = dict(scope.campaign_cfg(sid).get("pursuit_xp") or {})
        d = _merge(d, _read(os.path.join(scope.scope_dir(sid), "pursuit_xp.json")))      # the simplest per-campaign switch: a pursuit_xp.json file in the scope dir
    except Exception:
        pass
    return d


def base():
    return _read(common.static_path("tables", "pxp_config.json"))


def cfg(sid=None):
    """The merged Pursuit-XP config: pxp_config.json <- xp_config.json pursuit_xp <- pxp_campaigns.json[sid] <- the campaign's campaign_cfg.json pursuit_xp <- <scope dir>/pursuit_xp.json <- OVERRIDE."""
    sid = sid or _sid()
    c = _merge(base(), _read(common.static_path("xp_config.json")).get("pursuit_xp") or {})
    c = _merge(c, (_read(common.static_path("tables", "pxp_campaigns.json")).get("campaigns") or {}).get(sid or "", {}))
    c = _merge(c, _campaign_cfg_block(sid))
    if OVERRIDE:
        c = _merge(c, OVERRIDE)
    c["_sid"] = sid
    return c


def enabled(sid=None):
    try:
        return bool(cfg(sid).get("enabled"))
    except Exception:
        return False


def xp_table():
    """The campaign's retuned thresholds (20 numbers, cumulative XP to reach level 1..20) when Pursuit XP is on; None otherwise (xp.table() then returns the SRD table)."""
    try:
        c = cfg()
        t = c.get("xp_table")
        if c.get("enabled") and isinstance(t, list) and len(t) == 20:
            return [int(x) for x in t]
    except Exception:
        pass
    return None


# ---------------------------------------------------------------- state (inside the game dict; always call inside sess.mutate)
def state(g):
    px = g.setdefault("pxp", {})
    px.setdefault("v", 1)
    px.setdefault("seq", 0)
    px.setdefault("pursuits", {})
    px.setdefault("keys", {})
    px.setdefault("firsts", [])
    px.setdefault("day", {})
    px.setdefault("practice", {})
    px.setdefault("event_days", {})
    px.setdefault("levelup_flag", None)
    return px


def day_of(g):
    return int(g.get("t", 0) // 86400)


def next_id(px, prefix):
    px["seq"] += 1
    return f"{prefix}{px['seq']}"


# ---------------------------------------------------------------- the math
def tier_pct(tier, c=None):
    import xp as XP
    c = c or cfg()
    d = dict(XP.config()["tiers"])
    d.update(c.get("tiers_extra") or {})
    if tier not in d:
        raise ValueError(f"unknown tier {tier!r}; use {', '.join(d)}")
    return d[tier]


def gap_for(led):
    import xp as XP
    lvl = XP.level_for_xp(led["xp"])
    return lvl, XP.xp_needed_for_next(lvl)


def tier_xp(led, tier, c=None):
    lvl, gap = gap_for(led)
    return int(round(gap * tier_pct(tier, c)))


def channel_of(source, c=None):
    return (c or cfg()).get("source_channel", {}).get(source)


def earned_this_level(led, channel, c=None):
    import xp as XP
    c = c or cfg()
    lvl = XP.level_for_xp(led["xp"])
    floor = XP.table()[lvl - 1]
    tot = 0
    for e in led.get("events", []):
        if channel_of(e.get("source"), c) != channel or e.get("total") is None:
            continue
        if e["total"] - e.get("awarded", 0) >= floor:
            tot += e.get("awarded", 0)
    return tot


def channel_report(led, c=None):
    """{channel: {share, cap, earned, pct_of_cap}} for the current level."""
    c = c or cfg()
    lvl, gap = gap_for(led)
    rep = {}
    for ch, sh in c["channels"].items():
        cap = int(round(sh * gap))
        er = earned_this_level(led, ch, c)
        rep[ch] = {"share": sh, "cap": cap, "earned": er, "pct_of_cap": round(100 * er / cap, 1) if cap else 0.0}
    return {"level": lvl, "gap": gap, "channels": rep}


def repeat_factor(g, key, c=None, record=False):
    """Diminishing returns: the same key inside window_days pays factors[0], [1], [2] ... of its award."""
    c = c or cfg()
    af = c["anti_farm"]
    px = state(g)
    day = day_of(g)
    hist = [d for d in px["keys"].get(key, []) if day - d < af["window_days"]]
    f = af["repeat_factors"][min(len(hist), len(af["repeat_factors"]) - 1)]
    if record:
        px["keys"][key] = hist + [day]
    return f


def grant(g, channel, amount, note="", label="", c=None):
    """Pay `amount` XP into `channel` through the existing xp.award_amount, applying the day cap and the channel's soft cap.  Returns a PXP_AWARD fact."""
    import xp as XP
    c = c or cfg()
    if channel not in c["channels"]:
        raise ValueError(f"unknown channel {channel!r}; use {', '.join(c['channels'])}")
    led = g.setdefault("xp", XP.new_ledger(g.get("party_level") or 1))
    lvl, gap = gap_for(led)
    px = state(g)
    day = str(day_of(g))
    drec = px["day"].setdefault(day, {"paid": 0, "lines": []})
    for k in [k for k in px["day"] if int(k) < int(day) - 30]:
        del px["day"][k]
    asked = amount = max(0, int(round(amount)))
    why = []
    room = max(0, int(round(c["anti_farm"]["day_cap_pct"] * gap)) - drec["paid"])
    if amount > room:
        amount = room
        why.append("day cap")
    cap = int(round(c["channels"][channel] * gap))
    remaining = max(0, cap - earned_this_level(led, channel, c))
    if amount > remaining:
        amount = remaining + int(round((amount - remaining) * c["soft_cap_rate"]))
        why.append(f"{channel} soft cap")
    fact = {"type": "PXP_AWARD", "channel": channel, "requested": asked, "awarded": amount, "label": label, "reductions": why}
    if amount > 0:
        ev = XP.award_amount(led, lvl, "pxp_" + channel, amount, note or label)
        drec["paid"] += amount
        drec["lines"].append({"channel": channel, "xp": amount, "label": label or note})
        fact.update(total=led["xp"], level_now=ev["level_now"])
        if ev.get("LEVEL_UP_AVAILABLE") and c.get("level_up_flag", True):
            px["levelup_flag"] = {"level": ev["LEVEL_UP_AVAILABLE"], "xp": led["xp"], "day": int(day), "note": "party XP reached this level's threshold; the sheets are NOT edited automatically"}
            fact["LEVEL_UP_AVAILABLE"] = ev["LEVEL_UP_AVAILABLE"]
    else:
        fact.update(total=led["xp"], level_now=XP.level_for_xp(led["xp"]))
    return fact


def today_summary(g, c=None):
    """The rest-summary line: 'Today you earned 340 XP: Pursuits 150 (follow the courier), Practice 60 ...'.  Empty string when nothing was earned today."""
    c = c or cfg()
    px = state(g)
    drec = px["day"].get(str(day_of(g))) or {}
    lines = drec.get("lines") or []
    if not lines:
        return ""
    names = {"pursuit": "Pursuits", "practice": "Practice", "resolution": "Resolution", "discovery": "Discovery", "crew": "Crew, camp and craft", "bonds": "Bonds"}
    by = {}
    for ln in lines:
        by.setdefault(ln["channel"], []).append(ln)
    parts = []
    for ch in c["channels"]:
        if ch in by:
            tot = sum(x["xp"] for x in by[ch])
            what = "; ".join(dict.fromkeys(x["label"] for x in by[ch] if x["label"]))
            parts.append(f"{names[ch]} {tot}" + (f" ({what[:70]})" if what else ""))
    return f"{c.get('summary_label', 'Today you earned')} {drec['paid']} XP: " + ", ".join(parts) + "."
