#!/usr/bin/env python3.11
"""equipment.py (DMG-2024 build, area 3, GENERAL, every campaign): EQUIPMENT AS LIVE STATE.  Extends purse.py (coin weight) and reads creature records.

A LOADOUT per character (game.dmg.equipment.loadouts[<id>], seeded from the creature record's `armor` block, abilities, size and attacks):
  * ac(loadout, abilities)     armor base + Dex (capped by category) or the unarmored formula (none / barbarian / monk / draconic / mage armor),
                               + Shield (+2, only with training; a monk's Unarmored Defense drops with a shield), + magic bonuses (+N armor/shield,
                               Ring/Cloak of Protection while attuned).  Returns the formula so the narrator can say WHY the number moved.
  * penalties                  heavy armor Strength short -> Speed -10; Stealth Disadvantage; untrained armor -> Disadvantage on Str/Dex D20 Tests
                               and no spellcasting; untrained shield -> no AC.
  * don / doff                 SRD times: light 1/1 min, medium 5/1, heavy 10/5, shield = a Utilize action.  Returns the minutes (the narrator
                               charges the clock with advance-time); a creature caught mid-don fights in what it already had on.
  * load(...)                  carried weight (armor, shield, weapons, gear, ammo, coin at 50/lb) vs capacity (Str x 15 x size); over -> 5 ft;
                               the optional 2014 variant encumbrance (switch opt_encumbrance_variant) adds -10 / -20 ft bands.
  * ammo                       spend / recover half after the fight / add; storage capacity (quiver 20 arrows, case 20 bolts...).
  * containers                 stow items with pound and count limits (backpack 30 lb, Bag of Holding 500 lb ...).
  * masteries(rec)             which weapon masteries the wielder has unlocked (applied in combat by features.py, never duplicated here).
  * drift(rec)                 computed AC vs the record's AC; `gear ac <id> --apply` writes the computed AC to the record (old value kept in ac_history).
Per campaign: dmg_profile.json equipment {cold_gear, local_armor_notes, firearms (bool), encumbrance_variant (bool), notes}.
CLI: cli.py gear show|ac|don|doff|shield|ammo|stow|load|armor-list|object ..."""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "72-73", "section": "Firearms and Explosives"},
    {"pages": "216", "section": "Magic Item Categories"},
    {"pages": "218-219", "section": "Activating a Magic Item"},
]
import math, re

import common, dmgprofile as DP

ABIL = ("str", "dex", "con", "int", "wis", "cha")


def T():
    return DP.table("equipment")


def _mod(ab, k):
    v = (ab or {}).get(k)
    if isinstance(v, dict):
        return v.get("mod", (v.get("score", 10) - 10) // 2)
    if isinstance(v, (int, float)):
        return (int(v) - 10) // 2
    return 0


def _score(ab, k):
    v = (ab or {}).get(k)
    if isinstance(v, dict):
        return v.get("score", 10)
    return int(v) if isinstance(v, (int, float)) else 10


def armor_id(name):
    if not name:
        return None
    s = common.slug(name).replace("_armor", "")
    a = T()["armor"]
    for k, v in a.items():
        if s == k or s == common.slug(v["name"]).replace("_armor", ""):
            return k
    raise KeyError(f"armor {name!r}: not in the armor table ({', '.join(a)})")


def from_record(rec):
    """A fresh loadout from a creature record (dict).  Never writes the record."""
    arm = rec.get("armor") or {}
    st = rec.get("stats") or {}
    worn = arm.get("worn")
    try:
        worn = armor_id(worn) if worn else None
    except KeyError:
        worn = None
    weapons = sorted({a.get("weapon") for a in rec.get("attacks") or [] if a.get("weapon")})
    return {"armor": worn, "magic_armor": int(arm.get("magic_bonus") or 0), "shield": bool(arm.get("shield")), "magic_shield": 0,
            "unarmored": arm.get("unarmored_defense") or "none", "natural_ac": arm.get("natural_ac"), "trained": {"armor": True, "shield": True},
            "protection_items": [], "wielded": weapons, "ammo": {}, "ammo_used": {}, "containers": {}, "gear": [], "size": st.get("size") or rec.get("size") or "Medium"}


def ac(lo, abilities, attuned=()):
    parts = []
    dex = _mod(abilities, "dex")
    if lo.get("armor"):
        a = T()["armor"][lo["armor"]]
        cap = a["dex_cap"]
        d = dex if cap is None else min(dex, cap)
        base = a["base"] + d
        parts.append(f"{a['name']} {a['base']}" + (f" + Dex {d}" if a["dex_cap"] != 0 else ""))
        if lo.get("magic_armor"):
            base += lo["magic_armor"]; parts.append(f"+{lo['magic_armor']} armor")
    elif lo.get("unarmored") == "natural" and lo.get("natural_ac"):
        base = int(lo["natural_ac"]); parts.append(f"natural armor {base}")
    else:
        f = T()["unarmored"].get(lo.get("unarmored") or "none") or T()["unarmored"]["none"]
        if lo.get("unarmored") == "monk" and lo.get("shield"):
            f = T()["unarmored"]["none"]
            parts.append("(monk Unarmored Defense lost: shield)")
        base = (f["base"] or 10) + sum(_mod(abilities, k) for k in f["add"])
        parts.append(f"unarmored {f['base']} + " + " + ".join(f"{k.title()} {_mod(abilities, k)}" for k in f["add"]))
    if lo.get("shield"):
        if (lo.get("trained") or {}).get("shield", True):
            base += T()["shield"]["bonus"] + int(lo.get("magic_shield") or 0)
            parts.append(f"shield +{T()['shield']['bonus'] + int(lo.get('magic_shield') or 0)}")
        else:
            parts.append("shield (untrained: no AC)")
    for it in lo.get("protection_items") or []:
        if it in attuned:
            base += 1; parts.append(f"{it} +1")
    return {"ac": base, "formula": "; ".join(parts)}


def penalties(lo, abilities):
    out = {"speed": 0, "stealth_disadvantage": False, "untrained": None, "notes": []}
    if lo.get("armor"):
        a = T()["armor"][lo["armor"]]
        if a["str"] and _score(abilities, "str") < a["str"]:
            out["speed"] -= T()["str_short_speed_penalty"]
            out["notes"].append(f"{a['name']} needs Str {a['str']}: Speed -10 ft")
        if a["stealth_dis"]:
            out["stealth_disadvantage"] = True
            out["notes"].append(f"{a['name']}: Disadvantage on Dexterity (Stealth)")
        if not (lo.get("trained") or {}).get("armor", True):
            out["untrained"] = T()["untrained"]
            out["notes"].append("untrained armor: Disadvantage on Str/Dex D20 Tests, no spellcasting")
    return out


def don_time(armor=None, shield=False, doff=False):
    if shield and not armor:
        return {"minutes": 0, "action": "Utilize action"}
    a = T()["armor"][armor_id(armor)]
    m = T()["don_doff_minutes"][a["category"]]["doff" if doff else "don"]
    return {"minutes": m, "action": None, "category": a["category"]}


def _weight(text):
    if text in (None, "", "—"):
        return 0.0
    if isinstance(text, (int, float)):
        return float(text)
    m = re.search(r"([\d.½/]+)", str(text).replace("½", ".5"))
    if not m:
        return 0.0
    v = m.group(1)
    if "/" in v:
        a, b = v.split("/"); return float(a) / float(b)
    return float(v)


def item_weight(name):
    gear = T()["gear"]
    for k, v in gear.items():
        if k.lower() == str(name).lower():
            return v["weight_lb"] or 0.0
    w = DP.dice_read(common.static_path("weapons.json"))
    wid = common.slug(name)
    if wid in w:
        return _weight(w[wid].get("weight"))
    return 0.0


def capacity(abilities, size="Medium"):
    c = T()["carry"]
    m = c["size_mult"].get(size, 1)
    s = _score(abilities, "str")
    return {"carry_lb": s * c["per_str_lb"] * m, "drag_lb": s * c["drag_per_str_lb"] * m}


def load(lo, abilities, coins=0, variant=False):
    w = 0.0
    parts = {}
    if lo.get("armor"):
        parts["armor"] = T()["armor"][lo["armor"]]["weight"]
    if lo.get("shield"):
        parts["shield"] = T()["shield"]["weight"]
    parts["weapons"] = sum(item_weight(x) for x in lo.get("wielded") or [])
    parts["gear"] = sum((g.get("weight") if g.get("weight") is not None else item_weight(g["name"])) * g.get("qty", 1) for g in lo.get("gear") or [])
    parts["containers"] = sum((x.get("weight") if x.get("weight") is not None else item_weight(x["name"])) * x.get("qty", 1)
                              for c in (lo.get("containers") or {}).values() if not c.get("magic") for x in c.get("items", []))
    am = T()["ammunition"]
    parts["ammo"] = round(sum(n / am[k]["per"] * am[k]["weight_per_bundle"] for k, n in (lo.get("ammo") or {}).items() if k in am), 2)
    parts["coins"] = round(coins / T()["coin_weight_per_lb"], 2)
    w = round(sum(parts.values()), 2)
    cap = capacity(abilities, lo.get("size") or "Medium")
    out = {"carried_lb": w, "parts": parts, **cap, "speed": 0, "status": "ok"}
    if w > cap["carry_lb"]:
        out.update(status="over_capacity", speed_cap=5, note=T()["carry"]["over_carry"])
    elif variant:
        v = T()["variant_encumbrance"]
        s = _score(abilities, "str")
        if w > s * v["heavily_per_str"]:
            out.update(status="heavily_encumbered", speed=v["heavily_speed"], note=v["heavily_note"], layer="2014_base")
        elif w > s * v["encumbered_per_str"]:
            out.update(status="encumbered", speed=v["encumbered_speed"], layer="2014_base")
    return out


def ammo_kind(weapon_name):
    return T()["ammunition"]["weapon_kind"].get(weapon_name)


def ammo_add(lo, kind, n):
    lo.setdefault("ammo", {})[kind] = lo["ammo"].get(kind, 0) + int(n)
    return lo["ammo"][kind]


def ammo_spend(lo, kind, n=1):
    have = lo.setdefault("ammo", {}).get(kind, 0)
    if have < n:
        raise ValueError(f"only {have} {kind} left")
    lo["ammo"][kind] = have - n
    lo.setdefault("ammo_used", {})[kind] = lo["ammo_used"].get(kind, 0) + n
    return lo["ammo"][kind]


def ammo_recover(lo, kind):
    used = lo.setdefault("ammo_used", {}).get(kind, 0)
    back = used // 2
    lo["ammo"][kind] = lo["ammo"].get(kind, 0) + back
    lo["ammo_used"][kind] = 0
    return {"kind": kind, "recovered": back, "lost": used - back, "now": lo["ammo"][kind], "time": "1 minute"}


def stow(lo, container, name, qty=1, weight=None):
    spec = T()["containers"].get(common.slug(container))
    if not spec:
        raise KeyError(f"container {container!r}: known {', '.join(k for k in T()['containers'] if not k.startswith('_'))}")
    c = lo.setdefault("containers", {}).setdefault(common.slug(container), {"items": [], "magic": bool(spec.get("magic"))})
    wt = item_weight(name) if weight is None else float(weight)
    if spec.get("lb") is not None:
        cur = sum((x.get("weight") or 0) * x.get("qty", 1) for x in c["items"])
        if cur + wt * qty > spec["lb"]:
            raise ValueError(f"{container} holds {spec['lb']} lb; it has {round(cur, 1)} lb, {name} x{qty} adds {round(wt * qty, 1)}")
    if spec.get("count") is not None and sum(x.get("qty", 1) for x in c["items"]) + qty > spec["count"]:
        raise ValueError(f"{container} holds {spec['count']} {spec.get('holds', 'items')}")
    c["items"].append({"name": name, "qty": int(qty), "weight": wt})
    return c


def masteries(rec):
    w = DP.dice_read(common.static_path("weapons.json"))
    out = []
    for wid, prop in (rec.get("mastery") or {}).items():
        out.append({"weapon": (w.get(wid) or {}).get("name", wid), "mastery": prop, "default_mastery": (w.get(wid) or {}).get("mastery")})
    return out


def loadout(g, who, rec=None):
    st = DP.state(g, "equipment").setdefault("loadouts", {})
    if who not in st:
        st[who] = from_record(rec or {})
    return st[who]


def report(g, who, rec, attuned=(), variant=None, coins=0):
    lo = loadout(g, who, rec)
    ab = ((rec or {}).get("stats") or {}).get("abilities") or {}
    a = ac(lo, ab, attuned)
    if variant is None:
        variant = DP.enabled("opt_encumbrance_variant")
    rec_ac = ((rec or {}).get("stats") or {}).get("ac")
    return {"who": who, "ac": a["ac"], "formula": a["formula"], "record_ac": rec_ac, "drift": (rec_ac is not None and rec_ac != a["ac"]),
            "penalties": penalties(lo, ab), "load": load(lo, ab, coins, variant), "masteries": masteries(rec or {}), "loadout": lo}


def object_stats(material, size, resilient=True):
    o = T()["objects"]
    acv = o["ac_by_material"].get(common.slug(material))
    hp = (o["hp_by_size"].get(size.title()) or {}).get("resilient" if resilient else "fragile")
    if acv is None or hp is None:
        raise KeyError(f"object {material}/{size}: materials {sorted(o['ac_by_material'])}, sizes {sorted(o['hp_by_size'])}")
    return {"material": material, "size": size, "ac": acv, "hp_dice": hp, "resilient": resilient}


# ------------------------------------------------------------------ CLI
def _rec(s, who):
    try:
        return s.creatures.get(who).to_dict()
    except Exception:
        return {"id": who}


def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "gear", res)
    act, rest = (a.rest or ["armor-list"])[0], (a.rest or [])[1:]
    try:
        if act == "armor-list":
            return out({"ok": True, "summary": "armor table (SRD 5.2.1)", "facts": [], "armor": T()["armor"], "shield": T()["shield"], "don_doff_minutes": T()["don_doff_minutes"]})
        if act == "object" and len(rest) >= 2:
            return out({"ok": True, "summary": "object AC/HP", "facts": [], **object_stats(rest[0], rest[1], not a.fragile)})
        if not rest:
            raise ValueError("gear <verb> <who> ...")
        who = rest[0]
        rec = _rec(s, who)
        if "stats" not in rec:
            raise ValueError(f"no creature record for {who!r} in this campaign (pc-import / npc-hydrate it first)")
        with s.mutate("gear") as st2:
            g = s.game(st2)
            att = ((g.get("dmg") or {}).get("treasure") or {}).get("attunement", {}).get(who, [])
            coins = 0
            lo = loadout(g, who, rec)
            fact = None
            if act == "don":
                arm = " ".join(rest[1:])
                if common.slug(arm) == "shield":
                    lo["shield"] = True; t = don_time(shield=True)
                else:
                    lo["armor"] = armor_id(arm); t = don_time(arm)
                fact = {"type": "GEAR_DON", "who": who, "item": arm, **t}
            elif act == "doff":
                arm = " ".join(rest[1:]) or (lo.get("armor") or "")
                if common.slug(arm) == "shield":
                    lo["shield"] = False; t = don_time(shield=True, doff=True)
                else:
                    t = don_time(arm, doff=True); lo["armor"] = None
                fact = {"type": "GEAR_DOFF", "who": who, "item": arm, **t}
            elif act == "shield":
                lo["shield"] = (rest[1:2] or ["on"])[0] == "on"
            elif act == "ammo":
                verb, kind = rest[1], rest[2]
                if verb == "spend":
                    ammo_spend(lo, kind, int(rest[3]) if len(rest) > 3 else 1)
                elif verb == "add":
                    ammo_add(lo, kind, int(rest[3]))
                elif verb == "recover":
                    fact = {"type": "AMMO_RECOVERED", "who": who, **ammo_recover(lo, kind)}
            elif act == "stow":
                stow(lo, rest[1], " ".join(rest[2:]), a.qty or 1, a.weight)
            elif act == "magic":
                what = (rest[1:2] or [""])[0]
                if what == "armor":
                    lo["magic_armor"] = int(a.bonus or 0)
                elif what == "shield":
                    lo["magic_shield"] = int(a.bonus or 0)
                elif what == "protection":
                    lo.setdefault("protection_items", []).append(" ".join(rest[2:]))
                else:
                    raise ValueError("gear magic <who> armor|shield --bonus N | protection <item>")
            elif act == "train":
                lo.setdefault("trained", {})[rest[1]] = (rest[2:3] or ["yes"])[0] in ("yes", "on", "true")
            elif act == "reset":
                DP.state(g, "equipment")["loadouts"][who] = from_record(rec)
            r = report(g, who, rec, att, coins=coins)
            if act == "ac" and a.apply and r["drift"]:
                rec2 = s.creatures.get(who).to_dict()
                rec2.setdefault("ac_history", []).append({"was": rec2["stats"].get("ac"), "now": r["ac"], "why": r["formula"], "t": g.get("t")})
                rec2["stats"]["ac"] = r["ac"]
                s.creatures.save(rec2)
                fact = {"type": "AC_APPLIED", "who": who, "was": r["record_ac"], "now": r["ac"], "formula": r["formula"]}
        facts = [fact] if fact else []
        if r["drift"] and not (act == "ac" and a.apply):
            facts.append({"type": "AC_DRIFT", "dm_only": True, "who": who, "record_ac": r["record_ac"], "computed": r["ac"], "formula": r["formula"], "fix": f"gear ac {who} --apply"})
        return out({"ok": True, "summary": f"{who}: AC {r['ac']} ({r['formula']}); load {r['load']['carried_lb']}/{r['load']['carry_lb']} lb {r['load']['status']}", "facts": facts, **r})
    except (KeyError, ValueError, IndexError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})


def register(add):
    s = add("gear", cmd, help="DMG-2024 area 3: equipment as live state: armor-list | object <material> <size> | show|ac <who> [--apply] | don|doff <who> <armor|shield> | shield <who> on|off | ammo <who> spend|add|recover <kind> [n] | stow <who> <container> <item> | magic <who> armor|shield|protection --bonus N | train <who> armor|shield yes|no | reset <who>")
    s.add_argument("rest", nargs="*"); s.add_argument("--apply", action="store_true"); s.add_argument("--qty", type=int); s.add_argument("--weight", type=float)
    s.add_argument("--bonus", type=int); s.add_argument("--fragile", action="store_true")
