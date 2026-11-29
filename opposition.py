#!/usr/bin/env python3.11
"""opposition.py (FB-135): checks aimed at a creature are rolled against THAT creature's own profile, never a number the narrator typed.

  deception            -> contested: the target rolls Insight.            insight  -> contested: the target rolls Deception.
  persuasion / intimidation / performance -> resist DC = 10 + target's Insight bonus (passive Insight) + mood mod + ask-size rung (data/tables/ask_ladder.json).
  stealth / sleight_of_hand -> passive Perception of every observer (highest wins); --searching: each observer ROLLS Perception instead.
  perception (a PC looking for a hider) -> the hider rolls Stealth.      athletics / acrobatics -> contested vs the target's Athletics|Acrobatics.
  animal_handling      -> beast DC = 10 + Wis mod + threat (CR, shrinking with beast.py trust stage) + ask-size rung (calm..bond).
Target = --vs <creature id[,id...]> (a stored NPC; hydrated from its template on first contact) or --vs-monster <name> (a wild creature from the monster list).
A typed --dc on any of these skills is refused unless --obstacle says it is not a creature (a lock, a cliff).
"""
import json, math, os

import common, creatures, dice

HERE = os.path.dirname(os.path.abspath(__file__))


def table():
    return json.load(open(os.path.join(HERE, "data", "tables", "ask_ladder.json"), encoding="utf8"))


def refused_skills():
    return set(table()["refuse_typed_dc"])


def guarded_skills(t=None):
    t = t or table()
    return set(t["resist_skills"]) | set(t["contest"]) | set(t["passive_vs"]) | set(t["beast_skills"])


def _cr(v):
    try:
        s = str(v)
        return float(s.split("/")[0]) / float(s.split("/")[1]) if "/" in s else float(s)
    except Exception:
        return 0.0


def profile(ref, monster=False):
    """Normalised opposition profile {id,name,kind,abil{},skills{},passive{},cr,mood,attitude}. NPCs hydrate once, by seed; monsters read their stat block."""
    if monster:
        import monsters
        m = monsters.get(ref)
        ab = {k: v["mod"] for k, v in m["abilities"].items()}
        sk = {k.replace(" ", "_").lower(): v for k, v in (m.get("skills_map") or {}).items()}
        return {"id": common.slug(m["name"]), "name": m["name"], "kind": "beast", "abil": ab, "skills": sk, "passive": {"perception": m.get("passive_perception", 10 + ab["wis"])},
                "cr": _cr(m.get("cr")), "mood": None, "attitude": None, "rec": None}
    store = creatures.CreatureStore()
    cr = store.get(ref)
    d = cr.to_dict()
    if not (d.get("hydrated") and d.get("stats")):
        if not d.get("template") and not d.get("stats"):
            raise KeyError(f"{ref!r} has no stat profile and no template; build it first (npc-create --template ...)")
        import npc
        cr, _ = npc.hydrate(store, d["id"])
        d = cr.to_dict()
    st = d["stats"]
    ab = {k: v["mod"] for k, v in st["abilities"].items()}
    return {"id": d["id"], "name": d["name"], "kind": "beast" if (st.get("creature_type") or "").lower() in ("beast", "monstrosity") else "person",
            "abil": ab, "skills": st.get("skills") or {}, "passive": st.get("passive") or {}, "cr": _cr(st.get("cr")),
            "mood": (d.get("mood") or {}).get("current"), "attitude": (d.get("agenda") or {}).get("attitude_to_party"), "rec": d}


def bonus(p, skill):
    s = p["skills"].get(skill)
    if s is not None:
        return int(s)
    return p["abil"][creatures.SKILL_ABILITY[skill]]


def passive(p, skill="perception"):
    v = p["passive"].get(skill)
    return int(v) if v is not None else 10 + bonus(p, skill)


def bubble_ft(p, light="bright"):
    """Passive-perception range in feet: record override, else 5 ft per point of passive Perception, scaled by light (darkvision-ish senses ignore dark)."""
    B = table()["perception_bubble"]
    rec = p.get("rec") or {}
    base = rec.get("perception_bubble_ft") or B["ft_per_passive"] * passive(p, "perception")
    sc = B["light"].get(light or "bright", 1.0)
    if light == "dark" and B.get("darkvision_ignores_dark") and "darkvision" in json.dumps((rec.get("stats") or {}).get("senses") or p.get("senses") or "").lower():
        sc = 1.0
    return int(base * sc)


def parse_dist(s):
    out = {}
    for part in (s or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            try: out[k.strip()] = float(v)
            except ValueError: pass
    return out


def _roll(ctx, p, skill, why):
    b = bonus(p, skill)
    r = ctx.rules.r.roll(f"d20{b:+d}" if b else "d20", who=p["id"], context=f"{skill} for {why}")
    return r["total"], r.get("natural")


def _lock_key(actor, tid, rung):
    return f"{actor}:{tid}:{rung}"


def locks(g):
    return g.setdefault("opposition_locks", {}) if isinstance(g, dict) else {}


def compute(ctx, actor, skill, vs, vs_monster, ask, searching, dc_mod, beast_id, game, extra=None):
    """Return dict(dc, label, notes, adv[], dis[], facts, blocked(str|None), fail_effect). Never rolls the actor."""
    T = table()
    extra = extra or {}
    notes, adv, dis = [], [], []
    out = {"dc": None, "label": None, "notes": notes, "adv": adv, "dis": dis, "opposition": None, "blocked": None, "fail": None, "rung": None, "locks": None}
    refs = [x.strip() for x in (vs or "").split(",") if x.strip()]
    profs = [profile(x) for x in refs] or ([profile(vs_monster, monster=True)] if vs_monster else [])
    if not profs:
        raise KeyError("name the target with --vs <creature id> (or --vs-monster <name>)")
    lead = profs[0]
    soc = skill in T["resist_skills"]
    if skill in T["beast_skills"]:
        rungs = T["beast"]["rungs"]
        if not ask or ask not in rungs:
            out["blocked"] = f"animal_handling needs --ask <rung>: {', '.join(rungs)}"
            return out
        beasts = (game or {}).get("beasts") or {}
        b = beasts.get(beast_id) if beast_id else None
        stage = "wild"
        if b:
            import beast as BE
            stage = BE.stage(b.get("trust", 0))
        need = T["beast"]["requires_stage"].get(ask)
        order = [s for _, s in __import__("beast").STAGES]
        if need and order.index(stage) < order.index(need):
            out["blocked"] = f"{ask} needs beast trust stage '{need}' (now '{stage}'): build trust over meals and checks (beast trust), then ask again"
            return out
        thr = min(T["beast"]["threat_cap"], math.ceil(lead["cr"])) * T["beast"]["threat_by_stage"].get(stage, 1.0)
        dc = 10 + lead["abil"]["wis"] + int(round(thr)) + rungs[ask]
        notes += [f"beast {lead['name']}: 10 + Wis {lead['abil']['wis']:+d} + threat {int(round(thr))} (CR {lead['cr']:g}, stage {stage}) + rung {ask} {rungs[ask]:+d}"]
        out.update(dc=dc + dc_mod, label=f"beast:{ask}", rung=("beast", ask), fail={"kind": "beast", "beast": beast_id, "lockout_s": T["beast"]["lockout_s"], "trust": T["beast"]["fail_trust"]})
    elif soc:
        rungs = T["social"]["rungs"]
        rung = ask or "chat"
        if rung not in rungs:
            out["blocked"] = f"unknown --ask rung {rung!r}: {', '.join(rungs)}"
            return out
        if soc:
            import resolve
            will = 10 + bonus(lead, "insight")
            mm = resolve.mood_mod(skill, lead["mood"]) if lead["mood"] else 0
            dc = will + mm + rungs[rung] + dc_mod
            notes += [f"{lead['name']}: 10 + Insight {bonus(lead,'insight'):+d} (will {will}) + mood {lead['mood'] or '-'} {mm:+d} + rung {rung} {rungs[rung]:+d}"]
            att = {"friendly": "adv", "helpful": "adv", "hostile": "dis"}.get(lead["attitude"] or "")
            (adv if att == "adv" else dis if att == "dis" else []).append(f"target is {str(lead['attitude']).title()} (SRD attitude)") if att else None
            out.update(dc=dc, label=f"resist:{rung}", rung=("social", rung))
            if rung in T["social"]["lockout_rungs"]:
                out["fail"] = {"kind": "social", "lockout_s": T["social"]["lockout_s"]}
    elif skill in T["passive_vs"]:
        counter = T["passive_vs"][skill]
        B = T["perception_bubble"]
        dist = parse_dist(extra.get("dist")); light = extra.get("light") or "bright"
        inr, outr = [], []
        for p in profs:
            d_ft = dist.get(p["id"]) if p["id"] in dist else dist.get(p["name"])
            bub = bubble_ft(p, light)
            if d_ft is None:
                inr.append(p); notes.append(f"{p['name']}: distance not given, assumed inside the {bub} ft bubble")
            elif d_ft <= bub:
                inr.append(p); notes.append(f"{p['name']}: {d_ft:g} ft is inside the {bub} ft bubble")
            else:
                outr.append(p); notes.append(f"{p['name']}: {d_ft:g} ft is outside the {bub} ft bubble")
        out["observers"] = [p["id"] for p in inr]
        if not inr:
            out.update(dc=None, label="no observer in range", auto=True)
            notes.append("nobody's perception bubble reaches the hider: stealth is automatic")
            return out
        cov = extra.get("cover") or "none"
        if B["cover"].get(cov) and (extra.get("still") or not B["cover_needs_still"]):
            adv.append(f"{cov} cover, holding still (cover gives the hider an edge)")
        elif B["cover"].get(cov):
            notes.append(f"{cov} cover but moving: no edge")
        profs = inr
        lead = profs[0]
        if searching:
            tots = [(_roll(ctx, p, counter, f"{actor}'s {skill}")[0], p["name"]) for p in profs]
            dc, who = max(tots)
            notes += [f"observers search: best {counter} roll {dc} ({who})"]
        else:
            dcs = [(passive(p, counter), p["name"]) for p in profs]
            dc, who = max(dcs)
            notes += [f"highest passive {counter} {dc} ({who}); observers: " + ", ".join(f"{n} {v}" for v, n in dcs)]
        out.update(dc=dc + dc_mod, label=f"passive:{counter}", per_observer={p["id"]: (passive(p, counter) if not searching else None) for p in profs})
    elif skill in T["contest"]:
        cs = T["contest"][skill].split("|")
        pick = max(cs, key=lambda s: bonus(lead, s))
        tot, nat = _roll(ctx, lead, pick, f"{actor}'s {skill}")
        out.update(dc=tot + dc_mod, label=f"contested:{pick}", opposition={"who": lead["id"], "skill": pick, "total": tot, "natural": nat}, contest=True)
        notes += [f"contested: {lead['name']} {pick} {tot}"]
    else:
        raise KeyError(f"{skill} has no opposition rule")
    return out


def apply_fail(game, actor, tid, comp, ctx):
    """On a failed ask: lock that rung for a while; a failed beast ask also costs trust."""
    f = comp.get("fail")
    if not f or not isinstance(game, dict):
        return None
    t = game.get("t") or 0
    if comp.get("rung"):
        locks(game)[_lock_key(actor, tid, comp["rung"][1])] = t + f["lockout_s"]
    eff = f"rung '{comp['rung'][1]}' locked for {f['lockout_s']//60} min"
    if f["kind"] == "beast" and f.get("beast"):
        import beast as BE
        try:
            BE.trust(game, f["beast"], f["trust"], "failed ask: " + comp["rung"][1]); eff += f"; beast trust {f['trust']:+d}"
        except Exception:
            pass
    return eff


def lock_active(game, actor, tid, rung):
    if not isinstance(game, dict) or not rung:
        return None
    until = (game.get("opposition_locks") or {}).get(_lock_key(actor, tid, rung))
    return until if until and (game.get("t") or 0) < until else None
