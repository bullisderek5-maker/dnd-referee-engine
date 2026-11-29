#!/usr/bin/env python3.11
"""moves.py: loader/query layer for the MOVE DATABASE (data/moves.json, built by build_moves.py) and weapons (data/weapons.json)."""
import json, os, re
import common

_C = {"mt": None, "moves": None, "weapons": None}


def _load():
    p = common.static_path("moves.json")
    mt = os.path.getmtime(p)
    if _C["mt"] != mt:
        _C["moves"] = json.load(open(p, encoding="utf8"))["moves"]
        _C["weapons"] = json.load(open(common.static_path("weapons.json"), encoding="utf8"))
        _C["mt"] = mt
    return _C["moves"]


class MoveError(KeyError):
    pass


def all_moves():
    return _load()


def get(ref):
    mv = _load()
    if ref in mv:
        return mv[ref]
    low = re.sub(r"[^a-z0-9]+", "_", ref.lower()).strip("_")
    if low in mv:
        return mv[low]
    for m in mv.values():
        if m["name"].lower() == ref.lower():
            return m
    raise MoveError(f"unknown move {ref!r}")


def exists(ref):
    try:
        get(ref); return True
    except MoveError:
        return False


def weapon(ref):
    _load()
    w = _C["weapons"]
    k = re.sub(r"[^a-z0-9]+", "_", ref.lower()).strip("_")
    if k in w:
        return w[k]
    raise MoveError(f"unknown weapon {ref!r}")


def weapons():
    _load()
    return _C["weapons"]


def search(text, kinds=None):
    t = text.lower()
    out = []
    for m in _load().values():
        if kinds and m["kind"] not in kinds:
            continue
        if t in m["name"].lower() or t in m["id"] or any(t == k or t in k for k in m.get("keywords", [])):
            out.append(m)
    return out


def by_engine(key):
    return [m for m in _load().values() if m.get("engine") == key]


def unverified():
    return [m for m in _load().values() if not m.get("verified")]


def validate():
    probs = []
    for k, m in _load().items():
        for f in ("id", "name", "kind", "action_type", "source", "source_tier", "verify"):
            if f not in m:
                probs.append(f"{k}: missing {f}")
        if m["source_tier"] == "secondary" and m.get("verified"):
            probs.append(f"{k}: secondary source marked verified")
    return probs
