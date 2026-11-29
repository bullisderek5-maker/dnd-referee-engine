#!/usr/bin/env python3.11
"""affinity.py (FB-56): AFFINITY, VOICE AND ROMANCE for the companions of 'the demo campaign' (scope demo_harbor ONLY).

Every ROMANCEABLE companion carries SEVERAL WEIGHTED MEASURES toward the player character (the hero), all moving at once and drifting over time:
  affection (-100..100)  attraction (0..100)  trust (-100..100)  respect (-100..100)  loyalty (0..100)  comfort (0..100)  values-alignment (-100..100)
plus MOOD (the existing cold/wary/neutral/warm/glad bands) and TEMPERAMENT TRAITS (reserved, bold, flirtatious, stoic ...) that scale how fast each measure moves and how the
companion shows it.  A romance-readiness COMPOSITE (explicit weights, library `weights`) with a per-companion threshold shift gives a RECEPTIVENESS state
(closed / guarded / curious / warm / open / committed).  Nobody is hard-coded yes or no: a companion simply starts with a very high threshold shift and strict trust gates.

DECISIONS (`decide`): any choice, order, tactic, treatment of prisoners or the dead, spending, mercy, lying is logged with TAGS; each companion scores it against their
VALUES TABLE (15 axes, -3..+3) and temperament, the measures move by the margin band, and a reaction (approve / disapprove / ambivalent) is logged and may queue a voice item.
VOICE (`due`): who has something to say this turn and why (approval, concern, objection, confrontation, suggestion, request, flirtation, advance, check-in), rate-limited, with a NAG ESCALATION
when a concern is ignored.  ADVANCES: player advances are resolved (accept / ask for time / deflect / refuse) from the measures with fair dice when ambiguous; companion-initiated
advances need readiness + receptiveness + a fitting situation.  A CONSENT GATE blocks any advance on someone unconscious, asleep, coerced, charmed or heavily drunk.
Content dials: dial_romance (off = nothing on the page; standard = flirting, kisses, embraces, intimacy FADES at the door; sensual = desire/heat but FADE TO BLACK).  Explicit acts are never written.

a companion is the co-DM's PC: tracked only (his feelings toward the hero are flavour); the engine never resolves an advance to or from him; only the owner decides.
PLAYER-SAFE output: only a vague WARMTH WORD per companion (cold, wary, guarded, cordial, warm, fond, devoted), never a number, receptiveness or motive.  Everything else is DM-ONLY.

State: <scope dir>/affinity.json (DM-only; seeded from packs/demo_harbor/_dm_only/affinity_seed.json + affinity_library.json).  Dice: private hash-chained
<scope dir>/affinity_dice.jsonl (never the live audit log).  The module never advances or reads-and-mutates the live clock: callers pass game time `t` (seconds).  Inert in every other scope.
"""
import os, sys, json, time, copy, re, math

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
FILE = "affinity.json"
PACK_DIR = os.path.join(ENGINE_DIR, "packs", SCOPE_ID, "_dm_only")
LIB_PATH = os.path.join(PACK_DIR, "affinity_library.json")
SEED_PATH = os.path.join(PACK_DIR, "affinity_seed.json")
DAY = 86400
HOUR = 3600
MEASURES = ("affection", "attraction", "trust", "respect", "loyalty", "comfort", "values")
MOODS = ["cold", "wary", "neutral", "warm", "glad"]
LEVEL_ORDER = ("flirt", "kiss", "intimacy", "commit")
ROLLER_FACTORY = None        # tests inject a fake/seeded Roller
PLAYER_FIELDS = ("id", "name", "short", "warmth")
STICK = {"affection": 0.25, "attraction": 0.20, "trust": 0.40, "respect": 0.35, "loyalty": 0.50, "comfort": 0.30, "values": 0.0}


class AffinityError(Exception):
    pass


# ---------------------------------------------------------------- files
def _scope():
    import scope
    return scope


def gated(sid=None):
    try:
        return _scope().campaign_cfg(sid or _scope().active()).enabled("affinity")
    except Exception:
        return False


def _sid():
    """FB-120: the active campaign when its config enables affinity, else the primary scope. State never crosses campaigns."""
    try:
        cur = _scope().active()
        if cur and gated(cur):
            return cur
    except Exception:
        pass
    return SCOPE_ID


def pc_name():
    """FB-120: who is being romanced in player-facing log lines."""
    try:
        return _scope().campaign_cfg(_sid()).get("romance_lead") or "the hero"
    except Exception:
        return "the hero"


def path(sid=None):
    return os.path.join(_scope().scope_dir(sid or _sid()), FILE)


def dice_log_path(sid=None):
    return os.path.join(_scope().scope_dir(sid or _sid()), "affinity_dice.jsonl")


def roller(sid=None):
    if ROLLER_FACTORY:
        return ROLLER_FACTORY()
    import dice
    os.makedirs(os.path.dirname(dice_log_path(sid)), exist_ok=True)
    return dice.Roller(log=dice.AuditLog(dice_log_path(sid)))


_LIB = {}


def lib():
    mt = os.path.getmtime(LIB_PATH)
    if _LIB.get("mt") != mt:
        with open(LIB_PATH, encoding="utf8") as fh:
            _LIB["data"], _LIB["mt"] = json.load(fh), mt
    return _LIB["data"]


def seed():
    p = SEED_PATH if _sid() == SCOPE_ID else os.path.join(_scope().scope_dir(_sid()), "_dm_only", "affinity_seed.json")
    if _sid() != SCOPE_ID and not os.path.exists(p):
        return {"companions": {}}
    with open(p, encoding="utf8") as fh:
        return json.load(fh)


def exists(sid=None):
    try:
        return os.path.exists(path(sid))
    except Exception:
        return False


def load(sid=None, create=True):
    p = path(sid)
    try:
        with open(p, encoding="utf8") as fh:
            st = json.load(fh)
        merge_seed(st)
        return st
    except Exception:
        if not create:
            return None
    st = {"schema": 1, "scope": _sid(), "dm_only": True, "settings": copy.deepcopy(lib()["settings"]), "companions": {}, "turn": 0, "last_tick_t": None,
          "decisions": [], "player_log": [], "log": [], "next_decision": 1}
    merge_seed(st)
    _log(st, "init", "affinity created from the pack seed")
    save(st, sid)
    return st


def save(st, sid=None):
    p = path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def _log(st, kind, text, **kw):
    st.setdefault("log", []).append(dict({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": text}, **kw))
    cap = int(st.get("settings", {}).get("log_cap", 400))
    if len(st["log"]) > cap:
        del st["log"][:len(st["log"]) - cap]


def _plog(st, text, t=None):
    """PLAYER-SAFE log: visible behaviour only (what the character would notice). Never numbers, motives, receptiveness."""
    st.setdefault("player_log", []).append({"t": t, "text": text})
    del st["player_log"][:-100]


def merge_seed(st):
    for k, v in lib()["settings"].items():
        st.setdefault("settings", {}).setdefault(k, v)
    added = []
    for cid, sd in seed()["companions"].items():
        if cid in st["companions"]:
            st["companions"][cid].setdefault("short", sd.get("short") or sd["name"].split()[0])
            if sd.get("love"):                                   # FB-120: love languages reach saves that already exist
                st["companions"][cid]["love"] = copy.deepcopy(sd["love"])
        if cid not in st["companions"]:
            st["companions"][cid] = new_comp(sd)
            added.append(cid)
    return added


def new_comp(sd):
    m = {k: float(sd["measures"][k]) for k in MEASURES}
    c = {"id": sd["id"], "name": sd["name"], "short": sd.get("short") or sd["name"].split()[0], "source": sd.get("source"), "traits": list(sd["traits"]), "values": dict(sd["values"]), "measures": m, "anchors": dict(m),
         "threshold_shift": float(sd.get("threshold_shift", 0)), "gates_extra": copy.deepcopy(sd.get("gates_extra", {})), "mood_base": int(sd.get("mood_base", 0)), "mood_off": 0.0,
         "enabled": bool(sd.get("enabled")) and not sd.get("hidden"), "tracking": bool(sd.get("enabled")) and not sd.get("hidden"), "hidden": bool(sd.get("hidden")),
         "pc_tracker": bool(sd.get("pc_tracker")), "adult": bool(sd.get("adult", True)), "perspectives": copy.deepcopy(sd.get("perspectives", {})),
         "requests": copy.deepcopy(sd.get("requests", [])), "flirt_style": sd.get("flirt_style", ""), "love": copy.deepcopy(sd.get("love", {})), "checkin": list(sd.get("checkin", [])), "note": sd.get("note", ""),
         "stage": "none", "levels_done": [], "together": False, "since_t": None,
         "cooldowns": {"advance_until": 0, "initiate_until": 0, "closed_until": 0, "time_until": 0}, "pending_answer": None, "pending_advance": None, "pressure": 0, "wound": 0.0,
         "last_refusal_t": None, "bonding_t": None, "bond_day": {}, "flags": {}, "last_voice_t": None, "last_voice_turn": -99, "voiced_day": {}, "urgent_day": {}, "queue": [], "concerns": {},
         "asked_requests": {}, "last_request_t": None, "reactions": [], "last_initiate_t": None}
    if c["pc_tracker"]:
        c["enabled"] = False
    return c


def comp(st, cid):
    cid = (cid or "").lower()
    if cid not in st["companions"]:
        raise AffinityError(f"unknown companion {cid!r}; known: {', '.join(st['companions'])}")
    return st["companions"][cid]


# ---------------------------------------------------------------- measures, traits, drift
def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def mult(c, kind, m):
    """Temperament multiplier for measure m: kind 'gain' or 'loss'. Product over traits, clamped."""
    S = lib()["settings"]
    x = 1.0
    for t in c["traits"]:
        tr = lib()["traits"].get(t, {})
        x *= float(tr.get(kind, {}).get(m, 1.0))
        if m == "values" and kind == "gain":
            x *= float(tr.get("values_speed", 1.0))
    return _clamp(x, S["mult_min"], S["mult_max"])


def tmean(c, key, default=1.0, additive=False):
    vals = [lib()["traits"].get(t, {}).get(key) for t in c["traits"]]
    vals = [v for v in vals if v is not None]
    if additive:
        return sum(vals) if vals else 0.0
    if not vals:
        return default
    x = 1.0
    for v in vals:
        x *= v
    return _clamp(x, 0.4, 2.2)


def shift(c, m, delta, scale=1.0, stick=True):
    """Move measure m by delta*temperament. The part that is 'earned' consolidates into the anchor (STICK), the rest drifts back over time. Returns the actual change."""
    spec = lib()["measures"][m]
    d = float(delta) * float(scale) * mult(c, "gain" if delta >= 0 else "loss", m)
    old = c["measures"][m]
    new = _clamp(old + d, spec["min"], spec["max"])
    c["measures"][m] = round(new, 2)
    act = round(new - old, 2)
    if stick and act:
        a = c["anchors"][m]
        c["anchors"][m] = round(_clamp(a + act * STICK.get(m, 0.25), spec["min"], spec["max"]), 2)
    return act


def apply_deltas(c, deltas, scale=1.0):
    out = {}
    for m, d in deltas.items():
        if m in MEASURES:
            a = shift(c, m, d, scale)
            if a:
                out[m] = a
    return out


def tick(st, t):
    """Drift toward anchors (no dice), familiarity grows with time together, wounds and mood nudges fade, stale queue items expire. Safe to call with any t; backwards time is ignored."""
    last = st.get("last_tick_t")
    if t is None:
        return {"skipped": True}
    if last is None:
        st["last_tick_t"] = t
        return {"initialized": True}
    if t <= last:
        return {"skipped": True, "why": "no time passed (or clock earlier)"}
    d = min(30.0, (t - last) / DAY)
    L = lib()
    for c in st["companions"].values():
        for m, spec in L["measures"].items():
            r = spec.get("drift", 0)
            if r:
                c["measures"][m] = round(c["measures"][m] + (c["anchors"][m] - c["measures"][m]) * (1 - (1 - r) ** d), 3)
        if c["enabled"] or c["tracking"]:
            cg = float(st["settings"]["comfort_gain_per_day"]) * d
            if c["measures"]["comfort"] < 90 and not c["flags"].get("away"):
                c["measures"]["comfort"] = round(min(90.0, c["measures"]["comfort"] + cg), 3)
                c["anchors"]["comfort"] = round(min(90.0, c["anchors"]["comfort"] + cg * 0.5), 3)
        pa = c.get("pending_advance")
        if pa and t - pa["t"] > 12 * HOUR:                       # the moment passed unanswered: withdrawn quietly
            c["pending_advance"] = None
            shift(c, "comfort", -0.5)
        c["wound"] = round(max(0.0, c["wound"] - 2.0 * d), 2)
        if c["mood_off"]:
            c["mood_off"] = round(c["mood_off"] - math.copysign(min(abs(c["mood_off"]), d), c["mood_off"]), 2)
        exp = float(st["settings"]["expire_hours"]) * HOUR
        c["queue"] = [q for q in c["queue"] if t - q["created_t"] <= exp or q["kind"] in L["voice_urgent"]]
    st["last_tick_t"] = t
    return {"days": round(d, 3)}


# ---------------------------------------------------------------- mood, composite, receptiveness, warmth
def external_mood(cid):
    """The EXISTING mood bands: reactive.json first, else companions.json (permanent/pool). Read-only; None if neither."""
    try:
        import reactive as RX
        if RX.exists():
            rx = RX.load(create=False)
            if rx and cid in rx["companions"]:
                return int(RX.mood_of(rx, cid)["score"])
    except Exception:
        pass
    try:
        import companion as CP
        cs = CP.load(create=False)
        if cs:
            c, s = CP._c(cs, cid)
            return int(s["mood"])
    except Exception:
        pass
    return None


def mood_value(c, use_external=True):
    base = external_mood(c["id"]) if use_external else None
    if base is None:
        base = c["mood_base"]
    return int(_clamp(round(base + c["mood_off"]), -2, 2))


def mood_word(n):
    return MOODS[int(_clamp(n, -2, 2)) + 2]


def norm(m, v):
    spec = lib()["measures"][m]
    return (v - spec["min"]) * 100.0 / (spec["max"] - spec["min"])


def composite(c, mood=None):
    """Romance-readiness R (0-100) from explicit weights, then R_adj = R + temperament openness - threshold_shift - wound."""
    W = lib()["weights"]
    mv = mood_value(c) if mood is None else mood
    parts = {m: round(W[m] * norm(m, c["measures"][m]), 2) for m in MEASURES}
    parts["mood"] = round(W["mood"] * (mv + 2) * 25.0, 2)
    R = round(sum(parts.values()), 2)
    openness = max(-12.0, min(12.0, tmean(c, "openness", additive=True)))
    adj = round(R + openness - c["threshold_shift"] - c["wound"], 2)
    return {"R": R, "openness": round(openness, 1), "threshold_shift": c["threshold_shift"], "wound": c["wound"], "R_adj": adj, "parts": parts, "mood": mv}


def active_flags(c):
    return sorted(k for k, v in c["flags"].items() if v and k in lib()["consent_blockers"])


def receptiveness(c, t=0, comp_=None):
    cm = comp_ or composite(c)
    adj, th = cm["R_adj"], lib()["thresholds"]
    if c["pc_tracker"]:
        return "owner_decides"
    if c["cooldowns"]["closed_until"] > t or active_flags(c):
        return "closed"
    if c["together"] and adj >= 50:
        return "committed"
    for name in ("closed", "guarded", "curious", "warm"):
        if adj < th[name]:
            return name
    return "open"


def warmth_word(c):
    """PLAYER-SAFE vague word. Temperament reserve lowers how much SHOWS (a stoic first mate can be fond and look merely warm)."""
    M = c["measures"]
    score = 0.5 * M["affection"] + 0.3 * M["trust"] + 0.2 * (M["comfort"] * 2 - 100)
    score -= tmean(c, "reserve", additive=True) * 0.6
    word = lib()["warmth_bands"][0][1]
    for lo, w in lib()["warmth_bands"]:
        if score >= lo:
            word = w
    return word


def dial_romance():
    try:
        import settings
        return str(settings.get("dial_romance"))
    except Exception:
        return "standard"


def render_note(level, dial=None):
    dial = dial or dial_romance()
    spec = lib()["render_by_dial"].get(dial, lib()["render_by_dial"]["standard"])
    out = {"dial": dial, "note": spec["note"], "hard_line": lib()["hard_line"]}
    if dial == "off":
        out["allowed"] = False
    else:
        out["allowed"] = True
        out["fade"] = (level == "intimacy")
        if level == "intimacy":
            out["render"] = "FADE at the door (the romance is left offstage)" if dial == "standard" else "sensual (desire, touch, warmth, emotion) then FADE TO BLACK before any act"
    return out


# ---------------------------------------------------------------- consent gate
def consent_check(c, situation=()):
    L = lib()
    sit = {s.strip().lower() for s in (situation or []) if s}
    blockers = sorted((sit & set(L["consent_blockers"])) | set(active_flags(c)))
    if not c["adult"]:
        blockers.append("not_adult")
    cautions = [L["consent_cautions"][k] for k in sorted(sit & set(L["consent_cautions"]))]
    if "chain_of_command" not in sit and c["source"] in ("crew", "permanent"):
        cautions.append(L["consent_cautions"]["chain_of_command"])
    return {"ok": not blockers, "blockers": blockers, "cautions": cautions, "rule": L["hard_line"]}


# ---------------------------------------------------------------- tags and decisions
def parse_tags(raw):
    """'cruel:2,spared_foe' / dict -> {tag: weight}. Tags are library tags, or a bare axis name with a signed magnitude ('mercy:-2')."""
    out = {}
    if isinstance(raw, dict):
        items = raw.items()
    else:
        items = []
        for part in (raw.split(",") if isinstance(raw, str) else (raw or [])):
            part = str(part).strip()
            if not part:
                continue
            n, _, w = part.partition(":")
            items.append((n.strip().lower(), float(w) if w.strip() else 1.0))
    for n, w in items:
        out[n] = out.get(n, 0.0) + float(w)
    return out


def tags_from_text(text):
    low = (text or "").lower()
    return [tag for tag, kws in lib()["tag_keywords"].items() if any(k in low for k in kws)]


def tag_axes(tag):
    """-> (axis magnitudes, universal effects {measure: pts}, self_only)"""
    L = lib()
    if tag in L["tags"]:
        ent = L["tags"][tag]
        ax = {k: v for k, v in ent.items() if not k.startswith("_") and v}
        uni = {k[1:]: v for k, v in ent.items() if k.startswith("_") and k != "_self"}
        return ax, uni, bool(ent.get("_self"))
    if tag in L["axes"]:
        return {tag: 1.0}, {}, False
    raise AffinityError(f"unknown tag {tag!r}; use a library tag (affinity tags) or an axis name with a signed weight (mercy:-2)")


def band_of(score):
    b = lib()["settings"]["intensity_bands"]
    a = abs(score)
    return sum(1 for x in b if a >= x)


def decide(st, rl, tags=None, text="", t=0, present=None, involving=None, kind="decision", weight=1.0, note="", chronicle=True):
    """Log one significant decision. Each tracked companion scores it against their VALUES TABLE and temperament; measures move by the margin band; a reaction is logged
    and may queue a voice item. Returns the DM-only result."""
    L = lib()
    S = st["settings"]
    tg = parse_tags(tags or {})
    auto = []
    for tname in tags_from_text(text):
        if tname not in tg:
            tg[tname] = 1.0
            auto.append(tname)
    if not tg:
        raise AffinityError("no tags: pass --tags a,b:2 (see `affinity tags`) or words in --text that match the keyword map")
    tick(st, t)
    involving = {x.lower() for x in (involving or [])}
    did = st["next_decision"]
    st["next_decision"] += 1
    rec = {"id": f"D{did}", "t": t, "kind": kind, "text": text, "tags": tg, "auto_tags": auto, "weight": weight, "involving": sorted(involving), "reactions": []}
    ids = [i for i in (present if present is not None else [cid for cid, c in st["companions"].items() if c["tracking"] and not c["flags"].get("away")]) if i in st["companions"]]
    for cid in ids:
        c = st["companions"][cid]
        if not (c["tracking"] or c["enabled"]):
            continue
        score, per_axis, uni = 0.0, {}, {}
        for tname, tw in tg.items():
            ax, un, self_only = tag_axes(tname)
            if self_only and cid not in involving:
                continue
            for a, mag in ax.items():
                v = c["values"].get(a, 0) * mag * tw * weight
                score += v
                per_axis[a] = per_axis.get(a, 0.0) + v
            for m, pts in un.items():
                uni[m] = uni.get(m, 0.0) + pts * tw * weight
        score = round(score, 2)
        inten = band_of(score)
        sign = 1 if score > 0 else -1 if score < 0 else 0
        kindr = "approve" if (inten and sign > 0) else "disapprove" if (inten and sign < 0) else "ambivalent"
        deltas = {}
        if inten:
            deltas = {"affection": sign * 1.5 * inten, "respect": sign * 0.6 * inten, "loyalty": sign * 0.4 * inten, "attraction": sign * 0.3 * inten}
        applied = apply_deltas(c, deltas)
        for m, pts in uni.items():
            a = shift(c, m, pts)
            if a:
                applied[m] = round(applied.get(m, 0) + a, 2)
        if inten:
            tgt = sign * min(100.0, 25.0 * inten)
            gain = mult(c, "gain", "values")
            before = c["measures"]["values"]
            c["measures"]["values"] = round(_clamp(before + (tgt - before) * 0.10 * min(gain, 1.5), -100, 100), 2)
            applied["values"] = round(c["measures"]["values"] - before, 2)
            if inten >= 3:
                c["mood_off"] = round(_clamp(c["mood_off"] + sign * 0.5, -1.5, 1.5), 2)
        dom = max(per_axis, key=lambda a: abs(per_axis[a])) if per_axis else None
        show = _show(c, kindr)
        r = {"id": cid, "kind": kindr, "intensity": inten, "score": score, "axis": dom, "applied": applied, "show": show}
        if inten and dom:
            r["intent"] = f"{c['short']} {L['axis_intents'][dom][0 if sign > 0 else 1]}"
        _remember(c, dict(r, decision=rec["id"], t=t, tags=sorted(tg)))
        rec["reactions"].append(r)
        r["queued"] = _queue_reaction(st, rl, c, r, rec, t) if inten else None
        if inten >= int(S["chronicle_min_intensity"]) and show:
            _plog(st, f"{c['short']}'s reaction: {show}.", t)
            if chronicle and S.get("chronicle_beats"):
                rec.setdefault("chronicle", []).append(_chronicle(f"{c['short']}'s reaction: {show}.", "reaction"))
        # an approving choice on the very axis of an open concern answers it
        if kindr == "approve" and dom in c["concerns"] and not c["concerns"][dom]["resolved"]:
            _resolve_concern(st, c, dom, "heeded", t, auto=True)
    st["decisions"].append(rec)
    del st["decisions"][:-int(S["decision_cap"])]
    _log(st, "decision", f"{rec['id']} {kind}: {','.join(tg)} ({len(rec['reactions'])} reacted)", id=rec["id"])
    return rec


def _show(c, which):
    for t in c["traits"]:
        s = lib()["traits"].get(t, {}).get("show", {}).get(which)
        if s:
            return s
    return ""


def _remember(c, entry):
    c["reactions"].append(entry)
    del c["reactions"][:-int(lib()["settings"]["reaction_cap"])]


def _chronicle(text, tag):
    try:
        import chronicle as CH
        return CH.add_note(_sid(), text, tag=tag)
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"[:120]}


# ---------------------------------------------------------------- voice queue, concerns, nag
def voice_mult(c):
    return tmean(c, "voice", 1.0)


def _roll(rl, weights, ctx):
    k, *_ = rl.draw(weights, who="affinity", context=ctx)
    return k


def _queue(c, item):
    c["queue"] = [q for q in c["queue"] if not (q.get("topic") == item.get("topic") and q["kind"] == item["kind"] and q.get("reason") == item.get("reason"))]
    c["queue"].append(item)
    del c["queue"][:-int(lib()["settings"]["queue_cap"])]


def nag_name(level):
    return lib()["nag_levels"][max(1, min(4, level))]


def _queue_reaction(st, rl, c, r, rec, t):
    L = lib()
    S = st["settings"]
    if c["pc_tracker"] or not c["enabled"]:
        return None
    inten, kindr, dom = r["intensity"], r["kind"], r["axis"]
    p = [0, 0.25, 0.6, 1.0, 1.0][inten] * min(1.0, 0.5 + 0.5 * voice_mult(c))
    if kindr == "disapprove":
        p = max(p, 0.6 if inten >= 2 else p)           # a firm disapproval is nearly always aired, once
    if p < 1.0 and _roll(rl, {"queue": p * 100, "hold": 100 - p * 100}, f"{c['id']} voices a {kindr} reaction? p={p*100:.0f}% ({rec['id']})") != "queue":
        return None
    if kindr == "approve":
        item = {"kind": "approval", "topic": dom, "strength": inten, "created_t": t, "reason": rec["id"],
                "intent": f"{r['intent']}; show it as: {_show(c, 'approve')}"}
        _queue(c, item)
        return "approval"
    # disapproval: concern tracking and the NAG ladder
    cn = c["concerns"].get(dom)
    start = 1 if inten <= 2 else 2 if inten == 3 else 3
    if cn and not cn["resolved"]:
        if cn.get("voiced_t") is not None:                     # already heard once and the player did it again: IGNORED
            cn["ignored"] += 1
            cn["level"] = min(int(S["nag_max_level"]), max(cn["level"] + 1, start))
            _nag_cost(c, cn["level"])
        else:
            cn["level"] = min(int(S["nag_max_level"]), max(cn["level"], start))
        cn["last_decision"] = rec["id"]
    else:
        cn = c["concerns"][dom] = {"topic": dom, "level": start, "opened_t": t, "voiced_t": None, "ignored": 0, "resolved": False, "last_decision": rec["id"]}
    lvl = cn["level"]
    kind = "confrontation" if lvl >= 4 else "objection" if lvl == 3 else "concern"
    item = {"kind": kind, "topic": dom, "strength": inten, "created_t": t, "reason": "concern:" + dom, "nag_level": lvl,
            "intent": f"{r['intent']}; show it as: {_show(c, 'disapprove')}"}
    if lvl >= 2 and cn["ignored"]:
        item["intent"] += f" (this is the {_ordinal(cn['ignored'] + 1)} time; they have raised it before and were not heard)"
    c["queue"] = [q for q in c["queue"] if q.get("reason") != "concern:" + dom]
    _queue(c, item)
    return kind


def _ordinal(n):
    return {1: "first", 2: "second", 3: "third"}.get(n, f"{n}th")


def _nag_cost(c, level):
    if level >= 3:
        shift(c, "respect", -1.0 * (level - 2))
        shift(c, "trust", -0.5 * (level - 2))
    if level >= 4:
        c["mood_off"] = round(_clamp(c["mood_off"] - 0.5, -1.5, 1.5), 2)


def _resolve_concern(st, c, topic, how, t, auto=False):
    cn = c["concerns"].get(topic)
    if not cn or cn["resolved"]:
        return None
    eff = {"heeded": dict(trust=2, respect=2, affection=1), "explained": dict(trust=1, respect=0.5), "dismissed": dict(trust=-2, respect=-1, affection=-1)}[how]
    out = apply_deltas(c, eff)
    cn["resolved"], cn["how"], cn["resolved_t"] = True, how, t
    c["queue"] = [q for q in c["queue"] if q.get("reason") != "concern:" + topic]
    _log(st, "concern_resolved", f"{c['id']}: concern on {topic} {how}{' (by action)' if auto else ''}", id=c["id"])
    return out


def acknowledge(st, cid, how, topic=None, t=0):
    """The player (or narrator) answers a companion's raised concern: heeded | explained | dismissed. Closes the nag."""
    c = comp(st, cid)
    if how not in ("heeded", "explained", "dismissed"):
        raise AffinityError("acknowledge how: heeded | explained | dismissed")
    open_ = [k for k, v in c["concerns"].items() if not v["resolved"]]
    topic = topic or (max(open_, key=lambda k: c["concerns"][k]["level"]) if open_ else None)
    if not topic or topic not in c["concerns"]:
        return {"id": cid, "resolved": None, "why": "no open concern"}
    out = _resolve_concern(st, c, topic, how, t)
    if how == "dismissed":
        _plog(st, f"{c['short']} lets it drop, but not happily.", t)
    return {"id": cid, "topic": topic, "how": how, "applied": out}


# ---------------------------------------------------------------- voice: what should be said this turn
def _item_view(c, q, why=""):
    return {"id": c["id"], "name": c["name"], "kind": q["kind"], "topic": q.get("topic"), "nag_level": q.get("nag_level"), "strength": q.get("strength"),
            "why": why or q.get("reason", ""), "intent": q.get("intent", ""), "tell": _show(c, "approve" if q["kind"] in ("approval", "flirtation") else "disapprove"),
            "max_sentences": 2, "word_budget": 25, "voice": "the character's own voice; sits inside the 80-110 word narration; no option menu"}


def _pick(rl, lst, ctx):
    if not lst:
        return ""
    if len(lst) == 1:
        return lst[0]
    k, *_ = rl.draw({str(i): 1 for i in range(len(lst))}, who="affinity", context=ctx)
    return lst[int(k)]


def due(st, rl, t, scene_tags=None, text="", situation=(), skip=(), peek=False, combat=False):
    """Who has something to say THIS TURN (voice-due list). Rate limits: global cap per turn, per-companion turn gap and hour gap (soft kinds), per-day caps; urgent kinds
    (confrontation, objection, answer, advance) skip the hour gap. peek=True is read-only (no dice, no state change). Combat: nothing (the DM commands)."""
    L, S = lib(), st["settings"]
    sit = {s.strip().lower() for s in (situation or []) if s}
    out = {"type": "AFFINITY_DUE", "dm_only": True, "t": t, "peek": bool(peek), "items": [], "held": [], "skipped": [], "rule": ""}
    if not peek:
        tick(st, t)
        st["turn"] += 1
    if combat:
        out["rule"] = "COMBAT IS NEVER AUTOPILOT: no companion voices now; ask the DM what each companion does. Run `affinity due` again after the fight."
        return out
    tags = list(parse_tags(scene_tags or {}).keys()) + [x for x in tags_from_text(text)]
    day = int(t // DAY)
    turn = st["turn"] + (1 if peek else 0)
    cands = []
    for cid, c in st["companions"].items():
        if not c["enabled"] or c["pc_tracker"]:
            continue
        if cid in set(x.lower() for x in skip):
            out["skipped"].append(cid)
            if not peek:
                _mark_voiced(c, t, turn, day, urgent=False)
            continue
        if c["flags"].get("away") or c["flags"].get("silent"):
            continue
        if active_flags(c):
            continue
        # 1. a pending answer to an ask-for-time
        pa = c["pending_answer"]
        if pa and t >= pa["due_t"]:
            cands.append((L["voice_kinds"]["answer"], c, {"kind": "answer", "topic": pa["level"], "strength": 2, "reason": "ask-for-time elapsed",
                                                           "intent": f"{c['short']} has an answer to the request for time about '{pa['level']}' (resolved with fair dice when voiced)"}))
        # 2. queued reactions
        for q in sorted(c["queue"], key=lambda q: -L["voice_kinds"].get(q["kind"], 0)):
            cands.append((L["voice_kinds"].get(q["kind"], 40) + q.get("strength", 0) * 0.1, c, q))
        # 3. nag: a raised, unanswered concern resurfaces and escalates
        for tp, cn in c["concerns"].items():
            if cn["resolved"] or cn.get("voiced_t") is None or any(q.get("reason") == "concern:" + tp for q in c["queue"]):
                continue
            wait = float(S["nag_hours"]) * HOUR * tmean(c, "nag", 1.0)
            if t - cn["voiced_t"] >= wait and cn["level"] < int(S["nag_max_level"]):
                if peek:
                    cands.append((L["voice_kinds"]["concern"], c, {"kind": "concern", "topic": tp, "nag_level": cn["level"] + 1, "reason": "nag: concern ignored", "intent": f"{c['short']} raises {tp} again; unanswered"}))
                else:
                    cn["level"] += 1
                    cn["ignored"] += 1
                    _nag_cost(c, cn["level"])
                    lvl = cn["level"]
                    q = {"kind": "confrontation" if lvl >= 4 else "objection" if lvl == 3 else "concern", "topic": tp, "strength": 2, "created_t": t, "reason": "nag: concern ignored", "nag_level": lvl,
                         "intent": f"{c['short']} raises the matter of {tp} AGAIN ({nag_name(lvl)}); it was voiced before and not answered; show it as: {_show(c, 'disapprove')}"}
                    cands.append((L["voice_kinds"][q["kind"]], c, q))
        # 4. ambient: suggestion / request / flirtation / companion-initiated advance / check-in (one logged draw per companion)
        if peek:
            continue
        have_urgent = any(k[1] is c and k[2]["kind"] in L["voice_urgent"] for k in cands)
        if have_urgent:
            continue
        gen = _ambient(st, rl, c, t, tags, sit)
        if gen:
            cands.append((L["voice_kinds"].get(gen["kind"], 30), c, gen))
    # rate limits
    chosen = []
    per_turn = int(S["max_per_turn"])
    for pr, c, q in sorted(cands, key=lambda x: (-x[0], x[1]["id"])):
        urgent = q["kind"] in L["voice_urgent"]
        why = _blocked(st, c, q, t, day, urgent, chosen, turn)
        if why:
            out["held"].append({"id": c["id"], "kind": q["kind"], "why": why})
            continue
        if len(chosen) >= per_turn:
            out["held"].append({"id": c["id"], "kind": q["kind"], "why": f"turn cap {per_turn} reached"})
            continue
        chosen.append((c, q))
    for c, q in chosen:
        if q["kind"] == "answer" and not peek:
            q = dict(q, answer=_resolve_answer(st, rl, c, t))
            q["intent"] = q["answer"]["intent"]
        v = _item_view(c, q)
        if q.get("answer"):
            v["answer"] = q["answer"]
        if q.get("advance"):
            v["advance"] = q["advance"]
        out["items"].append(v)
        if not peek:
            if q["kind"] == "advance":
                c["pending_advance"] = {"level": q["advance"]["level"], "t": t, "source": "companion"}
                c["last_initiate_t"] = t
            if q["kind"] == "request":
                c["asked_requests"][q["topic"]] = {"t": t, "status": "open"}
                c["last_request_t"] = t
            _mark_voiced(c, t, turn, day, urgent=q["kind"] in L["voice_urgent"])
            c["queue"] = [x for x in c["queue"] if x is not q and not (x.get("reason") == q.get("reason") and x["kind"] == q["kind"] and x.get("topic") == q.get("topic"))]
            tp = q.get("topic")
            if q["kind"] in ("concern", "objection", "confrontation") and tp in c["concerns"]:
                c["concerns"][tp]["voiced_t"] = t
                if q["kind"] == "confrontation":
                    c["flags"]["needs_talk"] = tp
            _log(st, "voice", f"{c['id']}: {q['kind']} ({q.get('topic')})", id=c["id"])
    out["rule"] = ("Voice at most these items, each 1-2 sentences inside the 80-110 word narration, in the character's own voice and temperament (the `tell` shows how they carry it). the DM's words and choices come first; "
                   "never decide for the DM; no option menus; never read measures, receptiveness or reasons aloud. After a concern is raised, answer it with `affinity ack <id> heeded|explained|dismissed`.")
    return out


def _blocked(st, c, q, t, day, urgent, chosen, turn):
    S = st["settings"]
    if turn - c["last_voice_turn"] < (1 if urgent else int(S["min_gap_turns"])):
        return f"spoke {turn - c['last_voice_turn']} turn(s) ago (min gap {1 if urgent else S['min_gap_turns']})"
    if any(cc is c for cc, _ in chosen):
        return "one line per companion per turn"
    if not urgent and c["last_voice_t"] is not None:
        gap = float(S["min_gap_hours"]) * HOUR / max(0.5, voice_mult(c))
        if t - c["last_voice_t"] < gap:
            return f"spoke {(t - c['last_voice_t']) / HOUR:.1f} game-hours ago (min gap {gap / HOUR:.1f})"
    used = int(c["voiced_day"].get(str(day), 0))
    if used >= int(S["max_per_day"]) + (int(S["urgent_extra_per_day"]) if urgent else 0):
        return "daily voice cap reached"
    return None


def _mark_voiced(c, t, turn, day, urgent):
    c["last_voice_t"], c["last_voice_turn"] = t, turn
    c["voiced_day"][str(day)] = int(c["voiced_day"].get(str(day), 0)) + 1
    for k in [k for k in c["voiced_day"] if int(k) < day - 3]:
        del c["voiced_day"][k]


def _ambient(st, rl, c, t, tags, sit):
    """Suggestion / request / flirtation / advance / check-in for one companion, from ONE weighted logged draw."""
    L, S = lib(), st["settings"]
    vm = voice_mult(c)
    cm = composite(c)
    rec_ = receptiveness(c, t, cm)
    w = {}
    persp = [(tg, c["perspectives"][tg]) for tg in tags if tg in c["perspectives"]]
    if not persp:                                           # also match by dominant axes of the scene tags
        for tg in tags:
            try:
                for a in tag_axes(tg)[0]:
                    if a in c["perspectives"]:
                        persp.append((a, c["perspectives"][a]))
            except AffinityError:
                pass
    if persp:
        w["suggestion"] = 35 * vm
    reqs = [r for r in c["requests"] if r["id"] not in c["asked_requests"] and all(c["measures"].get(k, 0) >= v for k, v in r.get("needs", {}).items())]
    if reqs and (c["last_request_t"] is None or t - c["last_request_t"] >= DAY):
        w["request"] = 10 * vm
    dial = dial_romance()
    tense = bool(sit & {"tense", "ship_in_danger", "combat", "grieving"})
    if dial != "off" and not tense and rec_ in ("curious", "warm", "open", "committed") and c["flirt_style"]:
        w["flirtation"] = _clamp(6 + (cm["R_adj"] - 40) * 0.5, 0, 28) * (1 + tmean(c, "initiative", additive=True) / 25.0)
    over = c["last_voice_t"] is None or t - c["last_voice_t"] >= float(S["checkin_hours"]) * HOUR / max(0.5, vm)
    w["check_in"] = (45 if over else 3) * vm
    adv = _advance_opportunity(st, c, t, sit, cm, rec_)
    if adv:
        w["advance"] = adv["p"]
    w = {k: v for k, v in w.items() if v > 0}
    tot = sum(w.values())
    if tot <= 0:
        return None
    w["hold"] = max(100.0 - tot, 40.0)
    k = _roll(rl, w, f"{c['id']} ambient voice? {', '.join(f'{a}={b:.0f}' for a, b in w.items())}")
    if k == "hold":
        return None
    base = {"strength": 1, "created_t": t, "reason": f"ambient:{k}"}
    if k == "suggestion":
        tg, lines = persp[0]
        return dict(base, kind="suggestion", topic=tg, intent=_pick(rl, lines, f"{c['id']} suggestion line"))
    if k == "request":
        r = reqs[0]
        return dict(base, kind="request", topic=r["id"], intent=r["text"])
    if k == "flirtation":
        return dict(base, kind="flirtation", topic="flirt", intent=f"{c['short']}: {c['flirt_style']}." + (f" Love language: {c['love'].get('love_language')}; wants to see: {c['love'].get('wants_to_see')} wants to hear: {c['love'].get('wants_to_hear')} Misfire: {c['love'].get('misfire')}" if c.get('love') else "") + f" Show it as: {_show(c, 'flirt')}. Not an advance; the DM may reciprocate (`affinity respond {c['id']} accept`)")
    if k == "advance":
        return dict(base, kind="advance", topic=adv["level"], strength=2, advance={"level": adv["level"], "label": L["levels"][adv["level"]]["label"], "render": render_note(adv["level"])},
                    intent=f"{c['short']} makes an advance ({L['levels'][adv['level']]['label']}). Show it as: {_show(c, 'flirt')}. the DM answers: `affinity respond {c['id']} accept|decline|defer`")
    lines = c["checkin"] or [f"{c['short']} makes their presence known in a small, in-character way (a remark, a task done, a look)"]
    return dict(base, kind="check_in", topic="presence", intent=_pick(rl, lines, f"{c['id']} check-in line"))


# ---------------------------------------------------------------- advances
def level_need(c, level):
    return float(lib()["levels"][level]["need"])


def level_gates(c, level):
    g = dict(lib()["levels"][level]["gates"])
    for k, v in c["gates_extra"].get(level, {}).items():
        g[k] = max(g.get(k, -999), v)
    return g


def gate_fails(c, level):
    return [{"measure": m, "need": v, "have": round(c["measures"][m], 1)} for m, v in level_gates(c, level).items() if c["measures"][m] < v]


def next_level(c):
    for lv in LEVEL_ORDER:
        if lv not in c["levels_done"]:
            return lv
    return None


def _advance_opportunity(st, c, t, sit, cm, rec_):
    """Companion-initiated advance: needs readiness (R_adj well above the level's need, scaled by temperament), receptiveness warm+, a fitting situation, recent bonding, mood, no cooldown."""
    S = st["settings"]
    if c["pc_tracker"] or not c["adult"] or dial_romance() == "off":
        return None
    if rec_ not in ("warm", "open", "committed"):
        return None
    if c["pending_advance"] or c["pending_answer"]:
        return None
    if c["cooldowns"]["initiate_until"] > t or c["cooldowns"]["advance_until"] > t:
        return None
    if c["last_initiate_t"] is not None and t - c["last_initiate_t"] < float(S["initiate_gap_hours"]) * HOUR:
        return None
    if sit & set(lib()["consent_blockers"]) or sit & {"tense", "ship_in_danger", "combat", "grieving", "public", "crew_watching"}:
        return None
    lv = next_level(c)
    if lv is None:
        return None
    dial = dial_romance()
    if lv == "intimacy" and dial == "off":
        return None
    margin = cm["R_adj"] - level_need(c, lv) - max(0.0, -tmean(c, "initiative", additive=True))   # reserved/stoic want to be well beyond the threshold
    if margin < 4 or gate_fails(c, lv):
        return None
    if cm["mood"] < 0:
        return None
    if lv in ("kiss", "intimacy", "commit"):
        if "private" not in sit:
            return None
        bt = c["bonding_t"]
        if bt is None or t - bt > float(S["bonding_window_hours"]) * HOUR:
            return None
    elif "private" not in sit and "semi_private" not in sit and "romantic_setting" not in sit:
        return None
    for req in lib()["levels"][lv]["requires"]:
        if req not in c["levels_done"]:
            return None
    p = _clamp(8 + margin * 1.5 + max(0.0, tmean(c, "initiative", additive=True)), 4, 55)
    return {"level": lv, "p": p}


def _situation_mod(c, sit, t):
    L = lib()
    mods, total = {}, 0.0
    for s in sit:
        if s in L["situation_mods"]:
            mods[s] = L["situation_mods"][s]
            total += L["situation_mods"][s]
    ex = L["situation_extra_auto"]
    if c["bonding_t"] is not None and 0 <= t - c["bonding_t"] <= float(lib()["settings"]["bonding_window_hours"]) * HOUR:
        mods["bonding_recent"] = ex["bonding_recent"]; total += ex["bonding_recent"]
    if c["last_refusal_t"] is not None and 0 <= t - c["last_refusal_t"] <= 3 * DAY:
        mods["recent_refusal"] = ex["recent_refusal"]; total += ex["recent_refusal"]
    return round(total, 1), mods


def _style_weights(c, margin):
    st_ = [1.0, 1.0, 1.0]
    for tname in c["traits"]:
        s = lib()["traits"].get(tname, {}).get("style")
        if s:
            st_ = [a * b for a, b in zip(st_, s)]
    # more negative margin shifts weight from 'ask for time' toward deflect / refuse
    near = _clamp((margin + 18) / 18.0, 0.0, 1.0)            # 0 at -18, 1 at 0
    ask, defl, ref = st_[0] * (0.3 + near), st_[1], st_[2] * (1.3 - near)
    return ask, defl, ref


def advance(st, rl, cid, level, t, situation=(), note="", bias=0.0, source="player"):
    """A PLAYER advance resolved against the state. -> dict(outcome accept|ask_time|deflect|refuse|pressured|blocked|needs_owner, ...). Consequences move the measures."""
    L, S = lib(), st["settings"]
    c = comp(st, cid)
    if level not in L["levels"]:
        raise AffinityError(f"unknown advance level {level!r}; use {', '.join(LEVEL_ORDER)}")
    sit = {s.strip().lower() for s in (situation or []) if s}
    tick(st, t)
    base = {"id": cid, "level": level, "t": t, "source": source}
    if c["pc_tracker"]:
        return dict(base, outcome="needs_owner", state_changed=False, note="a companion is the co-DM's PC. The engine never resolves an advance to or from a player character; only the owner decides.")
    if not c["enabled"]:
        return dict(base, outcome="blocked", state_changed=False, reason="not an active companion (promote/enable first)")
    dial = dial_romance()
    if dial == "off":
        return dict(base, outcome="blocked", state_changed=False, reason="dial_romance is OFF: no romance on the page", render=render_note(level, dial))
    cc = consent_check(c, sit)
    if not cc["ok"]:
        _log(st, "consent_blocked", f"{cid}: advance '{level}' blocked ({', '.join(cc['blockers'])})", id=cid)
        return dict(base, outcome="blocked", state_changed=False, reason="CONSENT GATE: " + ", ".join(cc["blockers"]), consent=cc)
    cm = composite(c)
    # cooldown / pressure
    if c["cooldowns"]["advance_until"] > t or c["cooldowns"]["time_until"] > t:
        c["pressure"] += 1
        eff = apply_deltas(c, L["consequences"]["pressured"]["_all"])
        out = dict(base, outcome="pressured", state_changed=True, applied=eff, pressure=c["pressure"], reason="asked again inside the cooldown / while they asked for time")
        if c["pressure"] >= 3:
            c["cooldowns"]["closed_until"] = t + int(S["pressure_closed_days"]) * DAY
            c["wound"] = round(c["wound"] + 12, 2)
            out["closed_for_days"] = int(S["pressure_closed_days"])
        c["last_refusal_t"] = t
        _plog(st, f"{c['short']} says, with some edge, that the answer has not changed.", t)
        _log(st, "advance", f"{cid}: {level} PRESSURED (x{c['pressure']})", id=cid)
        return out
    sm, mods = _situation_mod(c, sit, t)
    missing = [r for r in L["levels"][level]["requires"] if r not in c["levels_done"]]
    gf = gate_fails(c, level)
    margin = cm["R_adj"] + sm + bias - level_need(c, level) - 8 * len(missing) - float(S["gate_fail_penalty"]) * len(gf)
    margin = round(margin, 1)
    trace = {"R_adj": cm["R_adj"], "need": level_need(c, level), "situation": mods, "situation_total": sm, "missing_steps": missing, "gate_fails": gf, "bias": bias, "margin": margin, "receptiveness": receptiveness(c, t, cm)}
    roll = None
    if margin >= float(S["margin_auto_accept"]):
        outcome = "accept"
    elif margin <= float(S["margin_auto_refuse"]):
        ask, defl, ref = _style_weights(c, margin)
        outcome = "refuse" if ref >= defl else "deflect"
    else:
        p_acc = _clamp(50 + 3.5 * margin, 3, 90)
        rem = 100 - p_acc
        ask, defl, ref = _style_weights(c, margin)
        tot = ask + defl + ref
        wts = {"accept": p_acc, "ask_time": rem * ask / tot, "deflect": rem * defl / tot, "refuse": rem * ref / tot}
        outcome = _roll(rl, wts, f"{cid} answers a '{level}' advance (margin {margin:+.1f})")
        roll = {k: round(v, 1) for k, v in wts.items()}
    out = dict(base, outcome=outcome, state_changed=True, margin=margin, trace=trace, roll=roll, render=render_note(level, dial), outcome_line=L["outcome_lines"][outcome],
               show=_show(c, "flirt") if outcome in ("accept", "deflect", "ask_time") else _show(c, "hurt"), consent=cc)
    out.update(_apply_outcome(st, c, level, outcome, t, note))
    if outcome in ("deflect", "refuse", "ask_time"):
        seeds = crew_deflections(cid)
        if seeds:
            out["line_seed"] = _pick(rl, seeds, f"{cid} deflection line")
    out["mirror"] = _mirror_advance(st, cid, level, outcome, t)
    return out


def crew_deflections(cid):
    """Pre-written deflection lines from crew_motives.json (bond_with_pc.deflections), read-only. DM-only seeds for the narrator's voice."""
    try:
        import crewmotive as CM
        cm = CM.load(create=False)
        if not cm:
            return []
        return list(CM.member(cm, cid).get("bond_with_pc", {}).get("deflections", []))
    except Exception:
        return []


def _mirror_advance(st, cid, level, outcome, t):
    """Keep crew_motives.json bond_with_pc.advances {count,last} in step (the field names FB-55 asked us to keep stable). Best effort: re-reads the file right before the write,
    backs it up once (.bak-20261103-affinity), never raises."""
    if not st["settings"].get("mirror_crewmotives", True):
        return None
    try:
        import crewmotive as CM, shutil
        cm = CM.load(create=False)
        if not cm:
            return None
        m = CM.member(cm, cid)
        b = m.get("bond_with_pc")
        if b is None or "advances" not in b:
            return None
        p = CM.path()
        if not os.path.exists(p + ".bak-20261103-affinity"):
            shutil.copy2(p, p + ".bak-20261103-affinity")
        b["advances"]["count"] = int(b["advances"].get("count", 0)) + 1
        b["advances"]["last"] = {"level": level, "outcome": outcome, "t": t}
        CM.save(cm)
        return {"count": b["advances"]["count"]}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"[:100]}


def _apply_outcome(st, c, level, outcome, t, note=""):
    L, S = lib(), st["settings"]
    res = {}
    if outcome == "accept":
        res["applied"] = apply_deltas(c, L["consequences"]["accept"][level])
        if level not in c["levels_done"]:
            c["levels_done"].append(level)
        c["stage"] = max(c["levels_done"], key=LEVEL_ORDER.index)
        if level == "commit":
            c["together"] = True
            c["since_t"] = t
        c["bonding_t"] = t
        c["cooldowns"]["advance_until"] = 0
        c["pressure"] = 0
        c["pending_advance"] = None
        res["stage"] = c["stage"]
        dial = dial_romance()
        if dial != "off":
            line = {"flirt": f"{c['short']} answered the warmth with some of their own.", "kiss": f"{c['short']} and the hero drew close, and the moment became a kiss.",
                    "intimacy": f"{c['short']} and {pc_name()} went below together; the door closed." if dial == "standard" else f"{c['short']} and the hero were wrapped in one another, and the night went on behind a closed door.",
                    "commit": f"{c['short']} and {pc_name()} spoke plainly of what they were to each other."}[level]
            res["chronicle"] = _chronicle(line, "romance")
            _plog(st, line, t)
    elif outcome == "ask_time":
        res["applied"] = apply_deltas(c, L["consequences"]["ask_time"]["_all"])
        c["cooldowns"]["time_until"] = t + int(S["ask_time_days"]) * DAY
        c["pending_answer"] = {"level": level, "asked_t": t, "due_t": t + int(S["ask_time_days"]) * DAY}
        res["answer_due_in_days"] = int(S["ask_time_days"])
        _plog(st, f"{c['short']} asks for a little time to think.", t)
    elif outcome == "deflect":
        res["applied"] = apply_deltas(c, L["consequences"]["deflect"]["_all"])
        c["cooldowns"]["advance_until"] = t + int(float(S["deflect_cd_hours"]) * tmean(c, "refuse_cd", 1.0) * HOUR)
        c["last_refusal_t"] = t
        _plog(st, f"{c['short']} turns it aside with a practiced ease.", t)
    elif outcome == "refuse":
        res["applied"] = apply_deltas(c, L["consequences"]["refuse"]["_all"])
        c["cooldowns"]["advance_until"] = t + int(float(S["refuse_cd_hours"]) * tmean(c, "refuse_cd", 1.0) * HOUR)
        c["last_refusal_t"] = t
        c["pressure"] = 0
        _plog(st, f"{c['short']} says no, plainly and without cruelty.", t)
    _log(st, "advance", f"{c['id']}: {level} -> {outcome}" + (f" ({note})" if note else ""), id=c["id"])
    return res


def _resolve_answer(st, rl, c, t):
    """The companion answers an earlier ask-for-time on their own (a small bias in the asker's favour: they had time to think)."""
    pa = c["pending_answer"]
    c["pending_answer"] = None
    c["cooldowns"]["time_until"] = 0
    r = advance(st, rl, c["id"], pa["level"], t, situation=[], bias=float(st["settings"]["answer_bias"]), source="answer")
    if r["outcome"] == "blocked":                                  # not the moment (consent gate / dial): the answer waits
        c["pending_answer"] = {"level": pa["level"], "asked_t": pa["asked_t"], "due_t": t + 6 * HOUR}
        return {"level": pa["level"], "outcome": "postponed", "intent": f"{c['short']} says the answer will wait for a better moment ({r.get('reason')})", "render": None}
    if r["outcome"] in ("ask_time", "pressured"):                  # no second postponement: they decide
        r["outcome"] = "deflect"
    r["intent"] = f"{c['short']} gives the answer they promised about '{pa['level']}': {lib()['outcome_lines'].get(r['outcome'], r['outcome'])}. Show it as: {_show(c, 'flirt')}"
    return {"level": pa["level"], "outcome": r["outcome"], "intent": r["intent"], "render": r.get("render")}


def respond(st, rl, cid, how, t, situation=()):
    """the DM answers a COMPANION-INITIATED advance (accept | decline | defer) or reciprocates a flirtation (accept)."""
    c = comp(st, cid)
    if c["pc_tracker"]:
        return {"id": cid, "outcome": "needs_owner", "state_changed": False}
    cc = consent_check(c, situation)
    if not cc["ok"]:
        return {"id": cid, "outcome": "blocked", "state_changed": False, "reason": "CONSENT GATE: " + ", ".join(cc["blockers"]), "consent": cc}
    pa = c["pending_advance"]
    if how not in ("accept", "decline", "defer"):
        raise AffinityError("respond how: accept | decline | defer")
    tick(st, t)
    if not pa:
        if how == "accept":                                         # reciprocating a flirtation: a light flirt-level acceptance, still gated by dial
            if dial_romance() == "off":
                return {"id": cid, "outcome": "blocked", "state_changed": False, "reason": "dial_romance is OFF"}
            lv = "flirt"
            res = {"id": cid, "level": lv, "outcome": "accept", "state_changed": True}
            res.update(_apply_outcome(st, c, lv, "accept", t, "reciprocated"))
            return res
        return {"id": cid, "outcome": "none", "state_changed": False, "note": "no pending advance from this companion"}
    c["pending_advance"] = None
    lv = pa["level"]
    S = st["settings"]
    if how == "accept":
        res = {"id": cid, "level": lv, "outcome": "accept", "state_changed": True, "render": render_note(lv)}
        res.update(_apply_outcome(st, c, lv, "accept", t, "companion-initiated"))
    elif how == "decline":
        eff = apply_deltas(c, lib()["consequences"]["initiated_declined"]["_all"], scale=tmean(c, "refuse_cd", 1.0))
        c["cooldowns"]["initiate_until"] = t + int(S["initiate_declined_days"]) * DAY
        res = {"id": cid, "level": lv, "outcome": "declined", "state_changed": True, "applied": eff, "show": _show(c, "hurt")}
        _plog(st, f"{c['short']} takes the refusal with {_show(c, 'hurt') or 'composure'}.", t)
    else:
        eff = apply_deltas(c, lib()["consequences"]["initiated_deferred"]["_all"])
        c["cooldowns"]["initiate_until"] = t + 24 * HOUR
        res = {"id": cid, "level": lv, "outcome": "deferred", "state_changed": True, "applied": eff}
    _log(st, "respond", f"{cid}: {how} to their '{lv}' advance", id=cid)
    return res


# ---------------------------------------------------------------- bonding, rests
def bond(st, cid, kind, t, note=""):
    """A bonding event (rest talk, shared meal, comforting, saved life ...). Once per kind per in-game day. Opens the 'recent bonding' window for advances."""
    c = comp(st, cid)
    B = lib()["bonding"]
    if kind not in B:
        raise AffinityError(f"unknown bonding kind {kind!r}; known: {', '.join(B)}")
    tick(st, t)
    day = str(int(t // DAY))
    if c["bond_day"].get(kind) == day:
        return {"id": cid, "kind": kind, "applied": {}, "note": "already counted today"}
    c["bond_day"][kind] = day
    c["bonding_t"] = t
    eff = apply_deltas(c, B[kind])
    _log(st, "bond", f"{cid}: {kind}{' - ' + note if note else ''}", id=cid)
    _plog(st, f"{c['short']} and {pc_name()} share a quiet, easy moment." if kind in ("rest_talk", "quiet_watch", "laughed_together") else f"{c['short']} seems to feel closer after that.", t)
    return {"id": cid, "kind": kind, "applied": eff}


def rest_offer(st, rl, t, rest_kind="long", watch=(), situation=()):
    """A rest can host a companion talk / bonding scene. One logged weighted draw over the party (watchers weigh more). Offers a scene; the narrator runs it, then `bond`."""
    sit = {s.strip().lower() for s in (situation or []) if s}
    w = {}
    for cid, c in st["companions"].items():
        if not c["enabled"] or c["pc_tracker"] or c["flags"].get("away") or active_flags(c):
            continue
        base = 8 if rest_kind == "long" else 3
        p = (35 if cid in set(x.lower() for x in watch) else base) * voice_mult(c)
        w[cid] = p
    if not w:
        return {"type": "AFFINITY_REST", "dm_only": True, "offer": None, "why": "no companion available"}
    w["none"] = 100.0
    k = _roll(rl, w, f"rest talk offer ({rest_kind}) among {','.join(x for x in w if x != 'none')}")
    if k == "none":
        return {"type": "AFFINITY_REST", "dm_only": True, "offer": None, "why": "a quiet rest: nobody seeks a conversation"}
    c = st["companions"][k]
    cm = composite(c)
    rec_ = receptiveness(c, t, cm)
    kinds = {"rest_talk": 50}
    if c["measures"]["trust"] >= 30:
        kinds["shared_secret"] = 12
    if c["measures"]["comfort"] >= 50:
        kinds["quiet_watch"] = 20
    if dial_romance() != "off" and rec_ in ("curious", "warm", "open", "committed") and not c["pc_tracker"]:
        kinds["flirt_talk"] = 18
    sk = _roll(rl, kinds, f"{k} rest scene kind")
    seed_ = _pick(rl, c["checkin"] or ["a quiet, in-character conversation of their own choosing"], f"{k} rest scene seed")
    return {"type": "AFFINITY_REST", "dm_only": True, "offer": {"id": k, "name": c["short"], "scene": sk, "seed": seed_, "bond_kind": "rest_talk" if sk == "flirt_talk" else sk,
            "after": f"run the scene, then `affinity bond {k} {'rest_talk' if sk == 'flirt_talk' else sk}`" + (f"; a flirtation may follow (`affinity advance {k} flirt --situation private`) only if the DM reaches for it" if sk == "flirt_talk" else ""),
            "xp_hint": "if it cost the hero something or taught him something: `xp-ledger log roleplay_beat --note \"...\"`"}}


# ---------------------------------------------------------------- views
def player_view(st):
    """PLAYER-SAFE: whitelisted fields, a vague warmth WORD only. Never numbers, receptiveness, flags, secrets or hidden companions."""
    rows = []
    for cid, c in st["companions"].items():
        if c["hidden"] and not c["tracking"]:
            continue
        if not (c["tracking"] or c["enabled"]):
            continue
        rows.append({"id": cid, "name": c["name"], "short": c["short"], "warmth": warmth_word(c)})
    return rows


def board_line(sid=None):
    """One line for the player board legend (Drive sync shows only this)."""
    try:
        if not gated(sid) or not exists(sid):
            return ""
        st = load(sid, create=False)
        rows = player_view(st) if st else []
        return ("Company: " + "; ".join(f"{r['short']} {r['warmth']}" for r in rows)) if rows else ""
    except Exception:
        return ""


def export_player(st, sid=None):
    p = os.path.join(_scope().scope_dir(sid or _sid()), "affinity_player.json")
    with open(p, "w", encoding="utf8") as fh:
        json.dump({"player_safe": True, "companions": player_view(st), "recent": [x["text"] for x in st.get("player_log", [])[-10:]]}, fh, indent=1, ensure_ascii=False)
    return p


def dm_view(st, cid=None, t=0):
    rows = []
    for k, c in st["companions"].items():
        if cid and k != cid:
            continue
        cm = composite(c)
        rows.append({"id": k, "name": c["name"], "source": c["source"], "enabled": c["enabled"], "tracking": c["tracking"], "hidden": c["hidden"], "pc_tracker": c["pc_tracker"], "traits": c["traits"],
                     "measures": {m: round(v, 1) for m, v in c["measures"].items()}, "mood": mood_word(cm["mood"]), "R": cm["R"], "R_adj": cm["R_adj"], "threshold_shift": c["threshold_shift"],
                     "receptiveness": receptiveness(c, t, cm), "warmth_shown": warmth_word(c), "stage": c["stage"], "levels_done": c["levels_done"], "together": c["together"],
                     "next_level": next_level(c), "next_level_gate_fails": gate_fails(c, next_level(c)) if next_level(c) else [], "cooldowns": c["cooldowns"], "pending_answer": c["pending_answer"],
                     "pending_advance": c["pending_advance"], "wound": c["wound"], "flags": c["flags"], "queue": len(c["queue"]),
                     "open_concerns": {tp: {"level": cn["level"], "ignored": cn["ignored"], "voiced": cn["voiced_t"] is not None} for tp, cn in c["concerns"].items() if not cn["resolved"]},
                     "parts": cm["parts"] if cid else None, "note": c["note"]})
    return rows


def set_flag(st, cid, flag, on=True):
    c = comp(st, cid)
    c["flags"][flag] = bool(on)
    _log(st, "flag", f"{cid}: {flag} {'ON' if on else 'off'}", id=cid)
    return {"id": cid, "flag": flag, "on": bool(on), "blocks_romance": flag in lib()["consent_blockers"]}


def nudge(st, cid, measure, delta=None, to=None, note=""):
    """OWNER nudge (the DM's ruling), logged. delta or absolute value."""
    c = comp(st, cid)
    if measure not in MEASURES:
        raise AffinityError(f"measure: {', '.join(MEASURES)}")
    spec = lib()["measures"][measure]
    before = c["measures"][measure]
    new = _clamp(float(to) if to is not None else before + float(delta or 0), spec["min"], spec["max"])
    c["measures"][measure] = round(new, 2)
    c["anchors"][measure] = round(new, 2)
    _log(st, "owner_nudge", f"{cid}: {measure} {before:.1f} -> {new:.1f}{' - ' + note if note else ''}", id=cid)
    return {"id": cid, "measure": measure, "from": round(before, 2), "to": round(new, 2)}


def relationship(st, cid, action, t=0):
    c = comp(st, cid)
    if action == "end":
        c["together"], c["stage"], c["levels_done"], c["since_t"] = False, "none", [], None
        c["wound"] = round(c["wound"] + 10, 2)
        c["cooldowns"]["advance_until"] = t + 3 * DAY
        _log(st, "relationship", f"{cid}: relationship ended (owner)", id=cid)
        return {"id": cid, "ended": True}
    raise AffinityError("relationship action: end")


def enable(st, cid, on=True):
    c = comp(st, cid)
    if c["pc_tracker"] and on:
        raise AffinityError("a companion is a PC-tracker: cannot be enabled as an autopilot companion")
    c["enabled"], c["tracking"], c["hidden"] = bool(on), bool(on) or c["tracking"], False if on else c["hidden"]
    _log(st, "enable", f"{cid}: {'ENABLED (voices and advances on)' if on else 'disabled'}", id=cid)
    return {"id": cid, "enabled": c["enabled"]}


def sync(st):
    """Read companions.json (read-only): pool candidates become TRACKED once introduced (measures update, warmth shown) and ENABLED once promoted; permanent companions stay enabled.
    The scheduled A/B candidate stays hidden until the narrator has introduced them."""
    out = {"tracking": [], "enabled": []}
    try:
        import companion as CP
        cs = CP.load(create=False)
    except Exception:
        cs = None
    if not cs:
        return dict(out, why="companions.json not found")
    order = CP.STATUSES
    for cid, s in cs.get("state", {}).items():
        if cid not in st["companions"]:
            continue
        c = st["companions"][cid]
        stat = s.get("status", "pool")
        if stat in order and order.index(stat) >= order.index("introduced") and stat not in ("lapsed", "left") and not c["tracking"]:
            c["tracking"], c["hidden"] = True, False
            out["tracking"].append(cid)
        if stat == "companion" and not c["enabled"]:
            c["enabled"], c["tracking"], c["hidden"] = True, True, False
            out["enabled"].append(cid)
    _log(st, "sync", f"sync: tracking {out['tracking']} enabled {out['enabled']}")
    return out


# ---------------------------------------------------------------- hook (cli.emit)
BEAT_COMMANDS = ("check", "say", "read", "turn", "search", "advance-time", "travel", "plan-next")


def on_emit(ctx, command, raw_facts, out=None):
    """READ-ONLY nudge: after a beat command, if anyone is due to speak, attach a short DM-only peek (no dice, no state change). The front agent then runs `affinity due` to commit.
    Skips companions that reactive.py already voiced this beat. Inert unless gated AND affinity.json exists. Never raises."""
    try:
        if not gated() or not exists() or command not in BEAT_COMMANDS or not (out or {}).get("ok", True):
            return
        st = load(create=False)
        if not st or not st["settings"].get("auto_hook", True):
            return
        stt = getattr(ctx, "st", None) or {}
        g = ((stt.get("campaign") or {}).get("game")) or {}
        if not g:
            try:
                g = (ctx.store.load().get("campaign") or {}).get("game") or {}
            except Exception:
                g = {}
        t = int(g.get("t", 0))
        combat = bool((stt.get("encounter") or {}).get("active"))
        skip = [x.get("id") for x in ((out or {}).get("reactive") or {}).get("lines", [])]
        pk = due(st, None, t, skip=skip, peek=True, combat=combat)
        if pk["items"]:
            out["affinity"] = {"type": "AFFINITY_DUE_PEEK", "dm_only": True, "items": [{"id": i["id"], "kind": i["kind"], "topic": i["topic"]} for i in pk["items"]],
                               "next": "run `cli.py affinity due` to get the lines (and commit rate limits)"}
    except Exception:
        pass
