#!/usr/bin/env python3.11
"""placewords.py (FB-30): `place-by-words`. A player says WHERE ("behind the pillar next to the hearth", "by the chandelier", "at the doorway",
"on the stairs, as close to the priest as possible"); this resolves the phrase against the map's named areas/features and the visible creatures,
returns candidate cells with a short explanation (cover, distance, opportunity attacks, line of sight, move cost), picks one by fixed rules and lists the alternatives.

IT NEVER MOVES ANYONE. The result carries the engine command STRING (`move <id> <cell> [--dash]`, or `place <id> <cell>` when no fight is running)
for the narrator to run. Pure read: no dice, no state writes, deterministic (same phrase + same state = same answer).

Rules (in order): relation must hold (behind / beside / at ...) -> reachable this move before dash before out of reach -> "as close to X" (or "away from X")
-> cover rank when the phrase wants cover (behind/cover/hide) -> fewer opportunity attacks -> cheaper path -> column then row.
CLI: python3.11 placewords.py "behind the pillar next to the hearth" --actor sample_a [--map ID] [--dm]
"""
import argparse, json, re, sys

import grid
import mapingest as MI

STOP = {"the", "a", "an", "of", "to", "my", "i", "me", "please", "want", "go", "stand", "move", "put", "get", "and", "side", "next", "as", "possible", "is", "at"}
SYN = {"doorway": {"door", "doorway", "entrance", "gate", "gateway", "exit", "opening", "passage"}, "stairs": {"stairs", "stair", "steps", "staircase", "stairway"},
       "hearth": {"hearth", "fireplace", "fire", "firepit", "pit"}, "chandelier": {"chandelier", "lamp", "light"}, "pillar": {"pillar", "column", "post"},
       "cart": {"cart", "wagon"}, "tree": {"tree", "trees"}, "tent": {"tent"}, "bridge": {"bridge"}, "cask": {"cask", "barrel", "keg", "casks", "barrels"}}
REL = [("in front of", "front"), ("next to", "beside"), ("adjacent to", "beside"), ("close to", "beside"), ("beside", "beside"), ("behind", "behind"), ("near", "near"),
       ("by", "beside"), ("against", "beside"), ("inside", "at"), ("atop", "at"), ("under", "at"), ("on", "at"), ("at", "at"), ("in", "at")]
REL_RE = re.compile(r"\b(in front of|next to|adjacent to|close to|beside|behind|near|by|against|inside|atop|under|on|at|in)\b")
CONDS_OUT = {"incapacitated", "paralyzed", "stunned", "unconscious", "petrified"}


def _stem(w):
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def _tokens(text):
    out = set()
    for w in re.findall(r"[a-z0-9']+", str(text).lower()):
        if w in STOP:
            continue
        w = _stem(w)
        out.add(w)
        for k, v in SYN.items():
            if w in v:
                out |= {k} | {_stem(x) for x in v}
    return out


def _cheb(a, b):
    (c1, r1), (c2, r2) = grid.parse(a), grid.parse(b)
    return max(abs(c1 - c2), abs(r1 - r2))


def _foot(c, enc):
    n = grid.SIZE_N.get(c.get("size", "Medium"), 1) if enc.get("footprints") else 1
    try:
        return grid.footprint(c["pos"], n) if n > 1 else [c["pos"]]
    except ValueError:
        return [c["pos"]]


def landmarks(model, enc, actor_id, fog=None, include_dm=False, visible=None):
    """-> list of {kind: feature|area|creature, id, label, tokens, cells}. Players may name only what they can see (fog + reveals)."""
    fog = fog or {"revealed_areas": [], "revealed_creatures": [], "explored": []}
    ex = set(fog.get("explored") or [])
    out = []
    for f in model.features:
        if f["visibility"] == "dm" and not include_dm and f["id"] not in fog["revealed_areas"]:
            continue
        if not include_dm and ex and not (set(f["cell_list"]) & ex):
            continue
        out.append({"kind": "feature", "id": f["id"], "label": f["label"], "cells": f["cell_list"], "tokens": _tokens(" ".join([f["label"], f.get("kind", ""), f["id"]] + list(f.get("aliases") or []))), "ref": f})
    for aid, a in model.areas.items():
        if a["visibility"] == "dm" and not include_dm and aid not in fog["revealed_areas"]:
            continue
        out.append({"kind": "area", "id": aid, "label": a["label"], "cells": a["cell_list"], "tokens": _tokens(" ".join([a["label"], aid] + list(a.get("aliases") or []))), "ref": a})
    try:
        import boardrender as BR
    except Exception:
        BR = None
    for cid, c in enc.get("combatants", {}).items():
        if cid == actor_id or not c.get("pos") or c.get("dead") or c.get("fled"):
            continue
        if not include_dm and BR is not None and c.get("side") != "party" and (BR.is_concealed(c, fog) or (visible is not None and not (set(_foot(c, enc)) & visible) and cid not in fog.get("revealed_creatures", []))):
            continue
        out.append({"kind": "creature", "id": cid, "label": c["name"], "cells": _foot(c, enc), "tokens": _tokens(" ".join(str(x) for x in (c["name"], c.get("role"), c.get("class"), c.get("monster"), cid) if x)), "ref": c})
    return out


def _match(text, lms):
    toks = _tokens(text)
    if not toks:
        return []
    scored = [(len(toks & lm["tokens"]) / max(1, len(toks)), lm) for lm in lms if toks & lm["tokens"]]
    if not scored:
        return []
    best = max(s for s, _ in scored)
    top = [lm for s, lm in scored if s == best]
    # a feature/creature beats an area of the same score ("by the hearth" is the hearth, not the hearth room)
    pref = {"creature": 0, "feature": 1, "area": 2}
    m = min(pref[l["kind"]] for l in top)
    return [l for l in top if pref[l["kind"]] == m]


def parse(phrase):
    """-> dict(rel, text, qual_rel, qual_text, close, away, wants_cover). Pure string work."""
    p = re.sub(r"[.,;!?]", " ", phrase.lower())
    p = re.sub(r"\s+", " ", p).strip()
    close = away = None
    m = re.search(r"\bas close (?:to|as) (.+?) as (?:possible|i can|you can)\b", p) or re.search(r"\bas close to (.+)$", p)
    if m:
        close = m.group(1).strip()
        p = (p[:m.start()] + p[m.end():]).strip()
    m = re.search(r"\b(?:away from|as far (?:from|away from)) (.+?)(?: as (?:possible|i can))?$", p)
    if m:
        away = m.group(1).strip()
        p = p[:m.start()].strip()
    hits = list(REL_RE.finditer(p))
    if not hits:
        return {"rel": None, "text": p, "qual_rel": None, "qual_text": None, "close": close, "away": away, "wants_cover": bool(re.search(r"cover|hide|shelter", p))}
    rel_of = dict(REL)
    first = hits[0]
    rel = rel_of[first.group(1)]
    end1 = hits[1].start() if len(hits) > 1 and rel_of[hits[1].group(1)] in ("beside", "near") else len(p)
    text = p[first.end():end1].strip()
    qr = qt = None
    if end1 < len(p):
        h2 = hits[1]
        qr, qt = rel_of[h2.group(1)], p[h2.end():].strip()
    return {"rel": rel, "text": text, "qual_rel": qr, "qual_text": qt, "close": close, "away": away, "wants_cover": rel == "behind" or bool(re.search(r"cover|hide|shelter", p))}


def _passable_terrain(model, enc):
    t = model.engine_terrain(include_dm=True)
    return t


def resolve(phrase, actor_id, enc, model, fog=None, include_dm=False, visible=None):
    """-> dict. ok False + reason when nothing matches. Never mutates anything."""
    c = enc["combatants"].get(actor_id)
    if not c or not c.get("pos"):
        return {"ok": False, "reason": f"unknown or unplaced actor {actor_id!r}"}
    pr = parse(phrase)
    lms = landmarks(model, enc, actor_id, fog, include_dm, visible)
    names = sorted({l["label"] for l in lms})
    if not pr["text"]:
        return {"ok": False, "reason": "no place named in that phrase", "known_names": names}
    anchors = _match(pr["text"], lms)
    notes = []
    if not anchors:
        return {"ok": False, "reason": f"nothing on the map matches {pr['text']!r}", "known_names": names}
    if pr["qual_text"]:
        qs = _match(pr["qual_text"], lms)
        if qs:
            qc = [x for q in qs for x in q["cells"]]
            near = [a for a in anchors if any(_cheb(x, y) <= 3 for x in a["cells"] for y in qc)]
            if near:
                anchors = near
            else:
                notes.append(f"no {pr['text']} within 3 squares of {pr['qual_text']}; used all matches")
        else:
            notes.append(f"could not find {pr['qual_text']!r} on the map; ignored that part")
    anchor_cells = sorted({x for a in anchors for x in a["cells"]}, key=lambda x: (grid.parse(x)[0], grid.parse(x)[1]))
    if len(anchors) > 1:
        notes.append(f"{len(anchors)} matches ({', '.join(a['label'] for a in anchors[:5])}): nearest to the actor wins ties")
    foes = [x for x in enc["combatants"].values() if x.get("side") != c.get("side") and x.get("pos") and not x.get("dead") and not x.get("fled")
            and (include_dm or not (fog and __import__("boardrender").is_concealed(x, fog)))]
    others = {cell for oid, o in enc["combatants"].items() if oid != actor_id and o.get("pos") and not o.get("dead") for cell in _foot(o, enc)}
    foe_cells = {cell for o in foes for cell in _foot(o, enc)}
    terrain = model.engine_terrain(include_dm=True)
    blocked_model = {x for x in model.cells() if model.blocked(x)}
    # reference point for "behind": the named threat, else the foe nearest the anchor
    ref = None
    if pr["rel"] in ("behind", "front"):
        if pr["close"]:
            cm = _match(pr["close"], lms)
            ref = cm[0]["cells"][0] if cm else None
        if ref is None and foes:
            ref = min((f["pos"] for f in foes), key=lambda p: (min(_cheb(p, a) for a in anchor_cells), p))
        if ref is None:
            notes.append("no hostile to hide from: 'behind' falls back to any side")
    # candidates by relation
    cand, fallback = set(), set()
    allc = set(model.cells())
    area_anchor = all(a["kind"] == "area" for a in anchors)
    rel = pr["rel"] or "at"
    for a in anchors:
        for ac in a["cells"]:
            col, row = grid.parse(ac)
            if rel == "at":
                cand.add(ac)
                if a["kind"] != "area":
                    fallback.update(grid.label(nc, nr) for nc, nr in grid.neighbors(col, row))
            else:
                rng = 2 if rel in ("near", "behind", "front") else 1
                for dc in range(-rng, rng + 1):
                    for dr in range(-rng, rng + 1):
                        nc, nr = col + dc, row + dr
                        if (dc or dr) and grid.in_bounds(nc, nr):
                            cand.add(grid.label(nc, nr))
    acs = set(anchor_cells)
    if rel in ("behind", "front") and ref:
        keep = set()
        for p in cand:
            if p in acs:
                continue
            ln = grid.line(ref, p)
            through = any(x in acs for x in ln)
            if rel == "behind" and through and any(_cheb(p, a) <= 1 for a in acs):
                keep.add(p)
            if rel == "front" and not through and _cheb(p, ref) < min(_cheb(a, ref) for a in acs) and any(_cheb(p, a) <= 1 for a in acs):
                keep.add(p)
        cand = keep
    elif rel in ("beside", "behind", "front"):
        cand = {p for p in cand if p not in acs}
    if rel in ("near",):
        cand = {p for p in cand if p not in acs}
    def _free(cs):
        return {p for p in cs if p in allc and p not in blocked_model and p not in others and p != c["pos"] and p in reach0}
    reach0 = grid.dijkstra(c["pos"], 600, terrain, foe_cells | blocked_model, mode=enc.get("diagonal", "simple"))
    cand = _free(cand) or (_free(fallback - acs) if rel == "at" else set())
    if area_anchor:
        cand = {p for p in cand if p in acs}
    if not cand:
        return {"ok": False, "reason": "no free, walkable square matches that description", "anchors": [a["id"] for a in anchors], "notes": notes, "known_names": names}
    speed = c.get("speed", {}).get("walk", 30) - (c.get("moved_ft") or 0)
    full = c.get("speed", {}).get("walk", 30)
    reach = reach0
    close_t = None
    if pr["close"]:
        cm = _match(pr["close"], lms)
        close_t = [x for z in cm for x in z["cells"]] if cm else None
        if not close_t:
            notes.append(f"could not find {pr['close']!r} for the 'as close as possible' part")
    away_t = None
    if pr["away"]:
        am = _match(pr["away"], lms)
        away_t = [x for z in am for x in z["cells"]] if am else None
    rank = {None: 0, "half": 1, "three_quarters": 2, "total": 3}
    nearest_foe = None
    rows = []
    for p in cand:
        if p not in reach:
            continue
        cost, path = reach[p]
        foe = min(foes, key=lambda f: (_cheb(f["pos"], p), f["id"])) if foes else None
        cov = None
        los = None
        if foe:
            occ = {x for oid, o in enc["combatants"].items() if oid not in (actor_id, foe["id"]) and o.get("pos") and not o.get("dead") for x in _foot(o, enc)}
            cov = grid.cover_between(foe["pos"], p, terrain, occ)
            los = not any(model.sight_blocked(x) for x in grid.line(foe["pos"], p))
        oas = []
        prev = c["pos"]
        for step in path:
            for f in foes:
                if f["id"] in oas or f.get("conditions") and CONDS_OUT & {str(k).lower() for k in f["conditions"]}:
                    continue
                if _cheb(prev, f["pos"]) <= 1 and _cheb(step, f["pos"]) > 1:
                    oas.append(f["id"])
            prev = step
        tier = 0 if cost <= speed else 1 if cost <= full * 2 else 2
        ck = min((_cheb(p, x), (grid.parse(p)[0] - grid.parse(x)[0]) ** 2 + (grid.parse(p)[1] - grid.parse(x)[1]) ** 2) for x in close_t) if close_t else (0, 0)
        ak = -min(_cheb(p, x) for x in away_t) if away_t else 0
        ak2 = min(_cheb(p, a) for a in acs)
        rows.append({"cell": p, "cost_ft": cost, "tier": tier, "cover": cov, "los": los, "oa": oas, "foe": foe["name"] if foe else None,
                     "foe_ft": 5 * _cheb(foe["pos"], p) if foe else None, "ck": ck, "ak": ak, "ak2": ak2, "path": path})
    if not rows:
        return {"ok": False, "reason": "every matching square is walled off or unreachable from here", "anchors": [a["id"] for a in anchors], "notes": notes}

    def key(r):
        return (r["tier"], r["ck"], r["ak"], -rank[r["cover"]] if pr["wants_cover"] else 0, len(r["oa"]), r["ak2"] if rel in ("near",) else 0, r["cost_ft"],
                grid.parse(r["cell"])[0], grid.parse(r["cell"])[1])
    rows.sort(key=key)
    in_combat = bool(enc.get("active"))

    def present(r):
        bits = []
        if r["cover"]:
            bits.append(f"{r['cover'].replace('_', ' ')} cover vs {r['foe']}")
        elif r["foe"]:
            bits.append(f"no cover vs {r['foe']}")
        if r["foe_ft"] is not None:
            bits.append(f"{r['foe_ft']} ft from {r['foe']}")
        bits.append(f"{r['cost_ft']} ft of movement" + ("" if r["tier"] == 0 else " (needs Dash)" if r["tier"] == 1 else " (too far even with Dash: two turns)"))
        if r["los"] is not None:
            bits.append("clear line of sight" if r["los"] else "line of sight blocked")
        bits.append(("opportunity attack from " + ", ".join(r["oa"]) + " (Disengage avoids it)") if r["oa"] else "no opportunity attack")
        flags = ("--dash " if r["tier"] == 1 else "")
        cmd = (f"move {actor_id} {r['cell']} {flags}".strip()) if in_combat else f"place {actor_id} {r['cell']}"
        return {"cell": r["cell"], "explain": "; ".join(bits), "cover": r["cover"], "cost_ft": r["cost_ft"], "opportunity_attacks": r["oa"], "line_of_sight": r["los"], "command": cmd,
                "command_if_disengaging": (cmd + " --disengage") if r["oa"] and in_combat else None}
    chosen = present(rows[0])
    return {"ok": True, "phrase": phrase, "relation": rel, "anchors": [a["id"] for a in anchors], "chosen": chosen, "command": chosen["command"],
            "alternatives": [present(r) for r in rows[1:5]], "candidates": len(rows), "notes": notes,
            "warning": "NOT EXECUTED: run the command (engine `move`/`place`) to actually move the character"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="resolve a spoken position to cells (read only; prints the engine command, never runs it)")
    ap.add_argument("phrase"); ap.add_argument("--actor", required=True); ap.add_argument("--map"); ap.add_argument("--dm", action="store_true")
    a = ap.parse_args(argv)
    import boardrender as BR
    st, sess = BR.read_state()
    model = BR.load_model(BR.resolve_map(a.map, st))
    enc = st.get("encounter") or {"combatants": {}}
    fog = BR.load_fog(sess, model.id)
    vis = BR.visible_cells(model, enc, fog)
    print(json.dumps(resolve(a.phrase, a.actor, enc, model, fog, a.dm, vis), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
