#!/usr/bin/env python3.11
"""foodweb.py (Phase 3 #3, 2026-12-05, GENERAL, every campaign): the MONSTER FOOD WEB, an extension of the Creature Arc Director.

The bestiary director (bestiary_director.py) decides WHAT lives in each domain and how likely it is to show up.  This module adds what it did not
have: monsters affect each other.  Per REGION (a group of bestiary domains), populations of the campaign's bestiary FAMILIES are linked by
  eats [predator, prey]   competes [a, b]   scavenges [family]   fears [a, b]   farms [farmer, stock]   claims (who moves into empty lairs)
  * kill the apex predator and prey multiplies, rivals expand;
  * a big fight leaves corpses: scavengers (carrion crawlers, ghouls, crabs, gulls) follow a day later;
  * cleared lairs get claimed (a logged draw among the region's claimers);
  * players can use the web: lure a predator onto a rival, poison a nest, relocate a population.
Dynamics are DETERMINISTIC (no dice) and BOUNDED (clamped, pulled back toward each family's own level).  The REFERENCE is the web's own equilibrium
from the authored start, so an untouched web leaves the director's odds exactly as they were; the director reads multipliers = pop / reference
through phase3_hooks.family_multipliers (one guarded call in bestiary_director.domain_tiers).
State: game['phase3']['foodweb'] = {regions{region: {pop{}, corpses, lairs{}}}, last_t, log[]}.  Ticks are STATE-CHANGING (auto_tick gated).
CLI: ecology status [region] | why <creature|family> [--region R] | kill <creature|family> --region R [--n 0.3] | battle --region R [--size 1]
     | lure <family> --from A --to B [--n] | poison <family> --region R [--n] | clear-lair <lair> --region R | tick [days]   (DM-only)"""
import copy

import phase3profile as P3

SYS = "foodweb"
STATE_CHANGING_TICK = True


def T():
    return P3.table("food_web")


def cfg(prof):
    return prof.get(SYS) or {}


def regions(prof):
    return cfg(prof).get("regions") or {}


def region_of(prof, domain):
    for rid, r in regions(prof).items():
        if domain in (r.get("domains") or []):
            return rid
    return None


def _links(r, kind):
    return [tuple(x) if isinstance(x, list) else x for x in (r.get("links") or {}).get(kind, [])]


def step(pop, corpses, r, p, days=1):
    """Pure: advance one region `days` days.  -> (pop, corpses)."""
    pop = dict(pop)
    base = r.get("start") or {}
    for _ in range(int(days)):
        d = {k: 0.0 for k in pop}
        for pred, prey in _links(r, "eats"):
            if pred in pop and prey in pop:
                x = p["predation"] * pop[pred] * pop[prey]
                d[prey] -= x; d[pred] += p["conversion"] * pop[pred] * pop[prey]
        for a, b in _links(r, "competes"):
            if a in pop and b in pop:
                d[a] -= p["competition"] * pop[a] * pop[b]; d[b] -= p["competition"] * pop[a] * pop[b]
        for farmer, stock in _links(r, "farms"):
            if farmer in pop and stock in pop:
                d[stock] += p["farm_boost"] * pop[farmer]
        eaten = 0.0
        for s in _links(r, "scavenges"):
            s = s[0] if isinstance(s, tuple) else s
            if s in pop and corpses > 0:
                x = min(corpses, p["scavenge"] * (0.5 + pop[s]) * corpses * 3)
                d[s] += x; eaten += x
        corpses = max(0.0, (corpses - eaten) * (1 - p["corpse_decay"]))
        for k in pop:
            d[k] += p["regrowth"] * (float(base.get(k, pop[k])) - pop[k])
            pop[k] = max(0.0, min(p["cap"], pop[k] + d[k]))
    return {k: round(v, 5) for k, v in pop.items()}, round(corpses, 5)


def reference(prof, rid):
    """The web's own equilibrium from the authored start (cached per profile content)."""
    r = regions(prof)[rid]
    key = (prof.get("scope"), rid, P3.canon(r))
    hit = _REF.get(key)
    if hit:
        return hit
    pop, _ = step(dict(r.get("start") or {}), 0.0, r, T()["params"], T()["params"]["equilibrium_days"])
    _REF[key] = pop
    return pop


_REF = {}


def st(g, prof):
    s = P3.state(g, SYS)
    s.setdefault("regions", {}); s.setdefault("log", [])
    s.setdefault("last_t", P3.now(g))
    for rid, r in regions(prof).items():
        if rid not in s["regions"]:
            s["regions"][rid] = {"pop": dict(reference(prof, rid)), "corpses": 0.0, "lairs": {l: {"owner": o} for l, o in (r.get("lairs") or {}).items()}}
    return s


def peek_region(g, prof, rid):
    reg = (P3.peek_state(g, SYS).get("regions") or {}).get(rid)
    return reg or {"pop": dict(reference(prof, rid)), "corpses": 0.0, "lairs": {}}


def family_multipliers(g, prof=None, domain=None):
    """{family: clamp(pop / reference)} for the region holding `domain` ({} when the web has no state there: the director is unchanged).
    Fear: a family is scarcer in encounters where what it fears is strong."""
    prof = prof or P3.load()
    rid = region_of(prof, domain) if domain else None
    if not rid or rid not in (P3.peek_state(g, SYS).get("regions") or {}):
        return {}
    p = T()["params"]
    ref = reference(prof, rid)
    pop = peek_region(g, prof, rid)["pop"]
    out = {}
    for k, v in pop.items():
        rv = ref.get(k) or 0
        m = (v / rv) if rv > 1e-6 else (p["mult_ceiling"] if v > 0.05 else 1.0)
        out[k] = round(max(p["mult_floor"], min(p["mult_ceiling"], m)), 4)
    for a, b in _links(regions(prof)[rid], "fears"):
        if a in out and out.get(b, 1.0) >= p["fear_at"]:
            out[a] = round(max(p["mult_floor"], out[a] * p["fear_mult"]), 4)
    return {k: v for k, v in out.items() if abs(v - 1.0) > 1e-3}


# ------------------------------------------------------------------ events
def family_of(prof, name, sid=None):
    """A creature name or a family id -> the family id (via the bestiary arc's family members)."""
    try:
        import bestiary_director as B
        fams = B.arc(sid or prof.get("scope")).get("families") or {}
    except Exception:
        fams = {}
    if name in fams:
        return name
    low = str(name).lower()
    for fid, f in fams.items():
        if any(low == str(m).lower() for m in (f.get("members") or f.get("creatures") or [])):
            return fid
    return None


def kill(g, rid, family, frac=0.3, corpses=None, prof=None, why="kill"):
    prof = prof or P3.load()
    s = st(g, prof)
    reg = s["regions"][rid]
    if family not in reg["pop"]:
        raise ValueError(f"{family} does not live in {rid}")
    before = reg["pop"][family]
    reg["pop"][family] = round(max(0.0, before * (1 - float(frac))), 5)
    reg["corpses"] = round(reg["corpses"] + (float(frac) * max(before, 0.2) if corpses is None else float(corpses)), 5)
    s["log"].append({"t": P3.now(g), "region": rid, "what": why, "family": family, "from": before, "to": reg["pop"][family]})
    return {"region": rid, "family": family, "from": before, "to": reg["pop"][family], "corpses": reg["corpses"]}


def battle(g, rid, size=1.0, prof=None):
    prof = prof or P3.load()
    reg = st(g, prof)["regions"][rid]
    reg["corpses"] = round(reg["corpses"] + 0.5 * float(size), 5)
    return {"region": rid, "corpses": reg["corpses"]}


def lure(g, family, src, dst, n=0.3, prof=None):
    prof = prof or P3.load()
    s = st(g, prof)
    a, b = s["regions"][src]["pop"], s["regions"][dst]["pop"]
    if family not in a:
        raise ValueError(f"{family} does not live in {src}")
    moved = round(a[family] * float(n), 5)
    a[family] = round(a[family] - moved, 5)
    b[family] = round(min(T()["params"]["cap"], b.get(family, 0.0) + moved), 5)
    s["log"].append({"t": P3.now(g), "what": "lure", "family": family, "from": src, "to": dst, "moved": moved})
    return {"family": family, "from": src, "to": dst, "moved": moved}


def poison(g, rid, family, n=0.5, prof=None):
    return kill(g, rid, family, n, corpses=0.1 * float(n), prof=prof, why="poison")


def clear_lair(g, rid, lair, prof=None):
    prof = prof or P3.load()
    reg = st(g, prof)["regions"][rid]
    reg["lairs"].setdefault(lair, {})["owner"] = None
    reg["lairs"][lair]["cleared_t"] = P3.now(g)
    return {"region": rid, "lair": lair, "owner": None}


def tick(g, roller, days=1, prof=None):
    prof = prof or P3.load()
    p = T()["params"]
    s = st(g, prof)
    days = max(0, min(int(days), p["max_tick_days"]))
    facts = []
    for rid, r in regions(prof).items():
        reg = s["regions"][rid]
        before = dict(reg["pop"])
        reg["pop"], reg["corpses"] = step(reg["pop"], reg["corpses"], r, p, days)
        claimers = {f: reg["pop"].get(f, 0) for f in (r.get("claimers") or []) if reg["pop"].get(f, 0) > 0.05}
        for lair, ls in reg["lairs"].items():
            if ls.get("owner") is None and claimers and roller is not None:
                for _ in range(days):
                    if P3.chance(roller, p["lair_claim_chance"], f"foodweb lair {lair} claimed? ({rid})", who="foodweb"):
                        ls["owner"] = P3.pick(roller, claimers, f"foodweb lair {lair} claimant ({rid})", who="foodweb")
                        ls["claimed_t"] = P3.now(g)
                        facts.append({"type": "LAIR_CLAIMED", "dm_only": True, "region": rid, "lair": lair, "by": ls["owner"]})
                        P3.publish(g, "lair_claimed", {"region": rid, "lair": lair, "family": ls["owner"]}, prof=prof)
                        break
        moved = {k: (before[k], reg["pop"][k]) for k in reg["pop"] if abs(reg["pop"][k] - before.get(k, 0)) > 0.05}
        if moved:
            facts.append({"type": "ECOLOGY_SHIFT", "dm_only": True, "region": rid, "moved": moved})
    s["last_t"] = P3.now(g)
    return facts


def on_time(g, t0, t1, roller=None, prof=None):
    days = int(t1 // P3.DAY) - int(t0 // P3.DAY)
    if days <= 0 or not P3.peek_state(g, SYS).get("regions"):
        return []
    return tick(g, roller, days, prof)


def why(g, prof, family, rid=None):
    """Explain why a family is (more / less) here: its population vs reference and the links that pushed it."""
    rids = [rid] if rid else [x for x, r in regions(prof).items() if family in (r.get("start") or {})]
    out = []
    for x in rids:
        r = regions(prof)[x]
        ref = reference(prof, x)
        pop = peek_region(g, prof, x)["pop"]
        reasons = []
        for pred, prey in _links(r, "eats"):
            if prey == family and pop.get(pred, 0) < ref.get(pred, 0) * 0.8:
                reasons.append(f"its predator {pred} is down ({pop[pred]:.2f} vs {ref[pred]:.2f})")
            if prey == family and pop.get(pred, 0) > ref.get(pred, 0) * 1.2:
                reasons.append(f"its predator {pred} is up")
            if pred == family and pop.get(prey, 0) > ref.get(prey, 0) * 1.2:
                reasons.append(f"its prey {prey} is plentiful")
        for a, b in _links(r, "competes"):
            other = b if a == family else a if b == family else None
            if other and pop.get(other, 0) < ref.get(other, 0) * 0.8:
                reasons.append(f"its rival {other} is weakened")
        if family in [s if not isinstance(s, tuple) else s[0] for s in _links(r, "scavenges")] and peek_region(g, prof, x)["corpses"] > 0.05:
            reasons.append("there are corpses to feed on")
        for lair, ls in peek_region(g, prof, x)["lairs"].items():
            if ls.get("owner") == family and ls.get("claimed_t") is not None:
                reasons.append(f"it moved into the empty lair: {lair}")
        out.append({"region": x, "pop": pop.get(family), "reference": ref.get(family), "reasons": reasons or ["nothing unusual: the web is near its balance"]})
    return out


def director_items(g):
    prof = P3.load()
    out = []
    for rid in (P3.peek_state(g, SYS).get("regions") or {}):
        if rid not in regions(prof):
            continue
        fm = {}
        for d in (regions(prof)[rid].get("domains") or [])[:1]:
            fm = family_multipliers(g, prof, d)
        big = {k: v for k, v in fm.items() if v >= 1.5 or v <= 0.6}
        if big:
            out.append({"region": rid, "shifted": big})
    return out


def _on_killed(g, ev, ctx):
    prof = ctx.get("prof") or P3.load()
    d = ev["d"]
    fam = family_of(prof, d.get("family") or d.get("what") or "")
    rid = d.get("region") or region_of(prof, d.get("domain") or "")
    if not fam or not rid or rid not in regions(prof) or fam not in (regions(prof)[rid].get("start") or {}):
        return []
    return [{"type": "ECOLOGY_KILL", "dm_only": True, **kill(g, rid, fam, float(d.get("n", 0.15)), prof=prof)}]


SUBSCRIBES = {"creature_killed": _on_killed}


# ------------------------------------------------------------------ CLI
USAGE = ("ecology status [region] | why <creature|family> [--region R] | kill <creature|family> --region R [--n 0.3] | battle --region R [--size 1] | "
         "lure <family> --from A --to B [--n] | poison <family> --region R [--n] | clear-lair <lair> --region R | tick [days]   (DM-only)")


def _body(g, a, prof, roller, dm):
    import cli_phase3 as C
    C.need_dm(dm, "ecology")
    act, rest = (a.rest or ["status"])[0], (a.rest or [])[1:]
    if act == "status":
        st(g, prof)
        rids = [rest[0]] if rest else list(regions(prof))
        return {"summary": f"{len(rids)} region(s)", "regions": {r: {"pop": peek_region(g, prof, r)["pop"], "reference": reference(prof, r), "corpses": peek_region(g, prof, r)["corpses"],
                                                                     "lairs": peek_region(g, prof, r)["lairs"], "encounter_mults": family_multipliers(g, prof, (regions(prof)[r].get("domains") or [None])[0])} for r in rids}}
    name = " ".join(rest)
    if act == "why":
        fam = family_of(prof, name) or name
        return {"summary": f"why {fam}", "why": why(g, prof, fam, a.region)}
    if act == "kill":
        fam = family_of(prof, name) or name
        return {"summary": f"{fam} reduced in {a.region}", "result": kill(g, a.region, fam, a.n if a.n is not None else 0.3, prof=prof)}
    if act == "battle":
        return {"summary": f"corpses left in {a.region}", "result": battle(g, a.region, a.size or 1.0, prof)}
    if act == "lure":
        return {"summary": f"{name} lured {a.src} -> {a.dst}", "result": lure(g, name, a.src, a.dst, a.n if a.n is not None else 0.3, prof)}
    if act == "poison":
        return {"summary": f"{name} poisoned in {a.region}", "result": poison(g, a.region, name, a.n if a.n is not None else 0.5, prof)}
    if act == "clear-lair":
        return {"summary": f"{name} cleared", "result": clear_lair(g, a.region, name, prof)}
    if act == "tick":
        f = tick(g, roller, int(rest[0]) if rest else 1, prof)
        return {"summary": f"{len(f)} ecology change(s)", "facts": f}
    raise ValueError("usage: " + USAGE)


def cmd(ctx, a):
    import cli_phase3 as C
    return C.run(ctx, "ecology", _body)


def register(add):
    import cli_phase3 as C
    s = add("ecology", cmd, help="Phase 3 #3 monster food web (populations, predators, scavengers, lairs; feeds the bestiary director): " + USAGE)
    s.add_argument("rest", nargs="*"); C.scope_arg(s)
    s.add_argument("--region"); s.add_argument("--from", dest="src"); s.add_argument("--to", dest="dst"); s.add_argument("--n", type=float); s.add_argument("--size", type=float)
