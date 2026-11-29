#!/usr/bin/env python3.11
"""monsters.py: load/validate creature stat blocks into JSON and validate the math.

Bundled source: the CC-BY 4.0 SRD creature set in data/open5e/ (converted by data/open5e/raw/open5e_import.py).
No copyrighted rulebook text ships with this engine. To merge in your OWN stat-block text (if you own the
books), set env DND_RULES_SRC to a directory of stat-block text files; those sources win over the SRD fallback.

Usage:
    python3.11 monsters.py --build                 # parse -> data/monsters_2024.json, print validation report
    python3.11 monsters.py --show "Kobold" # print parsed JSON
    python3.11 monsters.py --find goblin
    python3.11 monsters.py --validate
"""
import os, re, sys, json, math, argparse
import dice
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
# OPTIONAL extra stat-block text sources, OFF by default. The bundled, shippable monster data is the
# CC-BY 4.0 SRD set in data/open5e/. If you own the rulebooks, point DND_RULES_SRC at a directory of your
# own stat-block text files (one per source) and they will be merged in (earlier/own sources win).
# No copyrighted book text is bundled with this engine.
RULES = os.environ.get("DND_RULES_SRC", "")
SOURCES = []
if RULES and os.path.isdir(RULES):
    SOURCES = [
        ("free2024", os.path.join(RULES, "free_rules_2024", "creature-stat-blocks.txt")),
        ("srd521", os.path.join(RULES, "SRD_5.2.1.txt")),
        ("book", os.path.join(RULES, "book_statblocks.md")),
    ]
OUT = os.path.join(HERE, "data", "monsters_2024.json")
OPEN5E_DIR = os.path.join(HERE, "data", "open5e")

CONDITIONS = {"blinded", "charmed", "deafened", "exhaustion", "frightened", "grappled", "incapacitated", "invisible",
              "paralyzed", "petrified", "poisoned", "prone", "restrained", "stunned", "unconscious"}
DAMAGE_TYPES = {"acid", "bludgeoning", "cold", "fire", "force", "lightning", "necrotic", "piercing", "poison",
                "psychic", "radiant", "slashing", "thunder"}
ABIL = ["str", "dex", "con", "int", "wis", "cha"]
ABIL_FULL = {"strength": "str", "dexterity": "dex", "constitution": "con", "intelligence": "int", "wisdom": "wis", "charisma": "cha"}
CR_XP = {"0": 10, "1/8": 25, "1/4": 50, "1/2": 100, "1": 200, "2": 450, "3": 700, "4": 1100, "5": 1800, "6": 2300, "7": 2900,
         "8": 3900, "9": 5000, "10": 5900, "11": 7200, "12": 8400, "13": 10000, "14": 11500, "15": 13000, "16": 15000,
         "17": 18000, "18": 20000, "19": 22000, "20": 25000, "21": 33000, "22": 41000, "23": 50000, "24": 62000,
         "25": 75000, "26": 90000, "27": 105000, "28": 120000, "29": 135000, "30": 155000}
NUMWORD = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def norm(s):
    return s.replace("−", "-").replace("–", "-").replace("’", "'").replace(" ", " ")


def cr_value(cr):
    return float(Fraction(cr))


def pb_for_cr(cr):
    v = cr_value(cr)
    return 2 if v < 5 else 3 if v < 9 else 4 if v < 13 else 5 if v < 17 else 6 if v < 21 else 7 if v < 25 else 8 if v < 29 else 9


def dice_avg(expr):
    """Average the way stat blocks print it (floor of the true mean)."""
    m = re.fullmatch(r"\s*(\d+)d(\d+)\s*(?:([+-])\s*(\d+))?\s*", norm(expr))
    if not m:
        return None
    n, s = int(m.group(1)), int(m.group(2))
    mod = int(m.group(4) or 0) * (-1 if m.group(3) == "-" else 1)
    return math.floor(n * (s + 1) / 2 + mod)


def clean_dice(expr):
    return norm(expr).replace(" ", "")


# ---------------------------------------------------------------- block extraction
def extract_blocks(path):
    """Yield (name, heading_level, cleaned_lines). A block = a heading directly followed by a type line then an AC line."""
    L = open(path, encoding="utf8", errors="ignore").read().split("\n")
    heads = [i for i, l in enumerate(L) if re.match(r"^#{3,5}\s+\S", l)]
    for k, i in enumerate(heads):
        j = heads[k + 1] if k + 1 < len(heads) else len(L)
        seg = L[i:j]
        name = re.sub(r"^#+\s+", "", seg[0]).strip()
        body = []
        for x in seg[1:]:
            x = x.strip()
            if x:
                body.append(x)
        if len(body) < 3:
            continue
        # type line, AC line (skip stray lines such as descriptions)
        ac_idx = next((n for n, x in enumerate(body[:6]) if re.match(r"^AC\s+\d+", x)), None)
        if ac_idx is None or ac_idx < 1:
            continue
        yield name, body[ac_idx - 1], body[ac_idx:]


def parse_abilities(lines):
    """Ability table rows: '| Str' '| 7' '| −2' '| −2' ... Returns ({abil: {score,mod,save}}, remaining_lines)."""
    vals, rest = [], []
    for x in lines:
        if x.startswith("|"):
            t = norm(x.lstrip("|").strip())
            if t not in ("Ability", "Score", "Mod", "Save", ""):
                vals.append(t)
        elif x.strip() in ("Ability", "Score", "Mod", "Save"):
            continue
        else:
            rest.append(x)
    ab = {}
    for k in range(0, len(vals) - 3, 4):
        key = vals[k][:3].lower()
        if key in ABIL:
            try:
                ab[key] = {"score": int(vals[k + 1]), "mod": int(vals[k + 2].replace("+", "")), "save": int(vals[k + 3].replace("+", ""))}
            except ValueError:
                pass
    # Single-line form used by blocks.txt: "Str 7 (-2) sv -2  Dex ..."
    if len(ab) < 6:
        for x in rest:
            for m in re.finditer(r"(Str|Dex|Con|Int|Wis|Cha)\s+(\d+)\s+\(([+-]?\d+)\)\s+sv\s+([+-]?\d+)", norm(x)):
                ab[m.group(1).lower()] = {"score": int(m.group(2)), "mod": int(m.group(3)), "save": int(m.group(4))}
    return ab, rest


SECTION_RE = re.compile(r"^(Traits|Actions|Bonus Actions|Reactions|Legendary Actions)$")
ENTRY_RE = re.compile(r"^([A-Z][A-Za-z' /\-]{1,48}?(?:\s*\([^)]*\))?)\.\s+(.*)$")


def split_entries(lines):
    ents, cur = [], None
    for x in lines:
        m = ENTRY_RE.match(x)
        if m and not x.startswith(("At Will", "1/Day", "2/Day", "3/Day")):
            cur = {"name": m.group(1).strip(), "text": m.group(2).strip()}
            ents.append(cur)
        elif cur is not None:
            cur["text"] += "\n" + x
        else:
            ents.append({"name": "?", "text": x})
    return ents


def parse_damage(text):
    """All 'N (dice) Type damage' fragments in order, with the clause that follows (for conditions)."""
    out = []
    for m in re.finditer(r"(\d+)(?:\s*\(([^)]+)\))?\s+([A-Z][a-z]+)\s+damage", norm(text)):
        typ = m.group(3).lower()
        if typ not in DAMAGE_TYPES:
            continue
        pre = norm(text)[max(0, m.start() - 4):m.start()]
        tail = norm(text)[m.end():m.end() + 90]
        cond = None
        cm = re.match(r"\s*(if [^.,—]*)", tail)
        if cm:
            cond = cm.group(1).strip()
        out.append({"avg": int(m.group(1)), "dice": clean_dice(m.group(2)) if m.group(2) else None, "type": typ,
                    "cond": cond, "alt": pre.strip().endswith("or")})
    return out


def parse_action(ent, section):
    name, text = ent["name"], ent["text"]
    t = norm(text)
    rec = {"name": re.sub(r"\s*\(.*\)$", "", name), "raw_name": name, "section": section, "text": text, "kind": "other", "supported": False}
    rc = re.search(r"\(Recharge (\d)(?:-(\d))?\)", norm(name))
    if rc:
        rec["recharge"] = [int(rc.group(1)), int(rc.group(2) or 6)] if rc.group(2) else [int(rc.group(1)), 6]
    per_day = re.search(r"\((\d+)/Day\)", name)
    if per_day:
        rec["uses_per_day"] = int(per_day.group(1))
    m = re.match(r"(Melee or Ranged|Melee|Ranged) Attack Roll:\s*\+(\d+)(?:\s*\(([^)]*)\))?,\s*(.*?)\s*Hit:\s*(.*)$", t, re.S)
    if m:
        kind = {"Melee or Ranged": "melee_or_ranged", "Melee": "melee", "Ranged": "ranged"}[m.group(1)]
        geo = m.group(4)
        reach = re.search(r"reach (\d+) ft", geo)
        rng = re.search(r"range (\d+)/(\d+) ft", geo)
        hit = m.group(5)
        dmg = parse_damage(hit)
        riders = []
        for rm in re.finditer(r"If the target is (?:a )?(Medium|Large|Huge|Small) or smaller(?: creature)?, it has the (\w+) condition(?: \(escape DC (\d+)\))?", hit):
            riders.append({"if_size_le": rm.group(1), "condition": rm.group(2).lower(), "escape_dc": int(rm.group(3)) if rm.group(3) else None})
        rec.update(kind="attack", attack_kind=kind, bonus=int(m.group(2)), bonus_note=m.group(3),
                   reach=int(reach.group(1)) if reach else None,
                   range=[int(rng.group(1)), int(rng.group(2))] if rng else None, damage=dmg, on_hit_conditions=riders,
                   hit_text=hit, supported=bool(dmg))
        return rec
    m = re.match(r"(Strength|Dexterity|Constitution|Intelligence|Wisdom|Charisma) Saving Throw:\s*DC (\d+),\s*(.*?)\.\s*Failure:\s*(.*?)(?:\s*Success:\s*(.*))?$", t, re.S)
    if m:
        fail = m.group(4)
        succ = m.group(5) or ""
        rec.update(kind="save", save_ability=ABIL_FULL[m.group(1).lower()], dc=int(m.group(2)), area=m.group(3),
                   fail_damage=parse_damage(fail), fail_text=fail, success_text=succ,
                   half_on_success=bool(re.search(r"half damage", succ, re.I)),
                   supported=bool(parse_damage(fail)) and not re.search(r"condition|Grappled|Restrained|Prone|Poisoned|Stunned|Paralyzed|Frightened", fail))
        return rec
    if rec["name"].lower().startswith("multiattack"):
        rec["kind"] = "multiattack"
    return rec


def parse_multiattack(rec, attacks):
    """'makes two attacks, using Scimitar and Pistol in any combination' / 'makes two Rend attacks' / 'one X and one Y'."""
    t = norm(rec["text"])
    names = [a["name"] for a in attacks]
    m = re.search(r"makes (one|two|three|four|five|six) ", t)
    count = NUMWORD[m.group(1)] if m else None
    low = t.lower()
    mentioned = [n for n in names if n.lower() in low]
    res = {"raw": rec["text"], "parsed": False}
    if count and mentioned:
        mm = re.search(r"makes (?:one|two|three|four|five|six) (\w+) attacks", t)
        if mm and mm.group(1) in [n.lower() for n in names] + [n for n in names]:
            res.update(count=count, options=[n for n in names if n.lower() == mm.group(1).lower()] or mentioned, mode="repeat", parsed=True)
        elif "any combination" in low or " or " in low.split("using", 1)[-1] or "using" in low:
            res.update(count=count, options=mentioned, mode="any", parsed=True)
    elif count:
        cand = [n for n in names if n.lower() not in ("multiattack",)]
        melee = [a["name"] for a in attacks if a.get("attack_kind", "").startswith("melee")]
        if "melee attacks" in low and melee:
            res.update(count=count, options=melee[:1], mode="any", parsed=True)
    # "one with X and one with Y" sequential form
    seq = re.findall(r"(?:one|two) with (?:its |the )?([A-Z][A-Za-z ]+?)(?:[,.;]| and| or)", t)
    if seq and all(s.strip() in names for s in seq):
        res.update(sequence=[s.strip() for s in seq], parsed=True, mode="sequence")
    return res


def parse_block(name, type_line, lines, source):
    ab, rest = parse_abilities(lines)
    mon = {"name": name, "source": source, "type_line": type_line}
    tm = re.match(r"^(.*?)\s+(\w+(?: \w+)*?)(?: \(([^)]*)\))?,\s*(.*)$", norm(type_line))
    m2 = re.match(r"^(.*?)\s+((?:Swarm of Tiny )?[A-Z][a-z]+s?)(?:\s*\(([^)]*)\))?,\s*(.+)$", norm(type_line))
    sizes = ("Tiny", "Small", "Medium", "Large", "Huge", "Gargantuan")
    mon["size"] = next((s for s in sizes if type_line.startswith(s)), "Medium")
    mon["creature_type"] = type_line.split(",")[0]
    mon["alignment"] = type_line.split(",")[-1].strip()
    section, cur_lines = "header", {"Traits": [], "Actions": [], "Bonus Actions": [], "Reactions": [], "Legendary Actions": []}
    for x in rest:
        x = norm(x) if not SECTION_RE.match(x) else x
        m = re.match(r"^AC\s+(\d+)(?:\s+\(([^)]*)\))?\s+Initiative\s+([+-]?\d+)\s+\((\d+)\)", x)
        if m and section == "header":
            mon["ac"] = int(m.group(1)); mon["ac_note"] = m.group(2)
            mon["initiative_bonus"] = int(m.group(3)); mon["initiative_passive"] = int(m.group(4)); continue
        m = re.match(r"^HP\s+(\d+)\s+\((\d+)d(\d+)\s*(?:([+-])\s*(\d+))?\)", x)
        if m and section == "header":
            mon["hp"] = int(m.group(1))
            mon["hit_dice"] = {"n": int(m.group(2)), "sides": int(m.group(3)),
                               "mod": int(m.group(5) or 0) * (-1 if m.group(4) == "-" else 1)}
            continue
        m = re.match(r"^Speed\s+(.*)$", x)
        if m and section == "header":
            sp = {}
            for part in m.group(1).split(","):
                pm = re.match(r"\s*(?:(Walk|Burrow|Climb|Fly|Swim)\s+)?(\d+)\s*ft\.?(?:\s*\((hover)\))?", part, re.I)
                if pm:
                    sp[(pm.group(1) or "walk").lower()] = int(pm.group(2))
            mon["speed"] = sp; continue
        if SECTION_RE.match(x):
            section = x; continue
        if section == "header":
            for key, field in (("Skills", "skills"), ("Gear", "gear"), ("Senses", "senses"), ("Languages", "languages"),
                               ("Resistances", "resistances"), ("Vulnerabilities", "vulnerabilities"),
                               ("Immunities", "immunities")):
                if x.startswith(key + " "):
                    mon[field] = x[len(key) + 1:].strip(); break
            else:
                m = re.match(r"^CR\s+([\d/]+)\s+\(XP\s+([\d,]+)(?:;\s*PB\s+\+(\d+))?", x)
                if m:
                    mon["cr"] = m.group(1); mon["xp"] = int(m.group(2).replace(",", ""))
                    mon["pb"] = int(m.group(3)) if m.group(3) else pb_for_cr(m.group(1))
        else:
            cur_lines[section].append(x)
    mon["abilities"] = ab
    mon["skills_map"] = {}
    for sm in re.finditer(r"([A-Z][A-Za-z ]+?)\s+\+(\d+)", mon.get("skills", "") or ""):
        mon["skills_map"][sm.group(1).strip().lower()] = int(sm.group(2))
    sen = mon.get("senses", "") or ""
    pp = re.search(r"Passive Perception (\d+)", sen)
    mon["passive_perception"] = int(pp.group(1)) if pp else None
    mon["senses_map"] = {k.lower(): int(v) for k, v in re.findall(r"(Darkvision|Blindsight|Tremorsense|Truesight)\s+(\d+)", sen)}
    for fld, key in (("resistances", "damage_resistances"), ("vulnerabilities", "damage_vulnerabilities"), ("immunities", "damage_immunities")):
        dm, cm = [], []
        for part in re.split(r"[;,]", mon.get(fld, "") or ""):
            w = part.strip().lower()
            if not w:
                continue
            if w in CONDITIONS:
                cm.append(w)
            elif w.split()[0].strip(",") in DAMAGE_TYPES or w in DAMAGE_TYPES:
                dm.append(w)
            else:
                dm.append(w)
        mon[key] = dm
        if fld == "immunities":
            mon["condition_immunities"] = cm
    traits = [dict(e, section="Traits") for e in split_entries(cur_lines["Traits"])]
    mon["traits"] = [{"name": re.sub(r"\s*\(.*\)$", "", e["name"]), "raw_name": e["name"], "text": e["text"]} for e in traits]
    acts = [parse_action(e, "Actions") for e in split_entries(cur_lines["Actions"])]
    attacks = [a for a in acts if a["kind"] == "attack"]
    for a in acts:
        if a["kind"] == "multiattack":
            a["multiattack"] = parse_multiattack(a, attacks)
            a["supported"] = a["multiattack"]["parsed"]
    mon["actions"] = acts
    mon["bonus_actions"] = [parse_action(e, "Bonus Actions") for e in split_entries(cur_lines["Bonus Actions"])]
    mon["reactions"] = [parse_action(e, "Reactions") for e in split_entries(cur_lines["Reactions"])]
    mon["legendary_actions"] = [parse_action(e, "Legendary Actions") for e in split_entries(cur_lines["Legendary Actions"])]
    return mon


def build(paths=None, with_open5e=True):
    mons = {}
    for tag, path in (paths or SOURCES):
        if not os.path.exists(path):
            continue
        for name, tl, lines in extract_blocks(path):
            if name in mons:
                continue  # earlier source wins (free-rules first)
            try:
                m = parse_block(name, tl, lines, tag)
            except Exception as e:  # keep going; record the failure
                mons.setdefault("_parse_errors", {})[name] = repr(e)
                continue
            if "ac" in m and "hp" in m and "cr" in m:
                mons[name] = m
    if with_open5e:
        mons.update({k: v for k, v in load_open5e().items() if k not in mons})
    return mons


def load_open5e():
    """Open5e SRD monsters converted by open5e_import.py (CC-BY 4.0 SRD content); optional."""
    p = os.path.join(OPEN5E_DIR, "monsters_open5e_converted.json")
    if os.path.exists(p):
        try:
            return dice.read_json(p)
        except Exception:
            return {}
    return {}


# ---------------------------------------------------------------- validation
def validate(m):
    """Return list of problems (empty = dice math matches the printed numbers)."""
    errs = []
    hd = m.get("hit_dice")
    if hd:
        avg = math.floor(hd["n"] * (hd["sides"] + 1) / 2 + hd["mod"])
        if avg != m["hp"]:
            errs.append(f"HP {m['hp']} != hit dice avg {avg}")
    for k, v in m.get("abilities", {}).items():
        if v["mod"] != (v["score"] - 10) // 2:
            errs.append(f"{k} mod {v['mod']} != floor(({v['score']}-10)/2)")
    if len(m.get("abilities", {})) != 6:
        errs.append("ability table incomplete")
    if m.get("initiative_passive") is not None and m["initiative_passive"] != 10 + m["initiative_bonus"]:
        errs.append("initiative passive != 10+bonus")
    if m.get("xp") is not None and CR_XP.get(m["cr"]) != m["xp"]:
        errs.append(f"XP {m['xp']} != table {CR_XP.get(m['cr'])} for CR {m['cr']}")
    if m.get("pb") is not None and m["pb"] != pb_for_cr(m["cr"]):
        errs.append(f"PB {m['pb']} != {pb_for_cr(m['cr'])}")
    for a in m.get("actions", []) + m.get("bonus_actions", []) + m.get("reactions", []):
        for d in a.get("damage", []) or a.get("fail_damage", []) or []:
            if d["dice"]:
                av = dice_avg(d["dice"])
                if av is not None and av != d["avg"]:
                    errs.append(f"{a['name']}: damage {d['avg']} != {d['dice']} avg {av}")
        if a.get("kind") == "attack":
            mods = [v["mod"] for v in m["abilities"].values()]
            if (a["bonus"] - m["pb"]) not in mods and a["bonus"] not in mods:
                errs.append(f"{a['name']}: attack bonus +{a['bonus']} != PB+ability mod (PB {m['pb']}) [warn]")
    return errs


_DB = {}


def load(refresh=False):
    if not refresh and "db" in _DB:
        return _DB["db"]
    db = _load(refresh)
    _DB["db"] = db
    return db


def _load(refresh=False):
    if refresh or not os.path.exists(OUT):
        mons = build()
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        dice.write_json(OUT, mons)
    return dice.read_json(OUT)


def _custom_path():
    import dice
    return os.path.join(dice.data_dir(), "custom_monsters.json")


_CUST = {}


def set_custom(d):
    _CUST.clear()
    p = _custom_path()
    cur = dice.read_json(p) if os.path.exists(p) else {}
    cur.update(d)
    dice.write_json(p, cur)


def get_custom():
    p = _custom_path()
    key = (p, os.path.getmtime(p) if os.path.exists(p) else 0)
    if _CUST.get("key") != key:
        _CUST["key"] = key
        _CUST["val"] = dice.read_json(p) if os.path.exists(p) else {}
    return _CUST["val"]


def _aliases():
    try:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "tables", "monster_aliases.json")
        return {k.lower(): v for k, v in dice.read_json(p).get("aliases", {}).items()}
    except Exception:
        return {}


def get(name, db=None):
    cu = get_custom()
    if name in cu:
        return cu[name]
    db = db or load()
    if name in db:
        return db[name]
    low = {k.lower(): k for k in db if not k.startswith("_")}
    if name.lower() in low:
        return db[low[name.lower()]]
    hits = [k for k in low if name.lower() in k]
    if len(hits) == 1:
        return db[low[hits[0]]]
    al = _aliases().get(name.lower())                 # FB-156: a pack/book name that is the same creature under another printed name (never a duplicate block)
    if al and al in db:
        return db[al]
    raise KeyError(f"monster {name!r}: {'ambiguous: ' + ', '.join(sorted(low[h] for h in hits)[:8]) if hits else 'not found'}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true"); ap.add_argument("--show"); ap.add_argument("--find")
    ap.add_argument("--validate", action="store_true")
    a = ap.parse_args()
    if a.build or a.validate:
        _DB.clear(); db = load(refresh=True)
        bad = {k: validate(v) for k, v in db.items() if not k.startswith("_")}
        hard = {k: [e for e in v if "[warn]" not in e] for k, v in bad.items()}
        hard = {k: v for k, v in hard.items() if v}
        warn = sum(1 for v in bad.values() for e in v if "[warn]" in e)
        n = len([k for k in db if not k.startswith("_")])
        print(f"parsed {n} monsters; hard validation failures: {len(hard)}; soft warnings: {warn}")
        for k, v in list(hard.items())[:40]:
            print("  FAIL", k, v)
        if db.get("_parse_errors"):
            print("parse errors:", db["_parse_errors"])
    if a.show:
        print(json.dumps(get(a.show), indent=1, ensure_ascii=False))
    if a.find:
        for k, v in sorted(load().items()):
            if not k.startswith("_") and a.find.lower() in k.lower():
                print(f"  {k:36} CR {v['cr']:>4} HP {v['hp']:>4} AC {v['ac']:>2}  [{v['source']}]")


if __name__ == "__main__":
    main()
