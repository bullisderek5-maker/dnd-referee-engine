#!/usr/bin/env python3.11
"""weather.py: regional/seasonal weather with a Markov chain, a stored 3-day forecast and rule hooks.

The climate table (data/weather_profiles.json: per profile and season, probability of each weather state) is the STATIONARY distribution
of the chain.  Persistence makes storms and fog linger:   P(next=j | prev=i) = s_i * [i=j] + (1 - s_i) * b_j   with
b_j  proportional to  table_j * (1 - s_j)   so the long-run frequency of j is exactly table_j (checked by a 10,000-day simulation test).
All draws go through the logged dice service.  The 3-day forecast is stored and CONSUMED when the day turns, so the world stays consistent.
Rule hooks (SRD 5.2.1 Environmental Effects): Heavy Precipitation -> Lightly Obscured + Disadvantage on Perception; Strong Wind -> Disadvantage on
ranged weapon attacks, flames out, fliers must land at end of turn or fall; Extreme Cold (<= 0 F) DC 10 CON save each hour; Extreme Heat (>= 100 F) DC 5+ CON
save each hour (Disadvantage in Medium/Heavy armor).
"""
import json, os
import common, dice

SEASONS = ["winter", "spring", "summer", "autumn"]
_C = {"mt": None, "d": None}


def data():
    p = common.static_path("weather_profiles.json")
    mt = os.path.getmtime(p)
    if _C["mt"] != mt:
        _C["d"], _C["mt"] = json.load(open(p, encoding="utf8")), mt
    return _C["d"]


def profiles():
    return sorted(data()["profiles"])


def chain_weights(profile, season):
    """Return {prev: {next: probability}} for this profile and season."""
    d = data()
    table = d["profiles"][profile]["seasons"][season]
    st = d["states"]
    tot = sum(table.values())
    table = {k: v / tot for k, v in table.items()}
    b = {j: table[j] * (1 - st[j]["persist"]) for j in table}
    z = sum(b.values())
    b = {j: v / z for j, v in b.items()}
    out = {}
    for i in table:
        s = st[i]["persist"]
        out[i] = {j: (1 - s) * b[j] + (s if i == j else 0.0) for j in table}
    return out


def stationary(profile, season):
    t = data()["profiles"][profile]["seasons"][season]
    z = sum(t.values())
    return {k: v / z for k, v in t.items()}


def _draw(roller, weights, who, ctx):
    return roller.draw({k: v for k, v in weights.items() if v > 0}, who=who, context=ctx)[0]


def _biased(weights, bias):
    """Phase 3 planar bleed: multiply a row of next-state weights by {state: mult} and renormalise.  No bias = the row unchanged."""
    if not bias:
        return weights
    w = {k: v * float(bias.get(k, 1.0)) for k, v in weights.items()}
    z = sum(w.values()) or 1.0
    return {k: v / z for k, v in w.items()}


def next_state(roller, profile, season, prev, bias=None):
    ch = chain_weights(profile, season)
    if prev not in ch:
        return _draw(roller, _biased(stationary(profile, season), bias), "weather", f"weather start ({profile}, {season})" + (" [planar bias]" if bias else ""))
    return _draw(roller, _biased(ch[prev], bias), "weather", f"weather {profile} {season} after {prev}" + (" [planar bias]" if bias else ""))


def temperature(roller, profile, season, state):
    d = data()
    mean, spread = d["profiles"][profile]["temp"][season]
    off = d["states"][state]["temp_offset"]
    # 2d6-7 approximates a bell curve in [-5, 5]; scaled by spread/5
    z = roller.roll("2d6", who="weather", context="temperature")["total"] - 7
    return int(round(mean + off + z * spread / 5))


def day_weather(roller, profile, season, state):
    d = data()
    s = d["states"][state]
    t = temperature(roller, profile, season, state)
    w = {"state": state, "temp_f": t, "precip": s["precip"], "wind": s["wind"], "visibility": s["visibility"]}
    w["hooks"] = hooks(w)
    return w


def hooks(w):
    """Mechanical consequences, each tied to an SRD environmental rule or flagged as an engine convention."""
    d = data()["hooks"]
    h = {"travel_pace_mult": d["travel_pace_mult"].get(w["state"], 1.0), "tracking_dc_mod": d["tracking_dc_mod"].get(w["state"], 0), "effects": []}
    if w["precip"] == "heavy":
        h["effects"].append("Heavy Precipitation (SRD): area is Lightly Obscured and creatures have Disadvantage on Wisdom (Perception) checks; heavy rain extinguishes open flames")
        h["perception_disadvantage"] = True
    if w["wind"] == "strong":
        h["effects"].append("Strong Wind (SRD): Disadvantage on ranged weapon attack rolls; open flames out; a flying creature must land at the end of its turn or fall")
        h["ranged_weapon_disadvantage"] = True
        h["fliers_must_land"] = True
        if w["state"] == "sandstorm":
            h["perception_disadvantage"] = True
            h["effects"].append("Desert strong wind / sandstorm (SRD): Disadvantage on Wisdom (Perception) checks")
    if w["temp_f"] <= 0:
        h["effects"].append("Extreme Cold (SRD): DC 10 Constitution save at the end of each hour or 1 Exhaustion level (immune: Cold resistance/immunity)")
        h["extreme_cold"] = {"dc": 10, "per": "hour"}
    if w["temp_f"] >= 100:
        h["effects"].append("Extreme Heat (SRD): without drinkable water, CON save each hour (DC 5, +1 per extra hour) or 1 Exhaustion level; Disadvantage in Medium/Heavy armor")
        h["extreme_heat"] = {"dc_start": 5, "per": "hour"}
    if w["visibility"] in ("reduced", "poor"):
        h["effects"].append(f"visibility {w['visibility']} (engine convention): sight-based Perception at {'-5' if w['visibility'] == 'poor' else '-2'}; ranged targeting beyond 60 ft is hard")
        h["visibility_penalty"] = 5 if w["visibility"] == "poor" else 2
    return h


def sentence_facts(w):
    return {"conditions": w["state"], "temperature_f": w["temp_f"], "wind": w["wind"], "visibility": w["visibility"], "precipitation": w["precip"], "effects": w["hooks"]["effects"]}


def roll_day(roller, profile, season, prev_state, forecast=None, bias=None):
    """Advance one day. Returns (today_weather, new_forecast).  The stored forecast is consumed first; a new far-day is appended."""
    forecast = list(forecast or [])
    if forecast:
        state = forecast.pop(0)["state"]
    else:
        state = next_state(roller, profile, season, prev_state, bias)
    today = day_weather(roller, profile, season, state)
    last = forecast[-1]["state"] if forecast else state
    while len(forecast) < 3:
        ns = next_state(roller, profile, season, last, bias)
        forecast.append(day_weather(roller, profile, season, ns))
        last = ns
    return today, forecast


INTRADAY = {"dusk": {"fog": 0.12}, "dawn": {"fog": 0.18}, "afternoon": {"storm_builds": 0.10}}


def intraday(roller, profile, season, today, part):
    """Cheap intraday shift at part-of-day boundaries (dusk fog near water, afternoon storms). Returns a fact dict or None."""
    opts = INTRADAY.get(part)
    if not opts or today["state"] in ("storm", "blizzard", "fog"):
        return None
    st = data()["profiles"][profile]["seasons"][season]
    for kind, p in opts.items():
        gate = "fog" if kind == "fog" else "storm"
        if gate not in st:
            continue
        p = p * min(2.0, st[gate] / 0.1)
        pick = roller.draw({"shift": p, "stay": 1 - p}, who="weather", context=f"intraday {kind} at {part}")[0]
        if pick == "shift":
            return {"type": "weather_shift", "part": part, "change": "fog rolls in" if kind == "fog" else "a storm builds"}
    return None


def hourly(roller, profile, season, today, chance):
    """v2.1 (item M): at each hour mark the weather may take one Markov step.  Returns (new_today_or_None, fact_or_None).  One logged draw per hour."""
    pick = roller.draw({"shift": chance, "stay": 1 - chance}, who="weather", context="hourly weather transition")[0]
    if pick != "shift":
        return None, None
    ns = next_state(roller, profile, season, today["state"])
    if ns == today["state"]:
        return None, None
    new = day_weather(roller, profile, season, ns)
    return new, {"type": "weather_shift", "change": f"the weather turns from {today['state']} to {ns}", "now": ns}
