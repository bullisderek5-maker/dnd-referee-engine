#!/usr/bin/env python3.11
"""companion_build.py (FB-48): builds a companion's PLAYER SHEET (same JSON shape as pcs/companion_l2.json) at any level 2-8 from a compact concept,
using the SRD 5.2.1 (2024) class tables.  Pure functions, no dice, no I/O except write_sheet().

Numbers verified 2026-11-02 against  the rules library 2024-09_FreeRules_03_character-classes.txt (Features tables, levels 1-8): proficiency bonus, spell slots, cantrips,
prepared spells, rages, rage damage, channel divinity, wild shape, favored enemy, martial arts die, focus points, sneak attack dice, subclass levels (all subclass at 3).
Species are LEGACY/homebrew flavor (the DM is DM of record); backgrounds are limited to the four in SRD 5.2.1 (Acolyte, Criminal, Sage, Soldier).
"""
import os, json

HIT_DIE = {"Barbarian": 12, "Cleric": 8, "Druid": 8, "Monk": 8, "Paladin": 10, "Ranger": 10, "Rogue": 8, "Wizard": 6}
PB = {1: 2, 2: 2, 3: 2, 4: 2, 5: 3, 6: 3, 7: 3, 8: 3}
FULL = {2: {1: 3}, 3: {1: 4, 2: 2}, 4: {1: 4, 2: 3}, 5: {1: 4, 2: 3, 3: 2}, 6: {1: 4, 2: 3, 3: 3}, 7: {1: 4, 2: 3, 3: 3, 4: 1}, 8: {1: 4, 2: 3, 3: 3, 4: 2}}
HALF = {2: {1: 2}, 3: {1: 3}, 4: {1: 3}, 5: {1: 4, 2: 2}, 6: {1: 4, 2: 2}, 7: {1: 4, 2: 3}, 8: {1: 4, 2: 3}}
PREP_FULL = {2: 5, 3: 6, 4: 7, 5: 9, 6: 10, 7: 11, 8: 12}
PREP_HALF = {2: 3, 3: 4, 4: 5, 5: 6, 6: 6, 7: 7, 8: 7}
CANTRIPS = {"Cleric": {2: 3, 3: 3, 4: 4, 5: 4, 6: 4, 7: 4, 8: 4}, "Druid": {2: 2, 3: 2, 4: 3, 5: 3, 6: 3, 7: 3, 8: 3}, "Wizard": {2: 3, 3: 3, 4: 4, 5: 4, 6: 4, 7: 4, 8: 4}}
CASTER = {"Cleric": ("full", "wis"), "Druid": ("full", "wis"), "Wizard": ("full", "int"), "Paladin": ("half", "cha"), "Ranger": ("half", "wis")}
RAGES = {1: 2, 2: 2, 3: 3, 4: 3, 5: 3, 6: 4, 7: 4, 8: 4}
MARTIAL = {1: "1d6", 2: "1d6", 3: "1d6", 4: "1d6", 5: "1d8", 6: "1d8", 7: "1d8", 8: "1d8"}

FEATURES = {   # class -> level -> [feature names] (SRD 5.2.1 Features tables, levels 1-8; subclass features added from SUB)
    "Barbarian": {1: ["Rage", "Unarmored Defense", "Weapon Mastery"], 2: ["Danger Sense", "Reckless Attack"], 3: ["Barbarian Subclass", "Primal Knowledge"], 4: ["Ability Score Improvement"], 5: ["Extra Attack", "Fast Movement"], 6: ["Subclass feature"], 7: ["Feral Instinct", "Instinctive Pounce"], 8: ["Ability Score Improvement"]},
    "Cleric": {1: ["Spellcasting", "Divine Order"], 2: ["Channel Divinity"], 3: ["Cleric Subclass"], 4: ["Ability Score Improvement"], 5: ["Sear Undead"], 6: ["Subclass feature"], 7: ["Blessed Strikes"], 8: ["Ability Score Improvement"]},
    "Druid": {1: ["Spellcasting", "Druidic", "Primal Order"], 2: ["Wild Shape", "Wild Companion"], 3: ["Druid Subclass"], 4: ["Ability Score Improvement"], 5: ["Wild Resurgence"], 6: ["Subclass feature"], 7: ["Elemental Fury"], 8: ["Ability Score Improvement"]},
    "Monk": {1: ["Martial Arts", "Unarmored Defense"], 2: ["Monk's Focus", "Unarmored Movement", "Uncanny Metabolism"], 3: ["Deflect Attacks", "Monk Subclass"], 4: ["Ability Score Improvement", "Slow Fall"], 5: ["Extra Attack", "Stunning Strike"], 6: ["Empowered Strikes", "Subclass feature"], 7: ["Evasion"], 8: ["Ability Score Improvement"]},
    "Paladin": {1: ["Lay On Hands", "Spellcasting", "Weapon Mastery"], 2: ["Fighting Style", "Paladin's Smite"], 3: ["Channel Divinity", "Paladin Subclass"], 4: ["Ability Score Improvement"], 5: ["Extra Attack", "Faithful Steed"], 6: ["Aura of Protection"], 7: ["Subclass feature"], 8: ["Ability Score Improvement"]},
    "Ranger": {1: ["Spellcasting", "Favored Enemy", "Weapon Mastery"], 2: ["Deft Explorer", "Fighting Style"], 3: ["Ranger Subclass"], 4: ["Ability Score Improvement"], 5: ["Extra Attack"], 6: ["Roving"], 7: ["Subclass feature"], 8: ["Ability Score Improvement"]},
    "Rogue": {1: ["Expertise", "Sneak Attack", "Thieves' Cant", "Weapon Mastery"], 2: ["Cunning Action"], 3: ["Rogue Subclass", "Steady Aim"], 4: ["Ability Score Improvement"], 5: ["Cunning Strike", "Uncanny Dodge"], 6: ["Expertise"], 7: ["Evasion", "Reliable Talent"], 8: ["Ability Score Improvement"]},
    "Wizard": {1: ["Spellcasting", "Ritual Adept", "Arcane Recovery"], 2: ["Scholar"], 3: ["Wizard Subclass"], 4: ["Ability Score Improvement"], 5: ["Memorize Spell"], 6: ["Subclass feature"], 7: [], 8: ["Ability Score Improvement"]},
}
SUB = {  # subclass -> level -> features (SRD 5.2.1)
    "Path of the Berserker": {3: ["Frenzy"], 6: ["Mindless Rage"]},
    "Life Domain": {3: ["Disciple of Life", "Life Domain Spells (Aid, Bless, Cure Wounds, Lesser Restoration always prepared)", "Preserve Life"], 5: ["Life Domain Spells (Beacon of Hope, Revivify)"], 6: ["Blessed Healer"]},
    "Circle of the Land": {3: ["Circle of the Land Spells", "Land's Aid"], 6: ["Natural Recovery"]},
    "Warrior of the Open Hand": {3: ["Open Hand Technique"], 6: ["Wholeness of Body"]},
    "Oath of Devotion": {3: ["Oath of Devotion Spells (Protection from Evil and Good, Shield of Faith)", "Sacred Weapon"], 5: ["Oath Spells (Aid, Zone of Truth)"], 7: ["Aura of Devotion"]},
    "Hunter": {3: ["Hunter's Lore", "Hunter's Prey"], 7: ["Defensive Tactics"]},
    "Thief": {3: ["Fast Hands", "Second-Story Work"]},
    "Evoker": {3: ["Evocation Savant", "Potent Cantrip"], 6: ["Sculpt Spells"]},
}
SKILL_ABILITY = {"athletics": "str", "acrobatics": "dex", "sleight_of_hand": "dex", "stealth": "dex", "arcana": "int", "history": "int", "investigation": "int", "nature": "int", "religion": "int",
                 "animal_handling": "wis", "insight": "wis", "medicine": "wis", "perception": "wis", "survival": "wis", "deception": "cha", "intimidation": "cha", "performance": "cha", "persuasion": "cha"}
ARMOR = {"none": (10, None), "leather": (11, None), "studded leather": (12, None), "hide": (12, 2), "chain shirt": (13, 2), "scale mail": (14, 2), "chain mail": (16, 0)}

SPELLS = {  # compact, SRD 5.2.1 verified names. kind: attack|save|heal|descriptive. dmg = base dice at slot/level
    "Sacred Flame": dict(type="save", ability="dex", damage="1d8", damage_type="radiant", slot=0, range=60, text="Cantrip. DEX save or 1d8 Radiant (2d8 at L5), no cover bonus. [SRD 5.2.1]"),
    "Guidance": dict(type="descriptive", slot=0, text="Cantrip, Concentration 1 min: one ability check gains +1d4. [SRD 5.2.1]"),
    "Spare the Dying": dict(type="descriptive", slot=0, text="Cantrip: stabilise a creature at 0 HP. [SRD 5.2.1]"),
    "Guiding Bolt": dict(type="attack", damage="4d6", damage_type="radiant", slot=1, range=120, text="Ranged spell attack 4d6 Radiant; next attack on target has Advantage. [SRD 5.2.1]"),
    "Bless": dict(type="descriptive", slot=1, concentration=True, text="Up to 3 creatures add 1d4 to attacks and saves, Concentration 1 min. [SRD 5.2.1]"),
    "Cure Wounds": dict(type="heal", slot=1, casting="action", dice="2d8", text="Touch: 2d8 + mod HP (2024). [SRD 5.2.1]"),
    "Healing Word": dict(type="heal", slot=1, casting="bonus action", dice="2d4", range=60, text="Bonus action, 60 ft: 2d4 + mod HP (2024). [SRD 5.2.1]"),
    "Shield of Faith": dict(type="descriptive", slot=1, concentration=True, text="+2 AC to one creature, Concentration 10 min. [SRD 5.2.1]"),
    "Shocking Grasp": dict(type="attack", damage="1d8", damage_type="lightning", slot=0, range=5, text="Cantrip, melee spell attack (Advantage vs metal armor): 1d8 Lightning, no reactions until its next turn. [SRD 5.2.1]"),
    "Ray of Frost": dict(type="attack", damage="1d8", damage_type="cold", slot=0, range=60, text="Cantrip: 1d8 Cold and Speed -10 ft until your next turn. [SRD 5.2.1]"),
    "Fire Bolt": dict(type="attack", damage="1d10", damage_type="fire", slot=0, range=120, text="Cantrip: 1d10 Fire (2d10 at L5). [SRD 5.2.1]"),
    "Mage Hand": dict(type="descriptive", slot=0, text="Cantrip. [SRD 5.2.1]"),
    "Magic Missile": dict(type="descriptive", slot=1, text="3 darts, 1d4+1 Force each, auto-hit, +1 dart per slot above 1. [SRD 5.2.1]"),
    "Shield": dict(type="descriptive", slot=1, casting="reaction", text="Reaction: +5 AC until your next turn, Magic Missile immunity. [SRD 5.2.1]"),
    "Thunderwave": dict(type="save", ability="con", damage="2d8", damage_type="thunder", half=True, slot=1, range=15, text="15-ft cube: CON save, 2d8 Thunder and pushed 10 ft; half and no push on success. [SRD 5.2.1]"),
    "Hunter's Mark": dict(type="descriptive", slot=1, concentration=True, text="Bonus action, Concentration 1 h: +1d6 Force on weapon hits against the marked target. Favored Enemy gives free casts. [SRD 5.2.1]"),
    "Fog Cloud": dict(type="descriptive", slot=1, concentration=True, text="20-ft-radius sphere of fog, heavily obscured, Concentration 1 h. [SRD 5.2.1]"),
    "Elementalism": dict(type="descriptive", slot=0, text="Cantrip: minor control of air, earth, fire or water (a wave of water, a splash). [SRD 5.2.1]"),
    "Create or Destroy Water": dict(type="descriptive", slot=1, text="Create up to 10 gallons of water or destroy a volume of it. [SRD 5.2.1]"),
    "Druidcraft": dict(type="descriptive", slot=0, text="Cantrip. [SRD 5.2.1]"),
    "Prestidigitation": dict(type="descriptive", slot=0, text="Cantrip. [SRD 5.2.1]"),
    "Detect Magic": dict(type="descriptive", slot=1, concentration=True, ritual=True, text="Ritual, Concentration 10 min: sense magic within 30 ft. [SRD 5.2.1]"),
    "Feather Fall": dict(type="descriptive", slot=1, casting="reaction", text="Reaction: up to 5 falling creatures descend slowly. [SRD 5.2.1]"),
}
DEFAULT_SPELL_TEXT = "SRD 5.2.1 spell; details via rules_lookup.py."


def mod(score):
    return (score - 10) // 2


def signed(n):
    return f"+{n}" if n >= 0 else str(n)


def abilities_at(c, level):
    ab = dict(c["abilities"])
    asi = list(c.get("asi") or [])
    n = 0
    for lv in (4, 8):
        if level >= lv:
            for a in (asi[n * 2:n * 2 + 2] or [c["primary"], c["primary"]]):
                ab[a] = min(20, ab[a] + 1)
            n += 1
    return ab


def hp_at(c, level, ab):
    d = HIT_DIE[c["class"]]
    cm = mod(ab["con"])
    return d + cm + (level - 1) * (d // 2 + 1 + cm) + (level if c.get("tough") else 0)


def ac_at(c, ab):
    a = c.get("armor", "none")
    if a == "barbarian":
        return 10 + mod(ab["dex"]) + mod(ab["con"]) + (2 if c.get("shield") else 0)
    if a == "monk":
        return 10 + mod(ab["dex"]) + mod(ab["wis"])
    base, cap = ARMOR[a]
    d = mod(ab["dex"])
    d = d if cap is None else min(d, cap)
    return base + d + (2 if c.get("shield") else 0) + int(c.get("ac_bonus", 0))


def skills_at(c, ab, level):
    pb = PB[level]
    out, prof, exp = {}, set(c.get("skills_prof", [])), set(c.get("expertise", [])) if level >= 1 else set()
    if c["class"] == "Rogue" and level >= 6:
        exp = set(c.get("expertise", [])) | set(c.get("expertise_6", []))
    for s, a in SKILL_ABILITY.items():
        out[s] = mod(ab[a]) + (pb * (2 if s in exp else 1) if s in prof else 0)
    return out, sorted(prof)


def weapons_at(c, ab, level):
    pb, out = PB[level], []
    for w in c.get("weapons", []):
        a = w.get("ability", "str")
        if a == "finesse":
            a = "dex" if mod(ab["dex"]) >= mod(ab["str"]) else "str"
        m = mod(ab[a])
        die = w["die"]
        if w.get("martial_arts"):
            die = MARTIAL[level]
        dmg = f"{die}{signed(m)}" if m else die
        s = f"{w['name']}|{signed(pb + m)}|{dmg} {w['type']}|{w.get('kind', 'melee')}"
        if w.get("range"):
            s += "|" + w["range"]
        out.append(s)
    return out


def resources_at(c, level):
    cls, r = c["class"], {"Hit Dice": level}
    ab = abilities_at(c, level)
    if cls == "Barbarian":
        r["Rage"] = RAGES[level]
    elif cls == "Cleric":
        r["Channel Divinity"] = 3 if level >= 6 else 2
        if c.get("subclass") == "Life Domain" and level >= 3:
            r["Preserve Life pool (HP)"] = 5 * level
    elif cls == "Druid":
        r["Wild Shape"] = 3 if level >= 6 else 2
    elif cls == "Monk":
        r["Focus Points"] = level if level >= 2 else 0
    elif cls == "Paladin":
        r["Lay On Hands pool (HP)"] = 5 * level
        if level >= 3:
            r["Channel Divinity"] = 2
    elif cls == "Ranger":
        r["Favored Enemy (free Hunter's Mark casts)"] = 3 if level >= 5 else 2
    elif cls == "Wizard":
        r["Arcane Recovery (slot levels)"] = (level + 1) // 2
    return r


def spells_at(c, ab, level):
    cls = c["class"]
    if cls not in CASTER:
        return {}, {}, None, None
    kind, key = CASTER[cls]
    slots = (FULL if kind == "full" else HALF).get(level, {})
    pb = PB[level]
    dc, atk = 8 + pb + mod(ab[key]), pb + mod(ab[key])
    names = list(c.get("cantrips", {}).get("2", []))
    for lv in range(3, level + 1):
        names += c.get("cantrips", {}).get(str(lv), [])
    for lv in range(2, level + 1):
        names += c.get("prepared", {}).get(str(lv), [])
    out = {}
    for n in names:
        t = dict(SPELLS.get(n, {"type": "descriptive", "slot": c.get("spell_levels", {}).get(n, 1), "text": DEFAULT_SPELL_TEXT}))
        if t["type"] == "save":
            t["dc"] = dc
        elif t["type"] == "attack":
            t["bonus"] = atk
        elif t["type"] == "heal" and t.get("dice"):
            t["dice"] = f"{t['dice']}{signed(mod(ab[key]))}"
        out[n] = t
    return out, {str(k): v for k, v in slots.items()}, dc, atk


def features_at(c, level):
    f = []
    for lv in range(1, level + 1):
        f += [f"{x} (L{lv})" for x in FEATURES[c["class"]].get(lv, []) if x not in ("Subclass feature", "Barbarian Subclass", "Cleric Subclass", "Druid Subclass", "Monk Subclass", "Paladin Subclass", "Ranger Subclass", "Rogue Subclass", "Wizard Subclass")]
        if lv >= 3:
            f += [f"{x} (L{lv}, {c['subclass']})" for x in SUB.get(c.get("subclass"), {}).get(lv, [])]
    return f


def build_sheet(c, level=2, status="DRAFT", player="the DM"):
    """Full sheet dict for companion concept c at `level` (2..8)."""
    level = max(2, min(8, int(level)))
    ab = abilities_at(c, level)
    sk, prof = skills_at(c, ab, level)
    sp, slots, dc, atk = spells_at(c, ab, level)
    attacks_n = 2 if level >= 5 and c["class"] in ("Barbarian", "Paladin", "Ranger", "Monk") else 1
    spd = dict(c.get("speeds", {"walk": 30}))
    if c["class"] == "Barbarian" and level >= 5:
        spd["walk"] = spd.get("walk", 30) + 10
    if c["class"] == "Monk" and level >= 2:
        spd["walk"] = spd.get("walk", 30) + (15 if level >= 6 else 10)
    if c["class"] == "Ranger" and level >= 6:
        spd["walk"] = spd.get("walk", 30) + 10
        spd["swim"] = max(spd.get("swim", 0), spd["walk"]); spd["climb"] = spd["walk"]
    percep = 10 + sk["perception"]
    sheet = {
        "_comment": f"COMPANION {status} (FB-48), built {c.get('built', '2026-11-02')} by companion_build.py from SRD 5.2.1 Features tables (levels 1-8, verified). Name, species and everything below is PROVISIONAL until the DM approves. the DM is DM of record.",
        "name": c["name"], "player": player, "status": f"{status}; provisional name; promoted only through `companion promote`",
        "species": c["species"], "class": c["class"], "subclass": c["subclass"] if level >= 3 else f"none at L{level} (subclass at level 3). PLAN: {c['subclass']}",
        "background": c["background"], "alignment": c["alignment"], "level": level, "xp": {2: 300, 3: 900, 4: 2700, 5: 6500, 6: 14000, 7: 23000, 8: 34000}[level],
        "abilities": ab, "saves_prof": c["saves_prof"], "ac": ac_at(c, ab), "ac_note": c.get("ac_note", ""),
        "hp": hp_at(c, level, ab), "hit_dice": f"{level}d{HIT_DIE[c['class']]} (L1 max + avg; Con {signed(mod(ab['con']))})",
        "speed": spd.get("walk", 30), "speeds": spd, "senses": c.get("senses", "") + (f"; passive Perception {percep}" if c.get("senses") else f"passive Perception {percep}"),
        "initiative_bonus": mod(ab["dex"]), "crit_min": 20, "attacks_per_action": attacks_n,
        "attacks": weapons_at(c, ab, level), "resistances": list(c.get("resistances", [])), "resources": resources_at(c, level), "slots": slots,
        "skills": sk, "skills_prof": prof, "features": features_at(c, level), "equipment": c.get("equipment", []),
        "notes": list(c.get("sheet_notes", [])),
        "build_notes": c.get("build_notes", ""),
        "provenance": {"builder": "companion_build.py (Claude, FB-48)", "verified": "2026-11-02 SRD 5.2.1 Features tables L1-8 via  the rules library; species traits legacy/homebrew UNVERIFIED in library", "dm_note": "player-facing sheet; DM-only material lives in companions.json"},
    }
    if dc is not None:
        sheet["spell_dc"], sheet["spell_attack"], sheet["spells"] = dc, atk, sp
    if c.get("water_bound"):
        sheet["water_bound"] = c["water_bound"]
    return sheet


def level_table(c, lo=3, hi=8):
    """Companion level table L3-L8 in the the hero format: only the fields that change, plus features gained and a build note."""
    out, prev = {}, build_sheet(c, lo - 1)
    for lv in range(lo, hi + 1):
        s = build_sheet(c, lv)
        row = {"level": lv, "hp": s["hp"], "ac": s["ac"], "xp": s["xp"], "abilities": s["abilities"], "slots": s["slots"], "resources": s["resources"], "attacks": s["attacks"],
               "attacks_per_action": s["attacks_per_action"], "skills": s["skills"], "features_gained": [f for f in s["features"] if f not in prev["features"]],
               "build_note": "PROJECTION from SRD 5.2.1 Features tables; ASI at 4 and 8 defaulted to the primary ability, subclass at 3; the DM/the co-DM-style choices (spells, feats, invocations) override."}
        if "spell_dc" in s:
            row.update(spell_dc=s["spell_dc"], spell_attack=s["spell_attack"], spells=s["spells"])
        if s["speeds"] != prev["speeds"]:
            row["speeds"] = s["speeds"]
        out[str(lv)] = row
        prev = s
    return out


def write_sheet(c, level, path, status="DRAFT", with_table=True, player="the DM"):
    s = build_sheet(c, level, status=status, player=player)
    if with_table:
        s["level_table"] = level_table(c, level + 1 if level < 8 else 8, 8) if level < 8 else {}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(s, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return s
