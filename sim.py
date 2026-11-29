#!/usr/bin/env python3.11
"""sim.py: the "spreadsheet of probabilities". Runs N seeded combats of a pack encounter (or any monster list) against a baseline PC party
and reports win rate, average rounds, PC downs/deaths and party HP left, by party size (2-5) and party level.

The PC side is a BASELINE POLICY (competent, not optimal: focus the weakest reachable foe, casters use the best slot spell, healers
heal below 40%). It is a tool for balancing, not a prediction of how the DM and the co-DM play. Enemies use the real AI + tactics profiles.

    python3.11 engine/sim.py --pack demo_camp --sizes 2,3,4,5 -n 200 --write
    python3.11 engine/sim.py --monsters "Kobold x8" --sizes 2 -n 500 --level 3
    python3.11 engine/sim.py --pack demo_camp --encounter "council_warband+chief_den" --alert   # simultaneous + alarm clock model
"""
import argparse, copy, datetime, importlib.util, json, math, os, statistics, sys, re

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dice, grid, monsters, state as S, rules as R, ai as AI, pack as P

TEMPLATES = ["fighter", "wizard", "cleric", "ranger", "fighter"]
REPORTS = os.path.join(HERE, "reports")


def budget_table():
    spec = importlib.util.spec_from_file_location("encounter_builder", os.path.join(os.path.dirname(HERE), "tools", "encounter_builder.py"))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod.BUDGET


def rate(xp, level, size, budget):
    lo, mo, hi = (b * size for b in budget[level])
    return "Low" if xp <= lo else "Moderate" if xp <= mo else "High" if xp <= hi else "OVER HIGH"


# ------------------------------------------------------------------ PC baseline policy
class PCPolicy:
    def __init__(self, rules, roller):
        self.R, self.r = rules, roller

    def foes(self, c):
        return [e for e in self.R.enemies_of(c) if e["hp"] > 0 and not e.get("surrendered") and not e.get("hidden_form")]

    def best_slot(self, c, minlvl=1):
        for lvl in sorted(c.get("slots", {}), key=int, reverse=True):
            if int(lvl) >= minlvl and c["slots"][lvl] > 0:
                return int(lvl)
        return None

    def take_turn(self, c):
        R_ = self.R
        if c["dead"]:
            return
        if c["hp"] == 0:
            if not c["stable"]:
                R_.death_save(c)
            return
        if R_.is_incapacitated(c):
            return
        foes = self.foes(c)
        if not foes:
            return
        if self.heal(c):
            return
        spells = c.get("spells", {})
        martial = not spells or c.get("class") in ("Fighter", "Ranger")
        # ---- caster options
        if not martial or c.get("class") == "Ranger" and False:
            if self.cast_turn(c, foes):
                return
        self.weapon_turn(c, foes)

    def heal(self, c):
        R_ = self.R
        hurt = [a for a in R_.allies_of(c, include_self=True) if a["hp"] * 100 <= 40 * a["max_hp"] and not a["dead"]]
        if not hurt:
            return False
        tgt = min(hurt, key=lambda a: (a["hp"] > 0, a["hp"]))
        if c.get("class") == "Fighter" and c["uses"].get("Second Wind", 0) > 0 and tgt is c:
            c["uses"]["Second Wind"] -= 1
            R_.heal(c, self.r.roll(f"1d10+{c['level']}", who=c["id"], context="Second Wind")["total"])
            return False  # bonus action: still attack
        for sp in ("Healing Word", "Cure Wounds"):
            if sp in c.get("spells", {}) and self.best_slot(c):
                if tgt["hp"] > 0 and sp == "Cure Wounds" and tgt is not c and self.dist(c, tgt) > 5:
                    continue
                if self.dist(c, tgt) is not None and self.dist(c, tgt) > (60 if sp == "Healing Word" else 5):
                    self.step_toward(c, tgt, 5)
                    if self.dist(c, tgt) > 5 and sp == "Cure Wounds":
                        continue
                res = R_.cast(c, sp, targets=[tgt["id"]])
                if res["ok"]:
                    return sp == "Cure Wounds"
        return False

    def dist(self, a, b):
        return self.R.dist(a, b)

    def step_toward(self, c, tgt, reach):
        R_ = self.R
        cells = R_.reachable(c)
        best = min(cells.items(), key=lambda kv: (grid.dist_ft(kv[0], tgt["pos"], R_.mode()) if grid.dist_ft(kv[0], tgt["pos"], R_.mode()) > reach else 0, kv[1][0]))
        if best[0] != c["pos"]:
            R_.move(c, best[0])

    def retreat_from_melee(self, c, rng):
        R_ = self.R
        adj = [e for e in self.foes(c) if self.dist(c, e) <= 5]
        if not adj:
            return
        cells = R_.reachable(c)
        foes = self.foes(c)
        def score(kv):
            cell, (cost, path) = kv
            d = min(grid.dist_ft(cell, e["pos"], R_.mode()) for e in foes)
            return (min(d, rng), -cost)
        best = max(cells.items(), key=score)
        if best[0] != c["pos"]:
            R_.move(c, best[0], disengage=False)

    def cast_turn(self, c, foes):
        R_ = self.R
        spells = c["spells"]
        near = [e for e in foes if self.dist(c, e) <= 30]
        # AoE: Fireball / Burning Hands / Thunderwave if >=2 clumped foes and no ally in the blast
        for sp in ("Fireball", "Burning Hands", "Thunderwave"):
            if sp in spells and self.best_slot(c, spells[sp]["slot"]):
                radius = 20 if sp == "Fireball" else 10
                for t in sorted(foes, key=lambda e: -len([x for x in foes if grid.dist_ft(x["pos"], e["pos"]) <= radius])):
                    hit = [x for x in foes if grid.dist_ft(x["pos"], t["pos"]) <= radius]
                    ally = [a for a in R_.allies_of(c, include_self=True) if grid.dist_ft(a["pos"], t["pos"]) <= radius] if sp == "Fireball" else \
                           [a for a in R_.allies_of(c) if grid.dist_ft(a["pos"], c["pos"]) <= 10 and any(grid.dist_ft(a["pos"], x["pos"]) <= 5 for x in hit)]
                    rng_ok = grid.dist_ft(c["pos"], t["pos"]) <= (150 if sp == "Fireball" else 10 + 5)
                    if len(hit) >= (3 if sp == "Fireball" else 2) and not ally and rng_ok:
                        res = R_.cast(c, sp, targets=[x["id"] for x in hit], slot=self.best_slot(c, spells[sp]["slot"]) if False else None)
                        if res["ok"]: return True
                    break
        tgt = min(foes, key=lambda e: (e["hp"], self.dist(c, e)))
        if self.dist(c, tgt) is not None and self.dist(c, tgt) <= 5 and c.get("class") == "Wizard":
            self.retreat_from_melee(c, 30)
            if c["dead"] or c["hp"] <= 0:
                return True
        if "Magic Missile" in spells and self.best_slot(c) and tgt["hp"] <= 9:
            if R_.cast(c, "Magic Missile", targets=[tgt["id"]])["ok"]: return True
        if "Guiding Bolt" in spells and self.best_slot(c) and tgt["hp"] > 12 and self.dist(c, tgt) <= 120:
            if R_.cast(c, "Guiding Bolt", targets=[tgt["id"]])["ok"]: return True
        for sp in ("Fire Bolt", "Sacred Flame"):
            if sp in spells and self.dist(c, tgt) <= (120 if sp == "Fire Bolt" else 60):
                return R_.cast(c, sp, targets=[tgt["id"]])["ok"]
        return False

    def weapon_turn(self, c, foes):
        R_ = self.R
        n_att = c.get("attacks_per_action", 1)
        melee = [a for a in c["attacks"] if a.get("attack_kind", "").startswith("melee")]
        ranged = [a for a in c["attacks"] if a.get("attack_kind") in ("ranged", "melee_or_ranged")]
        ranged_pref = c.get("class") == "Ranger"
        tgt = min(foes, key=lambda e: (e["hp"], self.dist(c, e)))
        if ranged_pref and ranged:
            adj = [e for e in foes if self.dist(c, e) <= 5]
            if adj:
                self.retreat_from_melee(c, 40)
            if c["dead"] or c["hp"] <= 0:
                return
            atk = next(a for a in ranged if a["attack_kind"] == "ranged") if any(a["attack_kind"] == "ranged" for a in ranged) else ranged[0]
        else:
            if melee:
                near = min(foes, key=lambda e: self.dist(c, e))
                tgt = near if self.dist(c, near) > 5 else tgt
                reach = 5
                self.step_toward(c, tgt, reach)
                atk = melee[0]
                if self.dist(c, tgt) > 5 and ranged:
                    atk = ranged[0]
            else:
                atk = ranged[0]
        for i in range(n_att):
            if c["dead"] or c["hp"] <= 0:
                break
            foes = self.foes(c)
            if not foes:
                break
            if self.dist(c, tgt) is None or tgt["hp"] <= 0:
                tgt = min(foes, key=lambda e: (self.dist(c, e), e["hp"]))
            R_.resolve_attack(c, tgt, attack=atk["name"], mode="ranged" if atk["attack_kind"] == "ranged" else None)


# ------------------------------------------------------------------ one trial
def party_for(enc, size, level):
    out = []
    for i in range(size):
        d = S.load_pc_file(os.path.join(HERE, "pcs", f"test_{TEMPLATES[i]}.json"))
        c = S.make_pc_from_json(enc, d, level=level)
        enc["combatants"][c["id"]] = c
        out.append(c)
    return out


def place_party(rules, party, enemies, pack_terrain):
    pts = [grid.parse(e["pos"]) for e in enemies if e["pos"]]
    cx = sum(p[0] for p in pts) / len(pts); cy = sum(p[1] for p in pts) / len(pts)
    occ = {e["pos"] for e in enemies if e["pos"]}
    sc = int(max(1, min(grid.COLS - 2, round(cx - 9))))
    cells = []
    for dc in range(0, 6):
        for dr in range(0, 12):
            for sgn in (1, -1):
                c_, r_ = max(0, sc - dc), int(max(0, min(grid.ROWS - 1, round(cy) + sgn * dr)))
                lab = grid.label(c_, r_)
                if lab not in cells and lab not in occ and pack_terrain.get(lab, {}).get("type") not in ("wall", "difficult"):
                    cells.append(lab)
    for p_, lab in zip(party, cells):
        p_["pos"] = lab


def trial(spec, size, level, seed, alert=False, max_rounds=25):
    roller = dice.Roller(seed=seed, log_enabled=False)
    st = S.new_state("sim")
    enc = S.new_encounter("sim")
    st["encounter"] = enc
    pack = spec.get("pack")
    rules = R.Rules(st, roller)
    aiobj = AI.AI(rules, roller)
    if pack:
        P.activate(st, pack["id"], pack=pack)
        P.apply_map(enc, pack)
    party = party_for(enc, size, level)
    made = []
    for item in spec["units"]:
        if item["kind"] == "pack":
            made += P.spawn(rules, pack, st, item["id"], party_size=size)
        else:
            for i in range(item["count"]):
                c = S.make_monster(enc, item["monster"], pos=item["pos"][i] if i < len(item["pos"]) else None)
                enc["combatants"][c["id"]] = c; made.append(c["id"])
    enemies = [enc["combatants"][i] for i in made]
    if not enemies:
        return None
    place_party(rules, party, enemies, enc["terrain"])
    for e in enemies:
        e.pop("unaware", None)  # sims assume the fight is on (stealth/surprise are separate odds)
    rules.roll_initiative(group_enemies=False)
    downs = deaths = 0
    rounds_seen = 0
    start_pc_hp = sum(c["max_hp"] for c in party)
    pol = PCPolicy(rules, roller)
    spawned_alert = []
    guard = 0
    while guard < 400:
        guard += 1
        status = rules.encounter_status()
        if status["over"] or enc["round"] > max_rounds:
            break
        cur = rules.current()
        if cur["side"] == "party" and not pol.foes(cur):
            for e in rules.enemies_of(cur):   # PCs investigate whatever is still hidden (e.g. the Mimic crate)
                if e.get("hidden_form"):
                    e["hidden_form"] = False
                    if e["pos"] and cur["pos"] and grid.dist_ft(e["pos"], cur["pos"]) > 5:
                        free = [k for k in rules.reachable(cur) if grid.dist_ft(k, e["pos"]) <= 5 and k not in rules.occupied()]
                        if free: rules.move(cur, free[0], free=True)
        if cur["side"] == "enemy":
            aiobj.take_turn(cur["id"])
        else:
            pol.take_turn(cur)
        res = rules.end_turn()
        for f in res["facts"]:
            if f.get("type") == "new_round" and alert and pack:
                area = None
                nres = P.noise(rules, roller, pack, st, "loud", area=spec.get("area"))
                for nf in nres["facts"]:
                    if nf.get("type") == "ALERT_THRESHOLD" and nf.get("spawn_encounter") and nf["spawn_encounter"] not in spawned_alert:
                        spawned_alert.append(nf["spawn_encounter"])
                        new = P.spawn(rules, pack, st, nf["spawn_encounter"], party_size=size)
                        for cid in new:
                            c = enc["combatants"][cid]
                            c["initiative"] = roller.d20(c["initiative_bonus"], who=cid, context="init")["total"]; c["init_tiebreak"] = 0
                            c.pop("unaware", None)
                            cur_ = rules.current()
                            enc["order"].append(cid)
                        cur_ = rules.current()
                        enc["order"].sort(key=lambda i: (-enc["combatants"][i]["initiative"], -enc["combatants"][i].get("init_tiebreak", 0)))
        for f in res["facts"]:
            pass
    downs = sum(1 for e in enc["log"] if False)
    # count downs via final state + death saves history: track with hp==0 at any time is lost, so use flag
    status = rules.encounter_status()
    alive_pcs = [c for c in party if not c["dead"]]
    deaths = len([c for c in party if c["dead"]])
    downs = sum(c.get("times_down", 0) for c in party)
    win = status.get("result") == "party_victory"
    timeout = not status["over"]
    hp_left = sum(max(0, c["hp"]) for c in party if not c["dead"]) / start_pc_hp
    return {"win": win, "timeout": timeout, "rounds": enc["round"], "downs": downs, "deaths": deaths, "hp_left": hp_left,
            "alert_spawns": spawned_alert}


# count downs: hook apply_damage's DOWN fact through a small monkeypatch
_orig_apply = R.Rules.apply_damage


def _apply(self, t, by_type, crit=False, source=None, melee_within_5=True, **kw):
    before = t["hp"]
    res = _orig_apply(self, t, by_type, crit, source, melee_within_5, **kw)
    if t["kind"] == "pc" and before > 0 and t["hp"] == 0:
        t["times_down"] = t.get("times_down", 0) + 1
    return res


R.Rules.apply_damage = _apply


# ------------------------------------------------------------------ driver
def make_spec(pack, name, monsters_spec=None):
    """Spec: units = list of {'kind':'pack','id'} or {'kind':'mon','monster','count','pos'}. 'a+b' = simultaneous."""
    if monsters_spec:
        units = []
        cursor = 0
        for part in monsters_spec.split(";"):
            m = re.match(r"^(.*?)\s*[xX]\s*(\d+)$", part.strip())
            nm, n = (m.group(1), int(m.group(2))) if m else (part.strip(), 1)
            pos = [grid.label(14 + (i % 4), 6 + i // 4 + cursor) for i in range(n)]
            units.append({"kind": "mon", "monster": nm, "count": n, "pos": pos})
            cursor += 3
        return {"name": monsters_spec, "units": units, "pack": pack}
    ids = name.split("+")
    first_area = pack["encounters"][ids[0]]["area"]
    return {"name": name, "units": [{"kind": "pack", "id": i} for i in ids], "pack": pack, "area": first_area}


def run(pack=None, encounters=None, sizes=(2, 3, 4, 5), n=200, seed=1, write=False, tactics_override=None, noise_alert=False, level=None,
        monsters_spec=None):
    pk = P.load(pack) if pack else None
    if pk:
        P.register_customs(pk)
    level = level or (pk["party"]["level"] if pk else 3)
    budget = budget_table()
    specs = []
    if monsters_spec:
        specs.append(make_spec(pk, "custom", monsters_spec))
    else:
        names = encounters or [k for k, v in pk["encounters"].items() if not v.get("optional") and k not in ("patrol", "reinforce_kobolds", "reinforce_ogre", "courier")]
        specs = [make_spec(pk, nm) for nm in names]
    results, rows = [], []
    for spec in specs:
        for size in sizes:
            trials = [trial(spec, size, level, seed * 100003 + i * 7919 + size, alert=noise_alert) for i in range(n)]
            if trials[0] is None:
                continue
            wins = sum(t["win"] for t in trials)
            xp = 0
            for u in spec["units"]:
                if u["kind"] == "pack":
                    try: xp += P.scaled_xp(pk, u["id"], size)
                    except Exception: pass
                else:
                    xp += monsters.get(u["monster"])["xp"] * u["count"]
            r = {"encounter": spec["name"], "level": level, "party_size": size, "n": n, "win_rate": wins / n,
                 "timeout_rate": sum(t["timeout"] for t in trials) / n,
                 "avg_rounds": statistics.mean(t["rounds"] for t in trials), "avg_downs": statistics.mean(t["downs"] for t in trials),
                 "avg_deaths": statistics.mean(t["deaths"] for t in trials), "tpk_rate": sum(1 for t in trials if t["deaths"] >= size) / n,
                 "avg_hp_left": statistics.mean(t["hp_left"] for t in trials), "xp": xp,
                 "rating_2024": rate(xp, level, size, budget) if level in budget else "?"}
            results.append(r)
    head = f"{'encounter':30} lvl size   XP rating     win%  rounds  downs  deaths  TPK%  HPleft%"
    lines = [head, "-" * len(head)]
    for r in results:
        lines.append(f"{r['encounter'][:30]:30} {r['level']:>3} {r['party_size']:>4} {r['xp']:>5} {r['rating_2024']:<9} {r['win_rate']*100:>5.1f} {r['avg_rounds']:>7.1f} {r['avg_downs']:>6.2f} {r['avg_deaths']:>7.2f} {r['tpk_rate']*100:>5.1f} {r['avg_hp_left']*100:>7.1f}")
    table = "\n".join(lines)
    out = {"results": results, "table": table}
    if write:
        os.makedirs(REPORTS, exist_ok=True)
        stamp = datetime.date.today().isoformat()
        base = os.path.join(REPORTS, f"sim_{(pack or 'custom')}_{stamp}_{'alert' if noise_alert else 'plain'}")
        dice.write_json(base + ".json", {"params": {"pack": pack, "n": n, "seed": seed, "level": level, "alert": noise_alert, "policy": "baseline PC policy (sim.py PCPolicy)"}, "results": results})
        with open(base + ".md", "w") as fh:
            fh.write(f"# Simulation report ({stamp})\n\nPack: {pack}; n={n} per row; seed={seed}; level={level}; alarm model={'on' if noise_alert else 'off'}.\nPC side = baseline policy (see sim.py), enemy side = real AI + tactics profiles. DM-ONLY: contains encounter composition.\n\n```\n{table}\n```\n")
        out["path"] = base + ".md"
    return out


def autobalance(pk, n=16, seed=1, level=None, sizes=(2, 3, 4, 5), default_target=0.85, targets=None, max_iter=8):
    """Reduce unit counts (per party size) until the baseline-policy win rate meets the target. Mutates `pk` in memory; returns a change log.
    Never touches leaders' counts below 1 and never removes a unit type entirely if it is the only one."""
    level = level or pk.get("level", pk["party"]["level"])
    targets = targets or {}
    changes = []
    P.register_customs(pk)
    for eid, e in pk["encounters"].items():
        spec = make_spec(pk, eid)
        tgt = targets.get(eid, 0.75 if any(u.get("leader") for u in e["units"]) else default_target)
        for size in sizes:
            for it in range(max_iter):
                trials = [trial(spec, size, level, seed * 7919 + i * 104729 + size) for i in range(n)]
                if trials[0] is None:
                    break
                win = sum(t["win"] for t in trials) / n
                if win >= tgt:
                    break
                live = [u for u in e["units"] if u["count"][str(size)] > 0]
                total_units = sum(u["count"][str(size)] for u in live)
                cands = [u for u in live if not (u.get("leader") and u["count"][str(size)] <= 1)]
                if not cands or total_units <= 1:
                    break
                def xp_of(u):
                    return monsters.get(u["monster"])["xp"] * u["count"][str(size)]
                u = max(cands, key=xp_of)
                u["count"][str(size)] -= 1
                changes.append({"encounter": eid, "size": size, "reduced": u["monster"], "to": u["count"][str(size)], "win_before": round(win, 2), "target": tgt})
    return changes


def _open_cells_near(pk, center, n, taken):
    T = pk["map"].get("terrain", {})
    c0, r0 = grid.parse(center); out = []
    for rad in range(0, 8):
        for dc in range(-rad, rad + 1):
            for dr in range(-rad, rad + 1):
                if max(abs(dc), abs(dr)) != rad: continue
                cc, rr = c0 + dc, r0 + dr
                if grid.in_bounds(cc, rr):
                    lab = grid.label(cc, rr)
                    if lab not in taken and T.get(lab, {}).get("type") not in ("wall", "difficult", "cover_three_quarters"):
                        out.append(lab); taken.add(lab)
                        if len(out) >= n: return out
    return out


def autoharden(pk, n=24, seed=1, level=None, sizes=(2, 3, 4, 5), band=(0.50, 0.80), only=None, max_iter=10):
    """Too-easy encounters (average party HP left above band[1]) get more of their mass unit, until HP left falls in the band.
    The 'mass unit' is the most numerous non-leader unit. New positions are placed near the area's cell. Mutates `pk`; returns the log."""
    level = level or pk.get("level", pk["party"]["level"])
    changes = []
    P.register_customs(pk)
    taken_all = {c for e in pk["encounters"].values() for u in e["units"] for c in u.get("pos", [])}
    for eid, e in pk["encounters"].items():
        if only and eid not in only or e.get("optional") or eid in ("patrol", "reinforce_kobolds", "reinforce_ogre", "courier"):
            continue
        spec = make_spec(pk, eid)
        for size in sizes:
            for it in range(max_iter):
                trials = [trial(spec, size, level, seed * 31 + i * 104729 + size) for i in range(n)]
                if trials[0] is None:
                    break
                hp = statistics.mean(t["hp_left"] for t in trials)
                win = sum(t["win"] for t in trials) / n
                if hp <= band[1] or win < 0.9:
                    break
                cands = [u for u in e["units"] if not u.get("leader") and not u.get("hidden") and u["count"][str(size)] > 0]
                if not cands:
                    break
                u = max(cands, key=lambda u: u["count"][str(size)])
                new = u["count"][str(size)] + 1
                if new > 12:
                    break
                while len(u.get("pos", [])) < new:
                    extra = _open_cells_near(pk, pk["map"]["areas"][e["area"]]["cell"], 1, taken_all)
                    if not extra: break
                    u.setdefault("pos", []).extend(extra)
                if len(u["pos"]) < new:
                    break
                u["count"][str(size)] = new
                changes.append({"encounter": eid, "size": size, "increased": u["monster"], "to": new, "hp_left_before": round(hp, 2)})
    return changes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack"); ap.add_argument("--encounter"); ap.add_argument("--monsters", help="'Kobold x8;Ogre x1' (no pack)")
    ap.add_argument("--sizes", default="2,3,4,5"); ap.add_argument("-n", type=int, default=200); ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--level", type=int); ap.add_argument("--write", action="store_true"); ap.add_argument("--alert", action="store_true")
    a = ap.parse_args()
    res = run(pack=a.pack, encounters=a.encounter.split(",") if a.encounter else None, sizes=[int(x) for x in a.sizes.split(",")], n=a.n, seed=a.seed,
              write=a.write, noise_alert=a.alert, level=a.level, monsters_spec=a.monsters)
    print(res["table"])
    if res.get("path"):
        print("wrote", res["path"])


if __name__ == "__main__":
    main()
