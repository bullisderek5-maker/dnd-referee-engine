#!/usr/bin/env python3.11
"""pc_records.py: PC creature records GENERATED from each character's own data (so the printed sheet and the database cannot disagree).

Sources (read-only, nothing is executed or rewritten):
  promoted PCs   <players dir>/<player>/<name>_levels_data.json  +  <characters dir>/_build_<name>.py  (sheet values)
  play-test PCs  engine/pcs/*.json
Directories are configurable via env DND_CHAR_DIR / DND_PLAYERS_DIR (defaults under engine/pcs/).  The sample
sheet keys below are optional: if the files are absent the generator simply skips them.
The sheet builders are PARSED with ast (their V/WEAPONS/SPELLS/CHECK1 literals), never imported: importing would render the PDF.
`verify_against_sheet(record, sheet)` recomputes every printed number (AC, HP, PB, abilities, initiative, speed, saves, skills, passive,
weapon bonuses) from the record and returns the list of disagreements; activation refuses to start if it is not empty.
"""
import ast, copy, glob, json, os, re
import common, dice, creatures, moves

CHAR_DIR = os.environ.get("DND_CHAR_DIR", os.path.join(common.ENGINE_DIR, "pcs", "characters"))
PLAYERS_DIR = os.environ.get("DND_PLAYERS_DIR", os.path.join(common.ENGINE_DIR, "pcs", "players"))
SAMPLE_DIR = PLAYERS_DIR + "/sample_player/sample_hero"
SHEETS = {"sample_a": CHAR_DIR + "/_build_sample_a.py", "sample_b": CHAR_DIR + "/_build_sample_b.py", "sample_c": CHAR_DIR + "/_build_sample_c.py"}

ABIL = creatures.ABIL
FIELD = {"level": "Text11", "ac": "Text13", "hp": "Text16", "hd": "Text17", "pb": "Text19", "init": "Text26", "speed": "Text27", "size": "Text28", "passive": "Text29",
         "score": {"str": "Text64", "dex": "Text66", "con": "Text67", "int": "Text63", "wis": "Text65", "cha": "Text68"},
         "mod": {"str": "Text21", "dex": "Text22", "con": "Text24", "int": "Text20", "wis": "Text23", "cha": "Text25"},
         "save": {"str": "Text91", "dex": "Text87", "con": "Text86", "int": "Text69", "wis": "Text75", "cha": "Text81"},
         "skill": {"athletics": "Text92", "acrobatics": "Text88", "sleight_of_hand": "Text89", "stealth": "Text90", "arcana": "Text70", "history": "Text71",
                   "investigation": "Text72", "nature": "Text73", "religion": "Text74", "animal_handling": "Text76", "insight": "Text77", "medicine": "Text78",
                   "perception": "Text79", "survival": "Text80", "deception": "Text82", "intimidation": "Text83", "performance": "Text84", "persuasion": "Text85"},
         "spell_mod": "Text93", "spell_dc": "Text94", "spell_attack": "Text95"}
CHECKBOX = {"Check Box37": "save:str", "Check Box32": "save:con", "Check Box4": "save:int", "Check Box38": "skill:athletics", "Check Box24": "skill:survival",
            "Check Box34": "skill:acrobatics", "Check Box30": "skill:performance", "Check Box28": "skill:intimidation", "Check Box16": "skill:arcana",
            "Check Box19": "skill:investigation", "Check Box35": "skill:sleight_of_hand", "Check Box36": "skill:stealth", "Check Box31": "skill:perception",
            "Check Box13": "armor:light", "Check Box14": "armor:medium", "Check Box12": "armor:shields",
            "Check Box33": "save:dex", "Check Box18": "skill:religion", "Check Box23": "skill:insight", "Check Box25": "skill:medicine"}


def pb_for_level(level):
    return 2 + (level - 1) // 4


def ast_sheet(path):
    """Extract the literal assignments V, WEAPONS, SPELLS, CHECK1, SLOTS from a sheet-builder script WITHOUT running it."""
    tree = ast.parse(open(path, encoding="utf8").read())
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id in ("V", "WEAPONS", "SPELLS", "CHECK1", "SLOTS"):
            try:
                out[node.targets[0].id] = ast.literal_eval(node.value)
            except Exception:
                pass
    out["_path"] = path
    return out


def _int(s):
    return int(str(s).replace("+", "").replace("−", "-"))


def _abilities(scores, saves_prof, pb):
    ab = {}
    for a in ABIL:
        sc = int(scores[a]); m = creatures.mod(sc)
        ab[a] = {"score": sc, "mod": m, "save": m + (pb if a in saves_prof else 0)}
    return ab


def _skills(ab, prof, pb, expertise=()):
    out = {}
    for sk, a in creatures.SKILL_ABILITY.items():
        out[sk] = ab[a]["mod"] + (pb if sk in prof else 0) + (pb if sk in expertise else 0)
    return out


def _weapon_attack(wid, ab, pb, hand="melee", name=None, ability=None, extra_note=None):
    w = moves.weapon(wid)
    ability = ability or ("dex" if w["finesse"] and ab["dex"]["mod"] > ab["str"]["mod"] else "str")
    m = ab[ability]["mod"]
    dmg = f"{w['damage']}{m:+d}" if m else w["damage"]
    kind = "melee_or_ranged" if (w["thrown"] and "Melee" in w["category"]) else ("ranged" if "Ranged" in w["category"] else "melee")
    reach = None if kind == "ranged" else (10 if w["reach"] else 5)
    return {"name": name or w["name"], "kind": "attack", "attack_kind": kind, "bonus": m + pb, "reach": reach, "range": w["range"],
            "damage": [{"avg": None, "dice": dmg, "type": w["damage_type"], "cond": None, "alt": False}], "on_hit_conditions": [], "supported": True,
            "section": "Weapon", "text": f"{w['name']} {m + pb:+d} {dmg} {w['damage_type']}", "bonus_note": extra_note,
            "weapon": wid, "ability": ability, "heavy": w["heavy"], "light": w["light"], "thrown": w["thrown"], "mastery": w["mastery"], "two_handed": w["two_handed"]}


def _res(max_, recharge, **kw):
    return {"max": max_, "cur": max_, "recharge": recharge, **kw}


# ====================================================================== Sample A -- Fairy Barbarian 5, Path of the Giant
def sample_a(level=5):
    lv = json.load(open(SAMPLE_DIR + "/sample_a_levels_data.json", encoding="utf8"))
    sheet = ast_sheet(SHEETS["sample_a"])
    L = lv["levels"][str(level)]
    pb = L["proficiency_bonus"]
    scores = {k.lower(): v for k, v in lv["abilities"].items()}
    ab = _abilities(scores, {"str", "con"}, pb)
    prof = set()
    for box in sheet.get("CHECK1", []):
        t = CHECKBOX.get(box, "")
        if t.startswith("skill:"):
            prof.add(t[6:])
    skills = _skills(ab, prof, pb)
    walk = 30 + (10 if level >= 5 else 0)
    ac = 10 + ab["dex"]["mod"] + ab["con"]["mod"]
    rec = creatures.blank_record("sample_a", "Sample Barbarian", "pc")
    rec.update(player="sample", tier=None, source="sample_a_levels_data.json + _build_sample_a.py", module=SAMPLE_DIR + "/sample_a_levels_data.json",
               location=None, hydrated=True)
    rec["stats"] = {"abilities": ab, "ac": ac, "hp": {"max": L["hp_fixed_total"], "current": L["hp_fixed_total"], "temp": 0},
                    "speed": {"walk": walk, "fly": walk}, "size": "Small", "pb": pb, "level": level, "class": "Barbarian", "subclass": "Path of the Giant",
                    "species": "Fairy", "creature_type": "Fey", "initiative_bonus": ab["dex"]["mod"], "skills": skills,
                    "passive": {"perception": 10 + skills["perception"]}, "senses": {}, "hit_dice": {"die": 12, "max": level, "cur": level},
                    "damage_resistances": [], "damage_immunities": [], "damage_vulnerabilities": [], "condition_immunities": [],
                    "languages": ["Common", "Sylvan", "Giant"], "attacks_per_action": 2 if level >= 5 else 1, "alignment": lv["alignment"],
                    "rage_damage": L["rage_damage"], "skill_str_when_raging": ["acrobatics", "intimidation", "perception", "stealth", "survival"]}
    rec["attacks"] = [_weapon_attack("greatsword", ab, pb, extra_note="Heavy; Graze; reach 10 while Giant Stature"),
                      _weapon_attack("handaxe", ab, pb, extra_note="Light; Vex; thrown 20/60")]
    cha = ab["cha"]["mod"]
    rec["spell_dc"] = 8 + pb + cha
    rec["spell_attack"] = pb + cha
    rec["spells"] = {"Faerie Fire": {"type": "feature", "engine": "faerie_fire", "slot": 0, "uses": "Faerie Fire", "ability": "cha", "concentration": True},
                     "Enlarge/Reduce": {"type": "feature", "engine": "enlarge_reduce", "slot": 0, "uses": "Enlarge/Reduce", "ability": "cha", "concentration": True},
                     "Thaumaturgy": {"type": "feature", "engine": "thaumaturgy", "slot": 0, "ability": "wis"},
                     "Druidcraft": {"type": "feature", "engine": "druidcraft", "slot": 0, "ability": "wis"}}
    rec["slots"] = {}
    rec["resources"] = {"Rage": _res(L["rages"], "long", short_recover=1), "Faerie Fire": _res(1, "long"), "Enlarge/Reduce": _res(1, "long") if level >= 5 else _res(0, "long"),
                        "Hit Dice": _res(level, "long_half")}
    rec["features"] = ["rage", "reckless_attack", "danger_sense", "extra_attack", "fast_movement", "unarmored_defense_barb", "weapon_mastery_barb", "primal_knowledge",
                       "giants_power", "giants_havoc", "crushing_throw", "fairy_flight", "fairy_magic", "gwm_heavy", "gwm_hew", "musician_song"]
    rec["mastery"] = {"greatsword": "graze", "handaxe": "vex", "warhammer": "push"}
    rec["move_ids"] = rec["features"] + ["rage_extend", "attack", "weapon_greatsword", "weapon_handaxe", "mastery_graze", "mastery_vex", "mastery_push", "grapple", "shove", "dash",
                                         "disengage", "dodge", "help", "hide", "search", "opportunity_attack", "faerie_fire", "enlarge_reduce", "thaumaturgy", "druidcraft",
                                         "intimidation", "persuasion", "athletics", "stealth", "perception", "escape_grapple", "stand_up", "falling", "flying"]
    rec["armor"] = {"worn": None, "unarmored_defense": "barbarian", "shield": False}
    rec["mood"]["lean"] = 0
    rec["notes"] = ["sample table rulings: Fairy approved; Path of the Giant allowed; Fast Movement raises Fairy flight to 40 ft; "
                    "held weapon grows with Giant Stature; open air counts as room; 10-ft reach applies to all melee attacks and OAs; Thaumaturgy Booming Voice gives "
                    "Advantage on a Strength-based Intimidation check; Crushing Throw kept as written (Rage damage never added twice)."]
    rec["agenda"] = {"wants": "", "fears": "", "secret": "", "price": "", "current_plan": "", "attitude_to_party": "friendly"}
    return rec


# ====================================================================== Sample B -- Warforged Artificer 1
def sample_b(level=1):
    sheet = ast_sheet(SHEETS["sample_b"])
    V = sheet["V"]
    pb = _int(V["Text19"])
    scores = {a: _int(V[FIELD["score"][a]]) for a in ABIL}
    ab = _abilities(scores, {"con", "int"}, pb)
    prof = {CHECKBOX[b][6:] for b in sheet["CHECK1"] if CHECKBOX.get(b, "").startswith("skill:")}
    skills = _skills(ab, prof, pb)
    ac = 14 + min(ab["dex"]["mod"], 2) + 1            # Scale Mail 14 + DEX (cap 2) + Warforged Integrated Protection +1
    hp = 8 + ab["con"]["mod"]                           # d8 at level 1
    rec = creatures.blank_record("sample_b", "Sample Artificer", "pc")
    rec.update(player="sample", source="_build_sample_b.py", module=SHEETS["sample_b"], hydrated=True)
    rec["stats"] = {"abilities": ab, "ac": ac, "hp": {"max": hp, "current": hp, "temp": 0}, "speed": {"walk": 30}, "size": "Medium", "pb": pb, "level": level,
                    "class": "Artificer", "subclass": None, "species": "Warforged", "creature_type": "Construct", "initiative_bonus": ab["dex"]["mod"] + pb,
                    "skills": skills, "passive": {"perception": 10 + skills["perception"]}, "senses": {}, "hit_dice": {"die": 8, "max": level, "cur": level},
                    "damage_resistances": ["poison"], "damage_immunities": [], "damage_vulnerabilities": [], "condition_immunities": [],
                    "languages": ["Common", "Dwarvish", "Undercommon"], "attacks_per_action": 1, "alignment": "Neutral"}
    rec["attacks"] = [_weapon_attack("dagger", ab, pb, extra_note="Finesse, Light, Thrown 20/60; Nick")]
    rec["spell_dc"] = 8 + pb + ab["int"]["mod"]
    rec["spell_attack"] = pb + ab["int"]["mod"]
    rec["spells"] = {"Fire Bolt": {"type": "attack", "bonus": rec["spell_attack"], "damage": "1d10 fire", "range": 120, "slot": 0},
                     "Guidance": {"type": "feature", "engine": "guidance", "slot": 0, "concentration": True},
                     "Mending": {"type": "feature", "engine": "mending", "slot": 0},
                     "Grease": {"type": "feature", "engine": "grease", "slot": 1, "ability": "dex"},
                     "Faerie Fire": {"type": "feature", "engine": "faerie_fire", "slot": 1, "ability": "dex", "concentration": True}}
    rec["slots"] = {"1": 2}
    rec["slots_max"] = {"1": 2}
    rec["resources"] = {"Tinker's Magic": _res(max(1, ab["int"]["mod"]), "long"), "Hit Dice": _res(level, "long_half")}
    rec["features"] = ["tinkers_magic", "alert", "construct_resilience", "integrated_protection", "sentrys_rest", "tireless"]
    rec["move_ids"] = rec["features"] + ["attack", "weapon_dagger", "fire_bolt", "guidance", "mending", "grease", "faerie_fire", "dash", "disengage", "dodge", "help",
                                         "hide", "search", "opportunity_attack", "grapple", "shove", "mastery_nick", "investigation", "arcana", "stealth", "perception"]
    rec["armor"] = {"worn": "Scale Mail", "shield": False}
    rec["notes"] = ["house table rulings (2026-10-18): Fire Bolt point-blank has NO Disadvantage; Scale Mail gives NO Stealth Disadvantage; AC 17 flat."]
    rec["table_rulings"] = {"ranged_spell_in_melee_disadvantage": False}
    return rec


# ====================================================================== Sample C -- Owlin Warrior of Mercy Monk 5
def sample_c(level=5):
    sheet = ast_sheet(SHEETS["sample_c"])
    V = sheet["V"]
    pb = _int(V["Text19"])
    scores = {a: _int(V[FIELD["score"][a]]) for a in ABIL}
    saves = {CHECKBOX[b][5:] for b in sheet["CHECK1"] if CHECKBOX.get(b, "").startswith("save:")}
    ab = _abilities(scores, saves, pb)
    prof = {CHECKBOX[b][6:] for b in sheet["CHECK1"] if CHECKBOX.get(b, "").startswith("skill:")}
    skills = _skills(ab, prof, pb)
    hp = 10 + 7 * (level - 1)                                   # L1 8+CON 2 = 10; levels 2-5 average 5+2 = 7 each
    speed = 30 + 10 + 10                                         # base 30, Unarmored Movement +10 (L2-5), Speedy +10
    ac = 10 + ab["dex"]["mod"] + ab["wis"]["mod"]                # Monk Unarmored Defense
    rec = creatures.blank_record("sample_c", "Sample Monk", "pc")
    rec.update(player="sample", source="_build_sample_c.py", module=SHEETS["sample_c"], hydrated=True)
    rec["stats"] = {"abilities": ab, "ac": ac, "hp": {"max": hp, "current": hp, "temp": 0}, "speed": {"walk": speed, "fly": speed}, "size": "Medium", "pb": pb, "level": level,
                    "class": "Monk", "subclass": "Warrior of Mercy", "species": "Owlin", "creature_type": "Humanoid", "initiative_bonus": ab["dex"]["mod"], "skills": skills,
                    "passive": {"perception": 10 + skills["perception"]}, "senses": {"darkvision": 120}, "hit_dice": {"die": 8, "max": level, "cur": level},
                    "damage_resistances": [], "damage_immunities": [], "damage_vulnerabilities": [], "condition_immunities": [], "languages": ["Common", "Dwarvish", "Goblin"],
                    "attacks_per_action": 2 if level >= 5 else 1, "alignment": "", "martial_arts_die": 8}
    d, m = ab["dex"]["mod"], ab["dex"]["mod"]
    def mk(name, typ, kind, **kw):
        return {"name": name, "kind": "attack", "attack_kind": kind, "bonus": d + pb, "reach": 5, "range": kw.pop("range", None),
                "damage": [{"avg": None, "dice": f"1d8{d:+d}", "type": typ, "cond": None, "alt": False}], "on_hit_conditions": [], "supported": True, "section": "Weapon",
                "text": f"{name} {d + pb:+d} 1d8{d:+d} {typ}", "bonus_note": None, "ability": "dex", "heavy": False, "light": kw.pop("light", False), **kw}
    rec["attacks"] = [mk("Unarmed Strike", "bludgeoning", "melee", unarmed=True, monk_weapon=True),
                      mk("Spear", "piercing", "melee_or_ranged", weapon="spear", thrown=True, monk_weapon=True, range=[20, 60], mastery="sap"),
                      mk("Dagger", "piercing", "melee_or_ranged", weapon="dagger", thrown=True, monk_weapon=True, light=True, range=[20, 60], mastery="nick")]
    rec["spell_dc"] = 8 + pb + ab["wis"]["mod"]                  # Focus save DC (the sheet's 'spell save DC' box)
    rec["spells"], rec["slots"] = {}, {}
    rec["resources"] = {"Focus Points": _res(level, "short"), "Uncanny Metabolism": _res(1, "long"), "Hit Dice": _res(level, "long_half")}
    rec["features"] = ["martial_arts", "monks_focus", "flurry_of_blows", "patient_defense", "step_of_the_wind", "unarmored_movement", "uncanny_metabolism", "deflect_attacks", "slow_fall",
                       "extra_attack_monk", "stunning_strike", "hand_of_harm", "hand_of_healing", "tavern_brawler", "speedy", "owlin_flight", "silent_feathers", "unarmored_defense_monk"]
    rec["move_ids"] = rec["features"] + ["attack", "unarmed_strike", "unarmed_strike_pair", "weapon_spear", "weapon_dagger", "dash", "disengage", "dodge", "help", "hide", "search", "opportunity_attack",
                                          "grapple", "shove", "escape_grapple", "stand_up", "falling", "flying", "insight", "medicine", "acrobatics", "athletics", "stealth", "perception", "religion", "persuasion"]
    rec["armor"] = {"worn": None, "unarmored_defense": "monk", "shield": False}
    rec["mastery"] = {}
    rec["notes"] = ["Owlin (Strixhaven) and Warrior of Mercy (PHB 2024) are not in the local free-rules library: moves flagged unverified. Speedy: +10 ft walk and fly. No hover: Prone/Speed 0 in the air = fall."]
    return rec


# ====================================================================== play-test PCs (pcs/*.json) and character-module loader
def from_pc_json(path, level=None):
    import state as S
    d = S.apply_level(dice.read_json(path), level)
    pb = 2 + (d["level"] - 1) // 4
    ab = _abilities(d["abilities"], set(d.get("saves_prof", [])), pb)
    rec = creatures.blank_record(common.slug(d["name"].split()[0]), d["name"], "pc")
    rec.update(player=d.get("player"), source=os.path.relpath(path, common.ENGINE_DIR), hydrated=True, module=path)
    rec["stats"] = {"abilities": ab, "ac": d["ac"], "hp": {"max": d["hp"], "current": d["hp"], "temp": 0}, "speed": {"walk": d.get("speed", 30)}, "size": d.get("size", "Medium"),
                    "pb": pb, "level": d["level"], "class": d["class"], "subclass": d.get("subclass"), "species": d.get("species"), "creature_type": "Humanoid",
                    "initiative_bonus": d.get("initiative_bonus", ab["dex"]["mod"]), "skills": {**_skills(ab, set(), pb), **{k: int(v) for k, v in (d.get("skills") or {}).items()}}, "passive": {"perception": 10 + (d.get("skills") or {}).get("perception", ab["wis"]["mod"])},
                    "hit_dice": {"die": 8, "max": d["level"], "cur": d["level"]}, "damage_resistances": list(d.get("resistances", [])), "damage_immunities": [],
                    "damage_vulnerabilities": [], "condition_immunities": [], "attacks_per_action": d.get("attacks_per_action", 1), "crit_min": d.get("crit_min", 20)}
    rec["attacks"] = [S.parse_attack_spec(x) if isinstance(x, str) else x for x in d.get("attacks", [])]
    for k in ("spells", "slots", "spell_dc"):
        if k in d:
            rec[k] = copy.deepcopy(d[k])
    rec["resources"] = {k: _res(v, "long") for k, v in d.get("resources", {}).items()}
    rec["notes"] = list(d.get("notes", []))
    if d.get("mood_lean") is not None:
        rec["mood"]["lean"] = int(d["mood_lean"])
    class_extras(rec, d)
    return rec


def class_extras(rec, d):
    """SRD class features the legacy pcs/*.json blocks do not carry as data (Second Wind, Action Surge, Shield, Bless, Hunter's Mark). Counts from the SRD class tables."""
    lvl, cls = rec["stats"]["level"], rec["stats"]["class"]
    feats = []
    if cls == "Fighter":
        sw = 2 if lvl < 4 else 3 if lvl < 10 else 4
        rec["resources"]["Second Wind"] = _res(sw, "long", short_recover=1)
        if lvl >= 2:
            rec["resources"]["Action Surge"] = _res(1 if lvl < 17 else 2, "short")
        else:
            rec["resources"].pop("Action Surge", None)
        feats += ["second_wind"] + (["action_surge"] if lvl >= 2 else []) + (["extra_attack"] if lvl >= 5 else [])
    if cls == "Wizard":
        rec["spells"]["Shield"] = {"type": "feature", "engine": "shield", "slot": 1, "casting": "reaction"}
        feats += ["shield"]
    if cls == "Cleric":
        rec["spells"]["Bless"] = {"type": "feature", "engine": "bless", "slot": 1, "concentration": True}
        feats += ["bless"]
    if cls == "Ranger":
        rec["spells"]["Hunter's Mark"] = {"type": "feature", "engine": "hunters_mark", "slot": 1, "casting": "bonus", "concentration": True}
        feats += ["hunters_mark"]
    if cls == "Druid":
        # FB-55: Druid. Wild Shape regains 1 on a Short Rest, all on a Long Rest; forms are WATER-ONLY (sheet wild_shape); swim speed from the sheet's `speeds`.
        if "Wild Shape" in rec["resources"]:
            rec["resources"]["Wild Shape"] = _res(rec["resources"]["Wild Shape"]["max"], "long", short_recover=1)
        if rec["resources"].get("Hit Dice"):
            rec["resources"]["Hit Dice"] = _res(rec["resources"]["Hit Dice"]["max"], "long_half")
        rec["wild_shape"] = copy.deepcopy(d.get("wild_shape"))
        if d.get("speeds"):
            rec["stats"]["speed"] = dict(d["speeds"])
        rec["stats"]["languages"] = ["Common", "Elvish", "Aquan", "Druidic"]
        rec["stats"]["senses"] = {"darkvision": 60}
        rec["stats"]["spell_ability"] = "wis"
        feats += ["wild_shape"]
    if feats:
        rec["features"] = list(dict.fromkeys(rec.get("features", []) + feats))
        rec["move_ids"] = list(dict.fromkeys(rec.get("move_ids", []) + feats + ["attack", "dash", "disengage", "dodge", "help", "hide", "search", "grapple", "shove", "opportunity_attack"]))
    if rec.get("slots"):
        rec["slots_max"] = dict(rec["slots"])
    if "shield" in feats:
        rec["features"].append("shield_spell")
    return rec


def from_levels_module(path, level=None):
    """A promoted character data module: <id>_levels_data.json (same shape as sample_a_levels_data.json plus a `record_seed` block)."""
    m = json.load(open(path, encoding="utf8"))
    lvl = level or m["current_level"]
    L = m["levels"][str(lvl)]
    pb = L["proficiency_bonus"]
    scores = {k.lower(): v for k, v in m["abilities"].items()}
    seed = m["record_seed"]
    ab = _abilities(scores, set(seed.get("saves_prof", [])), pb)
    skills = _skills(ab, set(seed.get("skills", [])), pb)
    rec = creatures.blank_record(seed["id"], m["character"], "pc" if seed.get("as_pc", True) else "npc")
    rec.update(player=seed.get("player"), tier="T2", template=seed.get("template"), monster_key=None, hydrated=True, module=path, source="character data module")
    rec["stats"] = {"abilities": ab, "ac": seed["ac"], "hp": {"max": L["hp_fixed_total"], "current": L["hp_fixed_total"], "temp": 0}, "speed": dict(seed.get("speed", {"walk": 30})),
                    "size": seed.get("size", "Medium"), "pb": pb, "level": lvl, "class": m["cls"], "subclass": None, "species": m.get("species"), "creature_type": "Humanoid",
                    "initiative_bonus": ab["dex"]["mod"], "skills": skills, "passive": {"perception": 10 + skills["perception"]},
                    "hit_dice": {"die": seed["hit_die"], "max": lvl, "cur": lvl}, "damage_resistances": [], "damage_immunities": [], "damage_vulnerabilities": [],
                    "condition_immunities": [], "attacks_per_action": 2 if (lvl >= 5 and m["cls"] in ("Fighter", "Barbarian", "Paladin", "Ranger", "Monk")) else 1}
    rec["attacks"] = copy.deepcopy(seed["attacks"])
    for a in rec["attacks"]:
        a["bonus"] = max(ab["str"]["mod"], ab["dex"]["mod"]) + pb if a.get("weapon") else a["bonus"]
    rec["agenda"] = copy.deepcopy(seed.get("agenda", creatures.blank_agenda()))
    rec["mood"]["lean"] = seed.get("mood_lean", 0)
    rec["features"] = [f for lv_ in range(1, lvl + 1) for f in m["levels"][str(lv_)].get("feature_ids", [])]
    rec["resources"] = {"Hit Dice": _res(lvl, "long_half")}
    return rec


# ====================================================================== verification against the printed sheet
def verify_against_sheet(rec, sheet):
    """Recompute every printed number from the record. Returns a list of disagreement strings (empty = the sheet and the DB agree)."""
    V, probs = sheet["V"], []
    st = rec["stats"]

    def chk(label, key, want):
        got = V.get(key)
        if got is None or str(got).strip() in ("\u2014", "-", ""):
            return
        try:
            gv = _int(got)
        except ValueError:
            probs.append(f"{label}: sheet {got!r} unreadable"); return
        if gv != want:
            probs.append(f"{label}: sheet {got} != record {want}")
    chk("AC", FIELD["ac"], st["ac"]); chk("max HP", FIELD["hp"], st["hp"]["max"]); chk("proficiency bonus", FIELD["pb"], st["pb"]); chk("level", FIELD["level"], st["level"])
    chk("hit dice", FIELD["hd"], st["hit_dice"]["max"]); chk("initiative", FIELD["init"], st["initiative_bonus"]); chk("passive Perception", FIELD["passive"], st["passive"]["perception"])
    for a in ABIL:
        chk(f"{a.upper()} score", FIELD["score"][a], st["abilities"][a]["score"]); chk(f"{a.upper()} mod", FIELD["mod"][a], st["abilities"][a]["mod"])
        chk(f"{a.upper()} save", FIELD["save"][a], st["abilities"][a]["save"])
    for sk, key in FIELD["skill"].items():
        chk(f"skill {sk}", key, st["skills"][sk])
    sp = V.get(FIELD["speed"], "")
    nums = [int(x) for x in re.findall(r"\d+", sp)]
    if nums and nums[0] != st["speed"]["walk"]:
        probs.append(f"speed: sheet {sp!r} != record walk {st['speed']['walk']}")
    if "FLY" in sp.upper() and "fly" in st["speed"]:
        flyn = int(re.search(r"FLY\s*(\d+)", sp.upper()).group(1))
        if flyn != st["speed"]["fly"]:
            probs.append(f"fly speed: sheet {flyn} != record {st['speed']['fly']}")
    if rec.get("spell_dc") is not None and FIELD["spell_dc"] in V:
        chk("spell save DC", FIELD["spell_dc"], rec["spell_dc"]); chk("spell attack", FIELD["spell_attack"], rec["spell_attack"])
    blob = " ".join(str(v) for v in V.values())
    res_checks = {"Rage": r"(?:Rage (\d+)/day|#RAGE @B\n(\d+) per Long Rest)", "Focus Points": r"FOCUS POINTS \u00b7 (\d+)", "Tinker's Magic": r"(\d+) uses per Long Rest"}
    for rn, rx in res_checks.items():
        if rn in rec["resources"]:
            m_ = re.search(rx, blob)
            if m_:
                got = int(next(g for g in m_.groups() if g))
                if got != rec["resources"][rn]["max"]:
                    probs.append(f"resource {rn}: sheet {got} != record {rec['resources'][rn]['max']}")
            else:
                probs.append(f"resource {rn}: no counter found on the sheet")
    for w in sheet.get("WEAPONS", []):
        nm, bonus = w[0], w[1]
        match = [a for a in rec["attacks"] if a["name"].lower().split()[0] in nm.lower()]
        if match and re.match(r"^[+-]\d+$", str(bonus)) and _int(bonus) != match[0]["bonus"]:
            probs.append(f"weapon {nm}: sheet {bonus} != record {match[0]['bonus']:+d}")
        if match and w[2] and nm.startswith(match[0]["name"]):
            m_ = re.match(r"^(\d+d\d+)([+-]\d+)", w[2])
            if m_:
                rd = match[0]["damage"][0]["dice"]
                if rd != m_.group(1) + m_.group(2):
                    probs.append(f"weapon {nm}: sheet damage {w[2]!r} != record {rd}")
    return probs


def attack_text(rec, name, raging=False, gwm=False):
    """Printed-style damage text for an attack, e.g. '2d6+4 +2 rage +3 GWM'."""
    a = next(x for x in rec["attacks"] if x["name"].lower() == name.lower())
    t = a["damage"][0]["dice"]
    if raging:
        t += f" +{rec['stats'].get('rage_damage', 2)} rage"
    if gwm and a.get("heavy"):
        t += f" +{rec['stats']['pb']} GWM"
    return t


def _overlay_skills(rec, fn):
    """BUG-10: engine/pcs/<pc>_l5.json carries the authoritative skill table (the DM/the co-DM rulings win over the printed-sheet tick boxes)."""
    try:
        sk = dice.read_json(os.path.join(common.ENGINE_DIR, "pcs", fn)).get("skills")
    except Exception:
        sk = None
    if sk:
        rec["stats"]["skills"].update({k: int(v) for k, v in sk.items()})
        rec["stats"]["passive"]["perception"] = 10 + rec["stats"]["skills"]["perception"]
    return rec


def build(which, level=None):
    """which: sample_barbarian | sample_artificer | sample_monk | test_fighter[@5] | fighter@5 ... (the part after @ is the level)."""
    if "@" in which:
        which, _, lv = which.partition("@")
        level = int(lv)
    if which in ("sample_a", "sample_barbarian", "barbarian"):
        return sample_a(level or 5)
    if which in ("sample_b", "sample_artificer", "artificer"):
        return sample_b(level or 1)
    if which in ("sample_c", "sample_monk", "monk"):
        return sample_c(level or 5)
    if which.startswith("test_") or which in ("fighter", "wizard", "cleric", "ranger"):
        nm = which if which.startswith("test_") else "test_" + which
        return from_pc_json(os.path.join(common.ENGINE_DIR, "pcs", nm + ".json"), level)
    raise KeyError(f"no PC record generator for {which!r}: known sample_barbarian, sample_artificer, sample_monk, test_fighter/wizard/cleric/ranger, or a promoted module")


def sheet_for(which):
    k = {"sample_barbarian": "sample_a", "sample_a": "sample_a", "sample_artificer": "sample_b", "sample_b": "sample_b",
         "sample_monk": "sample_c", "sample_c": "sample_c"}.get(which, which)
    return ast_sheet(SHEETS[k]) if k in SHEETS else None


def skill_bonus(rec, skill, raging=False):
    """Total bonus for a skill check; while raging, Primal Knowledge lets Acrobatics/Intimidation/Perception/Stealth/Survival use Strength."""
    st = rec["stats"]
    base = st["skills"][skill]
    if raging and skill in st.get("skill_str_when_raging", []):
        a = creatures.SKILL_ABILITY[skill]
        prof_part = base - st["abilities"][a]["mod"]
        return st["abilities"]["str"]["mod"] + prof_part
    return base


PCS_JSON = {}        # optional simulator-schema cross-check files (engine/pcs/<id>_l5.json); none shipped by default


def reconcile_with_pcs_json(rec):
    """Compare the record with the simulator-schema file engine/pcs/<id>_l5.json (written by another agent; never overwritten here).
    Only the numbers both formats share are compared (level, abilities, AC, HP, walk speed, initiative, PB-driven attack bonus, save profs, DC).
    Damage dice (the sim baseline bakes in Rage/GWM) and resource names legitimately differ. Returns (found, [differences])."""
    fn = PCS_JSON.get(rec["id"])
    path = os.path.join(common.ENGINE_DIR, "pcs", fn) if fn else None
    if not path or not os.path.exists(path):
        return False, []
    d = json.load(open(path, encoding="utf8"))
    st, diffs = rec["stats"], []
    def chk(label, a, b):
        if a != b:
            diffs.append(f"{label}: record {a} vs pcs json {b}")
    chk("level", st["level"], d["level"]); chk("AC", st["ac"], d["ac"]); chk("HP", st["hp"]["max"], d["hp"]); chk("walk speed", st["speed"]["walk"], d["speed"])
    chk("initiative", st["initiative_bonus"], d.get("initiative_bonus", st["initiative_bonus"]))
    chk("abilities", {a: st["abilities"][a]["score"] for a in ABIL}, {a: d["abilities"][a] for a in ABIL})
    chk("proficient saves", sorted(a for a in ABIL if st["abilities"][a]["save"] != st["abilities"][a]["mod"]), sorted(d.get("saves_prof", [])))
    if rec.get("spell_dc") is not None and d.get("spell_dc") is not None:
        chk("save DC", rec["spell_dc"], d["spell_dc"])
    for spec in d.get("attacks", []):
        nm, bonus = spec.split("|")[0], int(spec.split("|")[1].replace("+", ""))
        mine = next((a for a in rec["attacks"] if a["name"].lower() == nm.lower()), None)
        if mine is None:
            diffs.append(f"attack {nm}: missing from the record")
        else:
            chk(f"attack {nm} bonus", mine["bonus"], bonus)
    return True, diffs


# ====================================================================== FB-55: LEVEL LINK (linked PCs always share a level; configure per campaign)
LINKED_PCS = {}
LINK_FOLLOWERS = ()


def relevel_record(old, which, level):
    """Rebuild a linked PC's creature record at `level`, keeping everything that is play state (current HP offset, spent resources and slots, conditions, mood history,
    location, relationships, appearance, agenda, notes).  Returns a NEW record dict (not saved)."""
    new = build(which, level)
    o, n = old["stats"], new["stats"]
    spent_hp = o["hp"]["max"] - min(o["hp"]["current"], o["hp"]["max"])
    n["hp"]["current"] = max(1, n["hp"]["max"] - spent_hp)
    n["hp"]["temp"] = o["hp"].get("temp", 0)
    if o.get("hit_dice") and n.get("hit_dice"):
        n["hit_dice"]["cur"] = max(0, min(n["hit_dice"]["max"], o["hit_dice"].get("cur", 0) + (n["hit_dice"]["max"] - o["hit_dice"]["max"])))
    for k, v in old.get("resources", {}).items():
        if k in new["resources"] and k != "Hit Dice":
            spent = v["max"] - v["cur"]
            new["resources"][k]["cur"] = max(0, new["resources"][k]["max"] - spent)
    if old.get("slots_max") and new.get("slots_max"):
        for lv, mx in new["slots_max"].items():
            spent = old["slots_max"].get(lv, 0) - old.get("slots", {}).get(lv, 0)
            new["slots"][lv] = max(0, mx - spent)
    for k in ("status", "first_seen", "location", "relationships", "conditions", "mood", "agenda", "triggers", "appearance", "seed", "dm_only", "player", "tier"):
        if k in old and old[k] is not None:
            new[k] = copy.deepcopy(old[k])
    return new


def sheet_level(path):
    try:
        return int(dice.read_json(path).get("level"))
    except Exception:
        return None
