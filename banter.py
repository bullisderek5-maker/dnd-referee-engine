#!/usr/bin/env python3.11
"""banter.py (FB-163): PARTY BANTER, BG3 style, for EVERY campaign scope that enables reactive companions.

Companions (and present NPCs with a profile) talk to each other, unprompted, from who they are: witty back-and-forth while walking, a hope or worry before a plan runs,
reactions after big moments.  One beat = 0 or 1 EXCHANGE of 2-4 short lines between two people:
  companion <-> companion,
  companion -> a PLAYER CHARACTER (a remark AT them; the engine never speaks or acts for a PC: the floor goes back to the player),
  companion <-> a present NPC with a profile (light, low odds).
Content is DATA: public profile fields (temperament, flare, likes, dislikes, backstory, voice), reactive approval `toward` each other (design open item 4),
current mood/tone, and the last few logged beats.  Fair, logged dice (private hash-chained <scope dir>/banter_dice.jsonl, never the live audit log) decide whether
banter fires, who speaks to whom, how many lines, the stance and the seed.

GENERAL METHOD HERE; CAMPAIGN VALUES IN EACH SCOPE'S campaign_cfg.json `banter` block (FB-123): hub PCs, interval, cooldowns, fire odds, pair weights, caps.
State: <scope dir>/banter.json (DM-only bookkeeping: play clock, cooldown, pending trigger, recent beats, per-speaker daily counts, log).
Bounds: never decide or act for a player character; never reveal DM-only fields (secret, agenda, *_dm_only, arcs); feelings only for anticipation; cooldown;
no banter while an encounter is active.  Everything here is DM-ONLY except the lines the narrator voices.
"""
import os, sys, json, time, copy

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
FILE = "banter.json"
TRIGGERS = ("travel", "enter", "post_fight", "post_social", "plan", "interval", "manual")
HOOK_COMMANDS = {"check", "say", "read", "turn", "search", "advance-time", "travel", "plan-next", "plan-set", "encounter-end", "enter-area", "pack-enter", "scene", "destination", "time", "rest"}
ENTER_COMMANDS = {"enter-area", "pack-enter", "scene"}
RECORD_COMMANDS = {"check", "say", "read", "search", "travel", "encounter-end", "enter-area", "pack-enter", "scene", "plan-set", "rest", "turn"}
PUBLIC_FIELDS = ("pronouns", "temperament", "flare", "moods", "likes", "dislikes", "backstory", "voice", "problem", "religion")
DEFAULTS = {
    "enabled": True, "hub_pcs": None, "interval_minutes": 20, "idle_cap_minutes": 6, "cooldown_minutes": 6, "cooldown_beats": 2, "travel_min_minutes": 30,
    "fire_pct": {"travel": 70, "enter": 55, "post_fight": 75, "post_social": 45, "plan": 65, "interval": 85, "manual": 100},
    "pair_weights": {"companion_companion": 5, "companion_pc": 3, "companion_npc": 1},
    "lines_weights": {"2": 5, "3": 3, "4": 1}, "daily_cap_per_speaker": 12, "npc_from_scene_notables": True, "recent_cap": 8, "log_cap": 300,
}
# stance pools by how the speaker feels about the person addressed (reactive `toward`, -100..100)
RELATION_STANCES = [
    (30, {"tease_fond": 3, "support": 2, "confide": 1, "worry_for": 1}),
    (10, {"tease_fond": 2, "quip": 2, "support": 2, "curious": 1}),
    (-10, {"quip": 2, "curious": 2, "observe": 2, "needle": 1}),
    (-30, {"needle": 3, "complain": 2, "quip": 1, "grudging": 1}),
    (-101, {"jab": 3, "complain": 2, "cold_shoulder": 1}),
]
STANCE_INTENTS = {
    "tease_fond": "a fond jab at {to}, the kind you only aim at a friend",
    "support": "backs {to} up, warmly and briefly",
    "confide": "a small honest admission to {to}, voice dropped",
    "worry_for": "frets out loud about {to}",
    "quip": "a quick dry joke about the moment, aimed at {to}",
    "curious": "asks {to} a real question, out of plain curiosity",
    "observe": "remarks on something to {to}, half to themselves",
    "needle": "a pointed little needle at {to}: not cruel, not friendly",
    "complain": "complains to {to} about something that bothers them",
    "grudging": "a grudging half-compliment to {to}",
    "jab": "an open jab at {to}; the dislike shows",
    "cold_shoulder": "answers {to} shortly, or pointedly talks past them",
    "grumble": "grumbles at {to}; the low mood colours it",
    "fret": "nerves show: a worried aside to {to}",
    "comeback": "answers back to {to}, keeping the bit going (or losing it)",
    "last_word": "a closing line to {to} that ends the exchange",
    "hope": "voices a hope about what is about to happen, from who they are (a feeling, never knowledge)",
    "worry": "voices a worry about the plan, from who they are (a feeling, never DM knowledge)",
    "doubt": "doubts the plan out loud, once, without refusing it",
    "eager": "is keen on the plan for their own reasons",
}
TRIGGER_TOPIC = {"travel": "the walk itself: the road, the weather, sore feet, the company", "enter": "the new place they just walked into", "post_fight": "the fight that just ended",
                 "post_social": "how that conversation just went", "plan": "the plan about to run", "interval": "whatever is on their mind right now", "manual": "the moment"}
ROLLER_FACTORY = None          # tests inject a fake / seeded roller
NOW = None                     # tests inject a clock (callable -> epoch seconds)


class BanterError(Exception):
    pass


# ---------------------------------------------------------------- scope, config, files
def _rx():
    import reactive
    return reactive


def _scope():
    import scope
    return scope


def sid():
    return _rx()._sid()


def cfg(s=None):
    out = copy.deepcopy(DEFAULTS)
    try:
        raw = _scope().campaign_cfg(s or sid()).get("banter") or {}
    except Exception:
        raw = {}
    for k, v in raw.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = dict(out[k], **v)
        else:
            out[k] = v
    return out


def gated(s=None):
    """On wherever reactive companions are on (any scope) and the scope's banter block is not disabled."""
    try:
        return bool(_rx().gated(s)) and bool(cfg(s).get("enabled", True))
    except Exception:
        return False


def now():
    return NOW() if NOW else time.time()


def path(s=None):
    return os.path.join(_scope().scope_dir(s or sid()), FILE)


def dice_log_path(s=None):
    return os.path.join(_scope().scope_dir(s or sid()), "banter_dice.jsonl")


def roller(s=None):
    if ROLLER_FACTORY:
        return ROLLER_FACTORY()
    import dice
    os.makedirs(os.path.dirname(dice_log_path(s)), exist_ok=True)
    return dice.Roller(log=dice.AuditLog(dice_log_path(s)))


def new_state():
    return {"dm_only": True, "schema": 1, "scope": sid(), "beat": 0, "play_min_since_line": 0.0, "last_cmd_real": None, "last_banter_real": None, "last_banter_beat": -99,
            "pending": None, "recent": [], "spoke_day": {}, "log": []}


def load(s=None):
    try:
        with open(path(s), encoding="utf8") as fh:
            st = json.load(fh)
        for k, v in new_state().items():
            st.setdefault(k, v)
        return st
    except Exception:
        return new_state()


def save(st, s=None):
    p = path(s)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def _log(st, kind, text, **kw):
    st.setdefault("log", []).append(dict({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": text}, **kw))
    cap = int(cfg().get("log_cap", 300))
    if len(st["log"]) > cap:
        del st["log"][:len(st["log"]) - cap]


# ---------------------------------------------------------------- who is who (public data only)
def _cfgobj(s=None):
    try:
        return _scope().campaign_cfg(s or sid())
    except Exception:
        return {}


def short_name(pid, s=None):
    c = _cfgobj(s)
    try:
        names = dict(c.get("strip_names") or {})
        for r in c.get("party_roster") or []:
            names.setdefault(r["id"], str(r.get("name", r["id"])).split()[0])
    except Exception:
        names = {}
    if pid in names:
        return names[pid]
    return pid.split("_")[0].capitalize()


def hub_pcs(s=None):
    ids = cfg(s).get("hub_pcs")
    return list(ids) if ids else _rx().hub_ids(s)


def _voice_profiles(s=None):
    try:
        with open(os.path.join(_scope().scope_dir(s or sid()), "voice_profiles.json"), encoding="utf8") as fh:
            v = json.load(fh)
        return v.get("profiles", v) if isinstance(v, dict) else {}
    except Exception:
        return {}


def _strip_dm(d):
    if isinstance(d, dict):
        return {k: _strip_dm(v) for k, v in d.items() if "dm_only" not in str(k) and k not in ("secret", "secrets", "agenda", "side", "arc", "romance", "join", "perk", "cue")}
    if isinstance(d, list):
        return [_strip_dm(x) for x in d]
    return d


def _voice_text(v):
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        bits = []
        if v.get("traits"):
            bits.append(", ".join(map(str, v["traits"])))
        for k in ("syntax", "accent"):
            if v.get(k):
                bits.append(str(v[k] if not isinstance(v[k], dict) else v[k].get("notes", "")))
        if v.get("words"):
            bits.append("words: " + " / ".join(map(str, v["words"][:3])))
        return "; ".join(b for b in bits if b)
    return ""


def public_profile(pid, rx_comp=None, s=None):
    """Only fields a player could learn by travelling with them. Never secret/agenda/side/arc/*_dm_only."""
    s = s or sid()
    p = {"id": pid, "name": short_name(pid, s)}
    fn = os.path.join(ENGINE_DIR, "pcs", "campaign_sheets", s, "companions", f"{pid}_profile.json")
    try:
        with open(fn, encoding="utf8") as fh:
            raw = json.load(fh)
        for k in PUBLIC_FIELDS:
            if raw.get(k):
                p[k] = _strip_dm(raw[k])
        p["_file_name"] = (str(raw.get("name") or "").split() or [None])[0]
    except Exception:
        pass
    if rx_comp:
        rp = rx_comp.get("profile", {})
        p.setdefault("likes", list(rp.get("likes") or []))
        p.setdefault("dislikes", list(rp.get("dislikes") or []))
        if not p.get("voice") and rp.get("voice"):
            p["voice"] = rp["voice"]
        p["_rx_name"] = rp.get("short")
        p["tells"] = list((rp.get("ambient") or {}).get("lines") or []) + list((rp.get("baseline") or {}).get("tells") or [])
    vp = _voice_profiles(s).get(pid) or {}
    if vp:
        if not p.get("temperament") and (vp.get("personality") or {}).get("label"):
            p["temperament"] = vp["personality"]["label"]
        if not p.get("voice"):
            p["voice"] = "; ".join(x for x in [(vp.get("syntax") or {}).get("notes", ""), "words: " + " / ".join(vp.get("favored_words", [])[:3]) if vp.get("favored_words") else ""] if x)
    p["voice"] = _voice_text(p.get("voice"))
    fallback = p.pop("_rx_name", None) or p.pop("_file_name", None)
    p.pop("_file_name", None)
    if not _has_short_name(pid, s) and fallback:                       # config names win; else the profile's own short name
        p["name"] = str(fallback)
    return p


def _has_short_name(pid, s=None):
    c = _cfgobj(s)
    try:
        return pid in (c.get("strip_names") or {}) or any(r.get("id") == pid for r in (c.get("party_roster") or []))
    except Exception:
        return False


def npc_profile(nid, game=None, s=None):
    """A present NPC with a profile: voice_profiles.json entry, a companion profile file, or (if allowed) a scene notable's public look/attitude."""
    s = s or sid()
    vp = _voice_profiles(s).get(nid)
    fn = os.path.join(ENGINE_DIR, "pcs", "campaign_sheets", s, "companions", f"{nid}_profile.json")
    if vp or os.path.exists(fn):
        p = public_profile(nid, None, s)
        if vp:
            p["name"] = str(vp.get("name", p["name"])).split(" (")[0]
        p["kind"] = "npc"
        return p
    for n in (((game or {}).get("scene") or {}).get("notable") or []):
        if n.get("id") == nid and cfg(s).get("npc_from_scene_notables", True):
            return {"id": nid, "name": n.get("name", nid), "kind": "npc", "temperament": f"{n.get('look', '')}; seems {n.get('attitude', 'neutral')}", "doing": n.get("doing"),
                    "likes": [], "dislikes": [], "voice": ""}
    return None


def present_npcs(game, with_ids=None, s=None):
    ids = list(with_ids or [])
    if not ids:
        ids = [n.get("id") for n in (((game or {}).get("scene") or {}).get("notable") or []) if n.get("id")]
    out = {}
    for nid in ids:
        p = npc_profile(nid, game, s)
        if p:
            out[nid] = p
    return out


def present_pcs(s=None):
    ids = hub_pcs(s)
    try:
        import party as PT, pov as PV
        if PT.gated() and PT.exists():
            pst = PT.load(create=False)
            here = set(PV.present_ids(pst))
            keep = [i for i in ids if i not in pst["members"] or i in here]
            return keep or ids
    except Exception:
        pass
    return ids


def speakers(rx_st, combat=False, day=0, bst=None, s=None):
    """Engine-run companions on screen (controller autopilot), not silent, under the daily banter cap."""
    RX = _rx()
    cap = int(cfg(s).get("daily_cap_per_speaker", 12))
    out, blocked = [], []
    for cid, c in rx_st["companions"].items():
        if not c.get("active", True):
            continue
        ctrl = RX.controller(rx_st, cid, combat)
        if ctrl != "autopilot":
            blocked.append({"id": cid, "why": f"controller {ctrl}"}); continue
        if c.get("silent"):
            blocked.append({"id": cid, "why": "silent"}); continue
        if bst and int((bst["spoke_day"].get(cid) or {}).get(str(day), 0)) >= cap:
            blocked.append({"id": cid, "why": "daily banter cap"}); continue
        out.append(cid)
    return out, blocked


# ---------------------------------------------------------------- content
def relation(rx_st, a, b):
    c = rx_st["companions"].get(a)
    if not c:
        return 0
    if b in c.get("toward", {}):
        return int(c["toward"][b])
    if b in hub_pcs():
        return int(c.get("approval", 0))
    return 0


def stance_pool(rel, mood=None, tone=None):
    pool = {}
    for lo, p in RELATION_STANCES:
        if rel >= lo:
            pool = dict(p); break
    if mood in ("cold", "wary"):
        pool["grumble"] = pool.get("grumble", 0) + 2
    if tone in ("scared", "brittle"):
        pool["fret"] = pool.get("fret", 0) + 2
    return pool


def _first_sentence(t):
    t = str(t or "").strip()
    for sep in (". ", "! ", "? "):
        if sep in t:
            return t.split(sep)[0] + sep.strip()
    return t[:160]


def recent_events(bst, rx_st, n=4):
    out = [r["text"] for r in bst.get("recent", [])[-n:]]
    mem = []
    fresh = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now() - 6 * 3600))       # only memories from this sitting (last 6 real hours)
    hubs = set(hub_pcs())
    for cid, c in rx_st["companions"].items():
        for m in c.get("memory", [])[-2:]:
            if str(m.get("at", "")) < fresh:
                continue
            act = m.get("actor")
            act = _rx().hub_label() if act in ("pc", "player", "party", "owner") and "pc" not in hubs else short_name(act) if act else "someone"
            note = m.get("note") if m.get("note") and str(m.get("note")).lower() not in ("none", "-") else ""
            mem.append((m.get("at", ""), f"{m['kind'].replace('_', ' ')} (by {act})" + (f": {note}" if note else "")))
    out += [t for _, t in sorted(mem)[-2:]]
    return out[-n:]


def _topics(rl, sp, to_prof, trigger, recent, text, tags, game):
    """{topic key: (weight, seed text)} for an opener."""
    T = {}
    nm = to_prof.get("name", "")
    if recent:
        T["recent"] = (3, f"what just happened: {recent[-1]}")
    for d in sp.get("dislikes") or []:
        if nm and nm.split()[0].lower() in str(d).lower():
            T["dislike_target"] = (5, f"something about {nm} that {sp['name']} can't stand: {d}")
    for l in sp.get("likes") or []:
        if nm and nm.split()[0].lower() in str(l).lower():
            T["like_target"] = (5, f"something about {nm} that {sp['name']} likes: {l}")
    words = (str(text or "") + " " + " ".join(tags or [])).lower()
    for key, lst in (("dislike", sp.get("dislikes") or []), ("like", sp.get("likes") or [])):
        for x in lst:
            hit = any(w for w in str(x).lower().replace("'", " ").split() if len(w) > 3 and w in words)
            if hit:
                T[key + "_scene"] = (6, f"{'a thing they dislike' if key == 'dislike' else 'a thing they like'} is right here: {x}")
    for key, lst, word in (("dislike", sp.get("dislikes") or [], "can't stand"), ("like", sp.get("likes") or [], "likes")):
        if lst and key not in T:
            k, *_ = rl.draw({str(i): 1 for i in range(len(lst))}, who="banter", context=f"{sp['id']} {key} to bring up")
            T[key] = (2, f"something {sp['name']} {word}: {lst[int(k)]}")
    quirk = to_prof.get("flare") or to_prof.get("temperament")
    if quirk:
        T["target_quirk"] = (2, f"{nm}'s way: {_first_sentence(quirk)}")
    bs = _first_sentence(sp.get("backstory"))
    if bs and "dm-only" not in bs.lower() and "build file" not in bs.lower() and "isn't everything" not in bs.lower():
        T["past"] = (1, f"{sp['name']}'s own past, in passing: {bs}")
    sc = (game or {}).get("scene") or {}
    if sc.get("place") or text or tags:
        T["scene"] = (2, "the place/moment: " + ", ".join(x for x in [sc.get("place"), sc.get("room_mood"), text, ",".join(tags or [])] if x))
    T["trigger"] = (2, TRIGGER_TOPIC.get(trigger, "the moment"))
    return {k: v for k, v in T.items() if v}


def _tell(rl, prof, who):
    pool = [str(x) for x in (prof.get("tells") or [])] + ([str(prof["flare"])] if prof.get("flare") else [])
    if not pool:
        return None
    k, *_ = rl.draw({str(i): 1 for i in range(len(pool))}, who="banter", context=f"{who} tell")
    return _first_sentence(pool[int(k)])


def _line(rl, speaker, sp_prof, to, to_prof, stance, seed, mood=None, kind="companion"):
    return {"speaker": speaker, "speaker_name": sp_prof.get("name"), "speaker_kind": kind, "to": to, "to_name": to_prof.get("name"), "stance": stance,
            "intent": STANCE_INTENTS.get(stance, stance).format(to=to_prof.get("name", to)), "seed": seed, "tell": _tell(rl, sp_prof, speaker),
            "voice": sp_prof.get("voice") or "", "mood": mood, "max_sentences": 2}


def _mood(rx_st, cid):
    try:
        m = _rx().mood_of(rx_st, cid)
        return m["word"], m["tone"]
    except Exception:
        return None, None


def _risk_weight(rx_st, cid):
    try:
        return int(rx_st["companions"][cid]["profile"]["values"].get("risk", 0))
    except Exception:
        return 0


# ---------------------------------------------------------------- cooldown / triggers
def cooldown_left(bst, c, t_now, trigger=None):
    """-> seconds of real-time cooldown left (0 = free). `plan` uses half the cooldown; it is the most time-critical."""
    if bst.get("last_banter_real") is None:
        return 0
    cd = float(c.get("cooldown_minutes", 6)) * 60 * (0.5 if trigger == "plan" else 1.0)
    left = cd - (t_now - float(bst["last_banter_real"]))
    beats_ok = bst.get("beat", 0) - bst.get("last_banter_beat", -99) >= int(c.get("cooldown_beats", 2)) or trigger == "plan"
    if left <= 0 and beats_ok:
        return 0
    return max(1, int(left)) if left > 0 else 1


# ---------------------------------------------------------------- the beat
def due(bst, rx_st, rl, trigger=None, tags=None, text="", combat=False, day=0, game=None, with_ids=None, force=False, t_now=None):
    """-> a DM-only BANTER packet with 0 or 1 exchange (2-4 lines; a plan beat may be 1-2). Commits cooldown/caps/play clock when lines are returned."""
    c = cfg()
    t_now = now() if t_now is None else t_now
    trigger = trigger or bst.get("pending") or "manual"
    if trigger not in TRIGGERS:
        raise BanterError(f"unknown trigger {trigger!r}; known: {', '.join(TRIGGERS)}")
    tags = [x.strip() for x in (tags.split(",") if isinstance(tags, str) else (tags or [])) if str(x).strip()]
    pk = {"type": "BANTER", "dm_only": True, "trigger": trigger, "lines": [], "blocked": [], "pair": None,
          "rule": ("Voice these AFTER the player's beat (the DM's words first), each line 1-2 sentences in that character's own voice, from stance + intent + seed + tell. "
                   "Never voice, decide or act for a player character: a remark TO a PC ends with the floor back to that player. Zero lines is normal; never invent a line. "
                   "Never read stance, approval or seeds aloud. Feelings only, never DM secrets.")}
    if combat:
        pk["blocked"].append({"why": "combat: no banter while an encounter is active"})
        return pk
    left = cooldown_left(bst, c, t_now, trigger)
    if left and not force:
        pk["blocked"].append({"why": f"cooldown: about {left // 60 + 1} real minute(s) or a couple of beats to go"})
        return pk
    spk, bl = speakers(rx_st, combat, day, bst)
    pk["blocked"] += bl
    if not spk:
        pk["blocked"].append({"why": "no engine-run companion on screen"})
        return pk
    p = float(c["fire_pct"].get(trigger, 50))
    key, *_ = rl.draw({"fire": p, "hold": max(0.0, 100.0 - p)} if p < 100 else {"fire": 1}, who="banter", context=f"banter fires? trigger={trigger} p={p:.0f}%")
    pk["roll"] = {"p": p, "result": key}
    if key != "fire":
        bst["pending"] = None
        _log(bst, "hold", f"{trigger}: held (p {p:.0f}%)")
        return pk
    pcs = present_pcs()
    npc_ids = [w for w in (with_ids or []) if w not in rx_st["companions"] and w not in pcs]
    npcs = present_npcs(game, with_ids=npc_ids) if (npc_ids or trigger not in ("travel", "post_fight")) else {}      # on the road / after a fight only a named NPC joins in
    profs = {cid: public_profile(cid, rx_st["companions"][cid]) for cid in spk}
    pc_profs = {pid: public_profile(pid) for pid in pcs}
    recent = recent_events(bst, rx_st)
    # who speaks first: talkers with strong feelings and moods talk more
    sw = {}
    for cid in spk:
        cc = rx_st["companions"][cid]
        feel = sum(abs(v) for v in cc.get("toward", {}).values()) / 10.0 + abs(cc.get("approval", 0)) / 10.0
        used = int((bst["spoke_day"].get(cid) or {}).get(str(day), 0))
        sw[cid] = max(1.0, 10.0 + feel - 2 * used)
    if with_ids:
        forced = [w for w in with_ids if w in spk]
        if forced:
            sw = {w: sw[w] for w in forced}
    a, *_ = rl.draw(sw, who="banter", context="who starts the banter")
    if trigger == "plan":
        return _commit(bst, pk, _plan_lines(rl, rx_st, a, profs, spk, pcs, pc_profs, text, tags, recent), a, day, t_now, "plan")
    pair_w = {}
    if len(spk) >= 2:
        pair_w["companion_companion"] = float(c["pair_weights"].get("companion_companion", 5))
    if pcs:
        pair_w["companion_pc"] = float(c["pair_weights"].get("companion_pc", 3))
    if npcs:
        pair_w["companion_npc"] = float(c["pair_weights"].get("companion_npc", 1)) * (3 if with_ids else 1)
    if not pair_w:
        pk["blocked"].append({"why": "nobody to talk to"})
        return pk
    pair, *_ = rl.draw(pair_w, who="banter", context=f"banter pair type ({a} starts)")
    if pair == "companion_companion":
        pool = {cid: 1.0 + abs(relation(rx_st, a, cid)) / 10.0 for cid in spk if cid != a}
        b, *_ = rl.draw(pool, who="banter", context=f"{a} talks to whom")
        b_prof, b_kind = profs[b], "companion"
    elif pair == "companion_pc":
        pool = {pid: 1.0 + abs(relation(rx_st, a, pid)) / 10.0 for pid in pcs}
        b, *_ = rl.draw(pool, who="banter", context=f"{a} remarks to which player character")
        b_prof, b_kind = pc_profs[b], "pc"
    else:
        b, *_ = rl.draw({n: 1 for n in npcs}, who="banter", context=f"{a} trades words with which present NPC")
        b_prof, b_kind = npcs[b], "npc"
    pk["pair"] = {"type": pair, "a": a, "b": b}
    lines = []
    ma, ta = _mood(rx_st, a)
    rel_ab = relation(rx_st, a, b)
    s1, *_ = rl.draw(stance_pool(rel_ab, ma, ta), who="banter", context=f"{a} stance toward {b} (rel {rel_ab})")
    tops = _topics(rl, profs[a], b_prof, trigger, recent, text, tags, game)
    tk, *_ = rl.draw({k: v[0] for k, v in tops.items()}, who="banter", context=f"{a} opener topic")
    lines.append(_line(rl, a, profs[a], b, b_prof, s1, tops[tk][1], ma))
    if b_kind == "pc":
        others = [x for x in spk if x != a]
        if others:
            k2, *_ = rl.draw({"floor": 3, "chime": 2}, who="banter", context=f"after {a}'s remark to {b}: leave the floor or a second companion chimes in")
            if k2 == "chime":
                o = others[0] if len(others) == 1 else rl.draw({x: 1 for x in others}, who="banter", context="who chimes in")[0]
                mo, to_ = _mood(rx_st, o)
                s2, *_ = rl.draw(stance_pool(relation(rx_st, o, a), mo, to_), who="banter", context=f"{o} stance toward {a}")
                lines.append(_line(rl, o, profs[o], a, profs[a], s2, f"reacts to {profs[a]['name']}'s remark, from {profs[o]['name']}'s angle: {_angle(profs[o])}", mo))
        pk["player_floor"] = {"pc": b, "note": f"The remark is AT {b_prof.get('name')}; stop there. The player answers (or not). Never voice {b_prof.get('name')}."}
    else:
        n, *_ = rl.draw(dict(c.get("lines_weights") or {"2": 5, "3": 3, "4": 1}), who="banter", context=f"exchange length {a}<->{b}")
        n = max(2, min(4, int(n)))
        mb, tb = (_mood(rx_st, b) if b_kind == "companion" else (None, None))
        rel_ba = relation(rx_st, b, a) if b_kind == "companion" else 0
        s2, *_ = rl.draw(stance_pool(rel_ba, mb, tb), who="banter", context=f"{b} stance back toward {a} (rel {rel_ba})")
        lines.append(_line(rl, b, b_prof, a, profs[a], s2, f"answers from {b_prof.get('name')}'s own angle: {_angle(b_prof)}", mb, b_kind))
        if n >= 3:
            lines.append(_line(rl, a, profs[a], b, b_prof, "comeback", f"{profs[a]['name']} keeps it going; leans on: {_angle(profs[a])}", ma))
        if n >= 4:
            lines.append(_line(rl, b, b_prof, a, profs[a], "last_word", "the last word; the exchange ends here", mb, b_kind))
    return _commit(bst, pk, lines, a, day, t_now, pair, extra_speakers=[ln["speaker"] for ln in lines if ln["speaker_kind"] == "companion"])


def _angle(prof):
    bits = [x for x in [_first_sentence(prof.get("temperament")), ("likes " + ", ".join(map(str, (prof.get("likes") or [])[:2]))) if prof.get("likes") else "",
                        ("dislikes " + ", ".join(map(str, (prof.get("dislikes") or [])[:2]))) if prof.get("dislikes") else ""] if x]
    return "; ".join(bits) or "their own temperament"


def _plan_lines(rl, rx_st, a, profs, spk, pcs, pc_profs, text, tags, recent):
    """`plan` trigger: one companion voices a hope or worry about the plan from their profile (risk axis, mood, likes/dislikes that the plan touches)."""
    risk = _risk_weight(rx_st, a)
    ma, ta = _mood(rx_st, a)
    pool = {"worry": 2 + max(0, -risk), "doubt": 1 + max(0, -risk) // 2, "hope": 2 + max(0, risk), "eager": 1 + max(0, risk)}
    if ma in ("cold", "wary") or ta in ("scared", "brittle"):
        pool["worry"] += 2
    st_, *_ = rl.draw(pool, who="banter", context=f"{a} feeling about the plan (risk {risk:+d}, mood {ma})")
    words = (str(text or "") + " " + " ".join(tags or [])).lower()
    touch = [x for x in (profs[a].get("dislikes") or []) + (profs[a].get("likes") or []) if any(w in words for w in str(x).lower().split() if len(w) > 3)]
    hub = None                                                      # a plan feeling is said to the whole party, never to one PC
    to_prof = {"name": "the party"}
    seed = f"the plan: {text or ', '.join(tags) or 'what the party is about to do'}" + (f"; it touches what they feel about: {', '.join(map(str, touch[:2]))}" if touch else f"; from: {_angle(profs[a])}")
    lines = [_line(rl, a, profs[a], hub or "party", to_prof, st_, seed, ma)]
    others = [x for x in spk if x != a]
    if others:
        k, *_ = rl.draw({"alone": 3, "reply": 2}, who="banter", context="does another companion answer the plan worry")
        if k == "reply":
            o = others[0] if len(others) == 1 else rl.draw({x: 1 for x in others}, who="banter", context="who answers")[0]
            mo, to_ = _mood(rx_st, o)
            s2, *_ = rl.draw(stance_pool(relation(rx_st, o, a), mo, to_), who="banter", context=f"{o} answers {a} about the plan")
            lines.append(_line(rl, o, profs[o], a, profs[a], s2, f"answers {profs[a]['name']}'s feeling about the plan, from: {_angle(profs[o])}", mo))
    return lines


def _commit(bst, pk, lines, a, day, t_now, pair, extra_speakers=None):
    pk["lines"] = lines
    if pk.get("pair") is None:
        pk["pair"] = {"type": pair, "a": a, "b": lines[0]["to"] if lines else None}
    if lines:
        bst["last_banter_real"] = t_now
        bst["last_banter_beat"] = bst.get("beat", 0)
        bst["play_min_since_line"] = 0.0
        bst["pending"] = None
        for sp in set(extra_speakers or [ln["speaker"] for ln in lines if ln["speaker_kind"] == "companion"]):
            d = bst["spoke_day"].setdefault(sp, {})
            d[str(day)] = int(d.get(str(day), 0)) + 1
        _log(bst, "banter", f"{pk['trigger']}: {pair} " + " / ".join(f"{ln['speaker']}->{ln['to']}:{ln['stance']}" for ln in lines))
    return pk


# ---------------------------------------------------------------- the hook (cli.emit): a read-mostly PEEK
def detect_trigger(command, raw_facts, args, c, bst, out):
    if command == "encounter-end":
        return "post_fight"
    if command == "plan-set":
        return "plan"
    if command in ENTER_COMMANDS:
        return "enter"
    if command == "travel":
        return "travel"
    if command == "advance-time":
        try:
            import clock
            amt = getattr(args, "amount", 0)
            secs = clock.parse_amount(amt) if isinstance(amt, str) else int(amt)
            if secs >= float(c.get("travel_min_minutes", 30)) * 60:
                return "travel"
        except Exception:
            pass
    if command in ("say", "read"):
        for f in raw_facts or []:
            if isinstance(f, dict) and (f.get("natural") in (1, 20) or f.get("manner_change") or f.get("type") == "ABUSE_DEFIANCE"):
                return "post_social"
    if float(bst.get("play_min_since_line", 0)) >= float(c.get("interval_minutes", 20)):
        return "interval"
    return None


def on_emit(ctx, command, raw_facts, out=None):
    """Keep the play clock, remember recent beats, and attach a DM-only `banter` PEEK when a trigger is live and off cooldown. No dice here.
    Never changes the command's other output. Inert unless reactive companions are on in this scope and reactive.json exists. Never raises."""
    try:
        if out is None or not out.get("ok", True) or command not in HOOK_COMMANDS or not gated() or not _rx().exists():
            return
        c = cfg()
        bst = load()
        t = now()
        if bst.get("last_cmd_real") is not None:
            gap = max(0.0, t - float(bst["last_cmd_real"]))
            bst["play_min_since_line"] = round(float(bst.get("play_min_since_line", 0)) + min(gap, float(c.get("idle_cap_minutes", 6)) * 60) / 60.0, 2)
        bst["last_cmd_real"] = t
        bst["beat"] = int(bst.get("beat", 0)) + 1
        if (out.get("reactive") or {}).get("lines"):                      # a companion just spoke: the interval clock restarts
            bst["play_min_since_line"] = 0.0
        if command in RECORD_COMMANDS and out.get("summary"):
            bst["recent"] = (bst.get("recent", []) + [{"cmd": command, "text": str(out["summary"])[:160]}])[-int(c.get("recent_cap", 8)):]
        stt = getattr(ctx, "st", None) or {}
        if bool((stt.get("encounter") or {}).get("active")):
            save(bst)
            return
        trig = detect_trigger(command, raw_facts, getattr(ctx, "args", None), c, bst, out)
        if trig and (bst.get("pending") is None or trig in ("post_fight", "plan")):
            bst["pending"] = trig
        trig = bst.get("pending")
        if trig and not cooldown_left(bst, c, t, trig):
            out["banter"] = {"type": "BANTER_DUE_PEEK", "dm_only": True, "trigger": trig,
                             "call": f"after you narrate this beat, run `cli.py banter due --trigger {trig}` (it rolls whether anyone talks; zero lines is normal)"}
        save(bst)
    except Exception:
        pass


# ---------------------------------------------------------------- CLI
def cmd_banter(ctx, a):
    def res(ok, summary, facts=None, **kw):
        print(json.dumps({"ok": ok, "command": "banter", "summary": summary, "facts": facts or [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
        return 0 if ok else 2
    if not gated():
        return res(False, f"banter needs reactive companions enabled in the active scope (active: {sid()!r})")
    RX = _rx()
    g, combat, day = {}, False, 0
    try:
        import cli_v2
        pst, g = cli_v2.sess_of(ctx).peek()
        combat = bool((pst.get("encounter") or {}).get("active"))
        day = int(g.get("t", 0) // 86400)
    except Exception:
        pass
    if getattr(a, "t", None) is not None:
        day = int(a.t // 86400)
    bst = load()
    if a.action == "config":
        return res(True, f"banter config for {sid()} (DM-only)", [{"type": "banter_config", "dm_only": True, "scope": sid(), "config": cfg(), "hub_pcs": hub_pcs(),
                                                                    "hub_label": RX.hub_label(), "reactive_tuning": RX._tuning()}])
    if a.action == "status":
        rx = RX.load(create=False) if RX.exists() else None
        spk, bl = speakers(rx, combat, day, bst) if rx else ([], [])
        c = cfg()
        return res(True, f"banter: pending {bst.get('pending')}, {bst.get('play_min_since_line', 0):.0f} play-min since a companion line (interval {c['interval_minutes']})",
                   [{"type": "banter_status", "dm_only": True, "pending": bst.get("pending"), "play_min_since_line": bst.get("play_min_since_line"),
                     "cooldown_left_s": cooldown_left(bst, c, now(), bst.get("pending")), "speakers": spk, "blocked": bl, "combat": combat, "recent": bst.get("recent", [])[-4:],
                     "spoke_today": {k: v.get(str(day), 0) for k, v in bst.get("spoke_day", {}).items()}, "last": bst.get("log", [])[-3:]}])
    if a.action == "due":
        if not RX.exists():
            return res(False, "reactive.json not seeded in this scope (run `reactive init` first)")
        rx = RX.load(create=False)
        with_ids = [x.strip().lower() for x in (a.with_ or "").split(",") if x.strip()]
        try:
            pk = due(bst, rx, roller(), trigger=a.trigger, tags=a.tags, text=a.text or "", combat=combat, day=day, game=g, with_ids=with_ids, force=a.force)
        except BanterError as e:
            return res(False, str(e))
        save(bst)
        return res(True, f"banter ({pk['trigger']}): {len(pk['lines'])} line(s) (DM-only)", [], banter=pk)
    return res(False, f"unknown banter action {a.action}")


def register(add):
    """cli.build_parser calls this once: `banter due|status|config`."""
    s = add("banter", lambda ctx, a: cmd_banter(ctx, a), help="FB-163: party banter (BG3 style) - companions talk to each other, to PCs and to present NPCs (DM-only packet)")
    s.add_argument("action", choices=["due", "status", "config"])
    s.add_argument("--trigger", choices=list(TRIGGERS), default=None, help="due: travel|enter|post_fight|post_social|plan|interval|manual (default: the pending hook trigger, else manual)")
    s.add_argument("--tags", default=None, help="due: scene tags a,b")
    s.add_argument("--text", default=None, help="due: scene words / the plan text")
    s.add_argument("--with", dest="with_", default=None, help="due: ids to involve (a companion to start, or a present NPC id)")
    s.add_argument("--force", action="store_true", help="due: ignore the cooldown (the fire roll still happens)")
    s.add_argument("--t", type=int, default=None)
    return s
