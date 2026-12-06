#!/usr/bin/env python3.11
"""war_council.py (DM Engine #8, the Curious Director, TIER 1 STRETCH; GENERAL, every campaign): ASK A COMPANION FOR THE PLAN.

"<companion>, what's the play?"  The answer depends on WHO you ask.  Each advisor's style is their whole identity blended:
  1. LENS         the the level-up lens rule playstyle blend (primary 3/4 + secondary 1/4, situational lenses lighter; levelup_roster / movesets): what they
                  are good at and how they want to leverage it.  The backbone, not the whole answer.
  2. PERSONALITY  personality-axis needles (bold/withdrawn, law/chaos, merciful/ruthless, warm/cold, steady/volatile, scarred), affinity
                  traits (anxious, proud, playful ...), companion_values stances (lie, keep word, kill the helpless, flee ...).
  3. BACKGROUND   the sheet background + profile play style/backstory, reduced to a CATEGORY (lawkeeper, criminal, clergy, performer,
                  sailor, noble, hunter, scholar, soldier).  Never quoted.  Skipped for sealed characters.
  4. EXPERIENCE   what they've been through here: fights in the event log, scenes in the chronicle, levels gained, and how the council's
                  past plans went (taken / worked / failed).
  5. THE PLAYER   preferences the companion has LEARNED from the player ("how am I doing?"), applied in proportion to BOND (affinity trust,
                  loyalty, comfort).  A low-bond companion stays set in their ways; a high-bond one adapts.  Adaptation shifts emphasis inside
                  the personality; it never erases it (the advisor's own top styles keep >= personality_floor of their weight).
Every option names WHO does WHAT with WHICH ability, drawn from kit_index (the real sheets and movesets of the party present), weighted toward
UNDERUSED abilities.  An ability a character does not have is never proposed.  The dice still judge every attempt; nothing here rolls an
outcome.  Option 1 is the advisor's signature (deterministic argmax); options 2-3 are logged weighted draws when a Roller is given.
STATE (additive, DM-only): game['curious']['council'] = {log: [...asked/taken/worked], prefs: {cid: {player: {style: -1..1}}}, pref_log: [...]}.
CLI (via cli_curious): council <companion> [--situation ".."] [--kind combat|standoff|social|infiltration|explore|camp|chase] | council checkin
<companion> | council answer <companion> --text ".." | council took <companion> <style> [--worked yes|no]."""
import json, os, re

import curious_profile as CP
import kit_index as KI

STYLES = None


def styles():
    return CP.table("council_styles.json")


def archetypes():
    return list(styles()["archetypes"].keys())


def _norm(d):
    m = max([abs(v) for v in d.values()] + [0.0])
    return {k: v / m for k, v in d.items()} if m else dict(d)


def _add(acc, src, w=1.0):
    for k, v in (src or {}).items():
        acc[k] = acc.get(k, 0.0) + v * w
    return acc


def _root(sid):
    return KI._root(sid)


# ------------------------------------------------------------------ identity inputs
def lens_weights(prof):
    st = styles()
    out = {}
    b = prof.get("blend")
    if b and b.get("primary"):
        _add(out, st["lens_archetypes"].get(b["primary"]), 0.75)
        _add(out, st["lens_archetypes"].get(b.get("secondary")), 0.25)
        for s in b.get("situational") or []:
            _add(out, st["lens_archetypes"].get(s), 0.1)
    else:
        for ln in prof.get("lenses") or []:
            _add(out, st["lens_archetypes"].get(ln), 0.5)
        cl = (prof.get("class") or "").lower()
        for k, v in st["class_archetypes"].items():
            if k in cl:
                _add(out, v, 0.6)
    return out


def _pkey(sid, prof, pool):
    for k in (prof["id"], prof["id"].split("_")[0], (prof.get("name") or "").split()[0].lower(), (prof.get("name") or "").replace("'", "").split()[-1].lower()):
        if k in pool:
            return k
    return None


def temperament(sid, prof):
    """-> ({temperament dim: score}, explain) from personality needles, affinity traits and companion_values."""
    st = styles()
    temp, why = {}, []
    root = _root(sid)
    try:
        import personality as P
        pts = P.load_points(root)
        stt = P.load_state(root)
        k = _pkey(sid, prof, pts.get("characters") or {})
        if k:
            for ax, rule in st["axis_temperament"].items():
                v = (stt.get("needles") or {}).get(k, {}).get(ax)
                v = float(v) if v is not None else float(((pts["characters"][k].get("set_points") or {}).get(ax)) or 0)
                side = "+" if v > 0 else "-"
                if rule.get(side) and abs(v) >= 20:
                    _add(temp, rule[side], abs(v) / 100.0)
                    why.append(f"{ax} {v:+.0f}")
    except Exception:
        pass
    try:
        aff = json.load(open(CP.common.static_path("world", "campaigns", root, "affinity.json"), encoding="utf8")).get("companions") or {}
        k = _pkey(sid, prof, aff)
        for tr in (aff.get(k) or {}).get("traits") or []:
            if tr in st["trait_temperament"]:
                _add(temp, st["trait_temperament"][tr], 1.0)
                why.append(tr)
    except Exception:
        pass
    try:
        import companion_values as CV
        c = CV.companion(prof["id"]) or CV.companion(prof.get("name", "").split()[0].lower())
        for act, rule in st["value_temperament"].items():
            v = ((c or {}).get("values") or {}).get(act, 0)
            if v:
                _add(temp, rule, v / 2.0)
        if c:
            why.append("values")
    except Exception:
        pass
    return temp, why


def background_category(sid, prof):
    if prof.get("sealed"):
        return None
    st = styles()
    bg = re.split(r"[;(]", str(prof.get("background") or ""))[0].lower()           # the background itself, not its feat notes
    text = " ".join(str(x) for x in (prof.get("play_style"), (KI._profile_doc(_root(sid), {"id": prof["id"], "sys_id": prof["id"], "name": prof.get("name") or ""}).get("backstory"))) if x).lower()
    best, bn = None, 0
    for cat, spec in st["background_categories"].items():
        n = sum(3 for w in spec["words"] if re.search(rf"\b{re.escape(w)}", bg)) + sum(1 for w in spec["words"] if re.search(rf"\b{re.escape(w)}", text))
        if n > bn:
            best, bn = cat, n
    return best


def experience(sid, prof, g=None):
    """-> {fights, scenes, levels, council:{style: score}} from the event log, chronicle, level history and the council log."""
    root = _root(sid)
    out = {"fights": 0, "scenes": 0, "levels": 0, "council": {}}
    toks = {prof["id"].split("_")[0]} | {t.lower() for t in (prof.get("name") or "").replace("'", " ").split() if len(t) > 2}
    try:
        import eventlog
        L = eventlog.EventLog(CP.common.static_path("world", "campaigns", root, "events"))
        enc = set()
        for ses in L.sessions():
            for ev in L.events(ses):
                if ev.get("k") in ("ACT", "CHECK", "DMG") and ev.get("e") is not None and any(t in str(ev.get("a") or "").lower() for t in toks):
                    enc.add(ev["e"])
        out["fights"] = len(enc)
    except Exception:
        pass
    try:
        txt = open(CP.common.static_path("world", "campaigns", root, "chronicle", "chronicle.txt"), encoding="utf8").read().lower()
        out["scenes"] = sum(len(re.findall(rf"\b{re.escape(t)}\b", txt)) for t in toks)
    except Exception:
        pass
    try:
        lh = CP.common.static_path("..", "pcs", "campaign_sheets", root, "level_history")
        for f in os.listdir(lh):
            if f.endswith("_levels.json") and f.split("_levels")[0].split("_")[0] in toks:
                d = json.load(open(os.path.join(lh, f), encoding="utf8"))
                lv = d.get("levels") or d.get("history") or []
                out["levels"] = len(lv) if isinstance(lv, (list, dict)) else 0
    except Exception:
        pass
    for e in (CP.peek(g, "council").get("log") or []):
        if e.get("advisor") == prof["id"] and e.get("kind") == "outcome":
            s = e.get("style")
            out["council"][s] = out["council"].get(s, 0) + (0.15 if e.get("worked") else -0.1 if e.get("worked") is False else 0.03)
    return out


def bond(sid, cid, name=None):
    """0..1 from the affinity engine's measures toward the PC (mean of trust, loyalty, comfort; negative counts as 0)."""
    try:
        aff = json.load(open(CP.common.static_path("world", "campaigns", _root(sid), "affinity.json"), encoding="utf8")).get("companions") or {}
        k = _pkey(sid, {"id": cid, "name": name or cid}, aff)
        m = (aff.get(k) or {}).get("measures") or {}
        if not m:
            return 0.0
        v = (float(m.get("trust", 0)) + float(m.get("loyalty", 0)) + float(m.get("comfort", 0))) / 300.0
        return round(max(0.0, min(1.0, v)), 3)
    except Exception:
        return 0.0


def prefs_of(g, cid, player):
    return dict((((CP.peek(g, "council").get("prefs") or {}).get(cid) or {}).get(player) or {}))


def identity(sid, cid, g=None, idx=None, player=None, bond_override=None):
    """-> the advisor's full identity: inputs, explain lines and the final style weights."""
    idx = idx or KI.build(sid, g)
    prof = idx["members"].get(cid)
    if not prof:
        raise KeyError(f"{cid} is not in this campaign's party")
    st = styles()
    iw = st["input_weights"]
    lw = _norm(lens_weights(prof))
    temp, twhy = temperament(sid, prof)
    pw = _norm(_add({}, {}) or {})
    for dim, v in temp.items():
        _add(pw, st["temperament_archetypes"].get(dim), v)
    pw = _norm(pw)
    cat = background_category(sid, prof)
    bw = _norm(dict(st["background_categories"][cat]["archetypes"])) if cat else {}
    exp = experience(sid, prof, g)
    ew = {"bold_strike": min(0.3, exp["fights"] * 0.03), "challenge": min(0.15, exp["levels"] * 0.03)}
    _add(ew, exp["council"])
    base = {}
    for a in archetypes():
        base[a] = iw["lens"] * lw.get(a, 0) + iw["personality"] * pw.get(a, 0) + iw["background"] * bw.get(a, 0) + iw["experience"] * ew.get(a, 0)
    player = player or _leader_player(sid)
    b = bond(sid, cid, prof.get("name")) if bond_override is None else bond_override
    final, shift = adapt(base, prefs_of(g, cid, player), b)
    top = sorted(base, key=lambda a: (-base[a], a))[:3]
    return {"id": cid, "name": prof.get("name"), "player": player, "bond": b, "lens": lw, "temperament": {k: round(v, 2) for k, v in temp.items()},
            "temperament_from": twhy, "background": cat, "experience": exp, "base": {k: round(v, 3) for k, v in base.items()},
            "weights": {k: round(v, 3) for k, v in final.items()}, "adapt_shift": shift, "signature": top, "profile": prof}


def adapt(base, prefs, b):
    """Bond-scaled preference shift.  Below adapt.min_bond nothing moves.  The advisor's top-2 base styles never drop under
    personality_floor x their base weight; no style moves by more than max_shift x the largest base weight."""
    ad = styles()["adapt"]
    if not prefs or b < ad["min_bond"]:
        return dict(base), 0.0
    top = max([abs(v) for v in base.values()] + [1e-9])
    gain = (b - ad["min_bond"]) / (1 - ad["min_bond"])
    iw = styles()["input_weights"]["prefs"]
    out = {}
    for a, v in base.items():
        d = max(-ad["max_shift"] * top, min(ad["max_shift"] * top, iw * gain * float(prefs.get(a, 0)) * top * 2))
        out[a] = v + d
    for a in sorted(base, key=lambda a: (-base[a], a))[:2]:
        out[a] = max(out[a], ad["personality_floor"] * base[a])
    shift = round(sum(abs(out[a] - base[a]) for a in base), 3)
    return out, shift


def _leader_player(sid):
    lead = CP.leader(sid)
    return next((m["owner"] for m in CP.party(sid) if m["id"] == lead), None) or "host"


# ------------------------------------------------------------------ the situation
def situation_kind(text="", kind=None):
    if kind:
        return kind
    t = (text or "").lower()
    best, bn = "combat", 0
    for k, ws in styles()["situations"].items():
        n = sum(1 for w in ws if re.search(rf"\b{re.escape(w)}", t))
        if n > bn:
            best, bn = k, n
    return best


# ------------------------------------------------------------------ ability choice
def _pick(roller, weights, context):
    if not weights:
        return None
    if roller is None:
        return sorted(weights, key=lambda k: (-weights[k], k))[0]
    k, _, _ = roller.draw({k: v for k, v in weights.items() if v > 0} or {sorted(weights)[0]: 1}, who="war_council", context=context)
    return k


def _candidates(idx, tags, present, exclude=()):
    out = []
    for i, e in enumerate(idx["kit"]):
        if not e["available"] or e["who"] not in present or e["kind"] == "item" or (e["who"], e["name"]) in exclude:
            continue
        if set(tags) & set(e["tags"]):
            out.append((i, e))
    return out


def choose_steps(idx, style, advisor, present, roller=None, lead_self=True, context="council", temper=None):
    st = styles()
    spec = st["archetypes"][style]
    uw = (CP.load(idx["scope"]).get("council") or {}).get("underused_weight", 3.0)
    lead_c = _candidates(idx, spec["need"], present)
    if not lead_c:
        return None
    adv_lens = ((idx["members"].get(advisor) or {}).get("blend") or {}).get("primary")
    w = {}
    for i, e in lead_c:
        x = 1.0 + uw / (1.0 + e["uses"])
        if temper and e["who"] == advisor and "deceive" in e["tags"] and temper.get("honor", 0) > temper.get("guile", 0):
            x *= 0.3                                                   # an honest advisor does not volunteer their own lie
        if lead_self and e["who"] == advisor:
            x *= 2.5
            if adv_lens and e.get("lens") == adv_lens:
                x *= 1.5
        w[str(i)] = round(x, 4)
    li = int(_pick(roller, w, f"{context}: lead ability for {style}"))
    lead = idx["kit"][li]
    second = spec.get("second") or spec["support"]
    sup_c = [(i, e) for i, e in _candidates(idx, second, present, exclude={(lead["who"], lead["name"])}) if e["who"] != lead["who"]]
    sup_c = sup_c or [(i, e) for i, e in _candidates(idx, second, present, exclude={(lead["who"], lead["name"])})]
    sup_c = sup_c or [(i, e) for i, e in _candidates(idx, spec["support"], present, exclude={(lead["who"], lead["name"])}) if e["who"] != lead["who"]]
    sup = None
    if sup_c:
        w2 = {str(i): round(1.0 + uw / (1.0 + e["uses"]), 4) for i, e in sup_c}
        sup = idx["kit"][int(_pick(roller, w2, f"{context}: support ability for {style}"))]
    return [lead] + ([sup] if sup else [])


def _ability_label(e):
    return KI._clean(e["name"])


def render(idx, style, steps):
    spec = styles()["archetypes"][style]
    nm = lambda e: (idx["members"].get(e["who"]) or {}).get("name", e["who"]).split(" ")[0].replace("'", "") if e else "someone"
    lead, sup = steps[0], (steps[1] if len(steps) > 1 else None)
    txt = spec["plan"].format(lead=nm(lead), a1=_ability_label(lead), b=nm(sup) if sup else nm(lead), a2=_ability_label(sup) if sup else "whatever they have left")
    return txt


# ------------------------------------------------------------------ consult
def consult(sid, advisor, situation="", kind=None, g=None, roller=None, player=None, n=None, idx=None, bond_override=None, present=None):
    """-> {advisor, read, situation, options:[{style, label, plan, steps:[{who, name, ability, lens, uses, why}], refusable}], checkin}"""
    idx = idx or KI.build(sid, g)
    if advisor not in idx["members"]:
        alias = {m["name"].split()[0].lower(): k for k, m in idx["members"].items()}
        advisor = alias.get(str(advisor).lower(), advisor)
    ident = identity(sid, advisor, g, idx, player, bond_override)
    sk = situation_kind(situation, kind)
    present = set(present or [m for m, p in idx["members"].items() if p.get("control") != "camp" and p.get("scene") != "camp"] or idx["members"])
    present.add(advisor)
    n = n or (CP.load(sid).get("council") or {}).get("max_options", 3)
    arch = styles()["archetypes"]
    score = {a: ident["weights"][a] * arch[a]["fit"].get(sk, 0.5) for a in arch}
    viable = {a: s for a, s in score.items() if s > 0 and _candidates(idx, arch[a]["need"], present)}
    opts, used = [], set()
    order = sorted(viable, key=lambda a: (-viable[a], a))
    for k in range(min(n, len(order))):
        if k == 0:
            style = order[0]
        else:
            rest = {a: round(viable[a] ** 2, 5) for a in order if a not in used}
            if not rest:
                break
            style = _pick(roller, rest, f"council {advisor}: option {k + 1} style")
        used.add(style)
        steps = choose_steps(idx, style, advisor, present, roller if k > 0 else None, lead_self=(k == 0), context=f"council {advisor} option {k + 1}",
                             temper=ident["temperament"])
        if not steps:
            continue
        opts.append({"style": style, "label": arch[style]["label"], "plan": render(idx, style, steps), "refusable": bool(arch[style].get("refusable")),
                     "steps": [{"who": e["who"], "name": (idx["members"].get(e["who"]) or {}).get("name"), "ability": e["name"], "lens": e.get("lens"),
                                "uses": e["uses"], "why": "underused" if e["uses"] == 0 else f"used {e['uses']}x"} for e in steps]})
    prof = ident["profile"]
    read = (f"{prof.get('name')}: lens {((prof.get('blend') or {}).get('primary') or 'class kit')}"
            f"{' / ' + prof['blend']['secondary'] if (prof.get('blend') or {}).get('secondary') else ''}; temperament "
            + ", ".join(f"{k} {v:+.1f}" for k, v in sorted(ident["temperament"].items(), key=lambda x: -abs(x[1]))[:3])
            + (f"; background {ident['background']}" if ident["background"] else "")
            + f"; bond {ident['bond']:.2f}" + (" (set in their ways)" if ident["bond"] < styles()["adapt"]["min_bond"] else " (adapts to you)" if ident["adapt_shift"] else ""))
    out = {"advisor": advisor, "name": prof.get("name"), "situation": sk, "read": read, "signature": ident["signature"], "options": opts,
           "dm_only": True, "note": "Advice only: the players decide and the dice judge every attempt."}
    out["checkin"] = checkin_line(ident)
    return _guard(out)


def checkin_line(ident):
    b = ident["bond"]
    tier = "low" if b < styles()["adapt"]["min_bond"] else "mid" if b < 0.5 else "high"
    return styles()["checkin_lines"][tier].format(name=(ident.get("name") or "").split(" ")[0])


def _guard(obj):
    """Refuse to emit sealed-guard terms (true race / true name / chain stage ...) anywhere in the output."""
    txt = json.dumps(obj).lower()
    bad = [w for w in CP.sealed_guard_words() if w in txt]
    if bad:
        raise ValueError(f"war council output tripped the sealed guard: {bad}")
    return obj


# ------------------------------------------------------------------ learning (state)
def parse_feedback(text):
    """Free text -> ({style: +1/-1}).  'be more aggressive, less running away' -> {bold_strike: +1, retreat: -1}."""
    st = styles()
    t = " " + (text or "").lower() + " "
    out = {}
    neg = st.get("feedback_negators") or []
    for style, ws in st["feedback_words"].items():
        for w in ws:
            for m in re.finditer(rf"\b{re.escape(w)}\b", t):
                pre = t[max(0, m.start() - 22): m.start()]
                out[style] = -1 if any(re.search(rf"\b{re.escape(nw)}\b", pre) for nw in neg) else 1
    return out


def record_feedback(g, sid, cid, player, likes=(), dislikes=(), text=None, reason=None, bond_override=None):
    """The companion asked 'how am I doing?' and the player answered.  Preferences move by step x bond-gain; low bond barely moves."""
    st = styles()
    ad = st["adapt"]
    b = bond(sid, cid) if bond_override is None else bond_override
    sig = dict({s: 1 for s in likes}, **{s: -1 for s in dislikes})
    sig.update(parse_feedback(text) if text else {})
    sig = {k: v for k, v in sig.items() if k in st["archetypes"]}
    c = CP.state(g, "council")
    pr = c.setdefault("prefs", {}).setdefault(cid, {}).setdefault(player, {})
    gain = 0.0 if b < ad["min_bond"] else (b - ad["min_bond"]) / (1 - ad["min_bond"])
    changes = {}
    for s, v in sig.items():
        old = float(pr.get(s, 0.0))
        new = max(-1.0, min(1.0, old + v * ad["step"] * max(gain, 0.05 if b >= ad["min_bond"] else 0.0)))
        if new != old:
            pr[s] = round(new, 3)
            changes[s] = [round(old, 3), round(new, 3)]
    entry = {"t": int((g or {}).get("t") or 0), "advisor": cid, "player": player, "bond": b, "signal": sig, "changes": changes,
             "reason": reason or (f"player answered the check-in: {text[:80]}" if text else "player answered the check-in")}
    if not changes:
        entry["note"] = "set in their ways (bond too low to adapt)" if b < ad["min_bond"] else "no change"
    c.setdefault("pref_log", []).append(entry)
    del c["pref_log"][:-200]
    return entry


def record_outcome(g, sid, cid, style, taken=True, worked=None, player=None):
    c = CP.state(g, "council")
    e = {"t": int((g or {}).get("t") or 0), "kind": "outcome", "advisor": cid, "style": style, "taken": bool(taken), "worked": worked}
    c.setdefault("log", []).append(e)
    del c["log"][:-300]
    if taken and worked:
        record_feedback(g, sid, cid, player or _leader_player(sid), likes=[style], reason=f"the {style} plan was taken and worked")
    elif taken and worked is False:
        record_feedback(g, sid, cid, player or _leader_player(sid), dislikes=[style], reason=f"the {style} plan was taken and failed")
    return e


def log_asked(g, res):
    c = CP.state(g, "council")
    c.setdefault("log", []).append({"t": int((g or {}).get("t") or 0), "kind": "asked", "advisor": res["advisor"], "situation": res["situation"],
                                    "styles": [o["style"] for o in res["options"]],
                                    "abilities": [[s["who"], s["ability"]] for o in res["options"] for s in o["steps"]]})
    del c["log"][:-300]


def battle_lean(g, sid, cid, player=None, idx=None):
    """The adapted emphasis a companion brings to a fight (DM-only; for the narrator / tactical hints): top styles after adaptation."""
    ident = identity(sid, cid, g, idx, player)
    top = sorted(ident["weights"], key=lambda a: (-ident["weights"][a], a))[:3]
    return {"id": cid, "lean": top, "bond": ident["bond"], "adapted": bool(ident["adapt_shift"])}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("advisor")
    ap.add_argument("--scope")
    ap.add_argument("--situation", default="")
    ap.add_argument("--kind")
    a = ap.parse_args()
    print(json.dumps(consult(a.scope or CP.active_scope(), a.advisor, a.situation, a.kind), indent=1))
