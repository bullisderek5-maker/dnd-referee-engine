#!/usr/bin/env python3.11
"""clock.py: the campaign calendar and THE ONLY WAY TIME PASSES (`advance-time <amount> <why>`).

Game time is integer seconds since 1 Hammer, year 1, 00:00 (Harptos-style calendar: 12 months of 30 days + 5 festival days = 365).
`advance(game, seconds, why, roller, ctx)` moves the calendar in chronological steps and, at each boundary, rolls weather at day change,
checks intraday weather at part-of-day changes, ticks consumables (torches, rations), fires scheduled events exactly once, ticks driver/faction
clocks, runs the cheap OFFSCREEN WORLD TURN (NPC agendas, rumors/events scheduled for the town), expires combat effects (Rage = 10 minutes ...)
and rolls wandering/encounter checks by elapsed time.  Everything random is a logged draw; every fact is returned for the narrator.
All state lives in the dict `game` (campaign state -> event-sourced, so replay rebuilds it).
"""
import re
import weather as W

DAY = 86400
MONTHS = [("Hammer", "winter"), ("Alturiak", "winter"), ("Ches", "spring"), ("Tarsakh", "spring"), ("Mirtul", "spring"), ("Kythorn", "summer"),
          ("Flamerule", "summer"), ("Eleasis", "summer"), ("Eleint", "autumn"), ("Marpenoth", "autumn"), ("Uktar", "autumn"), ("Nightal", "winter")]
FESTIVALS = {1: "Midwinter", 4: "Greengrass", 7: "Midsummer", 9: "Highharvestide", 11: "Feast of the Moon"}      # festival follows month index (0-based)+? see _layout
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]               # engine convention: a 7-day cycle for scene tables
PARTS = [("small_hours", 0, 4), ("dawn", 4, 7), ("morning", 7, 11), ("noon", 11, 14), ("afternoon", 14, 18), ("dusk", 18, 21), ("night", 21, 24)]
MOON = ["new", "waxing crescent", "first quarter", "waxing gibbous", "full", "waning gibbous", "last quarter", "waning crescent"]


def _layout():
    out = []
    fest_after = {0: "Midwinter", 3: "Greengrass", 6: "Midsummer", 8: "Highharvestide", 10: "Feast of the Moon"}
    for i, (nm, season) in enumerate(MONTHS):
        for d in range(1, 31):
            out.append((nm, d, season, None))
        if i in fest_after:
            out.append((fest_after[i], 1, season, fest_after[i]))
    return out


LAYOUT = _layout()
assert len(LAYOUT) == 365


def part_of(hour):
    for name, a, b in PARTS:
        if a <= hour < b:
            return name
    return "night"


def world_year(year, sid=None):
    """Engine year (1, 2, ...) -> the campaign's world calendar year, e.g. 1 -> 1494 DR.  cfg 'calendar': {epoch_year, era}.  No cfg = engine year."""
    try:
        import scope
        cal = scope.campaign_cfg(sid).get("calendar") or {}
        if cal.get("epoch_year"):
            return f"{int(cal['epoch_year']) + int(year) - 1} {cal.get('era', '')}".strip()
    except Exception:
        pass
    return None


def date_of(t):
    di = int(t // DAY)
    year = di // 365 + 1
    month, day, season, fest = LAYOUT[di % 365]
    sec = int(t % DAY)
    h, m = sec // 3600, (sec % 3600) // 60
    return {"t": int(t), "day_index": di, "year": year, "month": month, "day": day, "season": season, "festival": fest, "hour": h, "minute": m,
            "time": f"{h:02d}:{m:02d}", "part": part_of(h), "weekday": WEEKDAYS[di % 7], "moon": MOON[(di // 4) % 8],
            "label": (f"{fest}" if fest else f"{day} {month}") + f", year {year}, {h:02d}:{m:02d} ({part_of(h)})",
            "world_year": world_year(year)}


def dm_label(t, sid=None):
    """2026-12-02 (final queue item 6): the DM-facing date with the campaign's WORLD year, e.g. '30 Marpenoth, 1494 DR (year 1), 07:03 (morning)'.
    The internal label ('..., year 1, ...') is unchanged (it is parsed back by label_to_day_index and the chronicle); without a campaign calendar
    this is the plain label."""
    d = date_of(t)
    wy = world_year(d["year"], sid) if sid else d.get("world_year")
    if not wy:
        return d["label"]
    return (f"{d['festival']}" if d["festival"] else f"{d['day']} {d['month']}") + f", {wy} (year {d['year']}), {d['time']} ({d['part']})"


def dm_date(t, sid=None):
    """The date part only: '30 Marpenoth, 1494 DR' (or '30 Marpenoth, year 1' without a calendar)."""
    d = date_of(t)
    wy = world_year(d["year"], sid) if sid else d.get("world_year")
    return (f"{d['festival']}" if d["festival"] else f"{d['day']} {d['month']}") + (f", {wy}" if wy else f", year {d['year']}")


# ---------------------------------------------------------------- CAMPAIGN DAY (FB-62)
# Campaign Day N: Day 1 = the calendar day of the opening scene (game["campaign_day_anchor"] = its day_index, else derived from
# game["opening"]["time"], e.g. "5 Eleint, year 1, 05:00 (dawn)", else lazily pinned by advance()).  Rolls at 00:00 world time.
WATCHES = [("Middle Watch", 0, 4), ("Morning Watch", 4, 8), ("Forenoon Watch", 8, 12), ("Afternoon Watch", 12, 16),
           ("First Dog Watch", 16, 18), ("Last Dog Watch", 18, 20), ("First Watch", 20, 24)]


def watch_of(hour):
    for name, a, b in WATCHES:
        if a <= hour < b:
            return name
    return "First Watch"


def label_to_day_index(label):
    """'5 Eleint, year 1, 05:00 (dawn)' / 'Midwinter, year 1' -> day_index, or None."""
    m = re.match(r"\s*(?:(\d+)\s+)?([A-Za-z' ]+?)\s*,\s*year\s+(\d+)", str(label or ""), re.I)
    if not m:
        return None
    day, name, year = m.group(1), m.group(2).strip(), int(m.group(3))
    for i, (nm, d, s_, f) in enumerate(LAYOUT):
        if nm.lower() == name.lower() and (day is None or int(day) == d):
            return (year - 1) * 365 + i
    return None


def anchor_day(game, t=None):
    """day_index of Campaign Day 1 for this game (never raises)."""
    try:
        a = (game or {}).get("campaign_day_anchor")
        if isinstance(a, int):
            return a
        di = label_to_day_index(((game or {}).get("opening") or {}).get("time"))
        if di is not None:
            return di
        return int((t if t is not None else (game or {}).get("t", 0)) // DAY)
    except Exception:
        return 0


def campaign_day(t, game=None, anchor=None):
    """Campaign Day number (1-based) for world time t."""
    a = anchor if anchor is not None else anchor_day(game, t)
    return int(t // DAY) - a + 1


def ensure_anchor(game, t=None):
    """Pin the anchor into the game dict only when it cannot be derived from the opening packet (so old saves keep their Day N)."""
    if isinstance(game.get("campaign_day_anchor"), int):
        return
    if label_to_day_index((game.get("opening") or {}).get("time")) is None:
        game["campaign_day_anchor"] = int((t if t is not None else game.get("t", 0)) // DAY)


def world_time_words(hour, minute=0):
    """World-speak for the time of day (narrator + captain's log ALWAYS use this; only the ENGINE strip keeps 24-hour time).

    This is the FINE vocabulary; `PARTS`/`part_of` is the COARSE one (used by date_of['part'], weather, scene tables). The two
    must never CONTRADICT: every fine label here nests inside exactly one PARTS bucket, so a single timestamp never gets two names
    that disagree (clockfix 2026-11-28 reconciled the evening: 18:20 is now 'dusk' in BOTH, not 'late afternoon' here + 'dusk' there).
    Fine boundaries are aligned to the PARTS edges 4 / 18 / 21:
      small_hours 0-4 -> the small hours [0,3), the dark before dawn [3,4)   |  dawn 4-7 -> first light [4,5.5), dawn [5.5,7)
      morning 7-11 -> forenoon [7,11)  |  noon 11-14 -> high sun [11,13), afternoon [13,14)  |  afternoon 14-18 -> afternoon [14,17), late afternoon [17,18)
      dusk 18-21 -> dusk [18,21)  |  night 21-24 -> first watch [21,22), late in the first watch [22,24)
    The ONE intentional finer split is 'afternoon' beginning at 13:00 inside the PARTS 'noon' bucket (11-14): 'high sun' -> early
    'afternoon' is a granularity choice, not a contradiction (13:04 is 'afternoon' in world-speak but still the midday 'noon' part),
    and is locked by test_campday. It never reaches 'dusk'/'night'. Keep each fine label within a single PARTS bucket when editing."""
    x = hour + minute / 60.0
    for lim, w in ((3, "the small hours"), (4, "the dark before dawn"), (5.5, "first light"), (7, "dawn"), (11, "forenoon"), (13, "high sun"),
                   (17, "afternoon"), (18, "late afternoon"), (21, "dusk"), (22, "first watch"), (24.01, "late in the first watch")):
        if x < lim:
            return w
    return "the small hours"


def stamp(game, t=None, place=None, military=False):
    """Captain's-log stamp from WORLD time: 'Day 2 | 6 Eleint, Year 1 | first watch | place' (military=True appends HH:MM for the DM)."""
    t = game["t"] if t is None else t
    d = date_of(t)
    dt = f"{d['festival']}" if d["festival"] else f"{d['day']} {d['month']}"
    wy = d.get("world_year") if not game.get("_engine_year_only") else None
    s = f"Day {campaign_day(t, game)} | {dt}, {wy or 'Year ' + str(d['year'])} | {world_time_words(d['hour'], d['minute'])}"
    if military:
        s += f" [{d['time']}]"
    return s + (f" | {place}" if place else "")


def to_t(year=1, month="Hammer", day=1, hour=8, minute=0):
    di = (year - 1) * 365
    for i, (nm, d, s, f) in enumerate(LAYOUT):
        if nm == month and d == day:
            di += i; break
    else:
        raise ValueError(f"no such date {day} {month}")
    return di * DAY + hour * 3600 + minute * 60


_UNITS = {"s": 1, "sec": 1, "second": 1, "round": 6, "m": 60, "min": 60, "minute": 60, "h": 3600, "hr": 3600, "hour": 3600, "d": DAY, "day": DAY, "tenday": 10 * DAY,
          "week": 7 * DAY, "turn": 600, "watch": 4 * 3600}


def parse_amount(text):
    """'10 minutes', '1 hour', '2h', 'a day', '8 hours', '3 days', '90s' -> seconds."""
    t = str(text).strip().lower()
    total = 0
    for num, unit in re.findall(r"(\d+(?:\.\d+)?|a|an|one)\s*([a-z]+)", t):
        n = 1.0 if num in ("a", "an", "one") else float(num)
        u = unit.rstrip("s") if unit not in ("s", "hrs") else unit
        u = {"hrs": "hr", "mins": "min", "secs": "sec"}.get(unit, u)
        if u not in _UNITS:
            raise ValueError(f"unknown time unit {unit!r} in {text!r}")
        total += int(n * _UNITS[u])
    if total <= 0:
        raise ValueError(f"cannot read a duration from {text!r}")
    return total


def _cfg_wander_table():
    """FB-121: a campaign may author its own road table as [[text, weight], ...] in campaign_cfg `wander_table`."""
    try:
        import scope
        return scope.campaign_cfg().get("wander_table") or []
    except Exception:
        return []


def new_game(**kw):
    g = {"mode": "normal", "campaign": None, "session": None, "t": to_t(1, "Marpenoth", 12, 9, 0), "region": "mountain",
         "weather": {"today": None, "forecast": [], "prev_state": None, "day": None}, "schedule": [], "clocks": {}, "supplies": {"rations": 10, "torches": 10, "party_size": 2, "eating": True},
         "consumables": {}, "wander": {"interval_s": 3600, "chance": 0.1, "table": []}, "flags": {}, "scene": None, "checkpoint": 1, "town_events": [], "world_log": []}
    g.update(kw)
    g.setdefault("campaign_day_anchor", int(g["t"] // DAY))
    return g


def _next_boundary(t, target, hourly=False):
    d = date_of(t)
    sec_in_day = t % DAY
    cand = [target, t - sec_in_day + DAY]
    if hourly:
        cand.append(t - (t % 3600) + 3600)
    for name, a, b in PARTS:
        if a * 3600 > sec_in_day:
            cand.append(t - sec_in_day + a * 3600); break
    return min(c for c in cand if c > t)


def init_weather(game, roller):
    d = date_of(game["t"])
    today, fc = W.roll_day(roller, game["region"], d["season"], game["weather"].get("prev_state"), None)
    game["weather"] = {"today": today, "forecast": fc, "prev_state": today["state"], "day": d["day_index"]}
    return today


def tick_effects(enc, seconds):
    """Combat effects measured in rounds expire with elapsed game time (6 s per round). Rage = 10 minutes max."""
    facts = []
    if not enc:
        return facts
    add = seconds // 6
    if not enc.get("active"):
        enc["round"] = enc.get("round", 0) + add
    for c in enc.get("combatants", {}).values():
        r = c.get("rage")
        if r:
            r["sec_carry"] = r.get("sec_carry", 0) + seconds       # FB-23: 5 s beats must add up to rounds, not floor to 0 each time
            add_r, r["sec_carry"] = divmod(r["sec_carry"], 6)
            r["rounds"] += add_r
            mr = r.get("max_rounds", 100)
            if (r["rounds"] > mr) if r.get("version", "2024") != "2014" else (r["rounds"] >= mr):
                c["rage"] = None
                facts.append({"type": "rage_ended", "who": c["id"], "why": "10 minutes elapsed" if mr == 100 else "1 minute elapsed (2014 Rage)"})
                if c.get("orig_size"):
                    c["size"] = c.pop("orig_size"); c["reach_bonus"] = 0; c["footprint"] = False
        for k, ef in list((c.get("effects") or {}).items()):
            if ef.get("expires_round") is not None and ef["expires_round"] <= enc["round"]:
                c["effects"].pop(k, None)
                if ef.get("size_from"):
                    c["size"] = ef["size_from"]
                facts.append({"type": "effect_ended", "target": c["id"], "effect": k})
        ff = c.get("faerie_fire")
        if ff and ff.get("expires_round", 10 ** 9) <= enc["round"]:
            c.pop("faerie_fire"); facts.append({"type": "effect_ended", "target": c["id"], "effect": "Faerie Fire"})
    return facts


def advance(game, seconds, why, roller, ctx=None):
    """Pass `seconds` of game time. ctx = {enc, store(CreatureStore), event_table, party_size, town_table, drivers}. Returns facts."""
    ctx = ctx or {}
    seconds = int(seconds)
    facts = []
    t0 = game["t"]
    target = t0 + seconds
    ensure_anchor(game, t0)
    if not game["weather"].get("today"):
        init_weather(game, roller)
    wander_acc = game["wander"].get("acc", 0)
    while game["t"] < target:
        t = game["t"]
        nxt = _next_boundary(t, target, bool(game.get("hourly_weather")))
        for ev in sorted([e for e in game["schedule"] if not e.get("fired") and t < e["at"] <= nxt], key=lambda e: e["at"]):
            nxt = min(nxt, ev["at"])
        step = nxt - t
        _elapse(game, step, roller, ctx, facts)
        wander_acc += step
        game["t"] = nxt
        d = date_of(nxt)
        # scheduled events (exactly once)
        for ev in game["schedule"]:
            if not ev.get("fired") and ev["at"] <= nxt:
                ev["fired"] = True
                facts.append({"type": "SCHEDULED_EVENT", "id": ev["id"], "kind": ev.get("kind", "event"), "effect": ev.get("effect"), "text": ev.get("text"), "at": date_of(ev["at"])["label"],
                              "visibility": ev.get("visibility", "dm_only"), "narrate": "in-fiction only; never say it was scheduled (FB-152)" if ev.get("visibility", "dm_only") == "dm_only" else None})
                if ev.get("flag"):
                    game["flags"][ev["flag"]] = True
                if ev.get("kind") == "bond_return" and (ev.get("effect") or {}).get("beast"):      # FB-146: the bond pulls the beast back
                    try:
                        import beast as _BE
                        _BE.come_back(game, ev["effect"]["beast"], "bond pull")
                    except Exception as _e:
                        facts.append({"type": "BOND_PULL_ERROR", "error": str(_e), "dm_only": True})
                if ev.get("kind") == "bond_promote" and (ev.get("effect") or {}).get("beast"):     # FB-159: the bond beat makes the beast a full companion
                    try:
                        import beast as _BE
                        _BE.promote(game, ev["effect"]["beast"], "bond beat deadline")
                        facts.append({"type": "COMPANION_PROMOTED", "beast": ev["effect"]["beast"], "dm_only": True,
                                      "narrate": "Phase 2: the party hears her voice for the first time. Ranger features, spells and the 120 ft telepathic voice are now online. Describe what they perceive, never the rule."})
                    except Exception as _e:
                        facts.append({"type": "BOND_PROMOTE_ERROR", "error": str(_e), "dm_only": True})
        if nxt % DAY == 0:                                     # midnight: day change
            _wb = None
            try:                                              # Phase 3 planar bleed: weather bias on newly drawn days (None below the thresholds = the chain unchanged)
                import planar as _planar
                _wb = _planar.weather_bias(game) or None
            except Exception:
                _wb = None
            if _wb:
                today, fc = W.roll_day(roller, game["region"], d["season"], game["weather"]["prev_state"], game["weather"]["forecast"], bias=_wb)
            else:
                today, fc = W.roll_day(roller, game["region"], d["season"], game["weather"]["prev_state"], game["weather"]["forecast"])
            game["weather"] = {"today": today, "forecast": fc, "prev_state": today["state"], "day": d["day_index"]}
            cd = campaign_day(nxt, game)                      # FB-62: every midnight crossed is logged (multi-day jumps log each roll)
            facts.append({"type": "DAY_ROLL", "campaign_day": cd, "date": d["label"].split(",")[0] + f", year {d['year']}", "weekday": d["weekday"], "season": d["season"],
                          "weather": W.sentence_facts(today), "announce": f"A new day begins: {dm_date(nxt)} ({d['weekday']}), {today['state']}."})
            facts.append({"type": "WEATHER", "day": d["label"], **W.sentence_facts(today), "forecast_dm_only": [f["state"] for f in fc], "dm_only_fields": ["forecast_dm_only"]})
            if game["supplies"].get("eating", True):
                try:
                    import supplies as _sup
                    _sup.sync(game)                          # FB-73: eat by the real headcount (person-days)
                except Exception:
                    pass
                n = game["supplies"].get("party_size", 2)
                game["supplies"]["rations"] = max(0, game["supplies"]["rations"] - n)
                if game["supplies"]["rations"] <= n * 2:
                    facts.append({"type": "SUPPLY", "item": "rations", "left": game["supplies"]["rations"], "note": "low" if game["supplies"]["rations"] else "NONE LEFT"})
            facts += offscreen_turn(game, ctx, roller, d)
        elif nxt % DAY in {a * 3600 for _, a, _ in PARTS}:
            sh = W.intraday(roller, game["region"], d["season"], game["weather"]["today"], d["part"]) if game["weather"].get("today") else None
            facts.append({"type": "PART_OF_DAY", "part": d["part"], "time": d["time"]})
            if sh:
                facts.append(sh)
        if game.get("hourly_weather") and nxt % 3600 == 0 and nxt % DAY != 0 and game["weather"].get("today"):
            import timecost
            new, hf = W.hourly(roller, game["region"], d["season"], game["weather"]["today"], timecost.table()["hourly_weather_shift_chance"])
            if hf:
                game["weather"]["today"] = new
                facts.append(hf)
    # wandering / encounter checks by elapsed time
    wd = game["wander"]
    every = wd.get("check_every_s")                # v2.1 (item M): a check every 10 game-minutes, against the authored table, alert raises the chance
    interval = every or wd.get("interval_s", 3600)
    n_checks = int(wander_acc // interval)
    if ctx.get("no_wander"):                      # FB-76: combat rounds keep accumulating time but never roll a wandering check mid-fight (the next advance pays them)
        wd["acc"] = wander_acc
        n_checks = 0
    else:
        wd["acc"] = wander_acc - n_checks * interval
    for i in range(min(n_checks, 144 if every else 24)):
        alert = ctx["alert"] if "alert" in ctx else (game["flags"].get("alert", 0) if isinstance(game["flags"].get("alert", 0), int) else 0)
        base = wd.get("chance", 0.1)
        if every and wd.get("interval_s") and wd["interval_s"] != every:
            base = base * every / wd["interval_s"]      # authored per-interval chance, spread over the shorter check interval (same expected rate)
        if wd.get("per_alert") is not None:
            chance = min(0.95, base + wd["per_alert"] * alert)
        else:
            chance = base * (1.0 + 0.25 * alert)
        pick = roller.draw({"event": chance, "none": 1 - chance}, who="clock", context="wandering check")[0]
        if every:
            facts.append({"type": "WANDER_CHECK", "n": i + 1, "p": round(chance, 4), "event": pick == "event", "dm_only": True})
        if pick == "event":
            table = ctx.get("event_table") or wd.get("table") or _cfg_wander_table()
            if table:
                entry = roller.draw({str(i2): w for i2, (_, w) in enumerate(table)}, who="clock", context="wandering event table")[0]
                facts.append({"type": "WANDER", "event": table[int(entry)][0]})
            else:
                facts.append({"type": "WANDER", "event": "something stirs (no table authored)"})
            try:                                             # FB-156: tracked saves only: DM-ONLY tier-weighted creatures for this environment (key ends _dm_only: stripped for players)
                import environment as _env
                _h = _env.hint(game)
                if _h:
                    facts[-1]["pool_dm_only"] = _h
            except Exception:
                pass
            try:                                             # Creature Arc Director (2026-12-05): DM-ONLY monster pressure + due signs (table setting bestiary_seams=off silences it)
                import settings as _ts
                if str(_ts.load().get("bestiary_seams", "on")).lower() != "off":
                    import bestiary_director as _bd
                    _bh = _bd.hint(game)
                    if _bh:
                        facts[-1]["bestiary_dm_only"] = _bh
            except Exception:
                pass
    facts += tick_effects(ctx.get("enc"), seconds)
    try:                                                     # FB-76: timed spell/ability effects end when the world clock passes them
        import statusfx
        facts += statusfx.timed_expire(game, ctx.get("enc"))
    except Exception as _e:
        facts.append({"type": "info", "note": f"timed-effect expiry failed: {_e}", "dm_only": True})
    if not game.get("_selftest"):                            # FB-101/102: involuntary shapechanger clock (the shifter); DM-only, silent, inert unless the scope has its files
        try:
            import shiftclock
            _enc = ctx.get("enc") or {}
            facts += shiftclock.on_time(game, t0, game["t"], roller, in_combat=bool(_enc.get("active")))
        except Exception:
            pass
        try:                                                 # FB-104: fled creatures heal and may return (DM-only; empty ledger = no-op)
            import pursuit
            facts += pursuit.on_time(game, t0, game["t"], roller)
        except Exception:
            pass
    if not game.get("_selftest"):                            # FB-53: a throwaway self-test clock must never drive the live scope's crew pay / offscreen state
        try:                                                 # FB-40: crew pay (scope demo_harbor only; inert elsewhere)
            import crewpay
            facts += crewpay.on_time(t0, game["t"], roller)
        except Exception:
            pass
        try:                                                 # FB-42: offscreen agency for the absent player's PC (same scope gate; DM-only)
            import offscreen
            facts += offscreen.on_time(t0, game["t"], roller)
        except Exception:
            pass
        try:                                                 # DMG-2024 area 5: campaign conflict clocks tick offscreen (only when the campaign's campaign_layer.auto_tick is on)
            import campaign_layer
            facts += campaign_layer.on_time(game, t0, game["t"], roller)
        except Exception:
            pass
        try:                                                 # Phase 3 (2026-12-05): envelope due notices; rumors / offscreen projects / food web tick only with phase3.auto_tick (DM-only)
            import phase3_hooks
            facts += phase3_hooks.on_time(game, t0, game["t"], roller)
        except Exception:
            pass
    d1 = date_of(game["t"])
    facts.insert(0, {"type": "TIME", "why": why, "elapsed_s": seconds, "now": d1["label"], "part": d1["part"], "weekday": d1["weekday"], "season": d1["season"], "t": game["t"], "campaign_day": campaign_day(game["t"], game)})
    return facts


def _elapse(game, step, roller, ctx, facts):
    """Continuous consumables and clocks over `step` seconds."""
    for name, c in list(game["consumables"].items()):
        if c.get("burning") and c.get("left_s", 0) > 0:
            c["left_s"] -= step
            if c["left_s"] <= 0:
                facts.append({"type": "SUPPLY", "item": name, "note": f"{name} burns out"})
                if game["supplies"].get("torches", 0) > 0 and c.get("auto_replace", True):
                    game["supplies"]["torches"] -= 1; c["left_s"] = c.get("duration_s", 3600)
                    facts.append({"type": "SUPPLY", "item": "torches", "left": game["supplies"]["torches"], "note": "a fresh torch is lit"})
                else:
                    c["burning"] = False
    for cid, clk in game["clocks"].items():
        ev = clk.get("every_s")
        if not ev or clk.get("filled", 0) >= clk["segments"]:
            continue
        clk["acc"] = clk.get("acc", 0) + step
        while clk["acc"] >= ev and clk["filled"] < clk["segments"]:
            clk["acc"] -= ev
            clk["filled"] += 1
            facts.append({"type": "CLOCK", "id": cid, "name": clk.get("name", cid), "filled": clk["filled"], "of": clk["segments"], "visible": clk.get("visible", False)})
            if clk["filled"] >= clk["segments"]:
                facts.append({"type": "CLOCK_FULL", "id": cid, "name": clk.get("name", cid), "on_full": clk.get("on_full"), "player_cue": clk.get("player_cue")})
                if clk.get("sets_flag"):
                    game["flags"][clk["sets_flag"]] = True


def offscreen_turn(game, ctx, roller, d):
    """Cheap world turn at each day change: NPC agendas progress, town rumors/events roll. Never touches the party's state."""
    facts = []
    store = ctx.get("store")
    if store is not None:
        for cr in store.all():
            rec = cr.d
            if rec["role"] in ("npc", "boss") and rec.get("tier") in ("T1", "T2") and rec["agenda"].get("current_plan") and rec["status"] == "alive":
                p = rec["agenda"].get("progress_chance", 0.12)
                pick = roller.draw({"advance": p, "hold": 1 - p}, who=rec["id"], context="offscreen: NPC agenda")[0]
                if pick == "advance":
                    rec["agenda"]["progress"] = rec["agenda"].get("progress", 0) + 1
                    store.save(rec)
                    facts.append({"type": "WORLD_TURN", "who": rec["id"], "plan": rec["agenda"]["current_plan"], "progress": rec["agenda"]["progress"], "dm_only": True})
    tt = ctx.get("town_table") or game.get("town_events") or []
    if tt:
        key = roller.draw({str(i): w for i, (_, w) in enumerate(tt)}, who="world", context="offscreen: town event")[0]
        ev = tt[int(key)][0]
        if ev and ev != "nothing":
            facts.append({"type": "TOWN_EVENT", "event": ev, "day": d["label"]})
    return facts


def schedule(game, at_t, id_, text=None, kind="event", effect=None, flag=None, visibility="dm_only"):
    """FB-152: visibility 'dm_only' (default) = never shown or counted down to players before it fires; 'player' = a known appointment."""
    game["schedule"].append({"id": id_, "at": int(at_t), "text": text, "kind": kind, "effect": effect, "flag": flag, "fired": False, "visibility": visibility})
    return game["schedule"][-1]
