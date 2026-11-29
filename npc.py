#!/usr/bin/env python3.11
"""npc.py: NPC tiers with lazy, seeded hydration (BLUEPRINT_v2 section 3c).

T0 EXTRA      name, role, template id, mood lean, one-line agenda.  No HP until needed.
T1 NAMED NPC  full game sheet generated from a template at creation or first interaction: abilities/AC from the OFFICIAL stat block, HP rolled ONCE
              from the hit dice, equipment/coin/quirk drawn once, move list, resources, mood lean, agenda, triggers.  Seeded + stored: never re-rolls.
T2 COMPANION  `promote` converts a T1 sheet into a character data module (<id>_levels_data.json + per-level files), the same shape Sample Barbarian uses,
              and the module loads into the creature DB (creatures.load_character_module).
"""
import hashlib, json, os, copy, secrets
import common, dice, creatures, moves, monsters, pc_records

TEMPLATES_PATH = common.static_path("npc_templates.json")


def templates():
    t = json.load(open(TEMPLATES_PATH, encoding="utf8"))
    return {k: v for k, v in t.items() if not k.startswith("_")}


def world_seed():
    """Per-campaign hydration seed, created once and stored (so a given NPC id always hydrates to the same sheet in this campaign)."""
    import scope
    p = scope.seed_path()                                  # FB-33: per-campaign world seed
    os.makedirs(os.path.dirname(p), exist_ok=True)
    if os.path.exists(p):
        return dice.read_json(p)["seed"]
    s = secrets.token_hex(8)
    common.atomic_write_json(p, {"seed": s})
    return s


def npc_seed(cid, template, campaign_seed=None):
    h = hashlib.sha256(f"{campaign_seed or world_seed()}|{cid}|{template}".encode()).hexdigest()
    return int(h[:12], 16)


def _pick(rng, table):
    items = [(a, b) for a, b in table]
    tot = sum(w for _, w in items)
    x = rng.uniform() * tot
    acc = 0
    for it, w in items:
        acc += w
        if x < acc:
            return it
    return items[-1][0]


def create(store, name, template=None, tier="T0", agenda=None, attitude=None, location=None, first_seen=None, lean=None, triggers=None, role="npc",
           cid=None, secret=None, wants=None, fears=None, price=None, campaign_seed=None, session=None, culture=None, gender=None, appearance=None):
    import appearance as AP
    tpls = templates()
    tpl = tpls.get(template) if template else None
    if template and tpl is None:
        raise KeyError(f"unknown NPC template {template!r}; known: {', '.join(sorted(tpls))}")
    if not name or str(name).lower() in ("auto", "?"):          # v2.1: seeded name from the culture tables
        probe = cid or store.unique_id(template or "npc")
        name, gender, culture = AP.make_name(probe, culture=culture, gender=gender, campaign_seed=campaign_seed)
        cid = cid or probe
    cid = cid or store.unique_id(name)
    rec = creatures.blank_record(cid, name, role)
    rec.update(tier=tier, template=template, location=location, first_seen=first_seen or session)
    rec["mood"]["lean"] = lean if lean is not None else (tpl["lean"] if tpl else 0)
    ag = creatures.blank_agenda()
    ag.update(wants=wants or (agenda or (tpl["agenda"] if tpl else "")), fears=fears or "", secret=secret or "", price=price or "", current_plan=agenda or (tpl["agenda"] if tpl else ""),
              attitude_to_party=attitude or (tpl["attitude"] if tpl else "neutral"))
    rec["agenda"] = ag
    rec["dm_only"] = {"secret": secret or ""}
    rec["appearance"] = appearance or AP.generate(cid, template, culture=culture, gender=gender, campaign_seed=campaign_seed)      # drawn once, stored, never re-rolled
    rec["triggers"] = copy.deepcopy(triggers if triggers is not None else (tpl["triggers"] if tpl else []))
    if tier == "T1":
        if not template:
            raise ValueError("a T1 named NPC needs a --template (commoner, guard, scout, bandit, priest, noble, mage_apprentice, ...)")
        rec = hydrate_record(rec, campaign_seed=campaign_seed)
    store.save(rec)
    return creatures.Creature.from_dict(rec)


def _vary(abil, seed, ov):
    """Individual variance: each ability moves by a seeded -3..+3 (bell-shaped: 3d3-6 halved toward the middle), never below 3 or above 20; the template overlay is respected.
    Returns DM-only TELLS (what a watcher might notice: 'sharp-eyed', 'slow on the uptake'). Hydrated records are never re-rolled."""
    if ov.get("no_variance"):
        return []
    r = dice.Roller(seed=int(hashlib.sha256(f"{seed}|variance".encode()).hexdigest()[:12], 16), log_enabled=False)
    for a in creatures.ABIL:
        d = sum(r.roll("1d3", who="npc", context="variance", log=False)["total"] for _ in range(2)) - 4        # -2..+2, bell-shaped
        sc = max(3, min(20, abil[a]["score"] + d))
        abil[a] = {"score": sc, "mod": creatures.mod(sc), "save": creatures.mod(sc)}
    tells = []
    w, i, c, d_ = abil["wis"]["mod"], abil["int"]["mod"], abil["cha"]["mod"], abil["dex"]["mod"]
    if w >= 2: tells.append("sharp-eyed, hard to slip past")
    if w <= -1: tells.append("inattentive")
    if i >= 2: tells.append("quick-witted, hard to lie to")
    if i <= -1: tells.append("slow on the uptake")
    if c >= 2: tells.append("commanding presence")
    if c <= -1: tells.append("awkward with people")
    if d_ >= 2: tells.append("light on their feet")
    return tells


def hydrate_record(rec, campaign_seed=None):
    """Return rec with a full stored sheet. A record that is already hydrated is returned UNCHANGED (never re-rolled)."""
    if rec.get("hydrated") and rec.get("stats"):
        return rec
    import appearance as AP
    AP.ensure(rec, campaign_seed=campaign_seed)                 # older T0 records get their appearance once, here
    tpl = templates()[rec["template"]]
    mon = monsters.get(tpl["base"])
    seed = npc_seed(rec["id"], rec["template"], campaign_seed)
    r = dice.Roller(seed=seed, log_enabled=False)
    hd = mon["hit_dice"]
    hp_expr = f"{hd['n']}d{hd['sides']}{hd['mod']:+d}" if hd["mod"] else f"{hd['n']}d{hd['sides']}"
    ov = tpl.get("overlay", {})
    hp = max(1, r.roll(hp_expr, who=rec["id"], context="npc hp", log=False)["total"] + ov.get("hp_bonus", 0))
    abil = copy.deepcopy(mon["abilities"])
    pb = mon["pb"]
    for a, sc in ov.get("abilities", {}).items():
        abil[a] = {"score": sc, "mod": creatures.mod(sc), "save": creatures.mod(sc)}
    base_mods = {k: v["mod"] for k, v in abil.items()}
    tells = _vary(abil, seed, ov)                                  # FB-135: each person is an individual (seeded on a separate stream: the rest of the sheet is unchanged)

    class _R:
        def uniform(self):
            return r.uniform()
    wid = _pick(_R(), tpl["weapons"])
    gear = _pick(_R(), tpl["gear"])
    coin = r.roll(tpl["coin"].split()[0], who=rec["id"], context="npc coin", log=False)["total"]
    coin_s = f"{coin} {tpl['coin'].split()[1]}"
    quirk = tpl["quirks"][int(r.uniform() * len(tpl["quirks"]))]
    attacks = [a for a in mon["actions"] if a["kind"] == "attack"]
    attacks = copy.deepcopy(attacks)
    equipment = [gear, f"coin purse {coin_s}"]
    if wid:
        ab_for = {k: {"score": v["score"], "mod": v["mod"], "save": v["save"]} for k, v in abil.items()}
        wa = pc_records._weapon_attack(wid, ab_for, pb)
        wa["name"] = moves.weapon(wid)["name"]
        attacks = [wa] + [a for a in attacks if a["name"].lower() != wa["name"].lower()][:1]
        equipment.insert(0, moves.weapon(wid)["name"].lower())
    rec["stats"] = {"abilities": abil, "ac": mon["ac"], "hp": {"max": hp, "current": hp, "temp": 0}, "speed": dict(mon["speed"]), "size": mon["size"], "pb": pb, "level": None,
                    "class": None, "species": None, "creature_type": mon["creature_type"], "cr": mon["cr"], "xp": mon["xp"], "initiative_bonus": mon["initiative_bonus"],
                    "skills": {**{k: v["mod"] for k, v in {s: abil[creatures.SKILL_ABILITY[s]] for s in creatures.SKILL_ABILITY}.items()},
                               **{k.replace(" ", "_"): v + abil[creatures.SKILL_ABILITY[k.replace(" ", "_")]]["mod"] - base_mods[creatures.SKILL_ABILITY[k.replace(" ", "_")]]
                                  for k, v in mon.get("skills_map", {}).items() if k.replace(" ", "_") in creatures.SKILL_ABILITY}},
                    "passive": {"perception": mon.get("passive_perception", 10 + base_mods["wis"]) + abil["wis"]["mod"] - base_mods["wis"]}, "senses": mon.get("senses_map", {}),
                    "damage_resistances": list(mon["damage_resistances"]), "damage_immunities": list(mon["damage_immunities"]),
                    "damage_vulnerabilities": list(mon["damage_vulnerabilities"]), "condition_immunities": list(mon["condition_immunities"]),
                    "hit_dice": {"die": hd["sides"], "max": hd["n"], "cur": hd["n"]}, "attacks_per_action": 1, "stat_block": mon["name"], "source": mon["source"]}
    # FB-172: if the record carries an explicit skills_prof (companion / designed NPC), fold its
    # proficiency bonus into the computed skills so a trained skill is not rolled untrained. max()
    # keeps any expertise or stat-block bonus that is already higher.
    sp = rec.get("skills_prof")
    if sp:
        for s in sp:
            ab2 = creatures.SKILL_ABILITY.get(s)
            if ab2:
                m = abil[ab2]["mod"]
                rec["stats"]["skills"][s] = max(rec["stats"]["skills"].get(s, m), m + pb)
    rec["attacks"] = attacks
    rec["monster_key"] = None            # a T1 NPC is a person: it fights from its own stored sheet, not from a fresh stat-block copy
    rec["equipment"] = equipment
    rec["notes"] = list(rec.get("notes", [])) + [f"quirk: {quirk}"]
    rec["move_ids"] = ["attack", "dash", "disengage", "dodge", "help", "hide", "search", "influence", "opportunity_attack", "persuasion", "deception", "intimidation", "insight",
                       "perception"] + ([f"weapon_{wid}"] if wid else [])
    rec["resources"] = {"Hit Dice": {"max": hd["n"], "cur": hd["n"], "recharge": "long_half"}}
    rec["profile_tells"] = tells
    rec["hydrated"] = True
    rec["seed"] = seed
    rec["source"] = tpl.get("source_note") or f"official 2024 stat block: {mon['name']} ({mon['source']})"
    if tpl.get("derived"):
        rec["notes"].append(tpl["source_note"])
    return rec


def hydrate(store, cid, campaign_seed=None):
    cr = store.get(cid)
    d = cr.to_dict()
    if d["hydrated"] and d["stats"]:
        return cr, False
    if not d["template"]:
        raise ValueError(f"{cid} has no template to hydrate from")
    d["tier"] = "T1" if d["tier"] in (None, "T0") else d["tier"]
    d = hydrate_record(d, campaign_seed)
    store.save(d)
    return creatures.Creature.from_dict(d), True


# ------------------------------------------------------------------ promotion (T1 -> T2 character data module)
CLASSES = {"Barbarian": (12, ["str", "con"]), "Bard": (8, ["dex", "cha"]), "Cleric": (8, ["wis", "cha"]), "Druid": (8, ["int", "wis"]), "Fighter": (10, ["str", "con"]),
           "Monk": (8, ["str", "dex"]), "Paladin": (10, ["wis", "cha"]), "Ranger": (10, ["str", "dex"]), "Rogue": (8, ["dex", "int"]), "Sorcerer": (6, ["con", "cha"]),
           "Warlock": (8, ["wis", "cha"]), "Wizard": (6, ["int", "wis"]), "Artificer": (8, ["con", "int"])}
XP = [0, 300, 900, 2700, 6500, 14000, 23000, 34000, 48000, 64000, 85000, 100000, 120000, 140000, 165000, 195000, 225000, 265000, 305000, 355000]
CLASS_FEATURES = {"Fighter": {1: ["Fighting Style", "Second Wind", "Weapon Mastery"], 2: ["Action Surge", "Tactical Mind"], 3: ["Fighter Subclass"], 5: ["Extra Attack"]},
                  "Barbarian": {1: ["Rage", "Unarmored Defense", "Weapon Mastery"], 2: ["Danger Sense", "Reckless Attack"], 5: ["Extra Attack", "Fast Movement"]},
                  "Rogue": {1: ["Expertise", "Sneak Attack", "Thieves' Cant", "Weapon Mastery"], 2: ["Cunning Action"], 5: ["Cunning Strike", "Uncanny Dodge"]}}


def promote(store, cid, cls="Fighter", level=1, player=None, as_pc=True, xp=None, root=None, spend_hd=False):
    """Create the character data module for a T1 NPC. Returns (module_json_path, creature). The NPC keeps its id, agenda, mood lean, relationships."""
    cr = store.get(cid)
    d = cr.to_dict()
    if not d["hydrated"]:
        raise ValueError(f"{cid} must be hydrated (T1) before promotion")
    if cls not in CLASSES:
        raise KeyError(f"unknown class {cls!r}; known: {', '.join(CLASSES)}")
    die, saves = CLASSES[cls]
    st = d["stats"]
    scores = {a: st["abilities"][a]["score"] for a in creatures.ABIL}
    conm = creatures.mod(scores["con"])
    base = root or os.path.join(common.runtime_dir("world", "characters"), cid)
    os.makedirs(base, exist_ok=True)
    levels, hp = {}, 0
    for n in range(1, level + 1):
        hp += (die + conm) if n == 1 else (die // 2 + 1 + conm)
        feats = CLASS_FEATURES.get(cls, {}).get(n, [])
        levels[str(n)] = {"level": n, "xp": XP[n - 1], "proficiency_bonus": pc_records.pb_for_level(n), "features": ", ".join(feats) or "see SRD 5.2.1 class table",
                          "feature_ids": [], "hp_fixed_total": hp, "sources": ["SRD 5.2.1 class table (HP: first level max die + CON, later levels average)"],
                          "verified": cls in CLASS_FEATURES}
    ac = st["ac"]
    atks = [a for a in d["attacks"] if a.get("weapon")] or d["attacks"][:1]
    module = {"character": d["name"], "species": "Human (promoted NPC)", "background": d.get("template"), "cls": cls, "current_level": level,
              "abilities": {a.upper(): scores[a] for a in creatures.ABIL}, "hp_rule": "L1 max die + CON; later levels average + CON (fixed)", "generated": "promoted from T1 NPC",
              "stage": f"level {level}", "levels": levels,
              "record_seed": {"id": cid, "player": player, "as_pc": as_pc, "ac": ac, "speed": st["speed"], "size": st["size"], "hit_die": die, "saves_prof": saves,
                              "skills": [], "attacks": atks, "agenda": d["agenda"], "mood_lean": d["mood"].get("lean", 0), "template": d["template"]}}
    if xp is not None:
        for k in module["levels"]:
            pass
    path = os.path.join(base, f"{cid}_levels_data.json")
    common.atomic_write_json(path, module)
    for n in range(1, level + 1):
        ld = os.path.join(base, f"Level {n} (FINAL)")
        os.makedirs(ld, exist_ok=True)
        common.atomic_write_json(os.path.join(ld, "level.json"), {"character": d["name"], **levels[str(n)]})
    rec = pc_records.from_levels_module(path)
    rec.update(relationships=d["relationships"], notes=d["notes"] + [f"promoted from T1 {d['template']} on a character data module: {os.path.relpath(path, base)}"],
               first_seen=d["first_seen"], location=d["location"], triggers=d["triggers"], equipment=d["equipment"], dm_only=d["dm_only"], mood={**d["mood"]})
    rec["role"] = "pc" if as_pc else "npc"
    rec["tier"] = "T2"
    store.save(rec)
    return path, creatures.Creature.from_dict(rec)


def sync_location(c, store=None):
    """FB-24: a placed / moved / overridden combatant that is a promoted NPC writes its cell back to the record (no stale courtyard cell)."""
    rid = c.get("npc_id") or c.get("creature_id")
    if not rid or not c.get("pos"):
        return
    try:
        st = store or creatures.CreatureStore()
        if st.exists(rid):
            d = st.get(rid).d
            if d.get("location") != c["pos"]:
                d["location"] = c["pos"]
                st.save(d)
    except Exception:
        pass


def make_fallback(rules, store=None):
    """BUG-10: lets `rules.c(ref)` find a promoted NPC (or any creature record) that is not a combatant of the current encounter.
    Looks first for a combatant that carries the record id (npc_id / creature_id), then hydrates the record into the encounter the way Session.subject does."""
    def fallback(ref):
        enc = rules.s.get("encounter")
        if not enc:
            return None
        low = str(ref).lower().replace(" ", "_")
        for c in enc["combatants"].values():
            if low in (str(c.get("npc_id", "")).lower(), str(c.get("creature_id", "")).lower()):
                return c
        try:
            st = store or creatures.CreatureStore()
            cid = next((x for x in (ref, low) if st.exists(x)), None)
            if cid is None:
                return None
            cr = st.get(cid)
            if cr.d.get("stats") is None:
                cr, _ = hydrate(st, cid)
            loc = cr.d.get("location")
            try:                                                      # FB-24: re-hydrate at the cell the story put him, not at nothing
                import grid; grid.parse(loc); pos0 = loc
            except Exception:
                pos0 = None
            c = cr.to_combatant(enc, pos=pos0)
            c["id"] = cid
            enc["combatants"][cid] = c
            return c
        except Exception:
            return None
    return fallback
