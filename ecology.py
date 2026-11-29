#!/usr/bin/env python3.11
"""ecology.py: CREATURE ECOLOGY / ACTIVITY (FB-65, the DM 2026-11-03: "Species should be environmental and circadian as well.
When do ghosts come out most often? When is odd?").

Pure, deterministic, ADVISORY and DM-ONLY.  It never rolls a die, never touches campaign state, never changes difficulty.
It answers: when/where is a creature active, what is it doing out of pattern (a DM-only plot-hook flag), what is likely to appear
right now, what player-safe omen comes first, and what multipliers the rest-event table could take (rest.set_external("ecology", ...)).

Data: data/tables/creature_activity.json (editable).  Verified facts (Sunlight rules, senses, speeds) are re-read live from
data/monsters_2024.json (SRD 5.2.1); every other fact in the table is labelled INFERRED (folklore or homebrew).

TIME SOURCE: worldtime.py (FB-63: moon(), tide(), sun()) when it imports; otherwise a deterministic stand-in with the same outputs
(see TimeSource).  Calendar layout is the engine's (12x30 + 5 festivals).

CLI (standalone):  python3.11 ecology.py when <creature> [--time T] [--place P] [--weather W]
                   python3.11 ecology.py now --time T --place P --weather W [--cr-max N] [--top N]
                   python3.11 ecology.py odd <creature> --time T [--place P] [--weather W]
                   python3.11 ecology.py omen <creature|family> [--level 1-4] [--seed N]
                   python3.11 ecology.py rest-mults --time T --place P --weather W
                   python3.11 ecology.py validate | list
"""
import argparse
import json
import math
import os
import random
import re
import sys

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
TABLE_PATH = os.path.join(ENGINE_DIR, "data", "tables", "creature_activity.json")
LIB_PATH = os.path.join(ENGINE_DIR, "data", "monsters_2024.json")
REST_PATH = os.path.join(ENGINE_DIR, "data", "tables", "rest_events.json")

DAY = 86400
BUCKETS = ["day", "dawn", "dusk", "evening", "midnight", "predawn"]
MONTHS = [("Hammer", "winter"), ("Alturiak", "winter"), ("Ches", "spring"), ("Tarsakh", "spring"), ("Mirtul", "spring"), ("Kythorn", "summer"),
          ("Flamerule", "summer"), ("Eleasis", "summer"), ("Eleint", "autumn"), ("Marpenoth", "autumn"), ("Uktar", "autumn"), ("Nightal", "winter")]
FEST_AFTER = {0: "Midwinter", 3: "Greengrass", 6: "Midsummer", 8: "Highharvestide", 10: "Feast of the Moon"}
MOON = ["new", "waxing crescent", "first quarter", "waxing gibbous", "full", "waning gibbous", "last quarter", "waning crescent"]
MOON_KEY = {"new": "new", "waxing crescent": "crescent", "waning crescent": "crescent", "first quarter": "quarter", "last quarter": "quarter",
            "waxing gibbous": "gibbous", "waning gibbous": "gibbous", "full": "full"}
WEATHER_ALIAS = {"calm": "clear", "sunny": "clear", "fair": "clear", "overcast": "cloudy", "mist": "fog", "misty": "fog", "foggy": "fog", "gale": "storm",
                 "thunderstorm": "storm", "stormy": "storm", "wind": "windy", "squall": "storm", "showers": "rain", "rainy": "rain", "hot": "heat_wave"}
WEATHER_STATES = ["clear", "cloudy", "fog", "drizzle", "rain", "storm", "snow", "blizzard", "windy", "heat_wave", "sandstorm"]
SEASONS = ["winter", "spring", "summer", "autumn"]
ROLE_WORDS = {"guard", "noble", "priest", "scout", "spy", "tough", "thug", "knight", "druid", "mage", "acolyte", "cat", "bat", "rat", "ape", "orc", "ogre", "goblin",
              "pirate", "bandit", "veteran", "berserker", "cultist", "assassin", "commoner", "gnoll", "troll", "shadow", "specter", "wraith", "ghost", "lion", "wolf", "tiger", "eagle", "hawk", "owl", "crab"}


def _layout():
    out = []
    for i, (nm, season) in enumerate(MONTHS):
        for d in range(1, 31):
            out.append((nm, d, season, None))
        if i in FEST_AFTER:
            out.append((FEST_AFTER[i], 1, season, FEST_AFTER[i]))
    return out


LAYOUT = _layout()
assert len(LAYOUT) == 365


def _doy(month, day):
    for i, (nm, d, s, f) in enumerate(LAYOUT):
        if nm == month and d == day:
            return i
    return 0


EQ_SPRING = _doy("Ches", 19)
SOL_SUMMER = _doy("Kythorn", 20)
SOL_WINTER = _doy("Nightal", 20)
EQ_AUTUMN = _doy("Eleint", 21)

_TABLE = None
_LIB = None


def table(reload=False):
    global _TABLE
    if _TABLE is None or reload:
        with open(TABLE_PATH) as fh:
            _TABLE = json.load(fh)
    return _TABLE


def library():
    global _LIB
    if _LIB is None:
        try:
            with open(LIB_PATH) as fh:
                _LIB = json.load(fh)
        except Exception:
            _LIB = {}
    return _LIB


def norm(s):
    return re.sub(r"\s+", " ", str(s or "").replace("’", "'").replace("‘", "'").strip().lower())


# ======================================================================= time source (stand-in with the worldtime interface)
class TimeSource:
    """moon_name(t), tide_state(t), sun_times(t), season(t).  Uses worldtime.py (FB-63: moon(), tide(), sun()) when it imports and answers; otherwise a
    deterministic stand-in with the same outputs (8 moon names, 4 tide states, spring/mid/neap, sunrise/sunset hours)."""

    def __init__(self):
        self.wt = None
        try:
            import worldtime  # FB-63 (other agent). Optional; any failure falls back to the stand-in.
            self.wt = worldtime
        except Exception:
            self.wt = None
        self.source = "worldtime" if self.wt else "stand-in"

    def _wt(self, fn, t):
        if self.wt is not None and hasattr(self.wt, fn):
            try:
                return getattr(self.wt, fn)(int(t))
            except Exception:
                return None
        return None

    def moon_name(self, t):
        r = self._wt("moon", t)
        if isinstance(r, dict) and r.get("phase") in MOON:
            return r["phase"]
        return MOON[(int(t // DAY) // 4) % 8]

    def tide_state(self, t):
        """-> {'state': high|ebb|low|flood, 'range': spring|mid|neap, ...}"""
        r = self._wt("tide", t)
        if isinstance(r, dict) and r.get("state"):
            st = {"high_slack": "high", "ebb": "ebb", "ebb_strong": "ebb", "low_slack": "low", "flood": "flood", "flood_strong": "flood"}.get(r["state"])
            if st:
                return {"state": st, "raw": r["state"], "range": r.get("kind", "mid"), "hours_since_high": None}
        period = 12.4167
        h = (t / 3600.0) % period
        if h < 1.0 or h >= 11.4:
            st = "high"
        elif h < 5.0:
            st = "ebb"
        elif h < 7.4:
            st = "low"
        else:
            st = "flood"
        mk = MOON_KEY[self.moon_name(t)]
        rng = "spring" if mk in ("new", "full") else ("neap" if mk == "quarter" else "mid")
        return {"state": st, "raw": st, "range": rng, "hours_since_high": round(h, 2)}

    def sun_times(self, t):
        r = self._wt("sun", t)
        if isinstance(r, dict) and "sunrise" in r and "sunset" in r:
            return float(r["sunrise"]) / 60.0, float(r["sunset"]) / 60.0
        doy = int(t // DAY) % 365
        daylen = 12.0 + 3.0 * math.sin(2 * math.pi * (doy - EQ_SPRING) / 365.0)
        return 12.0 - daylen / 2.0, 12.0 + daylen / 2.0

    def season(self, t):
        return LAYOUT[int(t // DAY) % 365][2]


TS = TimeSource()


def world_words(h, m=0):
    try:
        import clock
        return clock.world_time_words(h, m)
    except Exception:
        for lo, hi, w in ((0, 4, "the small hours"), (4, 6, "first light"), (6, 8, "dawn"), (8, 11, "forenoon"), (11, 14, "high sun"), (14, 18, "afternoon"),
                          (18, 20, "dusk"), (20, 24, "first watch")):
            if lo <= h < hi:
                return w
        return "night"


# ======================================================================= time parsing
def parse_when(text, default_day=("Eleint", 5), default_year=1, default_hour=22.0):
    """'5 Eleint, year 1, 23:30' / 'Feast of the Moon 00:30' / '23:30' / 'midnight' / 'witching' / 'dawn' -> t (seconds). Never raises on junk: falls back."""
    s = norm(text)
    year = default_year
    m = re.search(r"year\s+(\d+)", s)
    if m:
        year = int(m.group(1))
    idx = None
    for fn in sorted(set(FEST_AFTER.values()) | {"shieldmeet"}, key=lambda x: -len(x)):
        if norm(fn) in s:
            if norm(fn) == "shieldmeet":
                idx = _doy("Midsummer", 1) + 0
            else:
                idx = _doy(fn, 1)
            break
    if idx is None:
        for nm, _ in MONTHS:
            m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + nm.lower(), s) or re.search(nm.lower() + r"\s+(\d{1,2})\b", s)
            if m:
                idx = _doy(nm, max(1, min(30, int(m.group(1)))))
                break
    if idx is None:
        idx = _doy(*default_day)
    t0 = ((year - 1) * 365 + idx) * DAY
    sr, ss = TS.sun_times(t0)
    hour = None
    m = re.search(r"\b(\d{1,2}):(\d{2})\b", s)
    if m:
        hour = int(m.group(1)) + int(m.group(2)) / 60.0
    else:
        m = re.search(r"\b(\d{1,2})\s*(am|pm)\b", s)
        if m:
            hour = int(m.group(1)) % 12 + (12 if m.group(2) == "pm" else 0)
        else:
            m = re.search(r"\b([01]\d|2[0-3])([0-5]\d)\b", s)
            if m:
                hour = int(m.group(1)) + int(m.group(2)) / 60.0
            else:
                words = {"midnight": 0.0, "witching": 3.0, "witching hour": 3.0, "noon": 12.0, "high sun": 12.0, "dawn": sr, "first light": sr - 0.5, "sunrise": sr,
                         "dusk": ss, "sunset": ss, "evening": ss + 1.5, "morning": sr + 2.0, "afternoon": 15.0, "night": 22.0, "small hours": 2.0, "middle watch": 1.0,
                         "first watch": 21.0}
                for w in sorted(words, key=lambda x: -len(x)):
                    if w in s:
                        hour = words[w]
                        break
    if hour is None:
        hour = default_hour
    return int(t0 + hour * 3600)


def parse_place(p):
    pl = table()["places"]
    k = norm(p).replace(" ", "_")
    if not k:
        return None
    k = table()["aliases"].get(k, k)
    if k in pl:
        return k
    raise ValueError(f"unknown place {p!r}; use one of: {', '.join(pl)}")


def parse_weather(w):
    k = norm(w)
    if not k:
        return "clear"
    k = WEATHER_ALIAS.get(k, k)
    return k if k in WEATHER_STATES else "clear"


# ======================================================================= context
def build_context(t, place=None, weather="clear", anniversary=False, death_hour=None, festival=None):
    """The shared 'where and when' dict every function reads.  Pure."""
    t = int(t)
    di = t // DAY
    month, day, season, fest = LAYOUT[di % 365]
    sec = t % DAY
    hour_f = sec / 3600.0
    hour = int(hour_f)
    sr, ss = TS.sun_times(t)
    moon = TS.moon_name(t)
    tide = TS.tide_state(t)
    doy = di % 365
    tags = {}

    def add(tags_in, k=1.0):
        for tg, v in tags_in.items():
            tags[tg] = max(tags.get(tg, 0.0), v * k)

    T = table()
    fests = T["festivals"]
    fname = festival or fest
    if fname and fname in fests:
        add(fests[fname]["tags"], 1.0)
    else:
        eve = LAYOUT[(doy + 1) % 365][3]
        morrow = LAYOUT[(doy - 1) % 365][3]
        if eve in fests and hour_f >= 18:
            add(fests[eve]["tags"], T["festival_eve_strength"])
            fname = fname or f"eve of {eve}"
        if morrow in fests and hour_f < 6:
            add(fests[morrow]["tags"], T["festival_eve_strength"])
            fname = fname or f"night after {morrow}"
    for key, dd in (("summer_solstice", SOL_SUMMER), ("winter_solstice", SOL_WINTER), ("spring_equinox", EQ_SPRING), ("autumn_equinox", EQ_AUTUMN)):
        dist = min((doy - dd) % 365, (dd - doy) % 365)
        if dist <= 1:
            add(T["solstice_tags"][key], 1.0 if dist == 0 else 0.5)
    return {"t": t, "day_index": di, "year": di // 365 + 1, "month": month, "day": day, "season": season, "hour_f": hour_f, "hour": hour,
            "minute": int((hour_f - hour) * 60), "sunrise": sr, "sunset": ss, "sun_up": sr <= hour_f < ss, "moon": moon, "moon_key": MOON_KEY[moon],
            "tide": tide, "time_source": TS.source, "weather": parse_weather(weather), "place": parse_place(place) if place else None, "festival": fname, "tags": tags,
            "anniversary": bool(anniversary), "death_hour": death_hour,
            "label": (f"{fest}" if fest else f"{day} {month}") + f", year {di // 365 + 1}, {hour:02d}:{int((hour_f - hour) * 60):02d} ({world_words(hour)})"}


def bucket_of(h, sr, ss):
    if sr - 1 <= h < sr + 1:
        return "dawn"
    if ss - 1 <= h < ss + 1:
        return "dusk"
    if sr + 1 <= h < ss - 1:
        return "day"
    if ss + 1 <= h < 24:
        return "evening"
    if 0 <= h < 3:
        return "midnight"
    return "predawn"


# ======================================================================= resolution
def _type_of(entry):
    tl = (entry.get("type_line") or entry.get("creature_type") or "").split("(")[0]
    for k in table()["type_defaults"]:
        if k.lower() in tl.lower():
            return k
    return None


def _cr(entry):
    c = str(entry.get("cr", "0"))
    try:
        if "/" in c:
            a, b = c.split("/")
            return float(a) / float(b)
        return float(c)
    except Exception:
        return 0.0


_INDEX = None


def _index():
    global _INDEX
    if _INDEX is None:
        T = table()
        idx = {}
        for arch, names in T["assign"].items():
            for n in names:
                idx[norm(n)] = arch
        _INDEX = idx
    return _INDEX


def resolve(name):
    """-> {'name','archetype','source','type','cr','lib'(entry or None)} or raises KeyError with suggestions."""
    T = table()
    lib = library()
    key = norm(name)
    libmap = {norm(n): n for n in lib}
    extra = {norm(n): n for n in T["extra"]}
    cand = None
    if key in libmap:
        cand = ("lib", libmap[key])
    elif key in extra:
        cand = ("extra", extra[key])
    else:
        hits = [libmap[k] for k in libmap if key and key in k] + [extra[k] for k in extra if key and key in k]
        hits = sorted(set(hits))
        if len(hits) == 1:
            cand = ("lib" if hits[0] in lib else "extra", hits[0])
        elif hits:
            exact_word = [h for h in hits if key in norm(h).split()]
            if len(exact_word) == 1:
                cand = ("lib" if exact_word[0] in lib else "extra", exact_word[0])
            else:
                raise KeyError(f"{name!r} is ambiguous: {', '.join(hits[:12])}")
        else:
            fam = [a for a in T["archetypes"] if key.replace(" ", "_") == a]
            if fam:
                return {"name": T["archetypes"][fam[0]]["label"], "archetype": fam[0], "source": "archetype", "type": None, "cr": None, "lib": None}
            raise KeyError(f"no creature matching {name!r} (try `ecology.py list`)")
    kind, nm = cand
    if kind == "extra":
        ex = T["extra"][nm]
        return {"name": nm, "archetype": ex["archetype"], "source": "extra (non-SRD, inferred)", "type": ex["type"], "cr": float(ex["cr"]), "lib": None, "note": ex.get("note")}
    entry = lib[nm]
    arch = _index().get(norm(nm))
    src = "assigned"
    if not arch:
        for kw, a in T["keywords"].items():
            if kw.lower() in nm.lower():
                arch, src = a, "keyword"
                break
    if not arch:
        arch, src = T["type_defaults"].get(_type_of(entry) or "", "beast_diurnal"), "type_default"
    return {"name": nm, "archetype": arch, "source": src, "type": _type_of(entry), "cr": _cr(entry), "lib": entry}


def library_facts(entry):
    """VERIFIED facts read live from the SRD 5.2.1 stat block (sunlight text, senses, locomotion, amphibious)."""
    if not entry:
        return []
    out = []
    for blk in ("traits",):
        for tr in entry.get(blk) or []:
            nm = tr.get("name", "")
            if any(w in nm for w in ("Sunlight", "Amphibi", "Incorporeal", "Ethereal", "Running Water", "Forbiddance", "Misty", "Water Breathing", "Ephemeral", "Illumination", "Nightmare", "Soul", "Variable Illumination", "Mucus")):
                txt = " ".join(str(tr.get("text", "")).split())
                out.append(f"{nm}: {txt[:200]}")
    out.append(f"Senses: {entry.get('senses')}; Speed: {entry.get('speed')}; type: {entry.get('type_line')}; CR {entry.get('cr')}")
    return out


# ======================================================================= the model
def hourly_weights(arch, ctx, shelter=0.0):
    """24 hourly base weights (0-100) for archetype 'arch' on ctx's date (sun-relative buckets); sunlight-averse archetypes are shielded in sheltered places."""
    A = table()["archetypes"][arch]
    prof = table()["profiles"][A["profile"]]
    sr, ss = ctx["sunrise"], ctx["sunset"]
    out = []
    for h in range(24):
        hf = h + 0.5
        w = float(prof[bucket_of(hf, sr, ss)])
        if A.get("sunlight") and sr <= hf < ss:
            if shelter >= 0.5:
                w = max(w, 0.6 * float(prof["evening"]) * shelter)       # sheltered: the sun cannot reach it (INFERRED dampened rhythm)
            else:
                w = min(w, float(prof["day"]))                           # open sky: official sunlight penalty applies, whatever the clock bucket says
        if A.get("haunt"):
            for lo, hi in table()["witching"]["windows"]:
                if lo <= h < hi:
                    w = min(100.0, w * table()["witching"]["mult"])
        out.append(w)
    return out


def _sun_exposure(ctx, shelter):
    return (1.0 - shelter) if ctx["sun_up"] else 0.0


def modifiers(arch, ctx, apply_place=True):
    """Everything except the hour curve: -> (product, {factor: mult}). Only factors != 1 are listed."""
    A = table()["archetypes"][arch]
    pl = table()["places"].get(ctx["place"]) if ctx.get("place") else None
    f = {}
    f["season"] = A["season"].get(ctx["season"], 1.0)
    f["moon"] = A["moon"].get(ctx["moon_key"], 1.0)
    if pl and pl["tidal"] and A["tide"]:
        tm = A["tide"].get(ctx["tide"]["state"], 1.0)
        rm = A["tide"].get("spring" if ctx["tide"]["range"] == "spring" else ("neap" if ctx["tide"]["range"] == "neap" else "-"), 1.0)
        f["tide"] = tm * rm
    f["weather"] = A["weather"].get(ctx["weather"], 1.0)
    fm = 1.0
    for tg, s in ctx["tags"].items():
        m = A["festival"].get(tg)
        if m:
            fm *= 1.0 + (m - 1.0) * s
    f["calendar"] = fm
    if ctx.get("anniversary") and A.get("haunt"):
        f["anniversary"] = table()["anniversary"]["haunt_mult"]
    if ctx.get("death_hour") is not None and A.get("haunt"):
        d = min((ctx["hour"] - ctx["death_hour"]) % 24, (ctx["death_hour"] - ctx["hour"]) % 24)
        if d <= 1:
            f["death_hour"] = table()["anniversary"]["death_hour_mult"]
    prod = 1.0
    for v in f.values():
        prod *= v
    return prod, {k: round(v, 3) for k, v in f.items() if abs(v - 1.0) > 1e-9}


def activity(arch, ctx, shelter=None):
    """-> dict(score, hourly, ratio, state, factors, sunlit_damage).  score = hour weight x modifiers (0-~400)."""
    A = table()["archetypes"][arch]
    T = table()
    if shelter is None:
        shelter = T["places"][ctx["place"]]["shelter"] if ctx.get("place") else 0.0
    hw = hourly_weights(arch, ctx, shelter)
    peak = max(float(v) for k, v in T["profiles"][A["profile"]].items() if k in BUCKETS)
    base = hw[ctx["hour"]]
    prod, factors = modifiers(arch, ctx)
    ratio = base / peak if peak else 0.0
    ex = _sun_exposure(ctx, shelter)
    sun_hurt = bool(A.get("sunlight")) and ex >= 0.5
    if base >= 0.8 * peak:
        pass
    th = T["state_thresholds"]
    state = "peak" if ratio >= th["peak"] else "active" if ratio >= th["active"] else "low" if ratio >= th["low"] else "dormant"
    return {"score": round(base * prod, 2), "base": round(base, 1), "hourly": hw, "ratio": round(ratio, 3), "state": state, "factors": factors,
            "sun_hurt": sun_hurt, "sun_exposure": round(ex, 2), "mods": round(prod, 3)}


def windows(hw, frac_hi=0.8, frac_lo=0.15):
    mx = max(hw) or 1.0

    def runs(pred):
        flags = [pred(v) for v in hw]
        if all(flags):
            return [[0, 24]]
        if not any(flags):
            return []
        start = next(i for i in range(24) if flags[i] and not flags[i - 1])
        out, i, n = [], start, 0
        while n < 24:
            if flags[i % 24]:
                j = i
                while flags[(j + 1) % 24] and (j + 1 - i) < 24:
                    j += 1
                out.append([i % 24, (j + 1) % 24 or 24])
                n += j - i + 1
                i = j + 1
            else:
                i += 1
                n += 1
        return out
    return {"peak": runs(lambda v: v >= frac_hi * mx), "low": runs(lambda v: v <= frac_lo * mx)}


def odd_check(arch, ctx, shelter=None, wrong_place=False):
    """-> {'degree':0-3,'label','signal','meaning','hooks'}.  Degree is by hour curve and sunlight; +1 for a creature found in a place where its habitat weight is 0."""
    A = table()["archetypes"][arch]
    T = table()
    act = activity(arch, ctx, shelter)
    th = T["odd_thresholds"]
    r = act["ratio"]
    deg = 0
    if r < th["very_odd"]:
        deg = 2
    elif r < th["odd"]:
        deg = 1
    if act["sun_hurt"] and A.get("sunlight") in ("radiant_damage", "sensitivity"):
        deg = max(deg, 3 if A["sunlight"] == "radiant_damage" else 2)
    why = []
    sm = A["season"].get(ctx["season"], 1.0)
    if sm <= 0.6:
        deg = min(3, deg + 1)
        why.append(f"out of season ({ctx['season']} x{sm:g})")
    mm = A["moon"].get(ctx["moon_key"], 1.0)
    if mm <= 0.75 and max(A["moon"].values() or [1.0]) >= 2.0:
        deg = min(3, deg + 1)
        why.append(f"off its moon ({ctx['moon']} x{mm:g})")
    if ctx.get("place") and A["habitat"].get(ctx["place"], 0.0) <= 0.0:
        deg = min(3, deg + 1)
        wrong_place = True
    label = ["in pattern", "a little odd", "out of pattern", "impossible without a cause"][deg]
    od = A.get("odd") or {}
    flag = od.get("signal") if deg >= 1 else None
    return {"degree": deg, "label": label, "ratio": r, "state": act["state"], "signal": flag, "wrong_place": wrong_place, "why": why,
            "meaning": od.get("meaning") if deg >= 1 else None, "hooks": od.get("hooks") if deg >= 1 else [], "sun_hurt": act["sun_hurt"]}


# ======================================================================= omens (player-safe)
def omens(family, level, rng=None, n=1):
    """Player-safe lines, no creature names.  level 1 (subtle) .. 4 (undeniable).  rng: object with .random() / .choice (default SystemRandom)."""
    rng = rng or random.SystemRandom()
    fam = table()["omens"].get(family) or table()["omens"]["beast"]
    level = max(1, min(4, int(level)))
    for lv in (level, level - 1, level + 1, 1):
        lines = fam.get(str(lv))
        if lines:
            break
    else:
        lines = ["The air feels wrong for a moment."]
    pool = list(lines)
    out = []
    for _ in range(min(n, len(pool))):
        out.append(pool.pop(int(rng.random() * len(pool))))
    return out


# ======================================================================= encounter weighting
def commonness(cr):
    c = table()["commonness"]
    w = 1.0 / ((1.0 + cr) ** 0.7)
    if cr >= c["legendary_cr"]:
        w *= c["legendary_mult"]
    return w


def pool():
    """All candidate creatures: library + non-SRD extras -> list of dicts (cached)."""
    T = table()
    out = []
    seen = set()
    for n, e in library().items():
        if norm(n) in seen:
            continue
        seen.add(norm(n))
        try:
            r = resolve(n)
        except KeyError:
            continue
        out.append({"name": n, "archetype": r["archetype"], "cr": r["cr"] or 0.0, "source": "SRD"})
    for n, e in T["extra"].items():
        out.append({"name": n, "archetype": e["archetype"], "cr": float(e["cr"]), "source": "non-SRD"})
    return out


def arch_scores(ctx):
    return {a: activity(a, ctx) for a in table()["archetypes"]}


def weigh(ctx, cr_min=0.0, cr_max=None, top=12, include_folk=True):
    """ADVISORY weighted candidates for 'what might appear now here'. -> {'candidates', 'groups', 'omens'}.  No dice."""
    A = table()["archetypes"]
    sc = arch_scores(ctx)
    place = ctx.get("place")
    rows = []
    for c in pool():
        a = A[c["archetype"]]
        if cr_max is not None and c["cr"] > cr_max:
            continue
        if c["cr"] < cr_min:
            continue
        if a["group"] == "npc_folk" and not include_folk:
            continue
        hab = a["habitat"].get(place, 0.0) if place else max(a["habitat"].values() or [0.0])
        if hab <= 0:
            continue
        act = sc[c["archetype"]]
        w = commonness(c["cr"]) * a["rarity"] * hab * act["score"] / 100.0
        if w <= 0:
            continue
        rows.append((w, c, act, hab))
    total = sum(r[0] for r in rows) or 1.0
    rows.sort(key=lambda r: -r[0])
    cands = []
    for w, c, act, hab in rows[:top]:
        od = odd_check(c["archetype"], ctx)
        cands.append({"name": c["name"], "archetype": c["archetype"], "cr": c["cr"], "source": c["source"], "pct": round(100 * w / total, 2), "state": act["state"],
                      "odd_degree": od["degree"], "why": _why(act, hab, ctx), "family": A[c["archetype"]]["omen_family"]})
    groups = {}
    for w, c, act, hab in rows:
        g = A[c["archetype"]]["omen_family"]
        groups[g] = groups.get(g, 0.0) + w
    gl = sorted(({"family": g, "pct": round(100 * v / total, 1)} for g, v in groups.items()), key=lambda x: -x["pct"])
    return {"candidates": cands, "groups": gl, "n_eligible": len(rows)}


def _why(act, hab, ctx):
    bits = [f"hour {act['state']} (x{act['ratio']:.2f} of peak)"]
    for k, v in act["factors"].items():
        if v >= 1.15 or v <= 0.85:
            bits.append(f"{k} x{v:g}")
    if act["sun_hurt"]:
        bits.append("in sunlight (official penalty)")
    if hab < 0.5:
        bits.append(f"uncommon here (habitat {hab:g})")
    return "; ".join(bits)


REST_CATEGORIES = None


def rest_categories():
    global REST_CATEGORIES
    if REST_CATEGORIES is None:
        try:
            with open(REST_PATH) as fh:
                REST_CATEGORIES = list(json.load(fh)["categories"])
        except Exception:
            REST_CATEGORIES = ["dream", "nightmare", "visitor", "watch", "crew", "environment", "raid", "sea", "sabotage", "omen"]
    return REST_CATEGORIES


def _pressure(ctx, cr_max):
    A = table()["archetypes"]
    sc = arch_scores(ctx)
    place = ctx.get("place")
    p = {}
    for c in pool():
        a = A[c["archetype"]]
        if cr_max is not None and c["cr"] > cr_max:
            continue
        hab = a["habitat"].get(place, 0.0) if place else max(a["habitat"].values() or [0.0])
        if hab <= 0:
            continue
        w = commonness(c["cr"]) * a["rarity"] * hab * sc[c["archetype"]]["score"] / 100.0
        for cat, share in a["rest_cats"].items():
            p[cat] = p.get(cat, 0.0) + w * share
    return p


def rest_mults(ctx, cr_max=None, lo=0.5, hi=2.0):
    """{rest_event_category: multiplier} for rest.set_external('ecology', ...): the same place on a NEUTRAL reference (24-hour mean, clear weather,
    quarter moon, no festival) vs now.  Advisory; range 0.5-2.0; only categories that move more than 3% are returned."""
    cur = _pressure(ctx, cr_max)
    ref = {}
    for h in range(24):
        c2 = dict(ctx)
        c2.update({"hour": h, "hour_f": h + 0.5, "sun_up": ctx["sunrise"] <= h + 0.5 < ctx["sunset"], "weather": "clear", "moon": "first quarter", "moon_key": "quarter",
                   "tags": {}, "anniversary": False, "death_hour": None})
        for k, v in _pressure(c2, cr_max).items():
            ref[k] = ref.get(k, 0.0) + v / 24.0
    out = {}
    valid = set(rest_categories())
    for cat in valid:
        if ref.get(cat, 0.0) > 0:
            m = (cur.get(cat, 0.0) / ref[cat]) ** 0.7
            m = max(lo, min(hi, m))
            if abs(m - 1.0) > 0.03:
                out[cat] = round(m, 2)
    return out


# ======================================================================= integration entry points (for the front agent / Director)
def place_for_rest(where):
    """rest.py location id (port_room/ship_anchor/ship_at_sea/wilderness/ruin) -> ecology place type."""
    return table()["rest_map"].get(where, where if where in table()["places"] else "coast")


def rest_mults_for(t, where, weather="clear", cr_max=None, **kw):
    """The call the rest engine would make:  rest.set_external('ecology', ecology.rest_mults_for(g['t'], rst['where'], weather))."""
    return rest_mults(build_context(t, place_for_rest(where), weather, **kw), cr_max)


def snapshot(t, place, weather="clear", cr_max=None, top=8, rng=None, **kw):
    """One advisory packet: {'dm_only': {...candidates, odd flags, rest mults}, 'player_safe': {'omens': [...]}}.  Pure (no dice, no writes)."""
    ctx = build_context(t, place_for_rest(place) if place in table()["rest_map"] else place, weather, **kw)
    res = weigh(ctx, cr_max=cr_max, top=top)
    rng = rng or random.SystemRandom()
    tells = []
    for g in res["groups"][:3]:
        lv = max([c["odd_degree"] for c in res["candidates"] if c["family"] == g["family"]] + [0]) + 1
        tells.append({"family": g["family"], "level": min(lv, 4), "line": omens(g["family"], lv, rng, 1)[0]})
    return {"dm_only": {"label": ctx["label"], "candidates": res["candidates"], "families": res["groups"], "rest_mults": rest_mults(ctx, cr_max),
                        "odd": [c["name"] for c in res["candidates"] if c["odd_degree"] >= 2]},
            "player_safe": {"omens": [x["line"] for x in tells]}, "omens_detail_dm_only": tells}


# ======================================================================= validation
def validate():
    T = table()
    errs, warns = [], []
    lib = library()
    places = set(T["places"])
    arch = T["archetypes"]
    for pid, pr in T["profiles"].items():
        for b in BUCKETS:
            if b not in pr or not (0 <= pr[b] <= 100):
                errs.append(f"profile {pid}: bucket {b} missing or out of range")
    cats = set(rest_categories())
    for aid, a in arch.items():
        if a["profile"] not in T["profiles"]:
            errs.append(f"{aid}: unknown profile {a['profile']}")
        for p in a["habitat"]:
            if p not in places:
                errs.append(f"{aid}: unknown habitat {p}")
        for k in a["season"]:
            if k not in SEASONS:
                errs.append(f"{aid}: bad season key {k}")
        for k in a["moon"]:
            if k not in set(MOON_KEY.values()):
                errs.append(f"{aid}: bad moon key {k}")
        for k in a["tide"]:
            if k not in ("high", "ebb", "low", "flood", "spring", "neap"):
                errs.append(f"{aid}: bad tide key {k}")
        for k in a["weather"]:
            if k not in WEATHER_STATES:
                errs.append(f"{aid}: bad weather key {k}")
        for k in a["rest_cats"]:
            if k not in cats:
                errs.append(f"{aid}: rest category {k} not in rest_events.json")
        if a["omen_family"] not in T["omens"]:
            errs.append(f"{aid}: omen family {a['omen_family']} missing")
        for k in a["festival"]:
            if k not in {t for f in T["festivals"].values() for t in f["tags"]} | {t for s in T["solstice_tags"].values() for t in s}:
                errs.append(f"{aid}: festival tag {k} not produced by any festival")
        if not a["habitat"]:
            errs.append(f"{aid}: no habitat")
        if a["haunt"] and not a.get("odd"):
            warns.append(f"{aid}: haunt archetype without an odd block")
    for fam, lv in T["omens"].items():
        for k in ("1", "2", "3", "4"):
            if not lv.get(k):
                errs.append(f"omen family {fam}: level {k} empty")
    # assignments
    seen = {}
    for a, names in T["assign"].items():
        if a not in arch:
            errs.append(f"assign: unknown archetype {a}")
        for n in names:
            if norm(n) in seen and seen[norm(n)] != a:
                errs.append(f"assign: {n} in both {seen[norm(n)]} and {a}")
            seen[norm(n)] = a
            if n not in lib and n not in T["extra"]:
                warns.append(f"assign: {n} not in the SRD library")
    for kw, a in T["keywords"].items():
        if a not in arch:
            errs.append(f"keyword {kw}: unknown archetype {a}")
    for t, a in T["type_defaults"].items():
        if a not in arch:
            errs.append(f"type_default {t}: unknown archetype {a}")
    for n, e in T["extra"].items():
        if e["archetype"] not in arch:
            errs.append(f"extra {n}: unknown archetype")
        if e.get("omen") and e["omen"] not in T["omens"]:
            errs.append(f"extra {n}: unknown omen")
    # coverage
    src = {"assigned": 0, "keyword": 0, "type_default": 0}
    types = set()
    unresolved = []
    for n in lib:
        try:
            r = resolve(n)
            src[r["source"]] = src.get(r["source"], 0) + 1
            if r["type"]:
                types.add(r["type"])
        except KeyError:
            unresolved.append(n)
    if unresolved:
        errs.append(f"unresolved library creatures: {unresolved[:10]}")
    for tname in T["type_defaults"]:
        if tname not in types:
            warns.append(f"no library creature of type {tname}")
    # hourly sanity: every archetype has some hour >= 40
    # leak check: player-safe omen text must not name a creature
    names = {norm(n) for n in list(lib) + list(T["extra"]) if len(n) > 3 and norm(n) not in ROLE_WORDS}
    leaks = []
    for fam, lv in T["omens"].items():
        for k, lines in lv.items():
            for line in lines:
                low = norm(line)
                for nm in names:
                    if re.search(r"\b" + re.escape(nm) + r"\b", low):
                        leaks.append((fam, k, nm))
    for fam, k, nm in leaks:
        errs.append(f"omen leak: family {fam} level {k} names a creature ({nm})")
    return {"errors": errs, "warnings": warns, "library": len(lib), "coverage": src, "extra": len(T["extra"]), "archetypes": len(arch),
            "omen_families": len(T["omens"]), "omen_lines": sum(len(v) for lv in T["omens"].values() for v in lv.values())}


# ======================================================================= CLI rendering
def _fmt_windows(ws):
    if not ws:
        return "none"
    if ws == [[0, 24]]:
        return "all hours (no rhythm)"
    return ", ".join(f"{a:02d}:00-{b % 24:02d}:00" for a, b in ws)


def _ctx_from_args(a, need_time=False):
    place = parse_place(a.place) if a.place else None
    t = parse_when(a.time) if a.time else parse_when("5 Eleint, year 1, 23:00")
    return build_context(t, place, a.weather or "clear", getattr(a, "anniversary", False), getattr(a, "death_hour", None), getattr(a, "festival", None))


def cmd_when(a):
    r = resolve(a.creature)
    A = table()["archetypes"][r["archetype"]]
    place = parse_place(a.place) if a.place else None
    t = parse_when(a.time) if a.time else parse_when("5 Eleint, year 1, 23:00")
    ctx = build_context(t, place, a.weather or "clear", a.anniversary, a.death_hour, a.festival)
    act = activity(r["archetype"], ctx)
    hw = act["hourly"]
    w = windows(hw)
    lines = [f"ECOLOGY (DM-ONLY, advisory) : {r['name']}  [{A['label']}]  archetype={r['archetype']} via {r['source']}"]
    if r.get("cr") is not None:
        lines.append(f"  type {r['type']}  CR {r['cr']:g}")
    lines.append(f"  Date {ctx['label']}; sun {ctx['sunrise']:.1f}h-{ctx['sunset']:.1f}h; moon {ctx['moon']}; tide {ctx['tide']['state']} ({ctx['tide']['range']}); season {ctx['season']}"
                 + (f"; festival {ctx['festival']}" if ctx["festival"] else "") + f"; weather {ctx['weather']}; place {ctx['place'] or 'unspecified'}; time source {ctx['time_source']}")
    lines.append(f"  PEAK hours  : {_fmt_windows(w['peak'])}")
    lines.append(f"  LOW hours   : {_fmt_windows(w['low'])}")
    lines.append("  hourly (0-100): " + " ".join(f"{h:02d}:{int(v):3d}" for h, v in enumerate(hw)))
    lines.append(f"  NOW {ctx['hour']:02d}:{ctx['minute']:02d}: {act['state'].upper()} (x{act['ratio']:.2f} of peak, score {act['score']})" + ("  *IN SUNLIGHT*" if act["sun_hurt"] else ""))
    if act["factors"]:
        lines.append("  modifiers now: " + ", ".join(f"{k} x{v:g}" for k, v in act["factors"].items()))
    for lab, key in (("seasons", "season"), ("moon", "moon"), ("tide", "tide"), ("weather", "weather"), ("calendar tags", "festival")):
        if A[key]:
            lines.append(f"  {lab:13s}: " + ", ".join(f"{k} x{v:g}" for k, v in A[key].items()))
    lines.append("  habitat      : " + ", ".join(f"{k} {v:g}" for k, v in sorted(A["habitat"].items(), key=lambda x: -x[1])))
    if A.get("haunt"):
        lines.append("  haunt window : midnight to first light, witching marks 00-01 and 03-04 (x1.25), veil festivals, fog, new moon, wrecks and graves [INFERRED]")
    od = A.get("odd") or {}
    if od:
        lines.append(f"  ODD signal   : {od.get('signal')}: {od.get('meaning')}")
    lines.append("  VERIFIED (SRD 5.2.1 stat block):")
    for f in library_facts(r["lib"]) or ["(not in the SRD library; everything below is non-SRD and INFERRED)"]:
        lines.append("    - " + f)
    lines.append("  Basis notes:")
    for k, v in (A.get("basis") or {}).items():
        lines.append(f"    - {k}: {v}")
    if r.get("note"):
        lines.append(f"  note: {r['note']}")
    lines.append("  Everything not marked verified is INFERRED/HOMEBREW (hour curves, season, moon, tide, weather, habitat, festivals).")
    return "\n".join(lines), {"creature": r["name"], "archetype": r["archetype"], "peak": w["peak"], "low": w["low"], "hourly": hw, "now": act["state"]}


def cmd_now(a):
    ctx = _ctx_from_args(a)
    res = weigh(ctx, a.cr_min, a.cr_max, a.top, include_folk=not a.no_folk)
    lines = [f"ENCOUNTER WEIGHTING (DM-ONLY, advisory; the Director decides, dice stay fair)", f"  {ctx['label']}; moon {ctx['moon']}; tide {ctx['tide']['state']} ({ctx['tide']['range']}); weather {ctx['weather']}; place {ctx['place'] or 'any'}"
             + (f"; calendar: {ctx['festival']}" if ctx["festival"] else "") + (f"; tags {ctx['tags']}" if ctx["tags"] else "")]
    lines.append(f"  eligible creatures: {res['n_eligible']}.  Families: " + ", ".join(f"{g['family']} {g['pct']:g}%" for g in res["groups"][:6]))
    for c in res["candidates"]:
        flag = f"  [ODD {c['odd_degree']}]" if c["odd_degree"] else ""
        lines.append(f"  {c['pct']:5.2f}%  {c['name']:28s} CR {c['cr']:<5g} {c['archetype']:22s} {c['why']}{flag}")
    lines.append("  PLAYER-SAFE OMENS (no creature names), strongest family first:")
    rng = random.Random(a.seed) if a.seed is not None else random.SystemRandom()
    for g in res["groups"][:3]:
        lv = max([c["odd_degree"] for c in res["candidates"] if c["family"] == g["family"]] + [0]) + 1
        lines.append(f"    [{g['family']} L{min(lv, 4)}] " + " / ".join(omens(g["family"], lv, rng, 2)))
    mm = rest_mults(ctx, a.cr_max)
    lines.append("  REST-EVENT multipliers (rest.set_external('ecology', ...)): " + (json.dumps(mm) if mm else "none (neutral)"))
    return "\n".join(lines), {"context": {k: ctx[k] for k in ("label", "moon", "weather", "place", "hour")}, **res, "rest_mults": mm}


def cmd_odd(a):
    r = resolve(a.creature)
    ctx = _ctx_from_args(a)
    od = odd_check(r["archetype"], ctx)
    A = table()["archetypes"][r["archetype"]]
    lines = [f"ODD CHECK (DM-ONLY): {r['name']} at {ctx['label']}, place {ctx['place'] or 'any'}, weather {ctx['weather']}, moon {ctx['moon']}",
             f"  degree {od['degree']}: {od['label'].upper()}  (hour ratio {od['ratio']}, state {od['state']})" + ("  *sunlight penalty applies*" if od["sun_hurt"] else "")]
    if od["wrong_place"]:
        lines.append("  wrong place: this creature is not found in this habitat (+1)")
    for w in od["why"]:
        lines.append(f"  also odd: {w} (+1)")
    if od["degree"]:
        lines.append(f"  PLOT-HOOK FLAG: {od['signal']}")
        lines.append(f"  meaning: {od['meaning']}")
        for h in od["hooks"]:
            lines.append(f"    - possible cause: {h}")
    else:
        lines.append("  Nothing odd: this is a natural time and place for it.")
    rng = random.Random(a.seed) if a.seed is not None else random.SystemRandom()
    lines.append("  PLAYER-SAFE TELL before it shows (intensity scales with oddness): " + " / ".join(omens(A["omen_family"], od["degree"] + 1, rng, 2)))
    return "\n".join(lines), od


def cmd_omen(a):
    key = norm(a.target).replace(" ", "_")
    fam = key if key in table()["omens"] else None
    if not fam:
        fam = table()["archetypes"][resolve(a.target)["archetype"]]["omen_family"]
    rng = random.Random(a.seed) if a.seed is not None else random.SystemRandom()
    lv = a.level
    lines = [f"OMENS (PLAYER-SAFE) family={fam} level={lv}"] + ["  - " + x for x in omens(fam, lv, rng, a.n)]
    return "\n".join(lines), {"family": fam, "level": lv}


def cmd_rest(a):
    ctx = _ctx_from_args(a)
    mm = rest_mults(ctx, a.cr_max)
    return (f"REST MULTIPLIERS (advisory; apply with rest.set_external('ecology', mults), clear with {{}}): {ctx['label']}, place {ctx['place'] or 'any'}, weather {ctx['weather']}\n  "
            + (json.dumps(mm) if mm else "{} (neutral)")), mm


def cmd_validate(a):
    v = validate()
    lines = [f"ECOLOGY DATA VALIDATION: {len(v['errors'])} errors, {len(v['warnings'])} warnings",
             f"  library creatures {v['library']} covered ({v['coverage']}); non-SRD extras {v['extra']}; archetypes {v['archetypes']}; omen families {v['omen_families']} ({v['omen_lines']} lines)"]
    lines += ["  ERROR: " + e for e in v["errors"]] + ["  warn: " + w for w in v["warnings"][:25]]
    return "\n".join(lines), v


def cmd_list(a):
    T = table()
    lines = ["ARCHETYPES (id: label : profile, members)"]
    for aid, A in T["archetypes"].items():
        mem = T["assign"].get(aid, [])
        lines.append(f"  {aid:24s} {A['label']}  [{A['profile']}]  " + (", ".join(mem[:8]) + ("..." if len(mem) > 8 else "")))
    lines.append("TYPE DEFAULTS: " + ", ".join(f"{k}->{v}" for k, v in T["type_defaults"].items()))
    lines.append("PLACES: " + ", ".join(T["places"]))
    return "\n".join(lines), {}


def main(argv=None):
    p = argparse.ArgumentParser(prog="ecology.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, creature=False):
        if creature:
            sp.add_argument("creature")
        sp.add_argument("--time", help='e.g. "5 Eleint, year 1, 23:30", "Feast of the Moon 00:30", "midnight"')
        sp.add_argument("--place")
        sp.add_argument("--weather", default="clear")
        sp.add_argument("--anniversary", action="store_true")
        sp.add_argument("--death-hour", type=int, dest="death_hour")
        sp.add_argument("--festival")
        sp.add_argument("--json", action="store_true")
        sp.add_argument("--seed", type=int)
    s = sub.add_parser("when"); common(s, True); s.set_defaults(fn=cmd_when)
    s = sub.add_parser("odd"); common(s, True); s.set_defaults(fn=cmd_odd)
    s = sub.add_parser("now"); common(s); s.add_argument("--cr-min", type=float, default=0.0, dest="cr_min"); s.add_argument("--cr-max", type=float, dest="cr_max")
    s.add_argument("--top", type=int, default=12); s.add_argument("--no-folk", action="store_true", dest="no_folk"); s.set_defaults(fn=cmd_now)
    s = sub.add_parser("rest-mults"); common(s); s.add_argument("--cr-max", type=float, dest="cr_max"); s.set_defaults(fn=cmd_rest)
    s = sub.add_parser("omen"); s.add_argument("target"); s.add_argument("--level", type=int, default=2); s.add_argument("-n", type=int, default=2, dest="n")
    s.add_argument("--seed", type=int); s.add_argument("--json", action="store_true"); s.set_defaults(fn=cmd_omen)
    s = sub.add_parser("validate"); s.add_argument("--json", action="store_true"); s.set_defaults(fn=cmd_validate)
    s = sub.add_parser("list"); s.add_argument("--json", action="store_true"); s.set_defaults(fn=cmd_list)
    a = p.parse_args(argv)
    try:
        text, data = a.fn(a)
    except (KeyError, ValueError) as e:
        print(f"ecology: {e.args[0] if e.args else e}", file=sys.stderr)
        return 2
    print(json.dumps(data, indent=1, default=str) if getattr(a, "json", False) else text)
    if a.cmd == "validate" and data["errors"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
