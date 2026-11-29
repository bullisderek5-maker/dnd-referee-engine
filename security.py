#!/usr/bin/env python3.11
"""security.py (FB-135): SECURITY TIERS + CRIME-RESPONSE LADDER, Baldur's Gate 3 style, with a profile per campaign.

  data/tables/security_default.json  tiers 0-5, offences, response odds, DCs, fines (editable)
  <scope>/security.json               the campaign's zones: which TIER each space is, who answers, whether a jail exists
  <scope>/security_state.json         sidecar state: standing per PC per zone, catches per witness, wanted, last assessment

PRESENCE decides whether a tier applies: invited = welcome (tier off), asked-for-leave-and-sneaked = TRESPASS (tier on), walked in = tolerated (only where tier <= 1).
An act's MAGNITUDE (1-5) comes from the offence, the zone tier, the value stolen and the zone. The witness answers on a ladder:
   annoyed (attitude only) -> QUESTION (rectify / pay / lie / persuade / intimidate / surrender / fight) -> REPORT (calls authority, they search, then forget) -> ATTACK.
Battle is the LAST rung: murder/assault witnessed, a hostile or unfriendly witness at high magnitude, restricted/hostile tiers, a second catch, or the player's choice.
"""
import json, os

import common

HERE = os.path.dirname(os.path.abspath(__file__))
MODES = ("welcome", "tolerated", "pending", "trespass", "wanted", "jailed", "tolerated-watched")


def default():
    with open(os.path.join(HERE, "data", "tables", "security_default.json"), encoding="utf8") as fh:
        return json.load(fh)


def scope_dir():
    import scope
    return scope.scope_dir(scope.active())


def _profile_dir():
    return os.path.join(HERE, "data", "security_profiles")


def campaign(sd=None):
    """The campaign's security profile: <scope>/security.json, else data/security_profiles/<scope id>.json, else the generic profile (every space a courtesy tier town)."""
    sdir = sd or scope_dir()
    p = os.path.join(sdir, "security.json")
    if not os.path.exists(p):
        sid = os.path.basename(os.path.normpath(sdir))
        for cand in (os.path.join(_profile_dir(), sid + ".json"), os.path.join(_profile_dir(), "generic.json")):
            if os.path.exists(cand):
                p = cand
                break
    if not os.path.exists(p):
        return {"zones": {}, "value_tiers_gp": {"low": 5, "high": 100}, "currency": "gp", "night_strict": True}
    with open(p, encoding="utf8") as fh:
        return json.load(fh)


# ------------------------------------------------------------------ per-person reaction profile
def _table(name):
    with open(os.path.join(HERE, "data", "tables", name + ".json"), encoding="utf8") as fh:
        return json.load(fh)


def reaction_of(rec):
    """Courage / temper / duty / greed / nosy (1-10) for a stored creature record: template baseline + ability adjustments + seeded jitter. Deterministic, never stored, never re-rolled."""
    import hashlib, random
    T = _table("reaction_profile")
    stored = (rec or {}).get("reaction")
    if stored:
        return stored
    tpl = (rec or {}).get("template") or "default"
    base = dict(T["template_base"].get(tpl) or T["template_base"]["default"])
    ab = ((rec or {}).get("stats") or {}).get("abilities") or {}
    seed = int(hashlib.sha256(f"{(rec or {}).get('id', '?')}|reaction".encode()).hexdigest()[:12], 16)
    rng = random.Random(seed)
    out = {}
    for k, v in base.items():
        adj = sum((ab.get(a, {}).get("mod", 0) if isinstance(ab.get(a), dict) else 0) * w for a, w in T["ability_adjust"].get(k, {}).items())
        out[k] = int(max(1, min(10, round(v + adj + rng.randint(-T["jitter"], T["jitter"])))))
    return out


def state_path(sd=None):
    return os.path.join(sd or scope_dir(), "security_state.json")


def load_state(sd=None):
    try:
        with open(state_path(sd), encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        return {"standing": {}, "catches": {}, "wanted": {}, "last": {}}


def save_state(st, sd=None):
    common.atomic_write_json(state_path(sd), st)


def witness_profile(ref):
    """{id, role, attitude} for a stored NPC (role from its template: soldiers and guards are authority); unknown refs are commoners."""
    try:
        import creatures
        d = creatures.CreatureStore().get(ref).to_dict()
        role = "authority" if d.get("template") in ("guard", "knight", "veteran", "captain", "soldier", "scout") else "commoner"
        return {"id": d["id"], "role": role, "attitude": (d.get("agenda") or {}).get("attitude_to_party"), "rx": reaction_of(d)}
    except Exception:
        return {"id": ref, "role": "commoner", "attitude": None, "rx": reaction_of({"id": ref})}


def find_zone(prof, ref):
    """Zone by id, exact name, alias, or a substring of either (case-insensitive). Returns (id, zone)."""
    r = (ref or "").strip().lower()
    zs = prof["zones"]
    if r in zs:
        return r, zs[r]
    for zid, z in zs.items():
        if r == z["name"].lower() or r in [a.lower() for a in z.get("aliases", [])]:
            return zid, z
    hits = [(zid, z) for zid, z in zs.items() if r and (r in z["name"].lower() or any(r in a.lower() or a.lower() in r for a in z.get("aliases", [])))]
    if len(hits) == 1:
        return hits[0]
    raise KeyError(f"zone {ref!r}: " + ("ambiguous: " + ", ".join(h[0] for h in hits) if hits else "not found; known: " + ", ".join(zs)))


def tier_for(D, prof, zone, night=False, armed=False, alert=False, sub=None):
    """Effective tier 0-5. A restricted sub-space (master's cabin, strongbox) sets its own base."""
    base = zone["tier"]
    notes = []
    if sub:
        for s in zone.get("restricted", []):
            if sub.lower() in (s["id"].lower(), s["name"].lower()):
                base = max(base, s["tier"]); notes.append(f"restricted space: {s['name']} (tier {s['tier']})"); break
    t = base
    M = D["modifiers"]
    if night and prof.get("night_strict", True) and base >= 1:
        if "night_tier" in zone and not sub:
            t = max(t, zone["night_tier"])
        elif 1 <= base <= 4:
            t += M["night_tier"]
        notes.append("night")
    if armed and base >= 1:
        t += M["armed_visible_tier"]; notes.append("armed and visible")
    if alert and base >= 1:
        t += M["alert_tier"]; notes.append("area on alert")
    cap = M["tier_cap"] if base >= 5 else 4                 # tier 5 is a hostile place, never merely 'night + armed' in a lawful one
    return min(cap, t), notes


def magnitude(D, prof, zone, act, tier, value_gp=0.0):
    o = D["offences"][act]
    m = o["m"] + D["tier_mod_m"][str(tier)]
    if o.get("value"):
        vt = prof.get("value_tiers_gp") or {"low": D["value_bump"]["low_gp"], "high": D["value_bump"]["high_gp"]}
        if value_gp >= vt["high"]:
            m += D["value_bump"]["high_adds"]
        elif value_gp > vt["low"]:
            m += D["value_bump"]["mid_adds"]
    if act in ("assault", "murder", "desecrate", "vandalism") and zone.get("m_bonus"):
        m += zone["m_bonus"]
    if act == "vandalism" and zone.get("m_bonus_vandalism"):
        m += zone["m_bonus_vandalism"]
    if act in ("steal", "pickpocket") and (zone.get("tolerance") or {}).get("theft_m"):
        m += zone["tolerance"]["theft_m"]
    if act in ("assault", "murder"):
        m = max(m, o["m"])                               # violence never gets cheaper because a zone is lax
    return max(1, min(5, m))


def enter(D, prof, zone, how, night=False, armed=False):
    """Presence status after arriving. Returns (status, note)."""
    t, _ = tier_for(D, prof, zone, night, armed)
    if how == "invited":
        return "welcome", "invited: the tier does not apply (restricted rooms inside still do)"
    if how == "hailed":
        return "pending", "asked for leave and not answered yet: counts as NO permission"
    if how == "sneaking":
        return ("trespass" if t >= 2 else "tolerated"), f"sneaking in at tier {t}: " + ("TRESPASS" if t >= 2 else "tolerated while unseen")
    if how == "walked_in":
        return ("tolerated" if t <= 1 else "trespass"), f"walked in at tier {t}: " + ("tolerated" if t <= 1 else "TRESPASS")
    if how == "forced":
        return "trespass", "forced entry: TRESPASS"
    raise ValueError("how must be invited | hailed | sneaking | walked_in | forced")


def p_attack(D, m, tier, attitude, role, priors, armed, act=None, rx=None):
    if tier >= 5 and m >= 1:
        return 1.0
    if m >= 5:
        base = D["attack_base"]["5"]
    else:
        base = D["attack_base"].get(str(m), 0.0)
    tf = 1.0 if act in ("assault", "murder") else D["tier_factor"][str(tier)]          # violence is answered with violence wherever it happens
    p = base * D["attitude_factor"].get(attitude or "neutral", 1.0) * tf * D["witness_roles"].get(role, 1.0)
    p += D["prior_catch_add"] * priors
    if armed and tier >= 4:
        p += D["armed_add_tier4"]
    if rx:                                                     # per-person: the brave and hot-tempered fight; the timid do not
        R = _table("reaction_profile")["rules"]
        if rx.get("courage", 5) >= R["attack_courage_high"]["min"]:
            p *= R["attack_courage_high"]["mult"]
        elif rx.get("courage", 5) <= R["attack_courage_low"]["max"]:
            p *= R["attack_courage_low"]["mult"]
        if m >= 3:
            p += max(0, rx.get("temper", 5) - 5) * R["temper_per_point_over_5"]
    return max(0.0, min(0.95, p))


def fine(D, m, value_gp=0.0):
    F = D["fine_gp"]
    return int(max(F["min"], F["per_magnitude"] * m + F["value_multiplier"] * value_gp))


def options(D, prof, zone, act, m, role, jail, fine_gp, priors):
    o = D["offences"][act]
    out = []
    if priors >= 1:
        return [{"id": "arrest_or_attack", "note": D["repeat_catch"]}]
    if o.get("rectify"):
        out.append({"id": "rectify", "note": o["rectify"]})
    if m <= 3:
        out.append({"id": "bribe", "note": f"coin to look away: {2 * fine_gp} {prof.get('currency', 'gp')}; commoners and owners may take it at magnitude 3 or less, authority never"})
    if o.get("rectify") or m <= 3:
        out.append({"id": "pay", "note": f"a fine of {fine_gp} {prof.get('currency', 'gp')}" + ("" if role in ("authority", "owner") else " (a bribe to look away; the witness may not take it)")})
    for sk in ("lie", "persuade", "intimidate"):
        out.append({"id": sk, "note": {"lie": "Deception vs the witness's Insight", "persuade": "Persuasion vs the witness's will", "intimidate": "Intimidation vs the witness's will"}[sk]})
    if jail:
        out.append({"id": "surrender", "note": f"submit to arrest ({jail}): inventory taken, escape possible"})
    out.append({"id": "fight", "note": "combat begins"})
    return out


def assess(ctx, D, prof, pc, zref, act, witness_id, role=None, attitude=None, value_gp=0.0, night=False, armed=False, alert=False, sub=None, sd=None, rx=None, item=None):
    zid, zone = find_zone(prof, zref)
    st = load_state(sd)
    status = (st["standing"].get(pc) or {}).get(zid, "tolerated")
    t, notes = tier_for(D, prof, zone, night, armed, alert, sub)
    # presence: welcome cancels the tier for trespass, but never for acts inside restricted sub-spaces or for assault/theft
    if act == "trespass" and status == "welcome" and not sub:
        return {"ok": True, "zone": zid, "outcome": "no offence", "tier": t, "status": status, "notes": notes + ["invited: nothing to answer for"], "m": 0}
    if act == "trespass" and status == "tolerated" and t <= 1:
        return {"ok": True, "zone": zid, "outcome": "no offence", "tier": t, "status": status, "notes": notes + ["tolerated at this tier"], "m": 0}
    m = magnitude(D, prof, zone, act, t, value_gp)
    priors = (st["catches"].get(witness_id) or {}).get(pc, 0) if witness_id else 0
    role = role or "commoner"
    p = p_attack(D, m, t, attitude, role, priors, armed, act, rx)
    roll = ctx.rules.r.roll("1d100", who="security", context=f"{pc} {act} at {zid} (tier {t}, m{m}) seen by {witness_id}: attack chance {p:.0%}")["total"]
    attack = roll <= int(round(p * 100))
    jail = zone.get("jail")
    fgp = fine(D, m, value_gp)
    if attack:
        outcome, opts = "attack", []
    elif priors >= 1:
        outcome, opts = "arrest" if jail else "attack", []
        if outcome == "attack":
            attack = True
    elif role == "commoner" and rx and rx.get("courage", 5) <= _table("reaction_profile")["rules"]["low_courage_commoner_flees"] and m >= 2:
        outcome, opts = "report", []                           # a timid witness bolts and shouts for help instead of confronting
    elif role == "commoner" and m >= D["report"]["commoner_report_m"] and t >= 1:
        outcome, opts = "report", options(D, prof, zone, act, m, role, jail, fgp, priors)
    elif act == "move_object" or (m <= 1 and t <= 1 and act in ("trespass", "vandalism")):
        outcome, opts = "annoyed", []                       # theft of any size is a QUESTION (hand it over, lie, pay), never just a frown
    else:
        outcome, opts = "question", options(D, prof, zone, act, m, role, jail, fgp, priors)
    res = {"ok": True, "pc": pc, "zone": zid, "zone_name": zone["name"], "act": act, "tier": t, "magnitude": m, "status": status, "witness": witness_id, "role": role, "attitude": attitude,
           "p_attack": round(p, 3), "attack_roll": roll, "rx": rx, "item": item, "outcome": outcome, "options": opts, "fine": fgp, "jail": jail, "priors": priors, "notes": notes,
           "combat_trigger": outcome == "attack"}
    st.setdefault("last", {})[pc] = {**res, "sub": sub}
    st["standing"].setdefault(pc, {})[zid] = "wanted" if outcome in ("report",) else st["standing"].get(pc, {}).get(zid, status)
    save_state(st, sd)
    return res


def respond(ctx, D, prof, pc, option, witness_rec_id, sd=None, game=None):
    """Resolve the chosen option against the stored assessment and the witness's own profile. Returns dict(success, result, ...)."""
    import opposition as OP
    st = load_state(sd)
    last = (st.get("last") or {}).get(pc)
    if not last or last["outcome"] not in ("question", "report", "arrest", "attack"):
        raise ValueError("no open assessment for this PC (run `security assess` first)")
    m, zid = last["magnitude"], last["zone"]
    w = witness_rec_id or last.get("witness")
    st.setdefault("catches", {}).setdefault(w, {})
    prior = st["catches"][w].get(pc, 0)
    out = {"ok": True, "pc": pc, "option": option, "magnitude": m, "witness": w}
    if option == "fight":
        out.update(success=None, result="combat", combat_trigger=True, summary="the PC chooses to fight: run `hostile declare` and `initiative`")
        return out
    if option == "surrender":
        st["standing"].setdefault(pc, {})[zid] = "jailed"
        save_state(st, sd)
        jr = jail_pc(game, D, prof, pc, zid, m, last["act"], last.get("jail"), stolen=[last["item"]] if last.get("item") else None, sd=sd) if isinstance(game, dict) else None
        out.update(success=True, result="arrested", jail_record=jr, summary=f"{pc} submits to arrest at {last.get('jail') or 'the authority'}: " + (f"{len(jr['chest'])} item(s) to the equipment chest, {len(jr['evidence'])} to evidence, worn gear kept; sentence about {jr['sentence_days']} day(s)" if jr else "inventory taken, evidence kept") + "; escape possible")
        return out
    if option in ("rectify", "pay"):
        if option == "pay" and last["role"] in ("commoner",) and m >= 3:
            out.update(success=False, result="refused", summary="the witness will not take coin for a crime this size")
            return out
        st["standing"].setdefault(pc, {})[zid] = "tolerated-watched"
        st["catches"][w][pc] = prior + 1
        out.update(success=True, result="rectified", summary=("fine paid: " + str(last["fine"]) + " " + str(prof.get("currency", "gp"))) if option == "pay" else "undone (" + D["offences"][last["act"]]["rectify"] + "): the witness watches more closely")
        save_state(st, sd); return out
    if prior >= 1:
        out.update(success=False, result="arrest_or_attack", summary=D["repeat_catch"])
        return out
    if option == "bribe":
        cost = 2 * last["fine"]
        R = _table("reaction_profile")["rules"]
        greed = (last.get("rx") or {}).get("greed", 5)
        taken = ((last["role"] in ("commoner", "owner") and m <= 3 and last.get("attitude") != "hostile" and greed >= R["bribe_greed_min_commoner"])
                 or (last["role"] == "authority" and greed >= R["bribe_greed_min_authority"] and m <= R["bribe_authority_max_m"] and last.get("attitude") in ("neutral", "friendly", "helpful", None)))
        st["catches"][w][pc] = prior + 1
        if taken:
            st["standing"].setdefault(pc, {})[zid] = "tolerated-watched"
            out.update(success=True, result="bribed", cost=cost, summary=f"{cost} {prof.get('currency', 'gp')} changes hands: the witness looks the other way, and will remember")
            save_state(st, sd); return out
        return _fail(st, sd, out, last, zid, pc, game=game, D=D, prof=prof, why=f"the bribe is refused ({'authority does not take coin' if last['role'] == 'authority' else 'too serious'})")
    skill = {"lie": "deception", "persuade": "persuasion", "intimidate": "intimidation"}[option]
    wp = OP.profile(w)
    ins = OP.bonus(wp, "insight")
    T = D["talk"]
    c = ctx.rules.c(pc)
    ab = __import__("creatures").SKILL_ABILITY[skill]
    if option == "lie":                                           # contested: the witness rolls Insight, harder for bigger crimes
        tot, nat = OP._roll(ctx, wp, "insight", f"{pc}'s lie about {last['act']}")
        dc = tot + T["per_magnitude"] * (m - 1)
        label = f"contested: {wp['name']} Insight {tot} + {T['per_magnitude'] * (m - 1)} for magnitude {m}"
    else:
        dc = T["base"] + ins + T["per_magnitude"] * m + (T["authority_intimidate_add"] if (option == "intimidate" and last["role"] == "authority") else 0)
        label = f"{wp['name']}: {T['base']} + Insight {ins:+d} + magnitude {m} x {T['per_magnitude']}" + (f" + {T['authority_intimidate_add']} (authority)" if (option == "intimidate" and last["role"] == "authority") else "")
    res = ctx.rules.check(c, ab, dc=dc, skill=skill, use_sheet_skill=True, reason=f"{option} to get out of {last['act']}")
    ok = res["success"] if option != "lie" else res["total"] > dc
    st["catches"][w][pc] = prior + 1
    if ok:
        st["standing"].setdefault(pc, {})[zid] = "tolerated-watched"
        out.update(success=True, result="talked down", summary=f"{res['summary']} | {label} | the witness takes no further action but watches closely")
    else:
        _fail(st, sd, out, last, zid, pc, f"{res['summary']} | {label}", game=game, D=D, prof=prof)
        out["pc"] = pc
        out["check"] = res["facts"]
        return out
    out["pc"] = pc
    out["check"] = res["facts"]
    save_state(st, sd)
    return out


def _fail(st, sd, out, last, zid, pc, why, game=None, D=None, prof=None):
    """A failed talk or refused bribe: arrest where a jail exists and the witness is authority or owner; attack at tier 3+ for authority, owner or hostile; else it is reported."""
    jail = last.get("jail")
    nxt = "arrested" if jail and last["role"] in ("authority", "owner") else "attack" if last["tier"] >= 3 and last["role"] in ("authority", "owner", "hostile") else "reports it"
    if nxt == "arrested":
        st["standing"].setdefault(pc, {})[zid] = "jailed"
    out.update(success=False, pc=pc, result=nxt, combat_trigger=(nxt == "attack"), summary=f"{why} | FAILED: {nxt}")
    save_state(st, sd)
    if nxt == "arrested" and isinstance(game, dict) and D is not None:
        jr = jail_pc(game, D, prof, pc, zid, last["magnitude"], last["act"], jail, stolen=[last["item"]] if last.get("item") else None, sd=sd)
        out["jail_record"] = jr
        out["summary"] += f" | JAILED: {len(jr['chest'])} item(s) to the equipment chest, {len(jr['evidence'])} to evidence, worn gear kept; sentence about {jr['sentence_days']} day(s)"
    return out


# ------------------------------------------------------------------ jail and confiscation (BG3 model)
def _keeps_worn(D, name):
    n = name.lower()
    return any(w in n for w in D["jail"]["keep_worn_words"]) and "shield" not in n


def jail_pc(game, D, prof, pc, zid, magnitude, act, jail_name, stolen=None, sd=None):
    """Arrest: worn gear is kept; every other carried item goes to the equipment chest; stolen goods to the evidence chest. Coin is left (a fine is paid in coin). Returns the record."""
    import purse
    st = load_state(sd)
    inv = list(purse.items(game, pc)) if isinstance(game, dict) else []
    stolen_l = [x.lower() for x in (stolen or [])]
    kept, chest, evidence = [], [], []
    for name in inv:
        if name.lower() in stolen_l:
            evidence.append(name)
        elif _keeps_worn(D, name):
            kept.append(name)
        else:
            chest.append(name)
    for name in evidence + chest:
        try:
            purse.item_drop(game, pc, name)
        except ValueError:
            pass
    days = D["jail"]["sentence_days"][str(max(1, min(5, magnitude)))]
    rec = {"pc": pc, "zone": zid, "jail": jail_name or "the lockup", "act": act, "magnitude": magnitude, "t": (game or {}).get("t", 0) if isinstance(game, dict) else 0,
           "kept_worn": kept, "chest": chest, "evidence": evidence, "sentence_days": days, "status": "jailed"}
    st.setdefault("jailed", {})[pc] = rec
    st.setdefault("standing", {}).setdefault(pc, {})[zid] = "jailed"
    save_state(st, sd)
    return rec


def release(game, D, pc, how, sd=None):
    """Release routes: served (items back, evidence stays), fine (pay twice the fine), escape (you become wanted; the chest stays behind), rescued (the party takes the chest back)."""
    import purse
    st = load_state(sd)
    rec = (st.get("jailed") or {}).get(pc)
    if not rec or rec.get("status") != "jailed":
        raise ValueError(f"{pc} is not in jail")
    if how in ("served", "fine", "rescued"):
        for name in rec["chest"]:
            purse.item_add(game, pc, name)
        rec["chest_returned"] = list(rec["chest"]); rec["chest"] = []
        rec["status"] = "released"
        st["standing"].setdefault(pc, {})[rec["zone"]] = "tolerated-watched"
        note = {"served": f"sentence served ({rec['sentence_days']} days); gear returned; evidence {rec['evidence'] or 'none'} stays confiscated",
                "fine": "fine paid in coin; gear returned; evidence stays confiscated", "rescued": "the chest is recovered; gear returned"}[how]
    elif how == "escape":
        rec["status"] = "fugitive"
        st["standing"].setdefault(pc, {})[rec["zone"]] = "wanted"
        note = "out of the cell: now a FUGITIVE; the equipment chest stays behind until `security recover`; seen by a guard = re-arrest or a fight"
    else:
        raise ValueError("how must be served | fine | escape | rescued")
    save_state(st, sd)
    return {"ok": True, "pc": pc, "how": how, "status": rec["status"], "note": note, "advance_time_days": rec["sentence_days"] if how == "served" else None}


def recover(game, pc, sd=None):
    import purse
    st = load_state(sd)
    rec = (st.get("jailed") or {}).get(pc)
    if not rec or not rec.get("chest"):
        raise ValueError(f"nothing of {pc}'s is in a chest")
    for name in rec["chest"]:
        purse.item_add(game, pc, name)
    got = list(rec["chest"]); rec["chest"] = []; rec["recovered"] = got
    save_state(st, sd)
    return {"ok": True, "pc": pc, "recovered": got}


# ------------------------------------------------------------------ rosters (who is aboard / inside)
def roster(D, kind, zone_id, night=False, rng=None, sd=None):
    """Seeded crew list for a vessel or building: total heads, awake watch, armed, and the sleepers. Stored once per zone so it stays consistent."""
    import hashlib, random
    R = D["rosters"].get(kind)
    if not R:
        raise KeyError(f"unknown roster kind {kind!r}; known: " + ", ".join(k for k in D["rosters"] if not k.startswith("_")))
    st = load_state(sd)
    key = f"{zone_id}:{kind}"
    stored = st.setdefault("rosters", {}).get(key)
    if not stored:
        r = rng or random.Random(int(hashlib.sha256(key.encode()).hexdigest()[:12], 16))
        total = r.randint(R["total"][0], R["total"][1])
        types = []
        for t, share in R["mix"].items():
            types += [t] * int(round(total * share))
        while len(types) < total:
            types.append(max(R["mix"], key=R["mix"].get))
        types = types[:total]
        r.shuffle(types)
        armed = int(round(total * R["armed"]))
        stored = {"kind": kind, "zone": zone_id, "total": total, "types": types, "armed": armed}
        st["rosters"][key] = stored
        save_state(st, sd)
    total = stored["total"]
    awake = max(1, int(round(total * (R["awake_night"] if night else R["awake_day"]))))
    asleep = total - awake
    return {"ok": True, "zone": zone_id, "kind": kind, "total": total, "awake_on_watch": awake, "asleep_or_below": asleep, "armed": stored["armed"],
            "types": {t: stored["types"].count(t) for t in set(stored["types"])}, "wake_per_alarm_step": max(1, asleep // 3),
            "note": "the rest wake about a third per alarm step; do not invent crew beyond this roster"}


# ------------------------------------------------------------------ encounter difficulty mix and the rating
def draw_difficulty(D, roller, region="normal", provoked=False, weights=None):
    """One logged draw of an encounter band, shifted by region danger and provocation. Returns {band, telegraphed, escape_option}."""
    M = D["difficulty_mix"]
    order = ["trivial", "low", "moderate", "high", "deadly"]
    w = dict(weights or M["weights"])          # FB-137: a campaign may pass its own mix (opt-in)
    shift = M["region_shift"].get(region, 0) + (M["provoked_shift"] if provoked else 0)
    if shift:
        neww = {k: 0.0 for k in order}
        for i, k in enumerate(order):
            neww[order[max(0, min(len(order) - 1, i + shift))]] += w[k]
        w = neww
    pick, x, tot = roller.draw({k: v for k, v in w.items() if v > 0}, who="encounter", context=f"difficulty band region={region} provoked={provoked}")
    return {"band": pick, "telegraphed": pick in M["telegraph_at"], "escape_option": pick in M["escape_option_at"], "weights": w}


def rating(enemy_xp, level, size):
    """The engine's own budget table (2024 DMG: Low/Moderate/High per character x party size). Over the High budget = deadly."""
    import budget
    r = budget.rate(enemy_xp, level, size)
    return {"over budget": "deadly"}.get(r, r)
