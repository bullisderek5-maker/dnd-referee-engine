#!/usr/bin/env python3.11
"""campday.py (FB-62): Campaign Day counter plumbing, the captain's log writer/stamper, and sea-route dead reckoning.

Campaign Day N: Day 1 = the calendar day of the opening scene; rolls at 00:00 WORLD time (clock.campaign_day).  The ENGINE strip keeps 24-hour time;
the narrator and the captain's log use WORLD-SPEAK (clock.world_time_words: first light, dawn, forenoon, high sun, first watch, small hours ...).
"""
import glob, gzip, json, os, re

import clock

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))


def on_emit(ctx, command, raw_facts, out):
    """Every command output carries campaign_day; a DAY_ROLL fact is announced loudly in the summary and in out['day_roll']."""
    try:
        g = ((getattr(ctx, "st", None) or {}).get("campaign") or {}).get("game") or {}
        if not g or "t" not in g:
            return
        d = clock.date_of(g["t"])
        out["campaign_day"] = clock.campaign_day(g["t"], g)
        out["world_date"] = d["label"].split(",")[0] + f", year {d['year']}"
        out["world_time_words"] = clock.world_time_words(d["hour"], d["minute"])
        rolls = [f for f in raw_facts if isinstance(f, dict) and f.get("type") == "DAY_ROLL"]
        if rolls:
            out["day_roll"] = [r.get("announce") for r in rolls]
            out["summary"] = "*** " + " ".join(out["day_roll"]) + " *** " + str(out.get("summary", ""))
    except Exception:
        pass


# ---------------------------------------------------------------- captain's log
def log_path(scope_dir=None):
    import scope
    sid = scope.active()
    if scope_dir is None:
        if not sid:
            raise RuntimeError("no active campaign scope")
        scope_dir = scope.scope_dir(sid)
    return os.path.join(scope_dir, "captains_log.md")


def make_entry(game, text, place=None, t=None):
    """-> '## Day N | date | world time | place' + body (stamp from WORLD time, never the wall clock)."""
    return f"\n## {clock.stamp(game, t, place)}\n{text.strip()}\n"


def add_entry(game, text, place=None, path=None):
    path = path or log_path()
    if place is None:
        place = ((game.get("scene") or {}).get("place")) or None
    entry = make_entry(game, text, place)
    if os.path.exists(path):
        shutil_bak(path)
    with open(path, "a", encoding="utf8") as fh:
        fh.write(entry)
    return entry


def shutil_bak(path, tag="20261103-campday"):
    import shutil
    b = f"{path}.bak-{tag}"
    if not os.path.exists(b):
        shutil.copy2(path, b)


# ---------------------------------------------------------------- route / dead reckoning
def _pack(game):
    cid = game.get("campaign") or ""
    for p in (os.path.join(ENGINE_DIR, "packs", cid, "pack.json"),):
        if os.path.exists(p):
            try:
                return json.load(open(p, encoding="utf8"))
            except Exception:
                return None
    return None


def logged_travel_nm(game, events_dir):
    """Sum 'travel X mi' TIME events (engine miles) -> nautical miles via ship mph (engine walks 3 mph)."""
    tot = 0.0
    files = glob.glob(os.path.join(events_dir, "*.jsonl")) + glob.glob(os.path.join(events_dir, "warm", "*.jsonl.gz"))
    for f in files:
        op = gzip.open if f.endswith(".gz") else open
        try:
            with op(f, "rt", encoding="utf8") as fh:
                for line in fh:
                    if '"why"' in line and "travel" in line:
                        m = re.search(r'"why":\s*"travel ([0-9.]+) mi', line)
                        if m:
                            tot += float(m.group(1))
        except Exception:
            pass
    return tot


def nav_status(game, events_dir=None):
    """DM-only: current leg / position / nearest named places from pack sailing.legs (dead reckoning from logged travel)."""
    pack = _pack(game)
    legs = ((pack or {}).get("sailing") or {}).get("legs") or []
    legs = [l for l in legs if not str(l.get("to", "")).startswith("the drifting")]      # L1 is a harbour-mouth side trip, not part of the voyage spine
    if not legs:
        return {"ok": False, "summary": "this campaign has no spine and no sailing legs in its pack; nothing to navigate", "route": None}
    mph = ((pack.get("ship") or {}).get("speed_mph") or {}).get("fair", 5) or 5
    mph = mph if isinstance(mph, (int, float)) else 5
    eng_mi = logged_travel_nm(game, events_dir) if events_dir else 0.0
    nm = eng_mi * mph / 3.0
    run, cur, frac, places = 0.0, None, 0.0, []
    for lg in legs:
        miles = float(lg.get("miles") or 0)
        if cur is None and nm < run + miles:
            cur, frac = lg, (nm - run) / miles if miles else 0
        run += miles
    if cur is None:
        cur, frac = legs[-1], 1.0
    miles = float(cur.get("miles") or 0)
    behind, ahead = round(frac * miles, 1), round((1 - frac) * miles, 1)
    return {"ok": True, "summary": f"DM-only dead reckoning: leg {cur['id']} {cur['from']} -> {cur['to']}, {behind} nm out, {ahead} nm to go (logged travel {nm:.1f} nm)",
            "route": {"dm_only": True, "method": "dead reckoning from logged `travel` commands (the engine keeps no true ship position; confirm with the narrative)",
                      "logged_travel_nm": round(nm, 1), "current_leg": cur["id"], "from": cur["from"], "to": cur["to"], "leg_miles": miles,
                      "nm_from_origin": behind, "nm_to_destination": ahead,
                      "nearest_named_places": [{"place": cur["from"], "nm_behind": behind}, {"place": cur["to"], "nm_ahead": ahead}],
                      "next_legs": [{"id": l["id"], "from": l["from"], "to": l["to"], "miles": l["miles"]} for l in legs[legs.index(cur) + 1: legs.index(cur) + 3]]}}
