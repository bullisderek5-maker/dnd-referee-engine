#!/usr/bin/env python3.11
"""mixed_party.py: encounter rating for a MIXED-LEVEL party (tools/encounter_builder.py only handles one uniform level).

2024 Free Rules DM's Toolbox: the party budget is the SUM of each character's per-character XP budget
(Level 5: Low 500 / Moderate 750 / High 1,100; Level 1: Low 50 / Moderate 75 / High 100  ->  party of both: 550 / 825 / 1,200).
Budget table is imported from tools/encounter_builder.py (never retyped).  Monster XP comes from the engine's monster library (official 2024
blocks) plus any pack `custom_monsters` (homebrew-scaled, XP assigned by the pack author).

Also flags LOW-LEVEL RISK: the Lazy Encounter Benchmark (Sly Flourish) applied to the party's average level, plus a per-hit check against the
weakest character's HP (a Level 1 with about 10 HP can be dropped by ONE max-damage hit or TWO average hits).

Usage:
  python3.11 engine/mixed_party.py --levels 5,1 --hp 51,10 "Wight x1" "Specter x2"
  python3.11 engine/mixed_party.py --pack demo_landing --levels 5,1 --hp 51,10 --encounter hall_revenant --size 2
  python3.11 engine/mixed_party.py --pack demo_landing --levels 5,1 --hp 51,10 --all
"""
import argparse, importlib.util, json, math, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import monsters, pack as P


def _builder():
    spec = importlib.util.spec_from_file_location("encounter_builder", os.path.join(os.path.dirname(HERE), "tools", "encounter_builder.py"))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


def budgets(levels):
    """Summed per-character budget: (low, moderate, high)."""
    B = _builder().BUDGET
    return tuple(sum(B[l][i] for l in levels) for i in range(3))


def rating(xp, levels):
    lo, mo, hi = budgets(levels)
    return "Low" if xp <= lo else "Moderate" if xp <= mo else "High" if xp <= hi else "OVER HIGH"


def _dice_stats(expr):
    """(avg, max) of an expression like 2d6+3 / 1d8+2 / 12."""
    expr = (expr or "0").replace(" ", "")
    avg = mx = 0.0
    for sign, body in re.findall(r"([+-]?)([^+-]+)", expr):
        s = -1 if sign == "-" else 1
        m = re.match(r"^(\d+)d(\d+)$", body)
        if m:
            n, d = int(m.group(1)), int(m.group(2)); avg += s * n * (d + 1) / 2; mx += s * n * d
        else:
            try: avg += s * float(body); mx += s * float(body)
            except ValueError: pass
    return avg, mx


def monster_hit_profile(name):
    """Per-hit and per-turn damage for the strongest attack of a monster: dict(max_hit, avg_hit, hits, avg_turn, max_turn)."""
    m = monsters.get(name)
    atks = [a for a in m["actions"] if a["kind"] == "attack"]
    best = None
    for a in atks:
        avg = sum(_dice_stats(d["dice"])[0] for d in a["damage"] if not d.get("alt"))
        mx = sum(_dice_stats(d["dice"])[1] for d in a["damage"] if not d.get("alt"))
        if best is None or avg > best[0]:
            best = (avg, mx, a["name"])
    if not best:
        return {"max_hit": 0, "avg_hit": 0, "hits": 1, "avg_turn": 0, "max_turn": 0, "attack": None}
    hits = 1
    for a in m["actions"]:
        if a["kind"] == "multiattack" and a.get("multiattack", {}).get("parsed"):
            hits = a["multiattack"].get("count", 1)
        elif a["kind"] == "multiattack":
            hits = 2  # unparsed multiattack (engine may run it as one attack); assume the worst for the risk flag
    return {"max_hit": best[1], "avg_hit": best[0], "hits": hits, "avg_turn": best[0] * hits, "max_turn": best[1] * hits, "attack": best[2]}


def rate_units(units, levels, hps=None):
    """units: list of (monster name, count). Returns a dict with XP, rating, benchmark flags and low-level risk flags."""
    levels = list(levels)
    lo, mo, hi = budgets(levels)
    xp = sum(monsters.get(n)["xp"] * c for n, c in units)
    avg = sum(levels) / len(levels)
    hi_tier = avg > 4
    bench_total = sum(levels) / (2 if hi_tier else 4)
    bench_single = avg * (1.5 if hi_tier else 1)
    crs = []
    for n, c in units:
        cr = monsters.get(n)["cr"]
        crs += [float(eval(str(cr)))] * c if "/" not in str(cr) else [float(str(cr).split("/")[0]) / float(str(cr).split("/")[1])] * c
    flags = []
    if sum(crs) > bench_total:
        flags.append(f"Lazy Benchmark: total CR {sum(crs):g} > {bench_total:g} (may be deadly)")
    if crs and max(crs) > bench_single:
        flags.append(f"Lazy Benchmark: single CR {max(crs):g} > {bench_single:g} (may be deadly)")
    weakest = min(range(len(levels)), key=lambda i: (hps[i] if hps else levels[i]))
    whp = hps[weakest] if hps else None
    risk = []
    if whp:
        for n, c in units:
            h = monster_hit_profile(n)
            if h["max_hit"] >= whp:
                risk.append(f"{n}: ONE max-damage hit ({h['max_hit']:g}) can drop the L{levels[weakest]} PC ({whp} HP)")
            elif h["max_turn"] >= whp:
                risk.append(f"{n}: one turn at max damage ({h['max_turn']:g}, {h['hits']} hits) can drop the L{levels[weakest]} PC ({whp} HP)")
            elif h["avg_hit"] * 2 >= whp:
                risk.append(f"{n}: TWO average hits ({h['avg_hit']:.1f} each) drop the L{levels[weakest]} PC ({whp} HP)")
    return {"xp": xp, "rating": rating(xp, levels), "budget": {"low": lo, "moderate": mo, "high": hi}, "benchmark_flags": flags,
            "low_level_risk": risk, "weakest_level": levels[weakest], "weakest_hp": whp}


def pack_units(pk, enc_id, size):
    out = []
    for u in pk["encounters"][enc_id]["units"]:
        c = u["count"][str(size)]
        if c: out.append((u["monster"], c))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("monsters", nargs="*"); ap.add_argument("--levels", default="5,1"); ap.add_argument("--hp", help="PC max HP list, same order as --levels")
    ap.add_argument("--pack"); ap.add_argument("--encounter"); ap.add_argument("--size", type=int, default=2); ap.add_argument("--all", action="store_true")
    a = ap.parse_args()
    levels = [int(x) for x in a.levels.split(",")]
    hps = [int(x) for x in a.hp.split(",")] if a.hp else None
    lo, mo, hi = budgets(levels)
    print(f"Mixed party levels {levels}: budget Low {lo:,} / Moderate {mo:,} / High {hi:,}  (sum of per-character 2024 budgets)")
    jobs = []
    if a.pack:
        pk = P.load(a.pack); P.register_customs(pk)
        ids = list(pk["encounters"]) if a.all else [a.encounter]
        jobs = [(i, pack_units(pk, i, a.size)) for i in ids]
    elif a.monsters:
        units = []
        for spec in a.monsters:
            m = re.match(r"^(.*?)(?:\s*[x×]\s*(\d+))?$", spec.strip()); units.append((m.group(1).strip(), int(m.group(2) or 1)))
        jobs = [("custom", units)]
    for name, units in jobs:
        r = rate_units(units, levels, hps)
        print(f"- {name:24} {', '.join(f'{n} x{c}' for n, c in units) or '(none at this size)':60} XP {r['xp']:>5,}  {r['rating']}")
        for f in r["benchmark_flags"] + r["low_level_risk"]:
            print(f"     ! {f}")


if __name__ == "__main__":
    main()
