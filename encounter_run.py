#!/usr/bin/env python3.11
"""encounter_run.py (DMG-2024 build, area 6, GENERAL, every campaign): MONSTER BEHAVIOUR AND ENCOUNTER RUNNING.

Builds on what already exists (mood.py bands, deescalate.morale_breaks break points, ai.py tactics-profile morale) and adds the DM's layer:
  * MOTIVATION     every foe has a reason to be here (hunger, territory, greed, orders, duty, faith, revenge, fear, curiosity, protect, compelled).
                   Explicit c['motivation'] > the campaign's FACTIONS (name keywords, dmg_profile encounter_running.factions) > creature-type default.
                   Motivation decides HOW a broken creature leaves (flee / surrender / parley / fall back / fight on) and feeds ai.morale through
                   morale_overrides(c) (compelled = fearless; greed surrenders more), so the AI's own morale draws honour it.
  * MORALE CHECK   at a break point (PANIC/COWARD, <=25 % HP, leader down, half the side down): d20 + Wis + motivation + band + leader vs
                   DC 10 + 2 per extra reason (logged).  Breaks -> an outcome drawn from the motivation's weights; --apply sets the flags ai.py and
                   rules.py already honour (fleeing / surrendered / stand_down).
  * REINFORCEMENTS a per-encounter plan (pool, trigger round, per-round chance, alarm), rolled each round with logged draws; the narrator adds
                   the arrivals with add-combatant.
  * TENSION/PACE   tension 0-100 from party HP lost, PCs down, foes' HP left and rounds -> lull / rising / peak / crisis, with pacing notes.
  * ADJUST         mid-fight difficulty dials (ease / harden / end) from the observed state; the engine never fudges a die, it changes the fiction.
  * MOB            N identical attackers (or savers) resolved en masse by expected hits.
  * PARTY EXIT     fight-or-flight for the PCs: at crisis the DM offers the exits the fiction supports (campaign data lists the local ones).
Per campaign: dmg_profile.json encounter_running {factions {keyword: motivation}, reinforcement_pools {id: [...]}, retreat_routes [...], notes}.
CLI: cli.py encounter-run status | motivate <id> <motivation> | morale [--apply] | reinforce plan <pool> [--round N --chance P] | reinforce roll |
     tension | adjust | mob <n> <bonus> <ac> [--save] | exits"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "114-115", "section": "Combat Encounters"},
    {"pages": "116-117", "section": "Monster Behavior"},
    {"pages": "118-119", "section": "Encounter Pace and Tension"},
    {"pages": "48", "section": "Adjusting Difficulty"},
    {"pages": "48", "section": "Fight or Flight"},
    {"pages": "82-83", "section": "Mobs"},
]
import common, dmgprofile as DP

BANDS_ORDER = ("PANIC", "COWARD", "WARY", "STEADY", "AGGRESSIVE", "FANATIC")


def T():
    return DP.table("encounter_running")


def _wis(c):
    ab = c.get("abilities") or {}
    w = ab.get("wis")
    if isinstance(w, dict):
        return w.get("mod", (w.get("score", 10) - 10) // 2)
    return (int(w) - 10) // 2 if isinstance(w, (int, float)) else 0


def motivation_for(c, prof=None):
    if c.get("motivation") in T()["motivations"]:
        return c["motivation"], "set"
    prof = prof or DP.load()
    fac = ((prof.get("encounter_running") or {}).get("factions") or {})
    nm = (c.get("name") or "").lower() + " " + (c.get("monster_key") or "").lower()
    for kw, mot in fac.items():
        if kw.lower() in nm and mot in T()["motivations"]:
            return mot, f"faction:{kw}"
    ct = c.get("creature_type") or ""
    for kw, mot in T()["type_defaults"].items():
        if not kw.startswith("_") and kw.lower() in ct.lower():
            return mot, f"type:{kw}"
    return "orders", "default"


def morale_overrides(c):
    """Fed into ai.morale (only for creatures that carry a motivation): compelled -> fearless; greed/fear surrender more; faith/protect hold longer."""
    mot = c.get("motivation")
    if not mot or mot not in T()["motivations"]:
        return {}
    m = T()["motivations"][mot]
    if m["fearless"]:
        return {"fearless": True}
    br = m["break"]
    tot = sum(br.values()) or 1
    hp, ch = (40, 0.5) if m["morale_mod"] <= -2 else (15, 0.2) if m["morale_mod"] >= 2 else (25, 0.35)
    return {"surrender_chance": round((br.get("surrender", 0) + br.get("parley", 0)) / tot, 2), "flee_hp_pct": hp, "flee_chance": ch,
            "leader_dies_chance": 0.3, "allies_fallen_pct": 50, "allies_fallen_chance": 0.25}


def _band(c):
    return ((c.get("mood") or {}).get("current")) or None


def _live_side(enc, side):
    return [x for x in enc["combatants"].values() if x["side"] == side]


def morale_check(roller, enc, c, reasons, prof=None):
    mot, why = motivation_for(c, prof)
    m = T()["motivations"][mot]
    mo = T()["morale"]
    band = _band(c)
    base = {"who": c["id"], "name": c["name"], "motivation": mot, "motivation_from": why, "reasons": list(reasons), "band": band}
    bm = mo["band_mod"].get(band, 0) if band else 0
    if m["fearless"] or bm == "auto_hold":
        return {**base, "result": "holds", "auto": True, "why": "fearless" if m["fearless"] else "FANATIC"}
    dc = mo["dc_base"] + mo["dc_per_extra_reason"] * max(0, len(reasons) - 1)
    if bm == "auto_break":
        res = {**base, "result": "breaks", "auto": True, "dc": dc}
    else:
        side = [x for x in _live_side(enc, c["side"]) if x["id"] != c["id"]]
        leader = any(x.get("is_leader") and not x["dead"] and not x["fled"] and x["hp"] > 0 for x in side)
        mod = _wis(c) + m["morale_mod"] + bm + (mo["leader_alive_bonus"] if leader else 0)
        r = roller.roll(f"d20{mod:+d}" if mod else "d20", who=c["id"], context=f"morale check (DC {dc}): {', '.join(reasons)}")
        res = {**base, "result": "holds" if r["total"] >= dc else "breaks", "roll": r["total"], "mod": mod, "dc": dc, "leader_standing": leader}
    if res["result"] == "breaks":
        w = m["break"] or {"fight_on": 1}
        out, _, _ = roller.draw(w, who=c["id"], context=f"broken morale outcome ({mot})")
        res["outcome"] = out
        res["effect"] = T()["outcome_effects"][out]
    return res


def apply_outcome(c, res):
    o = res.get("outcome")
    if o == "flee":
        c["fleeing"] = True
    elif o == "surrender":
        c["surrendered"] = True
    elif o == "parley":
        c["stand_down"] = True
        c["parley_offer"] = True
    elif o == "fall_back":
        c["falling_back"] = True
    elif o == "fight_on":
        c.setdefault("mood", {}).setdefault("fixed", False)
        c["no_surrender"] = True
    c.setdefault("morale_log", []).append({k: res.get(k) for k in ("result", "outcome", "roll", "dc", "reasons")})
    return c


def run_state(enc):
    return enc.setdefault("dmg_run", {"reinforcements": [], "arrived": [], "morale_noted": {}, "adjust_log": []})


def morale_sweep(roller, st, prof=None, apply=False):
    import deescalate
    enc = st.get("encounter") or {}
    rs = run_state(enc)
    hits = deescalate.morale_breaks(st, rs["morale_noted"])
    by = {}
    for cid, _, why in hits:
        by.setdefault(cid, []).append(why)
    out = []
    for cid, reasons in by.items():
        c = enc["combatants"][cid]
        all_reasons = rs["morale_noted"].get(cid, reasons)
        res = morale_check(roller, enc, c, all_reasons, prof)
        if apply and res["result"] == "breaks":
            apply_outcome(c, res)
            res["applied"] = True
        out.append(res)
    return out


def plan_reinforcements(enc, pool, members, at_round=None, chance=None, alarm=False):
    rs = run_state(enc)
    p = {"pool": pool, "members": list(members), "at_round": at_round, "chance": chance, "alarm": alarm, "status": "waiting"}
    rs["reinforcements"].append(p)
    return p


def roll_reinforcements(roller, enc, alarm_raised=False):
    rs = run_state(enc)
    rnd = enc.get("round") or 0
    out = []
    for p in rs["reinforcements"]:
        if p["status"] != "waiting":
            continue
        due = (p["at_round"] is not None and rnd >= p["at_round"]) or (p["alarm"] and alarm_raised)
        if not due and p["chance"]:
            due = DP.chance(roller, p["chance"], f"reinforcements ({p['pool']}) arrive this round", "encounter")
        if due:
            p["status"] = "arrived"; p["round"] = rnd
            rs["arrived"].append(p["pool"])
            out.append(p)
    return out


def tension(enc):
    cs = list(enc.get("combatants", {}).values())
    party = [c for c in cs if c["side"] == "party" and not c.get("absent")]
    foes = [c for c in cs if c["side"] != "party"]
    if not party or not foes:
        return {"tension": 0, "band": "lull"}
    w = T()["tension"]["weights"]
    p_lost = 1 - sum(max(0, c["hp"]) for c in party) / max(1, sum(c["max_hp"] for c in party))
    down = sum(1 for c in party if c["hp"] <= 0) / len(party)
    active_foes = [c for c in foes if not c["dead"] and not c["fled"] and not c.get("surrendered")]
    f_left = sum(max(0, c["hp"]) for c in active_foes) / max(1, sum(c["max_hp"] for c in foes))
    rnd = min(1.0, (enc.get("round") or 0) / max(1, T()["tension"]["long_fight_rounds"]))
    val = round(100 * (w["party_hp_lost"] * p_lost + w["pcs_down"] * down + w["foes_hp_left"] * f_left + w["rounds"] * rnd) / sum(w.values()))
    band = [b for lo, b in T()["tension"]["bands"] if val >= lo][-1]
    return {"tension": val, "band": band, "party_hp_lost_pct": round(100 * p_lost), "pcs_down": sum(1 for c in party if c["hp"] <= 0),
            "foes_hp_left_pct": round(100 * f_left), "foes_active": len(active_foes), "round": enc.get("round") or 0}


def adjust(enc):
    t = tension(enc)
    a = T()["adjustments"]
    cs = list(enc.get("combatants", {}).values())
    party = [c for c in cs if c["side"] == "party"]
    foes = [c for c in cs if c["side"] != "party"]
    rnd = t["round"]
    p_pct = 100 - t["party_hp_lost_pct"]
    pc_down_early = any(c["hp"] <= 0 for c in party) and rnd < 3
    if t.get("foes_active", 1) and rnd > T()["tension"]["long_fight_rounds"] and t["foes_hp_left_pct"] < 35:
        verdict, menu = "end", ["break the foes now: run a morale check with --apply", "the last foes flee or surrender", "cut to the aftermath"]
    elif pc_down_early or (t["party_hp_lost_pct"] - (100 - t["foes_hp_left_pct"])) >= 40:
        verdict, menu = "ease", a["ease"]
    elif rnd >= 2 and t["foes_hp_left_pct"] < 50 and all(c["hp"] * 2 > c["max_hp"] for c in party if c["max_hp"]):
        verdict, menu = "harden", a["harden"]
    else:
        verdict, menu = "hold", ["the fight is landing where it should: keep the pressure honest"]
    return {**t, "verdict": verdict, "menu": menu, "rule": a["rules"], "party_hp_pct": p_pct, "foes_total": len(foes)}


def mob(n, bonus, target, save=False, adv=None):
    """Expected-value mob resolution.  adv='advantage' | 'disadvantage' (all the mob has it: Pack Tactics, Magic Resistance, Blur ...) uses the
    best/worst of two d20s, like the DMG 2024 Mob Results table's With Advantage / With Disadvantage columns (p.82; dmgwire fix)."""
    mb = T()["mob"]
    p = (21 - (int(target) - int(bonus))) / 20.0
    p = max(mb["min_p"], min(mb["max_p"], p))
    crit = 1 / 20.0
    if adv == "advantage":
        p, crit = 1 - (1 - p) ** 2, 1 - (19 / 20.0) ** 2
    elif adv == "disadvantage":
        p, crit = p * p, (1 / 20.0) ** 2
    hits = round(n * p)
    return {"n": n, "bonus": bonus, ("dc" if save else "ac"): target, "p": round(p, 2), ("successes" if save else "hits"): hits,
            "crits": 0 if save else int(n * crit), "adv": adv, "note": "expected-value mob resolution (engine math)", "dmg_ref": "DMG p.82 Mobs"}


def exits(prof=None):
    prof = prof or DP.load()
    local = (prof.get("encounter_running") or {}).get("retreat_routes") or []
    return {"offer_when": T()["party_exit"]["offer_when"], "always": T()["party_exit"]["always_offer"], "local": local}


# ------------------------------------------------------------------ CLI
def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "encounter-run", res)
    act, rest = (a.rest or ["status"])[0], (a.rest or [])[1:]
    prof = DP.load()
    try:
        if act == "mob":
            return out({"ok": True, "summary": "mob resolution", "facts": [], **mob(int(rest[0]), int(rest[1]), int(rest[2]), a.save, rest[3] if len(rest) > 3 else None)})
        if act == "exits":
            return out({"ok": True, "summary": "party exits", "facts": [], **exits(prof)})
        with s.mutate("encounter-run") as st:
            enc = st.get("encounter") or {}
            if not enc.get("combatants"):
                raise ValueError("no encounter")
            facts = []
            if act == "status":
                rows = [{"id": c["id"], "name": c["name"], "motivation": motivation_for(c, prof)[0], "hp": f"{c['hp']}/{c['max_hp']}", "band": _band(c)}
                        for c in enc["combatants"].values() if c["side"] != "party" and not c["dead"]]
                res = {"foes": rows, **tension(enc), "reinforcements": run_state(enc)["reinforcements"]}
                summ = f"tension {res['tension']} ({res['band']}); {len(rows)} foes"
            elif act == "motivate":
                c = enc["combatants"][rest[0]]
                if rest[1] not in T()["motivations"]:
                    raise ValueError(f"motivations: {', '.join(T()['motivations'])}")
                c["motivation"] = rest[1]
                res = {"who": c["id"], "motivation": rest[1], "morale_overrides": morale_overrides(c)}
                summ = f"{c['name']}: {T()['motivations'][rest[1]]['label']}"
            elif act == "motivate-all":
                for c in enc["combatants"].values():
                    if c["side"] != "party" and not c.get("motivation"):
                        c["motivation"] = motivation_for(c, prof)[0]
                res = {"set": {c["id"]: c.get("motivation") for c in enc["combatants"].values() if c["side"] != "party"}}
                summ = "motivations set from campaign factions and creature types"
            elif act == "morale":
                rows = morale_sweep(ctx.roller, st, prof, apply=a.apply)
                facts = [{"type": "MORALE_CHECK", "dm_only": True, **r} for r in rows]
                res = {"checks": rows}
                summ = f"{len(rows)} morale checks: " + ", ".join(f"{r['name']} {r['result']}{'/' + r['outcome'] if r.get('outcome') else ''}" for r in rows) if rows else "no foe at a break point"
            elif act == "reinforce" and rest and rest[0] == "plan":
                pools = (prof.get("encounter_running") or {}).get("reinforcement_pools") or {}
                members = pools.get(rest[1]) if len(rest) > 1 else None
                if members is None:
                    raise ValueError(f"reinforcement pools for this campaign: {', '.join(pools) or 'none authored'}")
                res = plan_reinforcements(enc, rest[1], members, a.round, a.chance, a.alarm)
                summ = f"reinforcements planned: {rest[1]}"
            elif act == "reinforce":
                arr = roll_reinforcements(ctx.roller, enc, alarm_raised=a.alarm)
                facts = [{"type": "REINFORCEMENTS", "dm_only": True, **p, "add_with": "add-combatant --monster <name> --side enemy"} for p in arr]
                res = {"arrived": arr}
                summ = f"{len(arr)} reinforcement group(s) arrive" if arr else "no reinforcements this round"
            elif act == "tension":
                res = tension(enc); summ = f"tension {res['tension']} ({res['band']})"
            elif act == "adjust":
                res = adjust(enc)
                run_state(enc)["adjust_log"].append({"round": res["round"], "verdict": res["verdict"], "tension": res["tension"]})
                facts = [{"type": "DIFFICULTY_ADJUST", "dm_only": True, "verdict": res["verdict"], "menu": res["menu"]}]
                summ = f"mid-fight: {res['verdict']} (tension {res['tension']})"
            else:
                raise ValueError("usage: encounter-run status|motivate <id> <m>|motivate-all|morale [--apply]|reinforce plan <pool> [--round --chance --alarm]|reinforce|tension|adjust|mob <n> <bonus> <ac> [--save]|exits")
        return out({"ok": True, "summary": summ, "facts": facts, **res})
    except (KeyError, ValueError, IndexError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})


def register(add):
    s = add("encounter-run", cmd, help="DMG-2024 area 6 (DM-only): monster motivation, morale checks, reinforcements, tension/pace, mid-fight adjustment, mobs, party exits")
    s.add_argument("rest", nargs="*"); s.add_argument("--apply", action="store_true"); s.add_argument("--round", type=int); s.add_argument("--chance", type=float)
    s.add_argument("--alarm", action="store_true"); s.add_argument("--save", action="store_true")
