#!/usr/bin/env python3.11
"""offscreen.py (FB-42): OFFSCREEN AGENCY for absent-player PCs (the DM's ruling: a playable character is never dormant).
Scope: demo_harbor ONLY.  a playable companion is alive off-screen while its owner is absent: as in-game time passes, fair logged dice
create OFFSCREEN EVENTS (tavern, flirtation, gossip, performance, trouble, finds, debts/enemies, DM-only hooks).  Each is stored
DM-ONLY with a separate reveal_to_player text that the narrator voices (dm_loop 000c) when the hero finds him.
State: <scope dir>/offscreen.json (dm_only).  Seed/tables: packs/demo_harbor/_dm_only/offscreen_seed.json.
SAFETY: never kills, no irreversible deals, never touches the sealed order, own purse only (never ship chest / party gold, unless tips_to_chest is turned on),
big choices set needs_review.  Every random choice goes through the engine Roller (logged).  PLAYER-SAFE API: player_view(), reveal().
"""
import os, sys, json, time

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
FILE = "offscreen.json"
SEED = os.path.join(ENGINE_DIR, "packs", SCOPE_ID, "_dm_only", "offscreen_seed.json")
TIMELINE = os.path.join(ENGINE_DIR, "packs", SCOPE_ID, "timeline.json")
HOUR = 3600


class OffscreenError(Exception):
    pass


def _scope():
    import scope
    return scope


def gated(sid=None):
    return _scope().campaign_cfg(sid or _scope().active()).enabled("offscreen")


def _sid():
    try:
        a = _scope().active()
        if a and _scope().campaign_cfg(a).enabled("offscreen"):
            return a
    except Exception:
        pass
    return SCOPE_ID


def path(sid=None):
    return os.path.join(_scope().scope_dir(sid or _sid()), FILE)


def _seed_path(sid=None):
    """A campaign's own seed lives in <scope>/_dm_only/; the sea keeps its pack path."""
    s = sid or _sid()
    own = os.path.join(_scope().scope_dir(s), "_dm_only", "offscreen_seed.json")
    return own if s != SCOPE_ID and os.path.exists(own) else SEED


def seed():
    with open(_seed_path(), encoding="utf8") as fh:
        return json.load(fh)


def _migrate(st):
    """v1 -> v2 (owner-set agenda): adopt the seed's weights, complication weights and tonight's agenda."""
    sd = seed()["profiles"]
    for pid, p in st["profiles"].items():
        if p.get("agenda_version", 1) < 2 and pid in sd:
            for k in ("weights", "complication_weights", "agenda", "agenda_prompt", "agenda_version", "strong_bump", "disposition_weights"):
                p[k] = sd[pid][k]
            _log(st, "migrate", f"{pid} profile moved to agenda model v2")
    return st


def load(sid=None, create=True):
    try:
        with open(path(sid), encoding="utf8") as fh:
            st = json.load(fh)
        if any(p.get("agenda_version", 1) < 2 for p in st["profiles"].values()):
            _migrate(st); save(st, sid)
        for pid, p in seed()["profiles"].items():          # FB-55: profiles added to the seed later join an existing file
            if pid not in st["profiles"]:
                st["profiles"][pid] = p
                _log(st, "profile_added", f"{pid} offscreen profile added from the seed (FB-55)")
        return st
    except Exception:
        if not create:
            return None
    sd = seed()
    st = {"dm_only": True, "schema": 1, "profiles": sd["profiles"], "events": [], "next_due": {}, "counter": 0, "log": []}
    _log(st, "init", "offscreen agency created from the pack seed")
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


def profile(st, pid):
    p = st["profiles"].get(pid)
    if not p:
        raise OffscreenError(f"unknown profile {pid!r}; known: {', '.join(st['profiles'])}")
    return p


# ---------------------------------------------------------------- helpers
def owner_absent():
    """Absent unless crew_motives.json says the co-DM is present (default: absent -> the DM solo)."""
    try:
        if _sid() != SCOPE_ID:          # other campaigns run this only for characters apart from the POV scene
            return False
        import crewmotive as CM
        cm = CM.load(create=False)
        return not (cm or {}).get("codm_present")
    except Exception:
        return True


def when_label(t):
    try:
        import clock
        return clock.date_of(t)["label"]
    except Exception:
        return f"t={t}"


def _hour(t):
    return int((t % 86400) // HOUR)


def sheet_mods(p):
    """Skill mods from the PC sheet (authoritative), falling back to the profile."""
    mods = dict(p.get("skill_mods", {}))
    try:
        with open(os.path.join(ENGINE_DIR, p["sheet"]), encoding="utf8") as fh:
            sk = json.load(fh).get("skills", {})
        for k in list(mods) + ["performance", "persuasion", "deception"]:
            if k in sk:
                mods[k] = sk[k]
    except Exception:
        pass
    return mods


def _pick(roller, options, who, ctx):
    if len(options) == 1:
        return options[0]
    i = roller.draw({str(i): 1 for i in range(len(options))}, who=who, context=ctx)[0]
    return options[int(i)]


def _rumor(roller, who):
    own = seed().get("rumors")
    if own:
        return _pick(roller, own, who, "offscreen gossip: pick a rumor")
    with open(TIMELINE, encoding="utf8") as fh:
        rows = json.load(fh)["tables"]["T1_port_rumors"]["rows"]
    k = _pick(roller, sorted(rows), who, "offscreen gossip: pick T1_port_rumors row")
    return rows[k]


def _amount(roller, expr, who, ctx):
    return roller.roll(expr, who=who, context=ctx)["total"] if expr and expr != "0" else 0


def tier_of(total, dc, natural):
    if natural == 20 or total - dc >= 5:
        return "great"
    if natural == 1 or total - dc <= -5:
        return "bad"
    return "good" if total >= dc else "meh"


# ---------------------------------------------------------------- generation
def make_event(st, pid, roller, t, kind=None, forced=False):
    """Roll ONE offscreen event for profile pid at game time t.  Returns the stored event dict."""
    p = profile(st, pid)
    sd = seed()
    who = f"offscreen:{pid}"
    h = _hour(t)
    themes = {t for it in p.get("agenda", []) for t in it.get("themes", [])}
    w = {k: v for k, v in p["weights"].items() if k in themes}
    w.update(p.get("complication_weights", {}) if w else {})
    for k, f in (p.get("night_boost", {}) if (h >= 19 or h < 2) else {}).items():
        if k in w:
            w[k] = w[k] * f
    for k, f in (p.get("morning_damp", {}) if 5 <= h < 12 else {}).items():
        if k in w:
            w[k] = w[k] * f
    if kind:
        if kind not in sd["kinds"]:
            raise OffscreenError(f"unknown kind {kind!r}; known: {', '.join(sd['kinds'])}")
        picked = kind
        _log(st, "forced", f"kind {kind} chosen by the DM (manual tick)")
    else:
        if not w:
            raise OffscreenError(f"{pid} has no agenda: ask the owner first (offscreen agenda {pid} prompt)")
        picked = roller.draw(w, who=who, context=f"offscreen event kind from the owner's agenda (hour {h})")[0]
    K = sd["kinds"][picked]
    place = _pick(roller, p.get("places") or sd["places"][p.get("setting", "ashore")], who, "offscreen place")
    gender = roller.draw(p["target_gender_weights"], who=who, context="offscreen NPC gender")[0]
    npc = _pick(roller, (p.get("npcs") or sd["npcs"])[gender], who, f"offscreen NPC ({gender})")
    mods = sheet_mods(p)
    mod = mods.get(K["skill"], 0)
    disp = roller.draw(p.get("disposition_weights", {"neutral": 1}), who=who, context="offscreen: how the other person is disposed (reaction, fairly rolled)")[0]
    dc = K["dc"] + {"receptive": -3, "neutral": 0, "cool": 3}.get(disp, 0) + (p.get("strong_bump", 0) if K["skill"] == "persuasion" else 0)
    items = [it for it in p.get("agenda", []) if picked in it.get("themes", [])]
    comp = not items
    agenda_id = items[0]["id"] if items else None
    dis = bool(K.get("target")) or K["skill"] == "persuasion"
    dis = dis and gender == p.get("persuasion_disadvantage_vs") and K["skill"] == "persuasion"
    r = roller.d20(mod, adv="dis" if dis else None, who=who, context=f"offscreen {picked}: {K['skill']} vs DC {dc} ({disp}" + (", complication" if comp else "") + ")" + (" (Disadvantage: sheet trait vs female target)" if dis else ""))
    tier = tier_of(r["total"], dc, r.get("natural"))
    T = K["tiers"][tier]
    rumor = ""
    seed_id = None
    if picked == "gossip":
        rumor = _rumor(roller, who)
    if picked == "hook":
        s = _pick(roller, K["seeds"], who, "offscreen hook seed")
        seed_id = s["id"]
        dm, reveal = s["dm"] + f" [{T['note']}]", s["reveal"]
    else:
        dm, reveal = T["dm"], T["reveal"]
    fmt = dict(place=place, npc=npc, rumor=rumor)
    dm, reveal = dm.format(**fmt), reveal.format(**fmt)
    coin = _amount(roller, T.get("coin"), who, "offscreen coin earned (sp)")
    loss = min(_amount(roller, T.get("purse_loss"), who, "offscreen purse loss (sp)"), p.get("purse_sp", 0))
    p["purse_sp"] = max(0, p.get("purse_sp", 0) + coin - loss)
    need = K.get("needs_review_always") or T.get("needs_review") or ""
    st["counter"] += 1
    ev = {"id": f"OS-{st['counter']:03d}", "who": pid, "time": t, "when": when_label(t), "place": place, "kind": picked, "label": K["label"],
          "check": {"skill": K["skill"], "mod": mod, "dc": dc, "base_dc": K["dc"], "disposition": disp, "disadvantage": dis, "total": r["total"], "natural": r.get("natural"), "d20_all": r.get("d20_all"), "log_seq": r.get("log_seq")},
          "tier": tier, "what_happened": dm, "reveal_to_player": reveal, "coin_sp": coin, "purse_loss_sp": loss, "purse_after_sp": p["purse_sp"],
          "seed": seed_id, "agenda_id": agenda_id, "complication": comp, "needs_review": need, "status": "pending", "forced": bool(forced)}
    if coin and p.get("tips_to_chest"):
        try:
            import crewpay as CP
            sti = CP.load()
            CP.income(sti, coin, f"{pid} offscreen tips ({ev['id']})", CP.day_of(t)); CP.save(sti)
            ev["chest_income_logged"] = True
        except Exception as e:
            ev["chest_income_error"] = str(e)[:120]
    st["events"].append(ev)
    _log(st, "event", f"{ev['id']} {picked} {tier} at {place}" + (f" NEEDS REVIEW: {need}" if need else ""))
    return ev


def _interval(p, roller, who):
    lo, hi = p.get("interval_hours", [4, 7])
    return roller.roll(f"1d{hi - lo + 1}+{lo - 1}", who=who, context="offscreen hours until next event")["total"] * HOUR


def pending(st, pid=None):
    return [e for e in st["events"] if e["status"] == "pending" and (pid is None or e["who"] == pid)]


# ---------------------------------------------------------------- time hook
def on_time(t0, t1, roller, sid=None):
    """Called from clock.advance (next to crewpay.on_time).  Inert outside the scope.  Never raises into the clock."""
    try:
        if not gated(sid) or t1 <= t0:
            return []
        st = load(_sid())
        facts, changed = [], False
        absent = owner_absent()
        try:                                              # FB-57: anyone NOT in the POV scene (split group / ship camp) lives their own life; never dormant
            import party as _PT, pov as _PV
            apart = set(_PV.apart_sys_ids(_PT.load(create=False))) if (_PT.gated() and _PT.exists()) else set()
        except Exception:
            apart = set()
        for pid, p in st["profiles"].items():
            if not p.get("enabled") or (not absent and not p.get("always_on") and pid not in apart):      # FB-55: a permanent playable companion is NEVER dormant, the co-DM present or not
                if pid in st["next_due"]:
                    st["next_due"].pop(pid); changed = True        # present again: no catch-up burst later
                if not absent and p.get("agenda_prompted") and not p.get("always_on"):
                    p["agenda_prompted"] = False; changed = True
                continue
            who = f"offscreen:{pid}"
            if not p.get("agenda"):
                if not p.get("agenda_prompted"):
                    p["agenda_prompted"] = True; changed = True
                    facts.append({"type": "offscreen_agenda_needed", "dm_only": True, "who": pid, "prompt": p.get("agenda_prompt", "")})
                continue
            if pid not in st["next_due"]:
                st["next_due"][pid] = t0 + _interval(p, roller, who); changed = True
            n = 0
            while st["next_due"][pid] <= t1:
                if n >= p.get("max_per_tick", 6) or len(pending(st, pid)) >= p.get("max_pending", 12):
                    st["next_due"][pid] = t1 + _interval(p, roller, who)
                    facts.append({"type": "offscreen_capped", "dm_only": True, "who": pid, "note": "event cap reached; reveal or clear pending events"})
                    break
                ev = make_event(st, pid, roller, st["next_due"][pid])
                st["next_due"][pid] += _interval(p, roller, who); n += 1
                facts.append({"type": "offscreen_event", "dm_only": True, "id": ev["id"], "who": pid, "kind": ev["kind"], "tier": ev["tier"], "needs_review": bool(ev["needs_review"]),
                              "note": f"{p['name']} had something happen off-screen ({ev['id']}); run `offscreen reveal` when the hero finds him."})
            changed = changed or n > 0
        if changed:
            save(st)
        return facts
    except Exception as e:                                           # an offscreen bug must never break time passing
        return [{"type": "offscreen_error", "dm_only": True, "error": str(e)[:200]}]


# ---------------------------------------------------------------- commands
def tick(st, pid, roller, t, kind=None):
    ev = make_event(st, pid, roller, t, kind=kind, forced=bool(kind))
    return ev


def reveal(st, which, pid=""):
    """Mark pending events revealed.  which: an id | 'latest' | 'all'.  Returns the PLAYER-SAFE reveal list."""
    pend = pending(st, pid)
    if which in ("all", None):
        pick = pend
    elif which == "latest":
        pick = pend[-1:]
    else:
        pick = [e for e in st["events"] if e["id"] == which]
        if not pick:
            raise OffscreenError(f"no event {which!r}")
    out = []
    for e in pick:
        e["status"] = "revealed"; e["revealed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        out.append({"id": e["id"], "when": e["when"], "place": e["place"], "reveal_to_player": e["reveal_to_player"]})
        _log(st, "reveal", f"{e['id']} revealed")
    return out


def player_view(st):
    """PLAYER-SAFE: silent flags and already-revealed text only.  Never pending events, DM text, seeds, checks or flags."""
    return {"silent": {pid: bool(p.get("silent")) for pid, p in st["profiles"].items()},
            "revealed": [{"id": e["id"], "when": e["when"], "place": e["place"], "reveal_to_player": e["reveal_to_player"]} for e in st["events"] if e["status"] == "revealed"],
            "pending_count_hidden": True}


def set_profile(st, pid, assignments):
    p = profile(st, pid)
    for a in assignments:
        if "=" not in a:
            raise OffscreenError(f"--set wants key=value, got {a!r}")
        k, v = a.split("=", 1)
        try:
            v = json.loads(v)
        except Exception:
            pass
        d, parts = p, k.split(".")
        for q in parts[:-1]:
            d = d.setdefault(q, {})
        if parts[-1] in ("name", "sheet", "player"):
            raise OffscreenError(f"{parts[-1]} is not editable here")
        d[parts[-1]] = v
        _log(st, "profile", f"{pid}.{k} = {v!r}")
    return p


# ---------------------------------------------------------------- agenda (set by the OWNER, relayed by the DM until the co-DM is back)
def agenda_cmd(st, pid, sub, text="", themes=None, who="the DM (relaying the co-DM)"):
    p = profile(st, pid)
    ag = p.setdefault("agenda", [])
    kinds = set(p["weights"]) | {"gossip"}
    if sub == "prompt":
        return {"prompt": p.get("agenda_prompt", ""), "agenda": ag, "themes_available": sorted(kinds)}
    if sub == "list":
        return {"agenda": ag, "themes_available": sorted(kinds)}
    if sub == "clear":
        p["agenda"] = []; p["agenda_prompted"] = False; _log(st, "agenda", f"{pid} agenda cleared"); return {"agenda": []}
    if sub in ("set", "add"):
        if not text:
            raise OffscreenError("usage: offscreen agenda <id> set|add --text \"...\" [--themes tavern_social,romance]")
        th = [t.strip() for t in (themes or "").split(",") if t.strip()] or guess_themes(text)
        bad = [t for t in th if t not in kinds]
        if bad:
            raise OffscreenError(f"unknown theme(s) {bad}; known: {sorted(kinds)}")
        if sub == "set":
            ag = p["agenda"] = []
        nid = f"A{max([int(i['id'][1:]) for i in ag] + [0]) + 1}"
        ag.append({"id": nid, "text": text, "themes": th, "added_by": who})
        p["agenda_prompted"] = False
        _log(st, "agenda", f"{pid} agenda {sub}: {nid} {text[:80]} themes={th}")
        return {"agenda": ag}
    raise OffscreenError(f"unknown agenda action {sub!r}; use set|add|list|clear|prompt")


def guess_themes(text):
    t = text.lower(); out = []
    for kw, th in (("tavern", "tavern_social"), ("social", "tavern_social"), ("drink", "tavern_social"), ("party", "tavern_social"), ("flirt", "romance"), ("romanc", "romance"),
                   ("laid", "romance"), ("date", "romance"), ("perform", "performance"), ("sing", "performance"), ("entertain", "performance"), ("play", "performance"),
                   ("rumor", "gossip"), ("gossip", "gossip"), ("news", "gossip"), ("ask around", "gossip"),
                   ("watch", "watch_duty"), ("drill", "crew_drill"), ("train", "crew_drill"), ("books", "ledger"), ("ledger", "ledger"), ("lantern", "lantern_code"), ("code", "lantern_code"), ("tide", "tide_listening"), ("listen", "tide_listening")):
        if kw in t and th not in out:
            out.append(th)
    return out or ["tavern_social"]


def review(st, pid=""):
    """DM/owner review: everything that happened, tied to the agenda item (DM-ONLY)."""
    return [{k: e[k] for k in ("id", "when", "place", "kind", "tier", "agenda_id", "complication", "what_happened", "check", "coin_sp", "purse_loss_sp", "needs_review", "status")} for e in st["events"] if e["who"] == pid]
