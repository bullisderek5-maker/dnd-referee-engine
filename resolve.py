#!/usr/bin/env python3.11
"""resolve.py: CHECK RESOLUTION against the right opposition per D&D rules.

 - skill checks vs a DC from the DIFFICULTY LADDER (Claude proposes a tier; a fixed table maps tier -> DC; a raw DC is refused unless it is an OFFICIAL fixed DC)
 - contested checks (Insight vs Deception, Athletics vs Athletics/Acrobatics) and passive opposition (Stealth vs Passive Perception)
 - saves vs spell/ability DCs, attacks vs AC (delegated to rules.py)
 - NPC attitude (Friendly/Helpful = Advantage, Hostile = Disadvantage to influence) and MOOD modifiers (a FANATIC is harder to intimidate than a COWARD)
Every roll goes through the dice service (engine or the player's physical d20) and the audit/event log.  Output = FACTS; DC and opposition are DM-only fields.
"""
import json, os
import common, creatures, pc_records, features as F

_C = {"mt": None, "d": None}


def ladder():
    p = common.static_path("difficulty_ladder.json")
    mt = os.path.getmtime(p)
    if _C["mt"] != mt:
        _C["d"], _C["mt"] = json.load(open(p, encoding="utf8")), mt
    return _C["d"]


class LadderError(ValueError):
    pass


def tier_name(tier):
    lad = ladder()
    t = str(tier).lower().strip().replace("-", "_")
    t = lad["aliases"].get(t, lad["aliases"].get(str(tier).lower().strip(), t))
    t = t.replace(" ", "_")
    if t not in lad["tiers"]:
        raise LadderError(f"unknown difficulty tier {tier!r}; use one of: {', '.join(lad['tiers'])}")
    return t


def dc_for(tier=None, official=None, raw=None):
    """Return (dc, label). Claude may give a TIER or an OFFICIAL fixed-DC name; a raw number is refused."""
    lad = ladder()
    if raw is not None:
        raise LadderError(f"a raw DC ({raw}) cannot be passed by the narrator: propose a tier ({', '.join(lad['tiers'])}) or an official fixed DC ({', '.join(lad['official_dcs'])})")
    if official:
        if official not in lad["official_dcs"]:
            raise LadderError(f"{official!r} is not an official fixed DC; known: {', '.join(lad['official_dcs'])}")
        return lad["official_dcs"][official], f"official:{official}"
    t = tier_name(tier or "medium")
    return lad["tiers"][t], t


def mood_mod(skill, band):
    return ladder()["mood_dc_mod"].get(skill, {}).get(band or "STEADY", 0)


def passive(rec_or_c, skill="perception"):
    if "stats" in rec_or_c and rec_or_c.get("stats"):
        return rec_or_c["stats"]["passive"].get(skill, 10 + rec_or_c["stats"]["skills"].get(skill, 0))
    return 10 + rec_or_c.get("skills", {}).get(skill, rec_or_c["abilities"]["wis"]["mod"])


def skill_total_options(c, skill):
    """Candidate (ability, skill_bonus_over_ability, note) options for this actor, including Primal Knowledge's Strength variant while raging."""
    ab = creatures.SKILL_ABILITY[skill]
    skills = c.get("skills") or {}
    mod = c["abilities"][ab]["mod"]
    total = skills.get(skill, mod)
    # FB-172: honor an explicit proficiency list as a backstop. A companion/NPC combatant that
    # resolved from a STALE encounter-combatant cache (built before its skills_prof was known) would
    # otherwise roll a trained skill UNTRAINED. If skills_prof says the actor is proficient, ensure the
    # bonus is at least ability_mod + proficiency_bonus. max() preserves any expertise already baked in.
    prof_list = c.get("skills_prof")
    if prof_list and skill in prof_list:
        pb = c.get("pb") or 0
        total = max(total, mod + pb)
    opts = [(ab, total - mod, "standard")]
    if c.get("rage") and F.has(c, "primal_knowledge") and skill in ("acrobatics", "intimidation", "perception", "stealth", "survival") and ab != "str":
        prof = total - mod
        opts.append(("str", prof, "Primal Knowledge: Strength-based while raging"))
    return opts


def choose_option(c, skill):
    opts = skill_total_options(c, skill)
    best = opts[0]
    for o in opts[1:]:
        bonus_o = c["abilities"][o[0]]["mod"] + o[1] + (4 if o[0] == "str" and c.get("rage") else 0)    # Rage gives Advantage on Strength checks (~+4 average)
        bonus_b = c["abilities"][best[0]]["mod"] + best[1]
        if bonus_o >= bonus_b:
            best = o
    return best


def _score_to_attitude(score):
    """FB-173: map a relationship score (-5..+5) to an SRD attitude band."""
    if score <= -3:
        return "hostile"
    if score < 0:
        return "unfriendly"
    if score == 0:
        return "neutral"
    if score <= 2:
        return "friendly"
    return "helpful"


def relationship_attitude(target_rec, actor_id):
    """FB-173: the target's attitude toward THIS specific actor, from its per-target relationship model
    (relationships[<actor>] -> relationships['_baseline']), mapped to an SRD band. Returns None when the
    record carries no relationships model, so the caller falls back to the flat agenda.attitude_to_party."""
    rel = (target_rec or {}).get("relationships")
    if not isinstance(rel, dict) or not rel:
        return None
    entry = rel.get(actor_id) or rel.get("_baseline")
    if not isinstance(entry, dict) or "score" not in entry:
        return None
    return _score_to_attitude(entry.get("score", 0))


def skill_check(rules, c, skill, tier=None, official=None, target=None, target_rec=None, kind="dc", d20=None, adv=False, dis=False, tags=(), reason="", extra_bonus=0):
    """kind: 'dc' (ladder tier), 'contested' (target rolls its counter-skill), 'passive' (DC = target's passive Perception), 'none' (just roll). Returns a result dict with facts."""
    lad = ladder()
    ability, over, note = choose_option(c, skill)
    extra_adv, extra_dis, notes = [], [], [note] if note != "standard" else []
    band = None
    attitude = None
    if target_rec is not None:
        # FB-173: prefer the target's per-ACTOR relationship over the flat party-wide attitude; fall back to it.
        attitude = relationship_attitude(target_rec, c.get("id")) or target_rec["agenda"].get("attitude_to_party")
        band = (target_rec["mood"].get("current") or None)
    if skill in lad["social_skills"] and attitude:
        eff = lad["attitude_roll"].get(attitude)
        if eff == "adv":
            extra_adv.append(f"target is {attitude.title()} (SRD attitude)")
        elif eff == "dis":
            extra_dis.append(f"target is {attitude.title()} (SRD attitude)")
    dc = None
    label = None
    opp = None
    if kind == "dc":
        dc, label = dc_for(tier, official)
        if skill in lad["mood_dc_mod"] and band:
            mm = mood_mod(skill, band)
            if mm:
                dc += mm; notes.append(f"mood {band}: DC {mm:+d}")
    elif kind == "passive":
        if target_rec is None:
            raise LadderError("passive opposition needs a target record")
        dc = passive(target_rec); label = "passive Perception of target"
    elif kind == "contested":
        if target_rec is None:
            raise LadderError("a contested check needs a target")
        counter = lad["contests"].get(skill)
        if counter is None or counter.startswith("passive"):
            raise LadderError(f"{skill} has no contested counter-skill; use kind=passive or a tier")
        cs = counter.split("|")
        stt = target_rec["stats"]
        pick = max(cs, key=lambda s: stt["skills"].get(s, 0))
        cab = creatures.SKILL_ABILITY[pick]
        bonus = stt["skills"].get(pick, stt["abilities"][cab]["mod"])
        rr = rules.r.roll(f"d20{bonus:+d}" if bonus else "d20", who=target_rec["id"], context=f"contested {pick} vs {c['id']}'s {skill}")
        dc = rr["total"]; label = f"contested: {target_rec['name']} {pick} {rr['total']}"
        opp = {"skill": pick, "total": rr["total"], "natural": rr.get("natural")}
    if extra_bonus:
        notes.append(f"situational modifier {extra_bonus:+d}")
    res = rules.check(c, ability, dc=None if kind == "none" else dc, skill_bonus=over + extra_bonus, adv=adv, dis=dis, d20=d20, reason=reason or skill, skill=skill,
                      extra_adv=extra_adv, extra_dis=extra_dis, intimidation=(skill == "intimidation"))
    f = res["facts"][0]
    success = None if kind == "none" else (res["total"] > dc if kind == "contested" else res["total"] >= dc)     # contest tie: situation unchanged (no success)
    fact = {"type": "CHECK", "who": c["id"], "skill": skill, "ability": ability, "natural": f["natural"], "total": res["total"], "advantage": f["advantage"],
            "adv_reasons": f.get("adv_reasons"), "dis_reasons": f.get("dis_reasons"), "success": success, "source": f["source"], "tags": list(tags),
            "dc_dm_only": dc, "tier_dm_only": label, "opposition_dm_only": opp, "notes_dm_only": notes}
    return {"ok": True, "success": success, "total": res["total"], "natural": f["natural"], "dc": dc, "tier": label, "facts": [fact],
            "summary": f"{c['name']} {skill} check: {res['total']} (nat {f['natural']}) -> {'SUCCESS' if success else 'FAIL' if success is False else 'rolled'}"}


def save_vs(rules, target, ability, dc, **kw):
    return rules.save(target, ability, dc, **kw)
