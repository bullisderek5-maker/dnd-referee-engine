#!/usr/bin/env python3.11
"""audit_rules.py: the RULES PLAYABILITY AUDIT.

For each playable 2024 PC (Sample Barbarian L5, Sample Monk L5, Sample Artificer L1, and the four play-test PCs at level 5) a scripted list of player messages is pushed through
INTENT FILTER -> ENGINE -> FACTS.  For each Cobalt Camp monster the enemy AI takes turns against a test party.  Every step is classified:
  WORKS         resolved with facts, no ruling needed
  NEEDS_RULING  the engine returned a NEEDS_DM_RULING fact (or a spell/feature with no handler)
  NO_INTENT     the intent filter has no candidate for what a player plausibly says
  NO_MOVE       a class feature the player would use that is not in the move database / has no engine handler
  ERROR         the engine raised (a bug)
The report lists what works and every gap with its frequency.  `python3.11 engine/audit_rules.py` writes engine/reports/rules_playability_<date>.md.
"""
import collections, datetime, json, os, sys, copy
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common, dice, state as S, rules as R, ai as AI, features as F, creatures as C, pc_records as P, intent, moves, resolve as RS, monsters, pack as PK

REPORTS = os.path.join(HERE, "reports")

COMMON = ["I attack the ogre", "I dash toward the exit", "I dodge", "I disengage and back away", "I help Marta with the lock", "I hide behind the crate", "I search the room for traps",
          "I grapple the ogre", "I shove the ogre", "I climb the wall", "I jump across the pit", "I persuade the ogre to leave", "I intimidate the ogre", "I sneak past the ogre",
          "I try to deceive the ogre about who we are", "I listen at the door", "I track the ogre's footprints", "I take a short rest", "I read the ogre, is it lying", "I stand up"]

PC_SCRIPTS = {
    "sample_a": ["I rage", "I swing my greatsword at the ogre", "I attack recklessly with my greatsword", "I throw my handaxe at the ogre", "I cast Faerie Fire on the ogre", "I cast Enlarge on myself",
                "I use Thaumaturgy to boom my voice", "I cast Druidcraft", "I fly up above the ogre", "I use Hew after the kill", "I extend my rage", "I use Graze with my greatsword"],
    "sample_c": ["I punch the ogre", "I use Flurry of Blows on the ogre", "I use Stunning Strike on the ogre", "I use Hand of Harm on the ogre", "I use Hand of Healing on Sample Barbarian",
                          "I use Patient Defense", "I use Step of the Wind", "I deflect the attack", "I use Uncanny Metabolism", "I throw my dagger at the ogre", "I fly over the ogre"],
    "sample_b": ["I cast Fire Bolt at the ogre", "I cast Grease on the ogre", "I cast Faerie Fire on the ogre", "I cast Guidance on Sample Barbarian", "I cast Mending on the wall", "I use Tinker's Magic to make rope",
                 "I stab the ogre with my dagger", "I cast Shield", "I cast Cure Wounds on Sample Barbarian"],
    "test_fighter@5": ["I swing my longsword at the ogre", "I throw a javelin at the ogre", "I use Second Wind", "I use Action Surge", "I attack twice with my longsword"],
    "test_wizard@5": ["I cast Fire Bolt at the ogre", "I cast Burning Hands at the ogre", "I cast Fireball at the ogre", "I cast Magic Missile at the ogre", "I cast Shield", "I cast Thunderwave",
                      "I stab the ogre with my dagger", "I cast Ray of Frost at the ogre"],
    "test_cleric@5": ["I cast Sacred Flame at the ogre", "I cast Guiding Bolt at the ogre", "I cast Cure Wounds on Sample Barbarian", "I cast Healing Word on Sample Barbarian", "I cast Bless on the party", "I hit the ogre with my mace",
                      "I use Channel Divinity", "I cast Spirit Guardians"],
    "test_ranger@5": ["I shoot the ogre with my longbow", "I stab the ogre with my shortsword", "I cast Hunter's Mark on the ogre", "I cast Cure Wounds on Sample Barbarian", "I attack twice with my longbow"],
}

CLASS_FEATURES = {      # (phrase a player says, the feature a rules-complete engine would need)
    "test_fighter@5": [("Second Wind", "second_wind"), ("Action Surge", "action_surge"), ("Improved Critical", "improved_critical"), ("Tactical Mind", "tactical_mind")],
    "test_wizard@5": [("Shield", "shield"), ("Sculpt Spells", "sculpt_spells"), ("Arcane Recovery", "arcane_recovery")],
    "test_cleric@5": [("Bless", "bless"), ("Channel Divinity", "channel_divinity"), ("Spirit Guardians", "spirit_guardians"), ("Disciple of Life", "disciple_of_life")],
    "test_ranger@5": [("Hunter's Mark", "hunters_mark"), ("Favored Enemy", "favored_enemy"), ("Colossus Slayer", "colossus_slayer")],
    "sample_a": [("Musician Encouraging Song", "musician_song")],
}


RULE_ENFORCED = {"TARGET_MORE_THAN_ONE_SIZE_LARGER", "NO_FREE_HAND", "OUT_OF_RANGE", "NO_RESOURCE_LEFT", "NO_SLOT", "NOT_YOUR_TURN", "NOT_PRONE", "NOT_GRAPPLED", "RAGE_BLOCKS_SPELLS",
                 "TOTAL_COVER", "cannot_attack"}


def world_for(pc_id, seed=1):
    roller = dice.Roller(seed=seed, log_enabled=False)
    st = S.new_state("audit"); enc = S.new_encounter("audit"); enc["footprints"] = True; st["encounter"] = enc
    rules = R.Rules(st, roller); AI.AI(rules, roller)
    rec = P.build(pc_id)
    pc = C.Creature.from_dict(rec).to_combatant(enc, pos="C5")
    pc["audit_src"] = pc_id
    enc["combatants"][pc["id"]] = pc
    ally = C.Creature.from_dict(P.sample_a() if rec["id"] != "sample_a" else P.sample_c()).to_combatant(enc, pos="C7")
    enc["combatants"][ally["id"]] = ally
    ally["hp"] = ally["max_hp"] // 2
    for n, pos in (("Ogre", "D5"),):
        m = S.make_monster(enc, n, pos=pos); enc["combatants"][m["id"]] = m
    return rules, roller, enc, pc


def classify(rules, pc, enc, text, cand_move, sess_cache):
    """Run one message through the engine. Returns (status, topics, note)."""
    mv = moves.get(cand_move)
    eng = mv.get("engine")
    topics = []
    try:
        if mv["kind"] == "skill_check":
            ab = RS.skill_check(rules, pc, cand_move, tier="medium", kind="none" if cand_move in ("insight", "stealth", "hide") else "dc")
            return "WORKS", topics, f"{cand_move} check rolled"
        if cand_move in ("short_rest", "long_rest"):
            rec = C.Creature.from_dict(P.build(pc["audit_src"])).d
            F.rest_record(rec, "short" if cand_move == "short_rest" else "long", rules.r)
            return "WORKS", topics, "rest applied to the record"
        if mv["kind"] in ("spell", "cantrip"):
            tgt = ["ogre_1"]
            if cand_move in ("cure_wounds",):
                tgt = [next(c for c in enc["combatants"] if c != pc["id"] and enc["combatants"][c]["side"] == "party")]
            res = rules.cast(pc, mv["name"], targets=tgt)
        elif eng in ("attack", "opportunity_attack", "two_weapon") or mv["kind"] in ("weapon_attack", "attack"):
            atk = None
            res = rules.resolve_attack(pc, "ogre_1", attack=atk)
        else:
            res = F.use_move(rules, pc, cand_move, target="ogre_1")
        f = res.get("facts", [])
        rul = [x for x in f if x.get("type") == "NEEDS_DM_RULING"]
        for x in rul:
            topics.append(f"{x.get('topic')}: {str(x.get('detail'))[:70]}")
        econ = [x for x in f if x.get("type") == "ECONOMY"]
        if rul:
            return "NEEDS_RULING", topics, res.get("summary", "")
        enforced = [x for x in f if x.get("fact") in RULE_ENFORCED or x.get("type") in RULE_ENFORCED]
        if not res.get("ok", True) and enforced:
            return "WORKS", topics, "rule enforced: " + str(enforced[0].get("fact") or enforced[0].get("type"))
        if not res.get("ok", True) and not econ:
            bad = [x for x in f if x.get("type") in ("NOT_KNOWN", "NOT_AVAILABLE", "BAD_OPTION", "CANNOT_FLY")]
            return ("NEEDS_RULING", [f"{bad[0].get('fact') or bad[0].get('type')} for {cand_move}"] if bad else [f"{cand_move}: not ok ({res.get('summary', '')[:60]})"], res.get("summary", ""))
        return "WORKS", topics, res.get("summary", "")[:90]
    except R.RulesError as e:
        return "NEEDS_RULING", [f"RulesError: {str(e)[:70]}"], str(e)
    except Exception as e:
        return "ERROR", [f"{type(e).__name__}: {str(e)[:80]}"], str(e)


def run_pc(pc_id, seed=1):
    rows = []
    lines = COMMON + PC_SCRIPTS.get(pc_id, [])
    for text in lines:
        rules, roller, enc, pc = world_for(pc_id, seed)
        parsed = intent.parse(text, pc["id"], {"creatures": [{"id": "ogre_1", "name": "Ogre 1"}, {"id": "marta", "name": "Marta"}], "attacks": [a["name"] for a in pc["attacks"]], "spells": list(pc.get("spells", {}))})
        if not parsed["candidates"]:
            rows.append({"pc": pc_id, "text": text, "status": "NO_INTENT", "move": None, "topics": [f"no intent rule for: {text}"], "note": ""})
            continue
        top = parsed["candidates"][0]
        status, topics, note = classify(rules, pc, enc, text, top["move"], {})
        rows.append({"pc": pc_id, "text": text, "status": status, "move": top["move"], "topics": topics, "note": note, "conf": top["confidence"]})
    for phrase, feat in CLASS_FEATURES.get(pc_id, []):
        in_db = moves.exists(feat)
        handler = in_db and moves.get(feat).get("engine") in dir(F) or in_db and moves.get(feat).get("engine") in ("second_wind", "action_surge", "shield", "hunters_mark", "bless")
        verb = "cast" if feat in ("shield", "bless", "hunters_mark", "spirit_guardians") else "use"
        parsed = intent.parse(f"I {verb} {phrase}", pc_id, {"creatures": [{"id": "ogre_1", "name": "Ogre 1"}]})
        ok = in_db and parsed["candidates"] and parsed["candidates"][0]["move"] == feat and feat in implemented_features()
        rows.append({"pc": pc_id, "text": f"[class feature] {phrase}", "status": "WORKS" if ok else "NO_MOVE", "move": feat if in_db else None,
                     "topics": [] if ok else [f"class feature without an engine handler: {phrase}"], "note": ""})
    return rows


def implemented_features():
    return {m["id"] for m in moves.all_moves().values() if m.get("engine") and m["engine"] in IMPLEMENTED_ENGINE}


IMPLEMENTED_ENGINE = {"second_wind", "action_surge", "shield", "hunters_mark", "bless"}


def run_monsters(seed=3, rounds=4):
    pk = PK.load("demo_camp"); PK.register_customs(pk)
    names = sorted({u["monster"] for e in pk["encounters"].values() for u in e["units"]})
    rows = []
    for nm in names:
        roller = dice.Roller(seed=seed, log_enabled=False)
        st = S.new_state("audit"); enc = S.new_encounter("audit"); st["encounter"] = enc
        rules = R.Rules(st, roller); ai_ = AI.AI(rules, roller)
        for pid, pos in (("sample_a", "F8"), ("sample_c", "F10")):
            c = C.Creature.from_dict(P.build(pid)).to_combatant(enc, pos=pos); enc["combatants"][c["id"]] = c
        m = S.make_monster(enc, nm, pos="K8"); enc["combatants"][m["id"]] = m
        rules.roll_initiative()
        rul, unsupported, acts = collections.Counter(), set(), collections.Counter()
        err = None
        try:
            for _ in range(rounds * 3):
                cur = rules.current()
                if cur["side"] == "enemy":
                    res = ai_.take_turn(cur["id"])
                    for f in res["facts"]:
                        if f.get("type") == "NEEDS_DM_RULING":
                            rul[f"{f.get('topic')}: {str(f.get('detail'))[:60]}"] += 1
                    for line in res["reasoning"]:
                        if "unsupported" in line:
                            unsupported.add(line.split(":")[0])
                    acts[res["summary"][:40]] += 1
                rules.end_turn()
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
        mon = monsters.get(nm)
        unsup = [a["name"] for a in mon["actions"] if not a.get("supported", False)]
        rows.append({"monster": nm, "turns": sum(acts.values()), "rulings": dict(rul), "unsupported_actions": sorted(set(unsup) | unsupported), "error": err,
                     "traits_not_automated": [t["name"] for t in mon["traits"]][:6]})
    return rows


def run(write=True, seeds=(1,)):
    import tempfile
    prev = os.environ.get("DND_ENGINE_HOME")
    os.environ["DND_ENGINE_HOME"] = tempfile.mkdtemp(prefix="audit_")        # isolated: never touches the live campaign state or custom_monsters.json
    try:
        return _run(write, seeds)
    finally:
        if prev is None:
            os.environ.pop("DND_ENGINE_HOME", None)
        else:
            os.environ["DND_ENGINE_HOME"] = prev


def _run(write, seeds):
    pcs = ["sample_a", "sample_c", "sample_b", "test_fighter@5", "test_wizard@5", "test_cleric@5", "test_ranger@5"]
    pc_rows = []
    for p in pcs:
        for s in seeds:
            pc_rows += run_pc(p, s)
    mon_rows = run_monsters()
    stat = collections.Counter(r["status"] for r in pc_rows)
    gaps = collections.Counter()
    ex = collections.defaultdict(list)
    for r in pc_rows:
        if r["status"] != "WORKS":
            for t in r["topics"]:
                key = f"[{r['status']}] {t}"
                gaps[key] += 1
                if len(ex[key]) < 3:
                    ex[key].append(f"{r['pc']}: \"{r['text']}\"")
    for m in mon_rows:
        for a in m["unsupported_actions"]:
            k = f"[MONSTER] {m['monster']} action '{a}' is unsupported by the engine"
            gaps[k] += 1; ex[k].append(m["monster"])
        for t, n in m["rulings"].items():
            k = f"[MONSTER] {t}"
            gaps[k] += n; ex[k].append(m["monster"])
        if m["error"]:
            gaps[f"[ERROR] {m['monster']}: {m['error']}"] += 1
    base_path = os.path.join(REPORTS, "rules_playability_baseline.json")
    result = {"scenarios": len(pc_rows) + len(mon_rows), "works": stat["WORKS"], "stat": dict(stat), "gaps": len(gaps), "gap_list": gaps.most_common(), "examples": dict(ex)}
    if not os.path.exists(base_path):
        common.atomic_write_json(base_path, {"when": datetime.date.today().isoformat(), "stat": dict(stat), "gap_list": gaps.most_common(), "scenarios": result["scenarios"]})
    baseline = json.load(open(base_path))
    if write:
        os.makedirs(REPORTS, exist_ok=True)
        path = os.path.join(REPORTS, f"rules_playability_{datetime.date.today().isoformat()}.md")
        result["path"] = path
        with open(path, "w", encoding="utf8") as f:
            f.write(render(pc_rows, mon_rows, stat, gaps, ex, baseline))
    return result


def render(pc_rows, mon_rows, stat, gaps, ex, baseline):
    L = [f"# Rules playability audit ({datetime.date.today().isoformat()})", "",
         "Scripted player messages -> intent filter -> engine -> facts, for Sample Barbarian L5, Sample Monk L5, Sample Artificer L1 and the four play-test PCs at level 5, plus the enemy AI for every Cobalt Camp monster.",
         "DM-ONLY (contains engine internals). Anything the rules library could not verify says so under 'Unverified rules'.", "",
         "## Summary", "", f"- PC scenarios: **{sum(stat.values())}**: WORKS {stat['WORKS']}, NEEDS_RULING {stat['NEEDS_RULING']}, NO_INTENT {stat['NO_INTENT']}, NO_MOVE {stat['NO_MOVE']}, ERROR {stat['ERROR']}",
         f"- Monsters audited: {len(mon_rows)}; distinct gaps remaining: **{len(gaps)}**",
         f"- Baseline (the first CLEAN audit run, taken after fixing the audit harness's own bugs and before closing engine gaps): WORKS {baseline['stat'].get('WORKS', 0)} of {baseline['scenarios'] - 10} PC scenarios, {len(baseline['gap_list'])} distinct gaps.", "",
         "## Gaps (frequency = scenarios that hit it)", "", "| freq | gap | examples |", "|---:|---|---|"]
    for k, n in gaps.most_common():
        L.append(f"| {n} | {k} | {'; '.join(ex[k][:2])} |")
    if not gaps:
        L.append("| 0 | none | |")
    L += ["", "## Baseline gaps (before closing work), for comparison", "", "| freq | gap |", "|---:|---|"] + [f"| {n} | {k} |" for k, n in baseline["gap_list"][:25]]
    L += ["", "## What works (PC scenarios)", ""]
    byp = collections.defaultdict(list)
    for r in pc_rows:
        byp[r["pc"]].append(r)
    for pc, rows in byp.items():
        L += [f"### {pc}", "", "| status | message | move | note |", "|---|---|---|---|"]
        for r in rows:
            L.append(f"| {r['status']} | {r['text']} | {r['move'] or '-'} | {(r['note'] or '; '.join(r['topics']))[:90]} |")
        L.append("")
    L += ["## Monsters (Cobalt Camp)", "", "| monster | AI turns run | unsupported actions | rulings raised | error |", "|---|---:|---|---|---|"]
    for m in mon_rows:
        L.append(f"| {m['monster']} | {m['turns']} | {', '.join(m['unsupported_actions']) or '-'} | {', '.join(m['rulings']) or '-'} | {m['error'] or '-'} |")
    unv = [m for m in moves.all_moves().values() if not m["verified"]]
    L += ["", "## Unverified rules (NOT confirmed against the rules library)", "",
          "The engine implements these from the character sheets / secondary pages; the move database marks them `verified: false`. Verify against the printed book before relying on them.", ""]
    for m in unv:
        L.append(f"- `{m['id']}` ({m['source']}): {m['notes'][:140] or m['name']}")
    L += ["", "## Engine conventions that are NOT printed rules", "",
          "- 3-D distance = max(horizontal feet, vertical feet) (no printed rule).", "- Ambient mood for an NPC not in a fight = d20 midpoint 10 + lean.",
          "- Grapple/Shove: the target's better of STR/DEX save is used automatically (the target 'chooses').", "- Visibility penalties in weather (-2/-5) are conventions; Heavy Precipitation/Strong Wind/Extreme Cold/Heat are SRD text."]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    r = run(write=True)
    print(f"{r['scenarios']} scenarios; WORKS {r['works']}; gap kinds {r['gaps']}; report {r['path']}")
