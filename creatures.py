#!/usr/bin/env python3.11
"""creatures.py: the CREATURE DATABASE.  One JSON record per PC / NPC / Monster / Boss under <data>/world/creatures/<id>.json.

Record = stats (abilities, AC, HP, speeds, saves, skills, senses), attacks, move_ids, resources (Rage, spell uses, Hit Dice), conditions,
MOOD {baseline,current,history}, AGENDA {wants,fears,secret,price,current_plan,attitude_to_party}, triggers, location, relationships, status,
first_seen.  PC records are generated from the character's own data module (pc_records.py) so the printed sheet and the DB cannot disagree.
NPCs have tiers: T0 extra (no stats), T1 named (full seeded sheet, stored once), T2 companion (promoted to a character data module) -- see npc.py.
"""
import copy, json, os
import common, dice

ROLES = ("pc", "npc", "monster", "boss")
ATTITUDES = ["hostile", "unfriendly", "neutral", "friendly", "helpful"]
SKILL_ABILITY = {"athletics": "str", "acrobatics": "dex", "sleight_of_hand": "dex", "stealth": "dex", "arcana": "int", "history": "int", "investigation": "int",
                 "nature": "int", "religion": "int", "animal_handling": "wis", "insight": "wis", "medicine": "wis", "perception": "wis", "survival": "wis",
                 "deception": "cha", "intimidation": "cha", "performance": "cha", "persuasion": "cha"}
ABIL = ["str", "dex", "con", "int", "wis", "cha"]


def mod(score):
    return (int(score) - 10) // 2


def blank_agenda():
    return {"wants": "", "fears": "", "secret": "", "price": "", "current_plan": "", "attitude_to_party": "neutral"}


def blank_record(cid, name, role="npc"):
    return {"id": cid, "name": name, "role": role, "tier": None, "template": None, "monster_key": None, "player": None, "status": "alive",
            "first_seen": None, "location": None, "relationships": {}, "notes": [], "source": None,
            "stats": None, "attacks": [], "move_ids": [], "features": [], "spells": {}, "slots": {}, "spell_dc": None, "spell_attack": None,
            "resources": {}, "conditions": [], "mood": {"lean": 0, "baseline": None, "current": None, "history": []}, "agenda": blank_agenda(),
            "triggers": [], "equipment": [], "hydrated": False, "seed": None, "module": None, "dm_only": {"secret": ""}, "appearance": None}


class Creature:
    ROLE = "npc"

    def __init__(self, data=None):
        base = blank_record(common.slug((data or {}).get("name", "x")), (data or {}).get("name", "?"), self.ROLE)
        if data:
            base.update(copy.deepcopy(data))
        base["role"] = base.get("role") or self.ROLE
        self.d = base

    # ---- accessors
    id = property(lambda s: s.d["id"])
    name = property(lambda s: s.d["name"])
    role = property(lambda s: s.d["role"])

    def to_dict(self):
        return copy.deepcopy(self.d)

    @classmethod
    def from_dict(cls, d):
        sub = {"pc": PC, "npc": NPC, "monster": Monster, "boss": Boss}.get(d.get("role"), NPC)
        return sub(d)

    def attitude(self):
        return self.d["agenda"].get("attitude_to_party", "neutral")

    def attitude_modifier(self):
        """Persuasion-style modifier from attitude (Influence: Friendly = Advantage, Hostile = Disadvantage handled by the resolver)."""
        return {"hostile": -5, "unfriendly": -2, "neutral": 0, "friendly": 2, "helpful": 4}.get(self.attitude(), 0)

    def hp(self):
        return (self.d["stats"] or {}).get("hp", {})

    # ---- combatant conversion
    def to_combatant(self, enc, pos=None, side=None):
        import state as S
        d = self.d
        if d["stats"] is None:
            raise ValueError(f"{d['id']} is a T0 extra with no sheet yet: run `npc-hydrate {d['id']}` first")
        side = side or ("party" if d["role"] == "pc" else "enemy")
        if d.get("monster_key"):
            c = S.make_monster(enc, d["monster_key"], name=d["name"], pos=pos, side=side)
            c["id"] = S.unique_id(enc, d["id"]) if d["id"] in enc["combatants"] else d["id"]
        else:
            c = S.base_combatant(S.unique_id(enc, d["id"]), d["name"], side, "pc" if d["role"] == "pc" else "npc")
            c["death_saves_enabled"] = side == "party"
        st = d["stats"]
        c.update(name=d["name"], side=side, pos=pos, hp=st["hp"]["current"], max_hp=st["hp"]["max"], temp_hp=st["hp"].get("temp", 0), ac=st["ac"],
                 speed=dict(st["speed"]), size=st["size"], pb=st["pb"], level=st.get("level"), initiative_bonus=st["initiative_bonus"],
                 abilities=copy.deepcopy(st["abilities"]), skills=dict(st.get("skills", {})), damage_resistances=list(st.get("damage_resistances", [])),
                 damage_immunities=list(st.get("damage_immunities", [])), damage_vulnerabilities=list(st.get("damage_vulnerabilities", [])),
                 condition_immunities=list(st.get("condition_immunities", [])), creature_id=d["id"], creature_role=d["role"] if d["role"] != "npc" else None,
                 player=d.get("player"), strict_economy=d["role"] in ("pc", "npc") or d.get("strict_economy", False), features=list(d["features"]),
                 move_ids=list(d["move_ids"]), spells=copy.deepcopy(d["spells"]), slots=copy.deepcopy(d["slots"]), spell_dc=d.get("spell_dc"),
                 spell_attack=d.get("spell_attack"), **{"class": st.get("class")})
        c["class"] = st.get("class")
        # FB-172: carry an explicit proficiency list onto the combatant and reconcile the skills cache,
        # so a companion/NPC rolls trained skills WITH proficiency even if its stats.skills predates skills_prof.
        sp = d.get("skills_prof") or st.get("skills_prof")
        if sp:
            c["skills_prof"] = list(sp)
            pb = st.get("pb") or 0
            for s in sp:
                ab2 = SKILL_ABILITY.get(s)
                if ab2:
                    m = st["abilities"][ab2]["mod"]
                    c["skills"][s] = max(c["skills"].get(s, m), m + pb)
        c["species"] = st.get("species")
        c["hit_dice"] = copy.deepcopy(st.get("hit_dice"))
        if d["attacks"]:
            c["attacks"] = copy.deepcopy(d["attacks"])
        if st.get("attacks_per_action"):
            c["attacks_per_action"] = st["attacks_per_action"]
        c["uses"] = {k: v["cur"] for k, v in d["resources"].items()}
        c["resource_defs"] = copy.deepcopy(d["resources"])
        for cn in d["conditions"]:
            c["conditions"][cn["name"]] = {k: v for k, v in cn.items() if k != "name"}
        if d["mood"].get("current"):
            c["mood"] = {"baseline": d["mood"]["baseline"], "current": d["mood"]["current"], "score": None, "d20": None, "lean": d["mood"].get("lean", 0),
                         "mods": [], "fixed": bool(d["mood"].get("fixed")), "history": list(d["mood"].get("history", []))}
        if d["mood"].get("lean") is not None:
            c["mood_lean"] = d["mood"]["lean"]
        if d["mood"].get("fixed"):
            c["mood_spec"] = {"fixed": d["mood"]["fixed"]}
        c["agenda"] = copy.deepcopy(d["agenda"])
        c["rage_damage"] = st.get("rage_damage", 2)
        c["mastery"] = dict(d.get("mastery", {}))
        c["armor_worn"] = (d.get("armor") or {}).get("worn")
        c["auto_concentration"] = True
        c["elevation"] = 0
        c["reach_bonus"] = 0
        c["table_rulings"] = dict(d.get("table_rulings", {}))
        weapon_attacks = [a for a in c["attacks"] if a.get("weapon")]
        if d["role"] == "pc" and weapon_attacks:
            import features
            features.set_held(c, [weapon_attacks[0]])
        if d["role"] == "boss":
            c["is_boss"] = True
        return c

    def sync_from_combatant(self, c):
        d = self.d
        if d["stats"]:
            h = d["stats"]["hp"]                      # hpfix: the RECORD's max is authoritative (a stale/over-levelled combatant must never push current above it)
            cur = c["hp"]
            if h.get("max") is not None and cur is not None:
                cur = min(cur, h["max"])
            h["current"] = cur
            h["temp"] = c["temp_hp"]
            d["stats"]["size"] = d["stats"]["size"]
        for k, v in c.get("uses", {}).items():
            if k in d["resources"]:
                d["resources"][k]["cur"] = v
        d["slots"] = copy.deepcopy(c.get("slots", d["slots"]))
        d["conditions"] = [{"name": n, **{k: v for k, v in rec.items() if k in ("source", "rounds", "ends", "level")}} for n, rec in c["conditions"].items()]
        if c.get("mood"):
            d["mood"].update(baseline=c["mood"]["baseline"], current=c["mood"]["current"], history=c["mood"]["history"][-30:])
        d["status"] = "dead" if c["dead"] else "fled" if c["fled"] else "captured" if c.get("surrendered") else d["status"]
        d["location"] = c.get("pos") or d["location"]
        return d


class PC(Creature):
    ROLE = "pc"


class NPC(Creature):
    ROLE = "npc"


class Monster(Creature):
    ROLE = "monster"


class Boss(Monster):
    ROLE = "boss"

    def __init__(self, data=None):
        super().__init__(data)
        self.d["role"] = "boss"
        if not self.d["mood"].get("fixed"):
            self.d["mood"]["lean"] = max(6, self.d["mood"].get("lean", 0))


class CreatureStore:
    def __init__(self, root=None):
        import scope
        self.root = root or scope.creatures_root()          # FB-33: campaign-scoped creature DB
        os.makedirs(self.root, exist_ok=True)

    def path(self, cid):
        return os.path.join(self.root, f"{cid}.json")

    def exists(self, cid):
        return os.path.exists(self.path(cid))

    def save(self, cr):
        d = cr.to_dict() if isinstance(cr, Creature) else cr
        common.atomic_write_json(self.path(d["id"]), d)
        return d["id"]

    def get(self, cid):
        p = self.path(cid)
        if not os.path.exists(p):
            low = common.slug(cid)
            hits = [f[:-5] for f in os.listdir(self.root) if f.endswith(".json") and (f[:-5] == low or f[:-5].startswith(low))]
            if len(hits) != 1:
                raise KeyError(f"creature {cid!r}: " + ("ambiguous: " + ", ".join(hits) if hits else "not found"))
            p = self.path(hits[0])
        return Creature.from_dict(dice.read_json(p))

    def all(self, role=None):
        out = []
        for f in sorted(os.listdir(self.root)):
            if f.endswith(".json"):
                c = Creature.from_dict(dice.read_json(os.path.join(self.root, f)))
                if role is None or c.role == role:
                    out.append(c)
        return out

    def delete(self, cid):
        if self.exists(cid):
            os.remove(self.path(cid))

    def unique_id(self, name):
        base = common.slug(name) or "npc"
        if not self.exists(base):
            return base
        i = 2
        while self.exists(f"{base}_{i}"):
            i += 1
        return f"{base}_{i}"


def load_character_module(path, store=None, level=None, save=True):
    """Load a promoted/handwritten character data module (<name>_levels_data.json) into a PC/companion record."""
    import pc_records
    rec = pc_records.from_levels_module(path, level=level)
    if save:
        (store or CreatureStore()).save(rec)
    return Creature.from_dict(rec)


def check_stats(d):
    """Internal consistency of a hydrated record (used by tests and activation): ability mods, saves, AC/HP present."""
    probs = []
    st = d.get("stats")
    if st is None:
        return ["no stats (T0)"]
    for a in ABIL:
        ab = st["abilities"][a]
        if ab["mod"] != mod(ab["score"]):
            probs.append(f"{a} mod {ab['mod']} != {mod(ab['score'])}")
    if st["hp"]["max"] < 1 or st["hp"]["current"] > st["hp"]["max"]:
        probs.append("hp inconsistent")
    return probs
