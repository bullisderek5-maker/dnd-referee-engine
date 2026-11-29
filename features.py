#!/usr/bin/env python3.11
"""features.py: PC class/species/feat features and action-economy enforcement as REAL engine features (not --extra-damage flags).

Implemented from the rules text we hold (see data/moves.json for the citation + verified flag of each):
  action economy (action, bonus action, reaction, movement, free object interaction, resource counters) with facts like BONUS_ACTION_ALREADY_USED
  Rage (SRD 5.2.1 Barbarian) incl. duration/extension rules, resistance, damage bonus, Strength Advantage, no spells/Concentration
  Reckless Attack, Danger Sense, Extra Attack, Weapon Mastery (Graze, Vex, Push, Sap, Slow, Topple), Light-weapon extra attack, Opportunity Attacks
  Unarmed Strike options Grapple and Shove (+ escape), free-hand rule, drag cost
  Great Weapon Master (Heavy Weapon Mastery, Hew)               [secondary text: marked unverified in moves.json]
  Giant Stature (Large footprint 2x2, reach +5)                  [secondary text]
  Flying / Falling (SRD "Flying", "Falling")
  spells as engine features: Faerie Fire, Enlarge/Reduce, Thaumaturgy, Druidcraft, Guidance, Mending, Grease
Strict enforcement applies to combatants with strict_economy=True (everyone built from a creature record); legacy test PCs keep v1 behaviour.
"""
import re, copy
import grid, dice, settings

SIZES = ["Tiny", "Small", "Medium", "Large", "Huge", "Gargantuan"]
HEAVY_ARMOR = {"Chain Mail", "Splint", "Plate", "Ring Mail"}


# ------------------------------------------------------------------ economy
def econ(c):
    e = c.get("econ")
    if e is None:
        e = c["econ"] = {}
    for k, v in (("action", None), ("bonus", None), ("reaction", None), ("free", None), ("attacks_left", 0), ("attack_action", False), ("attack_rolls", 0),
                 ("light_used", None), ("weapons_used", []), ("extra_actions", 0)):
        if k not in e:
            e[k] = list(v) if isinstance(v, list) else v
    return e


def reset_turn(c):
    c["econ"] = {"action": None, "bonus": None, "reaction": c.get("econ", {}).get("reaction") and None, "free": None, "attacks_left": 0, "attack_action": False,
                 "attack_rolls": 0, "light_used": None, "weapons_used": [], "extra_actions": 0}
    c.pop("hew", None)
    c["reckless"] = False


def reset_out_of_combat(c):
    """Fresh action, bonus action, reaction and free interaction (no initiative order = no turns to spend them against)."""
    c.update(reaction_used=False, action_used=False, bonus_used=False, moved_ft=0, disengaged=False, dashed=False, dodging=False, extra_move_ft=0)
    reset_turn(c)


def strict(c):
    return bool(c.get("strict_economy"))


def blocked(c, code, used_for=None, **kw):
    return {"type": "ECONOMY", "fact": code, "by": c["id"], "used_for": used_for, **kw}


def check_slot(rules, c, kind, label):
    """Is the action-economy slot free? Returns a blocking fact dict or None.  Non-strict combatants are never blocked."""
    if not strict(c):
        return None
    enc = rules.s.get("encounter") or {}
    if enc and not (enc.get("active") and enc.get("order")) and (enc.get("status") == "ended" or not any(o["side"] != "party" and not o.get("dead") and not o.get("fled") and not o.get("surrendered") for o in (enc.get("combatants") or {}).values())):         # BUG-10: out of combat there is no turn structure: the action economy never sticks
        reset_out_of_combat(c)
    e = econ(c)
    if kind in ("action", "bonus") and enc.get("active") and enc.get("order"):
        cur = rules.current()
        if cur and cur["id"] != c["id"]:
            return blocked(c, "NOT_YOUR_TURN", None, current=cur["id"])
    if kind == "action":
        if e["action"] is not None and e.get("extra_actions", 0) <= 0:
            return blocked(c, "ACTION_ALREADY_USED", e["action"])
        if e["action"] is not None and str(label).startswith("Cast"):
            return blocked(c, "ACTION_SURGE_NOT_MAGIC", e["action"], rule="SRD Action Surge: one additional action, except the Magic action")
    elif kind == "bonus":
        if e["bonus"] is not None:
            return blocked(c, "BONUS_ACTION_ALREADY_USED", e["bonus"])
    elif kind == "reaction":
        if c.get("reaction_used") or e["reaction"] is not None:
            return blocked(c, "REACTION_ALREADY_USED", e["reaction"])
    elif kind == "free":
        if e["free"] is not None:
            return blocked(c, "FREE_INTERACTION_ALREADY_USED", e["free"])
    return None


def spend(rules, c, kind, label):
    """Spend a slot. Returns a blocking fact (and spends nothing) or None."""
    b = check_slot(rules, c, kind, label)
    if b:
        return b
    e = econ(c)
    if kind == "action":
        if e["action"] is not None and e.get("extra_actions", 0) > 0:
            e["extra_actions"] -= 1; e["attack_action"] = False; e["attacks_left"] = 0       # a fresh action from Action Surge
        e["action"] = label; c["action_used"] = True
    elif kind == "bonus":
        e["bonus"] = label; c["bonus_used"] = True
        if c.get("rage") and c["rage"].get("version", "2024") == "2024":
            c["rage"]["maintained"] = True                       # 2024 Rage: "taking a Bonus Action" keeps it going
    elif kind == "reaction":
        e["reaction"] = label; c["reaction_used"] = True
    elif kind == "free":
        e["free"] = label
    return None


def fail(c, fact, summary=None):
    return {"ok": False, "facts": [fact], "summary": summary or f"{c['name']}: {fact.get('fact', fact.get('type'))}"}


def spend_resource(c, name, n=1):
    have = c.get("uses", {}).get(name)
    if have is None or have < n:
        return {"type": "NO_RESOURCE_LEFT", "fact": "NO_RESOURCE_LEFT", "by": c["id"], "resource": name, "left": have or 0}
    c["uses"][name] = have - n
    return None


def has(c, feat):
    return feat in (c.get("features") or [])


def size_idx(c):
    return SIZES.index(c.get("size", "Medium"))


# ------------------------------------------------------------------ concentration & effects
def end_concentration(rules, c, why="ended"):
    name = c.get("concentrating")
    if not name:
        return []
    c["concentrating"] = None
    facts = [{"type": "concentration_ended", "who": c["id"], "spell": name, "why": why}]
    try:                                                                   # FB-76: timed effects held by this concentration end with it
        import statusfx
        facts += statusfx.end_by_caster(rules.s, c["id"], name, why=f"{c['name']} lost concentration ({why})")
    except Exception:
        pass
    if c.get("hunters_mark"):
        c.pop("hunters_mark"); facts.append({"type": "effect_ended", "target": c["id"], "effect": "Hunter's Mark"})
    for o in rules.enc["combatants"].values():
        ff = o.get("faerie_fire")
        if ff and ff.get("by") == c["id"]:
            o.pop("faerie_fire", None); facts.append({"type": "effect_ended", "target": o["id"], "effect": "Faerie Fire"})
        for k, ef in list((o.get("effects") or {}).items()):
            if ef.get("by") == c["id"] and ef.get("concentration"):
                facts += remove_effect(rules, o, k)
    return facts


def begin_concentration(rules, c, name):
    facts = []
    if c.get("concentrating"):
        facts += end_concentration(rules, c, "started another concentration spell")
    c["concentrating"] = name
    return facts


def remove_effect(rules, o, key):
    ef = (o.get("effects") or {}).pop(key, None)
    facts = []
    if ef:
        if ef.get("size_from"):
            o["size"] = ef["size_from"]
        facts.append({"type": "effect_ended", "target": o["id"], "effect": key})
    return facts


def effect(c, key):
    return (c.get("effects") or {}).get(key)


# ------------------------------------------------------------------ rage
def rage_start(rules, c):
    if not has(c, "rage"):
        return fail(c, {"type": "NOT_AVAILABLE", "fact": "NO_RAGE_FEATURE", "by": c["id"]})
    if c.get("rage"):
        return fail(c, {"type": "NOT_AVAILABLE", "fact": "ALREADY_RAGING", "by": c["id"]})
    if (c.get("armor_worn") or "") in HEAVY_ARMOR:
        return fail(c, {"type": "NOT_AVAILABLE", "fact": "HEAVY_ARMOR_BLOCKS_RAGE", "by": c["id"]})
    if rules.is_incapacitated(c):
        return fail(c, {"type": "NOT_AVAILABLE", "fact": "INCAPACITATED", "by": c["id"]})
    if c.get("uses", {}).get("Rage", 0) <= 0:
        return fail(c, spend_resource(c, "Rage"))
    b = spend(rules, c, "bonus", "Rage")
    if b:
        return fail(c, b)
    spend_resource(c, "Rage")
    facts = [{"type": "rage_started", "who": c["id"], "rage_left": c["uses"]["Rage"], "damage_bonus": c.get("rage_damage", 2)}]
    if c.get("concentrating"):
        facts += end_concentration(rules, c, "entered a Rage")
    ver = settings.get("rage_version")
    if ver == "coin":                                  # FB-21: one logged coin flip for THIS Rage only; never stored
        import ruleconflict
        rc = ruleconflict.resolve(rules.r, "rage_version", who=c["id"], force_coin=True)
        ver = "2024" if rc["winner"] == "a" else "2014"
        facts.append(rc["fact"])
    c["rage"] = {"damage": c.get("rage_damage", 2), "start_round": rules.enc["round"], "turns_ended": 0, "maintained": False, "rounds": 0, "hurt": False,
                 "version": ver, "max_rounds": 100 if ver == "2024" else 10}
    if has(c, "giants_havoc"):
        facts += giant_stature(rules, c)
    return {"ok": True, "facts": facts, "summary": f"{c['name']} flies into a Rage ({c['uses']['Rage']} Rages left)"}


def rage_end(rules, c, why):
    if not c.get("rage"):
        return []
    c["rage"] = None
    facts = [{"type": "rage_ended", "who": c["id"], "why": why}]
    if c.get("orig_size"):
        facts += shrink(rules, c)
    return facts


def rage_extend(rules, c):
    if not c.get("rage"):
        return fail(c, {"type": "NOT_AVAILABLE", "fact": "NOT_RAGING", "by": c["id"]})
    b = spend(rules, c, "bonus", "Extend Rage")
    if b:
        return fail(c, b)
    c["rage"]["maintained"] = True
    return {"ok": True, "facts": [{"type": "rage_extended", "who": c["id"], "how": "Bonus Action"}], "summary": f"{c['name']} keeps the Rage burning"}


def giant_stature(rules, c):
    """Path of the Giant: become Large, reach +5. If there isn't enough room, size doesn't change (Glory of the Giants text)."""
    if size_idx(c) >= SIZES.index("Large"):
        c["reach_bonus"] = 5
        return [{"type": "giant_stature", "who": c["id"], "size": c["size"], "reach_bonus_ft": 5}]
    c["reach_bonus"] = 5
    if not c.get("pos") or c.get("elevation", 0) > 0:
        c["orig_size"], c["size"], c["footprint"] = c["size"], "Large", True
        return [{"type": "giant_stature", "who": c["id"], "size": "Large", "reach_bonus_ft": 5, "room": "open air" if c.get("pos") else "no position tracked"}]
    occ = {p: i for p, i in rules.occupied(exclude=c["id"]).items()}
    terr = rules.enc.get("terrain")
    c0, r0 = grid.parse(c["pos"])
    for dc, dr in ((0, 0), (-1, 0), (0, -1), (-1, -1)):
        if not grid.in_bounds(c0 + dc, r0 + dr):
            continue
        origin = grid.label(c0 + dc, r0 + dr)
        if grid.footprint_ok(origin, 2, terr, occ):
            c["orig_size"], c["size"], c["footprint"], c["pos"] = c["size"], "Large", True, origin
            return [{"type": "giant_stature", "who": c["id"], "size": "Large", "reach_bonus_ft": 5, "origin": origin}]
    c["reach_bonus"] = 0
    return [{"type": "SIZE_UNCHANGED", "who": c["id"], "reason": "not enough room to grow (Giant Stature needs a 2x2 space; open air counts)"}]


def shrink(rules, c):
    c["size"] = c.pop("orig_size", c["size"])
    c["reach_bonus"] = 0
    c["footprint"] = False
    return [{"type": "size_restored", "who": c["id"], "size": c["size"]}]


# ------------------------------------------------------------------ attack hooks
def attack_ability(atk):
    return atk.get("ability")


def mastery_of(c, atk):
    wid = atk.get("weapon")
    if not wid or atk.get("unarmed") or str(atk.get("name", "")).lower() == "unarmed strike":      # FB-164: an Unarmed Strike is not a weapon: never a mastery
        return None
    mp = (c.get("mastery") or {}).get(wid)
    return mp


def check_attack_allowed(rules, a, t, atk, opportunity=False, bonus_action=False, hew=False, reckless=False, grapple_slot=False, martial=False, free=False):
    """Validate the economy BEFORE any dice. Returns an ok:False result dict or None."""
    if not strict(a) or atk.get("section") == "Spell" or free:
        return None
    e = econ(a)
    if martial:
        b = check_slot(rules, a, "bonus", "Martial Arts")
        return fail(a, b) if b else None
    if opportunity:
        b = check_slot(rules, a, "reaction", "Opportunity Attack")
        return fail(a, b) if b else None
    if hew:
        h = a.get("hew")
        if not h:
            return fail(a, {"type": "ECONOMY", "fact": "HEW_NOT_AVAILABLE", "by": a["id"], "note": "Hew needs a Critical Hit or a kill with a Melee weapon first"})
        if h != atk["name"]:
            return fail(a, {"type": "ECONOMY", "fact": "HEW_SAME_WEAPON_ONLY", "by": a["id"], "weapon": h})
        b = check_slot(rules, a, "bonus", "Hew")
        return fail(a, b) if b else None
    if bonus_action:
        if not e["attack_action"]:
            return fail(a, {"type": "ECONOMY", "fact": "NEEDS_ATTACK_ACTION_FIRST", "by": a["id"], "note": "the Light-weapon extra attack follows an Attack action"})
        if not atk.get("light") or e["light_used"] is None or e["light_used"] == atk["name"]:
            return fail(a, {"type": "ECONOMY", "fact": "LIGHT_EXTRA_ATTACK_REQUIRES_A_DIFFERENT_LIGHT_WEAPON", "by": a["id"], "used": e["light_used"]})
        b = check_slot(rules, a, "bonus", "Light-weapon extra attack")
        return fail(a, b) if b else None
    if e["attack_action"]:
        if e["attacks_left"] <= 0 and e.get("extra_actions", 0) <= 0:
            return fail(a, blocked(a, "ACTION_ALREADY_USED", "Attack", attacks_made=e["attack_rolls"]))
    else:
        b = check_slot(rules, a, "action", "Attack")
        if b:
            return fail(a, b)
    if reckless and e["attack_rolls"] > 0:
        return fail(a, {"type": "ECONOMY", "fact": "RECKLESS_ONLY_ON_FIRST_ATTACK_ROLL", "by": a["id"]})
    return None


def commit_attack(rules, a, atk, opportunity=False, bonus_action=False, hew=False, reckless=False, martial=False, free=False):
    facts = []
    if not strict(a) or atk.get("section") == "Spell" or free:
        return facts
    e = econ(a)
    if martial:
        spend(rules, a, "bonus", "Martial Arts"); return facts
    if opportunity:
        spend(rules, a, "reaction", "Opportunity Attack"); return facts
    if hew:
        spend(rules, a, "bonus", "Hew"); a.pop("hew", None); return facts
    if bonus_action:
        spend(rules, a, "bonus", "Light-weapon extra attack"); return facts
    if e["attack_action"] and e["attacks_left"] <= 0 and e.get("extra_actions", 0) > 0:
        e["attack_action"] = False                                                            # Action Surge: spend() below consumes the extra action
    if not e["attack_action"]:
        spend(rules, a, "action", "Attack")
        e["attack_action"] = True
        e["attacks_left"] = max(0, int(a.get("attacks_per_action") or 1) - 1)
    else:
        e["attacks_left"] -= 1
    a.pop("reckless_pending", None)
    if reckless and has(a, "reckless_attack") and e["attack_rolls"] == 0:
        a["reckless"] = True
        facts.append({"type": "reckless_attack", "who": a["id"], "note": "Advantage on Strength attack rolls until the start of your next turn; attacks against you have Advantage"})
    e["attack_rolls"] += 1
    if atk.get("light"):
        e["light_used"] = e["light_used"] or atk["name"]
    return facts


def adv_sources(rules, a, t, atk, mode, ct=None):
    adv, dis = [], []
    if a.get("reckless") and attack_ability(atk) == "str":
        adv.append("Reckless Attack")
    if t.get("reckless"):
        adv.append("target used Reckless Attack")
    v = a.get("vex")
    if v and v.get("target") == t["id"]:
        adv.append("Vex (weapon mastery)")
    g = a["conditions"].get("grappled")
    if g and g.get("source") != t["id"]:
        dis.append("attacker Grappled (target is not the grappler)")
    if t.get("faerie_fire") and "blinded" not in rules.conds(a):
        adv.append("target outlined by Faerie Fire")
    if a.get("sapped_by"):
        dis.append("Sapped (weapon mastery)")
    if t.get("adv_next_attack_by"):
        adv.append("target resisted Stunning Strike: next attack against it has Advantage")
    if has(t, "speedy") and getattr(rules, "_cur_opportunity", False):
        dis.append("target has Speedy: Opportunity Attacks against it have Disadvantage")
    ef = effect(a, "reduce")
    if ef and attack_ability(atk) == "str":
        pass
    return adv, dis


def ability_mod_for(a, atk):
    ab = atk.get("ability")
    return a["abilities"][ab]["mod"] if ab in a["abilities"] else 0


def strip_positive_mod(atk):
    """Light-weapon extra attack: no ability modifier on damage unless negative (SRD 'Nick' / Two-Weapon text)."""
    atk = copy.deepcopy(atk)
    for p in atk["damage"]:
        d = p.get("dice") or ""
        m = re.match(r"^(.*?)([+-]\d+)$", d)
        if m and int(m.group(2)) > 0:
            p["dice"] = m.group(1)
    return atk


def house_rule_on(a, rule):
    """FB-20: opt-in table house rules, per character (OFF by default). Sources: combatant['house_rules'] or table_settings house_rules[{id}]."""
    if rule in (a.get("house_rules") or []):
        return True
    return rule in settings.house_rules_for(a.get("id"), a.get("creature_id"))


def tavern_brawler_dice(a, atk, parts):
    """Tavern Brawler: reroll a 1 on an Unarmed Strike damage die (must use the new roll) = the `ro1` dice modifier."""
    if has(a, "tavern_brawler") and atk.get("unarmed"):
        for p in parts:
            if p.get("dice") and "d" in p["dice"] and "ro1" not in p["dice"] and not p.get("label") and not p.get("negative"):   # only the Unarmed Strike's own die (not Hand of Harm / extra / rage parts)
                import re as _re
                p["dice"] = _re.sub(r"(\d*d\d+)", r"\1ro1", p["dice"], count=1)
    return parts


def damage_parts(rules, a, t, atk, is_attack_action_hit, opportunity=False, bonus_action=False, hew=False):
    """Extra damage parts from features: [{dice,type,label,negative?}]. The weapon's own dice come from rules._damage_parts."""
    parts = []
    typ = atk["damage"][0]["type"] if atk.get("damage") else "bludgeoning"
    if a.get("rage") and attack_ability(atk) == "str":
        parts.append({"dice": str(a["rage"]["damage"]), "type": typ, "label": "rage"})
    if has(a, "gwm_heavy") and atk.get("heavy") and is_attack_action_hit and not opportunity and not bonus_action and not hew:
        parts.append({"dice": str(a["pb"]), "type": typ, "label": "GWM (Heavy Weapon Mastery)"})
    hm = a.get("hunters_mark")
    if hm and hm.get("target") == t["id"]:
        parts.append({"dice": "1d6", "type": "force", "label": "Hunter's Mark"})
    en = effect(a, "enlarge")
    if en and (atk.get("weapon") or atk.get("name") == "Unarmed Strike"):
        parts.append({"dice": "1d4", "type": typ, "label": "Enlarge"})
    rd = effect(a, "reduce")
    if rd and (atk.get("weapon") or atk.get("name") == "Unarmed Strike"):
        parts.append({"dice": "1d4", "type": typ, "label": "Reduce", "negative": True})
    return parts


def after_attack(rules, a, t, atk, info):
    """Mastery effects, Vex bookkeeping, Hew readiness, Rage maintenance. info = hit, crit, dealt, mode, push, opportunity, bonus_action, hew."""
    facts = []
    if a.get("rage") and t["side"] != a["side"]:
        a["rage"]["maintained"] = True
    v = a.get("vex")
    if v and v.get("target") == t["id"] and info.get("had_vex_adv"):
        a.pop("vex", None)
    a.pop("sapped_by", None) if a.get("sapped_by") else None
    t.pop("adv_next_attack_by", None) if t.get("adv_next_attack_by") else None
    mast = mastery_of(a, atk)
    mod = ability_mod_for(a, atk)
    typ = atk["damage"][0]["type"] if atk.get("damage") else "bludgeoning"
    if mast == "graze" and not info["hit"] and mod > 0:
        res = rules.apply_damage(t, {typ: mod}, source=a["id"], melee_within_5=True, nonlethal=bool(info.get("nonlethal")))      # FB-164: knock-out carries to Graze
        facts.append({"type": "mastery_graze", "attacker": a["id"], "target": t["id"], "damage": mod, "damage_type": typ, "rule": "SRD Graze: damage equal to the ability modifier used"})
        facts += res["facts"]
    if info["hit"] and info.get("dealt", 0) > 0:
        if mast == "vex":
            a["vex"] = {"target": t["id"], "turns_left": 2}
            facts.append({"type": "mastery_vex", "attacker": a["id"], "target": t["id"], "note": "Advantage on your next attack roll against it before the end of your next turn"})
        if mast == "slow":
            t["speed_penalty"] = max(t.get("speed_penalty", 0), 10); t["slowed_by"] = a["id"]
            facts.append({"type": "mastery_slow", "target": t["id"], "speed_reduced_ft": 10})
    if info["hit"]:
        if mast == "push":
            if info.get("push"):
                facts += push_creature(rules, a, t, 10, "Push mastery")
            else:
                facts.append({"type": "MASTERY_OPTION", "mastery": "push", "target": t["id"], "note": "player may push it up to 10 ft straight away (Large or smaller): re-run with --push"})
        if mast == "sap":
            t["sapped_by"] = a["id"]
            facts.append({"type": "mastery_sap", "target": t["id"], "note": "Disadvantage on its next attack roll before the start of your next turn"})
        if mast == "topple":
            dc = 8 + mod + a["pb"]
            sv = rules.save(t, "con", dc, context="vs Topple")
            facts += sv["facts"]
            if not sv["success"]:
                facts += rules.add_condition(t, "prone", source=a["id"], ends="manual")
        if mast in ("cleave", "nick"):
            facts.append({"type": "MASTERY_OPTION", "mastery": mast, "note": "extra attack option; use resolve-attack for the second target / bonus-free attack"})
    if info["hit"] and has(a, "tavern_brawler") and atk.get("unarmed") and info.get("attack_action"):
        e_ = econ(a)                                    # 2024 PHB Tavern Brawler "Push": Unarmed hit as part of the Attack action, once per turn, 5 ft away (no save, any size)
        if e_.get("tb_push_used"):
            if info.get("push"):
                facts.append({"type": "ECONOMY", "fact": "TAVERN_BRAWLER_PUSH_ONCE_PER_TURN", "by": a["id"]})
        elif info.get("push"):
            e_["tb_push_used"] = True
            facts += push_creature(rules, a, t, 5, "Tavern Brawler push")
        else:
            facts.append({"type": "TAVERN_BRAWLER_PUSH_OPTION", "target": t["id"], "note": "may also push it 5 ft straight away, once per turn (re-run with --push)"})
    if info["hit"] and info.get("dealt", 0) > 0 and (atk.get("unarmed") or atk.get("monk_weapon")):
        facts += monk_riders(rules, a, t, atk, info)
    melee = atk.get("attack_kind", "melee") in ("melee", "melee_or_ranged") and info.get("mode") == "melee" and atk.get("weapon")
    if has(a, "gwm_hew") and melee and (info.get("crit") or (info["hit"] and t["hp"] <= 0)) and not info.get("hew"):
        a["hew"] = atk["name"]
        facts.append({"type": "HEW_AVAILABLE", "who": a["id"], "weapon": atk["name"], "note": "one more attack with the same weapon as a Bonus Action (resolve-attack --hew)"})
    if has(a, "crushing_throw") and a.get("rage") and atk.get("thrown") and info.get("mode") == "ranged" and info["hit"]:
        facts.append({"type": "note", "note": "Crushing Throw: Rage damage already applied once (the DM's ruling: never added twice)"})
    return facts


# ------------------------------------------------------------------ pushing / forced movement
def push_creature(rules, a, t, feet, why):
    if SIZES.index(t.get("size", "Medium")) > SIZES.index("Large") and why == "Push mastery":
        return [{"type": "push_failed", "target": t["id"], "reason": "too large (Large or smaller only)"}]
    if not a.get("pos") or not t.get("pos"):
        return [{"type": "NEEDS_DM_RULING", "topic": "push", "detail": "positions not tracked", "blocking": False}]
    fa, ft = rules.fp(a), rules.fp(t)
    best = min(((grid.dist_ft(x, y, "simple"), x, y) for x in fa for y in ft), key=lambda z: z[0])
    (ac_, ar_), (tc_, tr_) = grid.parse(best[1]), grid.parse(best[2])
    dc_ = (tc_ > ac_) - (tc_ < ac_)
    dr_ = (tr_ > ar_) - (tr_ < ar_)
    if dc_ == 0 and dr_ == 0:
        return []
    n = t["size"] and grid.SIZE_N.get(t["size"], 1) if rules.fp_enabled(t) else 1
    cur = t["pos"]
    moved = 0
    occ = rules.occupied(exclude=t["id"])
    for _ in range(feet // 5):
        c0, r0 = grid.parse(cur)
        nxt = (c0 + dc_, r0 + dr_)
        if not grid.in_bounds(*nxt):
            break
        lab = grid.label(*nxt)
        if not grid.footprint_ok(lab, n, rules.enc.get("terrain"), occ):
            break
        cur = lab; moved += 5
    t["pos"] = cur
    return [{"type": "pushed", "target": t["id"], "feet": moved, "to": cur, "source": why, "provokes_opportunity_attacks": False}]


# ------------------------------------------------------------------ grapple / shove / escape
def _free_hands(c):
    held = c.get("held")
    if held is None:
        return 2
    used = 0
    for h in held:
        used += 2 if h.get("two_handed") else 1
    return max(0, 2 - used)


def set_held(c, atk_list):
    c["held"] = [{"name": a["name"], "two_handed": bool(a.get("two_handed"))} for a in atk_list]


def unarmed_options(rules, a, t, kind, push=False, d20=None, attack_roll=None):
    """SRD Unarmed Strike: Grapple / Shove. Replaces one attack of the Attack action."""
    name = "Grapple" if kind == "grapple" else "Shove"
    if a["dead"] or a["hp"] <= 0 or rules.is_incapacitated(a):
        return fail(a, {"type": "cannot_attack", "who": a["id"], "reason": "down or incapacitated"})
    dist = rules.dist(a, t)
    reach = 5 + a.get("reach_bonus", 0)
    if dist is not None and dist > reach:
        return fail(a, {"type": "OUT_OF_RANGE", "attacker": a["id"], "target": t["id"], "distance_ft": dist, "reach_ft": reach})
    if size_idx(t) > size_idx(a) + 1:
        return fail(a, {"type": "TOO_BIG", "fact": "TARGET_MORE_THAN_ONE_SIZE_LARGER", "by": a["id"], "target": t["id"], "rule": "SRD Unarmed Strike: no more than one size larger"})
    if kind == "grapple" and _free_hands(a) < 1:
        return fail(a, {"type": "NO_FREE_HAND", "fact": "NO_FREE_HAND", "by": a["id"], "held": [h["name"] for h in a.get("held", [])],
                        "note": "SRD: you need a hand free to grab. Stow or drop the weapon first (`wield ID none`, a free object interaction)."})
    blk = check_attack_allowed(rules, a, t, {"name": "Unarmed Strike", "light": False}, grapple_slot=True)
    if blk:
        return blk
    facts = commit_attack(rules, a, {"name": "Unarmed Strike"})
    mod = a["abilities"]["str"]["mod"]
    if has(a, "martial_arts"):                  # SRD Dexterous Attacks: DEX may replace STR for the Grapple/Shove save DC
        mod = max(mod, a["abilities"]["dex"]["mod"])
    dc = 8 + mod + a["pb"]
    if a.get("rage"):
        a["rage"]["maintained"] = True
    # the target chooses Strength or Dexterity: the engine picks the better save for it
    ts = {ab: t["abilities"][ab]["save"] for ab in ("str", "dex")}
    ab = max(ts, key=lambda k: ts[k])
    sv = rules.save(t, ab, dc, context=f"vs {name}")
    facts += sv["facts"]
    facts.append({"type": "unarmed_option", "attacker": a["id"], "target": t["id"], "option": kind, "dc": dc, "save_ability": ab, "success": sv["success"]})
    if a.get("rage") and t["side"] != a["side"]:
        a["rage"]["maintained"] = True
    if sv["success"]:
        return {"ok": True, "facts": facts, "success": False, "summary": f"{a['name']} tries to {kind} {t['name']}: resisted ({ab.upper()} save {sv['total']} vs DC {dc})"}
    if kind == "grapple":
        facts += rules.add_condition(t, "grappled", source=a["id"], rounds=None, ends="manual", escape_dc=dc)
        return {"ok": True, "facts": facts, "success": True, "summary": f"{a['name']} grapples {t['name']} (escape DC {dc})"}
    if push:
        facts += push_creature(rules, a, t, 5, "Shove")
        how = "shoved 5 ft"
    else:
        facts += rules.add_condition(t, "prone", source=a["id"], ends="manual")
        how = "knocked Prone"
    return {"ok": True, "facts": facts, "success": True, "summary": f"{a['name']} shoves {t['name']}: {how}"}


def escape_grapple(rules, c, d20=None):
    g = c["conditions"].get("grappled")
    if not g:
        return fail(c, {"type": "NOT_AVAILABLE", "fact": "NOT_GRAPPLED", "by": c["id"]})
    blk = spend(rules, c, "action", "Escape grapple")
    if blk:
        return fail(c, blk)
    dc = g.get("escape_dc") or 10
    sk = c.get("skills", {})
    opts = {"athletics": sk.get("athletics", c["abilities"]["str"]["mod"]), "acrobatics": sk.get("acrobatics", c["abilities"]["dex"]["mod"])}
    pick = max(opts, key=lambda k: opts[k])
    ab = "str" if pick == "athletics" else "dex"
    res = rules.check(c, ab, dc=dc, skill_bonus=opts[pick] - c["abilities"][ab]["mod"], d20=d20, reason=f"escape grapple ({pick})")
    if res["success"]:
        res["facts"] += rules.remove_condition(c, "grappled")
    res["summary"] = f"{c['name']} {'breaks free' if res['success'] else 'fails to break free'} ({pick} {res['total']} vs DC {dc})"
    return res


def grapple_drag_cost(rules, c):
    """Number of extra feet per foot moved while dragging grappled creatures (SRD Grappled: Movable)."""
    extra = 0
    for o in rules.enc["combatants"].values():
        g = o["conditions"].get("grappled")
        if g and g.get("source") == c["id"] and not o["dead"]:
            tiny = o.get("size") == "Tiny" or size_idx(o) <= size_idx(c) - 2
            if not tiny:
                extra = 1
    return extra


def drag_grappled(rules, c, old_pos):
    facts = []
    for o in rules.enc["combatants"].values():
        g = o["conditions"].get("grappled")
        if g and g.get("source") == c["id"] and not o["dead"] and o is not c:
            o["pos"] = old_pos if not rules.fp_enabled(c) else old_pos
            facts.append({"type": "dragged", "target": o["id"], "to": o["pos"]})
    return facts


# ------------------------------------------------------------------ flight & falling
def can_fly(c):
    return c.get("speed", {}).get("fly", 0) > 0 and (c.get("armor_worn_class") not in ("medium", "heavy") if has(c, "fairy_flight") else True)


def check_fall(rules, c):
    """SRD Flying: you fall if Incapacitated or Prone, or your Fly Speed is reduced to 0 (unless you can hover)."""
    if c.get("elevation", 0) <= 0 or c.get("hover"):
        return []
    conds = rules.conds(c)
    if not (conds & {"incapacitated", "prone"}) and rules.speed_of(c, "fly") > 0:
        return []
    h = c["elevation"]
    n = min(20, h // 10)
    facts = [{"type": "falls", "who": c["id"], "feet": h}]
    c["elevation"] = 0
    if n:
        r = rules.r.roll(f"{n}d6", who=c["id"], context=f"falling {h} ft")
        dmg = r["total"]
        if has(c, "slow_fall") and not c.get("reaction_used"):
            red = min(dmg, 5 * (c.get("level") or 1)); dmg -= red; c["reaction_used"] = True
            facts.append({"type": "slow_fall", "who": c["id"], "reduced_by": red})
        res = rules.apply_damage(c, {"bludgeoning": dmg}, source="fall")
        facts.append({"type": "fall_damage", "who": c["id"], "dice": f"{n}d6", "total": dmg, "rolled": r["total"]})
        facts += res["facts"]
    facts += rules.add_condition(c, "prone", source="landing", ends="manual") if "prone" not in c["conditions"] and not c["dead"] else []
    return facts


# ------------------------------------------------------------------ checks / saves hooks
def check_adv(rules, c, ability, skill=None, intimidation=False):
    adv, dis, bonus_dice = [], [], []
    pz = (c.get("conditions") or {}).get("poisoned")
    if pz is not None:                                            # FB-151: SRD 5.2 Poisoned = Disadvantage on ability checks (drunk is logged as Poisoned)
        src = (pz.get("source") if isinstance(pz, dict) else None) or ""
        dis.append("Poisoned" + (f" ({src[:40]})" if src else ""))
    if ability == "str":
        if c.get("rage"):
            adv.append("Rage (Strength Advantage)")
        if effect(c, "enlarge"):
            adv.append("Enlarge")
        if effect(c, "reduce"):
            dis.append("Reduce")
    if (skill == "intimidation" or intimidation) and effect(c, "booming_voice"):
        adv.append("Thaumaturgy: Booming Voice")
    g = effect(c, "guidance")
    if g and not g.get("used"):
        bonus_dice.append(("1d4", "Guidance"))
    return adv, dis, bonus_dice


def save_adv(rules, c, ability):
    adv, dis = [], []
    if ability == "str":
        if c.get("rage"):
            adv.append("Rage (Strength Advantage)")
        if effect(c, "enlarge"):
            adv.append("Enlarge")
        if effect(c, "reduce"):
            dis.append("Reduce")
    if ability == "dex" and has(c, "danger_sense") and not rules.is_incapacitated(c):
        adv.append("Danger Sense")
    if ability == "con" and c.get("concentration_check") and False:
        pass
    return adv, dis


# ------------------------------------------------------------------ spells as engine features
def cast_feature(rules, c, key, sp, targets, slot=None, d20=None, player_saves=None, option=None):
    eng = sp["engine"]
    if c.get("rage"):
        return fail(c, {"type": "ECONOMY", "fact": "RAGE_BLOCKS_SPELLS", "by": c["id"], "spell": key, "rule": "SRD Rage: you can't cast spells"})
    cast_time = sp.get("casting", "action")
    cast_time = cast_time if cast_time in ("bonus", "reaction", "action") else "action"
    blk = check_slot(rules, c, cast_time, f"Cast {key}")
    if blk:
        return fail(c, blk)
    facts = []
    # cost: free-use resource (Fairy Magic) or a spell slot
    if sp.get("uses") and c.get("uses", {}).get(sp["uses"], 0) > 0:
        spend_resource(c, sp["uses"])
        facts.append({"type": "resource_spent", "who": c["id"], "resource": sp["uses"], "left": c["uses"][sp["uses"]]})
    elif sp.get("slot", 0) > 0:
        lvl = slot or sp["slot"]
        have = c.get("slots", {}).get(str(lvl), 0)
        if have <= 0:
            if sp.get("uses"):
                return fail(c, {"type": "NO_RESOURCE_LEFT", "fact": "NO_RESOURCE_LEFT", "by": c["id"], "resource": sp["uses"], "left": 0})
            return fail(c, {"type": "NO_SLOT", "who": c["id"], "level": lvl})
        c["slots"][str(lvl)] = have - 1
        facts.append({"type": "slot_spent", "who": c["id"], "level": lvl, "left": c["slots"][str(lvl)]})
    elif sp.get("uses"):
        return fail(c, {"type": "NO_RESOURCE_LEFT", "fact": "NO_RESOURCE_LEFT", "by": c["id"], "resource": sp["uses"], "left": 0})
    spend(rules, c, cast_time, f"Cast {key}")
    if sp.get("concentration"):
        facts += begin_concentration(rules, c, key)
    dc = c.get("spell_dc") or 10
    tg = [rules.c(t) for t in (targets or [])]
    rnd = rules.enc["round"]
    if eng == "faerie_fire":
        lines = []
        for t in tg:
            sv = rules.save(t, "dex", dc, d20=(player_saves or {}).get(t["id"]), context="vs Faerie Fire")
            facts += sv["facts"]
            if not sv["success"]:
                t["faerie_fire"] = {"by": c["id"], "expires_round": rnd + 10}
                facts.append({"type": "outlined", "target": t["id"], "spell": "Faerie Fire", "note": "attack rolls against it have Advantage if the attacker can see it; it can't benefit from Invisible"})
            lines.append(sv["summary"])
        return {"ok": True, "facts": facts, "summary": f"{c['name']} casts Faerie Fire (DC {dc}): " + "; ".join(lines)}
    if eng == "grease":
        lines = []
        for t in tg:
            sv = rules.save(t, "dex", dc, d20=(player_saves or {}).get(t["id"]), context="vs Grease")
            facts += sv["facts"]
            if not sv["success"]:
                facts += rules.add_condition(t, "prone", source=f"{c['id']}:Grease", ends="manual")
            lines.append(sv["summary"])
        facts.append({"type": "note", "note": "Grease: the 10-ft square is Difficult Terrain for 1 minute; creatures entering/ending turns there make the save (DM tracks the area)"})
        return {"ok": True, "facts": facts, "summary": f"{c['name']} casts Grease (DC {dc}): " + "; ".join(lines)}
    if eng == "enlarge_reduce":
        mode = (option or "enlarge").lower()
        if mode not in ("enlarge", "reduce"):
            return fail(c, {"type": "BAD_OPTION", "fact": "OPTION_MUST_BE_enlarge_OR_reduce"})
        t = tg[0] if tg else c
        willing = t["side"] == c["side"]
        if not willing:
            sv = rules.save(t, "con", dc, d20=(player_saves or {}).get(t["id"]), context="vs Enlarge/Reduce")
            facts += sv["facts"]
            if sv["success"]:
                return {"ok": True, "facts": facts, "summary": f"{t['name']} resists Enlarge/Reduce"}
        idx = size_idx(t) + (1 if mode == "enlarge" else -1)
        idx = max(0, min(len(SIZES) - 1, idx))
        t.setdefault("effects", {})[mode] = {"by": c["id"], "concentration": True, "size_from": t["size"], "expires_round": rnd + 10}
        t["size"] = SIZES[idx]
        if mode == "enlarge" and idx >= 3:
            t["footprint"] = t.get("footprint", False)
        facts.append({"type": "size_changed", "target": t["id"], "effect": mode, "size": t["size"], "note": "Str checks/saves " + ("Advantage, +1d4 weapon/Unarmed damage" if mode == "enlarge" else "Disadvantage, -1d4 weapon/Unarmed damage (min 1)")})
        return {"ok": True, "facts": facts, "summary": f"{c['name']} casts Enlarge/Reduce ({mode}) on {t['name']}: now {t['size']}"}
    if eng == "shield":
        c["shield_bonus"] = 5
        facts.append({"type": "shield", "who": c["id"], "ac_bonus": 5, "until": "the start of your next turn", "note": "+5 AC including against the triggering attack; no damage from Magic Missile"})
        return {"ok": True, "facts": facts, "summary": f"{c['name']} raises Shield (+5 AC until the start of their next turn)"}
    if eng == "hunters_mark":
        if not tg:
            return fail(c, {"type": "NEEDS_TARGET", "fact": "TARGET_REQUIRED", "by": c["id"]})
        c["hunters_mark"] = {"target": tg[0]["id"]}
        facts.append({"type": "hunters_mark", "who": c["id"], "target": tg[0]["id"], "note": "extra 1d6 Force damage whenever you hit it with an attack roll; Advantage on Perception/Survival to find it"})
        return {"ok": True, "facts": facts, "summary": f"{c['name']} marks {tg[0]['name']} as their quarry"}
    if eng == "bless":
        lvl = slot or sp.get("slot", 1)
        n = 3 + max(0, (lvl or 1) - 1)
        chosen = (tg or [c])[:n]
        for t in chosen:
            t.setdefault("effects", {})["bless"] = {"by": c["id"], "concentration": True, "expires_round": rnd + 10}
        facts.append({"type": "bless", "targets": [t["id"] for t in chosen], "note": "each adds 1d4 to attack rolls and saving throws for 1 minute"})
        return {"ok": True, "facts": facts, "summary": f"{c['name']} casts Bless on {', '.join(t['name'] for t in chosen)}"}
    if eng == "thaumaturgy":
        opt = (option or "booming_voice").lower()
        if opt == "booming_voice":
            c.setdefault("effects", {})["booming_voice"] = {"by": c["id"], "expires_round": rnd + 10}
            facts.append({"type": "booming_voice", "who": c["id"], "note": "Advantage on Charisma (Intimidation) checks for 1 minute; at the DM's table also on Strength-based Intimidation"})
        else:
            facts.append({"type": "thaumaturgy", "who": c["id"], "effect": opt})
        return {"ok": True, "facts": facts, "summary": f"{c['name']} uses Thaumaturgy ({opt})"}
    if eng == "guidance":
        t = tg[0] if tg else c
        t.setdefault("effects", {})["guidance"] = {"by": c["id"], "concentration": True, "expires_round": rnd + 10}
        return {"ok": True, "facts": facts + [{"type": "guidance", "target": t["id"], "note": "+1d4 to one ability check within the minute"}], "summary": f"{c['name']} casts Guidance on {t['name']}"}
    if eng in ("druidcraft", "mending"):
        return {"ok": True, "facts": facts + [{"type": "cantrip_flavour", "who": c["id"], "spell": key, "note": "no combat effect"}], "summary": f"{c['name']} casts {key}"}
    return {"ok": True, "facts": facts + [{"type": "NEEDS_DM_RULING", "topic": "spell effect", "detail": f"{key}: no engine handler", "blocking": False}], "summary": f"{c['name']} casts {key}"}


# ------------------------------------------------------------------ turn hooks
def on_turn_start(rules, c):
    facts = []
    reset_turn(c)
    c.pop("hew", None)
    c.pop("shield_bonus", None)
    rnd = rules.enc["round"]
    # effects owned by sappers/slowers expire at the start of THEIR next turn
    for o in rules.enc["combatants"].values():
        st_ = o["conditions"].get("stunned")
        if st_ and st_.get("stunned_by") == c["id"]:
            facts += rules.remove_condition(o, "stunned")
        if o.get("adv_next_attack_by") == c["id"]:
            o.pop("adv_next_attack_by", None)
        if o.get("sapped_by") == c["id"]:
            o.pop("sapped_by", None)
        if o.get("slowed_by") == c["id"]:
            o.pop("slowed_by", None); o["speed_penalty"] = 0
    for k, ef in list((c.get("effects") or {}).items()):
        if ef.get("expires_round") is not None and rnd >= ef["expires_round"]:
            facts += remove_effect(rules, c, k)
    ff = c.get("faerie_fire")
    if ff and rnd >= ff.get("expires_round", 10 ** 9):
        c.pop("faerie_fire"); facts.append({"type": "effect_ended", "target": c["id"], "effect": "Faerie Fire"})
    if c.get("rage"):
        if c["rage"].get("version", "2024") != "2014":
            c["rage"]["maintained"] = False                      # 2024: only what you do ON your turn extends it
        # 2014 (FB-23): "attacked a hostile creature since your last turn" includes an Opportunity Attack made between turns, so keep the flag
        c["rage"]["rounds"] += 1
        mr = c["rage"].get("max_rounds", 100)
        if (c["rage"]["rounds"] > mr) if c["rage"].get("version", "2024") == "2024" else (c["rage"]["rounds"] >= mr):
            facts += rage_end(rules, c, "10 minutes elapsed" if mr == 100 else "1 minute elapsed (2014 Rage)")
    return facts


def on_turn_end(rules, c):
    facts = []
    r = c.get("rage")
    if r:
        r["turns_ended"] += 1
        if r.get("version", "2024") == "2014":
            # 2014 Rage (SRD 5.1, Barbarian: Rage): "It ends early if you are knocked unconscious or if your turn ends and you haven't attacked a hostile creature since your last turn or taken damage since then."
            if c["hp"] <= 0 or "unconscious" in c["conditions"]:
                facts += rage_end(rules, c, "knocked unconscious")
            elif (c.get("armor_worn") or "") in HEAVY_ARMOR:
                facts += rage_end(rules, c, "donned Heavy armor")
            elif not (r["maintained"] or r.get("hurt")):
                facts += rage_end(rules, c, "your turn ended and you had not attacked a hostile creature or taken damage since your last turn (2014 Rage)")
            else:
                r["maintained"] = False; r["hurt"] = False
        elif rules.is_incapacitated(c):
            facts += rage_end(rules, c, "Incapacitated")
        elif (c.get("armor_worn") or "") in HEAVY_ARMOR:
            facts += rage_end(rules, c, "donned Heavy armor")
        elif r["turns_ended"] >= 2 and not r["maintained"]:
            facts += rage_end(rules, c, "no attack roll, forced save or Bonus Action to extend it this turn")
        else:
            r["maintained"] = False if r["turns_ended"] >= 1 else r["maintained"]
    v = c.get("vex")
    if v:
        v["turns_left"] -= 1
        if v["turns_left"] <= 0:
            c.pop("vex", None)
    c.pop("hew", None)
    return facts


# ------------------------------------------------------------------ end-of-turn prompts (v2.1, FB-1)
def end_turn_prompts(rules, c):
    """What the player can still keep alive when the turn ends.  Blocking prompts for Rage (what is at risk) and for timed effects that lapse at the start of the next turn."""
    out = []
    r = c.get("rage")
    if r:
        ver = r.get("version", "2024")
        at_risk = (not r["maintained"] and not r.get("hurt")) if ver == "2014" else (r["turns_ended"] + 1 >= 2 and not r["maintained"])
        e = econ(c)
        if at_risk and c["hp"] > 0 and not rules.is_incapacitated(c):
            ways = []
            if e["action"] is None or e.get("attacks_left", 0) > 0 or e.get("extra_actions", 0) > 0:
                ways.append("an attack roll against a hostile creature")
            if ver == "2024" and e["bonus"] is None:
                ways.append("a Bonus Action")
            rule = ("2024 Rage (SRD 5.2.1): ends at the end of this turn unless since your last turn you made an attack roll against an enemy, forced an enemy to make a saving throw, or took a Bonus Action"
                    if ver == "2024" else "2014 Rage (SRD 5.1): ends because your turn is ending and you have not attacked a hostile creature or taken damage since your last turn")
            if ways:
                out.append({"type": "PROMPT", "kind": "rage", "who": c["id"], "text": f"{c['name']}'s Rage ends with this turn.", "rule": rule, "ways": ways, "answer_with": "--extend rage | --let-lapse"})
    rnd = rules.enc["round"]
    for k, ef in (c.get("effects") or {}).items():
        if ef.get("expires_round") is not None and ef["expires_round"] <= rnd + 1:
            out.append({"type": "PROMPT", "kind": "timed_effect", "who": c["id"], "effect": k, "text": f"{k} ends at the start of {c['name']}'s next turn.", "answer_with": f"--extend {k} | --let-lapse"})
    if c.get("concentrating") and not (c.get("effects") or {}):
        pass
    return out


def apply_extend(rules, c, key):
    key = key.lower()
    if key == "rage":
        r = c.get("rage")
        if not r:
            return fail(c, {"type": "NOT_AVAILABLE", "fact": "NOT_RAGING", "by": c["id"]})
        if r.get("version", "2024") == "2014":
            return fail(c, {"type": "NOT_AVAILABLE", "fact": "2014_RAGE_CANNOT_BE_EXTENDED_BY_ACTION", "by": c["id"], "rule": "2014 Rage is kept alive only by attacking a hostile creature or taking damage"})
        if r["maintained"]:
            return {"ok": True, "facts": [{"type": "rage_extended", "who": c["id"], "how": "already kept alive this turn"}], "summary": "Rage already maintained"}
        return rage_extend(rules, c)
    ef = (c.get("effects") or {}).get(key)
    if ef and ef.get("extendable"):
        ef["expires_round"] = ef["expires_round"] + 1
        return {"ok": True, "facts": [{"type": "effect_extended", "who": c["id"], "effect": key}], "summary": f"{key} extended"}
    return fail(c, {"type": "NOT_AVAILABLE", "fact": "CANNOT_EXTEND", "by": c["id"], "effect": key})


# ------------------------------------------------------------------ use-move dispatcher (the engine side of "I rage", "I dash", "I shove him")
def use_move(rules, c, move_id, target=None, option=None, d20=None, targets=None, **kw):
    import moves
    mv = moves.get(move_id)
    eng = mv.get("engine")
    mids = set(c.get("move_ids") or [])
    if strict(c) and mids and mv["id"] not in mids and mv["kind"] not in ("skill_check",) and mv["id"] not in ("attack", "dash", "disengage", "dodge", "help", "hide", "search", "influence", "ready", "utilize", "study", "magic", "stand_up", "escape_grapple", "grapple", "shove", "opportunity_attack", "fly"):
        return fail(c, {"type": "NOT_KNOWN", "fact": "MOVE_NOT_ON_THIS_CREATURES_LIST", "by": c["id"], "move": mv["id"]})
    t = rules.c(target) if target else None
    facts = []
    if eng == "rage":
        return rage_start(rules, c)
    if eng == "rage_extend":
        return rage_extend(rules, c)
    if eng == "reckless":
        if not has(c, "reckless_attack"):
            return fail(c, {"type": "NOT_KNOWN", "fact": "NO_RECKLESS_ATTACK", "by": c["id"]})
        c["reckless_pending"] = True
        return {"ok": True, "facts": [{"type": "reckless_declared", "who": c["id"], "note": "applies to your first attack roll this turn"}], "summary": f"{c['name']} will attack recklessly"}
    if eng in ("dash", "disengage", "dodge", "help", "search", "hide", "ready", "utilize", "study", "magic", "influence"):
        label = mv["name"]
        b = spend(rules, c, "action", label)
        if b:
            return fail(c, b)
        if eng == "dash":
            c["dashed"] = True
        elif eng == "disengage":
            c["disengaged"] = True
        elif eng == "dodge":
            c["dodging"] = True
        elif eng == "help":
            c["helping"] = target
        return {"ok": True, "facts": [{"type": "action_taken", "who": c["id"], "action": label}], "summary": f"{c['name']} takes the {label} action"}
    if eng == "wild_shape":                                                # FB-76
        import wildshape
        return wildshape.use(rules, c, option)
    if eng == "second_wind":
        return second_wind(rules, c)
    if eng == "action_surge":
        return action_surge(rules, c)
    if eng == "martial_arts":
        if t is None:
            return fail(c, {"type": "NEEDS_TARGET", "fact": "TARGET_REQUIRED", "by": c["id"]})
        return monk_punch(rules, c, t, free=False, martial=True, d20=d20, dmg=kw.get("dmg"), stun=bool(kw.get("stun")), harm=bool(kw.get("harm")), push=bool(kw.get("push")),
                          harm_dmg=kw.get("harm_dmg"), d20_reroll=kw.get("d20_reroll"), nonlethal=bool(kw.get("nonlethal")), lethal=bool(kw.get("lethal")))
    if eng == "flurry":
        if t is None:
            return fail(c, {"type": "NEEDS_TARGET", "fact": "TARGET_REQUIRED", "by": c["id"]})
        return flurry_of_blows(rules, c, t, d20=d20, stun=bool(kw.get("stun")), harm=bool(kw.get("harm")), heal_target=kw.get("heal_target"), push=bool(kw.get("push")),
                               dmg=kw.get("dmg"), harm_dmg=kw.get("harm_dmg"), heal_dmg=kw.get("heal_dmg"), d20_reroll=kw.get("d20_reroll"),
                               nonlethal=bool(kw.get("nonlethal")), lethal=bool(kw.get("lethal")))
    if eng == "patient_defense":
        return patient_defense(rules, c, focus=(option == "focus"))
    if eng == "step_of_the_wind":
        return step_of_the_wind(rules, c, focus=(option == "focus"))
    if eng == "hand_of_healing":
        return hand_of_healing(rules, c, t or c)
    if eng == "stunning_strike" or eng == "hand_of_harm":
        return {"ok": True, "facts": [{"type": "info", "note": f"{mv['name']} is applied to a hit: add --stun / --harm to the attack (resolve-attack / turn)"}], "summary": f"{mv['name']}: declare it on the attack"}
    if eng in ("fly", "fly_rules"):
        return {"ok": True, "facts": [{"type": "info", "note": "to fly use `move <id> <cell> --fly --altitude N` (Fly Speed, ground Difficult Terrain ignored; altitude costs movement); you fall if Prone/Incapacitated/Fly Speed 0 unless you can hover"}],
                "summary": f"{c['name']} can fly (Fly Speed {c['speed'].get('fly', 0)} ft)"}
    if eng == "stand_up":
        if "prone" not in c["conditions"]:
            return fail(c, {"type": "NOT_AVAILABLE", "fact": "NOT_PRONE", "by": c["id"]})
        cost = rules.speed_of(c) // 2
        if rules.move_budget(c) + (cost) < cost:
            return fail(c, {"type": "NOT_AVAILABLE", "fact": "NOT_ENOUGH_MOVEMENT", "by": c["id"]})
        facts += rules.remove_condition(c, "prone")
        c["moved_ft"] += cost
        return {"ok": True, "facts": facts + [{"type": "stood_up", "who": c["id"], "cost_ft": cost}], "summary": f"{c['name']} stands up ({cost} ft of movement)"}
    if eng in ("grapple", "shove"):
        if t is None:
            return fail(c, {"type": "NEEDS_TARGET", "fact": "TARGET_REQUIRED", "by": c["id"]})
        return unarmed_options(rules, c, t, eng, push=bool(kw.get("push")), d20=d20)
    if eng == "escape_grapple":
        return escape_grapple(rules, c, d20)
    if eng in ("attack", "opportunity_attack", "two_weapon") or mv["kind"] == "weapon_attack":
        if t is None:
            return fail(c, {"type": "NEEDS_TARGET", "fact": "TARGET_REQUIRED", "by": c["id"]})
        name = kw.get("attack") or (mv["name"] if mv["kind"] == "weapon_attack" else None)
        return rules.resolve_attack(c, t, attack=name, opportunity=(eng == "opportunity_attack"), bonus_action=(eng == "two_weapon"),
                                    reckless=bool(kw.get("reckless")), push=bool(kw.get("push")), d20=d20, mode=kw.get("mode"),
                                    nonlethal=bool(kw.get("nonlethal")), lethal=bool(kw.get("lethal")))
    if mv["kind"] in ("spell", "cantrip"):
        return rules.cast(c, mv["name"], targets=targets or ([target] if target else []), option=option, d20=d20)
    if eng == "fairy_magic":
        return {"ok": True, "facts": [{"type": "info", "note": "use `cast` with Faerie Fire or Enlarge/Reduce (free once per Long Rest each)"}], "summary": "Fairy Magic: cast Faerie Fire / Enlarge-Reduce"}
    if mv["kind"] == "skill_check":
        return fail(c, {"type": "USE_CHECK", "fact": "SKILL_CHECKS_GO_THROUGH_resolve", "move": mv["id"], "note": "use `resolve` / `intent-parse` so the Difficulty Ladder and modifiers apply"})
    return {"ok": True, "facts": [{"type": "NEEDS_DM_RULING", "topic": "move", "detail": f"{mv['name']}: passive/feature with no active engine handler (engine key {eng})", "blocking": False}],
            "summary": f"{mv['name']}: no active handler"}


# ------------------------------------------------------------------ rests (operate on creature RECORDS so they work outside combat)
def rest_record(rec, kind, roller, hd=0):
    """Short rest: spend `hd` Hit Dice (roll die + CON each), Rage +1.  Long rest: full HP, resources, slots, half Hit Dice back, Exhaustion -1."""
    st = rec["stats"]
    facts = []
    res = rec["resources"]
    if kind == "short":
        hdres = res.get("Hit Dice")
        spent = min(hd, hdres["cur"]) if hdres else 0
        total = 0
        for _ in range(spent):
            r = roller.roll(f"1d{st['hit_dice']['die']}{st['abilities']['con']['mod']:+d}", who=rec["id"], context="short rest hit die")
            total += max(1, r["total"])
        if spent:
            hdres["cur"] -= spent
            st["hp"]["current"] = min(st["hp"]["max"], st["hp"]["current"] + total)
        for name, r_ in res.items():
            if r_.get("short_recover"):
                r_["cur"] = min(r_["max"], r_["cur"] + r_["short_recover"])
            elif r_.get("recharge") == "short":
                r_["cur"] = r_["max"]
        facts.append({"type": "short_rest", "who": rec["id"], "hit_dice_spent": spent, "healed": total, "hp": st["hp"]["current"]})
    else:
        st["hp"]["current"] = st["hp"]["max"]; st["hp"]["temp"] = 0
        for name, r_ in res.items():
            if r_.get("recharge") == "long_half":
                r_["cur"] = min(r_["max"], r_["cur"] + max(1, r_["max"] // 2))
            elif r_.get("recharge") in ("long", "short"):
                r_["cur"] = r_["max"]
        if rec.get("slots_max"):
            rec["slots"] = dict(rec["slots_max"])
        rec["conditions"] = [c for c in rec["conditions"] if c["name"] == "exhaustion" and c.get("level", 1) > 1 and not c.update(level=c.get("level", 1) - 1)]
        facts.append({"type": "long_rest", "who": rec["id"], "hp": st["hp"]["current"]})
    return facts


# ------------------------------------------------------------------ Monk (SRD 5.2.1) + Warrior of Mercy (secondary)
def martial_die_sides(c):
    lv = c.get("level") or 1
    return 6 if lv < 5 else 8 if lv < 11 else 10 if lv < 17 else 12


def focus_save_dc(c):
    return 8 + c["abilities"]["wis"]["mod"] + c["pb"]


def spend_focus(c, n=1):
    return spend_resource(c, "Focus Points", n)


def monk_riders(rules, a, t, atk, info):
    """Once per turn on a hit: Stunning Strike (opt-in) and Hand of Harm (opt-in). Each spends 1 Focus Point."""
    facts = []
    e = econ(a)
    if info.get("stun") and has(a, "stunning_strike"):
        if e.get("stun_used"):
            facts.append({"type": "ECONOMY", "fact": "STUNNING_STRIKE_ONCE_PER_TURN", "by": a["id"]})
        else:
            b = spend_focus(a)
            if b:
                facts.append(b)
            else:
                e["stun_used"] = True
                dc = focus_save_dc(a)
                sv = rules.save(t, "con", dc, context="vs Stunning Strike")
                facts += sv["facts"]
                if not sv["success"]:
                    facts += rules.add_condition(t, "stunned", source=a["id"], rounds=None, ends="manual", stunned_by=a["id"])
                    facts.append({"type": "stunned", "target": t["id"], "until": "the start of the monk's next turn", "dc_dm_only": dc})
                else:
                    t["speed_penalty"] = max(t.get("speed_penalty", 0), rules.speed_of(t) // 2); t["slowed_by"] = a["id"]; t["adv_next_attack_by"] = a["id"]
                    facts.append({"type": "stun_resisted", "target": t["id"], "note": "its Speed is halved until the start of the monk's next turn and the next attack against it has Advantage"})
    if info.get("harm") and has(a, "hand_of_harm") and atk.get("unarmed"):
        if e.get("harm_used"):
            facts.append({"type": "ECONOMY", "fact": "HAND_OF_HARM_ONCE_PER_TURN", "by": a["id"]})
        else:
            b = spend_focus(a)
            if b:
                facts.append(b)
            else:
                e["harm_used"] = True
                die = f"1d{martial_die_sides(a)}+{a['abilities']['wis']['mod']}"
                hd = info.get("harm_dmg")
                if hd:                                     # FB-20: the player rolled it
                    r = rules.r.player_roll(die, list(hd), who=a["id"], context=f"Hand of Harm vs {t['id']}")
                else:
                    r = rules.r.roll(die, who=a["id"], context=f"Hand of Harm vs {t['id']}")
                res = rules.apply_damage(t, {"necrotic": r["total"]}, source=a["id"], nonlethal=bool(info.get("nonlethal")))      # FB-164: part of the same knock-out blow
                facts.append({"type": "hand_of_harm", "attacker": a["id"], "target": t["id"], "dice": die, "total": r["total"]})
                facts += res["facts"]
    return facts


def hand_of_healing(rules, a, t, free=False, dmg=None):
    if not has(a, "hand_of_healing"):
        return fail(a, {"type": "NOT_KNOWN", "fact": "NO_HAND_OF_HEALING", "by": a["id"]})
    if not free:
        b = spend(rules, a, "action", "Hand of Healing")
        if b:
            return fail(a, b)
        r_ = spend_focus(a)
        if r_:
            a["econ"]["action"] = None; a["action_used"] = False
            return fail(a, r_)
    die = f"1d{martial_die_sides(a)}+{a['abilities']['wis']['mod']}"
    if dmg:
        r = rules.r.player_roll(die, list(dmg), who=a["id"], context=f"Hand of Healing -> {t['id']}")
    else:
        r = rules.r.roll(die, who=a["id"], context=f"Hand of Healing -> {t['id']}")
    res = rules.heal(t, r["total"], source=a["id"])
    res["facts"].insert(0, {"type": "hand_of_healing", "by": a["id"], "target": t["id"], "dice": die, "total": r["total"], "free_in_flurry": free})
    return res


def monk_punch(rules, a, t, free=True, d20=None, dmg=None, stun=False, harm=False, push=False, martial=False, harm_dmg=None, d20_reroll=None, nonlethal=False, lethal=False):
    atk = next((x for x in a["attacks"] if x.get("unarmed")), None)
    if atk is None:
        return fail(a, {"type": "NOT_KNOWN", "fact": "NO_UNARMED_STRIKE", "by": a["id"]})
    return rules.resolve_attack(a, t, attack=atk["name"], d20=d20, dmg_rolls=dmg, free=free, martial=martial, stun=stun, harm=harm, push=push, harm_dmg=harm_dmg, d20_reroll=d20_reroll,
                                nonlethal=nonlethal, lethal=lethal)


def _groups(v, n, name):
    """FB-20: per-strike player dice. None -> [None]*n. A flat list of ints = one face per strike (flurry) -- a strike that has Advantage/Disadvantage
    needs a pair, so pass a list of lists: [[15, 8], [12]]. CLI: ',' between strikes, ':' inside one strike (d20 15:8,12)."""
    if v is None:
        return [None] * n
    out = [([x] if isinstance(x, int) else (list(x) if x else None)) for x in v]
    if len(out) != n:
        raise rules_error(f"Flurry of Blows has {n} strike(s) here: supply {n} {name} group(s) (comma between strikes, colon inside one strike), got {len(out)}")
    return out


def rules_error(msg):
    import rules as _R
    return _R.RulesError(msg)


def flurry_of_blows(rules, a, t, d20=None, stun=False, harm=False, heal_target=None, push=False, dmg=None, harm_dmg=None, heal_dmg=None, d20_reroll=None, nonlethal=False, lethal=False):
    """Bonus Action, 1 Focus: two Unarmed Strikes.  Warrior of Mercy: one of them may be Hand of Healing at no extra Focus.
    FB-20: each strike takes its OWN player d20 group and damage group; the engine never rolls PC dice that the player supplied.
    Validated and target-checked BEFORE the Focus Point / Bonus Action are spent; a refused attack costs nothing."""
    if not has(a, "flurry_of_blows") and not has(a, "monks_focus"):
        return fail(a, {"type": "NOT_KNOWN", "fact": "NO_FLURRY", "by": a["id"]})
    n = 1 if heal_target else 2
    if rules.pc_engine(a):                                       # FB-27 NO-DICE MODE: the engine rolls every strike, damage die and Hit-of-Mercy die
        d20 = dmg = harm_dmg = heal_dmg = d20_reroll = None
    d20g, dmgg = _groups(d20, n, "d20"), _groups(dmg, n, "damage")
    rr = list(d20_reroll) if isinstance(d20_reroll, (list, tuple)) else [d20_reroll] * n if d20_reroll is not None else [None] * n
    if len(rr) != n:
        raise rules_error(f"--d20-reroll needs {n} slot(s) (use an empty slot for 'none')")
    b = check_slot(rules, a, "bonus", "Flurry of Blows")
    if b:
        return fail(a, b)
    if a.get("uses", {}).get("Focus Points", 0) < 1:
        return fail(a, spend_focus(a))
    if t["dead"] or (t["fled"] and t["side"] != a["side"]):
        return {"ok": False, "facts": [{"type": "TARGET_DEAD", "attacker": a["id"], "target": t["id"], "reason": "dead" if t["dead"] else "fled"}],
                "summary": f"{t['name']} is already gone: Flurry of Blows not started, no Focus Point spent"}
    dist = rules.dist(a, t)
    reach = 5 + a.get("reach_bonus", 0)
    if dist is not None and dist > reach:
        return {"ok": False, "facts": [{"type": "OUT_OF_RANGE", "attacker": a["id"], "target": t["id"], "distance_ft": dist, "reach_ft": reach}],
                "summary": f"{t['name']} is {dist} ft away: Flurry of Blows not started, no Focus Point spent"}
    snap = (copy.deepcopy(a), copy.deepcopy(t))
    spend(rules, a, "bonus", "Flurry of Blows"); fb = spend_focus(a)
    facts = [{"type": "flurry_of_blows", "who": a["id"], "focus_spent": 1, "focus_left": a["uses"]["Focus Points"]}]
    lines = []
    try:
        if heal_target:
            hr = hand_of_healing(rules, a, rules.c(heal_target), free=True, dmg=heal_dmg)
            facts += hr["facts"]; lines.append(hr.get("summary", ""))
        for i in range(n):
            res = monk_punch(rules, a, t, free=True, d20=d20g[i], dmg=dmgg[i], stun=stun and i == 0, harm=harm and i == 0, push=push and i == n - 1,
                             harm_dmg=harm_dmg if i == 0 else None, d20_reroll=rr[i], nonlethal=nonlethal, lethal=lethal)
            if res.get("needs_reroll"):                  # house rule offer: undo the whole Flurry (nothing spent), ask the player for the reroll
                a.clear(); a.update(snap[0]); t.clear(); t.update(snap[1])
                return {"ok": False, "needs_reroll": True, "facts": res["facts"], "summary": res.get("summary", "") + " (Flurry not spent yet: re-run with --d20-reroll)"}
            facts += res["facts"]; lines.append(res.get("summary", ""))
            if t["dead"] or t["hp"] <= 0 and t["side"] != "party":
                break
    except Exception:
        a.clear(); a.update(snap[0]); t.clear(); t.update(snap[1])      # bad dice faces etc.: the Flurry never happened
        raise
    return {"ok": True, "facts": facts, "summary": " | ".join(lines)}


def patient_defense(rules, a, focus=False):
    b = check_slot(rules, a, "bonus", "Patient Defense")
    if b:
        return fail(a, b)
    if focus:
        r_ = spend_focus(a)
        if r_:
            return fail(a, r_)
    spend(rules, a, "bonus", "Patient Defense")
    a["disengaged"] = True
    if focus:
        a["dodging"] = True
    return {"ok": True, "facts": [{"type": "patient_defense", "who": a["id"], "dodge": focus}], "summary": f"{a['name']} takes Patient Defense" + (" (Disengage + Dodge)" if focus else " (Disengage)")}


def step_of_the_wind(rules, a, focus=False):
    b = check_slot(rules, a, "bonus", "Step of the Wind")
    if b:
        return fail(a, b)
    if focus:
        r_ = spend_focus(a)
        if r_:
            return fail(a, r_)
    spend(rules, a, "bonus", "Step of the Wind")
    a["dashed"] = True
    if focus:
        a["disengaged"] = True; a["jump_doubled"] = True
    return {"ok": True, "facts": [{"type": "step_of_the_wind", "who": a["id"], "disengage": focus, "jump_doubled": focus}], "summary": f"{a['name']} takes Step of the Wind" + (" (Disengage + Dash, jump doubled)" if focus else " (Dash)")}


def deflect_attacks(rules, t, total_by_type, attacker=None):
    """Reaction: reduce a B/P/S weapon hit by 1d10 + DEX + Monk level. Returns (new_by_type, facts)."""
    if not has(t, "deflect_attacks") or t.get("no_auto_deflect") or rules.is_incapacitated(t) or t["hp"] <= 0:
        return total_by_type, []
    phys = sum(v for k, v in total_by_type.items() if k in ("bludgeoning", "piercing", "slashing"))
    if phys <= 0:
        return total_by_type, []
    b = spend(rules, t, "reaction", "Deflect Attacks") if strict(t) else (None if not t.get("reaction_used") else {"fact": "REACTION_ALREADY_USED"})
    if b:
        return total_by_type, []
    t["reaction_used"] = True
    r = rules.r.roll(f"1d10+{t['abilities']['dex']['mod'] + (t.get('level') or 1)}", who=t["id"], context="Deflect Attacks")
    out = dict(total_by_type)
    left = r["total"]
    for k in ("bludgeoning", "piercing", "slashing"):
        if left <= 0 or k not in out:
            continue
        take = min(left, out[k]); out[k] -= take; left -= take
    reduced = r["total"] - left
    ctx_ = getattr(rules, "_deflect_ctx", {}) or {}
    phys_type = max((k for k in ("bludgeoning", "piercing", "slashing") if k in total_by_type), key=lambda k: total_by_type[k], default="bludgeoning")
    t["deflect_last"] = {"attacker": attacker["id"] if attacker else None, "ranged": ctx_.get("mode") == "ranged", "type": phys_type, "zeroed": sum(out.values()) == 0, "round": rules.enc["round"]}
    facts = [{"type": "deflect_attacks", "who": t["id"], "reduced_by": reduced, "roll": r["total"], "damage_left": sum(out.values()), "can_throw_back": sum(v for k, v in out.items() if k in ("bludgeoning", "piercing", "slashing")) == 0}]
    return out, facts


def deflect_throw(rules, t, target=None, d20=None, dmg=None):
    """Deflect Attacks (SRD 5.2.1 Monk L3): if you reduce the damage to 0 you can spend 1 Focus Point to redirect force: a creature you can see within 60 ft (the attack was ranged) or 5 ft (melee)
    makes a DEX save (Focus save DC) or takes two rolls of your Martial Arts die + DEX modifier, of the same type as the attack."""
    info = t.get("deflect_last")
    if not has(t, "deflect_attacks") or not info:
        return fail(t, {"type": "NOT_AVAILABLE", "fact": "NO_DEFLECT_TO_THROW_BACK", "by": t["id"]})
    if not info.get("zeroed"):
        return fail(t, {"type": "NOT_AVAILABLE", "fact": "DAMAGE_NOT_REDUCED_TO_0", "by": t["id"]})
    tgt = rules.c(target or info["attacker"])
    if tgt["dead"] or tgt["fled"]:
        return fail(t, {"type": "TARGET_DEAD", "target": tgt["id"], "reason": "dead" if tgt["dead"] else "fled"})
    dist = rules.dist(t, tgt)
    reach = 60 if info.get("ranged") else 5
    if dist is not None and dist > reach:
        return fail(t, {"type": "OUT_OF_RANGE", "target": tgt["id"], "distance_ft": dist, "range_ft": reach})
    b = spend_focus(t)
    if b:
        return fail(t, b)
    t.pop("deflect_last", None)
    dc = focus_save_dc(t)
    sv = rules.save(tgt, "dex", dc, d20=d20, context="vs Deflect Attacks throw-back")
    facts = list(sv["facts"])
    if sv["success"]:
        facts.append({"type": "deflect_throw_back", "who": t["id"], "target": tgt["id"], "saved": True})
        return {"ok": True, "facts": facts, "summary": f"{tgt['name']} dodges the redirected force"}
    die = martial_die_sides(t)
    rolled = rules.r.player_roll(f"2d{die}", dmg, who=t["id"], context="Deflect throw-back") if dmg else rules.r.roll(f"2d{die}", who=t["id"], context="Deflect throw-back")
    total = rolled["total"] + t["abilities"]["dex"]["mod"]
    res = rules.apply_damage(tgt, {info["type"]: total}, source=t["id"])
    facts.append({"type": "deflect_throw_back", "who": t["id"], "target": tgt["id"], "saved": False, "damage": total, "damage_type": info["type"], "dc": dc})
    facts += res["facts"]
    return {"ok": True, "facts": facts, "summary": f"{t['name']} throws the force back at {tgt['name']} for {total} {info['type']}"}


def on_initiative(rules, c):
    """Uncanny Metabolism: when you roll Initiative regain all Focus Points and heal martial die + Monk level (once per Long Rest)."""
    facts = []
    if has(c, "uncanny_metabolism") and c.get("uses", {}).get("Uncanny Metabolism", 0) > 0 and strict(c):
        spend_resource(c, "Uncanny Metabolism")
        mx = c.get("resource_defs", {}).get("Focus Points", {}).get("max")
        if mx:
            c["uses"]["Focus Points"] = mx
        r = rules.r.roll(f"1d{martial_die_sides(c)}+{c.get('level') or 1}", who=c["id"], context="Uncanny Metabolism")
        before = c["hp"]
        c["hp"] = min(c["max_hp"], c["hp"] + r["total"])
        facts.append({"type": "uncanny_metabolism", "who": c["id"], "healed": c["hp"] - before, "focus_restored_to": c["uses"].get("Focus Points")})
    return facts


# ------------------------------------------------------------------ Fighter: Second Wind, Action Surge (SRD 5.2.1)
def second_wind(rules, c):
    b = check_slot(rules, c, "bonus", "Second Wind")
    if b:
        return fail(c, b)
    if c.get("uses", {}).get("Second Wind", 0) <= 0:
        return fail(c, spend_resource(c, "Second Wind"))
    spend(rules, c, "bonus", "Second Wind"); spend_resource(c, "Second Wind")
    lvl = c.get("level") or 1
    r = rules.r.roll(f"1d10+{lvl}", who=c["id"], context="Second Wind")
    res = rules.heal(c, r["total"], source=c["id"])
    res["facts"].insert(0, {"type": "second_wind", "who": c["id"], "dice": f"1d10+{lvl}", "total": r["total"], "left": c["uses"]["Second Wind"]})
    if lvl >= 5:
        c["disengaged"] = True
        res["facts"].append({"type": "TACTICAL_SHIFT", "who": c["id"], "note": "Tactical Shift (L5): you may move up to half your Speed without provoking Opportunity Attacks (engine marks the whole turn Disengaged)"})
    return res


def action_surge(rules, c):
    if c.get("uses", {}).get("Action Surge", 0) <= 0:
        return fail(c, spend_resource(c, "Action Surge"))
    spend_resource(c, "Action Surge")
    econ(c)["extra_actions"] += 1
    return {"ok": True, "facts": [{"type": "action_surge", "who": c["id"], "note": "one additional action this turn, except the Magic action", "left": c["uses"]["Action Surge"]}], "summary": f"{c['name']} surges: one additional action"}
