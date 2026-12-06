#!/usr/bin/env python3.11
"""phase3profile.py (Phase 3 build, 2026-12-05, GENERAL, every campaign): the shared base of the nine PHASE 3 systems.

ONE SYSTEM, UNIQUE PREMISES.  Each Phase 3 system (envelopes, fortune, contracts, rumors, planar, adapt, provenance, offscreen_table, foodweb)
is a general module.  What differs per campaign is DATA:

  data/tables/phase3/profile_defaults.json              the base profile every campaign inherits (switches + neutral defaults)
  data/world/campaigns/<scope>/phase3_profile.json      that campaign's own set points and flavor (e.g. a city campaign: an infernal plane, the city watch, the streets;
                                                         a sea campaign: the Plane of Water, ports, sea lanes, crews)
  data/tables/<system tables>.json                      the general tables (consequence_tables, fortune_boons, contract_clauses, ...)

PROFILE = authored, read-only data (read from the static engine tree, so tests read the real campaign data and never write it).
STATE   = the save: game['phase3'][<system>] (additive, defaulted; absent = nothing happened yet).  Sealed parts of a state record live under a
          `sealed` key that every player-safe view strips.
SWITCH  = profile['switches'][<system>] in on | light | off.  A table setting `p3_<system>` (on/light/off) beats the profile.

THE BUS (the plan's event-log spine).  publish(g, kind, data) appends a compact record to game['phase3']['bus'] (capped), hands it to every Phase 3
subscriber (a module's SUBSCRIBES = {kind: fn(g, ev, ctx) -> [facts]}) and mirrors it into the running event log (eventlog FACT, DM-only) when one is
attached.  That is how the systems talk without being tangled: an envelope opening can wake a rumor; a sold item can wake a claimant.

Randomness: every draw goes through the dice Roller (chance / pick below are logged draws).  Nothing here fudges."""
import copy, hashlib, json, os

import common

DEFAULTS = os.path.join("tables", "phase3", "profile_defaults.json")
SYSTEMS = ("envelopes", "fortune", "contracts", "rumors", "planar", "adapt", "provenance", "offscreen_table", "foodweb")
MODULES = {"envelopes": "envelopes", "fortune": "fortune", "contracts": "contracts", "rumors": "rumors", "planar": "planar", "adapt": "adapt",
           "provenance": "provenance", "offscreen_table": "offscreen_table", "foodweb": "foodweb"}
MODES = ("on", "light", "off")
BUS_CAP = 400


def _read(path):
    try:
        with open(path, encoding="utf8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def merge(base, over):
    """Deep merge: dicts merge key by key; lists and scalars are replaced by the campaign's value."""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def active_scope():
    try:
        import scope
        return scope.active()
    except Exception:
        return None


def registry():
    try:
        import scope
        return list(scope.registry())
    except Exception:
        return []


def profile_path(sid):
    return common.static_path("world", "campaigns", sid, "phase3_profile.json")


def defaults():
    return _read(common.static_path(DEFAULTS)) or {}


_ALIAS_CACHE = {}


def _alias_of(sid):
    """A registered scope with no profile of its own may name another scope's profile (`alias_of` in data/tables/phase3/profile_aliases)."""
    al = (defaults().get("aliases") or {})
    return al.get(sid)


def load(sid=None):
    """-> the merged profile for campaign `sid` (default: the active scope).  No own file -> an alias's file, else the defaults."""
    sid = sid or active_scope()
    base = defaults()
    own = _read(profile_path(sid)) if sid else None
    src = "own" if own is not None else None
    if own is None and sid and _alias_of(sid):
        own = _read(profile_path(_alias_of(sid)))
        src = "alias:" + _alias_of(sid) if own is not None else None
    prof = merge(base, own or {})
    prof.pop("aliases", None)
    prof["scope"] = sid
    prof["has_own_profile"] = src == "own"
    prof["profile_source"] = src or "defaults"
    return prof


def section(name, sid=None, prof=None):
    return (prof or load(sid)).get(name) or {}


def mode(system, sid=None, prof=None):
    """on | light | off.  Table setting p3_<system> beats the campaign profile, which beats the defaults."""
    try:
        import settings
        v = settings.load().get(f"p3_{system}")
        if v is True:
            return "on"
        if v is False:
            return "off"
        if isinstance(v, str) and v.lower() in MODES:
            return v.lower()
    except Exception:
        pass
    v = ((prof or load(sid)).get("switches") or {}).get(system, "off")
    if v is True:
        return "on"
    if v is False or v not in MODES:
        return "off"
    return v


def enabled(system, sid=None, prof=None):
    return mode(system, sid, prof) != "off"


def state(g, system):
    """The additive save slot game['phase3'][system] (created on first write only)."""
    return g.setdefault("phase3", {}).setdefault(system, {})


def peek_state(g, system):
    return ((g or {}).get("phase3") or {}).get(system) or {}


_TABLES = {}


def table(name):
    """A general table from data/tables/<name>.json (authored, read-only; cached per process by file mtime).  Callers never mutate it."""
    p = common.static_path("tables", name if name.endswith(".json") else name + ".json")
    mt = os.path.getmtime(p)
    hit = _TABLES.get(p)
    if hit and hit[0] == mt:
        return hit[1]
    with open(p, encoding="utf8") as fh:
        obj = json.load(fh)
    _TABLES[p] = (mt, obj)
    return obj


def _table_uncached(name):
    with open(common.static_path("tables", name if name.endswith(".json") else name + ".json"), encoding="utf8") as fh:
        return json.load(fh)


def now(g):
    return int((g or {}).get("t") or 0)


DAY = 86400


# ------------------------------------------------------------------ dice helpers (always logged draws)
def chance(roller, p, context, who="phase3"):
    p = max(0.0, min(1.0, float(p)))
    if p <= 0:
        return False
    if p >= 1:
        return True
    pick_, _, _ = roller.draw({"yes": p, "no": 1 - p}, who=who, context=context)
    return pick_ == "yes"


def pick(roller, options, context, who="phase3"):
    w = options if isinstance(options, dict) else {str(x): 1 for x in options}
    k, _, _ = roller.draw(w, who=who, context=context)
    return k


def roll_total(roller, expr, context, who="phase3"):
    if isinstance(expr, (int, float)):
        return int(expr)
    return int(roller.roll(str(expr), who=who, context=context)["total"])


# ------------------------------------------------------------------ sealing (commit now, prove later)
def canon(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def seal_hash(payload):
    return hashlib.sha256(canon(payload).encode("utf8")).hexdigest()


def new_salt():
    import secrets
    return secrets.token_hex(8)


def strip_sealed(obj):
    """A player-safe copy: every `sealed` key and every key starting with '_dm' is removed, recursively."""
    if isinstance(obj, dict):
        return {k: strip_sealed(v) for k, v in obj.items() if k != "sealed" and not str(k).startswith("_dm")}
    if isinstance(obj, list):
        return [strip_sealed(x) for x in obj]
    return obj


def next_id(st, prefix):
    st["seq"] = int(st.get("seq", 0)) + 1
    return f"{prefix}-{st['seq']:04d}"


# ------------------------------------------------------------------ the DM-only store (authored seeds; read-only)
def dm_seed_path(sid, name):
    """Authored DM-only seed data: data/world/campaigns/<sid>/_dm_only/phase3/<name>.  Read-only from the static tree."""
    return common.static_path("world", "campaigns", sid, "_dm_only", "phase3", name)


def dm_seed(sid, name):
    return _read(dm_seed_path(sid, name)) if sid else None


def party(prof):
    p = prof.get("party") or {}
    return list(p.get("pcs") or []), list(p.get("companions") or [])


# ------------------------------------------------------------------ the bus
def _subscribers():
    import importlib
    subs = {}
    for sysid, m in MODULES.items():
        try:
            mod = importlib.import_module(m)
        except Exception:
            continue
        for kind, fn in (getattr(mod, "SUBSCRIBES", None) or {}).items():
            subs.setdefault(kind, []).append((sysid, fn))
    return subs


def publish(g, kind, data=None, ctx=None, roller=None, prof=None, mirror=True):
    """Publish a Phase 3 event.  -> the facts the subscribers returned (DM-only unless a subscriber marks one player-safe)."""
    prof = prof or load()
    bus = g.setdefault("phase3", {}).setdefault("bus", [])
    ev = {"k": kind, "t": now(g), "d": dict(data or {})}
    bus.append(ev)
    if len(bus) > BUS_CAP:
        del bus[: len(bus) - BUS_CAP]
    if mirror:
        try:
            import eventlog
            el = eventlog.current()
            if el is not None:
                el.log("FACT", actor="phase3", data={"p3": kind, **{k: v for k, v in ev["d"].items() if isinstance(v, (str, int, float, bool))}}, dm=True)
        except Exception:
            pass
    facts = []
    c = dict(ctx or {})
    c.setdefault("prof", prof)
    if roller is not None:
        c.setdefault("roller", roller)
    for sysid, fn in _subscribers().get(kind, []) + _subscribers().get("*", []):
        if not enabled(sysid, prof=prof):
            continue
        try:
            facts += fn(g, ev, c) or []
        except Exception as e:
            facts.append({"type": "PHASE3_ERROR", "dm_only": True, "system": sysid, "event": kind, "error": repr(e)[:200]})
    return facts
