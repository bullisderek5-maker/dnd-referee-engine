#!/usr/bin/env python3.11
"""reactive.py (FB-50): REACTIVE COMPANIONS for 'the demo campaign' (scope demo_harbor ONLY).

Playable companions (configurable; promoted pool companions) are NOT ordinary NPCs.  On AUTOPILOT they are continuous, reactionary partners: they have a BG3-style
APPROVAL meter (-100..100) toward the player (the DM, via the hero) and toward each party member, a mood + tone, a memory of how they were treated, values on 20 axes
(from alignment baseline, class, quirks, background) that ADAPT over time, and an INTERJECTION ENGINE that offers 0-2 DM-only lines per beat for the narrator to voice.

Fairness: approval deltas are a fixed table (no dice, like BG3).  Dice (the private hash-chained log <scope dir>/reactive_dice.jsonl, never the live audit log) decide: whether they
speak, which stance (anticipated vs off-key; bond/'tune' sets how in-tune), the seed line, daily mood jitter, and whether an arc trigger lands.
Control: controller = codm (the co-DM present, the co-DM's character) | owner (COMBAT, or a PIVOT the DM turned on) | autopilot.  Combat is NEVER autopilot.
Everything here is DM-ONLY.  State: <scope dir>/reactive.json (seed: packs/demo_harbor/_dm_only/reactive_seed.json + companion_profile_*.json).  Inert in every other scope.
"""
import os, sys, json, time, glob, copy

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
FILE = "reactive.json"
PACK_DIR = os.path.join(ENGINE_DIR, "packs", SCOPE_ID, "_dm_only")
SEED = os.path.join(PACK_DIR, "reactive_seed.json")
CREW_PATCH = os.path.join(PACK_DIR, "crew_motives_reactive_patch.json")
DAY = 86400
MOODS = ["cold", "wary", "neutral", "warm", "glad"]
SOCIAL_SKILLS = ("persuasion", "deception", "intimidation", "insight", "performance", "animal_handling")
APPROVAL_BANDS = [(-100, "hostile"), (-60, "cold"), (-30, "wary"), (-10, "neutral"), (10, "warm"), (30, "fond"), (60, "devoted"), (85, "bonded")]
EVENT_ARC_TAGS = {"rage_display": "rage", "bloodshed_close": "bloodshed", "brawl_needless": "brawl", "betrayed_ally": "betrayal", "cruelty_to_helpless": "cruel",
                  "executed_prisoner": "cruel", "ignored": "ignored", "left_behind": "abandon", "comforted_companion": "comfort", "performance_applauded": "song_well_received"}
BEAT_COMMANDS = ("check", "say", "read", "turn", "search", "advance-time", "travel", "plan-next")
DEFAULT_TENSION_STANCES = {"rescue": 3, "quip": 3, "worry": 2, "support": 2}
DEFAULT_LOWMOOD_STANCES = {"withdraw": 3, "tease": 2, "plead": 1, "worry": 1}
ROLLER_FACTORY = None        # tests inject a seeded/fake Roller


class ReactiveError(Exception):
    pass


# ---------------------------------------------------------------- files
def _scope():
    import scope
    return scope


def gated(sid=None):
    try:
        return _scope().campaign_cfg(sid or _scope().active()).enabled("reactive")
    except Exception:
        return False


def _sid():
    """FB-120: the active campaign when its config enables reactive companions, else the primary scope."""
    try:
        cur = _scope().active()
        if cur and gated(cur):
            return cur
    except Exception:
        pass
    return SCOPE_ID


def path(sid=None):
    return os.path.join(_scope().scope_dir(sid or _sid()), FILE)


def dice_log_path(sid=None):
    return os.path.join(_scope().scope_dir(sid or _sid()), "reactive_dice.jsonl")


def roller(sid=None):
    if ROLLER_FACTORY:
        return ROLLER_FACTORY()
    import dice
    os.makedirs(os.path.dirname(dice_log_path(sid)), exist_ok=True)
    return dice.Roller(log=dice.AuditLog(dice_log_path(sid)))


_LIB = {}


def lib():
    """The shared library (axes, events, tag maps, alignment baselines). Read live so seed upgrades flow; per-companion data lives in state."""
    mt = os.path.getmtime(SEED)
    if _LIB.get("mt") != mt:
        with open(SEED, encoding="utf8") as fh:
            _LIB["data"], _LIB["mt"] = json.load(fh), mt
    return _LIB["data"]


def seed_profiles():
    out = {}
    if _sid() != SCOPE_ID:                # FB-120: each campaign owns its reactive profiles
        import glob
        for fn in sorted(glob.glob(os.path.join(_scope().scope_dir(_sid()), "_dm_only", "reactive_profiles", "*.json"))):
            with open(fn, encoding="utf8") as fh:
                p = json.load(fh)
            out[p["id"]] = p
        return out
    for fn in lib().get("profile_files", []):
        with open(os.path.join(PACK_DIR, fn), encoding="utf8") as fh:
            p = json.load(fh)
        out[p["id"]] = p
    return out


def exists(sid=None):
    return os.path.exists(path(sid))


def load(sid=None, create=True):
    p = path(sid)
    try:
        with open(p, encoding="utf8") as fh:
            st = json.load(fh)
        _merge_seed(st)
        return st
    except Exception:
        if not create:
            return None
    st = {"dm_only": True, "schema": 1, "scope": _sid(), "settings": copy.deepcopy(lib()["settings"]), "companions": {}, "beat": 0, "recent_line_beats": [], "checks": [], "last_tick_day": None, "log": []}
    _merge_seed(st)
    _log(st, "init", "reactive companions created from the pack seed")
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
    cap = int(st.get("settings", {}).get("log_cap", 300))
    if len(st["log"]) > cap:
        del st["log"][:len(st["log"]) - cap]


def _merge_seed(st):
    for k, v in lib()["settings"].items():
        st["settings"].setdefault(k, v)
    for cid, prof in seed_profiles().items():
        if cid not in st["companions"]:
            st["companions"][cid] = new_comp(prof)
    return st


def new_comp(prof):
    ap = prof.get("approval", {})
    return {"profile": copy.deepcopy(prof), "approval": int(ap.get("start_player", 0)), "toward": dict(ap.get("start_party", {})), "mood_base": int(prof["baseline"].get("mood_baseline", 0)),
            "jitter": 0, "recent": 0.0, "tone": "even", "tension": 0, "arc": {k: {"pressure": 0, "stage": "dormant", "needs_owner": False} for k in prof.get("arc", {})},
            "memory": [], "axis_net": {}, "counts": {}, "since_adapt": {}, "thresholds_hit": [], "lines_day": {}, "last_line_beat": -99, "pivot": False, "silent": False, "active": True,
            "last_event_day": {}}


def comp(st, cid):
    cid = (cid or "").lower()
    if cid not in st["companions"]:
        raise ReactiveError(f"unknown companion {cid!r}; known: {', '.join(st['companions'])}")
    return st["companions"][cid]


# ---------------------------------------------------------------- derived profiles (pool companions)
def derive_profile(cid, pc):
    """A basic reactive profile for a pool companion from companions.json: alignment baseline + class axes; the DM shifts it later (reactive profile)."""
    b = pc.get("build", {})
    L = lib()
    al = (b.get("alignment") or "True Neutral").lower()
    vals = {a: 0 for a in L["axes"]}
    for key in ("good", "evil", "lawful", "chaotic"):
        if key in al:
            for a, w in L["alignment_baselines"][key].items():
                vals[a] += w
    for a, w in L["class_axes"].get(b.get("class", ""), {}).items():
        vals[a] += w
    vals = {a: max(-3, min(3, w)) for a, w in vals.items()}
    mb = ["cold", "wary", "neutral", "warm", "glad"].index(pc.get("mood_baseline", "neutral")) - 2
    name = b.get("name") or pc.get("name") or cid
    return {"dm_only": True, "id": cid, "name": name, "short": name.split()[0].strip("'\""), "player": None, "derived": True, "sheet": None,
            "concept": {"species": b.get("species"), "class": b.get("class"), "subclass_plan": b.get("subclass"), "background": b.get("background"), "alignment": b.get("alignment")},
            "baseline": {"alignment": b.get("alignment"), "mood_baseline": mb, "talkativeness": 25, "reactivity": 1.25, "cooldown_beats": 2, "lines_per_day": 6, "tells": []},
            "approval": {"start_player": 0, "start_party": {}}, "values": vals, "locked_axes": [], "likes": [], "dislikes": [], "rules": [], "ambient": {"base_pct": 8, "lines": []},
            "stance_seeds": {}, "arc": {}, "adapt": {"locked": []}, "thresholds": {"30": "heart-to-heart ready", "60": "trusts the hero with their secret"}, "voice": "(set by the DM; narrator uses the pack voice)",
            "agenda": pc.get("agenda"), "pivot_notes": "the DM may pivot at any time."}


def sync_companions(st):
    """Add derived profiles for pool companions that the DM has PROMOTED (companions.json status 'companion'). Read-only on companions.json."""
    added = []
    try:
        import companion as CP
        cs = CP.load(create=False)
    except Exception:
        cs = None
    if not cs:
        return added
    for cid, pc in cs.get("pool", {}).items():
        s = cs["state"].get(cid, {})
        if s.get("status") == "companion" and cid not in st["companions"]:
            st["companions"][cid] = new_comp(derive_profile(cid, pc))
            st["companions"][cid]["approval"] = max(0, int(s.get("bond", 0)) * 5)
            _log(st, "sync", f"{cid} promoted: derived reactive profile created (approval {st['companions'][cid]['approval']} from bond {s.get('bond')})")
            added.append(cid)
    return added


# ---------------------------------------------------------------- measures
def approval_word(n):
    w = APPROVAL_BANDS[0][1]
    for lo, t in APPROVAL_BANDS:
        if n >= lo:
            w = t
    return w


def mood_word(n):
    return MOODS[max(-2, min(2, int(n))) + 2]


def mood_score(c):
    ap = c["approval"]
    step = 2 if ap >= 60 else 1 if ap >= 20 else -2 if ap <= -60 else -1 if ap <= -20 else 0
    r = int(round(c["recent"]))
    return max(-2, min(2, c["mood_base"] + step + max(-1, min(1, r)) + c["jitter"] + int(c.get("fatigue_nudge", 0))))      # FB-64: fatigue/comfort nudge is -1/0/+1


def compute_tone(c):
    stage = max((a["stage"] for a in c["arc"].values()), key=lambda s: ["dormant", "uneasy", "haunted", "cracking"].index(s), default="dormant")
    last = c["memory"][-1] if c["memory"] else None
    if last and last.get("axes", {}).get("violence", 0) > 0 and last["delta"] < 0 and last.get("beat_age", 0) < 3:
        return "scared"
    if stage in ("haunted", "cracking") or c["tension"] >= 6:
        return "brittle"
    if last and last.get("axes", {}).get("neglect", 0) > 0 and mood_score(c) <= -1:
        return "sulking"
    if last and (last.get("axes", {}).get("performance", 0) > 0 or last.get("axes", {}).get("humor", 0) > 0) and last["delta"] > 0:
        return "giddy"
    return "even"


def mood_of(st, cid):
    c = comp(st, cid)
    c["tone"] = compute_tone(c)
    s = mood_score(c)
    return {"score": s, "word": mood_word(s), "tone": c["tone"], "band_text": c["profile"].get("mood_bands", {}).get(mood_word(s), "")}


def tune(st, cid):
    """How in tune they are with the DM, 0-10: approval, blended with the campaign bond (companions.json) or crew loyalty (crew_motives.json) when present."""
    c = comp(st, cid)
    t = max(0, min(10, int(round((c["approval"] + 20) / 10.0))))
    other = None
    try:
        import companion as CP
        cs = CP.load(create=False)
        if cs and cid in cs["state"] and cs["state"][cid].get("status") == "companion":
            other = int(cs["state"][cid]["bond"])
    except Exception:
        pass
    if other is None:
        try:
            import crewmotive as CM
            cm = CM.load(create=False)
            if cm:
                for m in cm["members"]:
                    if m["id"] == cid and (m["class"] == "pc_companion" or m.get("playable_companion")):
                        other = int(m["loyalty"])
        except Exception:
            pass
    return t if other is None else max(0, min(10, int(round((t + other) / 2.0))))


def codm_present():
    try:
        import crewmotive as CM
        return bool((CM.load(create=False) or {}).get("codm_present"))
    except Exception:
        return False


def controller(st, cid, combat=False):
    c = comp(st, cid)
    if c["profile"].get("player") and codm_present() and "codm" in str(c["profile"]["player"]).lower() and c["profile"].get("controller_when_codm_present", "codm") == "codm":
        return "codm"
    if combat:
        return "owner"
    ext = _party_presence(cid)                      # FB-57: a companion NOT in the POV scene (apart / at camp) does not interject on-screen: "away"
    if ext:
        return ext
    return "owner" if c["pivot"] else "autopilot"


def _party_presence(cid):
    try:
        import party as PT, pov as PV
        if not PT.gated() or not PT.exists():
            return None
        pst = PT.load(create=False)
        m = pst["members"].get(PT.canon(cid)) or next((x for x in pst["members"].values() if x["sys_id"] == cid), None)
        if m is None:
            return None
        if m["control"] == "player" or pst["pov"]["active"] == m["id"]:
            return "owner"
        if m["id"] not in PV.present_ids(pst) or m["control"] == "camp":
            return "away"
    except Exception:
        return None
    return None


def pivot(st, cid, on, by="owner"):
    c = comp(st, cid)
    c["pivot"] = bool(on)
    _log(st, "pivot", f"{cid}: pivot {'ON (the DM commands this companion)' if on else 'OFF (autopilot resumes)'}", id=cid, by=by)
    return {"id": cid, "pivot": c["pivot"], "controller_now": controller(st, cid, False), "rule": pivot_rules(on)}


def pivot_rules(on):
    if on:
        return ("PIVOT ON: the DM speaks and decides for this companion. The front agent resolves the companion's actions and intent from the DM's words with the companion's own sheet and the engine's dice (never invented). "
                "No autopilot interjections while on. The companion may still react in memory (approval keeps tracking the party's choices). the DM can override anything; an act against their grain is only recorded, not punished.")
    return "PIVOT OFF: autopilot resumes outside combat. Combat is never autopilot either way: the DM commands in every fight."


def check_in_character(st, cid, tags):
    if not isinstance(tags, dict):
        tags = {t: 1 for t in tags}
    """For a pivot: how an intended act sits with the companion (advisory)."""
    c = comp(st, cid)
    L = lib()
    s, hit = 0, []
    for t, strength in tags.items():
        for ax in L["tag_axes"].get(t, [t] if t in L["axes"] else []):
            w = c["profile"]["values"].get(ax, 0)
            s += w * strength
            hit.append((ax, w))
    verdict = "in character" if s >= 0 else "strained" if s > -4 else "against their grain"
    return {"id": cid, "verdict": verdict, "score": s, "axes": hit, "note": "advisory; the DM may override. Record as out_of_character in memory only."}


# ---------------------------------------------------------------- events, approval, memory
def _delta(c, magnitudes, L, st):
    vals = c["profile"]["values"]
    raw = sum(vals.get(a, 0) * m for a, m in magnitudes.items())
    d = int(round(raw * float(st["settings"]["event_scale"])))
    if raw != 0 and d == 0:
        d = 1 if raw > 0 else -1
    cl = int(st["settings"]["delta_clamp"])
    return max(-cl, min(cl, d)), raw


def _main_players():
    """The active campaign's main player characters (cfg controller_map), for any campaign."""
    try:
        import scope
        return {str(k).lower() for k in (scope.campaign_cfg().get("controller_map") or {})} | {"sample_a", "sample_c"}
    except Exception:
        return {"sample_a", "sample_c"}


def _tuning(sid=None):
    """FB-163: per-scope reactive tuning from the campaign config (`reactive_tuning`): ambient_base_pct, ambient_clamp, lines_per_day{id: n}, hub_pcs, hub_label,
    text_substitutions{old: new}. Missing keys keep the shipped behaviour. Never raises."""
    try:
        import scope
        return dict(scope.campaign_cfg(sid or _sid()).get("reactive_tuning") or {})
    except Exception:
        return {}


def hub_ids(sid=None):
    """FB-163: the scope's hub PC(s) (the human-played leads lines are addressed to), from config, for EVERY scope: reactive_tuning.hub_pcs > banter.hub_pcs >
    party_roster kind=pc & control=player > controller_map keys > ['pc'] (the primary scope resolves to the hero)."""
    try:
        import scope
        cfg = scope.campaign_cfg(sid or _sid())
        ids = (cfg.get("reactive_tuning") or {}).get("hub_pcs") or (cfg.get("banter") or {}).get("hub_pcs")
        if not ids:
            ids = [r["id"] for r in (cfg.get("party_roster") or []) if r.get("kind") == "pc" and r.get("control", "player") == "player"]
        if not ids:
            ids = list(cfg.get("controller_map") or {})
        return [str(x) for x in ids] or ["pc"]
    except Exception:
        return ["pc"]


def hub_label(sid=None):
    """The party-lead label from config (reactive_tuning.hub_label; defaults to the hero)."""
    t = _tuning(sid)
    if t.get("hub_label"):
        return str(t["hub_label"])
    try:
        import scope
        cfg = scope.campaign_cfg(sid or _sid())
        names = dict(cfg.get("strip_names") or {})
        for r in cfg.get("party_roster") or []:
            names.setdefault(r["id"], str(r.get("name", r["id"])).split()[0])
    except Exception:
        names = {}
    ids = hub_ids(sid)
    return " or ".join(names.get(i, i.split("_")[0].capitalize()) for i in ids)


def hub_text(text, sid=None):
    """FB-163: the shared intent library and some cloned profiles name the sea hub ('the hero'). Substitute the active scope's hub label (a no-op in the primary scope),
    then the scope's own `reactive_tuning.text_substitutions` (longest first)."""
    if not text or not isinstance(text, str):
        return text
    lab = hub_label(sid)
    out = text.replace("the hero", lab) if lab and lab != "the hero" else text
    subs = _tuning(sid).get("text_substitutions") or {}
    for k in sorted(subs, key=len, reverse=True):
        out = out.replace(k, str(subs[k]))
    return out


def default_actor():
    """FB-129: the campaign lead, so a mountain event is never recorded as the hero's."""
    try:
        import scope
        for r in scope.campaign_cfg().get("party_roster") or []:
            if r.get("pinned"):
                return r["id"]
    except Exception:
        pass
    return "pc"


def apply_event(st, rl, cid, kind, actor="pc", day=0, note="", delta=None, scale=1.0):
    """One thing happened in the companion's sight. actor pc/player/owner/party -> approval toward the player; any other id -> toward[actor]."""
    L = lib()
    c = comp(st, cid)
    ev = L["events"].get(kind)
    if ev is None and delta is None:
        raise ReactiveError(f"unknown event kind {kind!r}; known: {', '.join(sorted(L['events']))}")
    mags = {a: m * scale for a, m in (ev or {}).items()}
    d, raw = _delta(c, mags, L, st) if delta is None else (int(delta), None)
    actor = (actor or "pc").lower()
    to_player = actor in ("pc", "player", "owner", "party") or actor in _main_players()
    lo, hi = int(st["settings"]["approval_min"]), int(st["settings"]["approval_max"])
    if to_player:
        before = c["approval"]
        c["approval"] = max(lo, min(hi, before + d))
        after = c["approval"]
    else:
        before = c["toward"].get(actor, 0)
        after = max(lo, min(hi, before + d))
        c["toward"][actor] = after
    c["recent"] = max(-3.0, min(3.0, c["recent"] + d / 4.0))
    entry = {"day": day, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "beat": st["beat"], "kind": kind, "actor": actor, "axes": mags, "delta": d, "from": before, "to": after, "note": note, "beat_age": 0}
    c["memory"].append(entry)
    cap = int(st["settings"]["memory_cap"])
    if len(c["memory"]) > cap:
        del c["memory"][:len(c["memory"]) - cap]
    res = {"id": cid, "kind": kind, "actor": actor, "delta": d, "from": before, "to": after, "approval_word": approval_word(after), "toward": "player" if to_player else actor, "axes": mags, "notes": []}
    if to_player:
        for a, m in mags.items():                          # historical pattern of what the DM does, for adaptation
            c["axis_net"][a] = round(c["axis_net"].get(a, 0) + m, 2)
            if m > 0:
                c["counts"][a] = c["counts"].get(a, 0) + 1
                c["since_adapt"][a] = c["since_adapt"].get(a, 0) + 1
        for k, th in c["profile"].get("thresholds", {}).items():
            if after >= int(k) and k not in c["thresholds_hit"]:
                c["thresholds_hit"].append(k)
                res["notes"].append(f"scene_ready at approval {k}: {th}")
                _log(st, "scene_ready", f"{cid}: {th}", id=cid)
        res["adapted"] = adapt(st, cid)
    res["arc"] = arc_trigger(st, rl, cid, [EVENT_ARC_TAGS[kind]] if kind in EVENT_ARC_TAGS else [], day) if rl else []
    _log(st, "event", f"{cid}: {kind} by {actor} {d:+d} ({before}->{after}, {approval_word(after)}){' - ' + note if note else ''}", id=cid)
    return res


def adapt(st, cid):
    """They grow: after N observed events on an axis, weights drift with how the DM treats them (approval high = learn to tolerate/like; low = harden). Bounded -3..3."""
    c = comp(st, cid)
    out = []
    locked = set(c["profile"].get("adapt", {}).get("locked", []) + c["profile"].get("locked_axes", []))
    need, thr = int(st["settings"]["adapt_after"]), int(st["settings"]["adapt_approval"])
    for ax, n in list(c["since_adapt"].items()):
        if n < need or ax in locked:
            continue
        if c["approval"] >= thr:
            step = 1
        elif c["approval"] <= -thr:
            step = -1
        else:
            continue
        old = c["profile"]["values"].get(ax, 0)
        new = max(-3, min(3, old + step))
        c["since_adapt"][ax] = 0
        if new != old:
            c["profile"]["values"][ax] = new
            out.append({"axis": ax, "from": old, "to": new, "why": "learned to tolerate/like it" if step > 0 else "hardened against it"})
            _log(st, "adapt", f"{cid}: {ax} {old}->{new} ({'grew' if step > 0 else 'hardened'})", id=cid)
    return out


def arc_trigger(st, rl, cid, keys, day):
    out = []
    c = comp(st, cid)
    for name, arc in c["profile"].get("arc", {}).items():
        a = c["arc"].setdefault(name, {"pressure": 0, "stage": "dormant", "needs_owner": False})
        for k in keys:
            mag = int(arc["triggers"].get(k, 0))
            if mag == 0:
                continue
            if mag > 0 and rl is not None:
                r = rl.roll("1d6", who="reactive", context=f"arc {name}: does '{k}' land on {cid}?")["total"]
                gain = mag // 2 if r <= 2 else mag
            else:
                r, gain = None, mag
            before = a["pressure"]
            a["pressure"] = max(0, min(10, before + gain))
            a["stage"] = stage_of(arc, a["pressure"])
            a["needs_owner"] = a["pressure"] >= 10
            a["last_day"] = day
            out.append({"arc": name, "trigger": k, "d6": r, "gain": gain, "pressure": a["pressure"], "stage": a["stage"], "needs_owner": a["needs_owner"]})
            _log(st, "arc", f"{cid}.{name}: '{k}' {gain:+d} -> {a['pressure']} ({a['stage']})", id=cid)
    return out


def stage_of(arc, pressure):
    st = "dormant"
    for name, lo in sorted(arc["stage_thresholds"].items(), key=lambda kv: kv[1]):
        if pressure >= lo:
            st = name
    return st


# ---------------------------------------------------------------- checks (how checks are running against the people)
def observe_check(st, fact, day=0):
    """CHECK fact -> tension. Failures (esp. social ones) raise every companion's tension; successes ease it. DM-only bookkeeping, no dice."""
    skill = (fact.get("skill") or "").lower()
    ok = fact.get("success")
    if ok is None:
        return None
    social = skill in SOCIAL_SKILLS
    rec = {"day": day, "who": fact.get("who"), "skill": skill, "ok": bool(ok), "nat": fact.get("natural")}
    st["checks"] = (st.get("checks", []) + [rec])[-12:]
    d = 0
    if not ok:
        d = 1 + (1 if social else 0) + (1 if fact.get("natural") == 1 else 0)
    else:
        d = -1
    for cid, c in st["companions"].items():
        c["tension"] = max(0, min(10, c["tension"] + d))
    return {"tension_delta": d, "social": social}


def recent_run(st):
    ch = st.get("checks", [])[-6:]
    return {"n": len(ch), "fails": sum(1 for x in ch if not x["ok"])}


# ---------------------------------------------------------------- tags
def tags_from_text(text):
    t = (text or "").lower()
    out = []
    for tag, kws in lib()["tag_keywords"].items():
        if any(k in t for k in kws):
            out.append(tag)
    return out


def parse_tags(raw):
    """'cruel:3,music' or list -> {tag: strength}"""
    d = {}
    items = raw.split(",") if isinstance(raw, str) else list(raw or [])
    for it in items:
        it = str(it).strip().lower()
        if not it:
            continue
        if ":" in it:
            t, s = it.split(":", 1)
            d[t] = max(1, min(3, int(s)))
        else:
            d[it] = max(d.get(it, 0), 1)
    return d


def axes_of(tag):
    L = lib()
    return L["tag_axes"].get(tag, [tag] if tag in L["axes"] else [])


def rule_for(c, tag):
    for r in c["profile"].get("rules", []):
        if tag in r["tags"]:
            return r
    return None


def plot_projection(g):
    """Anticipation source: the lookahead planner's sealed next_phase (name, goal, checks) -> tags. Feelings only; the companion never knows DM secrets."""
    try:
        np_ = (g or {}).get("next_phase") or {}
        txt = " ".join(str(np_.get(k, "")) for k in ("name", "goal", "ends_when")) + " " + " ".join(str(x) for x in (np_.get("checks") or []))
        return tags_from_text(txt)
    except Exception:
        return []


# ---------------------------------------------------------------- the interjection engine
def _score(st, cid, c, tags, ahead, combat):
    L = lib()
    vals = c["profile"]["values"]
    bl = c["profile"]["baseline"]
    S = st["settings"]
    matched, rel = [], 0
    for tag, strength in tags.items():
        r = rule_for(c, tag)
        axs = [r["axis"]] if r else axes_of(tag)
        if not axs:
            continue
        w = max((vals.get(a, 0) for a in axs), key=abs) if axs else 0
        if r is None and abs(w) < 2:
            continue
        matched.append({"tag": tag, "axis": axs[0], "w": w, "strength": strength, "rule": r is not None})
        rel += min(3, abs(w)) * 5 * strength
    arc_hit = []
    for name, arc in c["profile"].get("arc", {}).items():
        for tag in list(tags) + list(ahead):
            if arc["triggers"].get(tag, 0) > 0:
                arc_hit.append((name, tag))
    ahead_hit = []
    for tag in ahead:
        axs = [rule_for(c, tag)["axis"]] if rule_for(c, tag) else axes_of(tag)
        w = max((vals.get(a, 0) for a in axs), key=abs, default=0) if axs else 0
        if abs(w) >= 2 or any(a == tag for a, _ in arc_hit):
            ahead_hit.append({"tag": tag, "w": w})
    ms = mood_score(c)
    p = float(bl.get("talkativeness", 25) if matched or ahead_hit else 0)
    if matched or ahead_hit or arc_hit:
        p += rel + (10 if arc_hit else 0) + S["ahead_bonus"] * len(ahead_hit)
    else:
        p = float(c["profile"].get("ambient", {}).get("base_pct", 8))
        if _tuning().get("ambient_base_pct") is not None:                       # FB-163: per-scope ambient lift (config)
            p = max(p, float(_tuning()["ambient_base_pct"]))
    p += S["tension_per_point"] * c["tension"] + S["mood_per_step"] * abs(ms)
    p *= float(bl.get("reactivity", S["reactivity"]))
    if st["beat"] - c["last_line_beat"] <= int(bl.get("cooldown_beats", 1)) and rel < 20:        # a strong trigger breaks the cooldown
        p *= 0.5
    c["tone"] = compute_tone(c)
    if c["tone"] == "sulking" and not matched:
        p *= 0.6
    cap = 90 if (matched or ahead_hit or arc_hit) else float(_tuning().get("ambient_clamp", 25))     # FB-163: ambient clamp per scope (default 25)
    return max(3.0, min(float(cap), p)), matched, ahead_hit, arc_hit, rel


def _stance_pool(st, cid, c, matched, ahead_hit, tags):
    """-> (pool {stance: weight}, dominant, anticipated stance, rule)"""
    L = lib()
    t = tune(st, cid)
    pool, dom, rule = {}, None, None
    if matched:
        dom = max(matched, key=lambda m: (abs(m["w"]) * m["strength"], m["tag"]))
        rule = rule_for(c, dom["tag"])
        if rule:
            pool = dict(rule["liked"] if dom["w"] >= 0 else rule["disliked"])
        else:
            pool = {"support": 3, "delight": 2} if dom["w"] > 0 else {"worry": 3, "object": 2 if dom["w"] <= -3 else 1, "withdraw": 1}
    elif ahead_hit:
        dom = {"tag": ahead_hit[0]["tag"], "axis": None, "w": ahead_hit[0]["w"], "strength": 1}
        pool = {"foreshadow": 4, "worry": 1}
    elif c["tension"] >= 3:
        dom = {"tag": "checks_bad", "axis": None, "w": 0, "strength": 1}
        pool = dict(c["profile"].get("tension_stances", DEFAULT_TENSION_STANCES))
    elif mood_score(c) <= -1:
        dom = {"tag": "low_mood", "axis": None, "w": 0, "strength": 1}
        pool = dict(c["profile"].get("lowmood_stances", DEFAULT_LOWMOOD_STANCES))
    else:
        dom = {"tag": "ambient", "axis": None, "w": 0, "strength": 1}
        pool = {"delight": 2, "tease": 2, "support": 2, "quip": 2}
    if c["approval"] < 30:
        pool.pop("confide", None)
    pool = {k: v for k, v in pool.items() if v > 0} or {"support": 1}
    top = max(pool, key=lambda k: (pool[k], k))
    weights = {k: float(v) for k, v in pool.items()}
    weights[top] *= (1 + t / 3.0)                        # bond sets how often the anticipated reaction wins
    if t <= 6:
        weights["misread"] = round((10 - t) * 0.5, 2)    # thin bond: sometimes they read the moment wrong
    if c["tone"] == "sulking":
        weights["withdraw"] = weights.get("withdraw", 0) + 2
    return weights, dom, top, rule


def beat(st, rl, tags=None, text="", ahead=None, combat=False, day=0, cap=None, only=None):
    """One narrative beat -> a DM-only packet with 0..cap interjection lines (default cap 2). Combat: never autopilot, no lines."""
    L = lib()
    S = st["settings"]
    st["beat"] += 1
    for c in st["companions"].values():
        for m in c["memory"][-3:]:
            m["beat_age"] = m.get("beat_age", 0) + 1
    tg = parse_tags(tags or [])
    for t in tags_from_text(text):
        tg.setdefault(t, 1)
    ah = [a for a in dict.fromkeys(list(parse_tags(ahead or []).keys()))]
    pk = {"type": "REACTIVE_BEAT", "dm_only": True, "beat": st["beat"], "tags": tg, "ahead": ah, "combat": bool(combat), "lines": [], "blocked": [], "controllers": {}, "bounds": {}}
    arc_out = []
    for cid, c in st["companions"].items():
        if not c.get("active", True):
            continue
        ctrl = controller(st, cid, combat)
        pk["controllers"][cid] = ctrl
        if ctrl != "autopilot":
            pk["blocked"].append({"id": cid, "controller": ctrl, "why": {"codm": "the co-DM plays this character", "owner": "COMBAT: the DM commands, never autopilot" if combat else "PIVOT / POV / control=player: a human commands", "away": "not in the POV scene (apart or at camp): off-screen life only"}[ctrl]})
    if combat:
        pk["rule"] = "COMBAT IS NEVER AUTOPILOT: no companion interjections; the DM acts for every companion and thinks through their moves (BG3 style). Use `reactive interject` again after the fight (aftermath tags)."
        return pk
    for cid, c in st["companions"].items():           # arc triggers from the scene itself (tags), once per beat
        if c.get("active", True) and any(c["profile"].get("arc", {}).get(n, {}).get("triggers", {}).get(t, 0) > 0 for n in c["profile"].get("arc", {}) for t in tg):
            arc_out += [dict(x, id=cid) for x in arc_trigger(st, rl, cid, list(tg), day)]
    pk["arc"] = arc_out
    window = int(S["spotlight_window_beats"])
    st["recent_line_beats"] = [b for b in st.get("recent_line_beats", []) if b > st["beat"] - window]
    limit = int(cap if cap is not None else S["beat_cap"])
    if len(st["recent_line_beats"]) >= int(S["spotlight_max_lines"]):
        limit = min(limit, 1)
        pk["bounds"]["spotlight"] = "the companions have talked a lot lately: at most 1 line this beat"
    limit = max(0, min(limit, 2))                                  # HARD bound: never more than 2 lines a beat
    cands = []
    for cid, c in st["companions"].items():
        if not c.get("active", True) or controller(st, cid, False) != "autopilot" or (only and cid != only):
            continue
        if c["silent"]:
            pk["blocked"].append({"id": cid, "why": "silent"}); continue
        used = int(c["lines_day"].get(str(day), 0))
        if used >= int((_tuning().get("lines_per_day") or {}).get(cid) or c["profile"]["baseline"].get("lines_per_day", 8)):      # FB-163: per-scope daily cap override
            pk["blocked"].append({"id": cid, "why": "daily line cap reached"}); continue
        p, matched, ahead_hit, arc_hit, rel = _score(st, cid, c, tg, ah, False)
        cands.append((p + rel / 100.0, cid, p, matched, ahead_hit, arc_hit))
    cands.sort(key=lambda x: (-x[0], x[1]))
    for _, cid, p, matched, ahead_hit, arc_hit in cands:
        if len(pk["lines"]) >= limit:
            pk["bounds"]["cap"] = f"beat cap {limit} reached"
            break
        c = st["companions"][cid]
        key, *_ = rl.draw({"speak": p, "hold": 100.0 - p}, who="reactive", context=f"{cid} interject? p={p:.0f}% tags={sorted(tg)}")
        pk.setdefault("rolls", []).append({"id": cid, "p": round(p, 1), "result": key})
        if key != "speak":
            continue
        weights, dom, top, rule = _stance_pool(st, cid, c, matched, ahead_hit, tg)
        stance, *_ = rl.draw(weights, who="reactive", context=f"{cid} stance on {dom['tag']} (anticipated {top}, tune {tune(st, cid)})")
        seeds = c["profile"].get("stance_seeds", {}).get(stance) or [""]
        seed, *_ = rl.draw({str(i): 1 for i in range(len(seeds))}, who="reactive", context=f"{cid} seed line for {stance}") if len(seeds) > 1 else (None,)
        sd = seeds[int(seed)] if seed is not None else seeds[0]
        intent = hub_text((rule or {}).get("intents", {}).get(stance) or L["stance_intents"].get(stance, ""))      # FB-163: hub from scope config, never a hardcoded the hero
        sd = hub_text(sd)
        mo = mood_of(st, cid)
        tells = c["profile"]["baseline"].get("tells", [])
        c["last_line_beat"] = st["beat"]
        c["lines_day"][str(day)] = int(c["lines_day"].get(str(day), 0)) + 1
        st["recent_line_beats"].append(st["beat"])
        line = {"id": cid, "name": c["profile"]["name"], "stance": stance, "topic": dom["tag"], "anticipated": top, "off_key": stance != top, "intent": intent, "seed": sd,
                "mood": mo["word"], "tone": mo["tone"], "approval_word": approval_word(c["approval"]), "tune": tune(st, cid), "max_sentences": 2,
                "tell": tells[0] if tells and mo["tone"] in ("scared", "brittle") else None,
                "ahead": [a["tag"] for a in ahead_hit] or None, "voice": "narrator renders in this character's voice (dm_loop 000c)", "p": round(p, 1)}
        arc_here = {n: a for n, a in c["arc"].items() if a["stage"] != "dormant"}
        if arc_here:
            line["arc"] = {n: {"stage": a["stage"], "needs_owner": a["needs_owner"]} for n, a in arc_here.items()}
        pk["lines"].append(line)
        _log(st, "line", f"{cid}: {stance} on {dom['tag']} (p {p:.0f}%)" + (" [off-key]" if line["off_key"] else ""), id=cid)
    pk["rule"] = ("Voice at most these lines, each 1-2 sentences, in the character's own voice; the player's words and choices come first, then the line; never act or decide for the DM; "
                  "never reveal a DM secret (feelings only for `ahead`); engine/plain text for numbers.")
    return pk


# ---------------------------------------------------------------- daily tick, views
def tick(st, rl, day):
    """Once per in-game day: mood jitter (d6: 1 = a bad morning, 6 = a good one), tension and recent decay, arc decay."""
    if st.get("last_tick_day") == day:
        return {"skipped": True, "day": day}
    st["last_tick_day"] = day
    out = []
    for cid, c in st["companions"].items():
        r = rl.roll("1d6", who="reactive", context=f"daily mood jitter for {cid}")["total"]
        c["jitter"] = -1 if r == 1 else 1 if r == 6 else 0
        c["recent"] = round(c["recent"] * 0.5, 2)
        c["tension"] = max(0, c["tension"] - 1)
        for name, a in c["arc"].items():
            arc = c["profile"]["arc"].get(name)
            if arc and a["pressure"] > 0 and day - int(a.get("last_day", day)) >= 2:
                floor = int(arc["stage_thresholds"].get(a["stage"], 0))      # pressure eases within a stage; a stage never regresses on its own
                a["pressure"] = max(floor, a["pressure"] - 1)
                a["stage"] = stage_of(arc, a["pressure"])
                a["needs_owner"] = a["pressure"] >= 10
                a["last_day"] = day
        out.append({"id": cid, "d6": r, "jitter": c["jitter"], "tension": c["tension"]})
    _log(st, "tick", f"day {day}: mood jitter {[(o['id'], o['jitter']) for o in out]}")
    return {"day": day, "companions": out}


def status_view(st, dm=False):
    rows = []
    for cid, c in st["companions"].items():
        mo = mood_of(st, cid)
        row = {"id": cid, "name": c["profile"]["name"], "active": c.get("active", True), "controller": controller(st, cid, False), "pivot": c["pivot"], "silent": c["silent"],
               "approval_word": approval_word(c["approval"]), "mood": mo["word"], "tone": mo["tone"], "tune": tune(st, cid), "tension_high": c["tension"] >= 3,
               "arc": {n: {"stage": a["stage"], "needs_owner": a["needs_owner"]} for n, a in c["arc"].items()}, "lines_today_cap": (_tuning().get("lines_per_day") or {}).get(cid) or c["profile"]["baseline"].get("lines_per_day")}
        if dm:
            row.update({"approval": c["approval"], "toward": c["toward"], "tension": c["tension"], "values": c["profile"]["values"], "pressure": {n: a["pressure"] for n, a in c["arc"].items()}})
        rows.append(row)
    return rows


def impression(st, cid):
    """How they see the DM, from the historical pattern (DM-only)."""
    c = comp(st, cid)
    net = sorted(c["axis_net"].items(), key=lambda kv: -abs(kv[1]))[:5]
    vals = c["profile"]["values"]
    liked = [a for a, n in net if n > 0 and vals.get(a, 0) > 0]
    disliked = [a for a, n in net if n > 0 and vals.get(a, 0) < 0]
    return {"id": cid, "approval_word": approval_word(c["approval"]), "pattern": net, "what_they_like_in_him": liked, "what_they_hold_against_him": disliked,
            "last_events": [(m["kind"], m["delta"]) for m in c["memory"][-5:]], "scenes_ready": c["thresholds_hit"], "toward_party": c["toward"]}


def history(st, cid, n=20):
    c = comp(st, cid)
    return [{k: m[k] for k in ("day", "kind", "actor", "delta", "from", "to", "note")} for m in c["memory"][-n:]]


def profile_set(st, cid, axis=None, weight=None, mood_base=None, talkativeness=None, note=""):
    c = comp(st, cid)
    ch = []
    if axis is not None:
        if axis not in lib()["axes"]:
            raise ReactiveError(f"unknown axis {axis!r}; known: {', '.join(lib()['axes'])}")
        old = c["profile"]["values"].get(axis, 0)
        c["profile"]["values"][axis] = max(-3, min(3, int(weight)))
        ch.append(f"{axis} {old}->{c['profile']['values'][axis]}")
    if mood_base is not None:
        ch.append(f"mood_base {c['mood_base']}->{max(-2, min(2, int(mood_base)))}")
        c["mood_base"] = max(-2, min(2, int(mood_base)))
    if talkativeness is not None:
        c["profile"]["baseline"]["talkativeness"] = max(0, min(90, int(talkativeness)))
        ch.append(f"talkativeness {c['profile']['baseline']['talkativeness']}")
    _log(st, "owner_shift", f"{cid}: owner profile shift: {'; '.join(ch)}{' - ' + note if note else ''}", id=cid)
    return {"id": cid, "changes": ch}


# ---------------------------------------------------------------- hook (cli.emit)
def on_emit(ctx, command, raw_facts, out=None):
    """Observe checks (tension) and attach one DM-only packet to beat commands. Inert unless the scope is gated AND reactive.json exists (the front agent seeds it). Never raises."""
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
        day = int(g.get("t", 0) // DAY)
        enc = stt.get("encounter") or {}
        combat = bool(enc.get("active"))
        rl = roller()
        tick(st, rl, day)
        for f in raw_facts or []:
            if isinstance(f, dict) and f.get("type") in ("CHECK", "check"):
                observe_check(st, f, day)
        a = getattr(ctx, "args", None)
        text = " ".join(str(getattr(a, k, "") or "") for k in ("text", "words", "target", "ref"))
        tags = list(parse_tags(tags_from_text(text)).keys())
        try:                                                         # FB-64: comfort/fatigue nudges companion mood a notch; tired people mention it (DM-only lines)
            import fatigue as FT
            nud = FT.nudges(g.get("t", 0))
            for _cid, _c in st["companions"].items():
                _c["fatigue_nudge"] = nud.get(_cid, 0)
            _fx = FT.beat_hook(g.get("t", 0))
            if _fx:
                out["fatigue"] = _fx
        except Exception:
            pass
        pk = beat(st, rl, tags=tags, text="", ahead=plot_projection(g), combat=combat, day=day)
        save(st)
        if pk["lines"]:
            out["reactive"] = pk
    except Exception:
        pass


# ---------------------------------------------------------------- seeding the live scope (front agent runs this)
def apply_crewmotive_patch(sid=None, write=True):
    """Merge the companion profile-layer patch into <scope>/crew_motives.json (backup first). Idempotent."""
    import crewmotive as CM
    with open(CREW_PATCH, encoding="utf8") as fh:
        patch = json.load(fh)
    st = CM.load(sid, create=False)
    if not st:
        return {"applied": False, "why": "crew_motives.json not found"}
    m = CM.member(st, patch.get("member", ""))
    ap = m.setdefault("autopilot", {})
    changed = []
    for k, v in patch["autopilot_add"].items():
        if ap.get(k) != v:
            ap[k] = v
            changed.append(k)
    for k in ("identity",):
        for item in patch.get("identity_add", []):
            if item not in ap.setdefault(k, []):
                ap[k].append(item); changed.append("identity+")
    if patch.get("hooks_add"):
        for h in patch["hooks_add"]:
            if h not in m.setdefault("hooks", []):
                m["hooks"].append(h); changed.append("hooks+")
    if changed and write:
        p = CM.path(sid)
        import shutil
        shutil.copy2(p, p + ".bak-20261102-reactive")
        CM._log(st, "patch", "reactive profile layer merged into the companion's autopilot (FB-50)")
        CM.save(st, sid)
    return {"applied": bool(changed), "changed": changed}
