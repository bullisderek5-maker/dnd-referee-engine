#!/usr/bin/env python3.11
"""resonance.py (FB-82, T-09736): WITNESSED-SKILL RESONANCE, PERSONALITY VECTORS, PULL SHARE and the BOND STAMP for 'the demo campaign' (scope demo_harbor ONLY).

Layer 1  resonance: when a qualifying skill check is made and a WITNESS (boarding-party member present in the scene) has a skill modifier that SUPERSEDES the actor's by >= 1
         (d = m_witness - m_actor, clipped at 5), the witness reacts:  delta = 0.6 * d * (outcome - p)   (outcome 1 pass / 0 fail, p = the actor's expected pass chance at that DC).
         If p > 0.5 and the check FAILS: x 1.5^(d-1).  Nat 20 / nat 1: x 1.5.  |delta| <= 3 per event, +/-5 per companion per WORLD DAY (rule units).
         Rule units become points on the EXISTING affinity measures (affinity.shift: affection, plus half of it on respect).  No second score.
Layer 3  personality vectors: 5 axes in [-1,1] (order, mercy, loyalty, faith, bold; the negative pole is chaos, ruthless, self, doubt, careful) per companion (derived from the
         affinity `traits` and `values` unless overridden) and for the PC (slow moving average of his choices).  Stored in <scope dir>/resonance.json beside affinity.json.
Layer 4  share(a, b): derived ON DEMAND, never stored.  pull_i = B_i^3 * C_i (B = bond to the hero 0..1, C = (1+compat to the hero)/2).  45-55 neutral/honest pairing, 55-80 solid,
         80-95 grievance, 95+ crisis.  DM-ONLY.
Director  `director_items()`: advisory items for `director-status --dm` (a 95-5 crisis is TOP priority; even pairings surface more; romantic interest voiced on strong affinity + even pairing;
         overlapping suitors flag a conflict).  No orientation gate.  Crises never auto-kill or auto-remove anyone.
Strip    `bond_stamp()`: 'Bond: <companion> F^ . <companion> W= . ...' one letter per MET main companion (H C N W F L) plus an arrow for the last movement.  Table setting `bond_strip` (default off).
Inert unless the scope is demo_harbor AND affinity.json exists.  Never raises into a command.
"""
import os, sys, json, glob, math, random, time

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
FILE = "resonance.json"
DAY = 86400
K = 0.6
D_CLIP = 5
EVENT_CAP = 3.0                 # rule units per event
DAY_CAP = 5.0                   # rule units per companion per world day
NAT_MULT = 1.5
FAIL_BASE = 1.5
# CALIBRATION (see FEEDBACK_LOG FB-82): rule units -> affection points.  The bond stamp step is ~25 warmth-score points; skills alone should move a companion about one
# step per two to three sessions (~20 qualifying checks a session).  Chosen with sim_resonance.py --calibrate.
POINTS_PER_UNIT = 12.0
RESPECT_SHARE = 0.5
QUALIFYING = ("persuasion", "deception", "intimidation", "insight", "animal_handling", "nature", "medicine", "survival", "athletics", "stealth", "arcana", "history",
              "religion", "perception", "investigation")
AXES = ("order", "mercy", "loyalty", "faith", "bold")
INTIMACY = "intimacy"            # the 6th axis (FB-83): -1 exclusive .. 0 open .. +1 adventurous (multiple partners, group scenes); not part of the 5-axis compatibility dot product
AXES6 = AXES + (INTIMACY,)
OWNER_DEFAULTS = {}      # per-companion owner-agenda intimacy defaults; set via `affinity vector <id> intimacy <x> --owner`
INTIMACY_TRAITS = {"flirtatious": 0.3, "playful": 0.15, "bold": 0.1, "romantic": -0.1, "guarded": -0.2, "devout": -0.2, "reserved": -0.2, "earnest": -0.15, "protective": -0.1, "proud": -0.1, "stoic": -0.1}
ATTITUDES = {"warm": 0.5, "neutral": 0.0, "wary": -0.5, "prejudiced": -1.0}     # rule units per unit intensity
FICTIONAL_PEOPLES = ("human", "elf", "sea_elf", "high_elf", "wood_elf", "drow", "half_elf", "dwarf", "halfling", "gnome", "orc", "half_orc", "goblin", "hobgoblin", "bugbear", "kobold",
                     "tiefling", "aasimar", "genasi", "dragonborn", "goliath", "firbolg", "tabaxi", "kenku", "triton", "merfolk", "lizardfolk", "giant", "fey", "harengon", "satyr", "centaur",
                     "yuan_ti", "githyanki", "changeling", "shifter", "warforged", "minotaur", "locathah", "sahuagin")
SPECIES_SHARE_WEIGHT = 0.10      # bound on how much species attitude tilts a pairing pull
STYLE_SHARE_WEIGHT = 0.40        # a more exclusive companion pulls harder against a more open one
AXIS_POLES = {"order": ("order", "chaos"), "mercy": ("mercy", "ruthless"), "loyalty": ("loyalty", "self"), "faith": ("faith", "doubt"), "bold": ("bold", "careful"), "intimacy": ("adventurous", "exclusive")}
# personality axis <- weighted affinity value axes (values are -3..+3)
AXIS_FROM_VALUES = {
    "order": {"authority": 1.0, "justice": 0.5, "freedom": -0.7, "risk": -0.2, "order": 1.0},
    "mercy": {"mercy": 1.0, "violence": -0.6, "pragmatism": -0.3, "crew_welfare": 0.3, "kindness": 0.5, "cruelty": -0.5},
    "loyalty": {"loyalty": 1.0, "crew_welfare": 0.6, "wealth": -0.5, "freedom": -0.3, "family": 0.4, "sacrifice": 0.4, "greed": -0.3, "generosity": 0.2},
    "faith": {"faith_sea": 1.0, "honor_dead": 0.6, "curiosity": -0.1, "pragmatism": -0.3},
    "bold": {"risk": 1.0, "violence": 0.3, "revelry": 0.3, "curiosity": 0.2, "danger": 0.6},
}
TRAIT_NUDGE = {   # added after the values projection (+/-0.25 max each)
    "bold": {"bold": 0.25}, "anxious": {"bold": -0.25}, "reserved": {"bold": -0.1}, "guarded": {"bold": -0.1, "loyalty": -0.05}, "proud": {"order": 0.05},
    "devout": {"faith": 0.2}, "pragmatic": {"faith": -0.1, "mercy": -0.1}, "warm_hearted": {"mercy": 0.15, "loyalty": 0.1}, "protective": {"loyalty": 0.15},
    "playful": {"order": -0.1, "bold": 0.1}, "romantic": {"loyalty": 0.05}, "stoic": {"bold": 0.05}, "earnest": {"order": 0.1}, "solitary": {"loyalty": -0.15},
    "flirtatious": {"bold": 0.1}, "wry": {"faith": -0.05},
}
PC_ALPHA = 0.06                 # slow moving average weight per logged choice
PC_START = {"order": 0.3, "mercy": -0.2, "loyalty": 0.0, "faith": 0.0, "bold": 0.1}      # neutral-ish default personality vector; the running average takes over
BANDS = ((45, 55, "neutral"), (55, 80, "solid"), (80, 95, "grievance"), (95, 101, "crisis"))
STAMP = ((-70, "H"), (-40, "C"), (10, "N"), (50, "W"), (70, "F"), (1e9, "L"))
STAMP_WORD = {"H": "hostile", "C": "cold", "N": "neutral", "W": "warm", "F": "fond", "L": "devoted"}
STRONG_AFFINITY = 40.0
MAIN_SOURCES = ("permanent", "pc", "pool")
DEFAULT_ACTIVE = ()      # which companions start active; EVERYONE ELSE is dormant (FB-84) until `affinity enable <id>`
SEED_PATH = os.path.join(ENGINE_DIR, "packs", "demo_harbor", "_dm_only", "resonance_seed.json")
POOL_V2_DIR = os.path.join(ENGINE_DIR, "packs", "demo_harbor", "_dm_only", "companion_pool_v2")


def _dm_dir():
    """A7: the primary campaign reads its pack's _dm_only seed files; any other campaign reads its OWN scope's _dm_only folder (same rule as affinity.py), so the primary seed never leaks."""
    try:
        import scope
        a = scope.active()
        if a and a != "demo_harbor":
            return os.path.join(scope.scope_dir(a), "_dm_only")
    except Exception:
        pass
    return os.path.dirname(SEED_PATH)


def seed_path():
    d = _dm_dir()
    return SEED_PATH if d == os.path.dirname(SEED_PATH) else os.path.join(d, "resonance_seed.json")


def pool_dir():
    d = _dm_dir()
    return POOL_V2_DIR if d == os.path.dirname(SEED_PATH) else os.path.join(d, "companion_pool_v2")


# ---------------------------------------------------------------- files
def _AF():
    import affinity
    return affinity


def gated(sid=None):
    try:
        return _AF().gated(sid)
    except Exception:
        return False


def path(sid=None):
    return os.path.join(os.path.dirname(_AF().path(sid)), FILE)


def active(sid=None):
    """True when the scope is the primary campaign AND affinity.json exists (otherwise everything here is a no-op)."""
    try:
        return gated(sid) and _AF().exists(sid)
    except Exception:
        return False


def _fresh():
    return {"schema": 1, "dm_only": True, "daily": {}, "vectors": {}, "active": {}, "conference": {}, "owner": {}, "species": {}, "grievances": {}, "pc": {"vec": dict(PC_START), "n": 0}, "stamp": {}, "log": []}


def load(sid=None):
    try:
        with open(path(sid), encoding="utf8") as fh:
            st = json.load(fh)
        for k, v in _fresh().items():
            st.setdefault(k, v)
        return st
    except Exception:
        return _fresh()


def save(st, sid=None):
    p = path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def _log(st, kind, text, **kw):
    st.setdefault("log", []).append(dict({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": text}, **kw))
    del st["log"][:-300]


# ---------------------------------------------------------------- sheets (read-only)
_SHEETS = {}
ALIAS = {}


def _sheet_path(cid, name=""):
    base = os.path.join(ENGINE_DIR, "pcs")
    keys = [ALIAS.get(cid, cid), cid, (name or "").split()[0].lower().strip("'\"") if name else ""]
    try:
        import scope
        _here = scope.active() or "demo_harbor"
    except Exception:
        _here = "demo_harbor"
    for sub in (f"campaign_sheets/{_here}", f"campaign_sheets/{_here}/companions", "campaign_sheets/demo_harbor", "companions_draft", ""):
        for k in [x for x in keys if x]:
            hits = sorted(glob.glob(os.path.join(base, sub, f"{k}*_l*.json")), key=lambda p: (len(p), p))
            hits = [h for h in hits if ".bak" not in h]
            if hits:
                return sorted(hits)[-1]
    return None


def sheet_skills(cid, name=""):
    """{skill: total modifier} from the companion's sheet (read-only), {} if none."""
    key = (cid, name)
    if key in _SHEETS:
        return _SHEETS[key]
    out = {}
    p = _sheet_path(cid, name)
    if p:
        try:
            with open(p, encoding="utf8") as fh:
                d = json.load(fh)
            sk = d.get("skills")
            if isinstance(sk, dict):
                out = {k: int(v) for k, v in sk.items()}
        except Exception:
            out = {}
    _SHEETS[key] = out
    return out


# ---------------------------------------------------------------- the rule (pure)
def expected_pass(mod, dc, adv=None):
    """The actor's chance to meet `dc` on d20 + mod (no auto nat-20/1 on checks)."""
    p = max(0.0, min(1.0, (21 - (dc - mod)) / 20.0))
    if adv == "adv":
        p = 1 - (1 - p) ** 2
    elif adv == "dis":
        p = p ** 2
    return p


def event_delta(m_w, m_a, dc, success, natural=None, actor_total_mod=None, adv=None):
    """Rule units for ONE witness, or 0.0.  m_w / m_a are the sheet skill modifiers; actor_total_mod (default m_a) is what the actor actually rolled with."""
    d = min(D_CLIP, int(m_w) - int(m_a))
    if d < 1 or dc is None or success is None:
        return 0.0
    p = expected_pass(m_a if actor_total_mod is None else actor_total_mod, dc, adv)
    outcome = 1.0 if success else 0.0
    delta = K * d * (outcome - p)
    if p > 0.5 and not success:
        delta *= FAIL_BASE ** (d - 1)
    if natural in (1, 20):
        delta *= NAT_MULT
    return max(-EVENT_CAP, min(EVENT_CAP, delta))


def _cap_day(rs, cid, day, delta):
    """Per companion per world day: running sum within +/-DAY_CAP.  Returns the delta actually allowed."""
    rec = rs["daily"].get(cid)
    if not rec or rec.get("day") != day:
        rec = rs["daily"][cid] = {"day": day, "sum": 0.0}
    new = max(-DAY_CAP, min(DAY_CAP, rec["sum"] + delta))
    allowed = new - rec["sum"]
    rec["sum"] = round(new, 4)
    return allowed


def is_qualifying(skill):
    return (skill or "").lower().replace(" ", "_") in QUALIFYING


# ---------------------------------------------------------------- witnesses
def _canon_actor(who):
    try:
        import party as PT
        w = PT.canon(who)
        return PT.SYS_ID.get(w, w)
    except Exception:
        return (who or "").lower()


def witnesses_present(sid=None):
    """Affinity companion ids of boarding-party members (active slots and tag-alongs, never camp) present in the POV scene.  Empty when there is no party file."""
    try:
        import party as PT, pov as PV
        if not PT.exists(sid):
            return []
        pst = PT.load(sid, create=False)
        if not pst:
            return []
        here = set(PV.present_ids(pst))
        ids = [i for i in PT.active_ids(pst) + PT.follower_ids(pst) if i in here]
        return [pst["members"][i].get("sys_id") or PT.SYS_ID.get(i, i) for i in ids]
    except Exception:
        return []


def witness_pool(sid=None):
    """The party witnesses that are also tracked affinity companions."""
    return witnesses_present(sid)


# ---------------------------------------------------------------- applying (feeds affinity.py)
def apply_event(afst, rs, cid, delta, day, why=""):
    """Cap per day, convert to points and feed the existing affinity measures.  Returns {rule_units, points} or None when nothing moved."""
    AF = _AF()
    c = afst["companions"].get(cid)
    if not c or not is_active(rs, cid):
        return None
    allowed = _cap_day(rs, cid, day, delta)
    if abs(allowed) < 1e-9:
        return None
    pts = allowed * POINTS_PER_UNIT
    a = AF.shift(c, "affection", pts)
    r = AF.shift(c, "respect", pts * RESPECT_SHARE)
    _log(rs, "resonance", f"{cid}: {allowed:+.2f} units ({why})", id=cid)
    return {"id": cid, "rule_units": round(allowed, 3), "affection": a, "respect": r}


def process_check(afst, rs, fact, day, witnesses=None, sid=None):
    """One check fact -> witness reactions.  Mutates afst/rs (caller saves).  Returns the list of applied events."""
    out = []
    if not isinstance(fact, dict) or fact.get("type") not in ("check", "CHECK"):
        return out
    skill = (fact.get("skill") or "").lower().replace(" ", "_")
    if not is_qualifying(skill) or fact.get("dc") is None or fact.get("success") is None or fact.get("skill_mod") is None:
        return out
    actor = _canon_actor(fact.get("who"))
    m_a = int(fact["skill_mod"])
    tot = fact.get("modifier_total")
    wit = witness_pool(sid) if witnesses is None else [w for w in witnesses]
    for cid in wit:
        cid = _canon_actor(cid)
        c = afst["companions"].get(cid)
        if cid == actor or not c or not is_active(rs, cid) or not (c.get("tracking") or c.get("enabled")) or c.get("hidden"):
            continue
        m_w = sheet_skills(cid, c.get("name", "")).get(skill)
        if m_w is None:
            continue
        dl = event_delta(m_w, m_a, fact["dc"], bool(fact["success"]), fact.get("natural"), actor_total_mod=tot if tot is not None else m_a, adv=fact.get("advantage"))
        if dl:
            ev = apply_event(afst, rs, cid, dl, day, f"{actor} {skill} DC{fact['dc']} {'pass' if fact['success'] else 'fail'}; witness {m_w:+d} vs {m_a:+d}")
            if ev:
                out.append(dict(ev, skill=skill, witness_mod=m_w, actor_mod=m_a))
    return out


def on_emit(ctx, command, raw_facts, out=None):
    """cli.emit hook: after a `check` result.  No-op unless gated AND affinity.json exists.  Never raises.  Writes affinity.json/resonance.json only when a witness reacted."""
    try:
        if command != "check" or not active() or not (out or {}).get("ok", True):
            return
        facts = [f for f in (raw_facts or []) if isinstance(f, dict) and f.get("type") in ("check", "CHECK") and is_qualifying(f.get("skill"))]
        if not facts:
            return
        stt = getattr(ctx, "st", None) or {}
        g = ((stt.get("campaign") or {}).get("game")) or {}
        if not g:
            try:
                g = (ctx.store.load().get("campaign") or {}).get("game") or {}
            except Exception:
                g = {}
        day = int(g.get("t", 0) // DAY)
        AF = _AF()
        afst = AF.load(create=False)
        if not afst:
            return
        rs = load()
        evs = []
        for f in facts:
            evs += process_check(afst, rs, f, day)
        if evs:
            AF.save(afst)
            save(rs)
            out["resonance"] = {"type": "RESONANCE", "dm_only": True, "events": [{"id": e["id"], "skill": e["skill"], "units": e["rule_units"]} for e in evs]}
    except Exception:
        pass


# ---------------------------------------------------------------- personality vectors
def _clamp(v, lo=-1.0, hi=1.0):
    return max(lo, min(hi, v))


def derive_vector(c):
    """Default vector from the companion's affinity `values` (-3..+3) and `traits`."""
    vals = c.get("values", {})
    vec = {}
    for ax, wts in AXIS_FROM_VALUES.items():
        present = {k: w for k, w in wts.items() if k in vals}          # the 8 v2-roster arrivals use a slightly different value vocabulary
        denom = 3.0 * sum(abs(w) for w in present.values())
        vec[ax] = sum(vals[k] * w for k, w in present.items()) / denom * 1.6 if denom else 0.0
    for t in c.get("traits", []):
        for ax, d in TRAIT_NUDGE.get(t, {}).items():
            vec[ax] += d
    out = {ax: round(_clamp(v), 3) for ax, v in vec.items()}
    out[INTIMACY] = round(_clamp(sum(INTIMACY_TRAITS.get(t, 0.0) for t in c.get("traits", [])) - 0.05 * max(0, vals.get("loyalty", 0))), 3)
    return out


# ---------------------------------------------------------------- dormant roster (FB-84)
def is_active(rs, cid):
    """Resonance math, shares, director items and the stamp apply ONLY to active companions.  Default: the current campaign cast; everyone else is dormant."""
    a = (rs.get("active") or {})
    return bool(a[cid]) if cid in a else cid in DEFAULT_ACTIVE


def roster_map(afst=None):
    """DM-ONLY pre-map source for EVERY companion (affinity seed, v2 pool arrivals, crew): {id: {name, short, traits, values, species_tags, source}}.  Read-only."""
    out = {}
    if afst:
        for cid, c in afst["companions"].items():
            if c.get("source") in ("crew",):
                continue
            out[cid] = {"name": c.get("name", cid), "short": c.get("short", cid), "traits": list(c.get("traits", [])), "values": dict(c.get("values", {})), "source": c.get("source"),
                        "species_tags": species_of(cid, c.get("name", ""))}
    try:
        import importlib.util
        sp = importlib.util.spec_from_file_location("pool_v2_data_rz", os.path.join(pool_dir(), "pool_v2_data.py"))
        mod = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(mod)
        for n in getattr(mod, "NEW", []):
            out.setdefault(n["id"], {"name": n["name"], "short": n.get("short", n["id"]), "traits": list(n.get("traits", [])), "values": dict(n.get("values", {})), "source": "pool_v2",
                                     "species_tags": normalize_species(n.get("species", ""))})
    except Exception:
        pass
    return out


def premap(afst, rs):
    """Fill the vectors and species attitudes for EVERY roster member (stored in resonance.json; no companion is activated).  Idempotent, never overwrites explicit entries."""
    roster = roster_map(afst)
    try:
        with open(seed_path(), encoding="utf8") as fh:
            seed = json.load(fh).get("species_attitudes", {})
    except Exception:
        seed = {}
    n_v = n_s = 0
    for cid, r in roster.items():
        if cid not in rs["vectors"]:
            v = derive_vector(r)
            rs["vectors"][cid] = v
            n_v += 1
        for sp, (att, inten, why) in (seed.get(cid) or {}).items():
            if sp not in (rs.get("species", {}).get(cid) or {}):
                set_species_attitude(rs, cid, sp, att, inten, why)
                n_s += 1
    return {"roster": len(roster), "vectors_added": n_v, "species_added": n_s, "dormant": [c for c in roster if not is_active(rs, c)]}


def activation_blockers(rs, cid, afst, conference_held=False, companion_status=None):
    """Why `affinity enable <id>` must wait.  Join conference rule (FB-72): a NEW companion is switched on only after the buildout conference (the DM decides) and once introduced."""
    bl = []
    if cid in DEFAULT_ACTIVE:
        return bl
    if cid not in afst["companions"]:
        bl.append(f"{cid} has no affinity entry yet (add it to affinity_seed.json when the story incorporates them)")
    if companion_status in ("pool", "drawn", "scheduled"):
        bl.append("not introduced in the story yet")
    if not (conference_held or (rs.get("conference") or {}).get(cid)):
        bl.append("join conference not held (FB-72): hold the buildout conference (sensible / weird / extreme), the DM decides, then re-run with --conference-held")
    return bl


def companion_status(cid):
    """Pool status from companions.json (read-only), or None."""
    try:
        import companion as CP
        cs = CP.load(create=False)
        return ((cs or {}).get("state", {}).get(cid) or {}).get("status")
    except Exception:
        return None


def set_active(rs, cid, on=True, conference_held=False):
    rs.setdefault("active", {})[cid] = bool(on)
    if conference_held:
        rs.setdefault("conference", {})[cid] = True
    _log(rs, "active", f"{cid}: resonance {'ACTIVE' if on else 'dormant'}", id=cid)
    return {"id": cid, "active": bool(on)}


def vector_of(afst, rs, cid):
    """Stored override, else derived.  cid 'pc'/'pc' -> the PC's moving average."""
    if cid in ("pc", "pc", "player"):
        v = dict(rs["pc"]["vec"])
        v.setdefault(INTIMACY, 0.0)
        return v
    if cid in afst["companions"]:
        base = derive_vector(afst["companions"][cid])
    else:                                                        # roster member without an affinity entry yet (v2 arrivals, crew)
        r = roster_map(afst).get(cid)
        base = derive_vector(r) if r else {ax: 0.0 for ax in AXES6}
    base.update(OWNER_DEFAULTS.get(cid, {}))
    ov = rs["vectors"].get(cid)
    if ov:
        base.update({ax: float(ov[ax]) for ax in AXES6 if ax in ov})
    base.update({ax: float(v) for ax, v in (rs.get("owner", {}).get(cid) or {}).items() if ax in AXES6})      # the OWNER'S override always wins
    return base


def ensure_vectors(afst, rs):
    """Persist the derived default for every companion that has none (beside the affinity data)."""
    n = 0
    for cid, c in afst["companions"].items():
        if cid not in rs["vectors"]:
            rs["vectors"][cid] = derive_vector(c)
            n += 1
    return n


def set_vector(rs, cid, axis, value, owner=False):
    """owner=True writes the owner-override field (e.g. the owner for a PC-tracker companion), which beats the derived and stored values."""
    if axis not in AXES6:
        raise ValueError(f"axis: {', '.join(AXES6)}")
    if owner and cid not in ("pc", "pc"):
        v = rs.setdefault("owner", {}).setdefault(cid, {})
    else:
        v = rs["vectors"].setdefault(cid, {}) if cid not in ("pc", "pc") else rs["pc"]["vec"]
    v[axis] = round(_clamp(float(value)), 3)
    return v


def values_to_vector(weights_by_value_axis):
    """Project a decision's value-axis weights (affinity tag magnitudes) onto the 5 personality axes (clamped to [-1,1])."""
    out = {}
    for ax, wts in AXIS_FROM_VALUES.items():
        denom = sum(abs(w) for w in wts.values()) or 1.0
        out[ax] = _clamp(sum(weights_by_value_axis.get(k, 0.0) * w for k, w in wts.items()) / denom / 2.0)
    return out


def pc_drift(rs, decision):
    """Slow moving average of the PC's vector from one logged decision (affinity.decide record).  Only the axes the choice touches move."""
    import affinity as AF
    wv = {}
    for tname, tw in (decision.get("tags") or {}).items():
        try:
            ax, _un, self_only = AF.tag_axes(tname)
        except Exception:
            continue
        for a, mag in ax.items():
            wv[a] = wv.get(a, 0.0) + mag * tw * float(decision.get("weight", 1.0) or 1.0)
    if not wv:
        return None
    proj = values_to_vector(wv)
    vec = rs["pc"]["vec"]
    for ax in AXES:
        if abs(proj[ax]) > 1e-9:
            vec[ax] = round(_clamp(vec[ax] * (1 - PC_ALPHA) + _clamp(proj[ax] * 2.0) * PC_ALPHA), 4)
    rs["pc"]["n"] = rs["pc"].get("n", 0) + 1
    return dict(vec)


def compat(v1, v2):
    return sum(v1[a] * v2[a] for a in AXES) / len(AXES) * 1.0


# ---------------------------------------------------------------- bond score and the stamp
def bond_score(c):
    """The warmth score (affinity.warmth_word's own input; -100..100ish)."""
    M = c["measures"]
    return 0.5 * M["affection"] + 0.3 * M["trust"] + 0.2 * (M["comfort"] * 2 - 100)


def stamp_letter(score):
    for hi, ch in STAMP:
        if score < hi:
            return ch
    return "L"


def is_met_main(c):
    """MET main companion: tracked or enabled, not hidden, a permanent / PC / pool companion (never crew, never the hidden roster)."""
    return bool((c.get("tracking") or c.get("enabled")) and not c.get("hidden") and c.get("source") in MAIN_SOURCES)


def met_ids(afst, rs=None):
    rs = rs if rs is not None else load()
    return [cid for cid, c in afst["companions"].items() if is_met_main(c) and is_active(rs, cid)]


def bond_stamp(afst=None, rs=None, update=True):
    """'Bond: <companion> F^ . <companion> W= ...' or ''.  The arrow is the LAST movement (persisted, so it stays until the next movement)."""
    afst = afst or _AF().load(create=False)
    if not afst:
        return ""
    rs = rs if rs is not None else load()
    parts, dirty = [], False
    for cid in met_ids(afst, rs):
        c = afst["companions"][cid]
        sc = bond_score(c)
        rec = rs["stamp"].get(cid)
        if rec is None:
            rec = rs["stamp"][cid] = {"score": round(sc, 2), "arrow": "="}
            dirty = True
        elif abs(sc - rec["score"]) >= 0.75:
            rec["arrow"] = "^" if sc > rec["score"] else "v"
            rec["score"] = round(sc, 2)
            dirty = True
        arrow = {"^": "^", "v": "v", "=": "="}[rec.get("arrow", "=")]
        parts.append(f"{c['short']} {stamp_letter(sc)}{arrow}")
    if dirty and update:
        save(rs)
    return ("Bond: " + " · ".join(parts)) if parts else ""


def strip_enabled():
    try:
        import settings
        return str(settings.get("bond_strip")).lower() == "on"
    except Exception:
        return False


def strip_line():
    """For cli.emit: '' unless the switch is on, the scope is sea and affinity.json exists."""
    try:
        if not strip_enabled() or not active():
            return ""
        return bond_stamp()
    except Exception:
        return ""


# ---------------------------------------------------------------- pairing share (derived)
def normalize_species(raw):
    """'Sea Elf (legacy, Medium)' -> ['sea_elf', 'elf']  (most specific first). Fictional peoples only."""
    t = (raw or "").lower().split("(")[0].strip().replace("-", " ")
    key = "_".join(t.split())
    out = [key] if key else []
    last = t.split()[-1] if t.split() else ""
    if last and last != key:
        out.append(last)
    return out


def species_of(cid, name=""):
    p = _sheet_path(cid, name)
    try:
        with open(p, encoding="utf8") as fh:
            return normalize_species(json.load(fh).get("species", ""))
    except Exception:
        return []


def set_species_attitude(rs, cid, species, attitude, intensity=1.0, reason=""):
    sp = "_".join(str(species).lower().replace("-", " ").split())
    if sp not in FICTIONAL_PEOPLES:
        raise ValueError(f"species {species!r} is not an in-world people; allowed: {', '.join(FICTIONAL_PEOPLES)} (fictional peoples only)")
    if attitude not in ATTITUDES:
        raise ValueError(f"attitude: {', '.join(ATTITUDES)}")
    rec = {"attitude": attitude, "intensity": round(max(0.5, min(1.5, float(intensity))), 2), "reason": str(reason)[:160]}
    rs.setdefault("species", {}).setdefault(cid, {})[sp] = rec
    return rec


def attitude_toward(rs, cid, species_tags):
    """The companion's attitude record toward a person of these species tags, or None."""
    m = (rs.get("species") or {}).get(cid) or {}
    for t in species_tags or []:
        if t in m:
            return dict(m[t], species=t)
    return None


def attitude_value(rec):
    return 0.0 if not rec else ATTITUDES[rec["attitude"]] * rec.get("intensity", 1.0)


def species_event(afst, rs, cid, species_tags, kind, day):
    """Flirting with or pairing with a person of `species_tags` (kind 'flirt' | 'pair') is a SMALL event for companion `cid`: negative if they dislike the people, positive if warm."""
    rec = attitude_toward(rs, cid, species_tags)
    if not rec or rec["attitude"] == "neutral" or not is_active(rs, cid):
        return None
    units = attitude_value(rec) * (1.0 if kind == "pair" else 0.6)
    ev = apply_event(afst, rs, cid, units, day, f"species: {kind} with {rec['species']} ({rec['attitude']}: {rec['reason'][:60]})")
    return dict(ev or {"id": cid, "rule_units": 0.0}, species=rec["species"], attitude=rec["attitude"], reason=rec["reason"])


def style_mismatch(afst, rs, a, b):
    return abs(vector_of(afst, rs, a)[INTIMACY] - vector_of(afst, rs, b)[INTIMACY])


def _pull(afst, rs, cid, other=None):
    AF = _AF()
    c = afst["companions"][cid]
    b = max(0.02, min(1.0, (bond_score(c) + 100.0) / 200.0))
    try:
        b *= 1.0 + 0.05 * AF.mood_value(c)
    except Exception:
        pass
    cp = _clamp((1.0 + compat(vector_of(afst, rs, cid), vector_of(afst, rs, "pc"))) / 2.0, 0.1, 1.0)
    pull = (min(1.0, b) ** 3) * cp
    if other:                                    # FB-83: style mismatch (the more exclusive one pulls harder) and species attitude toward the other's people
        sd = vector_of(afst, rs, other)[INTIMACY] - vector_of(afst, rs, cid)[INTIMACY]
        pull *= 1.0 + STYLE_SHARE_WEIGHT * max(0.0, sd) / 2.0
        oc = afst["companions"][other]
        pull *= 1.0 + SPECIES_SHARE_WEIGHT * _clamp(attitude_value(attitude_toward(rs, cid, species_of(other, oc.get("name", "")))), -1.0, 1.0)
    return max(1e-6, pull)


def share(afst, rs, a, b):
    """Tug-of-war share of `a` against `b` (0..100) plus band.  Computed on demand, never stored."""
    a, b = a.lower(), b.lower()
    for x in (a, b):
        if x not in afst["companions"]:
            raise KeyError(f"unknown companion {x!r}")
        if not is_active(rs, x):
            raise KeyError(f"{x} is dormant (not in the campaign yet): no relationship math is applied until `affinity enable {x}`")
    pa, pb = _pull(afst, rs, a, b), _pull(afst, rs, b, a)
    s = 100.0 * pa / (pa + pb)
    dom = max(s, 100.0 - s)
    band = next(name for lo, hi, name in BANDS if lo <= dom < hi) if dom >= 45 else "neutral"
    return {"a": a, "b": b, "share_a": round(s, 1), "share_b": round(100 - s, 1), "dominance": round(dom, 1), "band": band,
            "leader": a if s >= 50 else b, "style_mismatch": round(style_mismatch(afst, rs, a, b), 2), "pull": {a: round(pa, 5), b: round(pb, 5)}}


def pairings(afst, rs, ids=None):
    ids = [i for i in (ids if ids is not None else met_ids(afst, rs)) if is_active(rs, i)]
    return [share(afst, rs, ids[i], ids[j]) for i in range(len(ids)) for j in range(i + 1, len(ids))]


# ---------------------------------------------------------------- the director hook (advisory, DM-only)
def director_items(afst=None, rs=None):
    """Advisory beats for `director-status --dm`.  Never resolves anything: crises never auto-kill or auto-remove anyone."""
    afst = afst or _AF().load(create=False)
    if not afst:
        return []
    rs = rs if rs is not None else load()
    ids = met_ids(afst, rs)
    items = []
    prs = pairings(afst, rs, ids)
    for p in prs:
        names = [afst["companions"][p["a"]]["short"], afst["companions"][p["b"]]["short"]]
        base = {"ids": [p["a"], p["b"]], "share": f"{p['share_a']}-{p['share_b']}", "dm_only": True}
        if p["band"] == "crisis":
            items.append(dict(base, kind="pairing_crisis", priority="top",
                              text=f"{names[0]} / {names[1]} is a {p['share_a']:.0f}-{p['share_b']:.0f} CRISIS: the director MUST schedule a contextual scene wherever the party is, and the player engages. Rivalry, rupture, a confrontation; violence or a break ONLY if the DM or player chooses. Never auto-kills or auto-removes anyone."))
        elif p["band"] == "neutral":
            both_warm = all(bond_score(afst["companions"][x]) >= 15 for x in (p["a"], p["b"]))
            items.append(dict(base, kind="pairing_even", priority="high",
                              text=f"{names[0]} and {names[1]} are an even {p['share_a']:.0f}-{p['share_b']:.0f} pairing" + (" and warm friends" if both_warm else "") + ": give their scenes more room (banter, a shared watch, a quiet talk)."))
        elif p["band"] == "grievance":
            items.append(dict(base, kind="pairing_grievance", priority="medium", text=f"{names[0]} / {names[1]} {p['share_a']:.0f}-{p['share_b']:.0f}: grievance flavor, a pointed remark or sulk; no scene required."))
        else:
            items.append(dict(base, kind="pairing_hint", priority="soft", text=f"{names[0]} / {names[1]} {p['share_a']:.0f}-{p['share_b']:.0f}: solid; at most a soft hint in passing."))
    # romantic interest: strong affinity + an even pairing (or nobody else met to contest). NO orientation or preference gate.
    ready = []
    try:
        dial = _AF().dial_romance()
    except Exception:
        dial = "standard"
    if dial != "off":
        for cid in ids:
            c = afst["companions"][cid]
            if bond_score(c) < STRONG_AFFINITY:
                continue
            mine = [p for p in prs if cid in (p["a"], p["b"])]
            if (not mine) or any(p["band"] == "neutral" for p in mine):
                ready.append(cid)
                items.append({"kind": "romance_ready", "priority": "high", "ids": [cid], "dm_only": True,
                              "owner_decides": bool(c.get("pc_tracker")),
                              "text": f"{c['short']} is ready to voice romantic interest (strong affinity" + (" and an even pairing" if mine else "") + "). The player dictates what happens; adults-only table, fade to black." +
                                      (" a PC-tracker companion: only the owner decides." if c.get("pc_tracker") else "")})
        if len(ready) > 1:
            excl = [x for x in ready if vector_of(afst, rs, x)[INTIMACY] <= -0.3]
            items.append({"kind": "suitor_conflict", "priority": "high", "ids": ready, "exclusive_suitors": excl, "dm_only": True,
                          "text": "Overlapping suitors (" + ", ".join(afst["companions"][x]["short"] for x in ready) + "): they want the same thing at once; " +
                                  ("two or more are EXCLUSIVE, so this is a rivalry conflict" if len(excl) > 1 else "open companions may simply share") +
                                  " (rivalry, jealousy, the double-dump). No one is removed automatically."})
    pt = partners(afst, rs)
    if len(pt) > 1:
        for cid in pt:
            for other in pt:
                if other == cid or rs["grievances"].get(f"{cid}>{other}"):
                    continue
                sz, v = grievance_size(afst, rs, cid), vector_of(afst, rs, cid)[INTIMACY]
                sh = afst["companions"][cid]["short"]
                if sz > 0:
                    items.append({"kind": "second_partner_grievance", "priority": "high", "ids": [cid, other], "size": sz, "dm_only": True,
                                  "text": f"{sh} is exclusive and bonded (size {sz}); when they learn of {afst['companions'][other]['short']} a grievance lands (`affinity second-partner {cid} {other}`)."})
                elif v > 0.2:
                    items.append({"kind": "push_to_join", "priority": "medium", "ids": [cid, other], "dm_only": True,
                                  "text": f"{sh} is open/adventurous: no grievance over {afst['companions'][other]['short']}, and may push to join in (fade to black)."})
    order = {"top": 0, "high": 1, "medium": 2, "soft": 3}
    items.sort(key=lambda i: order.get(i["priority"], 9))
    return items


def director_hook():
    """Guarded entry for cli_v2.cmd_director: [] unless gated and affinity.json exists."""
    try:
        if not active():
            return []
        return director_items()
    except Exception:
        return []


# ---------------------------------------------------------------- manual witness command (camp conversations, `companion watch --text`)
def manual_witness(afst, rs, skill, dc, success, actor_mod, witnesses, day, natural=None, actor="pc"):
    """Same rule for a check the narrator reports by hand (e.g. a told story at camp after `companion watch --text`).  Camp companions only react this way."""
    fact = {"type": "check", "who": actor, "skill": skill, "dc": dc, "success": bool(success), "skill_mod": actor_mod, "modifier_total": actor_mod, "natural": natural}
    return process_check(afst, rs, fact, day, witnesses=witnesses)


# ---------------------------------------------------------------- views
# ---------------------------------------------------------------- second partner: grievance (FB-83)
def partners(afst, rs=None):
    """Active companions currently 'together' with the hero."""
    rs = rs if rs is not None else load()
    return [cid for cid, c in afst["companions"].items() if c.get("together") and is_active(rs, cid)]


def grievance_size(afst, rs, cid):
    """0..1: how exclusive (intimacy < 0) times how bonded (warmth score 0..100)."""
    c = afst["companions"][cid]
    excl = max(0.0, -vector_of(afst, rs, cid)[INTIMACY])
    return round(excl * _clamp(bond_score(c) / 100.0, 0.0, 1.0), 3) if excl else 0.0


def second_partner_event(afst, rs, cid, other, t=0):
    """`cid` LEARNS the hero has another partner (`other`).  Exclusive + bonded -> a grievance (affection/trust/comfort drop, a wound); open or adventurous -> nothing, and they may push to join.
    Applied once per (cid, other)."""
    AF = _AF()
    c = afst["companions"][cid]
    if not is_active(rs, cid):
        return {"id": cid, "applied": False, "why": "dormant"}
    key = f"{cid}>{other}"
    if rs["grievances"].get(key):
        return {"id": cid, "applied": False, "why": "already learned"}
    v = vector_of(afst, rs, cid)[INTIMACY]
    size = grievance_size(afst, rs, cid)
    rs["grievances"][key] = {"t": t, "size": size}
    if v >= 0 or size <= 0:
        _log(rs, "second_partner", f"{cid}: learned of {other}; open (no grievance)" + ("; may push to join" if v > 0.2 else ""), id=cid)
        return {"id": cid, "applied": True, "grievance": 0.0, "push_to_join": v > 0.2, "style": v}
    applied = {"affection": AF.shift(c, "affection", -14 * size), "trust": AF.shift(c, "trust", -10 * size), "comfort": AF.shift(c, "comfort", -6 * size)}
    c["wound"] = round(c.get("wound", 0.0) + 12 * size, 2)
    _log(rs, "second_partner", f"{cid}: learned of {other}; GRIEVANCE size {size}", id=cid)
    return {"id": cid, "applied": True, "grievance": size, "effects": applied, "wound": c["wound"], "style": v}


def vectors_view(afst, rs, ids=None):
    rows = {}
    for cid in (ids or [c for c in afst["companions"] if is_active(rs, c)]):
        if cid in afst["companions"]:
            rows[cid] = dict(vector_of(afst, rs, cid), **({} if is_active(rs, cid) else {"_dormant": True}))
    rows["pc"] = vector_of(afst, rs, "pc")
    return {"axes": {a: f"{p[0]}(+) / {p[1]}(-)" for a, p in AXIS_POLES.items()}, "vectors": rows}
