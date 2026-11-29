#!/usr/bin/env python3.11
"""generation.py (FB-onion, 2026-11-28): GENERATIONAL LENS -- the in-world ERA a character came of age in.

WHY (the DM, 2026-11-28): the "Language Onion" (LANGUAGE_ONION_STANDARD.md, _system_design/LANGUAGE_ONION_PROPOSAL.md) says a
voice is a nested onion -- Layer 1 core tongue, Layer 2 regional accent, Layer 3 GENERATION, Layer 4 trade jargon.  This module
is Layer 3: the era whose events, slang and attitudes formed a character in their adolescence-to-young-adult window.  It is NOT
raw age.  Because lifespans differ, two people the same "age-equivalent" reference DIFFERENT eras: a sea elf of 500 came of age
~330 years ago; a human of 38 came of age ~21 years ago -- so they draw slang and references from different buckets of the same
world timeline.  That gap is the whole point ("my 93-year-old grandmother and a 38-year-old sound different by generation, not
just age").

HOW IT BUILDS ON THE AGE MODEL: this is `age_scale.py`'s natural child and its ONLY engine dependency.  age_scale already converts
a (race, age) to a worldly human-equivalent (HE) and gives each race a carriage.  Generation adds one more read off the same tool:
the race-years it takes to reach worldly-HE ~17 ("coming of age") -> the in-world year the character was ~17 -> the era that year
falls in on the shared world timeline (world_eras.json).

THE CORE FORMULA (pure maths, mirrors age_scale):
    formative_offset(race)              = age_scale.race_age_for(race, 17)        # race-years to reach worldly-HE ~17
    formative_year(race, age, now)      = now - (age - formative_offset(race))     # the in-world year they were ~17
    era                                 = bucket(formative_year) on world_eras.json

WORKED (verified against age_scale.py, world year anchored at 1):
    a companion  (sea elf 500) -> offset 170 -> formative year -329 (~330 yrs ago) -> founding_tide  (the oldest living era)
    the hero (sea elf 380) -> offset 170 -> formative year -209 (~210 yrs ago) -> the_drowning   (one era younger -- the canon 1st<->3rd-gen gap)
    human 38            -> offset  17 -> formative year  -20 (~21 yrs ago)  -> tide_now        (the current era)

STABILITY (how it stays "locked"): like the ancestry roll, the voice build FREEZES the formative era into the profile at first
speech; it never changes (it is set at birth).  What is recomputed live as the campaign's current_world_year advances is only the
relative BAND label ("current" vs "elder" vs "antique"...).  The frozen era keeps locked voices deterministic; the band keeps a
decades-long campaign aging its cast correctly.

PURE / READ-ONLY, EXACTLY LIKE age_scale.py and ancestry.py: imports ONLY age_scale (+ stdlib); `load_eras` reads a JSON timeline
lazily and NEVER raises (a missing/garbled file just yields no eras); no engine imports, no writes, no canon mutation.
Scope/world wiring (reading current_world_year off a campaign cfg, picking the scope's own timeline) lives in voice.py, not here.
"""
import os, re, sys, json
import age_scale

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

# "coming of age" anchor on the worldly human-equivalent axis (tunable; 17 lands a companion at the canon ~330 yrs -- see standard doc).
FORMATIVE_HE = 17.0

# The default world timeline (the live the demo setting campaign authors it; override with --eras / the `eras=` arg per world/scope).
DEFAULT_ERAS_PATH = os.path.join(ENGINE_DIR, "packs", "demo_harbor", "world_eras.json")

# Generic cohort BANDS by *calendar years since coming of age* (race-independent; recomputed live).  (label, lower_bound_inclusive).
# One shared timeline: the race only decides HOW FAR BACK a given individual's band sits.  (LANGUAGE_ONION_STANDARD / proposal 4.2)
COHORT_BANDS = [
    ("current",         0.0),    # today's slang, living events -- every race
    ("recent elder",   25.0),    # "in my day"; one war/boom back -- every race (human elders top out here)
    ("old guard",      60.0),    # pre-living-memory for humans -- dwarves, gnomes, half-elves, long-lived
    ("antique",       150.0),    # archaic idiom, dead institutions -- elves, sea elves, gnomes, tritons
    ("living history",300.0),    # speaks of founding-era events as first-hand -- the rare very-old elves / sea elves
]


# ---------------------------------------------------------------- the model (pure maths, off age_scale)
def formative_offset(race):
    """Race-years to reach worldly-HE ~17 ('coming of age').  None if the race is unknown to age_scale."""
    return age_scale.race_age_for(race, FORMATIVE_HE)


def worldly_he(race, age):
    """Pass-through to age_scale: the headline worldly human-equivalent age.  None if unknown."""
    return age_scale.worldly_equivalent(race, age)


def formative_year(race, age, current_world_year):
    """The in-world year the character was worldly-HE ~17.  None if the race is unknown."""
    off = formative_offset(race)
    if off is None:
        return None
    return round(float(current_world_year) - (float(age) - off), 1)


def years_since_formative(race, age, current_world_year):
    """Calendar years since they came of age (= current_world_year - formative_year).  None if unknown."""
    fy = formative_year(race, age, current_world_year)
    if fy is None:
        return None
    return round(float(current_world_year) - fy, 1)


def band_label(years_ago):
    """The generic cohort band for `years_ago` since coming of age (recomputed live).  (race-independent)"""
    if years_ago is None:
        return None
    label = COHORT_BANDS[0][0]
    for name, lo in COHORT_BANDS:
        if float(years_ago) >= lo:
            label = name
        else:
            break
    return label


# ---------------------------------------------------------------- the world timeline (read-only, never raises)
def load_eras(path=None):
    """-> the world-eras doc {anchored_at_world_year, eras:[...]} or {} on any failure.  Lazy file read, like ancestry's cfg read."""
    try:
        with open(path or DEFAULT_ERAS_PATH, encoding="utf8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def eras_list(eras):
    """Accept the eras doc {'eras': [...]} or a bare list; -> the ordered list (most-recent first), or []."""
    if isinstance(eras, dict):
        return eras.get("eras") or []
    if isinstance(eras, (list, tuple)):
        return list(eras)
    return []


def anchor_year(eras, default=1):
    """The world year the timeline was authored against (for the CLI's --year default).  Falls back to `default`."""
    if isinstance(eras, dict):
        try:
            return float(eras.get("anchored_at_world_year", default))
        except (TypeError, ValueError):
            return float(default)
    return float(default)


def _in_era(fy, era):
    """True when formative-year `fy` falls in `era` [year_from inclusive, year_to exclusive); null bound = open end."""
    lo, hi = era.get("year_from"), era.get("year_to")
    if lo is not None and fy < float(lo):
        return False
    if hi is not None and fy >= float(hi):
        return False
    return True


def bucket(fy, eras):
    """-> the era dict whose [year_from, year_to) contains formative-year `fy`, or None."""
    if fy is None:
        return None
    for era in eras_list(eras):
        if _in_era(float(fy), era):
            return era
    return None


# ---------------------------------------------------------------- high-level read-outs
def era_for(race, age, current_world_year, eras=None):
    """-> the era dict a (race, age) came of age in, on the given/loaded timeline.  None if race or era is unknown."""
    if eras is None:
        eras = load_eras()
    fy = formative_year(race, age, current_world_year)
    return bucket(fy, eras)


def cohort(race, age, current_world_year, eras=None):
    """The full generational read-out for the DM / voice.resolve.  Never raises; unknown race -> {'error': ...}."""
    if eras is None:
        eras = load_eras()
    rk = age_scale.race_key(race)
    if rk is None:
        return {"error": f"unknown race: {race}"}
    off = formative_offset(race)
    he = worldly_he(race, age)
    fy = formative_year(race, age, current_world_year)
    ago = years_since_formative(race, age, current_world_year)
    era = bucket(fy, eras) or {}
    return {
        "race": rk,
        "age": round(float(age), 1),
        "current_world_year": round(float(current_world_year), 1),
        "worldly_he": he,
        "formative_offset": off,
        "formative_year": fy,
        "years_ago": ago,
        "band_label": band_label(ago),                  # generic, recomputed live
        "era_id": era.get("era_id"),                    # frozen at first speech by voice.build
        "era_label": era.get("label"),
        "cohort_pack": era.get("cohort_pack"),          # the Layer-3 lexicon pack voice.resolve merges
        "cohort_kit": era.get("cohort_kit", {}),        # {events, slang, songs, attitudes, taboos, reference_frame}
        "era_years_ago": era.get("years_ago"),
    }


# ---------------------------------------------------------------- tiny read-only CLI (mirrors age_scale.py)
def _main(argv):
    import argparse
    p = argparse.ArgumentParser(prog="generation", description="generational lens: the in-world era a (race, age) came of age in (read-only)")
    sub = p.add_subparsers(dest="cmd")

    pc = sub.add_parser("cohort", help="full generational read-out for a (race, age) at a world year")
    pc.add_argument("race"); pc.add_argument("age", type=float)
    pc.add_argument("--year", type=float, default=None, help="current world year (default: the timeline's anchor year)")
    pc.add_argument("--eras", default=None, help="path to a world_eras.json (default: the the demo setting timeline)")

    po = sub.add_parser("offset", help="race-years to reach worldly-HE ~17 ('coming of age') for a race")
    po.add_argument("race")

    pf = sub.add_parser("formative_year", help="the in-world year a (race, age) was worldly-HE ~17")
    pf.add_argument("race"); pf.add_argument("age", type=float)
    pf.add_argument("--year", type=float, default=None); pf.add_argument("--eras", default=None)

    pe = sub.add_parser("eras", help="the world era timeline (ordered most-recent first)")
    pe.add_argument("--eras", default=None)

    a = p.parse_args(argv)
    if a.cmd == "cohort":
        eras = load_eras(a.eras)
        now = a.year if a.year is not None else anchor_year(eras)
        print(json.dumps(cohort(a.race, a.age, now, eras), indent=1, ensure_ascii=False))
    elif a.cmd == "offset":
        off = formative_offset(a.race)
        print(json.dumps({"race": age_scale.race_key(a.race), "formative_he": FORMATIVE_HE, "formative_offset": off}
                         if off is not None else {"error": f"unknown race: {a.race}"}, indent=1, ensure_ascii=False))
    elif a.cmd == "formative_year":
        eras = load_eras(a.eras)
        now = a.year if a.year is not None else anchor_year(eras)
        fy = formative_year(a.race, a.age, now)
        if fy is None:
            print(json.dumps({"error": f"unknown race: {a.race}"}, indent=1)); return 0
        print(json.dumps({"race": age_scale.race_key(a.race), "age": a.age, "current_world_year": now,
                          "formative_year": fy, "years_ago": years_since_formative(a.race, a.age, now)}, indent=1, ensure_ascii=False))
    elif a.cmd == "eras":
        eras = load_eras(a.eras)
        print(json.dumps({"anchored_at_world_year": eras.get("anchored_at_world_year"),
                          "eras": [{k: e.get(k) for k in ("era_id", "label", "year_from", "year_to", "years_ago", "cohort_pack")} for e in eras_list(eras)]},
                         indent=1, ensure_ascii=False))
    else:
        p.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
