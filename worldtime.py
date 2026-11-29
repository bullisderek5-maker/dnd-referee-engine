"""FB-63: WORLD TIME. How people in the world talk about hours, days, months, seasons, tides and the moon.

The engine strip keeps 24-hour military time (the DM is ex-Navy). Narration, NPC speech, the captain's log and characters use
context-specific WORLD TIME: this module translates a world datetime into the speech of a speaker class (a "dialect").

Pure functions, no engine imports, no state writes.  A world datetime is the engine's integer `t`: seconds since 1 Hammer, Year 1, 00:00
(clock.py).  The same calendar layout is rebuilt here so this module never imports clock.py.

Dialects: sailor, navy, harbor, folk, town, scholar, sea_elf, fey, dwarf  (data/tables/worldtime_dialects.json)
Calendar: Calendar of Harptos, 12 x 30 days + 5 festival days (data/tables/worldtime_calendar.json). Moon, tide and sun are HOMEBREW models.

CLI:  python3.11 worldtime.py say sailor "5 Eleint 1 14:30"     (see `python3.11 worldtime.py help`)
"""
import json
import math
import os
import re
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
TABLES = os.path.join(HERE, "data", "tables")
DAY = 86400

# ------------------------------------------------------------------ data
_CACHE = {}


def _load(name):
    if name not in _CACHE:
        with open(os.path.join(TABLES, name), encoding="utf-8") as fh:
            _CACHE[name] = json.load(fh)
    return _CACHE[name]


def _cal():
    return _load("worldtime_calendar.json")


def _dia():
    return _load("worldtime_dialects.json")


def _terms():
    d = _load("worldtime_terms.json")["terms"]
    if "_lc" not in _CACHE:
        _CACHE["_lc"] = {k.lower(): (k, v) for k, v in d.items()}
    return _CACHE["_lc"]


MONTH_NAMES = ["Hammer", "Alturiak", "Ches", "Tarsakh", "Mirtul", "Kythorn", "Flamerule", "Eleasis", "Eleint", "Marpenoth", "Uktar", "Nightal"]
FEST_AFTER = {"Hammer": "Midwinter", "Tarsakh": "Greengrass", "Flamerule": "Midsummer", "Eleint": "Highharvestide", "Uktar": "Feast of the Moon"}
MONTH_SEASON = {"Hammer": "winter", "Alturiak": "winter", "Ches": "spring", "Tarsakh": "spring", "Mirtul": "spring", "Kythorn": "summer", "Flamerule": "summer",
                "Eleasis": "summer", "Eleint": "autumn", "Marpenoth": "autumn", "Uktar": "autumn", "Nightal": "winter"}   # same as clock.py MONTHS

# layout[i] = (month_or_festival_name, day, is_festival, season, month_index or None)
LAYOUT = []
for _i, _m in enumerate(MONTH_NAMES):
    for _d in range(1, 31):
        LAYOUT.append((_m, _d, False, MONTH_SEASON[_m], _i))
    if _m in FEST_AFTER:
        LAYOUT.append((FEST_AFTER[_m], 1, True, MONTH_SEASON[_m], None))
assert len(LAYOUT) == 365
YEAR_DAYS = 365

DIALECTS = ["sailor", "navy", "harbor", "folk", "town", "scholar", "sea_elf", "fey", "dwarf"]
ROLE_DIALECT = {   # speaker class / role words -> dialect (extend freely)
    "sailor": "sailor", "deckhand": "sailor", "bosun": "sailor", "boatswain": "sailor", "mate": "sailor", "first mate": "sailor", "captain": "sailor", "helmsman": "sailor",
    "pirate": "sailor", "privateer": "sailor", "gunner": "sailor", "ship's officer": "sailor", "officer": "sailor", "crew": "sailor", "marine": "sailor",
    "navy": "navy", "the port": "navy", "admiral": "navy", "fleet": "navy", "commodore": "navy",
    "harbor": "harbor", "harbormaster": "harbor", "dockhand": "harbor", "dock hand": "harbor", "dock worker": "harbor", "longshoreman": "harbor", "harbor master": "harbor", "harbour": "harbor", "stevedore": "harbor", "docker": "harbor", "pilot": "harbor", "ferryman": "harbor", "wharfinger": "harbor", "port": "harbor",
    "farmer": "folk", "fisher": "folk", "fisherman": "folk", "fishwife": "folk", "laborer": "folk", "labourer": "folk", "peasant": "folk", "villager": "folk", "shepherd": "folk",
    "tavern": "folk", "innkeeper": "folk", "hermit": "folk", "commoner": "folk",
    "merchant": "town", "shopkeeper": "town", "clerk": "town", "tradesman": "town", "tradesperson": "town", "guard": "town", "watchman": "town", "townsfolk": "town", "artisan": "town", "banker": "town",
    "noble": "scholar", "scholar": "scholar", "priest": "scholar", "cleric": "scholar", "clergy": "scholar", "sage": "scholar", "wizard": "scholar", "monk": "scholar", "acolyte": "scholar", "lord": "scholar", "lady": "scholar",
    "sea elf": "sea_elf", "sea-elf": "sea_elf", "elf": "sea_elf", "merfolk": "sea_elf", "triton": "sea_elf",
    "fey": "fey", "fairy": "fey", "sprite": "fey", "pixie": "fey", "satyr": "fey", "dryad": "fey", "eladrin": "fey",
    "dwarf": "dwarf", "dwarven": "dwarf", "gnome": "dwarf", "smith": "dwarf", "miner": "dwarf",
}
_FALLBACK = {"navy": "sailor", "town": "folk", "scholar": "harbor", "dwarf": "folk", "fey": "sea_elf", "sailor": "harbor", "harbor": "sailor", "folk": "harbor", "sea_elf": "fey"}


def dialect_for(role):
    """Map a speaker role/class string (case-insensitive, substring ok) to a dialect key. Unknown -> 'folk'."""
    if role in DIALECTS:
        return role
    r = (role or "").strip().lower()
    if r in ROLE_DIALECT:
        return ROLE_DIALECT[r]
    for k in sorted(ROLE_DIALECT, key=len, reverse=True):
        if k in r:
            return ROLE_DIALECT[k]
    return "folk"


def _dialect(name):
    d = dialect_for(name)
    return d, _dia()["dialects"][d]


# ------------------------------------------------------------------ small helpers
_NW = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
       "seventeen", "eighteen", "nineteen", "twenty"]
_ORD = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth", 7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth", 11: "eleventh", 12: "twelfth",
        13: "thirteenth", 14: "fourteenth", 15: "fifteenth", 16: "sixteenth", 17: "seventeenth", 18: "eighteenth", 19: "nineteenth", 20: "twentieth", 21: "twenty-first",
        22: "twenty-second", 23: "twenty-third", 24: "twenty-fourth", 25: "twenty-fifth", 26: "twenty-sixth", 27: "twenty-seventh", 28: "twenty-eighth", 29: "twenty-ninth", 30: "thirtieth"}


def nw(n):
    return _NW[n] if 0 <= n < len(_NW) else str(n)


def ordinal(n):
    return _ORD.get(n, f"{n}th")


def pick(variants, t, salt="", variant=None):
    """Deterministic variant choice: stable within a half-hour of world time (no flicker), different across the day. `variant` int overrides."""
    if not variants:
        return ""
    if variant is not None:
        return variants[variant % len(variants)]
    return variants[zlib.crc32(f"{salt}:{int(t) // 1800}".encode()) % len(variants)]


# ------------------------------------------------------------------ term registry + markers
_MARK = re.compile(r"\[\[(.+?)\]\]")


def gloss_of(term):
    ent = _terms().get(term.lower())
    return ent[1]["gloss"] if ent else ""


def render(text, seen=None):
    """Resolve [[term]] markers.  seen=None: strip markers (no glosses).  seen=set/list: gloss rare terms once (adds the term to `seen`)."""
    def sub(m):
        term = m.group(1)
        ent = _terms().get(term.lower())
        if seen is None or not ent:
            return term
        key = term.lower()
        info = ent[1]
        already = key in (seen if isinstance(seen, set) else set(seen))
        if info.get("gloss_first") and info.get("gloss") and not already:
            (seen.add(key) if isinstance(seen, set) else seen.append(key))
            return f"{term} ({info['gloss']})"
        if not already:
            (seen.add(key) if isinstance(seen, set) else seen.append(key))
        return term
    return _MARK.sub(sub, text)


def terms_in(text):
    """Registry terms marked in a raw template string (for callers that want to know what would be glossed)."""
    return [m.group(1) for m in _MARK.finditer(text)]


def term_info(term):
    ent = _terms().get(term.lower())
    return dict(ent[1], term=ent[0]) if ent else None


def registry():
    return {k: v for k, v in _load("worldtime_terms.json")["terms"].items()}


# ------------------------------------------------------------------ calendar
def parse_t(when):
    """Accept int seconds, a date_parts dict, or a string: 't=123456' or '5 Eleint 1 14:30' / 'Midwinter 2 08:00' / '5 Eleint year 1'. Returns int t."""
    if isinstance(when, dict):
        return int(when["t"])
    if isinstance(when, (int, float)):
        return int(when)
    s = str(when).strip()
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    m = re.fullmatch(r"t\s*=\s*(-?\d+)", s)
    if m:
        return int(m.group(1))
    hm = re.search(r"(\d{1,2}):(\d{2})", s)
    hour, minute = (int(hm.group(1)), int(hm.group(2))) if hm else (8, 0)
    if hm:
        s = s.replace(hm.group(0), " ")
    year = 1
    ym = re.search(r"(?:year|y)\s*(\d+)", s, re.I)
    if ym:
        year = int(ym.group(1))
        s = s.replace(ym.group(0), " ")
    toks = [x for x in re.split(r"[\s,]+", s) if x]
    day = None
    name = []
    for tk in toks:
        if re.fullmatch(r"\d+(st|nd|rd|th)?", tk, re.I) and day is None:
            day = int(re.sub(r"\D", "", tk))
        elif re.fullmatch(r"\d+", tk) and not ym and day is not None:
            year = int(tk)
        elif tk.lower() not in ("of", "the"):
            name.append(tk)
    nm = " ".join(name).lower()
    for i, (n, d, fest, season, mi) in enumerate(LAYOUT):
        if n.lower() == nm and (fest or d == (day or 1)):
            return ((year - 1) * YEAR_DAYS + i) * DAY + hour * 3600 + minute * 60
    raise ValueError(f"cannot parse world date {when!r}")


def make_t(year=1, month="Hammer", day=1, hour=8, minute=0):
    return parse_t(f"{day} {month} year {year} {hour:02d}:{minute:02d}")


def date_parts(when):
    """Calendar facts for a world time. Keys: t, year, doy (0-based day of year), month (None on a festival day), day, festival, tenday (1-3 or None), tenday_day (1-10 or None),
    dayname, season, season_progress (0..1), hour, minute, day_index."""
    t = parse_t(when)
    di, sec = divmod(t, DAY)
    year = di // YEAR_DAYS + 1
    doy = di % YEAR_DAYS
    name, day, fest, season, mi = LAYOUT[doy]
    h, m = sec // 3600, (sec % 3600) // 60
    td = tn = None
    dayname = None
    if not fest:
        td = (day - 1) % 10 + 1
        tn = (day - 1) // 10 + 1
        cal = _cal()["tenday_days"][str(td)]
        dayname = cal["homebrew"] or cal["ord"]
    # season progress: position within the contiguous run of the same season (wraps around the year-end)
    lo = doy
    while LAYOUT[(lo - 1) % YEAR_DAYS][3] == season and (doy - lo) < YEAR_DAYS:
        lo -= 1
    hi = doy
    while LAYOUT[(hi + 1) % YEAR_DAYS][3] == season and (hi - doy) < YEAR_DAYS:
        hi += 1
    prog = (doy - lo) / max(1, (hi - lo))
    return {"t": t, "day_index": di, "year": year, "doy": doy, "month": None if fest else name, "month_index": mi, "day": day,
            "festival": name if fest else None, "tenday": tn, "tenday_day": td, "dayname": dayname, "season": season, "season_progress": round(prog, 3),
            "hour": h, "minute": m}


def month_info(month):
    for mo in _cal()["months"]:
        if mo["name"].lower() == str(month).lower() or mo["folk"].lower() == str(month).lower():
            return mo
    return None


def festival_info(name):
    for f in _cal()["festivals"]:
        if f["name"].lower() == str(name).lower():
            return f
    return None


def festival_on(when):
    return date_parts(when)["festival"]


def next_festival(when):
    """-> (festival_name, days_away) the next festival day strictly after today (days_away 0 if today is one)."""
    p = date_parts(when)
    for k in range(0, YEAR_DAYS + 1):
        n, d, fest, s, mi = LAYOUT[(p["doy"] + k) % YEAR_DAYS]
        if fest:
            return n, k
    return None, None


def festivals_between(t0, t1):
    """Festival days whose calendar day starts inside [t0, t1]. -> [(name, t_of_midnight, year)]"""
    out = []
    d0, d1 = parse_t(t0) // DAY, parse_t(t1) // DAY
    for di in range(int(d0), int(d1) + 1):
        n, d, fest, s, mi = LAYOUT[di % YEAR_DAYS]
        if fest:
            out.append((n, di * DAY, di // YEAR_DAYS + 1))
    return out


def day_of_year(when):
    return date_parts(when)["doy"] + 1


def season_of(when):
    return date_parts(when)["season"]


def is_marketday(when):
    return date_parts(when)["tenday_day"] == 5


def is_restday(when):
    return date_parts(when)["tenday_day"] == 10


def month_saying(month, variant=0):
    mo = month_info(month)
    return mo["saying"][variant % len(mo["saying"])] if mo else ""


# ------------------------------------------------------------------ sun (HOMEBREW model, mid-latitude coast)
LATITUDE = 44.0                      # degrees north; configurable via sun(lat=)
_SPRING_EQ = 79                      # layout index (0-based) of Ches 19 = 61 + 18


def sun(when, lat=LATITUDE):
    """Sunrise/sunset in minutes after midnight (solar time, no longitude, no refraction fudge beyond +6 min). Solstices Kythorn 20 / Nightal 20 (UNVERIFIED lore dates)."""
    p = date_parts(when)
    decl = math.radians(23.44) * math.sin(2 * math.pi * (p["doy"] - _SPRING_EQ) / YEAR_DAYS)
    x = -math.tan(math.radians(lat)) * math.tan(decl)
    x = max(-1.0, min(1.0, x))
    half = math.degrees(math.acos(x)) / 15.0 * 60.0 + 6.0          # minutes of half-day, + refraction
    rise, sset = 720 - half, 720 + half
    f = lambda m: f"{int(m // 60):02d}:{int(m % 60):02d}"
    return {"sunrise": rise, "sunset": sset, "daylight_h": round((sset - rise) / 60.0, 2), "sunrise_hm": f(rise), "sunset_hm": f(sset)}


PHASES = _dia()["phases"]


def phase_of(when, lat=LATITUDE):
    """Sun-relative part of the day: one of PHASES.  Dawn and dusk DRIFT with the seasons."""
    p = date_parts(when)
    m = p["hour"] * 60 + p["minute"]
    s = sun(when, lat)
    sr, ss = s["sunrise"], s["sunset"]
    bounds = [sr - 90, sr - 30, sr + 10, sr + 100, 630, 705, 780, ss - 150, ss - 45, ss + 20, ss + 75, 1350]
    for i in range(1, len(bounds)):      # keep monotonic at extreme latitudes
        bounds[i] = max(bounds[i], bounds[i - 1])
    names = PHASES
    for i, b in enumerate(bounds):
        if m < b:
            return names[i]
    return names[-1]


# ------------------------------------------------------------------ moon + tide (HOMEBREW deterministic models)
SYNODIC_DAYS = 29.5                  # exactly 57 tidal periods; keeps tide timing locked to the moon with no monthly drift
TIDE_PERIOD_S = SYNODIC_DAYS * DAY / 57.0          # 44 716.8 s = 12h 25m 16.8s (semi-diurnal)
MOON_EPOCH_S = 0                     # new moon at 1 Hammer Y1 00:00 (change to shift the whole cycle)
HW_LAG_S = 3 * 3600                  # high water this long after the moon-and-sun alignment moment at new moon (port "establishment")
MOON8 = ["new", "waxing crescent", "first quarter", "waxing gibbous", "full", "waning gibbous", "last quarter", "waning crescent"]


def moon(when):
    """-> {age_days, frac (0..1), phase (8 names, matches clock.py MOON names), illumination 0..1, spring (bool: within ~2 days of new/full)}"""
    t = parse_t(when)
    age = ((t - MOON_EPOCH_S) / DAY) % SYNODIC_DAYS
    frac = age / SYNODIC_DAYS
    idx = int((frac * 8) + 0.5) % 8
    illum = (1 - math.cos(2 * math.pi * frac)) / 2
    d = min(age, abs(age - SYNODIC_DAYS / 2), SYNODIC_DAYS - age)
    return {"age_days": round(age, 2), "frac": round(frac, 4), "phase": MOON8[idx], "illumination": round(illum, 3), "spring": d <= 2.0}


def tide(when):
    """Deterministic semi-diurnal tide locked to the moon. -> dict(state, phase 0..1 (0 = high water), height_ft above low, range_ft, next_high_s, next_low_s, hw_t, kind spring|mid|neap)"""
    t = parse_t(when)
    age = ((t - MOON_EPOCH_S) / DAY) % SYNODIC_DAYS
    c = math.cos(2 * math.pi * age / SYNODIC_DAYS)
    rng = 4.0 + 9.0 * c * c                          # 4 ft (neap) .. 13 ft (spring)
    kind = "spring" if c * c > 0.8 else ("neap" if c * c < 0.2 else "mid")
    ph = ((t - MOON_EPOCH_S - HW_LAG_S) % TIDE_PERIOD_S) / TIDE_PERIOD_S
    height = rng / 2.0 * (1 + math.cos(2 * math.pi * ph))
    if ph < 0.04 or ph >= 0.96:
        st = "high_slack"
    elif ph < 0.20 or (0.36 <= ph < 0.46):
        st = "ebb"
    elif ph < 0.36:
        st = "ebb_strong"
    elif ph < 0.54:
        st = "low_slack"
    elif ph < 0.64 or ph >= 0.80:
        st = "flood"
    else:
        st = "flood_strong"
    to_next_high = ((1.0 - ph) % 1.0) * TIDE_PERIOD_S if ph > 0 else 0.0
    to_next_low = ((0.5 - ph) % 1.0) * TIDE_PERIOD_S
    return {"state": st, "phase": round(ph, 4), "height_ft": round(height, 1), "range_ft": round(rng, 1), "kind": kind, "moon": moon(t)["phase"],
            "next_high_s": int(to_next_high), "next_low_s": int(to_next_low), "t": t}


def tide_times(when, count=4):
    """The next `count` tide turns [(kind 'high'|'low', t)] from `when`."""
    t = parse_t(when)
    tt = tide(t)
    ev = []
    for k in range(count + 2):
        ev.append(("high", t + tt["next_high_s"] + int(k * TIDE_PERIOD_S)))
        ev.append(("low", t + tt["next_low_s"] + int(k * TIDE_PERIOD_S)))
    return sorted(ev, key=lambda e: e[1])[:count]


def tide_phrase(when, dialect="sailor", variant=None, seen=None, detail=True):
    """'the flood running hard; high water in about three hours' in the speaker's words."""
    t = parse_t(when)
    d, dia = _dialect(dialect)
    tt = tide(t)
    tides = dia.get("tide") or {}
    src = d
    while not tides.get(tt["state"]) and src in _FALLBACK:
        src = _FALLBACK[src]
        tides = _dia()["dialects"][src].get("tide") or {}
        if tides.get(tt["state"]):
            break
    base = pick(tides.get(tt["state"], [tt["state"].replace("_", " ")]), t, "tide" + d, variant)
    out = base
    if detail:
        if tt["state"] in ("ebb", "ebb_strong", "high_slack"):
            nxt_s, what = tt["next_low_s"], "low water"
        else:
            nxt_s, what = tt["next_high_s"], "high water"
        if nxt_s is not None:
            out += f"; {what} in {_rough(d, nxt_s)}"
    if tt["kind"] != "mid" and detail:
        out += "; " + ("a [[spring tide]], the water high and fast" if tt["kind"] == "spring" else "a [[neap tide]], little range today")
    return render(out, seen)


def _rough(d, seconds):
    half_hours = max(1, int(round(seconds / 1800.0)))
    if d in ("sailor", "navy"):
        return f"about {nw(half_hours)} bell" + ("" if half_hours == 1 else "s") if half_hours <= 8 else f"about {nw(int(round(half_hours / 2.0)))} hours"
    if half_hours < 2:
        return "under an hour"
    h = int(round(half_hours / 2.0))
    return f"about {nw(h)} hour" + ("" if h == 1 else "s")


# ------------------------------------------------------------------ bells (US Navy convention)
WATCHES = [("middle watch", 0, 4), ("morning watch", 4, 8), ("forenoon watch", 8, 12), ("afternoon watch", 12, 16),
           ("first dog watch", 16, 18), ("last dog watch", 18, 20), ("first watch", 20, 24)]


def watch_name(minute_of_day):
    h = (minute_of_day // 60) % 24
    for n, a, b in WATCHES:
        if a <= h < b:
            return n
    return "first watch"


def _strikes():
    """[(minute_of_day, bells, watch_the_strike_belongs_to)] sorted; dog watches follow the US Navy (4 bells at 1800, 8 bells at 2000)."""
    out = [(0, 8, "first watch")]
    for n, a, b in WATCHES:
        k = 0
        m = a * 60 + 30
        while m <= b * 60:
            k += 1
            bells = k
            if n == "last dog watch" and m == b * 60:
                bells = 8
            elif n == "first dog watch":
                bells = k
            elif n != "first dog watch" and n != "last dog watch":
                bells = k
            if m < 1440:
                out.append((m, bells, n))
            m += 30
    return sorted(out)


STRIKES = _strikes()


def bell_state(minute_of_day):
    """-> dict(bells, strike_watch, since_min, watch, next_bells, next_min). `watch` = the watch in progress."""
    m = minute_of_day % 1440
    last = max((s for s in STRIKES if s[0] <= m), key=lambda s: s[0])
    nxt = min((s for s in STRIKES if s[0] > m), default=(1440, 8, "first watch"), key=lambda s: s[0])
    return {"bells": last[1], "strike_watch": last[2], "since_min": m - last[0], "watch": watch_name(m), "next_bells": nxt[1], "next_min": nxt[0]}


def bells_phrase(bells):
    return f"{nw(bells)} bell" + ("" if bells == 1 else "s")


def bell_forms(when, formal=False):
    """Several ways to say a ship's bell time (US Navy)."""
    p = date_parts(when)
    m = p["hour"] * 60 + p["minute"]
    b = bell_state(m)
    bl, since = bells_phrase(b["bells"]), b["since_min"]
    nxt = bells_phrase(b["next_bells"])
    w = b["watch"]
    out = []
    if since < 4:
        sw = b["strike_watch"]
        if b["bells"] == 8:
            out += [f"eight bells, the {sw} relieved", f"eight bells, the {w} set"]
        else:
            out += [f"{bl} in the {sw}", f"{bl} of the {sw}"]
            if formal:
                out += [f"{ordinal(b['bells'])} bell of the {sw}"]
    elif since < 15:
        out += [f"just past {bl}, {w}", f"a little past {bl} in the {w}"]
    elif since < 25:
        out += [f"a [[half-glass]] past {bl}, {w}", f"half a bell past {bl} in the {w}"] if not formal else [f"a quarter-hour past {bl}, {w}"]
    else:
        out += [f"getting on for {nxt}, {w}", f"close on {nxt} in the {w}"]
    return out


# ------------------------------------------------------------------ say()
def say(dialect, when, variant=None, seen=None, with_tide=None, lat=LATITUDE):
    """Short phrase for the time of day in `dialect` (or a role word). `seen` (set/list) turns on first-use glosses and records them."""
    t = parse_t(when)
    d, dia = _dialect(dialect)
    ph = phase_of(t, lat)
    forms = list(dia["phase"][ph])
    if dia.get("uses_bells"):
        bf = bell_forms(t, formal=(d == "navy"))
        # sailors/navy: lead with the bell time, mix in the sun phase
        forms = bf + forms[:1] if d == "sailor" else bf + forms[:1]
    out = pick(forms, t, "say" + d, variant)
    wt = dia.get("tide_default", False) if with_tide is None else with_tide
    if wt:
        out += ", " + tide_phrase(t, d, variant=variant, detail=False)
    return render(out, seen)


def say_clock(dialect, hour, minute=0, when=None, variant=None, seen=None):
    """Convenience: say() for an HH:MM on the day of `when` (default Year 1 day 1)."""
    base = (parse_t(when) // DAY) * DAY if when is not None else 0
    return say(dialect, base + hour * 3600 + minute * 60, variant=variant, seen=seen)


# ------------------------------------------------------------------ elapsed
def elapsed_phrase(dialect, seconds, variant=None, seen=None):
    """'a half-glass', 'two bells', 'a tide', 'a tenday gone' ...  Sub-day uses the dialect rule table; a day or more uses days/tendays/months/years."""
    d, dia = _dialect(dialect)
    s = abs(int(seconds))
    if s < DAY * 1.5:
        for r in dia["elapsed"]:
            if s < r["max"]:
                unit = r.get("unit")
                n = max(1, int(round(s / float(unit)))) if unit else 1
                tpl = pick((r.get("one") if (n == 1 and r.get("one")) else r["tpl"]), s, "el" + d, variant)
                if unit and "{nw}" in tpl and n == 1:
                    tpl = tpl.replace("{nw} bells' worth", "one bell's worth").replace("{nw} bells'", "one bell's").replace("{nw} bells", "one bell").replace("{nw} hours", "an hour")
                return render(tpl.format(nw=nw(n), n=n), seen)
    days = s / float(DAY)
    L = dia["long"]
    if days < 9.5:
        n = max(1, int(round(days)))
        tpl = pick(L["days"], s, "elL" + d, variant)
        if n == 1 and "{nw} days" in tpl:
            tpl = tpl.replace("{nw} days'", "a day's").replace("{nw} days", "a day").replace("{nw} sleeps", "a sleep")
        return render(tpl.format(nw=nw(n), n=n), seen)
    if days < 30:
        n = max(1, int(round(days / 10.0)))
        key = "tenday" if n == 1 else "tendays"
        return render(pick(L[key], s, "elT" + d, variant).format(nw=nw(n), n=n), seen)
    if days < YEAR_DAYS - 15:
        n = max(1, int(round(days / 30.0)))
        key = "month" if n == 1 else "months"
        return render(pick(L[key], s, "elM" + d, variant).format(nw=nw(n), n=n), seen)
    n = max(1, int(round(days / float(YEAR_DAYS))))
    key = "year" if n == 1 else "years"
    return render(pick(L[key], s, "elY" + d, variant).format(nw=nw(n), n=n), seen)


def relative_day_phrase(dialect, now, then, seen=None):
    """'yesterday', 'since [[Marketday]]', 'two days back', 'a tenday gone' ... (then in the past)."""
    d, dia = _dialect(dialect)
    a, b = date_parts(now), date_parts(then)
    delta = a["day_index"] - b["day_index"]
    if delta < 0:
        return "later on"
    if delta == 0:
        return "earlier today"
    if delta == 1:
        return "yesterday"
    if delta <= 9 and d in ("folk", "town", "harbor"):
        for k in range(delta):                                  # a Marketday between then (exclusive) and now (inclusive)
            n_ = date_parts((b["day_index"] + 1 + k) * DAY)
            if n_["tenday_day"] == 5:
                return render("since [[Marketday]]", seen)
    return elapsed_phrase(d, delta * DAY, variant=0, seen=seen) + " back"


# ------------------------------------------------------------------ date + season
def date_phrase(dialect, when, variant=None, seen=None):
    """'the sixth day of Eleint, in the year 1' (scholar) vs 'a sixth-day in the Fading' (folk)."""
    t = parse_t(when)
    d, dia = _dialect(dialect)
    p = date_parts(t)
    mo = month_info(p["month"]) if p["month"] else None
    mname = p["month"] or ""
    folk = f"[[{mo['folk']}]]" if mo else ""
    fmap = {"ord": ordinal(p["day"]), "Ord": ordinal(p["day"]).capitalize(), "day": p["day"], "month": mname, "folk": folk, "year": p["year"],
            "tenday": ordinal(p["tenday"]) if p["tenday"] else "", "dayname": p["dayname"] or "", "moon": moon(t)["phase"], "fest": p["festival"] or ""}
    if p["festival"]:
        fi = festival_info(p["festival"])
        tpl = pick(dia["date_fest"], t // DAY * 1800, "df" + d, variant)
        return render(tpl.format(**fmap), seen)
    if d in ("folk", "harbor", "town") and p["dayname"] and p["dayname"][0].isupper():
        fmap["dayname"] = f"[[{p['dayname']}]]"                     # Marketday / Restday / Tallyday get a one-time gloss
    tpl = pick(dia["date"], t // DAY * 1800, "dp" + d, variant)
    return render(tpl.format(**fmap), seen)


def season_phrase(dialect, when, variant=None, seen=None):
    t = parse_t(when)
    d, dia = _dialect(dialect)
    p = date_parts(t)
    pos = "early" if p["season_progress"] < 0.34 else ("mid" if p["season_progress"] < 0.67 else "late")
    opts = dia["season"][p["season"]].get(pos) or dia["season"][p["season"]]["mid"]
    return render(pick(opts, t // DAY * 1800, "se" + d, variant), seen)


def moon_phrase(when, dialect="folk"):
    m = moon(when)
    d, _ = _dialect(dialect)
    ph = m["phase"]
    if d in ("sea_elf", "fey"):
        return f"the {ph} moon" + (", tides running high" if m["spring"] else "")
    if ph == "new":
        return "a dark moon (new moon)"
    return "a full moon" if ph == "full" else f"a {ph} moon"


def full_stamp(dialect, when, seen=None):
    """One line for narration or a captain's log: date + world time of day + season + moon + tide."""
    t = parse_t(when)
    return render(f"{date_phrase(dialect, t)}, {say(dialect, t)}; {season_phrase(dialect, t)}; {moon_phrase(t, dialect)}", seen)


# ------------------------------------------------------------------ military-time translation
_MIL = [
    re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?(?:\s*(?:hours|hrs|h)\b)?", re.I),
    re.compile(r"(?<![\w:.$,/-])(?:(?<=at )|(?<=by )|(?<=until )|(?<=till )|(?<=around )|(?<=before )|(?<=after )|(?<=@ ))([01]\d|2[0-3])([0-5]\d)(?![\d:])(?:\s*(?:hours|hrs|h)\b)?", re.I),
    re.compile(r"(?<![\w:.$,/-])([01]\d|2[0-3])([0-5]\d)\s*(?:hours|hrs)\b", re.I),
]


_BARE = re.compile(r"(?<![\w:.$,/-])([01]\d|2[0-3])([0-5]\d)(?![\d:])(?!\s*(?:gold|gp|sp|cp|pp|silver|copper|feet|ft|miles?|yards?|lbs?|pounds?|days?|years?|men|souls|crew|hp|damage|tons?|casks?))", re.I)


def translate_military(text, dialect, when, seen=None, bare=False):
    """Replace military-time phrases in `text` (bare=True also catches unprefixed 'weigh anchor 0700') ('at 0400', '14:30', '1830 hours') with world speak for the same hour on the day of `when`."""
    base = (parse_t(when) // DAY) * DAY
    done = []

    def rep(m):
        h, mi = int(m.group(1)), int(m.group(2))
        if (m.start(), m.end()) in done:
            return m.group(0)
        return say(dialect, base + h * 3600 + mi * 60, seen=seen)
    out = text
    for rx in _MIL:
        out = rx.sub(rep, out)
    if bare:     # also bare HHMM (e.g. 'weigh anchor 0700'); skips money/measure units and 4-digit values that are not valid times
        out = _BARE.sub(rep, out)
    return out


# ------------------------------------------------------------------ misc reports
def dialect_table(hour_step=2, day_when="5 Eleint 1"):
    """Every dialect for every `hour_step` hours: for review (CLI `table`)."""
    base = (parse_t(day_when) // DAY) * DAY
    return {d: {f"{h:02d}:00": say(d, base + h * 3600) for h in range(0, 24, hour_step)} for d in DIALECTS}


def calendar_text():
    c = _cal()
    lines = ["CALENDAR OF HARPTOS (engine layout)"]
    for i, mo in enumerate(c["months"], 1):
        lines.append(f"{i:2d}. {mo['name']:<10} {mo['folk']:<20} {mo['season']}   \"{mo['saying'][0]}\"")
        f = [x for x in c["festivals"] if x["after"] == mo["name"]]
        for x in f:
            lines.append(f"    -- {x['name']}: {x['blurb']}")
    return "\n".join(lines)


# ------------------------------------------------------------------ CLI
def _help():
    return """worldtime.py (FB-63).  WHEN = 't=SECONDS' | integer | '5 Eleint 1 14:30' | 'Midwinter 2 08:00'
  say DIALECT WHEN [--tide]          time of day in a dialect (or a role: bosun, farmer, priest ...)
  all WHEN                           every dialect, same moment
  table [WHEN]                       every dialect every 2 hours
  elapsed DIALECT SECONDS            elapsed-time phrase
  date DIALECT WHEN                  date phrase
  season DIALECT WHEN
  tide WHEN [DIALECT]                tide state and the next turns
  moon WHEN | sun WHEN | parts WHEN  raw models
  translate DIALECT WHEN "text"      military time in text -> world speak
  calendar | festivals WHEN | terms  reference
  stamp DIALECT WHEN                 full one-line stamp
  --gloss                            (any command) gloss rare terms once, in this run
"""


def main(argv):
    a = [x for x in argv if x != "--gloss"]
    seen = set() if "--gloss" in argv else None
    if not a or a[0] in ("help", "-h", "--help"):
        print(_help())
        return 0
    c = a[0]
    try:
        if c == "say":
            print(say(a[1], a[2], seen=seen, with_tide=True if "--tide" in a else None))
        elif c == "all":
            for d in DIALECTS:
                print(f"{d:8s} {say(d, a[1], seen=seen)}")
        elif c == "table":
            tb = dialect_table(2, a[1] if len(a) > 1 else "5 Eleint 1")
            for d, rows in tb.items():
                print(f"--- {d}")
                for k, v in rows.items():
                    print(f"  {k}  {v}")
        elif c == "elapsed":
            print(elapsed_phrase(a[1], int(a[2]), seen=seen))
        elif c == "date":
            print(date_phrase(a[1], a[2], seen=seen))
        elif c == "season":
            print(season_phrase(a[1], a[2], seen=seen))
        elif c == "tide":
            t = parse_t(a[1])
            print(json.dumps(tide(t), indent=1))
            print(tide_phrase(t, a[2] if len(a) > 2 else "sailor", seen=seen))
            for k, tt in tide_times(t, 4):
                print(" ", k, date_parts(tt)["hour"], ":", f"{date_parts(tt)['minute']:02d}", "day", date_parts(tt)["doy"] + 1)
        elif c == "moon":
            print(json.dumps(moon(a[1])))
        elif c == "sun":
            print(json.dumps(sun(a[1])))
        elif c == "parts":
            print(json.dumps(date_parts(a[1]), indent=1))
        elif c == "translate":
            print(translate_military(a[3], a[1], a[2], seen=seen))
        elif c == "calendar":
            print(calendar_text())
        elif c == "festivals":
            print(next_festival(a[1]))
        elif c == "stamp":
            print(full_stamp(a[1], a[2], seen=seen))
        elif c == "terms":
            for k, v in registry().items():
                print(f"{k:22s} {v['level']:9s} {v['gloss']}")
        else:
            print(_help())
            return 2
    except (IndexError, ValueError) as e:
        print(f"error: {e}\n{_help()}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
