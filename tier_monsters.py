#!/usr/bin/env python3.11
"""tier_monsters.py (FB-156): deterministic S/A/B/C/F tiering of every Monster Manual creature in data/monsters_2024.json, per WORLD PROFILE.

    python3.11 tier_monsters.py --write            # regenerate data/tables/monster_tiers.json + MONSTER_TIERS.md  (no randomness, same input = same output)
    python3.11 tier_monsters.py --show harbor_demo [--limit 40] [--bottom 20] [--band stretch]
    python3.11 tier_monsters.py --explain harbor_demo Ghoul

Method (all rules are plain data in data/tables/world_profiles.json and data/tables/environments.json, editable):
  env    = best (world place weight x creature place weight).  Creature place weights = union of the PRINTED habitat (per-entry Habitat line AND Appendix B
           table), the engine's own ecology archetype (creature_activity.json), creature TAGS (fire, devil, pirate...) and swim/fly limits.
  theme  = max weight of the creature's tags in the world's theme table (type_base when nothing matches); a banned tag (theme ban: devils, demons, yugoloth) caps the row at F.
  loco   = swim / fly / land / burrow preference of the world.        engine_support = the engine's own `supported` flags on the stat block's attacks.
  bonus  = profile boost points for tags the DM wants to see + points for creatures the world's pack already USES (+10) or MENTIONS (+4).
  score  = (100*(0.42*env+0.46*theme+0.12*loco)*engine_support + bonus) * crfit(cr, party level);   S>=90 A>=72 B>=54 C>=34 else F.
  Two bands per world: CURRENT (party level now) and STRETCH (campaign growth).  The headline `tier` is the CURRENT band; `tier_stretch` is the growth band.
Tiers are ADVISORY: nothing is deleted or hidden from any world.  F = rarely or never offered.
"""
import json, math, os, re, sys, argparse, collections

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
DATA = os.path.join(HERE, "data")
TABLES = os.path.join(DATA, "tables")
MM_DIR = os.environ.get("DND_MM_DIR", "")  # optional external Monster Manual text source; blank = use only the bundled tier table
OUT_JSON = os.path.join(TABLES, "monster_tiers.json")
OUT_MD = os.path.join(HERE, "MONSTER_TIERS.md")
TIER_ORDER = ["S", "A", "B", "C", "F"]

# ----------------------------------------------------------------------------- name sets (used by the tagger)
HELL_NAMES = {"Imp", "Quasit", "Hell Hound", "Incubus", "Succubus", "Succubus/Incubus", "Cambion", "Nightmare", "Night Hag", "Rakshasa", "Larva", "Swarm of Larvae", "Lemure", "Swarm of Lemures"}
SEA_FOLK = ("kuo-toa", "sahuagin", "merfolk", "merrow", "sea hag", "locathah")
DEEP_HORROR = {"Aboleth", "Kraken", "Dragon Turtle", "Chuul", "Giant Squid"}
STORM = {"Air Elemental", "Storm Giant", "Cloud Giant", "Djinni", "Roc", "Aarakocra Aeromancer", "Aarakocra Skirmisher"}
WATER_ELEM = {"Water Elemental", "Marid", "Steam Mephit", "Mud Mephit", "Water Weird"}
SPIRITS = {"Ghost", "Specter", "Wraith", "Shadow", "Banshee", "Poltergeist", "Will-o'-Wisp", "Will-o’-Wisp", "Will-o'-wisp"}
GHOUL = ("ghoul", "ghast")
LICH = {"Lich", "Demilich", "Dracolich", "Mummy Lord", "Death Knight", "Death Knight Aspirant", "Death Tyrant", "Vampire Umbral Lord"}
MINDLESS = {"Zombie", "Ogre Zombie", "Skeleton", "Minotaur Skeleton", "Warhorse Skeleton", "Flaming Skeleton", "Beholder Zombie", "Crawling Claw", "Swarm of Crawling Claws"}
HUMAN_NPC_NOT = ("gnoll", "lizardfolk", "merfolk", "sahuagin", "kobold", "goblin", "hobgoblin", "bugbear", "orc", "drow", "duergar", "deep gnome", "tribal", "half-", "vampire familiar")
RAIDER = ("bandit", "thug", "tough", "scout", "spy", "assassin", "berserker", "pirate", "gladiator", "veteran", "warrior ")
WAR = ("warrior ", "veteran", "knight", "gladiator", "berserker", "commander", "questing knight", "warlord")
DOMESTIC = {"Draft Horse", "Riding Horse", "Warhorse", "Pony", "Mule", "Camel", "Goat", "Cat", "Mastiff", "Deer", "Elk", "Boar"}
VERMIN = ("rat", "bat", "stirge", "centipede", "wasp", "beetle", "spider", "insects", "cockroach", "weasel", "swarm of")
SEWER = {"Otyugh", "Giant Rat", "Giant Rat (Diseased)", "Swarm of Rats", "Wererat", "Gelatinous Cube", "Ochre Jelly", "Black Pudding", "Carrion Crawler", "Gray Ooze", "Psychic Gray Ooze", "Crawling Claw", "Swarm of Crawling Claws", "Grick"}
RIVER = {"Crocodile", "Giant Crocodile", "Hippopotamus", "Giant Frog", "Frog", "Giant Toad", "Water Weird", "Hydra", "Green Hag", "Giant Constrictor Snake", "Constrictor Snake", "Shambling Mound", "Giant Venomous Snake", "Venomous Snake"}
ROADSIDE = ("bandit", "thug", "scout", "wolf", "worg", "ogre", "gnoll", "goblin", "hobgoblin", "bugbear", "hyena", "orc", "highway", "manticore", "tough")
SINK = ("a", "an", "the")


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower().replace("’", "'")).strip()


def cr_val(c):
    c = str(c)
    try:
        if "/" in c:
            a, b = c.split("/")
            return float(a) / float(b)
        return float(c)
    except Exception:
        return 0.0


def jload(p):
    with open(p, encoding="utf8") as fh:
        return json.load(fh)


# ----------------------------------------------------------------------------- data loading
def load_all():
    D = {"mon": jload(os.path.join(DATA, "monsters_2024.json")), "env": jload(os.path.join(TABLES, "environments.json")), "prof": jload(os.path.join(TABLES, "world_profiles.json"))}
    try:
        D["hab"] = jload(os.path.join(MM_DIR, "mm2024_habitats.json"))
        D["appb"] = jload(os.path.join(MM_DIR, "appendix_b_monster_lists.json"))
    except Exception:
        D["hab"], D["appb"] = {}, {}
    return D


def printed_habitats(name, D):
    """Union of the per-entry Habitat line and the Appendix B environment tables.  -> (sorted list, source label)."""
    h = D["hab"].get(name)
    s = set()
    src = "none"
    if h:
        s |= set(h.get("habitat") or [])
        s |= set(h.get("appendix_b_environments") or [])
        src = "per-entry + appendix B"
    else:
        nn = norm(name)
        for env, names in (D["appb"].get("by_environment") or {}).items():
            if any(norm(x) == nn for x in names):
                s.add(env)
                src = "appendix B"
    return sorted(s), src


# ----------------------------------------------------------------------------- tagger
TYPE_WORDS = ["Aberration", "Beast", "Celestial", "Construct", "Dragon", "Elemental", "Fey", "Fiend", "Giant", "Humanoid", "Monstrosity", "Ooze", "Plant", "Undead"]


def types_of(m):
    tl = (m.get("type_line") or m.get("creature_type") or "").split(",")[0]
    base = re.sub(r"\(.*?\)", "", tl)
    out = [t for t in TYPE_WORDS if re.search(r"\b" + t + r"s?\b", base)]
    sub = (re.search(r"\((.*?)\)", tl) or [None, ""])[1].lower()
    return out, sub, ("swarm of" in tl.lower())


def tags_for(name, m, printed):
    n = name
    nl = name.lower()
    tys, sub, swarm = types_of(m)
    t = {x.lower() for x in tys}
    sp = m.get("speed") or {}
    walk, swim, fly = sp.get("walk"), sp.get("swim"), sp.get("fly")
    traits = " ".join(x.get("name", "") for x in (m.get("traits") or []))
    amph = bool(re.search(r"Amphibious|Water Breathing", traits))
    imm = [str(x).lower() for x in (m.get("damage_immunities") or [])]
    if swarm:
        t.add("swarm")
    for k in ("devil", "demon", "yugoloth"):
        if k in sub:
            t.add(k)
    if "goblinoid" in sub:
        t.add("goblinoid")
    if "lycanthrope" in sub or n == "Jackalwere":
        t.add("lycanthrope")
    for k in ("chromatic", "metallic", "titan", "angel", "gith", "genie", "dinosaur", "wizard", "cleric"):
        if k in sub:
            t.add(k)
    if "beholder" in sub:
        t.add("beholder_kin")
    if t & {"devil", "demon", "yugoloth"} or n in HELL_NAMES:
        t.add("hell_fiend")
    if n == "Hell Hound":
        t.add("hell_hound")
    if n == "Imp":
        t.add("imp")
    if n in ("Rakshasa",):
        t.add("rakshasa")
    # fire
    fire_name = re.search(r"\b(fire|magma|magmin|azer|salamander|efreeti|flaming|flameskull|hell hound)\b", nl) or "Red Dragon" in n
    if (fire_name or (any("fire" in x for x in imm) and t & {"fiend", "elemental", "dragon", "undead"})) and "beast" not in t:
        t.add("fire")
    if "fire" in t and "elemental" in t:
        t.add("elemental_fire")
    # water
    SEA_NAME = r"\b(sharks?|octopus|squid|piranhas?|quippers?|sea ?horses?|crabs?|archelon|plesiosaurus|killer whale|kuo-toa|sahuagin|merfolk|merrow|sea hag|aboleth|kraken|dragon turtle|chuul|marid|water elemental|water weird)\b"
    aq = bool("Underwater" in printed or re.search(SEA_NAME, nl))
    if amph:
        t.add("amphibious")
    if aq:
        t.add("aquatic")
    if "beast" in t and re.search(SEA_NAME, nl):
        t.add("sea_beast")
    if swim:
        t.add("swimmer")
    if any(w in nl for w in SEA_FOLK):
        t.add("sea_folk")
    if "kuo-toa" in nl:
        t.add("kuo_toa")
    if n in DEEP_HORROR:
        t.add("deep_horror")
    if n in STORM:
        t.add("storm")
    if n in WATER_ELEM:
        t.add("elemental_water")
    if n == "Harpy":
        t.add("harpy_siren")
    if re.search(r"bronze dragon|dragon turtle", nl):
        t.add("dragon_sea")
    # undead
    if "undead" in t:
        t.add("undead_site")
        if any(w in nl for w in GHOUL):
            t.add("ghoul_kin")
        if n in SPIRITS:
            t.add("spirit")
        if nl.startswith("vampire"):
            t.add("vampire")
        if n in LICH or nl.startswith("death knight"):
            t.add("lich_tier")
        if nl.startswith("death knight"):
            t.add("death_knight")
        if n == "Wight":
            t.add("wight")
        if "mummy" in nl:
            t.add("mummy")
        if n in MINDLESS:
            t.add("mindless_dead")
        if "revenant" in nl:
            t.add("revenant")
        if n == "Dracolich":
            t.add("dracolich")
        if n == "Lacedon Ghoul" or (swim and "undead" in t):
            t.add("drowned_dead")
    if "Hag" in n or "hag" in nl:
        t.add("hag")
    if "golem" in nl:
        t.add("golem")
    if n == "Helmed Horror":
        t.add("helmed")
    if n == "Gargoyle":
        t.add("gargoyle")
    if nl.startswith("gnoll") or n == "Yeenoghu":
        t.add("gnoll_pack")
    if "kobold" in nl:
        t.add("kobold")
    if "minotaur" in nl and "skeleton" not in nl:
        t.add("minotaur")
    if "ogre" in nl and "zombie" not in nl:
        t.add("ogre")
    if nl.startswith("fire giant"):
        t.add("giant_fire")
    if "giant" in t and re.search(r"frost|storm|cloud", nl):
        t.add("giant_" + re.search(r"frost|storm|cloud", nl).group(0))
    for col in ("red", "black", "blue", "green", "white", "brass", "bronze", "copper", "gold", "silver"):
        if re.search(r"\b" + col + r" dragon\b", nl):
            t.add("dragon_" + col)
    if "dragon" in t and ({"chromatic", "metallic"} & t or re.search(r"\b(shadow dragon|dracolich)\b|^(juvenile )?shadow dragon", nl)) and not re.search(r"faerie|pseudo|turtle|wyvern|kobold|half", nl):
        t.add("true_dragon")
    if re.search(r"wyrmling|young|juvenile", nl) and "dragon" in t:
        t.add("dragon_young")
    if re.search(r"half-(red )?dragon", nl):
        t.add("half_dragon")
    if "lizardfolk" in nl:
        t.add("lizardfolk")
    if "yuan-ti" in nl or "naga" in nl:
        t.add("yuan_ti")
    if "modron" in nl:
        t.add("modron")
    if "mind flayer" in nl or n == "Intellect Devourer":
        t.add("illithid")
    if "blight" in nl and "plant" in t:
        t.add("blight")
    if n == "Scarecrow":
        t.add("scarecrow")
    if n == "Doppelganger":
        t.add("doppelganger")
    if n == "Kenku":
        t.add("kenku")
    if n == "Mimic":
        t.add("mimic")
    if "cultist" in nl or n in ("Cult Fanatic", "Cultist Fanatic"):
        t.add("cult")
    if re.search(r"\bdire (wolf|worg)\b|\bworg\b|winter wolf", nl):
        t.add("dire_wolf")
    if re.search(r"winter wolf|yeti|frost giant|white dragon|ice |remorhaz|polar bear", nl):
        t.add("winter")
    if "humanoid" in t and not any(w in nl for w in HUMAN_NPC_NOT) and "lycanthrope" not in t:
        t.add("human_npc")
        if any(w in nl for w in RAIDER):
            t.add("raider")
        if any(w in nl for w in WAR):
            t.add("war_unit")
    if n.startswith("Pirate"):
        t.add("pirate")
        t.add("raider")
    if n in DOMESTIC:
        t.add("domestic")
    if any(w in nl for w in VERMIN) and ("beast" in t or "swarm" in t or "monstrosity" in t):
        t.add("vermin")
    if n in SEWER:
        t.add("sewer_dweller")
    if n in RIVER or "bullywug" in nl or "lizardfolk" in nl:
        t.add("river_dweller")
    if any(w in nl for w in ROADSIDE):
        t.add("roadside")
    if printed and all(h.startswith("Planar") for h in printed) and "hell_fiend" not in t:
        t.add("planar")
    return sorted(t)


# ----------------------------------------------------------------------------- creature features
def features(D):
    import ecology
    env = D["env"]
    HM = env["habitat_map"]
    TP = env["tag_places"]
    places = list(env["places"])
    out = {}
    for name, m in D["mon"].items():
        if name.startswith("_"):
            continue
        printed, src = printed_habitats(name, D)
        tags = tags_for(name, m, printed)
        W = collections.defaultdict(float)
        for h in printed:
            hm = HM.get(h)
            if not hm:
                continue
            for p, w in hm.items():
                if p == "_all":
                    for q in places:
                        W[q] = max(W[q], w)
                elif not p.startswith("_"):
                    W[p] = max(W[p], w)
        for tg in tags:
            for p, w in (TP.get(tg) or {}).items():
                if not p.startswith("_"):
                    W[p] = max(W[p], w)
        eco = None
        try:
            r = ecology.resolve(name)
            eco = r["archetype"]
            hab = ecology.table()["archetypes"][eco]["habitat"]
            f = 0.75 if r["source"] in ("assigned", "keyword") else (0.5 if not printed else 0.0)
            if f:
                for p, w in hab.items():
                    W[p] = max(W[p], f * w)
        except Exception:
            r = None
        # derived places from base places
        base = dict(W)
        W["city_street"] = max(W["city_street"], 0.9 * base.get("town", 0))
        W["keep"] = max(W["keep"], 0.6 * base.get("town", 0), 0.4 * base.get("ruin", 0))
        W["road"] = max(W["road"], 0.5 * base.get("plain", 0), 0.35 * base.get("forest", 0), 0.35 * base.get("mountain", 0))
        W["riverside"] = max(W["riverside"], 0.6 * base.get("swamp", 0), 0.35 * base.get("coast", 0), 0.3 * base.get("forest", 0), 0.3 * base.get("plain", 0))
        W["sewer"] = max(W["sewer"], 0.35 * base.get("underground", 0), 0.3 * base.get("town", 0) * (1 if ("ooze" in tags or "vermin" in tags or "swarm" in tags) else 0))
        W["deep_sea"] = max(W["deep_sea"], 0.9 * base.get("open_sea", 0) if "aquatic" in tags else 0)
        # locomotion limits
        sp = m.get("speed") or {}
        walk, swim, fly = sp.get("walk"), sp.get("swim"), sp.get("fly")
        can_swim = bool(swim) or "aquatic" in tags
        can_fly = bool(fly)
        water = ("open_sea", "deep_sea", "reef")
        if not can_swim and not can_fly:
            for p in water:
                W[p] *= 0.08
            W["ship_sea"] *= 0.35 if "human_npc" not in tags and "pirate" not in tags and "cult" not in tags else 1.0
        if "aquatic" in tags and (walk is not None and walk < 15):
            for p in list(W):
                if p not in ("open_sea", "deep_sea", "reef", "wreck", "sea_cave", "coast", "harbor", "riverside", "ship_sea"):
                    W[p] *= 0.15
        if "aquatic" in tags and "hell_fiend" not in tags:
            for p in water:
                W[p] = max(W[p], 0.0)
        # engine support share (attacks / multiattack that the engine runs itself)
        acts = [a for a in (m.get("actions") or []) if a.get("kind") in ("attack", "multiattack", "save")]
        sup = (sum(1 for a in acts if a.get("supported")) / len(acts)) if acts else 0.5
        out[name] = {"dup_of": None, "data_flag": (None if m.get("speed") else "no usable Speed in the stat block (intake OCR gap): add-combatant fails or the creature cannot move until fixed"), "cr": cr_val(m.get("cr")), "types": types_of(m)[0], "tags": tags, "printed": printed, "printed_src": src, "eco": eco,
                     "swim": bool(swim) or "aquatic" in tags, "fly": bool(fly), "burrow": bool(sp.get("burrow")), "support": round(sup, 2),
                     "places": {p: round(w, 2) for p, w in sorted(W.items()) if w >= 0.05}, "source": m.get("source")}
    seen = {}
    for name in sorted(out, key=lambda n: (out[n]["source"] == "open5e-srd", n)):
        k = re.sub(r"[^a-z0-9]+", "", name.lower())
        if k in seen:
            out[name]["dup_of"] = seen[k]
        else:
            seen[k] = name
    return out


# ----------------------------------------------------------------------------- scoring core (also imported by environment.py)
def crfit(cr, level, cfg, theme=0.0):
    ideal_hi = cfg["ideal_hi_factor"] * level
    cap = math.floor(cfg["cap_factor"] * level)
    if cr <= ideal_hi:
        f = 1.0 if cr >= level * cfg["mook_below_factor"] else cfg["mook_fit"]
    elif cr <= cap:
        span = max(1e-9, cap - ideal_hi)
        f = 1.0 - (1.0 - cfg["over_ideal_floor"]) * (cr - ideal_hi) / span
    else:
        f = max(0.0, cfg["over_ideal_floor"] - cfg["over_cap_step"] * (cr - cap))
    if cr > cap and theme >= cfg["showcase_theme"]:
        f = max(f, cfg["showcase_floor"])
    return f


def tier_of(score, thr):
    for t in ("S", "A", "B", "C"):
        if score >= thr[t]:
            return t
    return "F"


def theme_of(prof, tags, types, banned_active=True):
    th = prof["themes"]
    hits = [(th[t], t) for t in tags if t in th]
    if hits:
        v, tg = max(hits)
    else:
        base = max([prof["type_base"][t] for t in types if t in prof["type_base"]] or [0.25]) if "type_base" in prof else 0.25
        v, tg = base, "type:" + (types[0].lower() if types else "?")
    return v, tg


def loco_of(prof, f):
    lo = prof.get("loco") or {}
    modes = [lo.get("land", 1.0)]
    if f["swim"]:
        modes.append(lo.get("swim", 1.0))
    if f["fly"]:
        modes.append(lo.get("fly", 1.0))
    if f["burrow"]:
        modes.append(lo.get("burrow", 1.0))
    return max(modes)


def env_fit(places_w, f_places):
    best = 0.0
    for p, w in places_w.items():
        best = max(best, w * f_places.get(p, 0.0))
    return best


def relevance(prof, f, places_w, bonus, wts=(0.42, 0.46, 0.12)):
    """-> (rel 0-100+, parts dict).  places_w is the world place set (tier table) or {environment: 1.0} (pool, environment-specific)."""
    env = env_fit(places_w, f["places"])
    theme, tg = theme_of(prof, f["tags"], f["types"])
    loco = loco_of(prof, f)
    sup = 0.88 + 0.12 * f["support"]
    rel = 100 * (wts[0] * env + wts[1] * theme + wts[2] * loco) * sup
    banned = [t for t in prof.get("ban_tags", []) if t in f["tags"]]
    return rel, {"env": round(env, 3), "theme": round(theme, 3), "theme_tag": tg, "loco": round(loco, 2), "support": round(sup, 3), "banned": banned}


def pack_use(prof, D):
    """{canonical name: 'used'|'mentioned'} from the files named in the profile's `sources` (structured monster refs = used; Title-case name in the text = mentioned)."""
    names = {norm(n): n for n in D["mon"] if not n.startswith("_")}
    aliases = {}
    try:
        aliases = {norm(k): v for k, v in jload(os.path.join(TABLES, "monster_aliases.json")).get("aliases", {}).items()}
    except Exception:
        pass

    def canon(s):
        k = norm(s)
        if k in names:
            return names[k]
        a = aliases.get(k)
        return a if a in D["mon"] else None
    used, ment = set(), set()
    text = []
    KEYS = ("monster", "stat_block", "base", "fallback", "minion_of", "statblock", "creature")

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in KEYS and isinstance(v, str):
                    c = canon(v)
                    if c:
                        used.add(c)
                if k == "custom_monsters" and isinstance(v, dict):
                    for kk in v:
                        c = canon(kk)
                        if c:
                            used.add(c)
                if k == "name" and "creature_type" in o and isinstance(v, str):
                    c = canon(v)
                    if c:
                        used.add(c)
                walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)
    for rel in prof.get("sources", []):
        p = os.path.join(HERE, rel)
        if not os.path.exists(p):
            continue
        try:
            raw = open(p, encoding="utf8").read()
        except Exception:
            continue
        text.append(raw)
        if p.endswith(".json"):
            try:
                walk(json.loads(raw))
            except Exception:
                pass
    blob = "\n".join(text)
    GENERIC = {"guard", "scout", "spy", "noble", "priest", "mage", "knight", "thug", "tough", "druid", "acolyte", "cat", "bat", "rat", "wolf", "commoner", "performer", "veteran", "gladiator", "assassin", "bandit", "cultist", "pirate", "zombie", "skeleton", "shadow", "ghost", "ogre", "crab", "imp", "harpy"}
    for n in D["mon"]:
        if n.startswith("_") or len(n) < 5 or n.lower() in GENERIC or n in used:
            continue
        if re.search(r"\b" + re.escape(n) + r"\b", blob):
            ment.add(n)
    out = {n: "mentioned" for n in ment}
    out.update({n: "used" for n in used})
    return out


def compute(D, F=None):
    F = F or features(D)
    T = D["prof"]
    thr = T["tiers"]["thresholds"]
    cfg = T["cr_fit"]
    worlds = {}
    for wid, prof in T["profiles"].items():
        prof = dict(prof)
        prof["themes"] = prof["themes"]
        prof["type_base"] = T["type_base"]
        use = pack_use(prof, D)
        hook_lift = any(prof.get("hooks", {}).get(h) for h in ("sea_hell",))
        rows = {}
        lv = prof["party_level"]
        for name, f in F.items():
            rel, parts = relevance(prof, f, prof["places"], 0)
            bonus = 0.0
            why = []
            for tg, pts in (prof.get("boost") or {}).items():
                if tg in f["tags"]:
                    bonus = max(bonus, pts)
                    why.append(f"+{pts} {tg}")
            u = use.get(name)
            if u == "used":
                bonus += 10
                why.append("+10 already in the pack")
            elif u == "mentioned":
                bonus += 4
                why.append("+4 named in pack text")
            rel_b = rel + bonus
            ban = parts["banned"] and name not in prof.get("ban_exempt_names", [])
            if ban:
                rel_b = min(rel_b, 24.0 if hook_lift else 10.0)
            if parts["env"] < 0.12:
                rel_b *= 0.45
                why.append("place mismatch")
            th = parts["theme"]
            sc_cur = rel_b * crfit(f["cr"], lv["current"], cfg, th)
            sc_str = rel_b * crfit(f["cr"], lv["stretch"], cfg, th)
            reason = f"{parts['theme_tag']} {parts['theme']:g}; place {parts['env']:g}"
            if parts["banned"] and ban:
                reason = f"banned here ({','.join(parts['banned'])}); " + reason
            if f["cr"] > cfg["cap_factor"] * lv["current"] and sc_cur >= thr["C"]:
                reason += f"; CR {f['cr']:g} is above the L{lv['current']} cap: set piece"
            if why:
                reason += "; " + ", ".join(why)
            mt = [t for t in f["tags"] if t in prof["themes"]][:5]
            rows[name] = {"tier": tier_of(sc_cur, thr), "tier_stretch": tier_of(sc_str, thr), "score": round(sc_cur, 1), "score_stretch": round(sc_str, 1),
                          "rel": round(rel_b, 1), "theme": parts["theme"], "env": parts["env"], "bonus": round(bonus, 1), "in_pack": u, "tags": mt, "reason": reason}
        worlds[wid] = {"label": prof["label"], "scopes": prof["scopes"], "party_level": lv, "default_environment": prof["default_environment"], "counts": counts(rows), "monsters": rows}
    return F, worlds


def counts(rows):
    c = {"current": collections.Counter(r["tier"] for r in rows.values()), "stretch": collections.Counter(r["tier_stretch"] for r in rows.values())}
    return {k: {t: v.get(t, 0) for t in TIER_ORDER} for k, v in c.items()}


# ----------------------------------------------------------------------------- output
def build_json(D, F, worlds):
    return {"_comment": "GENERATED by tier_monsters.py (deterministic). Do not hand-edit; change data/tables/world_profiles.json or environments.json and re-run `python3.11 tier_monsters.py --write`. Tiers are ADVISORY: no monster is deleted or hidden; F = rarely or never offered. Per world: tier = CURRENT party level band, tier_stretch = campaign growth band. `monsters` (top level) holds world-independent features used by environment.encounter_pool to re-tier per ENVIRONMENT.",
            "version": 1, "n_monsters": len(F), "thresholds": D["prof"]["tiers"]["thresholds"], "pool_weights": D["prof"]["tiers"]["pool_weights"], "cr_fit": D["prof"]["cr_fit"],
            "scope_map": D["prof"]["scope_map"], "features": F, "worlds": worlds}


def esc(s):
    return s.replace("|", "/")


def build_md(D, F, worlds):
    T = D["prof"]
    L = ["# Monster tiers by world (FB-156)", "", "Generated by `engine/tier_monsters.py` (deterministic; data in `data/tables/world_profiles.json`, `environments.json`; output `data/tables/monster_tiers.json`). **Tiers are advisory: no monster is deleted or hidden from any world. F means rarely or never offered.**", "",
         "- **S** = definitely try and incorporate. **A** = high quality. **B / C** = we will see. **F** = rarely or never offered here.",
         f"- {len(F)} monsters per world. Score = environment fit x theme fit x loco x engine support + bonuses, times a CR fit to the party level. Thresholds: S>=90, A>=72, B>=54, C>=34.",
         "- Two bands per world: **now** = the party level today (L5 unless stated), **stretch** = where the campaign grows to. A monster that is S in the stretch band but lower now is a set piece for later.", ""]
    L += ["## Counts per tier", "", "| world | band | S | A | B | C | F |", "|---|---|---:|---:|---:|---:|---:|"]
    for wid, w in worlds.items():
        lv = w["party_level"]
        for band, key in (("now L%d" % lv["current"], "current"), ("stretch L%d" % lv["stretch"], "stretch")):
            c = w["counts"][key]
            L.append(f"| `{wid}` | {band} | {c['S']} | {c['A']} | {c['B']} | {c['C']} | {c['F']} |")
    L.append("")
    for wid, w in worlds.items():
        prof = T["profiles"][wid]
        lv = w["party_level"]
        L += [f"## `{wid}`: {w['label']}", "", f"- Scopes / packs: {', '.join(prof['scopes']) or 'none'}. Default environment `{w['default_environment']}`. Party level now {lv['current']}, stretch {lv['stretch']} ({lv.get('note', '')}).", f"- Why: {prof['notes']}"]
        if prof.get("ban_tags"):
            L.append(f"- Banned here (capped to F): {', '.join(prof['ban_tags'])}. {prof['hooks'].get('note', '')}")
        L.append("")
        for band, key, tkey in (("S now", "tier", "S"), ("S in the stretch band but not S now (growth set pieces)", "grow", "S")):
            if key == "tier":
                rows = [(n, r) for n, r in w["monsters"].items() if r["tier"] == "S"]
            else:
                rows = [(n, r) for n, r in w["monsters"].items() if r["tier_stretch"] == "S" and r["tier"] != "S"]
            rows.sort(key=lambda x: (-x[1]["score" if key == "tier" else "score_stretch"], x[0]))
            L += [f"### {band} ({len(rows)})", ""]
            if rows:
                L += ["| monster | CR | now | stretch | pack | why |", "|---|---:|:-:|:-:|---|---|"]
                for n, r in rows:
                    L.append(f"| {n} | {F[n]['cr']:g} | {r['tier']} | {r['tier_stretch']} | {r['in_pack'] or ''} | {esc(r['reason'])} |")
            else:
                L.append("(none)")
            L.append("")
        a_rows = sorted([(n, r) for n, r in w["monsters"].items() if r["tier"] == "A"], key=lambda x: (-x[1]["score"], x[0]))
        L += [f"### A now ({len(a_rows)})", "", ", ".join(f"{n} (CR {F[n]['cr']:g})" for n, r in a_rows) or "(none)", ""]
        f_rows = sorted([n for n, r in w["monsters"].items() if r["tier"] == "F" and r["tier_stretch"] == "F"])
        L += [f"### F in both bands ({len(f_rows)}): rarely or never offered here", "", ", ".join(f_rows[:70]) + (f", and {len(f_rows) - 70} more (see monster_tiers.json)" if len(f_rows) > 70 else ""), ""]
    flagged = sorted(n for n, f in F.items() if f.get("data_flag"))
    L += ["## Notes", "",
          *( [f"- DATA DEFECT: {', '.join(flagged)} have no usable Speed in monsters_2024.json (intake OCR gaps: Kuo-toa has no Speed line, so `add-combatant` raises KeyError 'speed'; the others read 'tt.' for 'ft.' and parse to an empty speed, so they cannot move). Not changed here (no stat edits); fix the source blocks in mm2024_statblocks.md and rebuild."] if flagged else [] ),
          "- Creatures that exist only in a pack bestiary / data/custom_monsters.json (Amnizu, Baphomet, Zariel, Yeenoghu and the other book creatures of the Avernus pack) are not in monsters_2024.json and are not tiered here; they are set pieces and cast, not random pool entries.", "- The harbor-demo theme bans devils, demons and yugoloth (tag `hell_fiend`) unless a sea-hell hook is authored (`hooks.sea_hell`). The Sahuagin and gnolls are typed Fiend in the 2024 book but are NOT hell fiends here.",
          "- Dragonlance, Ravenloft and Vecna are empty scaffolds: their profiles come from the pack template and the setting's well-known shape, and are PROVISIONAL until book intake.",
          "- The environment tracker (`cli.py environment ...`) re-tiers these per place, so a sewer in Baldur's Gate and the Elturel wasteland offer different creatures from the same world profile.", ""]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--show")
    ap.add_argument("--explain", nargs=2)
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--bottom", type=int, default=20)
    ap.add_argument("--band", default="current", choices=["current", "stretch"])
    a = ap.parse_args(argv)
    D = load_all()
    F, worlds = compute(D)
    if a.write:
        os.makedirs(TABLES, exist_ok=True)
        with open(OUT_JSON, "w", encoding="utf8") as fh:
            json.dump(build_json(D, F, worlds), fh, ensure_ascii=False, separators=(",", ":"), sort_keys=False)
        with open(OUT_MD, "w", encoding="utf8") as fh:
            fh.write(build_md(D, F, worlds))
        print(f"wrote {OUT_JSON} ({os.path.getsize(OUT_JSON)//1024} KB) and {OUT_MD}")
        for wid, w in worlds.items():
            print(f"{wid:20} now {w['counts']['current']}  stretch {w['counts']['stretch']}")
    key = "score" if a.band == "current" else "score_stretch"
    if a.show:
        rows = sorted([kv for kv in worlds[a.show]["monsters"].items() if not F[kv[0]]["dup_of"]], key=lambda x: (-x[1][key], x[0]))
        print(f"== {a.show} top {a.limit} ({a.band})")
        for n, r in rows[:a.limit]:
            print(f"{r['tier' if a.band=='current' else 'tier_stretch']} {r[key]:5.1f} {n:32} CR {F[n]['cr']:>5g}  {r['reason']}")
        print(f"== bottom {a.bottom}")
        for n, r in (rows[-a.bottom:] if a.bottom else []):
            print(f"{r['tier' if a.band=='current' else 'tier_stretch']} {r[key]:5.1f} {n:32} CR {F[n]['cr']:>5g}  {r['reason']}")
    if a.explain:
        wid, n = a.explain
        print(json.dumps({"features": F[n], "row": worlds[wid]["monsters"][n]}, indent=1))


if __name__ == "__main__":
    main()
