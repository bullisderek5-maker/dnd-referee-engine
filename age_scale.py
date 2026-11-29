#!/usr/bin/env python3.11
"""age_scale.py (FB-agescale, 2026-11-28): CROSS-RACE AGE / LIFESPAN SCALING (worldly vs apparent).

WHY (the DM, 2026-11-28): a 500-year-old sea elf and a 70-year-old human are NOT both "ancient"; a 380-year-old sea elf
is a prime adult, not an old man.  Every long-lived race needs its age read on a HUMAN-EQUIVALENT scale so narration,
the elder/respect tiers and the companion voices treat age correctly -- AND the model must separate how OLD someone is
in worldly terms from how old they LOOK.

TWO TRACKS (the DM, 2026-11-28):
  * WORLDLY / CULTURAL age -- maturity, experience, how a person carries themselves.  This is the headline scale.
      Rule of thumb: ~10x for elves (1 human year ~= 10 elf years), calibrated to lifespans (elf ~750 vs human ~75 ~= 10x).
      Each race scales by its OWN lifespan ratio:  scale(race) = max_lifespan(race) / HUMAN_REF(75).
      worldly_equivalent(race, age) = age / scale  =  age * 75 / max_lifespan.
  * APPARENT / PHYSICAL age -- how old the body looks.  Long-lived races reach physical maturity YOUNG and then look
      youthful for most of their lives; appearance DECOUPLES from worldly age.  An elf of 380 (worldly ~38) still looks
      like a youthful human adult.  Encoded qualitatively per race (`apparent` + apparent_stage()), not as a hard number.

The worldly-equivalent age carries ONE shared set of life-stage bands and ONE shared survival-rarity / respect caste
(a race at its own max_lifespan ~= human 75 = elder; living BEYOND it reaches the rare venerable/ancient long tail).

CARRIAGE / MATURITY-MANNER LAYER (the DM, 2026-11-28): long-lived races wear their worldly age in body language and
mannerisms -- an older-than-they-look poise, a worldly, unbothered ease (Interview-with-the-Vampire *texture*: worldly,
a little at-ease/jaded, NOT literal vampires).  They are culturally relaxed about apparent-age gaps in partnership: an
elf centuries old taking a younger lover is unremarkable to them.  `carriage(race)` gives the DM each race's bearing.

Sources, the full race table with citations, the adulthood-anchor assumptions, and the the hero/a companion proposal live in
AGE_SCALING_STANDARD.md.  Pure, dependency-light, READ-ONLY: no engine imports, no writes, no canon mutation.
"""
import sys, json, re

# ---------------------------------------------------------------- shared frame
HUMAN_REF = 75.0   # a full human life in years; a race's own max_lifespan maps to this (= human 'elder', not yet the rare tail)

# Life-stage bands on the worldly human-equivalent axis: (label, lower_bound_inclusive).  One shared set for every race.
STAGE_BANDS = [
    ("infant",        0.0),
    ("child",         2.0),
    ("adolescent",   12.0),
    ("young adult",  18.0),
    ("prime adult",  27.0),
    ("middle-aged",  40.0),
    ("mature",       55.0),   # older-middle / midlife
    ("elder",        68.0),
    ("venerable",    82.0),
    ("ancient",     100.0),   # rare apex / long tail
]

# Survival-rarity / respect caste on the same axis (how uncommon it is to have lived this long).
RARITY_BANDS = [
    ("common",               0.0),   # the ordinary span of a life
    ("respected elder",     68.0),   # uncommon: the elder years
    ("venerable (rare)",    82.0),   # rare
    ("ancient (very rare)",100.0),   # very rare apex -- the vampire-caste "very, very old"
]

# ---------------------------------------------------------------- per-race data
#   max_lifespan      -> sets the worldly scale  (scale = max_lifespan / 75)
#   physical_maturity -> the age the BODY looks like a young adult (apparent track; youthful plateau follows)
#   cultural_adulthood-> the race's social/claimed adulthood (reference only)
#   apparent          -> how the body reads across life (the decoupled appearance track)
#   carriage          -> worldly-age bearing the DM should roleplay
#   src               -> citation
RACES = {
    "human":      {"max_lifespan": 75,  "physical_maturity": 18, "cultural_adulthood": 18,
                   "apparent": "ages as it reads; body and worldly age run together",
                   "carriage": "bearing matches apparent age; a 40-year-old reads as 40",
                   "src": "PHB'14/'24; DMG aging (venerable 70, max 70+2d20)"},
    "elf":        {"max_lifespan": 750, "physical_maturity": 25, "cultural_adulthood": 100,
                   "apparent": "reaches a youthful-adult look by ~25 and holds it for centuries; silvers only in the final ~10% of life",
                   "carriage": "centuries in stillness and economy of motion -- unhurried, worldly, hard to surprise; looks youthful but moves like one who has watched empires turn; relaxed about apparent-age gaps in love",
                   "src": "PHB'14/'24 (phys. maturity ~25, claims adulthood ~100, to 750)"},
    "sea elf":    {"max_lifespan": 750, "physical_maturity": 25, "cultural_adulthood": 100,
                   "apparent": "as elf: youthful-adult look held for centuries",
                   "carriage": "as elf -- tidal patience, unhurried worldly ease; a century's age gap is nothing to them",
                   "src": "elf lineage (MOOT aquatic elf); = elf"},
    "wood elf":   {"max_lifespan": 750, "physical_maturity": 25, "cultural_adulthood": 100,
                   "apparent": "as elf", "carriage": "as elf -- watchful, spare, worldly", "src": "elf subrace; = elf"},
    "high elf":   {"max_lifespan": 750, "physical_maturity": 25, "cultural_adulthood": 100,
                   "apparent": "as elf", "carriage": "as elf -- cultured, unhurried", "src": "elf subrace; = elf"},
    "drow":       {"max_lifespan": 750, "physical_maturity": 25, "cultural_adulthood": 100,
                   "apparent": "as elf", "carriage": "as elf -- guarded, worldly", "src": "elf subrace; = elf"},
    "eladrin":    {"max_lifespan": 750, "physical_maturity": 25, "cultural_adulthood": 100,
                   "apparent": "as elf", "carriage": "as elf -- mercurial by season", "src": "elf subrace; = elf"},
    "half-elf":   {"max_lifespan": 180, "physical_maturity": 20, "cultural_adulthood": 20,
                   "apparent": "ages slowly; looks a young adult into its second century",
                   "carriage": "human quickness over an elf's longer horizon; straddles both tempos",
                   "src": "PHB'14 (adult ~20, often >180)"},
    "dwarf":      {"max_lifespan": 350, "physical_maturity": 20, "cultural_adulthood": 50,
                   "apparent": "matures at a human rate, then greys slowly over centuries; beard tells the years",
                   "carriage": "gravity and patience; thinks in generations; stubborn, settled calm",
                   "src": "PHB'14/'24 (human-rate maturity, 'young until 50', ~350)"},
    "halfling":   {"max_lifespan": 150, "physical_maturity": 20, "cultural_adulthood": 20,
                   "apparent": "ages gently; hale into a second century",
                   "carriage": "grounded, comfortable ease; longer memory than a human, same warmth",
                   "src": "PHB'14 (adult 20, into mid-second-century)"},
    "gnome":      {"max_lifespan": 425, "physical_maturity": 19, "cultural_adulthood": 40,
                   "apparent": "matures at a human rate, then ages very slowly; bright-eyed for centuries",
                   "carriage": "inexhaustible curiosity worn lightly over a long, deep memory",
                   "src": "PHB'14 (human-rate, adult life ~40, 350-500)"},
    "tiefling":   {"max_lifespan": 100, "physical_maturity": 18, "cultural_adulthood": 18,
                   "apparent": "as a human, a few years longer in the tooth",
                   "carriage": "human-tempo bearing", "src": "PHB'14 (as humans, a few years longer)"},
    "dragonborn": {"max_lifespan": 80,  "physical_maturity": 15, "cultural_adulthood": 15,
                   "apparent": "grows fast young, then human-paced",
                   "carriage": "human-tempo bearing, clan-proud", "src": "PHB'14 (adult ~15, ~80)"},
    "half-orc":   {"max_lifespan": 75,  "physical_maturity": 14, "cultural_adulthood": 14,
                   "apparent": "matures fast; ages at a human rate or a touch faster",
                   "carriage": "human-tempo bearing", "src": "PHB'14 (adult ~14, rarely >75)"},
    "orc":        {"max_lifespan": 80,  "physical_maturity": 14, "cultural_adulthood": 14,
                   "apparent": "matures fast; human-paced thereafter",
                   "carriage": "human-tempo bearing", "src": "PHB'24 (lifespan comparable to humans); Volo's lore ~50"},
    "goliath":    {"max_lifespan": 80,  "physical_maturity": 18, "cultural_adulthood": 18,
                   "apparent": "human-paced", "carriage": "human-tempo bearing, highland-stoic",
                   "src": "MToF/PHB'24 (comparable to humans)"},
    "tabaxi":     {"max_lifespan": 90,  "physical_maturity": 18, "cultural_adulthood": 18,
                   "apparent": "roughly human-paced [ASSUMED]", "carriage": "human-tempo, restless",
                   "src": "Volo's (no firm trait; ~human) [ASSUMED]"},
    "tortle":     {"max_lifespan": 50,  "physical_maturity": 15, "cultural_adulthood": 15,
                   "apparent": "matures young; shell-weathered with age",
                   "carriage": "human-tempo, deliberate", "src": "Tortle Package (adult ~15, to ~50)"},
    "triton":     {"max_lifespan": 200, "physical_maturity": 15, "cultural_adulthood": 15,
                   "apparent": "ages slowly; youthful into a second century",
                   "carriage": "sea-folk poise; haughty, long-horizoned", "src": "Volo's (mature ~15, up to 200)"},
    "merfolk":    {"max_lifespan": 150, "physical_maturity": 18, "cultural_adulthood": 18,
                   "apparent": "ages slowly; long sea-folk prime [ASSUMED]",
                   "carriage": "tidal, unhurried sea-folk ease [ASSUMED]",
                   "src": "no PC age trait; sea-folk long life [ASSUMED]"},
    "fairy":      {"max_lifespan": 200, "physical_maturity": 20, "cultural_adulthood": 20,
                   "apparent": "ages very slowly; a long fey youthfulness [ASSUMED]",
                   "carriage": "fey lightness over a long, odd memory [ASSUMED]",
                   "src": "WBtW/MPMM (no firm trait); fey-long [ASSUMED]"},
    "gnome (rock)":   {"max_lifespan": 425, "physical_maturity": 19, "cultural_adulthood": 40,
                   "apparent": "as gnome", "carriage": "as gnome -- tinker's focus", "src": "= gnome"},
    "gnome (forest)": {"max_lifespan": 425, "physical_maturity": 19, "cultural_adulthood": 40,
                   "apparent": "as gnome", "carriage": "as gnome -- shy, watchful", "src": "= gnome"},
}

# A general DM note that applies to every long-lived race (worldly > apparent).
RELATIONSHIP_NOTE = (
    "Long-lived races are culturally relaxed about APPARENT-age gaps in physical/romantic relationships -- to an elf, "
    "a century's difference is unremarkable, not taboo. So guardedness between two long-lived partners is almost never "
    "about the age gap; read it as long-life caution and fear of risking a bond that could last centuries."
)

_ALIAS = {
    "halfelf": "half-elf", "half elf": "half-elf", "halforc": "half-orc", "half orc": "half-orc",
    "sea-elf": "sea elf", "aquatic elf": "sea elf", "wood-elf": "wood elf", "high-elf": "high elf",
    "mer": "merfolk", "merperson": "merfolk", "merman": "merfolk", "mermaid": "merfolk",
    "rock gnome": "gnome (rock)", "forest gnome": "gnome (forest)",
}


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def race_key(race):
    n = _norm(race)
    n = _ALIAS.get(n, n)
    if n in RACES:
        return n
    if "elf" in n and "half" not in n:
        return "elf"
    return None


def scale(race):
    """The worldly-age scale: 1 human-equivalent year == `scale` race years.  elf -> 10.0.  None if unknown."""
    k = race_key(race)
    if not k:
        return None
    return RACES[k]["max_lifespan"] / HUMAN_REF


# ---------------------------------------------------------------- the model (pure maths)
def worldly_equivalent(race, age):
    """Worldly / cultural human-equivalent age for a member of `race` at `age` (the 10x-for-elves rule)."""
    s = scale(race)
    if s is None:
        return None
    return round(float(age) / s, 1)


def race_age_for(race, human_equiv):
    """The race age whose WORLDLY equivalent is `human_equiv` (inverse of worldly_equivalent)."""
    s = scale(race)
    if s is None:
        return None
    return round(float(human_equiv) * s, 1)


def _band(bands, he):
    label = bands[0][0]
    for name, lo in bands:
        if he >= lo:
            label = name
        else:
            break
    return label


def life_stage(human_equiv):
    return _band(STAGE_BANDS, float(human_equiv))


def rarity_tier(human_equiv):
    return _band(RARITY_BANDS, float(human_equiv))


def apparent_stage(race, age):
    """Qualitative APPARENT (physical) read-out -- the decoupled appearance track."""
    k = race_key(race)
    if not k:
        return None
    r = RACES[k]
    pm = r["physical_maturity"]
    L = r["max_lifespan"]
    age = float(age)
    if age < pm * 0.5:
        look = "a child"
    elif age < pm:
        look = "an adolescent"
    elif age >= 0.9 * L:
        look = "visibly aged for its kind"
    else:
        look = "a youthful-to-prime adult"   # the long plateau
    return {"looks_like": look, "note": r["apparent"]}


def carriage(race):
    """The worldly-age bearing/mannerism the DM should roleplay for this race."""
    k = race_key(race)
    return RACES[k]["carriage"] if k else None


def profile(race, age):
    k = race_key(race)
    if not k:
        return None
    r = RACES[k]
    he = worldly_equivalent(race, age)
    return {
        "race": k,
        "age": round(float(age), 1),
        "scale": round(scale(race), 2),
        "worldly_equivalent": he,
        "worldly_life_stage": life_stage(he),
        "rarity_tier": rarity_tier(he),
        "apparent": apparent_stage(race, age),
        "carriage": r["carriage"],
        "max_lifespan": r["max_lifespan"],
        "pct_of_lifespan": round(100.0 * float(age) / r["max_lifespan"], 1),
    }


# ---------------------------------------------------------------- tiny read-only CLI
def _main(argv):
    import argparse
    p = argparse.ArgumentParser(prog="age_scale", description="cross-race age / lifespan scaling (worldly vs apparent, read-only)")
    sub = p.add_subparsers(dest="cmd")

    pe = sub.add_parser("age_equiv", help="worldly human-equivalent + life stage + apparent look for a (race, age)")
    pe.add_argument("race"); pe.add_argument("age", type=float)

    pr = sub.add_parser("race_age_for", help="the race age whose worldly equivalent is a given human age")
    pr.add_argument("race"); pr.add_argument("human_equiv", type=float)

    ps = sub.add_parser("stage", help="the shared life stage + rarity for a worldly human-equivalent age")
    ps.add_argument("human_equiv", type=float)

    pc = sub.add_parser("carriage", help="the worldly-age bearing a race should be roleplayed with")
    pc.add_argument("race")

    pl = sub.add_parser("list", help="the race table"); pl.add_argument("--race", default=None)

    a = p.parse_args(argv)
    if a.cmd == "age_equiv":
        out = profile(a.race, a.age)
        print(json.dumps(out if out else {"error": f"unknown race: {a.race}"}, indent=1, ensure_ascii=False))
    elif a.cmd == "race_age_for":
        age = race_age_for(a.race, a.human_equiv)
        if age is None:
            print(json.dumps({"error": f"unknown race: {a.race}"}, indent=1)); return 0
        print(json.dumps({"race": race_key(a.race), "worldly_equivalent": a.human_equiv, "race_age": age,
                          "worldly_life_stage": life_stage(a.human_equiv), "rarity_tier": rarity_tier(a.human_equiv)},
                         indent=1, ensure_ascii=False))
    elif a.cmd == "stage":
        print(json.dumps({"worldly_equivalent": a.human_equiv, "life_stage": life_stage(a.human_equiv),
                          "rarity_tier": rarity_tier(a.human_equiv)}, indent=1, ensure_ascii=False))
    elif a.cmd == "carriage":
        c = carriage(a.race)
        print(json.dumps({"race": race_key(a.race), "carriage": c, "relationship_note": RELATIONSHIP_NOTE}
                         if c else {"error": f"unknown race: {a.race}"}, indent=1, ensure_ascii=False))
    elif a.cmd == "list":
        if a.race:
            k = race_key(a.race)
            print(json.dumps({k: RACES.get(k)} if k else {"error": f"unknown race: {a.race}"}, indent=1, ensure_ascii=False))
        else:
            print(json.dumps(RACES, indent=1, ensure_ascii=False))
    else:
        p.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
