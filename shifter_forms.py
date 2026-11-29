#!/usr/bin/env python3.11
"""shifter_forms.py (B3, FB-138 + the parked form pyramid): a full random LOOK for every the shifter shift, a backend form-history database,
and a hidden CONVERGENCE pyramid.

OPT-IN, OFF BY DEFAULT: campaign_cfg `shifter_forms: {"enabled": true}` (and the scope must already have the shiftclock files).
Appearance only: no game statistic of any kind ever changes.

* Each shift gets species, gender, age band (child to elder), build, colouring, marks, clothing, a one-line SHORT look for combat and a FULL look.
* Randomness: ONE logged engine roll (`shifter form seed`) seeds a local RNG; the seed is stored with the form so every look can be reproduced.
* The CONVERGENCE pyramid is DM-only data in `_dm_only/shifter_true_self.json` (hidden original species, kin set, recurring tells, tier thresholds
  and odds).  At the bottom (tier 0) the look is pure chaos; as his level and shift count rise the odds of the original species, a kin species and
  each recurring tell rise.  Never deterministic (every probability stays below 1.0).  This module never names the hidden facts in any
  player-visible field: the look text only contains ordinary physical description.
* History: `_dm_only/shifter_form_history.json`, append-only (id, time, trigger, species, gender, age band, description, inherited features,
  convergence tier, seed).  `report()` analyses it (DM-only; it names tell ids and echo kinds, never the hidden species).
"""
import json, os, random, sys

import common

DATA = os.path.join(common.ENGINE_DIR, "data", "tables", "shifter_forms.json")
CFG_KEY = "shifter_forms"
HISTORY_NAME = "shifter_form_history.json"
TRUE_SELF_NAME = "shifter_true_self.json"


def _dm_dir():
    import scope
    return os.path.join(scope.scope_dir(scope.active()), "_dm_only")


def load_cfg(campaign_cfg=None):
    """-> dict for shiftclock (cfg['forms']) or None when the campaign has not opted in / files are missing."""
    try:
        if campaign_cfg is None:
            import scope
            campaign_cfg = scope.campaign_cfg()
        raw = campaign_cfg.get(CFG_KEY)
        if not isinstance(raw, dict) or not raw.get("enabled"):
            return None
        d = _dm_dir()
        ts_path = os.path.join(d, TRUE_SELF_NAME)
        ts = json.load(open(ts_path, encoding="utf8")) if os.path.exists(ts_path) else None
        return {"data": json.load(open(DATA, encoding="utf8")), "true_self": ts, "history_path": os.path.join(d, HISTORY_NAME)}
    except Exception:
        return None


# ---------------------------------------------------------------- the pyramid
def points(ts, level, shifts):
    t = (ts or {}).get("tiers") or {}
    return max(0, level - 5) * t.get("level_weight", 10) + shifts * t.get("shift_weight", 0.5)


def tier_of(ts, level, shifts):
    """0 = pure chaos .. len(thresholds) = top of the pyramid."""
    if not ts:
        return 0
    p = points(ts, level, shifts)
    return sum(1 for th in ts["tiers"]["thresholds"] if p >= th)


def odds(ts, tier):
    t = ts["tiers"]
    return {k: min(0.95, t[k][min(tier, len(t[k]) - 1)]) for k in ("p_original", "p_kin", "p_tell_each")}


# ---------------------------------------------------------------- the look
def _wchoice(rng, items, weight=lambda x: 1):
    ws = [max(0.0, float(weight(i))) for i in items]
    tot = sum(ws)
    x = rng.random() * tot
    acc = 0.0
    for it, w in zip(items, ws):
        acc += w
        if x < acc:
            return it
    return items[-1]


def _join(xs):
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def _article(word):
    return "an" if word[:1].lower() in "aeiou" else "a"


def _pronoun(g):
    return ("he", "his", "He") if g == "m" else ("she", "her", "She")


def generate(roller, forms, chaos_species, level, shifts, forced_species=None, species_list=None):
    """Make one look.  `forms` = {"data","true_self"}; returns the form dict (see keys below).  Exactly ONE roller call (the seed)."""
    D, ts = forms["data"], forms.get("true_self")
    res = roller.roll("4d1000", who="shifter", context="shifter form seed")            # ONE logged roll; its four faces make a 12-digit seed
    seed = int("".join(f"{x['v'] - 1:03d}" for x in res["detail"][0]["faces"]))
    rng = random.Random(seed)
    tier = tier_of(ts, level, shifts)
    od = odds(ts, tier) if ts else {"p_original": 0, "p_kin": 0, "p_tell_each": 0}
    echo, species = None, chaos_species
    if forced_species:
        species = forced_species
    else:
        r = rng.random()
        if ts and r < od["p_original"]:
            echo, species = "original", ts["original_species"]
        elif ts and r < od["p_original"] + od["p_kin"] and ts.get("kin_species"):
            echo, species = "kin", rng.choice(ts["kin_species"])
    sd = D["species"].get(species) or {"feat": "unremarkable features", "skin": None, "cover": "hair", "size": "medium", "eyes": None}
    if echo == "original":
        g = "m" if rng.random() < ts["tiers"].get("p_male_if_original", 0.85) else "f"
    else:
        g = rng.choice(["m", "f"])
    bands = list(D["age_bands"])
    if echo == "original" and ts.get("original_age_band") in D["age_bands"] and rng.random() < 0.5:
        age = ts["original_age_band"]
    else:
        age = _wchoice(rng, bands, lambda b: D["age_bands"][b]["w"])
    ab = D["age_bands"][age]
    build = rng.choice(D["builds"][age])
    skin = rng.choice(sd["skin"] or D["humanoid_skin"])
    cover = sd.get("cover", "hair")
    hair = rng.choice(D["hair_colors"])
    eyes = sd.get("eyes") or rng.choice(D["eye_colors"])
    # marks
    n_marks = _wchoice(rng, [1, 2, 3], lambda n: {1: 45, 2: 40, 3: 15}[n])
    pool = [m for m in D["marks"] if age in m["ages"] and m.get("gender", g) == g]
    marks = []
    while pool and len(marks) < n_marks:
        m = rng.choice(pool); marks.append(m); pool = [x for x in pool if x is not m]
    # clothing
    cl_pool = [c for c in D["clothing"] if age in c["ages"] and c["gender"] in ("any", g)]
    cl = _wchoice(rng, cl_pool, lambda c: c["w"])
    # recurring tells (DM-only data; the text is ordinary physical description)
    tells = []
    if ts and od["p_tell_each"] > 0:
        tells = [t for t in ts.get("tells", []) if rng.random() < od["p_tell_each"]]
    he, his, He = _pronoun(g)
    noun = ab["noun"][g]
    shorts = [m["short"] for m in marks[:2]]
    adjs = " ".join(([ab["adj"]] if ab["adj"] and not shorts else []) + shorts)
    sp_l = species.lower() if species not in ("Yuan-ti Pureblood",) else "yuan-ti"
    short = f"{_article((adjs or sp_l).split()[0])} {adjs + ' ' if adjs else ''}{sp_l} {noun} in {cl['short']}".replace("  ", " ")
    size = {"small": "small-statured", "large": "hulking", "medium": ""}.get(sd.get("size", "medium"), "")
    if cover == "hair":
        colour = f"{skin} skin and {hair} hair"
    elif cover in ("feathers", "fur"):
        colour = f"{skin}"
    else:
        colour = f"{skin} colouring"
    parts = [f"{short[0].upper() + short[1:]}.", f"{He} is {(size + ', ') if size else ''}{build}, with {colour}.",
             f"{He} has {eyes} eyes and {sd['feat']}."]
    parts.append(f"{He} has " + _join([m["text"] for m in marks]) + "." if marks else "")
    if tells:
        parts.append(f"{He} also has " + _join([t["text"] for t in tells]) + ".")
    parts.append(f"{He} wears {cl['text']}.")
    full = " ".join(p for p in parts if p)
    return {"species": species, "gender": g, "age_band": age, "build": build, "short": short, "full": full, "clothing": cl["id"],
            "marks": [m["short"] for m in marks], "inherited": ([f"echo:{echo}"] if echo else []) + [t["id"] for t in tells],
            "echo": echo, "tells": [t["id"] for t in tells], "tier": tier, "seed": seed, "chaos_species": chaos_species}


# ---------------------------------------------------------------- history database
def _read_hist(path):
    try:
        with open(path, encoding="utf8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {"schema": "dnd-shifter-form-history/1", "dm_only": True, "append_only": True, "forms": []}


def append_history(path, form, t, trigger, in_combat=False):
    db = _read_hist(path)
    rec = {"id": f"F{len(db['forms']) + 1:04d}", "time": int(t), "trigger": trigger, "in_combat": bool(in_combat), "species": form["species"],
           "gender": form["gender"], "age_band": form["age_band"], "description": form["full"], "short": form["short"],
           "inherited_features": list(form["inherited"]), "convergence_tier": form["tier"], "seed": form["seed"]}
    db["forms"].append(rec)                                    # append-only: nothing is ever edited or removed
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(db, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return rec


def on_shift(game, st, cfg, roller, fact, t, trigger, in_combat=False, forced_species=None):
    """Hook for shiftclock.on_time / control.  Mutates the shift `fact` (adds `look`, final `form`) and the shift-clock state."""
    forms = cfg.get("forms")
    if not forms:
        return None
    chaos = fact.get("form") or fact.get("became")
    f = generate(roller, forms, chaos, cfg.get("level", 5), st.get("forms_count", 0), forced_species=forced_species)
    st["forms_count"] = st.get("forms_count", 0) + 1
    st["form"] = f["species"]
    st["look"] = {"short": f["short"], "full": f["full"], "t": int(t)}
    key = "became" if "became" in fact else "form"
    fact[key] = f["species"]
    fact["look"] = {"short": f["short"], "full": f["full"], "use": "short" if in_combat else "full",
                    "narrate": "describe this look to the table at once (FB-138): brief in combat, never name species rules, timers or fear"}
    rec = None
    if forms.get("history_path"):
        rec = append_history(forms["history_path"], f, t, trigger, in_combat)
        fact["form_id"] = rec["id"]
    return f


# ---------------------------------------------------------------- analysis
def report(path_or_db):
    """DM-only analysis of the form history.  Names tell ids and echo kinds, never the hidden species."""
    db = path_or_db if isinstance(path_or_db, dict) else _read_hist(path_or_db)
    forms = db.get("forms", [])
    n = len(forms)
    from collections import Counter
    out = {"count": n, "species": Counter(f["species"] for f in forms).most_common(), "gender": dict(Counter(f["gender"] for f in forms)),
           "age_band": dict(Counter(f["age_band"] for f in forms)), "triggers": dict(Counter(f["trigger"] for f in forms))}
    tiers = {}
    for f in forms:
        t = tiers.setdefault(f["convergence_tier"], {"n": 0, "original": 0, "kin": 0, "tells": 0, "male": 0})
        t["n"] += 1
        t["original"] += "echo:original" in f["inherited_features"]
        t["kin"] += "echo:kin" in f["inherited_features"]
        t["tells"] += sum(1 for x in f["inherited_features"] if x.startswith("t"))
        t["male"] += f["gender"] == "m"
    for t in tiers.values():
        t["rate_original"] = round(t["original"] / t["n"], 3); t["rate_kin"] = round(t["kin"] / t["n"], 3)
        t["tells_per_form"] = round(t["tells"] / t["n"], 3); t["male_share"] = round(t["male"] / t["n"], 3)
    out["by_tier"] = {k: tiers[k] for k in sorted(tiers)}
    out["tell_counts"] = dict(Counter(x for f in forms for x in f["inherited_features"] if x.startswith("t")))
    win = 20
    out["drift"] = [{"forms": f"{i + 1}-{min(n, i + win)}", "echo_share": round(sum(1 for f in forms[i:i + win] if any(x.startswith("echo:") for x in f["inherited_features"])) / len(forms[i:i + win]), 3)}
                    for i in range(0, n, win)]
    return out


def format_report(rep):
    lines = [f"the shifter form history: {rep['count']} forms (DM-ONLY)", f"genders {rep['gender']}  ages {rep['age_band']}  triggers {rep['triggers']}"]
    for k, t in rep["by_tier"].items():
        lines.append(f"tier {k}: n={t['n']} original {t['rate_original']:.0%} kin {t['rate_kin']:.0%} tells/form {t['tells_per_form']} male {t['male_share']:.0%}")
    lines.append(f"tell ids seen: {rep['tell_counts']}")
    lines.append("echo share by 20-form window: " + ", ".join(f"{d['forms']}:{d['echo_share']:.0%}" for d in rep["drift"]))
    return "\n".join(lines)


if __name__ == "__main__":
    p = sys.argv[1] if len(sys.argv) > 1 else os.path.join(_dm_dir(), HISTORY_NAME)
    print(format_report(report(p)))
