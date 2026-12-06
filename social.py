#!/usr/bin/env python3.11
"""social.py: people (v2.1 items C, D, E).
  read  <actor> <npc> --skill perception|insight|investigation|medicine   a check against a ladder tier, then TIERED observation facts (richer on success, thinner -- never false -- on failure)
  say   <actor> <npc> "<exact words>"   grades the transcribed words against the NPC's agenda, mood, attitude, fear and price -> modifiers / Advantage / tier, THEN rolls
  npc-from-combatant <id>   a surrendered/captured monster instance becomes a named T1 NPC (stats, mood, agenda kept; appearance + name from the tables)
  scene captive             the captive scene + parley table (what a scout / bandit / cultist knows, in tiers)
The engine never rolls a social check before the words are given.  Rolled mood stays DM-only (*_dm_only); the narrator gets plain `descriptors`."""
import copy, json, os, re
import common, clock, creatures as C, appearance as AP, npc, mood as M, resolve as RS, aftermath as AF, settings, dice
import abuse as AB, quirk as Q

SKILLS_READ = ("perception", "insight", "investigation", "medicine")
SOCIAL_SKILLS = ("persuasion", "intimidation", "deception", "performance")


def _faces(d20):
    return [int(x) for x in d20.split(",")] if isinstance(d20, str) else d20


def _try_faces(fn, d20):
    """Physical d20 faces: an extra face is ignored when no Advantage/Disadvantage applies; too few raises DiceError for the caller to turn into NEEDS_D20."""
    faces = _faces(d20)
    try:
        return fn(faces)
    except dice.DiceError:
        if faces and len(faces) == 2:
            return fn(faces[:1])
        raise


def lexicon():
    return common.load_static("speech_lexicon.json")


def stables():
    return common.load_static("tables/social_tables.json")


# ------------------------------------------------------------------ records
def band_of(sess, st, rec):
    """The NPC's current mood band: a rolled combat mood wins, else the record, else the ambient lean (game.ambient_band)."""
    import game as G
    enc = st.get("encounter") or {}
    for c in enc.get("combatants", {}).values():
        if (c.get("npc_id") == rec["id"] or c["id"] == rec["id"]) and c.get("mood"):
            return c["mood"]["current"]
    return G.ambient_band(rec)


def descriptors(band, attitude):
    t = stables()["mood_descriptors"].get(band) or stables()["mood_descriptors"]["STEADY"]
    return list(t.get(attitude) or t["default"])


def mirror_to_combatant(st, rec, band=None):
    for c in (st.get("encounter") or {}).get("combatants", {}).values():
        if c.get("npc_id") == rec["id"] or c["id"] == rec["id"]:
            if band and c.get("mood"):
                c["mood"]["history"].append({"event": "social", "from": c["mood"]["current"], "to": band}); c["mood"]["current"] = band
            c.setdefault("agenda", {})["attitude_to_party"] = rec["agenda"].get("attitude_to_party")


def make_from_combatant(sess, st, g, enc, c, name=None, culture=None, template=None, bound=False):
    """Create (once) the T1 record for a combatant.  Core (no mutate): used inside other commands' mutate blocks."""
    if c.get("npc_id") and sess.creatures.exists(c["npc_id"]):
        return sess.creatures.get(c["npc_id"]).d, False
    tkey = template or AF.template_for(c.get("monster_key")) or "commoner"
    # FB-143: never invent a personal name for a combatant; the provisional name is the combatant's own label until the story names them
    nm = name or c["name"]
    cult = culture
    gender = AP.generate(c["id"], tkey, culture=culture)["gender"]
    ap = AP.generate(c["id"], tkey, culture=cult or culture, gender=gender)
    rid = sess.creatures.unique_id(nm)
    cr = npc.create(sess.creatures, nm, template=tkey, tier="T1", cid=rid, appearance=ap, first_seen=clock.date_of(g["t"])["label"], session=g.get("session"))
    rec = cr.d
    S = stables()
    dflt = {**S["captive_defaults"]["default"], **S["captive_defaults"].get(tkey, {})}
    ag = rec["agenda"]
    for k in ("wants", "fears", "price"):
        if not ag.get(k):
            ag[k] = dflt[k]
    if isinstance(c.get("agenda"), dict):
        for k, v in c["agenda"].items():
            if v:
                ag[k] = v
    # keep the combatant's stat template, HP and mood
    stt = rec["stats"]
    stt["hp"].update(current=c["hp"], max=c["max_hp"]); stt["ac"] = c["ac"]
    stt["abilities"] = copy.deepcopy(c["abilities"]); stt["speed"] = dict(c["speed"]); stt["size"] = c["size"]
    if c.get("attacks"):
        rec["attacks"] = copy.deepcopy(c["attacks"])
    if c.get("mood"):
        rec["mood"].update(baseline=c["mood"]["baseline"], current=c["mood"]["current"], history=list(c["mood"].get("history", [])), lean=c["mood"].get("lean", rec["mood"].get("lean", 0)))
    elif c.get("mood_lean") is not None:
        rec["mood"]["lean"] = c["mood_lean"]
    rec["conditions"] = ([{"name": "captive", "source": "surrendered", "ends": "manual"}] if c.get("surrendered") else []) + ([{"name": "restrained", "source": "bound", "ends": "manual"}] if bound else [])
    if bound:
        c["conditions"]["restrained"] = {"source": "bound", "rounds": None, "ends": "manual"}
    if c.get("surrendered"):                      # FB-143: only a combatant that really surrendered is a captive; a stale 'captive' on a free person was an old stale-captive bug
        c["conditions"]["captive"] = {"source": "surrendered", "rounds": None, "ends": "manual"}
    if not name:
        rec["name_provisional"] = True
    rec["status"] = "captured" if c.get("surrendered") else rec["status"]
    know = [dict(k) for k in S["knowledge"].get(tkey, S["knowledge"]["default"])]
    ps, pk = AF.pack_of(st)
    if pk:
        know += [dict(k) for k in (pk.get("captives") or {}).get(tkey, [])]
    rec["dm_only"] = {**rec.get("dm_only", {}), "knowledge": sorted(know, key=lambda k: k["tier"]), "revealed": [], "origin": {"combatant": c["id"], "monster": c.get("monster_key"), "encounter": enc.get("name")}}
    rec["notes"] = list(rec.get("notes", [])) + [f"origin: {c.get('monster_key') or c['name']} instance {c['id']} taken in '{enc.get('name')}'"]
    sess.creatures.save(rec)
    c["npc_id"] = rid
    sess.log("NPC", actor=rid, data={"event": "from-combatant", "combatant": c["id"], "template": tkey})
    return rec, True


def resolve_npc(sess, st, g, ref, auto=True):
    """-> (record dict, created_bool, error_fact)."""
    if sess.creatures.exists(ref):
        return sess.creatures.get(ref).d, False, None
    enc = st.get("encounter") or {}
    c = enc.get("combatants", {}).get(ref)
    if c and c["side"] != "party":
        if auto and (c.get("surrendered") or not enc.get("active")):
            rec, created = make_from_combatant(sess, st, g, enc, c)
            return rec, created, None
        return None, False, {"type": "NEEDS_NPC_RECORD", "target": ref, "note": "this combatant has no NPC record; `npc-from-combatant` makes one once it is a captive"}
    return None, False, {"type": "NOT_FOUND", "target": ref}


def npc_from_combatant(sess, cid, name=None, culture=None, template=None, bound=False):
    with sess.mutate("npc-from-combatant") as st:
        g = sess.game(st)
        enc = st.get("encounter") or {}
        c = enc.get("combatants", {}).get(cid)
        if not c or c["side"] == "party":
            return {"ok": False, "summary": f"no hostile combatant {cid!r}", "facts": [{"type": "NOT_FOUND", "target": cid}]}
        rec, created = make_from_combatant(sess, st, g, enc, c, name=name, culture=culture, template=template, bound=bound)
    return {"ok": True, "summary": f"{rec['name']} ({rec['id']}): {'created' if created else 'already exists'} as a T1 NPC from {cid}",
            "facts": [{"type": "NPC_CREATED", "id": rec["id"], "name": rec["name"], "tier": "T1", "from": cid, "created": created, "look": AP.surface_text(rec["appearance"]),
                       "state": AF._state_word(c), "captive": bool(c.get("surrendered")), "name_provisional": not name}]}


# ------------------------------------------------------------------ read
def _tier_idx(name):
    return list(RS.ladder()["tiers"]).index(name)


def _tier_name(i):
    names = list(RS.ladder()["tiers"])
    return names[max(0, min(len(names) - 1, i))]


def read_tier(rec, skill, band):
    T = stables()["read"]
    base = T["tiers"][skill]
    i = _tier_idx(base)
    if skill == "insight":
        know = (rec.get("dm_only") or {}).get("knowledge") or rec["agenda"].get("secret") or (rec.get("dm_only") or {}).get("secret")
        if know and band in ("STEADY", "AGGRESSIVE", "FANATIC", "WARY"):
            i += T["insight_secret_step_up"]
        if band in ("PANIC", "COWARD"):
            i -= T["insight_fear_step_down"]
    return _tier_name(i)


def _hp_words(rec):
    h = (rec.get("stats") or {}).get("hp") or {}
    if not h:
        return "unhurt"
    cur, mx = h["current"], h["max"]
    return "badly hurt" if cur <= mx // 2 else "bruised and cut" if cur < mx else "unhurt"


def read_facts(rec, skill, level, band, attitude):
    ap = rec.get("appearance") or {}
    visible_words = ("sword", "axe", "bow", "dagger", "knife", "mace", "spear", "crossbow", "club", "staff", "scimitar", "shortsword", "handaxe")
    eq = rec.get("equipment") or []
    visible = [e for e in eq if any(w in e.lower() for w in visible_words)]
    hidden = [e for e in eq if e not in visible]
    desc = descriptors(band, attitude)
    surface, detail = {}, {}
    if skill == "perception":
        surface = {"build": ap.get("build"), "age": ap.get("age_band"), "clothing": ap.get("clothing")}
        if level != "thin":
            surface.update(hair=ap.get("hair"), skin=ap.get("skin"), marks=ap.get("marks"), wounds=_hp_words(rec), visible_gear=visible or ["nothing in sight"])
            detail["tell"] = ap.get("mannerism")
        if level == "rich":
            detail.update(voice=ap.get("voice"), exact_age=ap.get("age"))
    elif skill == "investigation":
        surface = {"clothing": ap.get("clothing")}
        if level != "thin":
            detail["carried"] = (visible[:1] or ["little"]) + (["a purse"] if any("purse" in e for e in hidden) else [])
        if level == "rich":
            detail["hidden_or_stowed"] = [e for e in hidden]
            detail["quirk"] = next((n.split(": ", 1)[1] for n in rec.get("notes", []) if n.startswith("quirk: ")), None)
    elif skill == "insight":
        surface = {"demeanor": desc[:1]}
        if level != "thin":
            detail["tell"] = ap.get("mannerism")
            detail["holding_something_back"] = bool((rec.get("dm_only") or {}).get("knowledge") or rec["agenda"].get("secret"))
        if level == "rich":
            detail["seems_to_want"] = rec["agenda"].get("wants") or None
            detail["seems_afraid_of"] = rec["agenda"].get("fears") or None
            kn = (rec.get("dm_only") or {}).get("knowledge") or []
            detail["hiding_something_about"] = kn[0]["topic"] if kn else None
    elif skill == "medicine":
        surface = {"wounds": _hp_words(rec)}
        if level != "thin":
            detail["conditions"] = [c["name"] for c in rec.get("conditions", [])]
            detail["fatigue_or_illness"] = "none you can see"
        if level == "rich":
            detail["blood_loss"] = "slight" if _hp_words(rec) == "bruised and cut" else "heavy" if _hp_words(rec) == "badly hurt" else "none"
    detail = {k: v for k, v in detail.items() if v not in (None, [], "")}
    return surface, detail, (desc if level != "thin" or skill == "insight" else desc[:1])


def read(sess, actor, ref, skill="perception", tier=None, d20=None):
    skill = (skill or "perception").lower()
    if skill not in SKILLS_READ:
        return {"ok": False, "summary": f"read skills: {', '.join(SKILLS_READ)}", "facts": [{"type": "BAD_SKILL", "skill": skill}]}
    with sess.mutate("read") as st:
        g = sess.game(st)
        enc = sess.ensure_encounter(st, g)
        rec, created, err = resolve_npc(sess, st, g, ref)
        if err:
            return {"ok": False, "summary": err["type"], "facts": [err]}
        a = sess.subject(st, g, enc, actor)
        band = band_of(sess, st, rec)
        attitude = rec["agenda"].get("attitude_to_party", "neutral")
        tier = tier or read_tier(rec, skill, band)
        try:
            r = _try_faces(lambda fc: RS.skill_check(sess.rules(st), a, skill, tier=tier, kind="dc", d20=fc, reason=f"read {rec['id']}"), d20)
        except dice.DiceError as e:
            return {"ok": False, "summary": f"NEEDS_D20: {e}", "facts": [{"type": "NEEDS_D20", "detail": str(e)}]}
        sess.log("CHECK", actor=actor, data={"skill": skill, "nat": r["natural"], "total": r["total"], "ok": r["success"], "tier": r["tier"]})
        margin = r["total"] - r["dc"]
        level = "rich" if (margin >= stables()["read"]["rich_margin"] or r["natural"] == 20) else "fair" if r["success"] else "thin"
        surface, detail, desc = read_facts(rec, skill, level, band, attitude)
        facts = list(r["facts"])
        if created:
            facts.append({"type": "NPC_CREATED", "id": rec["id"], "name": rec["name"], "tier": "T1", "from": ref})
        facts.append({"type": "READ", "who": actor, "target": rec["id"], "name": rec["name"], "skill": skill, "result": level, "surface": surface, "detail": detail, "descriptors": desc,
                      "never_false": "a thin result shows less, never something untrue", "mood_dm_only": band, "attitude_dm_only": attitude})
        sess.log("READ", actor=actor, data={"target": rec["id"], "skill": skill, "level": level})
        sess.log("FACT", actor=actor, data={"facts": sess.redact([f for f in facts if not f.get("dm_only")])})
    return {"ok": True, "success": r["success"], "summary": f"{a['name']} reads {rec['name']} ({skill}): {level}", "facts": facts}


# ------------------------------------------------------------------ say
_TOK = re.compile(r"[a-z']+")


def _stems(text, stop):
    return {w[:5] for w in _TOK.findall(text.lower()) if len(w) >= 4 and w not in stop}


def _money(text):
    tot = 0
    for n, u in re.findall(r"(\d+)\s*(gp|gold|sp|silver|cp|copper)", text.lower()):
        tot += int(n) * {"gp": 100, "gold": 100, "sp": 10, "silver": 10, "cp": 1, "copper": 1}[u]
    return tot


def _phrase_in(ph, t):
    return re.search(r"(?<![a-z])" + re.escape(ph) + r"(?![a-z])", t) is not None


def _syn_hit(player_text, npc_text, groups):
    pt, nt = player_text.lower(), npc_text.lower()
    for grp in groups:
        if any(_phrase_in(w, pt) for w in grp) and any(_phrase_in(w, nt) for w in grp):
            return True
    return False


def grade_words(words, rec, band, attitude):
    """-> {categories, asks, score, reasons, skill, notes}.  Pure function: no dice."""
    L = lexicon()
    t = " " + re.sub(r"\s+", " ", words.lower().replace("’", "'")) + " "
    cats = []
    for name, spec in L["categories"].items():
        hit = any(_phrase_in(p, t) for p in spec.get("phrases", [])) or any(re.search(rx, t) for rx in spec.get("regex", []))
        if hit:
            cats.append(name)
    asks = any(_phrase_in(p, t) for p in L["asks"])
    F_ = L["fit"]
    score, reasons = 0, []
    for cname in cats:
        m = L["category_vs_band"].get(band, {}).get(cname, 0)
        if m:
            score += m; reasons.append((f"{cname} vs mood", m))
        m = L["category_vs_attitude"].get(attitude, {}).get(cname, 0)
        if m:
            score += m; reasons.append((f"{cname} vs attitude {attitude}", m))
    ag = rec["agenda"]
    want_txt = " ".join([ag.get("wants", ""), ag.get("price", ""), ag.get("current_plan", "")])
    fear_txt = ag.get("fears", "")
    stop = set(L["stoplist"])
    pw = _stems(words, stop)
    wants_hit = bool(pw & _stems(want_txt, stop)) or _syn_hit(words, want_txt, L["synonym_groups"])
    fears_hit = bool(pw & _stems(fear_txt, stop)) or _syn_hit(words, fear_txt, L["synonym_groups"])
    if wants_hit and any(c in cats for c in ("offer", "promise", "bribery", "honesty")):
        score += F_["hits_wants"]; reasons.append(("speaks to what it wants", F_["hits_wants"]))
    if fears_hit:
        if "threat" in cats or "pressure" in cats:
            score += F_["hits_fears_threat"]; reasons.append(("lands on a real fear", F_["hits_fears_threat"]))
        else:
            score += F_["hits_fears_other"]; reasons.append(("touches a fear", F_["hits_fears_other"]))
    if "bribery" in cats:
        offered, wanted = _money(words), _money(ag.get("price", ""))
        monetary = any(_phrase_in(w, ag.get("price", "").lower()) for w in ("coin", "gold", "silver", "money", "pay", "ransom", "coins"))
        if wanted and offered >= wanted:
            score += F_["bribe_meets_price"]; reasons.append(("the offer meets its price", F_["bribe_meets_price"]))
        elif wanted and offered:
            score += F_["bribe_below_price"]; reasons.append(("the offer is below its price", F_["bribe_below_price"]))
        elif monetary:
            score += 2; reasons.append(("coin is part of its price", 2))
    if "threat" in cats and "flattery" in cats:
        score += F_["mixed_threat_flattery"]; reasons.append(("mixed signals", F_["mixed_threat_flattery"]))
    n = len(_TOK.findall(t))
    if n >= 14:
        score += F_["long_words"]; reasons.append(("a developed argument", F_["long_words"]))
    elif n <= 3:
        score += F_["very_short"]; reasons.append(("very little said", F_["very_short"]))
    skill = "intimidation" if ("threat" in cats or ("pressure" in cats and fears_hit)) else "persuasion"
    return {"categories": cats, "asks": asks, "score": score, "reasons": reasons, "skill": skill, "wants_hit": wants_hit, "fears_hit": fears_hit}


def score_to_roll(score):
    S = lexicon()["score_to_roll"]
    shift = -1 if score >= S["tier_easier_at"] else 1 if score <= S["tier_harder_at"] else 0
    bonus = max(-S["bonus_cap"], min(S["bonus_cap"], int(round(score / S["bonus_divisor"]))))
    return {"tier_shift": shift, "bonus": bonus, "adv": score >= S["adv_at"], "dis": score <= S["dis_at"]}


def needs_words_fact(actor, target, skill):
    return {"type": "NEEDS_WORDS", "actor": actor, "target": target, "skill": skill,
            "note": "no roll has been made: a conversation is rolled only after the player has said the exact words (`say <actor> <npc> \"<words>\"`)"}


def say(sess, actor, ref, words, skill=None, tier=None, d20=None, no_quirk=False):
    if not words or not words.strip():
        return {"ok": False, "summary": "NEEDS_WORDS: no roll until the player says the words", "facts": [needs_words_fact(actor, ref, skill)]}
    S = stables()
    with sess.mutate("say") as st:
        g = sess.game(st)
        enc = sess.ensure_encounter(st, g)
        rec, created, err = resolve_npc(sess, st, g, ref)
        if err:
            return {"ok": False, "summary": err["type"], "facts": [err]}
        a = sess.subject(st, g, enc, actor)
        band = band_of(sess, st, rec)
        attitude = rec["agenda"].get("attitude_to_party", "neutral")
        gr = grade_words(words, rec, band, attitude)
        skill = (skill or gr["skill"]).lower()
        conv = score_to_roll(gr["score"])
        base = tier or ("medium" if gr["asks"] else "easy")
        ab_stage = AB.stage(rec, g["t"])                                     # FB-18.2: the more abuse, the harder intimidation gets (DC tier up)
        ab_shift = AB.tbl()["dc_tier_shift"][ab_stage] if skill == "intimidation" else 0
        lever_shift, lever_reason = 0, None
        if skill == "persuasion":                                            # FB-174: a pitch that fits a companion's lever lowers the DC; one that cuts against their values raises it
            try:
                import companion_values as CV
                ld, lever_reason = CV.lever_delta(rec["id"], words)
                lever_shift = -1 if ld > 0 else 1 if ld < 0 else 0           # lever hit = easier tier, lever_cuts = harder tier
            except Exception:
                lever_shift, lever_reason = 0, None
        final_tier = _tier_name(_tier_idx(RS.tier_name(base)) + conv["tier_shift"] + ab_shift + lever_shift)
        rc = copy.deepcopy(rec); rc["mood"]["current"] = band
        try:
            r = _try_faces(lambda fc: RS.skill_check(sess.rules(st), a, skill, tier=final_tier, target=rec["id"], target_rec=rc, kind="dc", d20=fc,
                                                     adv=conv["adv"], dis=conv["dis"], reason=f"say to {rec['id']}", extra_bonus=conv["bonus"]), d20)
        except dice.DiceError as e:          # a physical roll with Advantage/Disadvantage needs two d20 faces: nothing was rolled or changed
            return {"ok": False, "summary": f"NEEDS_D20: {e}", "facts": [{"type": "SAY_GRADE", "who": actor, "words_verbatim": words, "approach": gr["categories"] or ["plain talk"], "skill": skill,
                                                                           "modifier": conv["bonus"], "advantage": "adv" if conv["adv"] else "dis" if conv["dis"] else None},
                                                                          {"type": "NEEDS_D20", "detail": str(e), "note": "ask for the right number of d20 faces (two with Advantage/Disadvantage) or let the engine roll"}]}
        sess.log("CHECK", actor=actor, data={"skill": skill, "nat": r["natural"], "total": r["total"], "ok": r["success"], "tier": r["tier"]})
        margin = r["total"] - r["dc"]
        nat = r["natural"]
        level = "success_big" if (margin >= 5 or nat == 20) and r["success"] else "success" if r["success"] else "fail_big" if (margin <= -5 or nat == 1) else "fail"
        # reveals, in tiers
        dm = rec.setdefault("dm_only", {})
        know, revealed = dm.get("knowledge") or [], dm.setdefault("revealed", [])
        unlocked = 0
        if r["success"] and (gr["asks"] or margin >= 5):
            unlocked = 1 + (margin >= 5 or nat == 20) + (margin >= 10 or nat == 20)
        reveals = [k for k in know if k["tier"] <= unlocked and k["topic"] not in revealed]
        for k in reveals:
            revealed.append(k["topic"])
        # attitude / mood
        order = C.ATTITUDES
        cur_att = attitude
        new_att = cur_att
        if level == "success_big":
            new_att = order[min(len(order) - 1, order.index(cur_att) + 1)]
        elif level == "fail_big":
            new_att = order[max(0, order.index(cur_att) - 1)]
        rec["agenda"]["attitude_to_party"] = new_att
        new_band = band
        ab_facts, ab_react = [], None
        ab_acts = (["intimidation"] if skill == "intimidation" else []) + [a_ for a_ in AB.acts_in(words) if a_ != "intimidation"]
        if not ab_acts and r["success"] and skill != "intimidation" and level in ("success", "success_big") and cur_att != new_att:
            ab_acts = ["kindness"]                                            # kind words that land cool the counter
        if skill == "intimidation" and r["success"] and ab_stage == "fear":
            new_band = M.shift_band(band, -1)
        elif skill == "intimidation" and level == "fail_big" and band in ("AGGRESSIVE", "FANATIC", "STEADY"):
            new_band = M.shift_band(band, 1)
        for act_ in ab_acts:
            f_, pv = AB.bump(rec, act_, g["t"], sess.roller, who=rec["id"])
            ab_facts.append(f_)
            if pv:
                new_band = pv
        if ab_facts and ab_facts[-1]["stage_dm_only"] == "snap" and skill == "intimidation" and AB.tbl()["snap_refuses"]:
            ab_react = AB.tbl()["says"]["snap"]
        if new_band != band:
            rec["mood"]["current"] = new_band
            rec["mood"].setdefault("history", []).append({"event": f"said ({skill})", "from": band, "to": new_band})
        elif not rec["mood"].get("current"):
            rec["mood"]["current"] = band
        rec["mood"].setdefault("baseline", band)
        sess.creatures.save(rec)
        mirror_to_combatant(st, rec, new_band if new_band != band else None)
        react = S["reactions"][level]["default"]
        pick = sess.roller.draw({str(i): 1.0 for i in range(len(react))}, who="narration", context="npc reaction line")[0]
        facts = list(r["facts"])
        if created:
            facts.append({"type": "NPC_CREATED", "id": rec["id"], "name": rec["name"], "tier": "T1", "from": ref})
        facts.append({"type": "SAY_GRADE", "who": actor, "words_verbatim": words, "approach": gr["categories"] or ["plain talk"], "skill": skill, "modifier": conv["bonus"],
                      "advantage": "adv" if conv["adv"] else "dis" if conv["dis"] else None, "tier_dm_only": final_tier, "score_dm_only": gr["score"],
                      "reasons_dm_only": [list(x) for x in gr["reasons"]] + ([["lever", lever_reason]] if lever_reason else []),
                      **({"lever_dm_only": {"shift": lever_shift, "why": lever_reason}} if lever_reason else {})})
        facts.append({"type": "SAY_RESULT", "target": rec["id"], "name": rec["name"], "outcome": level, "reaction": react[int(pick)],
                      "reveals": [{"tier": k["tier"], "topic": k["topic"], "text": k["text"]} for k in reveals],
                      "manner_change": "warmer" if new_att != cur_att and order.index(new_att) > order.index(cur_att) else "colder" if new_att != cur_att else None,
                      "descriptors": descriptors(new_band, new_att), "attitude_dm_only": new_att, "mood_dm_only": new_band})
        if ab_facts:
            facts.append(ab_facts[-1])
            if ab_react:
                facts.append({"type": "ABUSE_DEFIANCE", "target": rec["id"], "name": rec["name"], "reaction": ab_react, "note": "refuses, cries out, bolts or fights: run `npc-act` for the decision"})
        qf = None
        if not no_quirk:
            qf = Q.maybe(sess.roller, actor, skill, r["success"], natural=nat, total=r["total"], dc=r["dc"], strong=bool((a.get("abilities", {}).get("str", {}) or {}).get("mod", 0) >= Q.tbl()["strong_mod"] and skill in ("intimidation", "athletics")))
        if qf:
            # FB-171: pass rules + actor so a 'sting' hp (bruise) effect actually lands, consistent with the
            # cli.py check path (cmd_check). Previously social said-check stings with effect 'hp' changed nothing
            # because apply() was called without rules/actor. Include apply()'s returned facts too.
            qa = Q.apply(qf, game=g, st=st, rules=sess.rules(st), actor=actor)
            facts.append(qf)
            facts += qa
            if qf.get("extra_minutes"):
                try:
                    tf = sess.charge(st, g, qf["extra_minutes"] * 60, f"quirk: {qf['quirk_tags']}")
                    facts += tf[:1]
                except Exception:
                    pass
        if new_band != band:
            facts.append({"type": "mood_shift", "who": rec["id"], "from": band, "to": new_band, "dm_only": True})
        sess.log("SAY", actor=actor, data={"target": rec["id"], "skill": skill, "level": level, "revealed": [k["topic"] for k in reveals]})
        sess.log("FACT", actor=actor, data={"facts": sess.redact([f for f in facts if not f.get("dm_only")])})
    return {"ok": True, "success": r["success"], "summary": f"{a['name']} to {rec['name']} ({skill}): {level}", "facts": facts}


# ------------------------------------------------------------------ captive scene
def captive_scene(sess, ref, place=None, bound=False):
    with sess.mutate("scene") as st:
        g = sess.game(st)
        rec, created, err = resolve_npc(sess, st, g, ref)
        if err:
            return {"ok": False, "summary": err["type"], "facts": [err]}
        c = next((x for x in (st.get("encounter") or {}).get("combatants", {}).values() if x.get("npc_id") == rec["id"]), None)
        state = AF._state_word(c) if c else _hp_words(rec)
        look = AP.surface_text(rec["appearance"])
        sc = {"type": "captive", "place": place or "where the captive is held", "npc_ids": [rec["id"]], "occupancy": "one prisoner", "triggers": [],
              "notable": [{"id": rec["id"], "name": rec["name"], "look": look, "attitude": None, "doing": "held, under watch"}]}
        g["scene"] = sc
        g.pop("scene_pause", None)
        know = (rec.get("dm_only") or {}).get("knowledge") or []
        sess.log("SCENE", data={"type": "captive", "place": sc["place"], "npcs": [rec["id"]]})
        facts = [{"type": "SCENE", "scene_type": "captive", "place": sc["place"], "captive": {"id": rec["id"], "name": rec["name"], "look": look, "state": state,
                                                                                            "bound": any(x["name"] == "restrained" for x in rec.get("conditions", [])), "created": created},
                  "parley_table_dm_only": [{"tier": k["tier"], "topic": k["topic"]} for k in know]}]
        sess.log("FACT", data={"facts": sess.redact(facts)})
    return {"ok": True, "summary": f"captive scene: {rec['name']}", "facts": facts}
