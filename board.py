#!/usr/bin/env python3.11
"""board.py (FB-22): chat battle board. DATA MODEL (snapshot/aoe/checks) is separate from the RENDERER (render_text) so a map renderer can replace it later.
Builds on grid.py (labels, distance, line, cover) and rules.py (footprints, threatened_by). Extras live in enc["board"] = {hazards:{cell:name}, obscured:[cells],
objects:{cell:{sym,name}}, chokepoints:[cells], boss:id}. Pure reads; never rolls dice."""
import math
import grid

SYM_TERRAIN = {"wall": "#", "difficult": "~", "cover_half": "h", "cover_three_quarters": "H"}


def extras(enc):
    return enc.setdefault("board", {}) if isinstance(enc, dict) else {}


def hp_band(c, dm=False):
    if c.get("dead"):
        return "dead"
    if c["hp"] <= 0:
        return "down"
    f = c["hp"] / max(1, c["max_hp"])
    return "unhurt" if f >= 1 else "hurt" if f > 0.5 else "bloodied" if f > 0.25 else "critical"


def _cells(rules, c):
    return rules.fp(c) if rules is not None else [c["pos"]]


def snapshot(enc, rules=None, dm=False):
    """-> model dict. Symbols: PCs by initial (G/A...), enemies by number 1..9 then a..z."""
    terrain = enc.get("terrain") or {}
    ex = enc.get("board") or {}
    ents, used, n = [], set(), 0
    order = enc.get("order") or []
    cur = None
    if order and enc.get("active"):
        cur = order[enc.get("turn_index", 0) % len(order)]
    for c in enc["combatants"].values():
        if not c.get("pos") or c.get("dead") or c.get("fled") or (c.get("hidden_form") and not dm):
            continue
        if c["side"] == "party":
            sym = next((ch for ch in c["name"].upper() if ch.isalpha() and ch not in used), "P")
        else:
            n += 1
            sym = str(n) if n < 10 else chr(ord("a") + n - 10)
        used.add(sym)
        ents.append({"id": c["id"], "name": c["name"], "side": c["side"], "sym": sym, "pos": c["pos"], "cells": _cells(rules, c), "hp": c["hp"], "max_hp": c["max_hp"],
                     "band": hp_band(c), "conditions": sorted(c.get("conditions") or []), "turn": c["id"] == cur, "boss": ex.get("boss") == c["id"] or bool(c.get("is_leader") and ex.get("boss") is None and False)})
    occ = {cell: e for e in ents for cell in e["cells"]}
    return {"terrain": terrain, "hazards": dict(ex.get("hazards") or {}), "obscured": list(ex.get("obscured") or []), "objects": dict(ex.get("objects") or {}),
            "chokepoints": sorted(set(ex.get("chokepoints") or []) | set(auto_chokepoints(terrain, occ))), "entities": ents, "occ": occ,
            "round": enc.get("round", 0), "turn": cur, "name": enc.get("name", ""), "mode": enc.get("diagonal", "simple")}


def auto_chokepoints(terrain, occ=None):
    """Open cells walled on both sides of one axis and open on the other (a 1-wide gap). Only checked near walls."""
    walls = {k for k, v in terrain.items() if v.get("type") == "wall"}
    out = []
    seen = set()
    for w in walls:
        c, r = grid.parse(w)
        for dc, dr in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nc, nr = c + dc, r + dr
            if not grid.in_bounds(nc, nr):
                continue
            lab = grid.label(nc, nr)
            if lab in walls or lab in seen:
                continue
            seen.add(lab)
            W = lambda a, b: (not grid.in_bounds(nc + a, nr + b)) or grid.label(nc + a, nr + b) in walls
            if (W(1, 0) and W(-1, 0) and not W(0, 1) and not W(0, -1)) or (W(0, 1) and W(0, -1) and not W(1, 0) and not W(-1, 0)):
                out.append(lab)
    return out


def _region(model):
    pts = [grid.parse(c) for e in model["entities"] for c in e["cells"]]
    pts += [grid.parse(c) for c in list(model["hazards"]) + list(model["objects"]) + list(model["obscured"])]
    if not pts:
        return (0, 0, grid.COLS - 1, grid.ROWS - 1)
    cs, rs = [p[0] for p in pts], [p[1] for p in pts]
    m = 2
    return (max(0, min(cs) - m), max(0, min(rs) - m), min(grid.COLS - 1, max(cs) + m), min(grid.ROWS - 1, max(rs) + m))


def render_text(model, level="lite", highlight=None, region=None):
    """Text grid for chat. level lite|full. highlight = {cell: char} overlay (AoE preview)."""
    c0, r0, c1, r1 = region or _region(model)
    hl = highlight or {}
    lines = ["     " + "".join(f"{grid.col_name(c):>3}" for c in range(c0, c1 + 1))]
    for r in range(r0, r1 + 1):
        row = f"{r + 1:>4} "
        for c in range(c0, c1 + 1):
            lab = grid.label(c, r)
            e = model["occ"].get(lab)
            if e:
                ch = e["sym"]
            elif lab in model["objects"]:
                ch = model["objects"][lab].get("sym", "*")
            elif lab in model["hazards"]:
                ch = "^"
            elif lab in hl:
                ch = hl[lab]
            elif lab in model["obscured"]:
                ch = "%"
            elif lab in model["terrain"]:
                ch = SYM_TERRAIN.get(model["terrain"][lab].get("type"), ".")
            elif lab in model["chokepoints"]:
                ch = ":"
            else:
                ch = "."
            row += f"{ch:>3}"
        lines.append(row)
    turn = next((e for e in model["entities"] if e["turn"]), None)
    head = f"Round {model['round']} | turn: {turn['sym'] + ' ' + turn['name'] if turn else '-'}"
    out = [head] + lines
    ents = model["entities"]
    if level == "lite":
        out.append("  ".join(f"{e['sym']} {e['name'].split()[0]} " + (f"{e['hp']}/{e['max_hp']}" if e["side"] == "party" else e["band"]) + (f" [{','.join(e['conditions'][:2])}]" if e["conditions"] else "") for e in ents)[:400])
        out.append("# wall  ~ difficult  h/H cover  ^ hazard  % obscured  : chokepoint  * object  [ ] AoE")
        return "\n".join(out[:29])
    for e in ents:
        out.append(f"{e['sym']} {e['name']}{' (BOSS)' if e['boss'] else ''} @{e['pos']} " + (f"{e['hp']}/{e['max_hp']}" if e["side"] == "party" else e["band"])
                   + (" [" + ",".join(e["conditions"]) + "]" if e["conditions"] else "") + (" <- TURN" if e["turn"] else ""))
    bits = []
    if model["hazards"]:
        bits.append("hazards " + ", ".join(f"{k} {v}" for k, v in model["hazards"].items()))
    if model["obscured"]:
        bits.append("obscured " + ",".join(model["obscured"][:8]))
    if model["objects"]:
        bits.append("objects " + ", ".join(f"{v.get('sym', '*')}={v.get('name', '?')}@{k}" for k, v in model["objects"].items()))
    if model["chokepoints"]:
        bits.append("chokepoints " + ",".join(model["chokepoints"][:8]))
    out += bits
    out.append("# wall  ~ difficult  h/H cover  ^ hazard  % obscured  : chokepoint  * object")
    return "\n".join(out[:29])


# ------------------------------------------------------------------ area templates
def _resolve_origin(origin, enc):
    c = (enc["combatants"].get(origin) if enc else None)
    return c["pos"] if c and c.get("pos") else origin


def template_cells(shape, origin, size_ft, toward=None, width_ft=5, mode="simple"):
    """Cells a template covers (origin cell label). sphere: within radius of origin. cube: size-ft square, origin = nearest corner, extending toward `toward`
    (default east/south). cone: length size_ft from origin toward `toward`, width = distance. line: width_ft wide, length size_ft toward `toward`."""
    oc, orow = grid.parse(origin)
    n = max(1, size_ft // 5)
    out = []
    if shape == "sphere":
        for c in range(grid.COLS):
            for r in range(grid.ROWS):
                if grid.dist_ft(origin, grid.label(c, r), mode) <= size_ft:
                    out.append(grid.label(c, r))
        return out
    tc, tr = grid.parse(toward) if toward else (oc + 1, orow)
    dx, dy = tc - oc, tr - orow
    if shape == "cube":
        sx = 1 if dx >= 0 else -1
        sy = 1 if dy >= 0 else -1
        if abs(dx) > abs(dy) * 2:
            sy = 0
        elif abs(dy) > abs(dx) * 2:
            sx = 0
        xs = range(oc, oc + n) if sx >= 0 and sx != 0 else range(oc - n + 1, oc + 1) if sx < 0 else range(oc - n // 2, oc - n // 2 + n)
        ys = range(orow, orow + n) if sy > 0 else range(orow - n + 1, orow + 1) if sy < 0 else range(orow - n // 2, orow - n // 2 + n)
        return [grid.label(c, r) for c in xs for r in ys if grid.in_bounds(c, r)]
    L = math.hypot(dx, dy) or 1.0
    ux, uy = dx / L, dy / L
    if shape == "line":
        half = max(0.5, width_ft / 10.0)
        for c in range(grid.COLS):
            for r in range(grid.ROWS):
                vx, vy = c - oc, r - orow
                proj = vx * ux + vy * uy
                perp = abs(-vx * uy + vy * ux)
                if (vx or vy) and 0 < proj <= n + 0.01 and perp <= half + 0.01 and (perp < 0.51 or half > 0.5):
                    out.append(grid.label(c, r))
        return out
    if shape == "cone":
        for c in range(grid.COLS):
            for r in range(grid.ROWS):
                vx, vy = c - oc, r - orow
                if not (vx or vy):
                    continue
                proj = vx * ux + vy * uy
                perp = abs(-vx * uy + vy * ux)
                if 0 < proj <= n + 0.01 and perp <= proj / 2 + 0.01:
                    out.append(grid.label(c, r))
        return out
    raise ValueError(f"unknown shape {shape!r} (cone|line|sphere|cube)")


def aoe(enc, rules, shape, origin, size_ft, toward=None, width_ft=5, include_origin=None):
    """-> {cells, creatures:[{id,name,side,cells}], blocked_by_walls}. Cells whose line from the origin crosses a wall are dropped (no line of effect)."""
    mode = enc.get("diagonal", "simple")
    o = _resolve_origin(origin, enc)
    t = _resolve_origin(toward, enc) if toward else None
    raw = template_cells(shape, o, int(size_ft), t, width_ft, mode)
    terr = enc.get("terrain") or {}
    cells, blocked = [], []
    for cl in raw:
        if grid.terrain_at(terr, cl) == "wall":
            blocked.append(cl)
        elif cl != o and grid.line_of_effect_blocked(o, cl, terr):
            blocked.append(cl)
        else:
            cells.append(cl)
    cs = set(cells)
    who = []
    for c in enc["combatants"].values():
        if not c.get("pos") or c.get("dead") or c.get("fled"):
            continue
        fp = _cells(rules, c)
        if cs & set(fp):
            who.append({"id": c["id"], "name": c["name"], "side": c["side"], "pos": c["pos"]})
    return {"shape": shape, "origin": o, "size_ft": int(size_ft), "toward": t, "cells": cells, "creatures": who, "blocked_by_walls": blocked}


# ------------------------------------------------------------------ range, cover, OA
def range_check(enc, rules, a_id, b_id):
    a, b = enc["combatants"][a_id], enc["combatants"][b_id]
    d = rules.dist(a, b)
    terr = enc.get("terrain") or {}
    occupied = {c["pos"] for c in enc["combatants"].values() if c.get("pos") and c["id"] not in (a_id, b_id) and not c.get("dead")}
    reach = max([x.get("reach") or 5 for x in a.get("attacks", []) if x.get("attack_kind", "").startswith("melee")] or [5]) + a.get("reach_bonus", 0)
    ex = enc.get("board") or {}
    return {"distance_ft": d, "in_reach": d is not None and d <= reach, "reach_ft": reach, "cover": grid.cover_between(a["pos"], b["pos"], terr, occupied),
            "line_of_effect_blocked": grid.line_of_effect_blocked(a["pos"], b["pos"], terr),
            "target_obscured": b["pos"] in (ex.get("obscured") or []), "target_in_difficult": grid.terrain_at(terr, b["pos"]) == "difficult",
            "target_in_hazard": (ex.get("hazards") or {}).get(b["pos"])}


def oa_flags(rules, mover_id, to_cell):
    """Enemies who get an opportunity attack if mover leaves its cell for to_cell (non-mutating)."""
    m = rules.c(mover_id)
    if not m.get("pos"):
        return []
    return [{"id": o["id"], "name": o["name"]} for o in rules.threatened_by(m, m["pos"], to_cell)]


def threatened_cells(enc, rules, side_of):
    """Cells within melee reach of hostile creatures (used to show OA danger). side_of = the mover's id."""
    mover = enc["combatants"][side_of]
    out = set()
    for o in rules.enemies_of(mover):
        if not o.get("pos") or o["hp"] <= 0:
            continue
        reach = max([a.get("reach") or 5 for a in o["attacks"] if a.get("attack_kind", "").startswith("melee")] or [0])
        if reach:
            for lab in (grid.label(c, r) for c in range(grid.COLS) for r in range(grid.ROWS)):
                if grid.min_dist_ft(rules.fp(o), [lab], rules.mode()) <= reach + o.get("reach_bonus", 0):
                    out.add(lab)
    return out
