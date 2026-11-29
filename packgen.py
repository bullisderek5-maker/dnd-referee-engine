#!/usr/bin/env python3.11
"""packgen.py: build a one-shot pack from a sealed landing seed (landing/_dm_only/landed_<id>.json).

Seed keys used: roll_id, zone, zone_kind, subsite, hook, complication, party_level (book/chapter are recorded but no book text is used).
The seed is SEALED: this module reads it, never prints its contents. Everything it creates is DM-only (pack.json) except a minimal
player_brief.md that names only what the landing pointer already tells the players (book + zone).
All choices are logged RNG draws (monster families, counts, terrain), so the generated pack is reproducible from the seed + log.

Design is ORIGINAL: no text from the owned books is stored. The DM may scan the landed chapter into landing/_dm_only/pages/<id>/ and adapt
the pack by hand (pack.json is plain JSON).

    python3.11 engine/cli.py pack-from-seed 1 [--sizes 2,3,4,5]      -> engine/packs/landed_1/
"""
import json, os, re, math, importlib.util

import dice, grid, monsters, state as S, pack as P

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
LANDED_DIR = os.path.join(REPO, "landing", "_dm_only")

# creature-type families per zone kind (weights equal). Types are the stat-block 'creature_type' prefix (e.g. 'Humanoid', 'Undead').
FAMILIES = {
    "dungeon": ["Undead", "Aberration", "Construct", "Ooze", "Humanoid", "Monstrosity"],
    "wilderness": ["Beast", "Monstrosity", "Plant", "Giant", "Fey", "Humanoid"],
    "settlement": ["Humanoid", "Fiend", "Undead", "Beast"],
    "site": ["Humanoid", "Construct", "Undead", "Fey", "Monstrosity"],
    "domain": ["Fiend", "Undead", "Fey", "Aberration", "Humanoid"],
    "battle": ["Humanoid", "Giant", "Dragon", "Fiend", "Beast"],
}
HOOK_TEMPLATES = {
    "assault": {"obj": "Take the stronghold: break or drive off its garrison and its leader", "win": ["site_taken"], "lose": ["party_dead", "party_down", "dusk_full"]},
    "infiltrate": {"obj": "Reach the inner hold unseen and strike from inside", "win": ["inner_reached", "target_dealt_with"], "lose": ["party_dead", "party_down", "fully_alarmed"]},
    "rescue": {"obj": "Find the person or thing and get it out", "win": ["objective_extracted"], "lose": ["party_dead", "party_down", "dusk_full"]},
    "hold": {"obj": "Hold the line until the wave breaks, then counter-attack", "win": ["wave_broken", "counterattack_done"], "lose": ["party_dead", "party_down", "line_broken"]},
    "investigate": {"obj": "Find out what is happening here, then act on it", "win": ["mystery_solved"], "lose": ["party_dead", "party_down", "dusk_full"]},
    "escape": {"obj": "Survive the place and reach the way out", "win": ["escaped"], "lose": ["party_dead", "party_down", "dusk_full"]},
}


def hook_key(text):
    t = text.lower()
    return ("assault" if t.startswith("assault") else "infiltrate" if t.startswith("infiltrate") else "rescue" if t.startswith("rescue") else
            "hold" if t.startswith("hold") else "investigate" if t.startswith("investigate") else "escape")


budget_table = P.budget_table


def load_seed(ref):
    p = ref if os.path.exists(str(ref)) else os.path.join(LANDED_DIR, f"landed_{ref}.json")
    if not os.path.exists(p):
        raise FileNotFoundError(f"no sealed seed at {p}")
    return dice.read_json(p)


def eligible(level, fam):
    db = monsters.load()
    lo, hi = max(0.0, level / 12), max(0.5, level * 0.75)
    out = []
    for k, m in db.items():
        if k.startswith("_") or m.get("source") == "open5e-srd" and False:
            continue
        if fam and not m["creature_type"].startswith(fam):
            continue
        cr = monsters.cr_value(m["cr"])
        if lo <= cr <= hi and any(a["kind"] == "attack" and a.get("supported") for a in m["actions"]):
            out.append(m)
    return out


def build(seed, roller=None, name=None):
    roller = roller or dice.Roller(log_enabled=True)
    level = int(seed["party_level"])
    kind = seed.get("zone_kind", "site")
    hk = hook_key(seed["hook"])
    tmpl = HOOK_TEMPLATES[hk]
    budget = budget_table()
    B = budget[min(max(level, 1), 20)]
    rid = seed["roll_id"]
    name = name or f"landed_{rid}"
    fams = FAMILIES.get(kind, FAMILIES["site"])

    def draw(table, ctx):
        return roller.draw(table, who="packgen", context=ctx)[0]

    # ---- monster families: a primary garrison family, a leader, a lurker
    fam = draw({f: 1 for f in fams}, "garrison family")
    pool = eligible(level, fam) or eligible(level, None)
    small = [m for m in pool if monsters.cr_value(m["cr"]) <= max(0.5, level / 4)] or pool
    big = [m for m in pool if monsters.cr_value(m["cr"]) >= level / 3] or pool
    grunt = monsters.get(draw({m["name"]: 1 for m in small}, "grunt"))
    boss = monsters.get(draw({m["name"]: 1 for m in big}, "boss"))
    lurk_pool = eligible(level, draw({f: 1 for f in fams}, "lurker family")) or pool
    lurker = monsters.get(draw({m["name"]: 1 for m in lurk_pool}, "lurker"))
    support_pool = [m for m in pool if m["name"] not in (grunt["name"], boss["name"])] or pool
    support = monsters.get(draw({m["name"]: 1 for m in support_pool}, "support"))

    # ---- generic 30x16 map, deterministic from the log: zones laid west -> east
    areas = {
        "1": ("Approach", "D8", "Where the party arrives; first lookouts."), "2": ("Outer ring", "J8", "First line of defence."),
        "3": ("Main hall / yard", "P8", "The centre of the site; most of the garrison."), "4": ("Flank route", "O13", "A side way round: slower but quieter."),
        "5": ("Inner hold", "W7", "Where the leader waits."), "6": ("Hidden way", "S2", "A secret route (needs a clue)."), "7": ("Objective", "AB8", "The thing the hook is about.")}
    T = {}
    for r in range(16):                      # a rough perimeter wall across the middle with two gaps
        if r not in (7, 8, 12):
            T[grid.label(11, r)] = {"type": "wall"}
    for r in range(16):
        if r not in (6, 7, 9):
            T[grid.label(22, r)] = {"type": "wall"}
    for _ in range(14):                      # cover scatter
        c = draw({str(i): 1 for i in range(2, 28)}, "cover col"); rr = draw({str(i): 1 for i in range(0, 16)}, "cover row")
        lab = grid.label(int(c), int(rr))
        T.setdefault(lab, {"type": "cover_half"})
    for _ in range(8):
        c = draw({str(i): 1 for i in range(2, 28)}, "difficult col"); rr = draw({str(i): 1 for i in range(0, 16)}, "difficult row")
        T.setdefault(grid.label(int(c), int(rr)), {"type": "difficult"})
    for a in areas.values():
        T.pop(a[1], None)

    def counts(unit_xp, frac, tier=1, cap=8):
        """count per party size so XP ~ frac * (tier budget: 0 low, 1 moderate, 2 high) * size."""
        out = {}
        for n in (2, 3, 4, 5):
            tgt = B[tier] * n * frac
            out[str(n)] = int(min(cap, max(1, round(tgt / max(unit_xp, 1)))))
        return out

    def cells_near(center, n, taken):
        c0, r0 = grid.parse(center); out = []
        for rad in range(0, 6):
            for dc in range(-rad, rad + 1):
                for dr in range(-rad, rad + 1):
                    if max(abs(dc), abs(dr)) != rad: continue
                    cc, rr = c0 + dc, r0 + dr
                    if grid.in_bounds(cc, rr):
                        lab = grid.label(cc, rr)
                        if lab not in taken and T.get(lab, {}).get("type") != "wall":
                            out.append(lab); taken.add(lab)
                            if len(out) >= n: return out
        return out

    PUBLIC = {"1": "Open ground where you arrive; scattered cover, the site ahead.", "2": "A first line of walls and obstacles with gaps to slip through.",
              "3": "The heart of the place: a wide open space with cover scattered across it.", "4": "A rougher side route round the main defences.",
              "5": "An inner hold, closer and better defended than what came before.", "6": "A concealed way that is easy to miss.", "7": "The place everything seems to point toward."}
    taken = set()

    def unit(m, area, frac, tier=1, cap=8, **kw):
        cnt = counts(m["xp"], frac, tier, cap)
        return {"monster": m["name"], "count": cnt, "profile": kw.pop("profile", None), "pos": cells_near(areas[area][1], max(cnt.values()), taken), **kw}

    enc = {
        "lookouts": {"area": "1", "name": "Lookouts", "trigger": "party approaches", "unaware": True, "units": [unit(grunt, "1", 0.2, 0)]},
        "outer_guard": {"area": "2", "name": "Outer ring guards", "trigger": "party crosses the first wall", "unaware": True, "units": [unit(grunt, "2", 0.35, 1)]},
        "main_force": {"area": "3", "name": "Main force", "trigger": "party enters the centre or alarm 6", "units": [unit(grunt, "3", 0.4, 1), unit(support, "3", 0.2, 1, cap=3)]},
        "leader": {"area": "5", "name": "The leader and guard", "trigger": "party reaches the inner hold", "units": [unit(boss, "5", 0.6, 1, cap=2, leader=True), unit(grunt, "5", 0.2, 1)]},
        "lurker": {"area": "7", "name": "Lurker at the objective", "trigger": "party touches the objective", "units": [unit(lurker, "7", 0.3, 1, cap=2, hidden=True)]},
        "patrol": {"area": "1", "name": "Patrol (alert 3)", "trigger": "alert threshold 3", "units": [unit(grunt, "1", 0.2, 0)]},
        "reinforce": {"area": "1", "name": "Reinforcements (alert 6)", "trigger": "alert threshold 6", "units": [unit(grunt, "1", 0.4, 1), unit(support, "1", 0.15, 1, cap=2)]},
    }
    for k in ("patrol", "reinforce"):
        enc[k]["spawn_on"] = "manual"
    # ---- tunables copied from the cobalt defaults (generic ones), then specialised
    base = P.load("demo_camp")
    alert = json.loads(json.dumps(base["alert"]))
    alert["thresholds"]["3"]["encounter"] = "patrol"; alert["thresholds"]["6"]["encounter"] = "reinforce"
    alert["area_audibility"] = {"3": 1.3, "4": 0.7, "6": 0.4}
    stealth = {"base_dc": 10, "watchers": {"1": [grunt["name"]], "2": [grunt["name"]], "3": [grunt["name"], support["name"]], "5": [boss["name"]], "7": [lurker["name"]]},
               "area_dc_mod": {"3": 2, "4": -2, "6": -3}, "alert_dc_per_level": 1, "fail_alert": 2, "fail_effect": "watchers raise the alarm"}
    parley = json.loads(json.dumps(base["parley"]))
    parley["factions"] = {"garrison": {"dc": 12 + level // 2, "mods": {}}}
    clues = [{"where": w, "text": f"Evidence at {areas[w][0].lower()} bearing on: {seed['complication']}"} for w in ("1", "4", "7")]
    pack = {
        "id": name, "title": f"One-shot from landing #{rid}: {seed['zone']}", "concept": tmpl["obj"], "dm_only": True, "level": level, "generated_from_seed": rid,
        "party": {"level": level, "sizes": [2, 3, 4, 5]},
        "map": {"grid": "30x16 (A1..AD16)", "lighting": "bright", "areas": {k: {"name": v[0], "cell": v[1], "note": v[2], "public": PUBLIC[k]} for k, v in areas.items()},
                "egress": {"E1": {"name": "Approach", "cell": "A8", "secret": False}, "E2": {"name": "South way", "cell": "O16", "secret": False}, "E3": {"name": "Hidden way", "cell": "S1", "secret": True}},
                "party_entries": {"E1": ["A8", "A7", "A9", "B8", "B7"], "E2": ["O16", "N16", "P16", "O15", "N15"], "E3": ["S2", "R2", "T2"]}, "terrain": T},
        "objectives": [{"id": "O1", "text": tmpl["obj"], "flag": {"all_of": tmpl["win"]}, "required": True},
                       {"id": "O2", "text": "Everyone walks out alive", "flag": {"not": "party_dead"}, "required": False}],
        "win": {"all_of": tmpl["win"]}, "lose": {"any_of": tmpl["lose"]},
        "clocks": [{"id": "dusk", "name": "Time runs out", "segments": 8, "on_full": "Reinforcements arrive; the site is lost.", "sets_flag": "dusk_full", "player_cue": "Time is running short."},
                   {"id": "line", "name": "The line holds", "segments": 6, "on_full": "The line breaks.", "sets_flag": "line_broken"}],
        "alert": alert, "stealth": stealth, "parley": parley,
        "wandering": {"base_chance": 0.1, "per_alert": 0.04, "interval": "every 10 minutes",
                      "table": [{"id": "patrol", "weight": 3, "encounter": "patrol", "player_cue": "Movement nearby.", "dm_note": "patrol"},
                                {"id": "quiet", "weight": 7, "encounter": None, "player_cue": "All quiet.", "dm_note": "nothing"}]},
        "custom_monsters": {}, "loot": {"hoard": {"area": "5", "items": ["roll treasure per SOP_reward_players for the party level"], "note": "design by DM; this pack stores no book text"}},
        "secrets": [{"id": "S1", "truth": f"Seed complication (sealed): {seed['complication']}", "clues": clues}],
        "encounters": enc, "seed_summary_dm_only": {"zone": seed["zone"], "subsite": seed.get("subsite"), "hook": seed["hook"], "complication": seed["complication"],
                                                    "book": seed.get("book"), "chapter": seed.get("chapter")},
        "dm_prep_todo": ["Optionally scan the landed chapter from the owned physical book into landing/_dm_only/pages/<id>/ and retheme monsters/areas here.",
                         "Monsters are auto-picked by creature family and CR; swap names in encounters[*].units[*].monster to taste (tactics profiles are optional).",
                         "Set flags (pack `flag` command) as objectives are met; win/lose are evaluated by `pack-status`."],
        "reveal_policy": "SEALED: never print this file or the seed. Narrator reveals only what the characters perceive.",
    }
    return pack


def write(pack, name=None):
    name = name or pack["id"]
    d = os.path.join(P.PACKS, name)
    os.makedirs(d, exist_ok=True)
    dice.write_json(os.path.join(d, "pack.json"), pack)
    brief = (f"# One-shot brief (safe to read aloud)\n\nYour table has landed on **{pack['seed_summary_dm_only']['zone']}** "
             f"({pack['seed_summary_dm_only']['book']}). Nothing else is known yet: the narrator will describe only what your characters perceive.\n")
    with open(os.path.join(d, "player_brief.md"), "w", encoding="utf8") as fh:
        fh.write(brief)
    return d
