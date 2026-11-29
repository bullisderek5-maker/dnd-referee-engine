#!/usr/bin/env python3.11
"""Convert raw Open5e v1 SRD monsters into the engine monster schema (see ../../monsters.py).
Output: ../monsters_open5e_converted.json  (dict name -> monster, source 'open5e-srd').
Skips creatures whose weapon/spell attack damage cannot be parsed, or with unparsable hit dice. Prints counts.
CC-BY-4.0 SRD content (c) Wizards of the Coast via Open5e."""
import os, re, sys, json, math
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "..", "..")))
import monsters as M
RAW = os.path.join(HERE, "open5e_v1_monsters_wotc-srd.json")
OUT = os.path.abspath(os.path.join(HERE, "..", "monsters_open5e_converted.json"))
ABK = {"str": "strength", "dex": "dexterity", "con": "constitution", "int": "intelligence", "wis": "wisdom", "cha": "charisma"}
NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}

def cr_str(m):
    s = str(m.get("challenge_rating", "")).strip()
    return s if s in M.CR_XP else None

def lst(s):
    return [x.strip().lower() for x in re.split(r"[;,]", s or "") if x.strip()]

def clean_dice(d):
    return re.sub(r"\s+", "", d.replace("−", "-"))

def parse_dmg(hit):
    out = []
    for m in re.finditer(r"(\d+)(?:\s*\(([^)]+)\))?\s+([a-z]+)\s+damage", hit):
        t = m.group(3)
        if t not in M.DAMAGE_TYPES:
            continue
        pre = hit[max(0, m.start() - 4):m.start()].strip()
        tail = hit[m.end():m.end() + 90]
        cm = re.match(r"\s*(if [^.,]*)", tail)
        out.append({"avg": int(m.group(1)), "dice": clean_dice(m.group(2)) if m.group(2) else None, "type": t,
                    "cond": cm.group(1).strip() if cm else None, "alt": pre.endswith("or")})
    return out

def attack(name, desc):
    t = desc.replace("’", "'")
    m = re.match(r"(Melee or Ranged|Melee|Ranged) (?:Weapon|Spell) Attack:\s*\+(\d+) to hit,\s*(.*?)\s*Hit:\s*(.*)$", t, re.S)
    if not m:
        return None
    kind = {"Melee or Ranged": "melee_or_ranged", "Melee": "melee", "Ranged": "ranged"}[m.group(1)]
    geo, hit = m.group(3), m.group(4)
    dmg = parse_dmg(hit)
    if not dmg:
        return "FAIL"
    reach = re.search(r"reach (\d+) ft", geo); rng = re.search(r"range (\d+)(?:/(\d+))? ft", geo)
    riders = [{"if_size_le": r.group(1), "condition": r.group(2).lower(), "escape_dc": int(r.group(3)) if r.group(3) else None}
              for r in re.finditer(r"If the target is (?:a )?(Medium|Large|Huge|Small) or smaller(?: creature)?, it is (\w+)(?: \(escape DC (\d+)\))?", hit)]
    return dict(kind="attack", attack_kind=kind, bonus=int(m.group(2)), bonus_note=None,
                reach=int(reach.group(1)) if reach else None,
                range=[int(rng.group(1)), int(rng.group(2) or rng.group(1))] if rng else None,
                damage=dmg, on_hit_conditions=riders, hit_text=hit, supported=True)

def entry(a, section):
    name = a["name"]; desc = (a.get("desc") or "").strip()
    rec = {"name": re.sub(r"\s*\(.*\)$", "", name), "raw_name": name, "section": section, "text": desc, "kind": "other", "supported": False}
    rc = re.search(r"\(Recharge (\d)(?:-(\d))?\)", name)
    if rc: rec["recharge"] = [int(rc.group(1)), int(rc.group(2) or 6)]
    pd = re.search(r"\((\d+)/Day\)", name)
    if pd: rec["uses_per_day"] = int(pd.group(1))
    return rec

def multiattack(a):
    desc = a["desc"]; rec = entry(a, "Actions"); rec["kind"] = "multiattack"; rec["supported"] = True
    mm = re.search(r"makes (one|two|three|four|five|six|\d+) (?:melee )?(?:weapon )?attacks?", desc)
    ma = {"raw": desc, "parsed": False}
    named = re.search(r"makes (one|two|three|four|five|six|\d+) (\w[\w ]*?) attacks?\b", desc)
    if named and named.group(2) not in ("melee", "weapon", "ranged"):
        ma = {"raw": desc, "parsed": True, "count": NUM.get(named.group(1)) or int(named.group(1)), "options": [named.group(2).title()], "mode": "repeat"}
    rec["multiattack"] = ma
    return rec

def convert(m):
    hd = re.match(r"(\d+)d(\d+)\s*(?:([+-])\s*(\d+))?$", (m.get("hit_dice") or "").replace(" ", ""))
    cr = cr_str(m)
    if not hd or not cr or not m.get("armor_class") or not m.get("hit_points"):
        return None, "hit dice/cr/ac"
    ab = {}
    for k, f in ABK.items():
        sc = m[f]; mod = (sc - 10) // 2
        sv = m.get(f + "_save")
        ab[k] = {"score": sc, "mod": mod, "save": sv if sv is not None else mod}
    pb = M.pb_for_cr(cr)
    sp = {k: v for k, v in (m.get("speed") or {}).items() if k != "hover" and isinstance(v, (int, float))}
    sens = m.get("senses") or ""
    smap = {k.lower(): int(v) for k, v in re.findall(r"(blindsight|darkvision|tremorsense|truesight)\s+(\d+)", sens, re.I)}
    pp = re.search(r"passive Perception (\d+)", sens, re.I)
    ppv = int(pp.group(1)) if pp else 10 + ab["wis"]["mod"]
    out = dict(name=m["name"], source="open5e-srd", type_line=f"{m['size']} {m['type']}, {m['alignment'].title()}",
               size=m["size"], creature_type=f"{m['size']} {m['type']}", alignment=m["alignment"].title(),
               ac=m["armor_class"], ac_note=m.get("armor_desc") or None, initiative_bonus=ab["dex"]["mod"],
               initiative_passive=10 + ab["dex"]["mod"], hp=m["hit_points"],
               hit_dice={"n": int(hd.group(1)), "sides": int(hd.group(2)), "mod": int(hd.group(4) or 0) * (-1 if hd.group(3) == "-" else 1)},
               speed=sp, gear=None, senses=sens, languages=m.get("languages") or "", cr=cr, xp=M.CR_XP[cr], pb=pb,
               abilities=ab, skills_map={k: v for k, v in (m.get("skills") or {}).items()}, passive_perception=ppv, senses_map=smap,
               damage_resistances=lst(m.get("damage_resistances")), damage_vulnerabilities=lst(m.get("damage_vulnerabilities")),
               damage_immunities=lst(m.get("damage_immunities")), condition_immunities=lst(m.get("condition_immunities")),
               traits=[], actions=[], bonus_actions=[], reactions=[], legendary_actions=[])
    for t in m.get("special_abilities") or []:
        out["traits"].append({"name": re.sub(r"\s*\(.*\)$", "", t["name"]), "raw_name": t["name"], "text": t["desc"]})
    for a in m.get("actions") or []:
        if not a.get("desc"): continue
        if a["name"] == "Multiattack":
            out["actions"].append(multiattack(a)); continue
        r = attack(a["name"], a["desc"])
        if r == "FAIL":
            return None, f"attack damage unparsable: {a['name']}"
        rec = entry(a, "Actions")
        if r: rec.update(r)
        out["actions"].append(rec)
    for src, key, sec in (("bonus_actions", "bonus_actions", "Bonus Actions"), ("reactions", "reactions", "Reactions"),
                          ("legendary_actions", "legendary_actions", "Legendary Actions")):
        v = m.get(src)
        if isinstance(v, list):
            out[key] += [entry(a, sec) for a in v if a.get("desc")]
    if m.get("legendary_desc"):
        out["legendary_actions"].insert(0, {"name": "?", "raw_name": "?", "section": "Legendary Actions", "text": m["legendary_desc"], "kind": "other", "supported": False})
    return out, None

def main():
    raw = json.load(open(RAW, encoding="utf8"))["results"]
    conv, skipped = {}, []
    for m in raw:
        r, why = convert(m)
        if r: conv[r["name"]] = r
        else: skipped.append((m["name"], why))
    json.dump(conv, open(OUT, "w", encoding="utf8"), indent=1, ensure_ascii=False)
    bad = {n: M.validate(v) for n, v in conv.items()}
    bad = {n: e for n, e in bad.items() if e}
    print(f"raw {len(raw)} | converted {len(conv)} | skipped {len(skipped)} -> {OUT}")
    for n, w in skipped: print("  skipped:", n, "--", w)
    print(f"validate() flags on {len(bad)} converted creatures")
    return conv, skipped, bad

if __name__ == "__main__":
    main()
