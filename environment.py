#!/usr/bin/env python3.11
"""environment.py (FB-156): the ENVIRONMENT TRACKER and the tier-weighted ENCOUNTER POOL.

The party always stands somewhere: one PRIMARY place plus optional SECONDARY places (the taxonomy in data/tables/environments.json: the 19 ecology places plus
city_street, sewer, keep, road, riverside, volcanic, hells_wasteland, infernal_city, deep_sea).  The campaign state remembers it, and `encounter_pool()` turns
"where we are, what world this is, how strong the party is, what time and weather" into a WEIGHTED list of creatures from the Monster Manual: S heavily weighted,
A good, B some, C rare, F near zero, filtered by place and CR.  So the creatures that turn up belong to the place and make it special.

STATE (backward compatible).  game["environment"] = {"primary", "secondary": [...], "source": "set"|"derived", "since_t", ...}.  A MISSING key (every legacy save) means
"derive it on the fly from the scene / region / world default"; nothing here ever writes unless a command asks, and nothing crashes on a legacy save.

HIDDEN MECHANICS.  Pool output is DM-ONLY (narrator tool).  Facts carry it under keys ending `_dm_only`, which `game.redact_for_narrator` strips; the CLI prints it only with
`--dm`.  `player_line()` returns the only player-safe text (the place label, no creature names).  Tiers are ADVISORY; nothing is hidden from any world.

    python3.11 cli.py environment show [--band current|stretch|auto|N] [--n 12] [--world harbor_demo]       (read-only; pool needs --dm)
    python3.11 cli.py environment set <place> [--secondary p ...]      (writes the campaign state: use on a test copy during development)
    python3.11 cli.py environment derive [--dry]                       (re-derive from scene/region and store as source=derived)
    python3.11 cli.py environment places                               (the taxonomy)
"""
import json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
TABLES = os.path.join(HERE, "data", "tables")
_C = {}


# ----------------------------------------------------------------------------- data
def _load(name):
    p = os.path.join(TABLES, name)
    mt = os.path.getmtime(p)
    if _C.get(name, (None,))[0] != mt:
        with open(p, encoding="utf8") as fh:
            _C[name] = (mt, json.load(fh))
    return _C[name][1]


def taxonomy():
    return _load("environments.json")


def tiers():
    return _load("monster_tiers.json")


def profiles():
    return _load("world_profiles.json")


def places():
    return list(taxonomy()["places"])


def norm_key(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s or "").lower()).strip("_")


def parse_place(p):
    """-> a taxonomy place id.  Accepts ids, aliases, ecology aliases.  Raises ValueError (with the list) for anything unknown."""
    T = taxonomy()
    k = norm_key(p)
    k = k[4:] if k.startswith("the_") else k
    if not k:
        raise ValueError("empty place")
    k = T["aliases"].get(k, k)
    if k in T["places"]:
        return k
    try:
        import ecology
        e = ecology.parse_place(p)
        if e in T["places"]:
            return e
    except Exception:
        pass
    raise ValueError(f"unknown place {p!r}; use one of: {', '.join(T['places'])}")


def label(place):
    return taxonomy()["places"].get(place, {}).get("label", place)


def ecology_place(env_or_place):
    """The base ecology place for hour/weather curves (so ecology.py is untouched)."""
    pl = env_or_place["primary"] if isinstance(env_or_place, dict) else env_or_place
    return taxonomy()["places"].get(pl, {}).get("ecology_place", "plain")


# ----------------------------------------------------------------------------- world profile
def profile_id(scope_id=None):
    """world profile id for a campaign scope id (default: the active scope); generic_demoworld when nothing matches.  Never raises."""
    sm = profiles().get("scope_map", {})
    try:
        if scope_id is None:
            import scope
            scope_id = scope.active()
    except Exception:
        scope_id = None
    if scope_id in sm:
        return sm[scope_id]
    for pid, p in profiles()["profiles"].items():
        if scope_id and (scope_id in p.get("scopes", []) or scope_id in p.get("packs", [])):
            return pid
    return "generic_demoworld"


def world(pid):
    P = profiles()["profiles"]
    if pid not in P:
        raise ValueError(f"unknown world profile {pid!r}; use one of: {', '.join(P)}")
    return P[pid]


# ----------------------------------------------------------------------------- derive / get / set
def _keyword_place(text):
    K = taxonomy()["keywords"]
    t = " " + str(text or "").lower() + " "
    for pl in K["order"]:
        for w in K["words"].get(pl, []):
            if re.search(r"(?<![a-z])" + re.escape(w.lower()), t):
                return pl, w
    return None, None


def derive(g, pid=None, scope_id=None, rest_where=None):
    """Derive the environment from what the game knows: current scene > rest location > region > the world's default.  Pure; never raises.
    -> {"primary", "secondary": [...], "source": "derived", "evidence": "..."}"""
    try:
        pid = pid or profile_id(scope_id)
        default = world(pid)["default_environment"]
    except Exception:
        pid, default = "generic_demoworld", "road"
    ev, primary, sec = "", None, []
    try:
        sc = g.get("scene") if isinstance(g, dict) else None
        if isinstance(sc, dict):
            txt = " ".join(str(sc.get(k) or "") for k in ("place", "place_id", "type"))
            pl, w = _keyword_place(txt)
            if pl:
                primary, ev = pl, f"scene {txt.strip()!r} matches {w!r}"
        if not primary and rest_where:
            try:
                import ecology
                primary = parse_place(ecology.place_for_rest(rest_where))
                ev = f"rest location {rest_where!r}"
            except Exception:
                pass
        if not primary and isinstance(g, dict) and g.get("region"):
            rm = taxonomy()["keywords"]["region_map"]
            rg = norm_key(g["region"])
            cand = rm.get(rg) or rg
            try:
                primary = parse_place(cand)
                ev = f"region {g['region']!r}"
            except ValueError:
                pass
    except Exception as e:     # a malformed legacy save must never break a command
        ev = f"derive fell back ({type(e).__name__})"
    if not primary:
        primary, ev = default, f"world default for {pid}"
    return {"primary": primary, "secondary": sec, "source": "derived", "evidence": ev, "world": pid}


def get(g, pid=None, scope_id=None, rest_where=None):
    """The environment to use NOW: the stored one if valid, else derived on the fly (never written).  Never raises, never mutates g."""
    try:
        e = g.get("environment") if isinstance(g, dict) else None
        if isinstance(e, dict) and e.get("primary"):
            prim = parse_place(e["primary"])
            sec = []
            for s in e.get("secondary") or []:
                try:
                    q = parse_place(s)
                    if q != prim and q not in sec:
                        sec.append(q)
                except ValueError:
                    pass
            return {"primary": prim, "secondary": sec, "source": e.get("source", "set"), "since_t": e.get("since_t"), "stored": True}
    except Exception:
        pass
    d = derive(g, pid, scope_id, rest_where)
    d["stored"] = False
    return d


def is_tracked(g):
    """True when this save has opted in (an `environment` key exists): scene / wander / rest / pivot seams then add DM-only pool hints."""
    return isinstance(g, dict) and isinstance(g.get("environment"), dict)


def store(g, primary, secondary=(), source="set", note=None):
    """Write the environment into the game dict (the caller owns the save / mutate).  -> the stored dict."""
    prim = parse_place(primary)
    sec = []
    for s in secondary or []:
        q = parse_place(s)
        if q != prim and q not in sec:
            sec.append(q)
    e = {"primary": prim, "secondary": sec, "source": source, "since_t": int(g.get("t", 0)) if isinstance(g, dict) else 0}
    if note:
        e["note"] = note
    g["environment"] = e
    return e


def auto_update(g, scope_id=None):
    """Scene seam: when the save is tracked and the environment is NOT pinned by hand, follow the new scene.  No-op for legacy saves.  -> True if changed."""
    if not is_tracked(g) or g["environment"].get("source") == "set":
        return False
    d = derive(g, scope_id=scope_id)
    cur = g["environment"]
    if cur.get("primary") == d["primary"]:
        return False
    store(g, d["primary"], d["secondary"], source="derived", note=d["evidence"])
    return True


# ----------------------------------------------------------------------------- level band
def level_of(band, pid):
    """party_level_band -> (level used for CR fit, label).  band: 'current' | 'stretch' | int | (lo, hi) | {'level': n}."""
    pl = world(pid)["party_level"]
    if band in (None, "", "current", "now"):
        return int(pl["current"]), "current"
    if band == "stretch":
        return int(pl["stretch"]), "stretch"
    if isinstance(band, dict):
        band = band.get("level") or band.get("hi") or pl["current"]
    if isinstance(band, (tuple, list)):
        return max(1, int(max(band))), f"{min(band)}-{max(band)}"
    return max(1, int(band)), f"level {int(band)}"


# ----------------------------------------------------------------------------- the encounter pool
def _time_ctx(time, weather, place):
    """ecology context for hour/weather curves, or None.  time: game seconds, an hour 0-24, or None."""
    if time is None:
        return None
    try:
        import ecology
        t = float(time)
        if 0 <= t < 48:
            t = 20 * 86400 + int(t * 3600)
        return ecology.build_context(int(t), ecology_place(place), weather or "clear")
    except Exception:
        return None


def encounter_pool(world_profile, environment, party_level_band="current", time=None, weather=None, n=12, include_set_pieces=False, secondary_weight=0.6, min_env=0.2):
    """DM-ONLY.  -> a list (best first) of {name, tier, tier_world, weight, pct, cr, env_fit, why, tags, state, dm_only: True}.

      world_profile      id from world_profiles.json (harbor_demo, avernus_gate_keep, ...) or a campaign scope id
      environment        a place id, or {"primary": p, "secondary": [..]} (as stored by `environment set`)
      party_level_band   'current' | 'stretch' | int level | (lo, hi)
      time, weather      game seconds (or an hour 0-24) and a weather state: night and fog favour the dead; None = no hour curve
      n                  how many entries to return (all if 0)

    S is weighted x12, A x6, B x2.5, C x0.6, F x0.02 (data/tables/world_profiles.json `pool_weights`), times the environment fit and the hour/weather activity.  The tier is
    RE-COMPUTED for this environment (a devil is S on the Avernus wasteland and only B in a harbour).  Creatures above the party's boss cap (CR > 1.5 x level) are dropped
    unless include_set_pieces.  Deterministic: no dice are rolled; use pick() to draw from the list with a logged roll."""
    import tier_monsters as TM
    TJ, P = tiers(), profiles()
    pid = world_profile if world_profile in P["profiles"] else profile_id(world_profile)
    prof = dict(world(pid))
    prof["type_base"] = P["type_base"]
    env = environment if isinstance(environment, dict) else {"primary": environment, "secondary": []}
    prim = parse_place(env["primary"])
    pw = {prim: 1.0}
    for s in env.get("secondary") or []:
        q = parse_place(s)
        pw.setdefault(q, secondary_weight)
    lvl, _ = level_of(party_level_band, pid)
    cfg, thr, wts = P["cr_fit"], P["tiers"]["thresholds"], P["tiers"]["pool_weights"]
    cap = int(cfg["cap_factor"] * lvl)
    ctx = _time_ctx(time, weather, prim)
    try:
        import ecology
    except Exception:
        ecology = None
    wrows = TJ["worlds"][pid]["monsters"]
    ban_lift = bool(prof.get("hooks", {}).get("sea_hell"))
    out = []
    for name, f in TJ["features"].items():
        if f.get("dup_of"):
            continue
        if f["cr"] > cap and not include_set_pieces:
            continue
        rel, parts = TM.relevance(prof, f, pw, 0, wts=(0.58, 0.30, 0.12))     # a SPECIFIC place weighs more than the world-wide place set
        row = wrows.get(name, {})
        rel += row.get("bonus", 0.0)
        env_fit = parts["env"]
        if env_fit < min_env:
            continue
        if parts["banned"] and name not in prof.get("ban_exempt_names", []):
            rel = min(rel, 24.0 if ban_lift else 10.0)
        score = rel * TM.crfit(f["cr"], lvl, cfg, parts["theme"])
        tier = TM.tier_of(score, thr)
        act, state = 1.0, None
        if ctx and ecology and f.get("eco"):
            try:
                a = ecology.activity(f["eco"], ctx)
                act = max(0.25, min(1.6, a["ratio"] * a["mods"]))
                state = a["state"]
            except Exception:
                pass
        w = wts[tier] * (env_fit ** 1.5) * act
        if w <= 0:
            continue
        why = f"{parts['theme_tag']} {parts['theme']:g}, place {env_fit:g}" + (f", {state} at this hour" if state else "") + (f", set piece" if f["cr"] > cap else "") + (f", DATA: {f['data_flag']}" if f.get("data_flag") else "")
        out.append({"name": name, "tier": tier, "tier_world": row.get("tier"), "weight": round(w, 4), "cr": f["cr"], "env_fit": env_fit, "why": why, "tags": [t for t in f["tags"] if t in prof["themes"]][:4], "state": state,
                    "in_pack": row.get("in_pack"), "dm_only": True})
    out.sort(key=lambda r: (-r["weight"], r["name"]))
    tot = sum(r["weight"] for r in out) or 1.0
    for r in out:
        r["pct"] = round(100 * r["weight"] / tot, 2)
    return out[:n] if n else out


def pick(roller, pool, who="environment", context="encounter pool pick"):
    """One logged weighted draw from a pool (the dice service, never improvised).  -> the chosen entry or None."""
    if not pool:
        return None
    k = roller.draw({str(i): max(1e-6, r["weight"]) for i, r in enumerate(pool)}, who=who, context=context)[0]
    return pool[int(k)]


def pool_for_game(g, n=8, band=None, scope_id=None, pid=None, rest_where=None):
    """The pool for a save's current environment / time / weather (DM-ONLY).  band None = the profile's current band (or `g['party_level']` if band == 'auto')."""
    pid = pid or profile_id(scope_id)
    env = get(g, pid, scope_id, rest_where)
    if band == "auto":
        try:
            band = int(g.get("party_level"))
        except Exception:
            band = "current"
    weather = None
    try:
        weather = ((g.get("weather") or {}).get("today") or {}).get("state")
    except Exception:
        pass
    return env, encounter_pool(pid, env, band or "current", g.get("t") if isinstance(g, dict) else None, weather, n)


def hint(g, n=6, scope_id=None):
    """Compact DM-ONLY hint for the seams (wander / scene / rest / pivot): [{name, tier, pct}] or None when this save is not tracked or anything fails."""
    try:
        if not is_tracked(g):
            return None
        env, pool = pool_for_game(g, n=n, scope_id=scope_id)
        return {"environment": env["primary"], "secondary": env.get("secondary", []), "pool": [{"name": r["name"], "tier": r["tier"], "pct": r["pct"]} for r in pool]}
    except Exception:
        return None


def player_line(g=None, env=None):
    """The only PLAYER-SAFE text: where the party is, no creature names."""
    env = env or get(g or {})
    s = label(env["primary"])
    for q in env.get("secondary") or []:
        s += f" (with {label(q)})"
    return s


# ----------------------------------------------------------------------------- CLI
def _public_env(e):
    return {k: e[k] for k in ("primary", "secondary", "source") if k in e} | {"label": player_line(env=e)}


def cmd_environment(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "environment", res)
    act = a.action
    if act == "places":
        T = taxonomy()["places"]
        return out({"ok": True, "summary": f"{len(T)} places", "facts": [], "places": {k: v["label"] + ("" if v.get("base") else "  [extension]") for k, v in T.items()}})
    st, g = s.peek()
    scope_id = None
    try:
        import scope
        scope_id = scope.active()
    except Exception:
        pass
    pid = a.world or profile_id(scope_id)
    try:
        world(pid)
    except ValueError as e:
        return out({"ok": False, "summary": str(e), "facts": []})
    if act in ("set", "derive") and a.place is None and act == "set":
        return out({"ok": False, "summary": "environment set <place> [--secondary p ...]", "facts": []})
    if act == "set":
        try:
            parse_place(a.place)
            [parse_place(x) for x in a.secondary or []]
        except ValueError as e:
            return out({"ok": False, "summary": str(e), "facts": []})
        with s.mutate("environment") as st2:
            g2 = s.game(st2)
            e = store(g2, a.place, a.secondary or [], source="set", note=a.note)
            s.log("FACT", data={"type": "ENVIRONMENT", "primary": e["primary"], "secondary": e["secondary"], "source": "set"})
        res = {"ok": True, "summary": f"environment set: {player_line(env=e)}", "facts": [{"type": "ENVIRONMENT", **_public_env(e)}]}
        return out(res)
    if act == "derive":
        d = derive(g, pid, scope_id)
        if not a.dry:
            with s.mutate("environment") as st2:
                g2 = s.game(st2)
                e = store(g2, d["primary"], d["secondary"], source="derived", note=d["evidence"])
                s.log("FACT", data={"type": "ENVIRONMENT", "primary": e["primary"], "secondary": e["secondary"], "source": "derived"})
        res = {"ok": True, "summary": f"environment {'would be' if a.dry else 'derived and stored'}: {player_line(env=d)} ({d['evidence']})", "facts": [{"type": "ENVIRONMENT", **_public_env(d)}]}
        if ctx.args.dm:
            res["evidence"] = d["evidence"]
        return out(res)
    # show
    band = a.band
    if band not in ("current", "stretch", "auto", None):
        try:
            band = int(band)
        except ValueError:
            return out({"ok": False, "summary": "--band current|stretch|auto|<level>", "facts": []})
    env, pool = pool_for_game(g, n=a.n, band=band, scope_id=scope_id, pid=pid)
    weather = ((g.get("weather") or {}).get("today") or {}).get("state")
    try:
        import clock
        when = clock.date_of(g["t"])["label"]
    except Exception:
        when = None
    lvl, lname = level_of("current" if band in (None, "auto") and not isinstance(g.get("party_level"), int) else (g.get("party_level") if band == "auto" else band), pid)
    facts = [{"type": "ENVIRONMENT", **_public_env(env), "weather": weather, "when": when}]
    res = {"ok": True, "summary": f"{player_line(env=env)}; {when or '?'}; weather {weather or '?'}", "facts": facts, "tracked": is_tracked(g)}
    if ctx.args.dm:
        res["dm"] = {"world_profile": pid, "source": env.get("source"), "evidence": env.get("evidence"), "level_band": f"{lname} (L{lvl})", "pool_size": len(pool),
                     "pool": [{k: v for k, v in r.items() if k not in ("dm_only", "tier_world")} for r in pool]}
        facts.append({"type": "ENCOUNTER_POOL", "dm_only": True, "world_profile": pid, "level_band": res["dm"]["level_band"], "environment_source": env.get("source"), "evidence": env.get("evidence"),
                      "pool_size": len(pool), "pool": res["dm"]["pool"]})
    else:
        res["note"] = "the encounter pool is DM-only: add --dm to read it"
    return out(res)


def register(sp, add, helpers):
    s = add("environment", cmd_environment, help="FB-156: the party's ENVIRONMENT (primary place + secondary tags) and the tier-weighted encounter pool (DM-only) for it: show | set <place> [--secondary p] | derive | places")
    s.add_argument("action", choices=["show", "set", "derive", "places"], nargs="?", default="show")
    s.add_argument("place", nargs="?")
    s.add_argument("--secondary", action="append")
    s.add_argument("--world")
    s.add_argument("--band", default=None)
    s.add_argument("--n", type=int, default=12)
    s.add_argument("--note")
    s.add_argument("--dry", action="store_true")


if __name__ == "__main__":
    sys.exit("use: python3.11 cli.py environment show|set|derive|places")
