#!/usr/bin/env python3.11
"""bestiary_director.py (2026-12-05, GENERAL, every campaign): the CREATURE ARC DIRECTOR.  Monsters, not only humanoid NPCs, enter play in a loose,
natural way (monsters live inside the world; each domain shifts the odds).

ONE SYSTEM, UNIQUE PREMISES.  The mechanics here are general; what differs per campaign is DATA:
  data/tables/bestiary_domains.json                       the DOMAIN taxonomy (city street, market, docks, beach, sewer, graveyard, temple, noble
                                                          district, slums, tavern, road, wilds, open sea, reef, wreck, sea cave, ship deck, island,
                                                          the Hells ...), default tier odds, pressure / signs settings, signs-ladder lines and general
                                                          rare-event seeds.
  data/world/campaigns/<scope>/creature_arc.json          that campaign's own arc: PHASES (signature monster families escalating by act),
                                                          FAMILIES (lair, what it eats, what it wants, which NPC faction it is tied to: the food web),
                                                          per-domain LIKELY / LESS LIKELY / RARE tables, rare EVENT seeds with triggers and faction hooks,
                                                          and MASKS (monsters behind generic NPC slots).
  A campaign with no arc file inherits one (arc_alias) or gets a DERIVED arc built from its world profile and environment.encounter_pool(),
  so no registered campaign is ever without the system.

SYSTEMS
  1. DOMAIN TABLES   per domain three weighted tiers.  Humanoids stay likely in civilised domains; monsters rise at the edges.  Entries can be
                     phase-gated (boosted in their phase, damped before it), time-gated (night/day/a weather) and are HELD (shown, never rolled)
                     when their CR is above cr_cap_factor x party level + cr_cap_plus.
  2. PRESSURE METER  the creature-type mix of the last `window` recorded encounters/scenes (game['bestiary']['recent'], back-filled from the
                     campaign's met-creature records when short).  Above `humanoid_cap` the next draw LEANS non-humanoid (a bias, not a switch).
  3. SIGNS LADDER    sign -> sound -> remains -> rumor -> sighting -> encounter, staged over rolled hours (threads in game['bestiary']['threads']).
                     Player-safe lines come from ecology.py omens plus bestiary_domains.json rung_lines; no creature names.
  4. EVENT SEEDS     rare domain events ("a town overrun by ghouls", "a beast from the water", "gulls mob the docks") with triggers (time,
                     weather, tide, story flags, phase, pressure) and a hook to an existing faction.
  5. MASKS           doppelgangers, wererats, hags, succubi/incubi, cambions behind generic NPC slots, DM-only, revealed through the ladder.
                     Never placed on a PC or a companion.

DICE.  Every random choice is the engine's logged weighted draw (dice.Roller.draw) or a logged roll; this module never improvises a number.
STATE.  game['bestiary'] = {recent, threads, events_fired, masks, phase, seq}: additive and defaulted; absent means nothing has happened yet.
        Read functions never write; only the CLI's write actions (seen / roll --stage|--commit / signs advance / mask draw / phase set) mutate.
HIDDEN.  Everything here is DM-ONLY (facts carry dm_only: True).  The CLI shows content only with --dm.

    python3.11 cli.py --dm bestiary domain [<place|domain>] [--night|--day] [--phase P] [--level N] [--scope S]
    python3.11 cli.py --dm bestiary domains | arc | pressure | events [--domain D]
    python3.11 cli.py --dm bestiary roll [--domain D] [--tier likely|less_likely|rare] [--no-event] [--stage] [--commit]
    python3.11 cli.py --dm bestiary signs [list|advance [id]|tick|meet <id>|drop <id>]
    python3.11 cli.py --dm bestiary seen <name> [--kind humanoid|monster] [--source note]
    python3.11 cli.py --dm bestiary mask [draw|list|reveal <id>] [--domain D] [--npc id]
    python3.11 cli.py --dm bestiary phase [set <id>|clear]
"""
import copy, json, os, re

import common

TABLE = "bestiary_domains.json"
_C = {}
TIERS = ("likely", "less_likely", "rare")
TYPE_OMEN = {"undead": "grave", "fiend": "fiend", "beast": "beast", "ooze": "ooze", "aberration": "deep_thing", "humanoid": "folk", "monstrosity": "beast",
             "elemental": "storm", "fey": "fey", "construct": "construct", "dragon": "dragon", "giant": "giant", "plant": "plant", "celestial": "celestial"}


# ============================================================================ data
def _read(path):
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return None
    hit = _C.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    with open(path, encoding="utf8") as fh:
        d = json.load(fh)
    _C[path] = (mt, d)
    return d


def table():
    return _read(common.static_path("tables", TABLE))


def _monsters():
    m = _read(common.static_path("monsters_2024.json")) or {}
    c = _read(common.static_path("custom_monsters.json")) or {}
    return m, c


def norm(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s or "").lower()).strip("_")


def _cr(v):
    try:
        if isinstance(v, str) and "/" in v:
            a, b = v.split("/")
            return float(a) / float(b)
        return float(v)
    except Exception:
        return 0.0


def resolve(name):
    """-> {name, type, cr, humanoid, source, omen} or raises KeyError.  Stat blocks only from monsters_2024.json / custom_monsters.json."""
    m, c = _monsters()
    e, src = (m.get(name), "monsters_2024") if name in m else (c.get(name), "custom_monsters") if name in c else (None, None)
    if e is None:
        k = norm(name)
        for pool, s in ((m, "monsters_2024"), (c, "custom_monsters")):
            for n in pool:
                if norm(n) == k:
                    e, src, name = pool[n], s, n
                    break
            if e:
                break
    if e is None:
        raise KeyError(f"no stat block named {name!r} in monsters_2024.json or custom_monsters.json")
    ctype = str(e.get("creature_type") or e.get("type_line") or "").lower()
    cam = set(table()["settings"].get("count_as_monster", []))
    hum = any(h in ctype for h in table().get("humanoid_types", ["humanoid"])) and name not in cam
    return {"name": name, "type": ctype, "cr": _cr(e.get("cr")), "humanoid": hum, "source": src, "omen": _omen_for(name, ctype)}


def _omen_for(name, ctype):
    try:
        f = _read(common.static_path("tables", "monster_tiers.json"))["features"].get(name) or {}
        if f.get("eco"):
            import ecology
            fam = ecology.table()["archetypes"].get(f["eco"], {}).get("omen_family")
            if fam:
                return fam
    except Exception:
        pass
    for t, fam in TYPE_OMEN.items():
        if t in ctype:
            return fam
    return "generic"


def domains():
    return table()["domains"]


def parse_domain(text):
    """A domain id from a domain id, an environment place id/alias, or free text (scene place names).  Raises ValueError."""
    D = domains()
    k = norm(text)
    if k in D:
        return k
    try:
        import environment as E
        pl = E.parse_place(text)
        return table()["place_default_domain"].get(pl, pl if pl in D else "city_street")
    except Exception:
        pass
    dom = _keyword_domain(text)
    if dom:
        return dom
    raise ValueError(f"unknown domain {text!r}; use one of: {', '.join(D)}")


def _keyword_domain(text):
    t = " " + str(text or "").lower() + " "
    best = None
    for did, d in domains().items():
        for w in d.get("keywords", []):
            if re.search(r"(?<![a-z])" + re.escape(w.lower()) + r"(?![a-z])", t):
                if best is None or len(w) > best[1]:
                    best = (did, len(w))
    return best[0] if best else None


# ============================================================================ campaign arc
def _scope_active():
    try:
        import scope
        return scope.active()
    except Exception:
        return None


def arc_path(sid):
    return common.static_path("world", "campaigns", sid, "creature_arc.json")


def arc(sid=None):
    """The campaign's arc: its own file, else its alias's file, else DERIVED from the world profile.  -> dict with 'source'."""
    sid = sid or _scope_active()
    own = _read(arc_path(sid)) if sid else None
    src = "authored"
    if own is None and sid:
        al = table().get("arc_alias", {}).get(sid)
        if al:
            own, src = _read(arc_path(al)), f"alias:{al}"
    if own is None:
        own, src = derived_arc(sid), "derived"
    a = copy.deepcopy(own)
    a["source"] = src
    a["scope"] = sid
    return a


def world_profile_id(sid, a=None):
    if a and a.get("world_profile"):
        return a["world_profile"]
    try:
        import environment as E
        return E.profile_id(sid)
    except Exception:
        return "generic_faerun"


def derived_arc(sid):
    """An arc for a campaign with no authored file: one phase built from its world profile's strongest themes; domain tables derived live."""
    pid = world_profile_id(sid)
    fams = {}
    try:
        import environment as E
        prof = E.world(pid)
        top = sorted(((v, k) for k, v in (prof.get("themes") or {}).items() if k not in ("human_npc", "domestic")), reverse=True)[:5]
        for v, k in top:
            fams[k] = {"label": k.replace("_", " "), "creatures": [], "omen": "generic", "lair": "", "eats": "", "wants": "", "faction": ""}
    except Exception:
        pass
    return {"scope": sid, "world_profile": pid, "premise": "derived from the world profile (no creature_arc.json yet)", "settings": {},
            "phases": [{"id": "world", "order": 1, "label": "the world's own monsters", "families": list(fams), "enters_when": {"default": True}}],
            "families": fams, "domains": {}, "events": [], "masks": []}


def settings(sid=None, a=None):
    s = dict(table()["settings"])
    s.update((a or arc(sid)).get("settings") or {})
    try:
        import settings as TS
        v = TS.load().get("bestiary_humanoid_cap")
        if v not in (None, ""):
            s["humanoid_cap"] = max(0.0, min(1.0, float(v)))
    except Exception:
        pass
    return s


def _quest_state(sid):
    try:
        import quests
        return quests.load_state(sid) or {}
    except Exception:
        return {}


def _flags(g, sid):
    f = {k for k, v in ((g or {}).get("flags") or {}).items() if v}
    qs = _quest_state(sid)
    f |= {k for k, v in (qs.get("flags") or {}).items() if v}
    nodes = {k for k, v in (qs.get("nodes") or {}).items() if isinstance(v, dict) and v.get("state") == "resolved"}
    return f, nodes


def phases(a):
    return sorted(a.get("phases") or [], key=lambda p: p.get("order", 0))


def current_phase(g, sid=None, a=None):
    """-> the phase dict now: the DM's override (bestiary phase set) beats story flags; the last phase whose gate is met wins."""
    a = a or arc(sid)
    P = phases(a)
    if not P:
        return {"id": None, "order": 0, "label": "none"}
    ov = peek(g).get("phase")
    if ov:
        for p in P:
            if p["id"] == ov:
                return dict(p, why="DM override")
    flags, nodes = _flags(g, a.get("scope") or sid)
    cur = dict(P[0], why="default")
    for p in P:
        w = p.get("enters_when") or {}
        if w.get("default"):
            hit = "default"
        else:
            fa = set(w.get("flags_any") or []) & flags
            na = set(w.get("nodes_resolved_any") or []) & nodes
            hit = f"flags {sorted(fa)}" if fa else f"nodes {sorted(na)}" if na else None
        if hit:
            cur = dict(p, why=hit)
    return cur


def _phase_order(a, pid):
    for p in phases(a):
        if p["id"] == pid:
            return p.get("order", 0)
    return 0


def party_level(g, sid=None, a=None):
    lv = (g or {}).get("party_level")
    if isinstance(lv, int) and lv > 0:
        return lv
    try:
        import environment as E
        return int(E.world(world_profile_id(sid, a))["party_level"]["current"])
    except Exception:
        return 3


# ============================================================================ context
def peek(g):
    return ((g or {}).get("bestiary") or {}) if isinstance(g, dict) else {}


def state(g):
    st = g.setdefault("bestiary", {})
    for k, v in (("recent", []), ("threads", []), ("events_fired", {}), ("masks", []), ("seq", 0)):
        st.setdefault(k, copy.deepcopy(v))
    return st


def context(g, sid=None, domain=None, a=None, night=None, weather=None, level=None, phase=None):
    """Where and when: {domain, place, night, part, weather, tide, moon, level, phase, t}.  Pure; never raises on a legacy save."""
    a = a or arc(sid)
    g = g if isinstance(g, dict) else {}
    t = g.get("t")
    part, tide, moon = None, None, None
    if t is not None:
        try:
            import clock
            part = clock.date_of(t)["part"]
        except Exception:
            pass
    if weather is None:
        try:
            weather = ((g.get("weather") or {}).get("today") or {}).get("state")
        except Exception:
            weather = None
    if domain is None:
        domain = domain_for_game(g, a.get("scope") or sid)
    else:
        domain = parse_domain(domain)
    D = domains()[domain]
    if t is not None:
        try:
            import ecology, environment as E
            ctx = ecology.build_context(int(t), E.ecology_place(D["place"]), weather or "clear")
            tide, moon = (ctx.get("tide") or {}).get("state"), ctx.get("moon")
        except Exception:
            pass
    if night is None:
        night = part in table()["settings"]["night_parts"] if part else False
    ph = current_phase(g, sid, a) if phase is None else next((p for p in phases(a) if p["id"] == phase), {"id": phase, "order": _phase_order(a, phase)})
    return {"domain": domain, "label": D["label"], "place": D["place"], "night": bool(night), "part": part, "weather": weather, "tide": tide, "moon": moon,
            "level": level or party_level(g, sid, a), "phase": ph.get("id"), "phase_order": ph.get("order", 0), "t": t}


def domain_for_game(g, sid=None):
    """The domain the party is in now: scene place text (finer: tavern, market, temple...) > the tracked/derived environment place > world default."""
    sc = (g or {}).get("scene") if isinstance(g, dict) else None
    if isinstance(sc, dict):
        txt = " ".join(str(sc.get(k) or "") for k in ("place", "place_id", "type"))
        d = _keyword_domain(txt.replace("_", " "))
        if d:
            return d
    try:
        import environment as E
        env = E.get(g or {}, scope_id=sid)
        return table()["place_default_domain"].get(env["primary"], "city_street")
    except Exception:
        return "city_street"


# ============================================================================ 1. domain tables
def _when_mult(entry, ctx):
    w = entry.get("when")
    if not w or w == "any":
        return 1.0
    if w == "night":
        return 1.0 if ctx["night"] else 0.25
    if w == "day":
        return 0.25 if ctx["night"] else 1.0
    return 1.0 if (ctx.get("weather") or "") == w or w in str(ctx.get("weather") or "") else 0.2       # a weather state ("storm")


def _cap(s, level):
    return s["cr_cap_factor"] * level + s["cr_cap_plus"]


def _row(entry, tier, ctx, s, a, fams):
    try:
        r = resolve(entry["name"])
    except KeyError as e:
        return {"name": entry["name"], "tier": tier, "error": str(e).strip('"'), "w": 0.0}
    w = float(entry.get("w", 1))
    notes = []
    ph = entry.get("phase")
    if ph:
        po = _phase_order(a, ph)
        if po == ctx["phase_order"]:
            w *= s["phase_boost"]; notes.append(f"in phase ({ph})")
        elif po > ctx["phase_order"]:
            w *= s["out_of_phase_mult"]; notes.append(f"ahead of the story ({ph}): foreshadow")
    else:
        fam = entry.get("family")
        if fam and fam in (next((p for p in phases(a) if p["id"] == ctx["phase"]), {}) or {}).get("families", []):
            w *= s["phase_boost"]; notes.append(f"signature family ({fam})")
    wm = _when_mult(entry, ctx)
    if wm != 1.0:
        w *= wm; notes.append(f"{entry['when']} {'fits' if wm >= 1 else 'off-hour'}")
    held = r["cr"] > _cap(s, ctx["level"])
    if held:
        notes.append(f"HELD: CR {r['cr']:g} above L{ctx['level']} cap {_cap(s, ctx['level']):g} (long-arc presence: signs and rumors only)")
    fam = fams.get(entry.get("family") or "") or {}
    return {"name": r["name"], "as": entry.get("as"), "tier": tier, "w": 0.0 if held else round(w, 4), "base_w": entry.get("w", 1), "count": entry.get("count", "1"),
            "humanoid": r["humanoid"], "type": r["type"], "cr": r["cr"], "held": held, "family": entry.get("family"), "omen": fam.get("omen") or r["omen"],
            "mask": bool(entry.get("mask")), "phase": ph, "when": entry.get("when"), "cite": entry.get("cite"), "note": "; ".join(notes)}


def _derived_domain(sid, domain, ctx, a):
    """No authored table for this domain: split the world's encounter pool (environment.encounter_pool) into the three tiers by civility."""
    import environment as E
    D = domains()[domain]
    pid = world_profile_id(sid, a)
    env = {"primary": D["place"], "secondary": D.get("secondary", [])}
    try:
        pool = E.encounter_pool(pid, env, ctx["level"], ctx.get("t"), ctx.get("weather"), n=0)
    except Exception:
        pool = []
    hum, mon = [], []
    for r in pool:
        try:
            (hum if resolve(r["name"])["humanoid"] else mon).append(r)
        except KeyError:
            continue
    civ = D.get("civil", 0.5) * (table()["settings"]["night_civil_shift"] if ctx["night"] else 1.0)
    nh = max(1, round(5 * civ))
    nm = max(1, 6 - nh)
    tiers = {"likely": hum[:nh] + mon[:nm], "less_likely": hum[nh:nh + 2] + mon[nm:nm + 4], "rare": mon[nm + 4:nm + 7]}
    have = {r["name"] for v in tiers.values() for r in v}
    for fp in D.get("freak_from", []):                                    # freaks: the strongest creature of a neighbouring place, out of its element
        try:
            for r in E.encounter_pool(pid, fp, ctx["level"], n=3):
                if r["name"] not in have:
                    tiers["rare"].append(dict(r, freak=fp)); have.add(r["name"]); break
        except Exception:
            pass
    out = {}
    for t, rows in tiers.items():
        out[t] = [{"name": r["name"], "w": max(0.05, round(r["weight"], 3)), "count": "1d4" if r["cr"] < 1 else "1d2" if r["cr"] < 4 else "1",
                   **({"as": f"a freak out of the {r['freak'].replace('_', ' ')}"} if r.get("freak") else {})} for r in rows]
    return out


def domain_tiers(sid=None, domain=None, g=None, night=None, level=None, phase=None, weather=None, a=None):
    """DM-ONLY.  -> {domain, label, source, context, tiers: {likely: [rows], less_likely: [...], rare: [...]}, cite}.  Rows carry name, as, w (0 when held),
    pct (within the tier), count, humanoid, cr, held, family, omen, mask, phase, note."""
    a = a or arc(sid)
    sid = sid or a.get("scope")
    ctx = context(g, sid, domain, a, night=night, level=level, phase=phase, weather=weather)
    s = settings(sid, a)
    auth = (a.get("domains") or {}).get(ctx["domain"])
    src = "authored" if auth else "derived"
    raw = auth if auth else _derived_domain(sid, ctx["domain"], ctx, a)
    fams = a.get("families") or {}
    try:                                                   # Phase 3 (2026-12-05): food web populations + planar bleed scale family weights ({} without state = unchanged)
        import phase3_hooks as _p3
        _fm = _p3.family_multipliers(g, sid, ctx["domain"]) if g else {}
    except Exception:
        _fm = {}
    tiers = {}
    for t in TIERS:
        rows = [_row(e, t, ctx, s, a, fams) for e in raw.get(t, [])]
        for r in rows:
            _m = _fm.get(r.get("family") or "")
            if _m and _m != 1.0 and r["w"] > 0:
                r["w"] = round(r["w"] * _m, 4); r["note"] = "; ".join(x for x in (r["note"], f"phase3 x{_m:g}") if x)
        tot = sum(r["w"] for r in rows) or 1.0
        for r in rows:
            r["pct"] = round(100 * r["w"] / tot, 1)
        tiers[t] = rows
    return {"domain": ctx["domain"], "label": ctx["label"], "source": src, "context": ctx, "tiers": tiers, "cite": (auth or {}).get("cite"), "dm_only": True}


# ============================================================================ 2. pressure meter
def _records_dir(sid):
    try:
        import scope
        d = os.path.join(scope.scope_dir(sid), "creatures")
        if os.path.isdir(d):
            return d
    except Exception:
        pass
    return common.static_path("world", "campaigns", sid, "creatures")


def met_records(sid):
    """Read-only: the campaign's met-creature records (non-PC) as [{name, kind, first_seen}], oldest first.  Used to back-fill the meter."""
    d = _records_dir(sid) if sid else None
    out = []
    if not d or not os.path.isdir(d):
        return out
    key = ("records", d, os.path.getmtime(d))
    if key in _C:
        return copy.deepcopy(_C[key])
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, fn), encoding="utf8") as fh:
                r = json.load(fh)
        except Exception:
            continue
        if not isinstance(r, dict) or r.get("role") == "pc":
            continue
        key = r.get("monster_key") or r.get("template")
        kind = "humanoid"
        if key:
            try:
                kind = "humanoid" if resolve(key)["humanoid"] else "monster"
            except KeyError:
                pass
        out.append({"name": r.get("name") or fn[:-5], "kind": kind, "first_seen": str(r.get("first_seen") or ""), "t": _label_t(r.get("first_seen")), "source": "record"})
    out.sort(key=lambda x: (x["t"] is None, x["t"] or 0, x["first_seen"]))
    _C[key] = copy.deepcopy(out)
    return out


def _label_t(label):
    """'7 Eleint, year 1, 23:56 (night)' -> game seconds, or None."""
    try:
        import clock
        di = clock.label_to_day_index(label)
        if di is None:
            return None
        m = re.search(r"(\d{1,2}):(\d{2})", str(label))
        return di * 86400 + (int(m.group(1)) * 3600 + int(m.group(2)) * 60 if m else 0)
    except Exception:
        return None


def kind_of(name):
    try:
        return "humanoid" if resolve(name)["humanoid"] else "monster"
    except KeyError:
        return "humanoid"


def pressure(g, sid=None, a=None):
    """DM-ONLY.  -> {window, cap, humanoid_share, over, bias, recent: [...], backfilled: n}.  Pure."""
    a = a or arc(sid)
    sid = sid or a.get("scope")
    s = settings(sid, a)
    n = int(s["window"])
    rec = list(peek(g).get("recent") or [])
    back = []
    if s.get("backfill_from_records"):                                  # met-creature records (every NPC the engine created) merge in by game time
        seen = {(norm(r["name"]), (r.get("t") or 0) // 86400) for r in rec}
        back = [r for r in met_records(sid) if r.get("t") is not None and (norm(r["name"]), r["t"] // 86400) not in seen]
    merged = sorted(back + rec, key=lambda r: r.get("t") or 0)
    win = merged[-n:]
    back = [r for r in win if r.get("source") == "record"]
    hum = sum(1 for r in win if r.get("kind") == "humanoid")
    share = hum / len(win) if win else 0.0
    cap = float(s["humanoid_cap"])
    over = bool(win) and share > cap
    bias = 1.0
    if over:
        bias = min(float(s["bias_max"]), 1.0 + float(s["bias_strength"]) * (share - cap) / max(1e-6, 1.0 - cap))
    return {"window": n, "cap": cap, "humanoid_share": round(share, 3), "over": over, "bias": round(bias, 3), "recent": win, "backfilled": len(back), "dm_only": True}


def record(g, name, kind=None, source="seen", t=None, count=1, note=None):
    """Write one met creature into the meter (the caller owns the save).  -> the entry."""
    st = state(g)
    e = {"name": name, "kind": kind or kind_of(name), "t": t if t is not None else g.get("t"), "source": source, "count": count}
    if note:
        e["note"] = note
    st["recent"].append(e)
    del st["recent"][:-50]
    return e


# ============================================================================ 4. event seeds
def _event_ok(ev, ctx, g, sid, a, pr):
    if ev.get("domains") and ctx["domain"] not in ev["domains"]:
        return False, "domain"
    if ev.get("phase_min") and ctx["phase_order"] < _phase_order(a, ev["phase_min"]):
        return False, "phase"
    tr = ev.get("triggers") or {}
    tm = tr.get("time", "any")
    if tm == "night" and not ctx["night"]:
        return False, "time"
    if tm == "day" and ctx["night"]:
        return False, "time"
    if tr.get("weather_any") and (ctx.get("weather") or "clear") not in tr["weather_any"]:
        return False, "weather"
    if tr.get("tide") and ctx.get("tide") and ctx["tide"] != tr["tide"]:
        return False, "tide"
    flags, nodes = _flags(g, sid)
    if tr.get("story_flags_any") and not (set(tr["story_flags_any"]) & flags):
        return False, "flags"
    if tr.get("story_flags_none") and set(tr["story_flags_none"]) & flags:
        return False, "flags"
    if tr.get("pressure_over_cap") and not pr["over"]:
        return False, "pressure"
    fired = peek(g).get("events_fired") or {}
    if ev.get("once") and ev["id"] in fired:
        return False, "once"
    return True, "ok"


def events(g, sid=None, domain=None, a=None, ctx=None, pr=None):
    """DM-ONLY.  -> (eligible, all-with-reasons) for the domain now: campaign seeds first, then the general seeds."""
    a = a or arc(sid)
    sid = sid or a.get("scope")
    ctx = ctx or context(g, sid, domain, a)
    pr = pr or pressure(g, sid, a)
    allv = []
    for ev in list(a.get("events") or []) + list(table().get("events") or []):
        ok, why = _event_ok(ev, ctx, g, sid, a, pr)
        allv.append({"id": ev["id"], "name": ev["name"], "ok": ok, "why": why, "general": ev in table().get("events", [])})
    elig = [ev for ev in list(a.get("events") or []) + list(table().get("events") or []) if _event_ok(ev, ctx, g, sid, a, pr)[0]]
    return elig, allv


def _cooldown_ok(g, s, t):
    fired = peek(g).get("events_fired") or {}
    if not fired or t is None:
        return True
    last = max((v for v in fired.values() if isinstance(v, (int, float))), default=None)
    return last is None or (t - last) >= s["event_cooldown_hours"] * 3600


# ============================================================================ the roll
def _draw(roller, weights, context):
    k, _, _ = roller.draw({str(k): max(0.0, float(v)) for k, v in weights.items()}, who="bestiary", context=context)
    return k


def _count(roller, expr, context):
    try:
        if re.fullmatch(r"\d+", str(expr).strip()):
            return int(expr)
        return int(roller.roll(str(expr), who="bestiary", context=context)["total"])
    except Exception:
        return 1


def roll(roller, g, sid=None, domain=None, tier=None, allow_event=True, a=None, ctx_over=None):
    """DM-ONLY.  One loose, logged draw for the domain now: maybe a rare event (its own logged chance), else tier -> creature -> count, all leaning
    away from humanoids while the pressure meter is over the cap.  Pure on the save (nothing is written; the CLI stages/commits on request)."""
    a = a or arc(sid)
    sid = sid or a.get("scope")
    s = settings(sid, a)
    ctx_over = ctx_over or {}
    tabs = domain_tiers(sid, domain, g, a=a, **ctx_over)
    ctx = tabs["context"]
    pr = pressure(g, sid, a)
    bias = pr["bias"]
    base = {"domain": ctx["domain"], "domain_label": ctx["label"], "phase": ctx["phase"], "night": ctx["night"], "weather": ctx["weather"],
            "pressure": {k: pr[k] for k in ("humanoid_share", "cap", "over", "bias", "window", "backfilled")}, "table_source": tabs["source"], "dm_only": True}
    if allow_event and tier is None:
        elig, _ = events(g, sid, ctx["domain"], a, ctx, pr)
        if elig and _cooldown_ok(g, s, ctx.get("t")):
            p = s["event_chance_over_cap"] if pr["over"] else s["event_chance"]
            if _draw(roller, {"event": p, "no": 1 - p}, f"bestiary: rare domain event check ({ctx['domain']})") == "event":
                k = _draw(roller, {e["id"]: e.get("weight", 1) for e in elig}, f"bestiary: which event ({ctx['domain']})")
                ev = next(e for e in elig if e["id"] == k)
                crs = []
                for c in ev.get("creatures", []):
                    if c.get("domains") and ctx["domain"] not in c["domains"]:
                        continue
                    if c.get("min_level") and ctx["level"] < c["min_level"]:
                        continue
                    r = resolve(c["name"])
                    if r["cr"] > _cap(s, ctx["level"]):
                        continue
                    crs.append({"name": r["name"], "as": c.get("as"), "count": _count(roller, c.get("count", "1"), f"bestiary event {ev['id']}: {r['name']} count"),
                                "humanoid": r["humanoid"], "cr": r["cr"], "omen": r["omen"]})
                fam = (crs[0]["omen"] if crs else "generic")
                return dict(base, kind="event", event_id=ev["id"], name=ev["name"], creatures=crs, first_sign=ev.get("first_sign"), hook=ev.get("hook"),
                            scale=ev.get("scale"), cite=ev.get("cite"), once=bool(ev.get("once")), omen=fam, tier="rare", start_rung=0)
    T = tabs["tiers"]
    live = {t: [r for r in T[t] if r.get("w", 0) > 0] for t in TIERS}
    if tier:
        if tier not in TIERS:
            raise ValueError(f"tier must be one of {TIERS}")
        pick_t = tier
    else:
        odds = dict(tier_odds(sid, ctx, a, s))
        for t in TIERS:
            rows = live[t]
            if not rows:
                odds[t] = 0.0
                continue
            tot = sum(r["w"] for r in rows)
            nonh = sum(r["w"] for r in rows if not r["humanoid"]) / tot if tot else 0.0
            odds[t] = odds[t] * (1.0 + (bias - 1.0) * nonh) / (1.0 + (bias - 1.0) * (1 - nonh) * 0.5)
        if not any(v > 0 for v in odds.values()):
            return dict(base, kind="none", summary="no creature can be drawn here now (all held or empty)")
        pick_t = _draw(roller, odds, f"bestiary: tier ({ctx['domain']}, humanoid share {pr['humanoid_share']:.0%}, bias x{bias:g})")
    rows = live[pick_t]
    if not rows:
        return dict(base, kind="none", tier=pick_t, summary=f"the {pick_t} tier is empty here now")
    wts = {str(i): r["w"] * (bias if not r["humanoid"] else 1.0 / bias) for i, r in enumerate(rows)}
    r = rows[int(_draw(roller, wts, f"bestiary: {pick_t} creature ({ctx['domain']})"))]
    n = _count(roller, r["count"], f"bestiary: how many {r['name']}")
    fam = (a.get("families") or {}).get(r.get("family") or "") or {}
    rung = table()["signs"]["start_rung_by_tier"][pick_t]
    out = dict(base, kind="creature", tier=pick_t, name=r["name"], count=n, humanoid=r["humanoid"], cr=r["cr"], family=r.get("family"), omen=r["omen"],
               mask=r["mask"], start_rung=rung, cite=r.get("cite"), note=r.get("note"))
    if r.get("as"):
        out["as"] = r["as"]
    if fam:
        out["ecology"] = {k: fam.get(k) for k in ("lair", "eats", "wants", "faction", "cite") if fam.get(k)}
    if r["mask"]:                                                          # a mask creature: use the campaign's mask (cover + tells) when one fits
        cands, _ = masks_for(g, sid, ctx["domain"], a)
        m = next((x for x in cands if x["creature"] == r["name"]), None)
        if m is None:                                                      # no mask authored for this domain: borrow this creature's mask from another domain
            used = {x.get("mask_id") for x in peek(g).get("masks") or []}
            m = next((x for x in a.get("masks") or [] if x["creature"] == r["name"] and x["id"] not in used
                      and (not x.get("phase") or _phase_order(a, x["phase"]) <= ctx["phase_order"])), None)
        if m:
            out["mask_info"] = {"id": m["id"], "cover": m["cover"], "tells": m.get("tells", []), "reveal": m.get("reveal"), "faction": m.get("faction")}
            out["start_rung"] = 0
            out["first_sign"] = (m.get("tells") or [None])[0]
            return out
        out["omen"] = "folk"                                               # an unauthored mask reads as people first
    if not r["humanoid"]:
        out["first_sign"] = rung_line(roller, out["omen"], table()["signs"]["rungs"][rung])
    return out


def tier_odds(sid, ctx, a=None, s=None):
    """The three tier odds for this domain now: an arc table's or the taxonomy's own tier_odds, else civil odds for a civilised domain, else the default."""
    a = a or arc(sid)
    s = s or settings(sid, a)
    own = ((a.get("domains") or {}).get(ctx["domain"]) or {}).get("tier_odds") or domains()[ctx["domain"]].get("tier_odds")
    if own:
        return own
    civ = domains()[ctx["domain"]].get("civil", 0.5) * (s["night_civil_shift"] if ctx["night"] else 1.0)
    return s["tier_odds_civil"] if civ >= s.get("civil_odds_threshold", 0.8) else s["tier_odds"]


# ============================================================================ 3. signs ladder
def rung_line(roller, omen, rung, mask=None):
    """A player-safe line for one rung (no creature names).  Masks use their own tells; encounter returns None (the DM runs it)."""
    if rung == "encounter":
        return None
    if mask:
        tells = mask.get("tells") or ["something about them is wrong"]
        return tells[min(len(tells) - 1, max(0, table()["signs"]["rungs"].index(rung) - 1))] if rung != "rumor" else f"People talk about {mask.get('cover', 'someone')}: something is off."
    cands = []
    lv = table()["signs"]["ecology_level"].get(rung)
    rl = table().get("rung_lines", {})
    if lv:
        try:
            import ecology
            fam = ecology.table()["omens"].get(omen) or {}
            cands += list(fam.get(str(lv)) or [])
        except Exception:
            pass
    cands += list((rl.get(omen) or {}).get(rung) or [])
    if not cands:
        cands = list((rl.get("generic") or {}).get(rung) or []) or ["Something is not right here."]
    k = _draw(roller, {str(i): 1 for i in range(len(cands))}, f"bestiary signs: {rung} line ({omen})")
    return cands[int(k)]


def _hours(roller, tier):
    expr = table()["signs"]["hours_per_rung"].get(tier, "1d6")
    return _count(roller, expr, f"bestiary signs: hours to the next rung ({tier})")


def stage(g, roller, result, t=None, rung=None, mask=None):
    """Open a signs thread from a roll result (or a mask).  Writes game['bestiary']['threads'] (caller owns the save).  -> the thread."""
    st = state(g)
    st["seq"] += 1
    rungs = table()["signs"]["rungs"]
    t = t if t is not None else g.get("t", 0)
    r0 = result.get("start_rung", 0) if rung is None else int(rung)
    th = {"id": f"bt{st['seq']}", "name": result.get("name"), "as": result.get("as"), "kind": result.get("kind", "creature"), "event_id": result.get("event_id"),
          "creatures": result.get("creatures"), "count": result.get("count"), "omen": result.get("omen", "generic"), "family": result.get("family"),
          "domain": result.get("domain"), "tier": result.get("tier", "rare"), "rung": r0, "rung_name": rungs[r0], "status": "open", "started_t": t,
          "next_t": t + _hours(roller, result.get("tier", "rare")) * 3600, "history": [], "dm_only": True}
    mask = mask or result.get("mask_info")
    if mask:
        th["mask"] = mask
        if result.get("mask_info"):                                       # a rolled mask creature is placed now (draw_mask records its own)
            st["masks"].append({"mask_id": mask["id"], "creature": result.get("name"), "cover": mask.get("cover"), "npc_id": mask.get("npc_id"),
                                "domain": result.get("domain"), "t": t, "revealed": False, "thread": th["id"], "dm_only": True})
    line = result.get("first_sign") if r0 == result.get("start_rung", 0) and result.get("first_sign") else rung_line(roller, th["omen"], rungs[r0], mask)
    th["history"].append({"rung": rungs[r0], "t": t, "line": line})
    if rungs[r0] == "encounter":
        th["status"] = "encounter"
    st["threads"].append(th)
    return th


def due(g, t=None):
    t = t if t is not None else (g or {}).get("t", 0)
    return [th for th in peek(g).get("threads") or [] if th.get("status") == "open" and th.get("next_t", 0) <= t]


def advance(g, roller, tid=None, t=None, force=False):
    """Move due threads (or one by id; force ignores the clock) up one rung.  Reaching 'encounter' records the creature in the meter.  -> [changed]."""
    st = state(g)
    t = t if t is not None else g.get("t", 0)
    rungs = table()["signs"]["rungs"]
    out = []
    for th in st["threads"]:
        if th.get("status") != "open":
            continue
        if tid and th["id"] != tid:
            continue
        if not tid and th.get("next_t", 0) > t:
            continue
        if tid and not force and th.get("next_t", 0) > t:
            continue
        th["rung"] = min(len(rungs) - 1, th["rung"] + 1)
        th["rung_name"] = rungs[th["rung"]]
        line = rung_line(roller, th.get("omen", "generic"), th["rung_name"], th.get("mask"))
        th["history"].append({"rung": th["rung_name"], "t": t, "line": line})
        if th["rung_name"] == "encounter":
            th["status"] = "encounter"
            for nm in ([c["name"] for c in th.get("creatures") or []] or [th.get("name")]):
                if nm:
                    record(g, nm, "monster" if th.get("mask") else None, source=f"signs:{th['id']}", t=t)
        else:
            th["next_t"] = t + _hours(roller, th.get("tier", "rare")) * 3600
        out.append(th)
    return out


def close(g, tid, status):
    for th in state(g)["threads"]:
        if th["id"] == tid:
            th["status"] = status
            return th
    raise KeyError(f"no signs thread {tid!r}")


# ============================================================================ 5. masks
def _protected_ids(sid):
    ids = set()
    for fn in ("companions.json", "party.json"):
        try:
            with open(common.static_path("world", "campaigns", sid, fn), encoding="utf8") as fh:
                d = json.load(fh)
            if isinstance(d, dict):
                for k in ("companions", "members", "party"):
                    v = d.get(k)
                    if isinstance(v, dict):
                        ids |= {norm(x) for x in v}
                    elif isinstance(v, list):
                        ids |= {norm(x if isinstance(x, str) else (x or {}).get("id", "")) for x in v}
                ids |= {norm(x) for x in d if not x.startswith("_") and x not in ("companions", "members", "party", "schema")}
        except Exception:
            pass
    return {i for i in ids if i}


def mask_allowed(sid, npc_id):
    """A mask may sit only on a generic NPC slot: never a PC, never a companion, never a protected id."""
    if not npc_id:
        return True, "new generic slot"
    if norm(npc_id) in _protected_ids(sid):
        return False, f"{npc_id} is a PC or companion: masks never go on them"
    try:
        with open(os.path.join(_records_dir(sid), f"{npc_id}.json"), encoding="utf8") as fh:
            r = json.load(fh)
        if r.get("role") in ("pc", "companion") or str(r.get("tier")) in ("T2", "2"):
            return False, f"{npc_id} is a {r.get('role') or 'companion'} record: masks never go on them"
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return True, "generic NPC slot"


def masks_for(g, sid=None, domain=None, a=None):
    a = a or arc(sid)
    ctx = context(g, sid, domain, a)
    used = {m.get("mask_id") for m in peek(g).get("masks") or []}
    out = []
    for m in a.get("masks") or []:
        if m.get("domains") and ctx["domain"] not in m["domains"]:
            continue
        if m.get("phase") and _phase_order(a, m["phase"]) > ctx["phase_order"]:
            continue
        if m["id"] in used:
            continue
        out.append(m)
    return out, ctx


def draw_mask(roller, g, sid=None, domain=None, npc_id=None, a=None):
    """Pick an eligible mask for the domain (logged), check the NPC slot, open a signs thread at 'sign'.  Writes the save (caller owns it)."""
    a = a or arc(sid)
    sid = sid or a.get("scope")
    ok, why = mask_allowed(sid, npc_id)
    if not ok:
        raise ValueError(why)
    cands, ctx = masks_for(g, sid, domain, a)
    if not cands:
        raise ValueError(f"no unused mask fits {ctx['domain']} in phase {ctx['phase']}")
    k = _draw(roller, {m["id"]: m.get("weight", 1) for m in cands}, f"bestiary: mask ({ctx['domain']})")
    m = next(x for x in cands if x["id"] == k)
    r = resolve(m["creature"])
    st = state(g)
    rec = {"mask_id": m["id"], "creature": r["name"], "cover": m["cover"], "npc_id": npc_id, "domain": ctx["domain"], "t": g.get("t"), "revealed": False, "dm_only": True}
    st["masks"].append(rec)
    th = stage(g, roller, {"name": r["name"], "kind": "mask", "omen": r["omen"], "domain": ctx["domain"], "tier": "rare", "start_rung": 0, "count": 1}, rung=0,
               mask={"id": m["id"], "cover": m["cover"], "tells": m.get("tells", []), "reveal": m.get("reveal"), "faction": m.get("faction"), "npc_id": npc_id})
    rec["thread"] = th["id"]
    return rec, th


# ============================================================================ seams
def hint(g, sid=None):
    """Compact DM-ONLY hint for other seams (scene / wander / rest / director): pressure + due signs, or None.  Never raises, never writes."""
    try:
        sid = sid or _scope_active()
        pr = pressure(g, sid)
        d = due(g)
        dom = domain_for_game(g, sid)
        out = {"domain": dom, "humanoid_share": pr["humanoid_share"], "over_cap": pr["over"], "bias": pr["bias"],
               "signs_due": [{"id": th["id"], "next_rung": table()["signs"]["rungs"][min(5, th["rung"] + 1)]} for th in d], "dm_only": True}
        if pr["over"]:                                                     # no dice: the strongest non-humanoid options here, for the next hook or rumor
            tb = domain_tiers(sid, dom, g)
            rows = sorted((r for t in TIERS for r in tb["tiers"][t] if not r.get("humanoid") and r.get("w", 0) > 0), key=lambda r: -r["w"])
            out["lean_toward"] = [r["name"] + (f" ({r['as']})" if r.get("as") else "") for r in rows[:3]]
            out["say"] = "humanoid-heavy lately: seed a monster sign (`bestiary roll --stage`)"
        return out
    except Exception:
        return None


def validate(sid=None):
    """-> list of problems (unresolvable creatures, unknown domains/phases/families).  [] = clean."""
    probs = []
    a = arc(sid)
    D = domains()
    ph = {p["id"] for p in phases(a)}
    fams = a.get("families") or {}
    for did, tab in (a.get("domains") or {}).items():
        if did not in D:
            probs.append(f"arc domain {did!r} is not in the taxonomy")
        for t in TIERS:
            for e in tab.get(t, []):
                try:
                    resolve(e["name"])
                except KeyError as ex:
                    probs.append(f"{did}/{t}: {ex}")
                if e.get("phase") and e["phase"] not in ph:
                    probs.append(f"{did}/{t}/{e['name']}: unknown phase {e['phase']!r}")
                if e.get("family") and e["family"] not in fams:
                    probs.append(f"{did}/{t}/{e['name']}: unknown family {e['family']!r}")
    for fid, f in fams.items():
        for c in f.get("creatures", []):
            try:
                resolve(c)
            except KeyError as ex:
                probs.append(f"family {fid}: {ex}")
    for ev in list(a.get("events") or []) + list(table().get("events") or []):
        for c in ev.get("creatures", []):
            try:
                resolve(c["name"])
            except KeyError as ex:
                probs.append(f"event {ev['id']}: {ex}")
        for d in ev.get("domains", []):
            if d not in D:
                probs.append(f"event {ev['id']}: unknown domain {d!r}")
        if ev.get("phase_min") and ev["phase_min"] not in ph and ev in (a.get("events") or []):
            probs.append(f"event {ev['id']}: unknown phase {ev['phase_min']!r}")
    for m in a.get("masks") or []:
        try:
            resolve(m["creature"])
        except KeyError as ex:
            probs.append(f"mask {m['id']}: {ex}")
    return probs


# ============================================================================ CLI
def _fmt_tier(rows):
    out = []
    for r in rows:
        if r.get("error"):
            out.append(f"{r['name']} (ERROR {r['error']})")
            continue
        s = f"{r['name']}" + (f" [as {r['as']}]" if r.get("as") else "") + f" {r['count']} (CR {r['cr']:g}{', H' if r['humanoid'] else ''}{', MASK' if r['mask'] else ''})"
        s += " HELD" if r["held"] else f" {r['pct']}%"
        out.append(s)
    return out


def cmd_bestiary(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "bestiary", res)
    act = a.action or "domain"
    rest = a.rest or []
    if not ctx.args.dm:
        return out({"ok": True, "summary": "the creature arc director is DM-only: add --dm", "facts": []})
    sid = a.scope or _scope_active()
    A = arc(sid)
    try:
        if act == "domains":
            return out({"ok": True, "summary": f"{len(domains())} domains", "facts": [], "domains": {k: v["label"] + ("  [authored]" if k in (A.get("domains") or {}) else "") for k, v in domains().items()}})
        st, g = s.peek()
        over = {}
        if a.night:
            over["night"] = True
        if a.day:
            over["night"] = False
        if a.level:
            over["level"] = a.level
        if a.phase and act != "phase":
            over["phase"] = a.phase
        dom = a.domain or (rest[0] if act == "domain" and rest else None)
        if act == "domain":
            tb = domain_tiers(sid, dom, g, a=A, **over)
            c = tb["context"]
            lab = table()["tier_labels"]
            fact = {"type": "BESTIARY_DOMAIN", "dm_only": True, "domain": tb["domain"], "source": tb["source"], "phase": c["phase"], "night": c["night"], "level": c["level"],
                    **{lab[t]: _fmt_tier(tb["tiers"][t]) for t in TIERS}}
            return out({"ok": True, "summary": f"{tb['label']} ({tb['source']} table; phase {c['phase']}; {'night' if c['night'] else 'day'}; L{c['level']})", "facts": [fact], "tiers": tb["tiers"], "cite": tb.get("cite")})
        if act == "arc":
            cur = current_phase(g, sid, A)
            fams = {k: {x: v.get(x) for x in ("label", "creatures", "lair", "eats", "wants", "faction", "cite") if v.get(x)} for k, v in (A.get("families") or {}).items()}
            return out({"ok": True, "summary": f"arc ({A['source']}): phase {cur.get('id')} ({cur.get('why')})", "facts": [{"type": "BESTIARY_ARC", "dm_only": True, "phase": cur.get("id")}],
                        "premise": A.get("premise"), "phases": [{k: p.get(k) for k in ("id", "label", "families", "enters_when", "note")} for p in phases(A)], "families": fams})
        if act == "pressure":
            pr = pressure(g, sid, A)
            return out({"ok": True, "summary": f"humanoid share {pr['humanoid_share']:.0%} of last {len(pr['recent'])} (cap {pr['cap']:.0%}): " + (f"OVER, next draw leans monster x{pr['bias']:g}" if pr["over"] else "under the cap"),
                        "facts": [{"type": "BESTIARY_PRESSURE", **pr}], "pressure": pr})
        if act == "events":
            elig, allv = events(g, sid, dom, A)
            return out({"ok": True, "summary": f"{len(elig)} event seeds eligible now", "facts": [{"type": "BESTIARY_EVENTS", "dm_only": True, "eligible": [e["id"] for e in elig]}], "events": allv})
        if act == "phase":
            if rest and rest[0] in ("set", "clear"):
                if rest[0] == "set" and (len(rest) < 2 or rest[1] not in {p["id"] for p in phases(A)}):
                    return out({"ok": False, "summary": f"phase set <id>: one of {[p['id'] for p in phases(A)]}", "facts": []})
                with s.mutate("bestiary") as st2:
                    g2 = s.game(st2)
                    bs = state(g2)
                    if rest[0] == "set":
                        bs["phase"] = rest[1]
                    else:
                        bs.pop("phase", None)
                    s.log("FACT", data={"type": "BESTIARY_PHASE", "dm_only": True, "phase": bs.get("phase")})
                return out({"ok": True, "summary": f"phase override {'set to ' + rest[1] if rest[0] == 'set' else 'cleared'}", "facts": []})
            cur = current_phase(g, sid, A)
            return out({"ok": True, "summary": f"phase {cur.get('id')} ({cur.get('why')})", "facts": [], "phase": cur})
        if act == "roll":
            res = roll(s.roller, g, sid, dom, a.tier, allow_event=not a.no_event, a=A, ctx_over=over)
            facts = [{"type": "BESTIARY_ROLL", **res}]
            if (a.stage or a.commit) and res.get("kind") in ("creature", "event"):
                with s.mutate("bestiary") as st2:
                    g2 = s.game(st2)
                    if a.commit:
                        for c in (res.get("creatures") or [{"name": res["name"], "count": res.get("count", 1)}]):
                            record(g2, c["name"], source="roll --commit", count=c.get("count", 1))
                        if res["kind"] == "event":
                            state(g2)["events_fired"][res["event_id"]] = g2.get("t")
                    else:
                        th = stage(g2, s.roller, res)
                        if res["kind"] == "event":
                            state(g2)["events_fired"][res["event_id"]] = g2.get("t")
                        facts.append({"type": "BESTIARY_SIGNS", "dm_only": True, "thread": th["id"], "rung": th["rung_name"], "line": th["history"][-1]["line"]})
                    s.log("FACT", data={"type": "BESTIARY_ROLL", "dm_only": True, "kind": res["kind"], "name": res.get("name"), "staged": bool(a.stage), "committed": bool(a.commit)})
            what = res.get("name") if res["kind"] != "creature" else f"{res['count']} x {res['name']}" + (f" (as {res['as']})" if res.get("as") else "")
            return out({"ok": True, "summary": f"{res['kind']}: {what} [{res.get('tier')}] in {res['domain']}" + (" (staged as signs)" if a.stage else " (committed)" if a.commit else ""), "facts": facts, "roll": res})
        if act == "seen":
            if not rest:
                return out({"ok": False, "summary": "bestiary seen <name> [--kind humanoid|monster]", "facts": []})
            nm = " ".join(rest)
            with s.mutate("bestiary") as st2:
                g2 = s.game(st2)
                e = record(g2, nm, a.kind, source=a.source or "seen")
                s.log("FACT", data={"type": "BESTIARY_SEEN", "dm_only": True, **e})
            return out({"ok": True, "summary": f"recorded {nm} ({e['kind']})", "facts": [{"type": "BESTIARY_SEEN", "dm_only": True, **e}]})
        if act == "signs":
            sub = rest[0] if rest else "list"
            if sub == "list":
                ths = [th for th in peek(g).get("threads") or [] if th.get("status") in ("open", "encounter")]
                d = {th["id"] for th in due(g)}
                return out({"ok": True, "summary": f"{len(ths)} live threads, {len(d)} due", "facts": [{"type": "BESTIARY_SIGNS", "dm_only": True, "threads": [
                    {"id": th["id"], "name": th.get("name"), "rung": th["rung_name"], "status": th["status"], "due": th["id"] in d, "last_line": th["history"][-1]["line"] if th["history"] else None} for th in ths]}]})
            if sub in ("advance", "tick", "meet", "drop"):
                with s.mutate("bestiary") as st2:
                    g2 = s.game(st2)
                    if sub in ("meet", "drop"):
                        if len(rest) < 2:
                            return out({"ok": False, "summary": f"bestiary signs {sub} <id>", "facts": []})
                        th = close(g2, rest[1], "met" if sub == "meet" else "dropped")
                        if sub == "meet":
                            record(g2, th.get("name") or "?", "monster", source=f"signs:{th['id']}")
                        ch = [th]
                    else:
                        tid = rest[1] if sub == "advance" and len(rest) > 1 else None
                        ch = advance(g2, s.roller, tid, force=bool(tid))
                    s.log("FACT", data={"type": "BESTIARY_SIGNS", "dm_only": True, "action": sub, "threads": [th["id"] for th in ch]})
                return out({"ok": True, "summary": f"{sub}: {len(ch)} thread(s)", "facts": [{"type": "BESTIARY_SIGNS", "dm_only": True,
                            "changed": [{"id": th["id"], "rung": th["rung_name"], "status": th["status"], "line": th["history"][-1]["line"] if th["history"] else None} for th in ch]}]})
            return out({"ok": False, "summary": "bestiary signs list|advance [id]|tick|meet <id>|drop <id>", "facts": []})
        if act == "mask":
            sub = rest[0] if rest else "list"
            if sub == "list":
                cands, c = masks_for(g, sid, dom, A)
                return out({"ok": True, "summary": f"{len(cands)} masks fit {c['domain']}; {len(peek(g).get('masks') or [])} placed", "facts": [{"type": "BESTIARY_MASKS", "dm_only": True,
                            "available": [{"id": m["id"], "creature": m["creature"], "cover": m["cover"]} for m in cands], "placed": peek(g).get("masks") or []}]})
            if sub == "draw":
                with s.mutate("bestiary") as st2:
                    g2 = s.game(st2)
                    rec, th = draw_mask(s.roller, g2, sid, dom, a.npc, A)
                    s.log("FACT", data={"type": "BESTIARY_MASK", "dm_only": True, "mask_id": rec["mask_id"], "thread": th["id"]})
                return out({"ok": True, "summary": f"mask placed: {rec['cover']} (DM-only: {rec['creature']}); signs thread {th['id']}", "facts": [{"type": "BESTIARY_MASK", **rec, "first_tell": th["history"][-1]["line"]}]})
            if sub == "reveal" and len(rest) > 1:
                with s.mutate("bestiary") as st2:
                    g2 = s.game(st2)
                    hit = next((m for m in state(g2)["masks"] if m["mask_id"] == rest[1] or m.get("thread") == rest[1]), None)
                    if not hit:
                        return out({"ok": False, "summary": f"no placed mask {rest[1]!r}", "facts": []})
                    hit["revealed"] = True
                    record(g2, hit["creature"], "monster", source=f"mask:{hit['mask_id']}")
                    try:
                        close(g2, hit.get("thread"), "met")
                    except KeyError:
                        pass
                    s.log("FACT", data={"type": "BESTIARY_MASK_REVEAL", "dm_only": True, "mask_id": hit["mask_id"]})
                return out({"ok": True, "summary": f"revealed: {hit['cover']} was a {hit['creature']}", "facts": [{"type": "BESTIARY_MASK_REVEAL", "dm_only": True, **hit}]})
            return out({"ok": False, "summary": "bestiary mask list|draw [--domain D] [--npc id]|reveal <id>", "facts": []})
        if act == "validate":
            p = validate(sid)
            return out({"ok": not p, "summary": "clean" if not p else f"{len(p)} problems", "facts": [], "problems": p})
    except (KeyError, ValueError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})
    return out({"ok": False, "summary": "bestiary domain|domains|arc|pressure|events|phase|roll|seen|signs|mask|validate", "facts": []})


def register(sp, add, helpers=None):
    s = add("bestiary", cmd_bestiary, help="Creature Arc Director (DM-only, needs --dm): domain [<place>] | domains | arc | pressure | events | phase [set <id>|clear] | roll [--domain --tier --stage --commit] | seen <name> | signs [list|advance|tick|meet|drop] | mask [list|draw|reveal] | validate")
    s.add_argument("action", nargs="?", default="domain", choices=["domain", "domains", "arc", "pressure", "events", "phase", "roll", "seen", "signs", "mask", "validate"])
    s.add_argument("rest", nargs="*")
    s.add_argument("--domain")
    s.add_argument("--tier", choices=list(TIERS))
    s.add_argument("--scope")
    s.add_argument("--phase")
    s.add_argument("--level", type=int)
    s.add_argument("--night", action="store_true")
    s.add_argument("--day", action="store_true")
    s.add_argument("--no-event", dest="no_event", action="store_true")
    s.add_argument("--stage", action="store_true", help="roll: open a signs thread instead of springing it")
    s.add_argument("--commit", action="store_true", help="roll: it happens now; record it in the pressure meter")
    s.add_argument("--kind", choices=["humanoid", "monster"])
    s.add_argument("--source")
    s.add_argument("--npc", help="mask draw: an existing generic NPC id to sit behind (never a PC or companion)")


if __name__ == "__main__":
    import sys
    sid = sys.argv[1] if len(sys.argv) > 1 else "demo"
    p = validate(sid)
    print("clean" if not p else "\n".join(p))
