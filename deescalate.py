#!/usr/bin/env python3.11
"""deescalate.py: FB-51 addendum: the INVERSE of the combat trigger.  Combat can be broken by conversation.

`cli.py deescalate <speaker> <approach> [--targets ids] [--offer tags] [--d20 N]`   approach: surrender_demand | parley | bluff | intimidate | persuade | truce
  * ONE social check by the speaker (engine dice, or the player's d20 under the table dice mode) is compared against a DC PER ENEMY:
        base by MOOD band   PANIC 6 | COWARD 9 | WARY 12 | STEADY 15 | AGGRESSIVE 18 | FANATIC 24
        HP state            enemy <=25% HP -4, <=50% -2, unhurt +2
        who is winning      party% minus enemy% (HP pools): >=30 -3, >=10 -1, <=-10 +1, <=-30 +3
        allies fallen       -1 each (max -3), their leader down -2
        the offer           quarter/safe_passage/pay/loot/pardon -2 (pardon -3), ransom/leave -1; free text 0
  * SUCCESS per enemy:  PANIC/COWARD -> flee (margin<5) or surrender (>=5);  WARY -> stand down (<5) or surrender (>=5, demand/intimidate);
        STEADY -> stand down, surrender at >=10 for demand/intimidate;  AGGRESSIVE -> stand down only if an offer/truce is on the table;
        FANATIC -> only a margin >=10 stands them down; they never surrender.
  * Nobody left fighting -> prompt `encounter-end`; only stand-downs -> TENSE STANDOFF (enc.standoff) which any further hostile act re-triggers (hostile.py).
  * FAILURE: combat continues; in initiative the attempt costs the speaker's action (a bad failure, margin <= -5, also their bonus action: tempo lost).
  * An enemy speaker (NPC asking the PCs to stop) is a prompt only: the PCs decide, the engine never takes that choice from the player.
  * MORALE BREAK NOTES: `morale_breaks()` flags an enemy that is at a break point (PANIC/COWARD band, <=25% HP, leader down, half its side fallen), once per reason.
"""
import json, os

BASE = {"PANIC": 6, "COWARD": 9, "WARY": 12, "STEADY": 15, "AGGRESSIVE": 18, "FANATIC": 24}
SKILL = {"surrender_demand": "intimidation", "intimidate": "intimidation", "parley": "persuasion", "persuade": "persuasion", "truce": "persuasion", "bluff": "deception"}
APPROACHES = tuple(SKILL)
OFFER = {"quarter": -2, "safe_passage": -2, "pay": -2, "loot": -2, "pardon": -3, "ransom": -1, "leave": -1}
OUT = ("dead", "fled", "surrendered")


def _live_foes(enc):
    return [c for c in enc["combatants"].values() if c["side"] != "party" and not c["dead"] and not c["fled"] and not c.get("surrendered")]


def band_of(c):
    return ((c.get("mood") or {}).get("current") or "STEADY").upper()


def _pct(cs):
    mx = sum(max(1, c["max_hp"]) for c in cs) or 1
    return 100.0 * sum(max(0, c["hp"]) for c in cs) / mx


def dc_for(enc, c, offer_tags=(), approach="parley"):
    """DC to talk this enemy down, plus the itemised reasons."""
    band = band_of(c)
    parts = [(f"mood {band}", BASE.get(band, 15))]
    pct = 100.0 * max(0, c["hp"]) / max(1, c["max_hp"])
    parts.append(("HP %d%%" % pct, -4 if pct <= 25 else -2 if pct <= 50 else 2 if pct >= 100 else 0))
    party = [x for x in enc["combatants"].values() if x["side"] == "party"]
    foes = [x for x in enc["combatants"].values() if x["side"] == c["side"]]
    diff = _pct(party) - _pct(foes)
    parts.append((f"party leads by {diff:.0f} pts HP", -3 if diff >= 30 else -1 if diff >= 10 else 3 if diff <= -30 else 1 if diff <= -10 else 0))
    fallen = len([x for x in foes if x["dead"] or x["fled"] or x.get("surrendered")])
    parts.append((f"{fallen} ally down", -min(3, fallen)))
    leaders = [x for x in foes if x.get("is_leader") and x["id"] != c["id"]]
    if leaders and all(x["dead"] or x["fled"] for x in leaders):
        parts.append(("leader down", -2))
    off = sum(OFFER.get(t, 0) for t in offer_tags)
    off = max(-4, off)
    if offer_tags:
        parts.append(("offer " + "/".join(offer_tags), off))
    dc = max(3, min(30, sum(v for _, v in parts)))
    return dc, parts


def outcome(c, approach, margin, offered):
    band = band_of(c)
    hard = approach in ("surrender_demand", "intimidate")
    if band in ("PANIC", "COWARD"):
        return "surrender" if margin >= 5 else "flee"
    if band == "WARY":
        return "surrender" if (margin >= 5 and hard) else "stand_down"
    if band == "STEADY":
        return "surrender" if (margin >= 10 and hard) else "stand_down"
    if band == "AGGRESSIVE":
        return "stand_down" if (offered or approach == "truce" or margin >= 5) else "refuse"
    return "stand_down" if margin >= 10 else "refuse"                          # FANATIC


def attempt(ctx, a):
    """Run inside with_rules (store mutate). Returns a normal result dict."""
    import features as F, creatures
    R_ = ctx.rules
    enc = R_.enc
    sp = R_.c(a.speaker)
    approach = a.approach
    if approach not in APPROACHES:
        raise ValueError(f"approach must be one of {', '.join(APPROACHES)}")
    if sp["side"] != "party":
        txt = f"{sp['name']} is calling for the fight to stop ({approach}). The PCs decide: stand down, hear them out, or press on (their choice, no roll)."
        return {"ok": True, "summary": txt, "facts": [{"type": "DE_ESCALATION", "speaker": sp["id"], "npc_offer": True, "strip": f"DE-ESCALATION ATTEMPT (by {sp['name']}): the PCs choose whether to stop"},
                                                       {"type": "NEEDS_DM_RULING", "topic": "NPC de-escalation offer", "detail": txt, "blocking": True}]}
    ids = [x for x in (a.targets or "").split(",") if x]
    foes = [enc["combatants"][i] for i in ids] if ids else _live_foes(enc)
    foes = [c for c in foes if c["side"] != "party" and not c["dead"] and not c["fled"] and not c.get("surrendered") and c["hp"] > 0]
    if not foes:
        return {"ok": False, "summary": "no willing-to-listen enemies to address", "facts": []}
    tags = [t.strip().lower() for t in (a.offer or "").replace(";", ",").split(",") if t.strip()]
    skill = SKILL[approach]
    ability = creatures.SKILL_ABILITY[skill]
    res = R_.check(sp, ability, dc=None, adv=False, dis=False, d20=[int(x) for x in a.d20.split(",")] if a.d20 else None, reason=f"{approach} ({skill})",
                   skill=skill, use_sheet_skill=True, intimidation=(skill == "intimidation"))
    total = res["total"]
    facts = list(res["facts"])
    lines, results = [], []
    for c in foes:
        dc, parts = dc_for(enc, c, tags, approach)
        margin = total - dc
        if margin >= 0:
            out = outcome(c, approach, margin, bool(tags))
        else:
            out = "refuse"
        if out == "surrender":
            c["surrendered"] = True
        elif out == "flee":
            c["fleeing"] = True
        elif out == "stand_down":
            c["stand_down"] = True
        results.append({"id": c["id"], "dc": dc, "margin": margin, "outcome": out, "dc_dm_only": parts})
        lines.append(f"{c['name']} {out.replace('_', ' ')} (DC {dc}, rolled {total})")
    live = [c for c in _live_foes(enc) if c["hp"] > 0 and not c.get("stand_down") and not c.get("fleeing")]
    standing = [c for c in _live_foes(enc) if c.get("stand_down")]
    tempo = ""
    if enc.get("active") and enc.get("order"):
        F.spend(R_, sp, "action", f"{approach} (de-escalation)")
        if all(r["outcome"] == "refuse" for r in results) and min(r["margin"] for r in results) <= -5:
            F.spend(R_, sp, "bonus", "tempo lost (failed parley)")
            tempo = " The failed attempt cost the speaker their action and bonus action."
        else:
            tempo = " The attempt cost the speaker their action."
    nxt = ""
    if not live:
        if standing:
            enc["standoff"] = True
            nxt = "TENSE STANDOFF: nobody is fighting; any further hostile act re-triggers combat. Narrate the held breath; end the encounter when the terms are settled."
        else:
            nxt = "Nobody is left fighting: run `encounter-end` (the yielded/fled are handled by the aftermath)."
        facts.append({"type": "NEEDS_DM_RULING", "topic": "DE-ESCALATION SUCCEEDED", "detail": nxt, "blocking": False})
    strip = f"DE-ESCALATION ATTEMPT: {sp['name']} ({approach}, {skill} {total}): " + "; ".join(lines) + (" -> " + nxt.split(":")[0] if nxt else " -> combat continues")
    facts.append({"type": "DE_ESCALATION", "speaker": sp["id"], "approach": approach, "total": total, "results": results, "offer": tags, "strip": strip, "dm_only_detail": True})
    return {"ok": True, "facts": facts, "summary": strip + tempo + (" " + nxt if nxt else "")}


# ---------------------------------------------------------------- proactive morale-break notes
def morale_breaks(st, noted):
    """Enemies newly at a break point -> [(cid, reason)], recording them in `noted` (dict cid -> [reasons])."""
    enc = (st or {}).get("encounter") or {}
    if not (enc.get("active") and enc.get("order")):
        return []
    out = []
    foes_all = [c for c in enc["combatants"].values() if c["side"] != "party"]
    for c in _live_foes(enc):
        if c["hp"] <= 0 or c.get("stand_down") or c.get("fleeing"):
            continue
        reasons = []
        band = band_of(c)
        if band in ("PANIC", "COWARD"):
            reasons.append(f"mood {band.lower()}")
        if c["hp"] * 4 <= c["max_hp"]:
            reasons.append("down to a quarter HP")
        leaders = [x for x in foes_all if x.get("is_leader") and x["id"] != c["id"]]
        if leaders and all(x["dead"] or x["fled"] for x in leaders):
            reasons.append("its leader has fallen")
        gone = len([x for x in foes_all if x["dead"] or x["fled"] or x.get("surrendered")])
        if foes_all and gone * 2 >= len(foes_all) and len(foes_all) > 1:
            reasons.append("half its side is down")
        for r in reasons:
            if r not in noted.setdefault(c["id"], []):
                noted[c["id"]].append(r)
                out.append((c["id"], c["name"], r))
    return out
