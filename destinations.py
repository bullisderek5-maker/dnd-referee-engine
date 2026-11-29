#!/usr/bin/env python3.11
"""destinations.py (B9, FB-140 + FB-141; GENERAL): PLAYER-KNOWN DESTINATIONS REGISTRY with provenance, a narrator guard, a settable route and quest-node binding.

Why (FB-140): a destination the narrator names must be an ESTABLISHED RECORD POINT (said or decided in play, in PLAYER_CANON, or authored and introduced on purpose).
The sea audit found Wreckers' Shoal read aloud from DM-only `route` output, "the next port call" never bound to a place, and `route` out of sync with the story.

OPT-IN per campaign: campaign_cfg `destinations: {"enabled": true, "enforce": false}`.  State lives in `<scope>/destinations.json` (runtime, DM-only file); a pack may ship
`packs/<pack>/_dm_only/destinations_seed.json` (seed = places with their honest status; merged in once, never overwriting what play decided).

Model
  places   {id: {name, aliases, player_known, status, set_by, set_at: {t, label}, source, note, hook?}}
  route    {heading: place_id|None, next: place_id|None, set_by, set_at, history: [...]}   (player-safe view shows only player_known places)
  bindings {quest_node_id: {place: id|None, allow: [ids], note}}   a node bound to None says "destination not yet decided" (the narrator must ask, never invent)
Guard: `guard(d, text, extra_secret_names)` returns the DM-only place names (registry places that are not player_known, plus the names passed in, e.g. pack route legs)
that appear in `text`.  Nothing else can be detected without a name list, so the lint `route_lint` compares the pack's route names to PLAYER_CANON and the registry.
Nothing here rolls dice; nothing here is shown to a player except `route_view(player=True)` and the guard verdict."""
import json, os, re

FILE = "destinations.json"
SEED_NAME = "destinations_seed.json"


class DestError(Exception):
    pass


def enabled(cfg=None):
    try:
        if cfg is None:
            import scope
            cfg = scope.campaign_cfg()
        v = cfg.get("destinations")
        return bool(isinstance(v, dict) and v.get("enabled"))
    except Exception:
        return False


def enforcing(cfg=None):
    try:
        if cfg is None:
            import scope
            cfg = scope.campaign_cfg()
        v = cfg.get("destinations")
        return bool(isinstance(v, dict) and v.get("enabled") and v.get("enforce"))
    except Exception:
        return False


def slug(name):
    return re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")


def new():
    return {"schema": "dnd-destinations/1", "dm_only": True, "places": {}, "route": {"heading": None, "next": None, "set_by": None, "set_at": None, "history": []}, "bindings": {}, "log": []}


def path(sid=None):
    import scope
    return os.path.join(scope.scope_dir(sid or scope.active()), FILE)


def load(sid=None, pack=None):
    p = path(sid)
    try:
        with open(p, encoding="utf8") as fh:
            d = json.load(fh)
    except FileNotFoundError:
        d = new()
        s = seed_path(sid, pack)
        if s and os.path.exists(s):
            apply_seed(d, json.load(open(s, encoding="utf8")))
    for k, v in new().items():
        d.setdefault(k, v)
    return d


def save(d, sid=None):
    p = path(sid)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(d, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def seed_path(sid=None, pack=None):
    try:
        import scope, common
        sid = sid or scope.active()
        pack = pack or (scope.registry().get(sid) or {}).get("pack") or sid
        return os.path.join(common.ENGINE_DIR, "packs", pack, "_dm_only", SEED_NAME)
    except Exception:
        return None


def _stamp(t=None):
    if t is None:
        return None
    try:
        import clock
        return {"t": int(t), "label": clock.date_of(int(t))["label"]}
    except Exception:
        return {"t": int(t), "label": None}


def _log(d, text, t=None):
    d["log"].append({"t": t, "text": text}); del d["log"][:-200]


def apply_seed(d, seed):
    """Merge the pack seed: only places and bindings that are missing (play's decisions are never overwritten)."""
    for p in seed.get("places", []):
        pid = p.get("id") or slug(p["name"])
        if pid not in d["places"]:
            d["places"][pid] = {"name": p["name"], "aliases": list(p.get("aliases") or []), "player_known": bool(p.get("player_known")), "status": p.get("status", "seed"),
                                "set_by": p.get("set_by", "pack seed"), "set_at": p.get("set_at"), "source": p.get("source", "pack seed"), "note": p.get("note", ""),
                                **({"hook": p["hook"]} if p.get("hook") else {})}
    for node, b in (seed.get("bindings") or {}).items():
        d["bindings"].setdefault(node, dict(b))
    r = seed.get("route") or {}
    if r.get("heading") and not d["route"]["heading"]:
        d["route"].update({"heading": r["heading"], "set_by": r.get("set_by", "pack seed"), "set_at": r.get("set_at")})
    return d


def find(d, who):
    k = slug(who)
    if k in d["places"]:
        return k
    for pid, p in d["places"].items():
        if slug(p["name"]) == k or k in {slug(a) for a in p.get("aliases", [])}:
            return pid
    return None


def register(d, name, by, source, t=None, player_known=True, aliases=(), note="", status=None):
    """Record a destination (or promote a known DM-only one to player_known).  `by` and `source` are mandatory provenance."""
    if not by or not source:
        raise DestError("a destination needs provenance: who set it (--by) and where it was established (--source)")
    pid = find(d, name) or slug(name)
    cur = d["places"].get(pid)
    if cur:
        if player_known and not cur["player_known"]:
            cur.update(player_known=True, set_by=by, set_at=_stamp(t), source=source, status=status or "established")
            _log(d, f"{cur['name']} promoted to player-known by {by} ({source})", t)
        for a in aliases:
            if a not in cur["aliases"]:
                cur["aliases"].append(a)
        return pid
    d["places"][pid] = {"name": name, "aliases": list(aliases), "player_known": bool(player_known), "status": status or ("established" if player_known else "dm_only"),
                        "set_by": by, "set_at": _stamp(t), "source": source, "note": note}
    _log(d, f"{name} registered by {by} ({source}); player_known={player_known}", t)
    return pid


def set_route(d, place, by, t=None, next_place=None, force=False):
    """Make `place` the heading.  Refuses a place the player has not been told about (unless force); the route is what the narrator may state aloud."""
    pid = find(d, place)
    if not pid:
        raise DestError(f"{place!r} is not in the destinations registry; register it first (with provenance) once it is established in play")
    if not d["places"][pid]["player_known"] and not force:
        raise DestError(f"{d['places'][pid]['name']} is not player-known yet: tell the player first (`destination add ... --known`) or use --force and say why")
    nx = None
    if next_place:
        nx = find(d, next_place)
        if not nx:
            raise DestError(f"{next_place!r} is not in the registry")
    r = d["route"]
    r["history"].append({"heading": r["heading"], "next": r["next"], "set_by": r["set_by"], "set_at": r["set_at"]})
    del r["history"][:-40]
    r.update(heading=pid, next=nx, set_by=by, set_at=_stamp(t))
    _log(d, f"route heading set to {d['places'][pid]['name']} by {by}" + (" (FORCED, place not player-known)" if force and not d["places"][pid]["player_known"] else ""), t)
    return r


def route_view(d, player=True):
    r, P = d["route"], d["places"]

    def nm(pid, hide=True):
        if not pid or pid not in P:
            return None
        return P[pid]["name"] if (P[pid]["player_known"] or not hide) else None
    v = {"heading": nm(r["heading"], player), "next": nm(r["next"], player), "set_by": r["set_by"], "set_at": (r["set_at"] or {}).get("label")}
    if not player:
        v["dm_only"] = True
        v["places"] = {pid: {"name": p["name"], "player_known": p["player_known"], "status": p["status"]} for pid, p in P.items()}
    if not v["heading"]:
        v["note"] = "no heading is established with the player: ask where they mean to go; never name a place that is not registered as player-known"
    return v


def bind(d, node, place=None, allow=(), note="", by="dm", t=None):
    """Bind a quest node to a destination.  place=None means 'to be decided by the player' (the narrator must ask, never invent)."""
    pid = None
    if place:
        pid = find(d, place)
        if not pid:
            raise DestError(f"{place!r} is not in the registry")
    al = []
    for a in allow:
        x = find(d, a)
        if not x:
            raise DestError(f"{a!r} is not in the registry")
        al.append(x)
    d["bindings"][node] = {"place": pid, "allow": al, "note": note, "set_by": by, "set_at": _stamp(t)}
    _log(d, f"quest node {node} bound to {pid or 'TBD (player decides)'}", t)
    return d["bindings"][node]


def binding_view(d, node, player=True):
    b = d["bindings"].get(node)
    if not b:
        return None
    P = d["places"]
    names = lambda ids: [P[i]["name"] for i in ids if i in P and (P[i]["player_known"] or not player)]
    return {"node": node, "place": (names([b["place"]]) or [None])[0] if b.get("place") else None, "allow": names(b.get("allow") or []), "decided": bool(b.get("place")),
            "note": None if player else b.get("note")}


# ---------------------------------------------------------------- the narrator guard
def secret_names(d, extra=()):
    out = {}
    for pid, p in d["places"].items():
        if not p["player_known"]:
            for n in [p["name"]] + list(p.get("aliases") or []):
                out[n] = pid
    for n in extra:
        k = find(d, n)
        if not k or not d["places"][k]["player_known"]:
            out.setdefault(n, k)
    return out


def guard(d, text, extra=()):
    """-> {ok, violations: [names]}.  A name is a violation when it is a DM-only place (or a route name not registered as player-known) and appears in `text`."""
    hits = []
    for n in secret_names(d, extra):
        if len(n) >= 4 and re.search(rf"(?<![A-Za-z]){re.escape(n)}(?![A-Za-z])", text or "", re.I):
            hits.append(n)
    return {"ok": not hits, "violations": sorted(set(hits)), "rule": "FB-140: name only places registered as player-known; ask the player or register the place first" if hits else None}


def pack_route_names(pack_json):
    names = []
    for lg in ((pack_json or {}).get("sailing") or {}).get("legs") or []:
        for k in ("from", "to"):
            n = re.sub(r"\s*\(.*?\)", "", str(lg.get(k, ""))).strip()
            n = re.sub(r"^the\s+", "", n, flags=re.I)
            if n and n not in names:
                names.append(n)
    return names


def route_lint(d, route_names, player_canon_text=""):
    """canon-check lint: route names that are neither player-known in the registry nor present in PLAYER_CANON.  -> list of finding dicts."""
    out = []
    low = (player_canon_text or "").lower()
    for n in route_names:
        pid = find(d, n)
        known = bool(pid and d["places"][pid]["player_known"]) or (n.lower() in low)
        if not known:
            out.append({"sev": "info", "file": "route", "id": n, "field": "destination", "registry": None, "found": n,
                        "msg": f"route name '{n}' is not player-known (not in PLAYER_CANON, not a player-known destination): the narrator must not name it"})
    return out
