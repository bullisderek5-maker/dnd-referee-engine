#!/usr/bin/env python3.11
"""boardfeat.py (FB-29): the BOARD FEATURE LAYER. Terrain, architecture, objects, hazards, ship parts as DATA on a cell grid, resolved by rules and cheap tables.

Separation: this module is the MODEL + RULES (features, cover/LOS, light, fire, falls, forced movement, interactions). Drawing is `render_text()` (text checkerboard via
board.py); a rendered book-style map later replaces ONLY that function. Library: data/board_features.json. Tables: data/tables/board_*.json. Templates: boardmap.py.

State lives in the encounter dict (so it saves/undoes with everything else):
    enc["board_features"] = [ {id, type, cells:[A1..], state:{mode,hp,hp_max,burning,...}, hidden, name, props:{overrides}} ]
    enc["board_meta"]     = {ship, sea, wind, template}
Walls and movement-affecting features are mirrored into enc["terrain"] (entries tagged "feat") so the existing movement/AoE/LOS code honours them with NO hook.
Never rolls PC dice that belong to the player: a PC check or save in 'player' dice mode returns needs_roll and nothing changes.
Standalone runner (no cli.py hook needed):  python3.11 boardfeat.py <command> ...   (see main()).  Design: DESIGN_BOARD_FEATURES.md."""
import copy, json, math, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import grid
import common

KEY, META = "board_features", "board_meta"
COMMANDS = ("feature-add", "feature-show", "feature-use", "feature-damage", "feature-set", "feature-cover", "feature-push", "feature-enter", "feature-light", "feature-templates",
            "board-fire-tick", "board-sea-tick", "boardmap")      # the names cli.py would delegate to main() once the one-line hook lands
DIRS8 = [(-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)]
COVER_WORD = [None, "half", "three_quarters", "total"]
COVER_RANK = {None: 0, "none": 0, "half": 1, "three_quarters": 2, "total": 3}
LIGHT_RANK = {"dark": 0, "dim": 1, "bright": 2}
_CACHE = {}


class NeedsRoll(Exception):
    def __init__(self, items):
        self.items = items


class FeatError(ValueError):
    pass


# ------------------------------------------------------------------ data
def lib():
    if "lib" not in _CACHE:
        with open(common.static_path("board_features.json"), encoding="utf8") as fh:
            _CACHE["lib"] = json.load(fh)["types"]
    return _CACHE["lib"]


def table(name):
    if name not in _CACHE:
        with open(common.static_path("tables", f"board_{name}.json"), encoding="utf8") as fh:
            _CACHE[name] = json.load(fh)
    return _CACHE[name]


def feats(enc):
    return enc.setdefault(KEY, [])


def meta(enc):
    return enc.setdefault(META, {})


def props(f):
    """Merged properties of a feature instance: library type < instance overrides < current mode overrides."""
    t = lib().get(f["type"])
    if t is None:
        raise FeatError(f"unknown feature type {f['type']!r}")
    p = copy.deepcopy(t)
    p.update(f.get("props") or {})
    st = f.get("state") or {}
    ov = (p.get("modes") or {}).get(st.get("mode"))
    if ov:
        for k, v in ov.items():
            if v is None:
                p.pop(k, None)
            else:
                p[k] = v
    if st.get("snuffed"):
        p.pop("light", None)
    return p


def label_of(f):
    return f.get("name") or props(f).get("name") or f["type"]


def sym_of(f):
    return props(f).get("sym", "*")


def _next_id(enc):
    n = max([int(f["id"][1:]) for f in feats(enc) if f["id"][1:].isdigit()] or [0])
    return f"f{n + 1}"


def _hp_for(p):
    if p.get("hp") is not None:
        return int(p["hp"])
    if p.get("hp_class") and p.get("size"):
        row = table("materials")["hp"].get(p["size"] if p["size"] in table("materials")["hp"] else "Large")
        return row[p["hp_class"]] if row else None
    return None


def add_feature(enc, ftype, cells, mode=None, hidden=None, name=None, props_over=None, state=None):
    if ftype not in lib():
        raise FeatError(f"unknown feature type {ftype!r}; known: {', '.join(sorted(lib()))}")
    cells = [c.upper() for c in ([cells] if isinstance(cells, str) else cells)]
    for c in cells:
        grid.parse(c)
    t = lib()[ftype]
    st = copy.deepcopy(t.get("state") or {})
    st.update(state or {})
    if mode:
        st["mode"] = mode
    f = {"id": _next_id(enc), "type": ftype, "cells": cells, "state": st, "hidden": bool(t.get("hidden") if hidden is None else hidden)}
    if name:
        f["name"] = name
    if props_over:
        f["props"] = props_over
    p = props(f)
    hp = _hp_for(p)
    if hp is not None and "hp" not in st:
        st["hp"] = st["hp_max"] = hp
    feats(enc).append(f)
    sync_terrain(enc)
    return f


def remove_feature(enc, f):
    enc[KEY] = [x for x in feats(enc) if x is not f and x["id"] != f["id"]]
    sync_terrain(enc)


def find(enc, ref, near=None):
    """Feature by id (f3), by cell (D4), or by type/name words ('barrel', 'oil cask'); with several matches the one nearest `near` (cell) wins."""
    ref = str(ref).strip()
    fl = feats(enc)
    hit = [f for f in fl if f["id"] == ref]
    if not hit:
        try:
            grid.parse(ref)
            hit = [f for f in fl if ref.upper() in f["cells"]]
        except ValueError:
            low = ref.lower().replace("_", " ")
            hit = [f for f in fl if low == f["type"].replace("_", " ") or low == label_of(f).lower() or low in label_of(f).lower() or low in f["type"].replace("_", " ")]
    if not hit:
        raise FeatError(f"no feature matches {ref!r} (try feature-show)")
    if len(hit) > 1 and near:
        hit.sort(key=lambda f: min(grid.dist_ft(near, c) for c in f["cells"]))
    return hit[0]


def at(enc, cell, hidden=True):
    return [f for f in feats(enc) if cell in f["cells"] and (hidden or not f.get("hidden"))]


# ------------------------------------------------------------------ cell model
def ground(enc, cell):
    """Aggregate view of a cell: movement, sight, cover, water, elevation, fire, features."""
    terr = (enc.get("terrain") or {}).get(cell) or {}
    g = {"cell": cell, "blocks_move": terr.get("type") == "wall", "blocks_los": terr.get("type") == "wall", "cover": COVER_RANK.get(terr.get("type")[6:] if str(terr.get("type", "")).startswith("cover_") else None, 0),
         "difficult": terr.get("type") == "difficult", "deep": False, "shallow": False, "slick": False, "obscure": 0, "elev": 0, "depth": 0, "fire": False, "forced_stop": False,
         "features": [], "slit": False}
    if terr.get("type") == "wall":
        g["cover"] = 3
    for f in at(enc, cell):
        p = props(f)
        g["features"].append(f)
        g["blocks_move"] |= bool(p.get("blocks_move"))
        g["blocks_los"] |= bool(p.get("blocks_los"))
        g["cover"] = max(g["cover"], COVER_RANK.get(p.get("cover"), 0), 3 if p.get("blocks_los") else 0)
        g["difficult"] |= bool(p.get("difficult"))
        g["deep"] |= bool(p.get("deep_water"))
        g["air"] = g.get("air", False) or bool(p.get("air"))          # FB-46: an air pocket / bell: breathable even over deep water
        g["shallow"] |= bool(p.get("shallow"))
        g["slick"] |= bool(p.get("slick"))
        g["forced_stop"] |= bool(p.get("forced_stop"))
        g["slit"] |= bool(p.get("slit"))
        g["obscure"] = max(g["obscure"], {"light": 1, "heavy": 2}.get(p.get("obscure"), 0))
        g["elev"] = max(g["elev"], int(p.get("elev_ft") or 0))
        g["depth"] = max(g["depth"], int(p.get("depth_ft") or 0))
        g["fire"] |= is_burning(f)
    return g


def elev_at(enc, cell):
    g = ground(enc, cell)
    return g["elev"] - g["depth"]


def is_burning(f):
    return bool(props(f).get("fire")) or (f.get("state") or {}).get("burning", 0) > 0


def burning_cells(enc):
    return sorted({c for f in feats(enc) if is_burning(f) for c in f["cells"]})


def sync_terrain(enc):
    """Mirror features into enc['terrain'] (entries tagged 'feat'): closed/solid -> wall, difficult -> difficult, cover -> cover_*. Manual terrain entries are preserved."""
    terr = enc.setdefault("terrain", {})
    for k in [k for k, v in terr.items() if isinstance(v, dict) and v.get("feat")]:
        del terr[k]
    want = {}
    for f in feats(enc):
        p = props(f)
        for c in f["cells"]:
            if p.get("blocks_move") and p.get("blocks_los"):
                t = "wall"
            elif p.get("blocks_move") and not p.get("hidden"):
                t = "cover_three_quarters" if COVER_RANK.get(p.get("cover"), 0) >= 2 else "cover_half"
            elif COVER_RANK.get(p.get("cover"), 0) >= 2:
                t = "cover_three_quarters"
            elif COVER_RANK.get(p.get("cover"), 0) == 1:
                t = "cover_half"
            elif p.get("difficult") or p.get("shallow") or p.get("deep_water"):
                t = "difficult"
            else:
                continue
            rank = {"wall": 4, "cover_three_quarters": 3, "cover_half": 2, "difficult": 1}
            if rank[t] > rank.get(want.get(c), 0):
                want[c] = t
    for c, t in want.items():
        if c not in terr:
            terr[c] = {"type": t, "feat": True}


def blocked_cells(enc):
    """Cells nothing can walk into (closed doors, statues, masts, cannons, hearths...). HOOK: rules.reachable should union this into `blocked` (see DESIGN)."""
    return {c for f in feats(enc) if props(f).get("blocks_move") for c in f["cells"]}


# ------------------------------------------------------------------ line, cover, light
def supercover(a, b):
    """Cells strictly between a and b on the straight line between cell centres. A line through a lattice corner passes diagonally (touches neither flank cell)."""
    (x0, y0), (x1, y1) = grid.parse(a), grid.parse(b)
    dx, dy = x1 - x0, y1 - y0
    nx, ny = abs(dx), abs(dy)
    sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
    x, y, ix, iy = x0, y0, 0, 0
    out = []
    while ix < nx or iy < ny:
        d = (1 + 2 * ix) * ny - (1 + 2 * iy) * nx
        if d == 0:
            x += sx; y += sy; ix += 1; iy += 1
        elif d < 0:
            x += sx; ix += 1
        else:
            y += sy; iy += 1
        out.append(grid.label(x, y))
    return out[:-1]


def sight(enc, a, b, rules=None, ignore=(), a_elev=None, b_elev=None):
    """Cover and line of sight from cell a to cell b. Returns {cover:None|half|three_quarters|total, los:bool (False only for total), obscured:None|light|heavy, sources:[..], elev_diff}.
    Cover from height: each full 10 ft the attacker stands above the target shaves one degree off low cover (<= 8 ft tall); a tall blocker that is lower than the higher
    creature's feet+height is seen over. Creatures in between give half cover (2024 PHB). Hidden features count (they are just as solid)."""
    ea = elev_at(enc, a) + (a_elev or 0) if a_elev is not None else elev_at(enc, a)
    eb = elev_at(enc, b) + (b_elev or 0) if b_elev is not None else elev_at(enc, b)
    diff = ea - eb
    occ = {}
    if rules is not None:
        for c in enc["combatants"].values():
            if c.get("pos") and not c.get("dead") and c["id"] not in ignore:
                for cell in rules.fp(c):
                    occ[cell] = c["id"]
    best, srcs, obs = 0, [], 0
    for cell in supercover(a, b):
        g = ground(enc, cell)
        rank = 0
        for f in g["features"]:
            p = props(f)
            r = max(COVER_RANK.get(p.get("cover"), 0), 3 if p.get("blocks_los") else 0)
            if not r:
                continue
            top = g["elev"] + (p.get("height_ft") if p.get("height_ft") is not None else (99 if r == 3 else 5))
            if r == 3 and top <= max(ea, eb) and p.get("height_ft") is not None:
                continue                                  # looked over
            if r < 3 and (p.get("height_ft") or 5) <= 8 and diff >= 10:
                r = max(0, r - diff // 10)
            if r:
                srcs.append({"feature": f["id"], "type": f["type"], "cell": cell, "cover": COVER_WORD[min(r, 3)]})
            rank = max(rank, r)
        terr = (enc.get("terrain") or {}).get(cell) or {}
        if not terr.get("feat"):
            t = terr.get("type")
            r = 3 if t == "wall" else 2 if t == "cover_three_quarters" else 1 if t == "cover_half" else 0
            if r:
                srcs.append({"feature": None, "type": t, "cell": cell, "cover": COVER_WORD[r]})
            rank = max(rank, r)
        if cell in occ and occ[cell]:
            rank = max(rank, 1)
            srcs.append({"feature": None, "type": "creature", "cell": cell, "cover": "half", "who": occ[cell]})
        best = max(best, rank)
        obs = max(obs, g["obscure"])
    gb = ground(enc, b)
    obs = max(obs, gb["obscure"], ground(enc, a)["obscure"])
    return {"cover": COVER_WORD[best], "los": best < 3, "obscured": {0: None, 1: "light", 2: "heavy"}[obs], "sources": srcs, "elev_diff_ft": diff,
            "bonus": {"ac": {0: 0, 1: 2, 2: 5, 3: None}[best], "dex_save": {0: 0, 1: 2, 2: 5, 3: None}[best]}}


def light_at(enc, cell):
    """'dark' | 'dim' | 'bright' at a cell: ambient (enc['lighting']) raised by light sources with a clear line, overridden by light zones (magical darkness wins)."""
    amb = enc.get("lighting") or "bright"
    lvl = LIGHT_RANK.get(amb, 2)
    for f in feats(enc):
        p = props(f)
        z = p.get("light")
        if isinstance(z, str) and cell in f["cells"]:
            if z == "dark":
                return "dark"
            lvl = max(lvl, LIGHT_RANK[z]) if z != "dark" else lvl
    for f in feats(enc):
        p = props(f)
        z = p.get("light")
        if not isinstance(z, dict) or p.get("kind") == "zone":
            continue
        if f["type"] == "fire" and not is_burning(f):
            continue
        best = None
        for c in f["cells"]:
            d = grid.dist_ft(c, cell)
            if d <= int(z.get("bright", 0)) + int(z.get("dim", 0)):
                if c != cell and sight(enc, c, cell)["cover"] == "total":
                    continue
                v = 2 if d <= int(z.get("bright", 0)) else 1
                best = max(best or 0, v)
        if best:
            lvl = max(lvl, best)
    return ["dark", "dim", "bright"][lvl]


# ------------------------------------------------------------------ context for rule resolution
class Ctx:
    def __init__(self, enc, roller, rules=None, d20=None, save_d20=None, dm=False):
        self.enc, self.r, self.rules, self.dm = enc, roller, rules, dm
        self.d20 = d20
        self.save_d20 = dict(save_d20 or {})
        self.facts, self.lines = [], []
        self.target_cell = None

    def say(self, text):
        self.lines.append(text)

    def fact(self, type_, **kw):
        self.facts.append({"type": type_, **kw})

    def creature(self, ref):
        cb = self.enc["combatants"]
        if isinstance(ref, dict):
            return ref
        if self.rules is not None:
            return self.rules.c(ref)
        if ref in cb:
            return cb[ref]
        raise FeatError(f"no creature {ref!r}")

    def live(self):
        return [c for c in self.enc["combatants"].values() if c.get("pos") and not c.get("dead") and not c.get("fled")]

    def fpc(self, c):
        return self.rules.fp(c) if self.rules is not None else [c["pos"]]

    def in_cells(self, cells):
        s = set(cells)
        return [c for c in self.live() if s & set(self.fpc(c))]

    def player_rolled(self, c):
        return self.rules is not None and self.rules.dice_mode_of(c) == "player"

    def roll(self, expr, who, context):
        return self.r.roll(expr, who=who, context=context)["total"]

    def mod(self, c, ability):
        return c["abilities"][ability[:3]]["mod"]

    def save(self, c, ability, dc, reason=""):
        """-> success. A PC in 'player' dice mode must supply its d20 (save_d20[id]) or NeedsRoll is raised."""
        d = self.save_d20.get(c["id"])
        if self.player_rolled(c) and d is None:
            raise NeedsRoll([{"who": c["id"], "kind": "save", "ability": ability, "dc_dm_only": dc, "reason": reason}])
        if self.rules is not None:
            res = self.rules.save(c, ability, dc, d20=d, reason=reason)
            self.facts += res.get("facts", [])
            return bool(res["success"])
        t = self.r.roll(f"d20{self.mod(c, ability):+d}", who=c["id"], context=f"{ability} save {reason}")["total"]
        return t >= dc

    def check(self, c, ability, dc, skill=None, reason=""):
        d = self.d20 if (self.d20 is not None) else None
        if self.player_rolled(c) and d is None:
            raise NeedsRoll([{"who": c["id"], "kind": "check", "ability": ability, "skill": skill, "dc_dm_only": dc, "reason": reason}])
        if self.rules is not None:
            import creatures
            use_sheet = bool(skill and skill.lower().replace(" ", "_") in creatures.SKILL_ABILITY)
            res = self.rules.check(c, ability, dc=dc, d20=d, reason=reason, skill=skill if use_sheet else None, use_sheet_skill=use_sheet)
            self.facts += res.get("facts", [])
            return bool(res["success"]), res["total"]
        t = self.r.roll(f"d20{self.mod(c, ability):+d}", who=c["id"], context=f"{ability} check {reason}")["total"]
        return t >= dc, t

    def hurt(self, c, typ, amount, source):
        if amount <= 0:
            return 0
        if self.rules is not None:
            res = self.rules.apply_damage(c, {typ: amount}, source=source)
            self.facts += res.get("facts", [])
            return res.get("applied", amount)
        c["hp"] = max(0, c["hp"] - amount)
        if c["hp"] == 0:
            c["dead"] = True
        self.fact("damage_applied", target=c["id"], total=amount, source=source)
        return amount

    def condition(self, c, name, source):
        if self.rules is not None:
            try:
                self.facts += self.rules.add_condition(c, name, source=source, ends="manual") or []
            except Exception as e:  # unknown or immune
                self.fact("CONDITION_NOT_APPLIED", target=c["id"], condition=name, why=str(e))
        else:
            c.setdefault("conditions", {})[name] = {"source": source}
            self.fact("condition_added", target=c["id"], condition=name, source=source)


# ------------------------------------------------------------------ areas
def _cell_add(cell, dc, dr):
    c, r = grid.parse(cell)
    return grid.label(c + dc, r + dr) if grid.in_bounds(c + dc, r + dr) else None


def ring(cells):
    s, out = set(cells), []
    for cell in cells:
        for dc, dr in DIRS8:
            n = _cell_add(cell, dc, dr)
            if n and n not in s and n not in out:
                out.append(n)
    return out


def area_cells(ctx, spec, f, actor=None):
    cells = f["cells"] if f else []
    if spec == "self_cell":
        return list(cells)
    if spec == "adjacent":
        return ring(cells)
    if spec.startswith("r"):
        ft = int(spec[1:])
        a = cells[0]
        return [grid.label(c, r) for c in range(grid.COLS) for r in range(grid.ROWS) if grid.dist_ft(a, grid.label(c, r)) <= ft]
    if spec == "drop":
        n = props(f).get("drop_area", 2)
        c0, r0 = grid.parse(cells[0])
        return [grid.label(c0 + i, r0 + j) for i in range(n) for j in range(n) if grid.in_bounds(c0 + i, r0 + j)]
    if spec in ("toward_actor_adjacent", "away_adjacent"):
        if not actor or not actor.get("pos"):
            return ring(cells)[:1]
        (fc, fr), (ac, ar) = grid.parse(cells[0]), grid.parse(actor["pos"])
        sx = (ac > fc) - (ac < fc)
        sy = (ar > fr) - (ar < fr)
        if spec == "away_adjacent":
            sx, sy = -sx, -sy
        n = _cell_add(cells[0], sx, sy)
        return [n] if n else []
    raise FeatError(f"unknown area {spec!r}")


# ------------------------------------------------------------------ fire
def flam_of(f):
    return props(f).get("flammable") or "none"


def ignite(ctx, f, why=""):
    p = props(f)
    fl = flam_of(f)
    if is_burning(f) or fl == "none":
        return False
    rounds = table("fire_spread")["burn_rounds"].get(fl, 3)
    f["state"]["burning"] = rounds
    f["state"]["_new"] = True
    ctx.fact("IGNITED", feature=f["id"], name=label_of(f), cells=f["cells"], why=why)
    ctx.say(f"The {label_of(f)} catches fire.")
    if p.get("contents") == "oil":
        oil_burst(ctx, f)
    return True


def spawn(ctx, ftype, cells, **kw):
    out = []
    for c in cells:
        if ftype == "fire" and any(g["type"] == "fire" and c in g["cells"] for g in feats(ctx.enc)):
            continue
        if ftype == "oil_spill" and any(g["type"] == "oil_spill" and c in g["cells"] for g in feats(ctx.enc)):
            continue
        g = add_feature(ctx.enc, ftype, [c], **kw)
        out.append(g)
    return out


def oil_burst(ctx, f):
    """A cask of lamp oil that is lit bursts: spill oil over 3x3 around it and set it alight; table damage to those in the area (Dex save)."""
    t = table("fire_spread")["oil_spill"]
    area = [c for c in sorted({x for cc in f["cells"] for x in [cc] + ring([cc])})]
    ctx.say("The oil cask bursts in a gout of flame!")
    ctx.fact("OIL_BURST", feature=f["id"], cells=area)
    for c in ctx.in_cells(area):
        if ctx.save(c, t["ability"], t["dc"], "oil burst"):
            half = ctx.roll(t["ignite_dmg"], "board", "oil burst") // 2
            ctx.hurt(c, "fire", half, "board:oil_burst")
        else:
            ctx.hurt(c, "fire", ctx.roll(t["ignite_dmg"], "board", "oil burst"), "board:oil_burst")
            c["burning"] = True
            ctx.fact("CATCHES_FIRE", target=c["id"])
    f["state"]["burning"] = 0
    if f["type"] != "oil_spill":
        f["state"]["hp"] = 0
    for g in spawn(ctx, "oil_spill", [c for c in area if not ground(ctx.enc, c)["blocks_move"]]):
        g["state"]["burning"] = 3
    f["state"]["_burst"] = True
    destroy(ctx, f, quiet=True)


def burn_out(ctx, f):
    to = props(f).get("burnt_to") or ("ash" if f["type"] != "fire" else "ash")
    cells = list(f["cells"])
    ctx.fact("BURNED_OUT", feature=f["id"], name=label_of(f))
    remove_feature(ctx.enc, f)
    if to and to in lib():
        add_feature(ctx.enc, to, cells)
    if table("fire_spread").get("smoke_on_burn") and f["type"] != "fire" and not any(at(ctx.enc, c) and any(x["type"] == "smoke" for x in at(ctx.enc, c)) for c in cells):
        add_feature(ctx.enc, "smoke", cells)


def fire_tick(ctx, wind=False):
    """One round of fire. Per flammable cell next to a burning cell: ONE d6, spread on >= threshold (+1 with 3 or more burning neighbours; wind -1 to the target number).
    Then creatures standing in flames take table damage (Dex save), burning creatures take 1d4 (2024 Burning), burning objects take 1d4 and burn out when their rounds run down."""
    enc, tab = ctx.enc, table("fire_spread")
    burning0 = set(burning_cells(enc))
    # preflight: PC saves for creatures in flames (no dice are rolled before this check, so a retry is clean)
    need = []
    for c in ctx.in_cells(burning0):
        if ctx.player_rolled(c) and c["id"] not in ctx.save_d20:
            need.append({"who": c["id"], "kind": "save", "ability": tab["cell_damage"]["ability"], "dc_dm_only": tab["cell_damage"]["save_dc"], "reason": "standing in flames"})
    if need:
        raise NeedsRoll(need)
    res = {"spread": [], "burned_out": [], "hurt": []}
    cand = {}
    for cell in burning0:
        for dc, dr in DIRS8:
            n = _cell_add(cell, dc, dr)
            if n and n not in burning0:
                cand.setdefault(n, 0)
                cand[n] += 1
    for n in sorted(cand):
        fl = [f for f in at(enc, n) if flam_of(f) != "none" and not is_burning(f)]
        if not fl:
            continue
        worst = max(fl, key=lambda f: ["none", "low", "normal", "high"].index(flam_of(f)))
        thr = tab["threshold"][flam_of(worst)] - (tab["wind_bonus"] if wind else 0) - (1 if cand[n] >= 3 else 0)
        d = ctx.r.roll("1d6", who="board", context=f"fire spread to {n}")["total"]
        ok = d >= thr
        res["spread"].append({"cell": n, "d6": d, "needs": thr, "ignited": ok})
        if ok:
            for f in fl:
                ignite(ctx, f, why=f"spread to {n}")
    # creatures in flames, burning creatures
    cd = tab["cell_damage"]
    for c in ctx.in_cells(burning0):
        if ctx.save(c, cd["ability"], cd["save_dc"], "flames"):
            continue
        amt = ctx.roll(cd["dice"], "board", "flames")
        ctx.hurt(c, cd["type"], amt, "board:fire")
        c["burning"] = True
        res["hurt"].append(c["id"])
        ctx.fact("CATCHES_FIRE", target=c["id"])
        ctx.say(f"{c['name']} is caught in the flames and catches fire ({amt} fire).")
    for c in ctx.live():
        if not c.get("burning"):
            continue
        g = ground(enc, c["pos"])
        if g["deep"] or g["shallow"]:
            c["burning"] = False
            ctx.fact("FIRE_OUT", target=c["id"], why="submerged")
            continue
        amt = ctx.roll(tab["burning_creature"]["dice"], "board", "burning")
        ctx.hurt(c, "fire", amt, "board:burning")
        ctx.say(f"{c['name']} burns for {amt} (extinguish: Action, drop Prone and roll, or douse).")
    # burning objects
    for f in list(feats(enc)):
        st = f["state"]
        if f.get("type") == "fire":
            st["fuel"] = st.get("fuel", props(f).get("fuel_rounds", 3)) - 1
            if st["fuel"] <= 0:
                burn_out(ctx, f); res["burned_out"].append(f["id"])
            continue
        if st.pop("_new", None):
            continue
        if st.get("burning", 0) > 0:
            st["burning"] -= 1
            if st.get("hp") is not None:
                st["hp"] -= ctx.roll(tab["object_burn_dmg"], "board", f"{label_of(f)} burns")
            if st["burning"] <= 0 or (st.get("hp") is not None and st["hp"] <= 0):
                burn_out(ctx, f); res["burned_out"].append(f["id"])
    # zones that time out (smoke, fog)
    for f in list(feats(enc)):
        p = props(f)
        if p.get("kind") == "zone" and p.get("rounds"):
            f["state"]["life"] = f["state"].get("life", p["rounds"]) - 1
            if f["state"]["life"] <= 0:
                remove_feature(enc, f)
    ctx.fact("FIRE_TICK", **{k: v for k, v in res.items()})
    sync_terrain(enc)
    return res


# ------------------------------------------------------------------ objects: damage, break, destroy
def damage_feature(ctx, f, amount, typ="bludgeoning", source="attack", crit=False):
    p = props(f)
    st = f["state"]
    if st.get("hp") is None:
        return {"ok": False, "why": "no hit points (indestructible or not an object)"}
    if st.get("mode") == "broken" or (st.get("hp") == 0 and f["type"] != "chandelier"):
        return {"ok": True, "applied": 0, "note": "already broken"}
    mats = table("materials")
    if typ in mats["immune"]:
        return {"ok": True, "applied": 0, "note": f"objects are immune to {typ}"}
    mm = mats["material_mods"].get(p.get("material"), {})
    amt = amount
    if typ in mm.get("vulnerable", []):
        amt *= 2
    elif typ in mm.get("resist", []):
        amt //= 2
    thr = p.get("threshold")
    if thr and amt < thr:
        return {"ok": True, "applied": 0, "note": f"below the damage threshold ({thr}): superficial" if ctx.dm else "the blow is superficial"}
    st["hp"] = max(0, st["hp"] - amt)
    ctx.fact("object_damaged", feature=f["id"], total=amt, damage_type=typ, status="broken" if st["hp"] == 0 else "damaged", source=source)
    if st["hp"] == 0:
        destroy(ctx, f)
    return {"ok": True, "applied": amt, "destroyed": st["hp"] == 0}


def destroy(ctx, f, quiet=False):
    """Run the type's on_break ops, then remove (doors/windows/portcullis switch to their 'broken' mode instead)."""
    p = props(f)
    if f["state"].get("_destroying"):
        return
    f["state"]["_destroying"] = True
    was_fallen = f["state"].get("mode") == "fallen"
    if not quiet:
        ctx.fact("BROKEN", feature=f["id"], name=label_of(f), cells=f["cells"])
        ctx.say(f"The {label_of(f)} breaks.")
    modes = p.get("modes") or {}
    ops = lib()[f["type"]].get("on_break") or []
    run_ops(ctx, ops, f, None)
    if f["id"] not in [x["id"] for x in feats(ctx.enc)]:
        return
    if "broken" in modes:
        f["state"]["mode"] = "broken"
        f["state"]["hp"] = 0
        f["state"].pop("_destroying", None)
    elif f["type"] == "chandelier" and not was_fallen:
        f["state"].pop("_destroying", None)
    else:
        remove_feature(ctx.enc, f)
    sync_terrain(ctx.enc)


# ------------------------------------------------------------------ falls, water, hazards, forced movement
def fall(ctx, c, ft, into_water=False, halve=False, source="fall"):
    cfg = table("fall")
    n = min(cfg["max_dice"], ft // cfg["per_ft"])
    if n <= 0:
        return 0
    amt = ctx.roll(f"{n}d6", c["id"], f"fall {ft} ft")
    if halve or into_water and False:
        amt //= 2
    ctx.fact("FALL", target=c["id"], feet=ft, damage=amt, into_water=into_water, note=("DC 15 Athletics/Acrobatics Reaction halves a fall into water" if into_water else ""))
    ctx.say(f"{c['name']} falls {ft} ft: {amt} bludgeoning.")
    dealt = ctx.hurt(c, "bludgeoning", amt, f"board:{source}")
    if amt > 0:
        ctx.condition(c, "prone", f"fell {ft} ft")
    return amt


def breath_rounds(c):
    cfg = table("fall")["breath"]
    con = c.get("abilities", {}).get("con", {}).get("mod", 0)
    return max(5, int((cfg["base_minutes"] + max(0, con)) * cfg["rounds_per_minute"]))


def enter_cell(ctx, c, cell, forced=False, dash=False, prev=None):
    """What a creature meets on entering `cell` (call from move once hooked; or `enter` in the runner). Returns stop:bool when the creature must stop (pit/ledge fall)."""
    enc = ctx.enc
    g = ground(enc, cell)
    stop = False
    if g["fire"]:
        for f in g["features"]:
            if is_burning(f):
                cd = table("fire_spread")["cell_damage"]
                if not ctx.save(c, cd["ability"], cd["save_dc"], "entering flames"):
                    ctx.hurt(c, cd["type"], ctx.roll(cd["dice"], "board", "flames"), "board:fire")
                    c["burning"] = True
                    ctx.fact("CATCHES_FIRE", target=c["id"])
                break
    import underwater as _uw                                                       # FB-46: water-breathers and air pockets do not hold their breath
    if g["deep"]:
        if g.get("air") or _uw.breathes_water(c):
            c.pop("board_breath", None)
            ctx.fact("IN_DEEP_WATER", target=c["id"], breath_rounds=None, note=("air pocket: breathable air" if g.get("air") else "breathes water: no breath clock") + ("; " + _uw.RULES_NOTE if meta(ctx.enc).get("underwater") else ""))
        else:
            c["board_breath"] = c.get("board_breath") or breath_rounds(c)
            ctx.fact("IN_DEEP_WATER", target=c["id"], breath_rounds=c["board_breath"], note="swimming: each foot of movement costs 1 extra; Athletics to make headway in rough water; holds breath for 1 + Con minutes")
        if c.get("burning"):
            c["burning"] = False
            ctx.fact("FIRE_OUT", target=c["id"], why="submerged")
    elif g["shallow"] and c.get("burning"):
        c["burning"] = False
        ctx.fact("FIRE_OUT", target=c["id"], why="doused")
    if not g["deep"]:
        c.pop("board_breath", None)
    if g["depth"] > 0:
        trig = None
        for f in g["features"]:
            if props(f).get("depth_ft") and f.get("hidden"):
                f["hidden"] = False
                trig = f
        into_w = any(ground(enc, x)["deep"] or ground(enc, x)["shallow"] for x in [cell])
        fall(ctx, c, g["depth"], into_water=into_w)
        stop = True
    elif prev is not None:
        drop = elev_at(enc, prev) - g["elev"]
        if drop >= 10:
            fall(ctx, c, drop, into_water=g["deep"] or g["shallow"])
            stop = True
    for f in list(g["features"]):
        hz = props(f).get("hazard")
        if hz and hz.get("on_enter") and f["type"] != "fire":
            run_hazard(ctx, c, f, hz["on_enter"], forced, dash)
    return stop


def run_hazard(ctx, c, f, spec, forced=False, dash=False):
    w = spec.get("when")
    if w == "dash_or_forced" and not (forced or dash):
        return
    if w == "rough_sea" and meta(ctx.enc).get("sea", "calm") not in ("rough", "storm"):
        return
    if spec.get("damage_if_tag"):
        tags = set(spec["damage_if_tag"]["tags"])
        if tags & set(str(x).lower() for x in [c.get("creature_type"), c.get("type")] + list(c.get("tags") or [])):
            ctx.hurt(c, spec["damage_if_tag"]["type"], ctx.roll(spec["damage_if_tag"]["dice"], "board", "cold iron"), "board:cold_iron")
        return
    ok = None
    if spec.get("save"):
        s = spec["save"]
        ok = ctx.save(c, s["ability"], s["dc"], f"hazard {label_of(f)}")
    if spec.get("damage") and (ok is None or not ok or spec.get("half")):
        amt = ctx.roll(spec["damage"], c["id"], f"{label_of(f)}")
        if ok and spec.get("half"):
            amt //= 2
        ctx.hurt(c, spec["type"], amt, f"board:{f['type']}")
        ctx.say(f"{c['name']} takes {amt} {spec['type']} from the {label_of(f)}.")
    if spec.get("ignite_actor") and not ok:
        c["burning"] = True
        ctx.fact("CATCHES_FIRE", target=c["id"])
    if ok is False or (ok is None and spec.get("fail")):
        run_ops(ctx, spec.get("fail") or [], f, c)
    if f.get("hidden") and (spec.get("trigger_once") or True):
        f["hidden"] = False
        ctx.fact("TRAP_REVEALED", feature=f["id"], name=label_of(f))
    if spec.get("trigger_once"):
        f["state"]["spent"] = True


def forced_move(ctx, c, ft, from_cell=None, direction=None, through=(), source="push"):
    """Push/pull/shove: move `c` up to ft along a straight direction (away from from_cell, or direction (dx,dy)), one cell at a time. Stops at walls, solid features, rails
    (unless named in `through`), and other creatures; falls into pits and off ledges; splashes into water; steps into fire. Updates c['pos']."""
    enc = ctx.enc
    if direction is None:
        (fc, fr), (cc, cr) = grid.parse(from_cell), grid.parse(c["pos"])
        direction = ((cc > fc) - (cc < fc), (cr > fr) - (cr < fr))
    dx, dy = direction
    if not (dx or dy):
        raise FeatError("forced movement needs a direction (from_cell must differ from the target's cell)")
    path, cur = [], c["pos"]
    others = {cell: o["id"] for o in ctx.live() if o["id"] != c["id"] for cell in ctx.fpc(o)}
    stopped = None
    for _ in range(ft // 5):
        n = _cell_add(cur, dx, dy)
        if n is None:
            stopped = "edge of the map"; break
        g = ground(enc, n)
        if g["blocks_move"] and not (set(f["id"] for f in g["features"]) & set(through)) and not (set(f["type"] for f in g["features"]) & set(through)):
            stopped = f"blocked by {', '.join(label_of(f) for f in g['features'] if props(f).get('blocks_move')) or 'a wall'}"; break
        if g["forced_stop"] and not (set(f["type"] for f in g["features"]) & set(through)):
            stopped = f"stopped by {', '.join(label_of(f) for f in g['features'] if props(f).get('forced_stop'))}"; break
        if n in others:
            stopped = f"collides with {others[n]}"; ctx.fact("COLLISION", mover=c["id"], with_=others[n]); break
        prev = cur
        cur = n
        path.append(n)
        c["pos"] = n
        if enter_cell(ctx, c, n, forced=True, prev=prev):
            break
    ctx.fact("FORCED_MOVE", target=c["id"], path=path, ended=c["pos"], stopped=stopped, source=source)
    ctx.say(f"{c['name']} is driven {len(path) * 5} ft to {c['pos']}" + (f" ({stopped})" if stopped else "") + ".")
    return {"path": path, "ended": c["pos"], "stopped": stopped}


# ------------------------------------------------------------------ interaction ops
def _actor_dist(f, actor):
    return min(grid.dist_ft(actor["pos"], c) for c in f["cells"]) if actor and actor.get("pos") else 0


def run_ops(ctx, ops, f, actor):
    for op in ops:
        o = op["op"]
        fn = OPS.get(o)
        if fn is None:
            raise FeatError(f"unknown op {o!r}")
        fn(ctx, op, f, actor)


def _op_fact(ctx, op, f, actor):
    ctx.say(op["text"])
    ctx.fact("FEATURE_NOTE", text=op["text"], feature=f["id"] if f else None)


def _op_mode(ctx, op, f, actor):
    old = f["state"].get("mode")
    f["state"]["mode"] = op["set"]
    ctx.fact("FEATURE_MODE", feature=f["id"], name=label_of(f), was=old, now=op["set"])
    ctx.say(f"The {label_of(f)} is now {op['set']}.")
    sync_terrain(ctx.enc)


def _op_set(ctx, op, f, actor):
    f["state"][op["key"]] = op["value"]


def _op_break(ctx, op, f, actor):
    if f["state"].get("hp") is not None:
        f["state"]["hp"] = 0
    destroy(ctx, f)


def _op_remove(ctx, op, f, actor):
    remove_feature(ctx.enc, f)


def _op_transform(ctx, op, f, actor):
    f["type"] = op["to"]
    sync_terrain(ctx.enc)


def _op_ignite(ctx, op, f, actor):
    if not ignite(ctx, f, why="lit"):
        ctx.say(f"The {label_of(f)} will not take the flame.")


def _op_extinguish(ctx, op, f, actor):
    f["state"]["burning"] = 0


def _op_spawn(ctx, op, f, actor):
    cells = area_cells(ctx, {"adjacent": "adjacent", "self": "self_cell"}.get(op["cells"], op["cells"]), f, actor) if op["cells"] not in ("self",) else list(f["cells"])
    cells = [c for c in cells if not ground(ctx.enc, c)["blocks_move"]]
    for g in spawn(ctx, op["type"], cells):
        ctx.fact("FEATURE_SPAWNED", feature=g["id"], type=g["type"], cells=g["cells"])
    # a fresh flame lights whatever flammable thing is in its cell
    if op["type"] == "fire":
        for c in cells:
            for h in at(ctx.enc, c):
                if h["type"] != "fire" and flam_of(h) != "none":
                    ignite(ctx, h, why="fire spawned here")


def _op_damage(ctx, op, f, actor):
    cells = area_cells(ctx, op["area"], f, actor)
    who = ctx.in_cells(cells)
    roll = ctx.roll(op["dice"], "board", f"{label_of(f)} {op['type']}")
    ctx.fact("damage_rolled", source=f"board:{f['type']}", dice=op["dice"], total=roll, damage_type=op["type"], cells=cells)
    for c in who:
        s, ok = op.get("save"), None
        if s:
            ok = ctx.save(c, s["ability"], s["dc"], f"{label_of(f)}")
            amt = 0 if (ok and (s.get("negates") or not s.get("half", True))) else roll // 2 if ok else roll
        else:
            amt = roll
        if amt:
            ctx.hurt(c, op["type"], amt, f"board:{f['type']}")
            if op["type"] == "fire" and ok is not True:
                c["burning"] = True
            ctx.say(f"{c['name']} takes {amt} {op['type']}.")
        else:
            ctx.say(f"{c['name']} avoids it.")
    return who


def _op_condition_area(ctx, op, f, actor):
    for c in ctx.in_cells(area_cells(ctx, op["area"], f, actor)):
        if not ctx.save(c, op["save"]["ability"], op["save"]["dc"], label_of(f)):
            ctx.condition(c, op["name"], label_of(f))
    if op.get("text"):
        ctx.say(op["text"])


def _op_condition(ctx, op, f, actor):
    if actor:
        ctx.condition(actor, op["name"], label_of(f))


def _op_damage_actor(ctx, op, f, actor):
    if actor and (not op.get("only_if_mode") or f["state"].get("mode") == op["only_if_mode"]):
        ctx.hurt(actor, op["type"], ctx.roll(op["dice"], actor["id"], label_of(f)), f"board:{f['type']}")


def _op_fall(ctx, op, f, actor):
    if actor:
        fall(ctx, actor, op["ft"], into_water=op.get("into") == "water")
        if f and f.get("hidden"):
            f["hidden"] = False


def _far_side(f, actor):
    (fc, fr), (ac, ar) = grid.parse(f["cells"][0]), grid.parse(actor["pos"])
    sx, sy = (fc > ac) - (fc < ac), (fr > ar) - (fr < ar)
    c, r = grid.parse(f["cells"][-1])
    return _cell_add(grid.label(c, r), sx, sy)


def _op_actor_to(ctx, op, f, actor):
    if not actor:
        return
    dest = _far_side(f, actor) if op["to"] == "far_side" else (ring(f["cells"]) or [actor["pos"]])[0]
    if dest is None or ground(ctx.enc, dest)["blocks_move"] or dest in {cell for o in ctx.live() if o["id"] != actor["id"] for cell in ctx.fpc(o)}:
        ctx.say(f"There is no room to land beyond the {label_of(f)}.")
        return
    actor["pos"] = dest
    ctx.fact("MOVED_BY_FEATURE", target=actor["id"], to=dest, via=f["id"])
    ctx.say(f"{actor['name']} ends at {dest}.")
    enter_cell(ctx, actor, dest, forced=False)


def _op_actor_onto(ctx, op, f, actor):
    if actor:
        actor["board_elev"] = max(actor.get("board_elev", 0), int(props(f).get("height_ft") or 3))
        ctx.fact("ELEVATED", target=actor["id"], feet=actor["board_elev"], on=f["id"])
        ctx.say(f"{actor['name']} is up on the {label_of(f)} (+{actor['board_elev']} ft).")


def _op_actor_elev(ctx, op, f, actor):
    if actor:
        actor["board_elev"] = op["ft"]
        ctx.fact("ELEVATED", target=actor["id"], feet=op["ft"], on=f["id"])
        ctx.say(f"{actor['name']} is {op['ft']} ft up.")


def _op_move_self(ctx, op, f, actor):
    """Push/roll the object away from the actor up to op.ft; it stops at solid things, spills/falls where terrain says; 'roll_hits' dice hit creatures in its path (Dex save DC 12)."""
    ft = op["ft"]
    (fc, fr), (ac, ar) = grid.parse(f["cells"][0]), grid.parse(actor["pos"])
    dx, dy = (fc > ac) - (fc < ac), (fr > ar) - (fr < ar)
    if not (dx or dy):
        raise FeatError("the actor is standing on the object")
    cur = list(f["cells"])
    moved = 0
    for _ in range(ft // 5):
        nxt = [_cell_add(c, dx, dy) for c in cur]
        if None in nxt:
            break
        stop = False
        for n in nxt:
            g = ground(ctx.enc, n)
            if (g["blocks_move"] and not set(h["id"] for h in g["features"]) <= {f["id"]}) or g["forced_stop"]:
                stop = True
        if stop:
            ctx.say(f"The {label_of(f)} thuds against something solid."); break
        hit = [o for o in ctx.in_cells(nxt) if o["id"] != actor["id"]]
        for o in hit:
            if op.get("roll_hits") and not ctx.save(o, "dex", 12, f"{label_of(f)} rolling"):
                ctx.hurt(o, "bludgeoning", ctx.roll(op["roll_hits"], "board", f"{label_of(f)} rolls over"), "board:rolling_object")
                ctx.condition(o, "prone", label_of(f))
                ctx.say(f"The {label_of(f)} bowls {o['name']} over.")
        cur = nxt
        moved += 5
        g = ground(ctx.enc, cur[0])
        if g["depth"] or g["deep"]:
            ctx.say(f"The {label_of(f)} drops into the {'pit' if g['depth'] else 'water'}.")
            ctx.fact("OBJECT_LOST", feature=f["id"], at=cur[0])
            if g["deep"]:
                remove_feature(ctx.enc, f)
            break
    if f["id"] in [x["id"] for x in feats(ctx.enc)]:
        f["cells"] = cur
        sync_terrain(ctx.enc)
    ctx.fact("OBJECT_MOVED", feature=f["id"], to=cur, feet=moved)
    if g_has_fire(ctx.enc, cur) and flam_of(f) != "none":
        ignite(ctx, f, why="rolled into flames")


def g_has_fire(enc, cells):
    return any(ground(enc, c)["fire"] for c in cells)


def _op_spill_contents(ctx, op, f, actor):
    cont = props(f).get("contents")
    if cont == "oil":
        cells = [c for c in ring(f["cells"]) + list(f["cells"]) if not ground(ctx.enc, c)["blocks_move"]]
        spawn(ctx, "oil_spill", cells)
        ctx.say("Lamp oil floods across the floor (slick, and it will burn).")
        ctx.fact("SPILL", what="oil", cells=cells)
        if any(ground(ctx.enc, c)["fire"] for c in ring(cells)):
            for g in at(ctx.enc, cells[0]):
                if g["type"] == "oil_spill":
                    ignite(ctx, g, why="oil met flame")
    elif cont:
        ctx.say(f"The {cont} gushes out over the floor.")
        ctx.fact("SPILL", what=cont, cells=list(f["cells"]))


def _op_topple(ctx, op, f, actor):
    if not actor:
        return
    (fc, fr), (ac, ar) = grid.parse(f["cells"][0]), grid.parse(actor["pos"])
    dx, dy = (fc > ac) - (fc < ac), (fr > ar) - (fr < ar)
    cells, cur = [], f["cells"][0]
    for _ in range(op["ft"] // 5):
        cur = _cell_add(cur, dx, dy)
        if not cur or ground(ctx.enc, cur)["blocks_los"]:
            break
        cells.append(cur)
    roll = ctx.roll(op["dice"], "board", f"{label_of(f)} topples")
    ctx.fact("TOPPLE", feature=f["id"], cells=cells, total=roll)
    for c in ctx.in_cells(cells):
        ok = ctx.save(c, op["save"]["ability"], op["save"]["dc"], "toppling " + label_of(f))
        ctx.hurt(c, op["type"], roll // 2 if ok else roll, f"board:{f['type']}")
    for cell in cells:
        spawn(ctx, "rubble", [cell])
    remove_feature(ctx.enc, f)
    ctx.say(f"The {label_of(f)} crashes down in a line of rubble.")


def chandelier_drop(ctx, f, actor=None):
    if f["state"].get("mode") == "fallen":
        return
    cells = area_cells(ctx, "drop", f, actor)
    roll = ctx.roll("3d6", "board", "chandelier drop")
    ctx.say("The chandelier plummets!")
    ctx.fact("CHANDELIER_DROP", feature=f["id"], cells=cells, total=roll, save_dm_only="DC 13 Dex, half")
    for c in ctx.in_cells(cells):
        if ctx.save(c, "dex", 13, "falling chandelier"):
            ctx.hurt(c, "bludgeoning", roll // 2, "board:chandelier")
        else:
            ctx.hurt(c, "bludgeoning", roll, "board:chandelier")
            ctx.condition(c, "prone", "chandelier")
        ctx.say(f"{c['name']} is caught under it.")
    f["state"]["mode"] = "fallen"
    f["state"]["hp"] = max(1, (f["state"].get("hp") or 18) // 2)
    f["cells"] = cells
    f["state"].pop("snuffed", None)
    sync_terrain(ctx.enc)
    for c in cells:                                         # the candles
        for h in at(ctx.enc, c):
            if h is not f and flam_of(h) != "none":
                ignite(ctx, h, why="candles")


def _op_chandelier_drop(ctx, op, f, actor):
    chandelier_drop(ctx, f, actor)


def _op_swing_to(ctx, op, f, actor):
    tgt = ctx.target_cell
    if not tgt:
        raise FeatError("swing needs --to CELL (up to 20 ft away)")
    d = grid.dist_ft(actor["pos"], tgt)
    if d > 20:
        raise FeatError(f"{tgt} is {d} ft away; a swing reaches 20 ft")
    if ground(ctx.enc, tgt)["blocks_move"] or tgt in {cell for o in ctx.live() if o["id"] != actor["id"] for cell in ctx.fpc(o)}:
        raise FeatError(f"{tgt} is not free to land on")
    actor["pos"] = tgt
    ctx.fact("SWING", target=actor["id"], to=tgt)
    ctx.say(f"{actor['name']} swings across and lands at {tgt}.")
    enter_cell(ctx, actor, tgt)


def _op_swing_fail(ctx, op, f, actor):
    ctx.say(f"{actor['name']} loses the swing and drops short, landing Prone.")
    ctx.condition(actor, "prone", "failed swing")
    ctx.fact("SWING_FAILED", target=actor["id"])


def _op_siege_fire(ctx, op, f, actor):
    w = table("materials")["siege"][op["weapon"]]
    f["state"]["loaded"] = False
    ctx.fact("SIEGE_FIRE", weapon=op["weapon"], attack_bonus=w["attack"], damage=w["dice"], damage_type=w["type"], range=w["range"],
             note="resolve as a ranged attack roll against the target (cover/range rules apply); then `resolve-attack`/`feature-damage` for the damage")
    ctx.say(f"The {label_of(f)} roars: +{w['attack']} to hit, {w['dice']} {w['type']} (range {w['range']}).")


def _op_improvised_weapon(ctx, op, f, actor):
    ctx.fact("IMPROVISED_WEAPON", dice=op["dice"], damage_type=op["type"], item=f["id"], note="improvised weapon: resolve as a normal attack (no proficiency unless the feat/class gives it); the item takes the usual wear")


OPS = {"fact": _op_fact, "mode": _op_mode, "mode_self": _op_mode, "set": _op_set, "break": _op_break, "remove": _op_remove, "transform": _op_transform, "ignite": _op_ignite,
       "extinguish": _op_extinguish, "spawn": _op_spawn, "damage": _op_damage, "condition_area": _op_condition_area, "condition": _op_condition, "damage_actor": _op_damage_actor,
       "fall": _op_fall, "actor_to": _op_actor_to, "actor_onto": _op_actor_onto, "actor_elev": _op_actor_elev, "move_self": _op_move_self, "spill_contents": _op_spill_contents,
       "topple": _op_topple, "chandelier_drop": _op_chandelier_drop, "swing_to": _op_swing_to, "swing_fail": _op_swing_fail, "siege_fire": _op_siege_fire,
       "improvised_weapon": _op_improvised_weapon}


def _who_label(c):
    s = (c.get("side") or "")
    return "pc" if s == "party" else "monster"


def actions_of(f):
    return sorted((props(f).get("interactions") or {}).keys())


def use(ctx, actor_ref, feature_ref, action, to=None):
    """feature-use: `actor` does `action` to a feature. Checks reach and who-may-use, rolls the interaction's check (PC dice come from the player), then runs the ops."""
    enc = ctx.enc
    actor = ctx.creature(actor_ref)
    f = find(enc, feature_ref, near=actor.get("pos"))
    p = props(f)
    inter = (p.get("interactions") or {}).get(action)
    if inter is None:
        # common defaults from properties
        if action in ("ignite", "light", "burn") and flam_of(f) != "none":
            inter = {"who": ["pc", "npc", "monster"], "reach_ft": 5, "action": "action", "on_success": [{"op": "ignite"}], "on_fail": [], "text": "set it alight"}
        elif action in ("extinguish", "douse") and (f["state"].get("burning") or is_burning(f)):
            inter = {"who": ["pc", "npc", "monster"], "reach_ft": 5, "action": "action", "on_success": [{"op": "extinguish"}], "on_fail": [], "text": "put it out"}
        else:
            raise FeatError(f"{label_of(f)} has no action {action!r}; try: {', '.join(actions_of(f)) or '(none)'}")
    ctx.target_cell = to.upper() if to else None
    if actor["side"] != "party" and "monster" not in inter["who"] and "npc" not in inter["who"]:
        raise FeatError(f"{label_of(f)}: {action} is not something a creature like this can do")
    if actor["side"] == "party" and "pc" not in inter["who"]:
        raise FeatError(f"{label_of(f)}: {action} is not open to PCs")
    reach = inter.get("reach_ft", 5)
    d = _actor_dist(f, actor)
    if d > reach:
        raise FeatError(f"{actor['name']} is {d} ft from the {label_of(f)}; needs to be within {reach} ft")
    rm = inter.get("requires_mode")
    if rm and f["state"].get("mode") not in rm:
        raise FeatError(f"the {label_of(f)} is {f['state'].get('mode')}; {action} works when it is {' or '.join(rm)}")
    for k, v in (inter.get("requires_state") or {}).items():
        if f["state"].get(k) != v:
            raise FeatError(f"the {label_of(f)} is not {k}={v}")
    if f["state"].get("burning") and action not in ("douse", "extinguish"):
        ctx.say(f"(the {label_of(f)} is burning)")
    ok, total, dc = True, None, None
    chk = inter.get("check")
    if chk:
        dc = chk["dc"]
        if isinstance(dc, str):
            dc = (p.get(dc) or {}).get(f["state"].get("mode")) or table("materials").get(dc, {}).get(f["state"].get("mode")) or 12
        # preflight so a PC in player-dice mode is asked BEFORE anything is rolled or changed
        ok, total = ctx.check(actor, chk["ability"], dc, skill=chk.get("skill"), reason=f"{action} {label_of(f)}")
        ctx.fact("FEATURE_CHECK", actor=actor["id"], feature=f["id"], action=action, total=total, dc_dm_only=dc, success=ok)
    ops = inter["on_success"] if ok else inter["on_fail"]
    _prescan(ctx, ops, f, actor)
    ctx.say(f"{actor['name']} tries to {inter.get('text', action)}" + (f": {'success' if ok else 'fails'}." if chk else "."))
    run_ops(ctx, ops, f, actor)
    ctx.fact("FEATURE_USED", actor=actor["id"], feature=f["id"], action=action, success=ok, economy=inter.get("action"))
    sync_terrain(enc)
    return {"success": ok, "feature": f["id"], "action": action, "economy": inter.get("action")}


def _prescan(ctx, ops, f, actor):
    """Ask for every PC save the chosen ops will need BEFORE any die is rolled (so a retry never re-rolls engine dice)."""
    need, seen = [], set()
    for op in ops:
        area, save = None, None
        if op["op"] == "damage" and op.get("save"):
            area, save = op["area"], op["save"]
        elif op["op"] == "condition_area":
            area, save = op["area"], op["save"]
        elif op["op"] == "chandelier_drop":
            area, save = "drop", {"ability": "dex", "dc": 13}
        elif op["op"] == "topple":
            area, save = "self_cell", op["save"]
        if area:
            try:
                cells = area_cells(ctx, area, f, actor)
            except FeatError:
                continue
            for c in ctx.in_cells(cells):
                if ctx.player_rolled(c) and c["id"] not in ctx.save_d20 and c["id"] not in seen:
                    seen.add(c["id"])
                    need.append({"who": c["id"], "kind": "save", "ability": save["ability"], "dc_dm_only": save["dc"], "reason": label_of(f)})
    if need:
        raise NeedsRoll(need)


# ------------------------------------------------------------------ ship / sea
def sea_tick(ctx, roll=None, tilt=None):
    """Rolling-sea table, once per round on a ship (enc board_meta.ship). The engine rolls d6 (and a d4 tilt); a PC in player dice mode supplies his Dex save d20."""
    m = meta(ctx.enc)
    if not m.get("ship"):
        raise FeatError("not a ship board (board_meta.ship is false)")
    tab = table("rolling_sea")
    state = tab["states"][m.get("sea", "moderate")]
    d = roll if roll is not None else ctx.r.roll("1d6", who="board", context=f"rolling sea ({m.get('sea')})")["total"]
    res = "steady"
    for k, v in state["rolls"].items():
        lo, _, hi = k.partition("-")
        if int(lo) <= d <= int(hi or lo):
            res = v
    tl = tilt if tilt is not None else ctx.r.roll("1d4", who="board", context="sea tilt")["total"] if res in ("heavy_lurch", "wave") else tilt
    ctx.fact("ROLLING_SEA", d6=d, result=res, tilt=tab["tilt"].get(str(tl)) if tl else None, sea=m.get("sea"))
    ctx.say(tab["results"][res])
    dc = state["dc"] + (2 if res == "wave" else 0)
    if res in ("lurch", "heavy_lurch", "wave"):
        ability = "str" if res == "wave" else "dex"
        victims = []
        for c in ctx.live():
            g = ground(ctx.enc, c["pos"])
            if g["deep"] or g["shallow"] or c.get("size") in ("Large", "Huge", "Gargantuan") or "prone" in (c.get("conditions") or {}):
                continue
            victims.append(c)
        braced_t = {"rail", "mast", "rigging", "rope_line", "wheel"}

        def is_braced(c):
            return any(h["type"] in braced_t for n in ring([c["pos"]]) + [c["pos"]] for h in at(ctx.enc, n))
        need = [{"who": c["id"], "kind": "save", "ability": ability, "dc_dm_only": dc, "reason": "the deck heaves", "advantage": is_braced(c), "reuse": {"sea_roll": d, "tilt": tl}}
                for c in victims if ctx.player_rolled(c) and c["id"] not in ctx.save_d20]
        if need:
            raise NeedsRoll(need)
        for c in victims:
            if ctx.rules is not None and is_braced(c) and not ctx.player_rolled(c):
                res_s = ctx.rules.save(c, ability, dc, adv=True, reason="the deck heaves (braced: Advantage)")
                ctx.facts += res_s.get("facts", [])
                ok = bool(res_s["success"])
            else:
                ok = ctx.save(c, ability, dc, "the deck heaves")
            if not ok:
                ctx.condition(c, "prone", "the deck heaves")
                ctx.say(f"{c['name']} is thrown to the planks.")
        if res == "wave":
            for f in list(feats(ctx.enc)):
                if is_burning(f) and f["type"] != "fire":
                    f["state"]["burning"] = 0
                elif f["type"] == "fire":
                    remove_feature(ctx.enc, f)
    if res in ("heavy_lurch", "wave") and tl:
        vec = tab["tilt_vec"][str(tl)]
        step = 2 if res == "wave" else 1
        for f in list(feats(ctx.enc)):
            p = props(f)
            if p.get("movable") and not (f["state"].get("lashed")) and not p["movable"].get("heavy") and f["type"] not in ("cannon", "ballista"):
                dest = [_cell_add(c, vec[0] * step, vec[1] * step) for c in f["cells"]]
                if None in dest:
                    continue
                gs = [ground(ctx.enc, c) for c in dest]
                if any(g["blocks_move"] or g["forced_stop"] for g in gs):
                    continue
                f["cells"] = dest
                if all(g["deep"] for g in gs):
                    ctx.fact("OBJECT_LOST", feature=f["id"], at=dest[0])
                    remove_feature(ctx.enc, f)
                else:
                    ctx.fact("OBJECT_SLID", feature=f["id"], to=dest)
    sync_terrain(ctx.enc)
    return {"d6": d, "result": res, "tilt": tl}


# ------------------------------------------------------------------ positioning helpers
def flanking(enc, rules, attacker_id, target_id):
    """2024 has no flanking. Adopted only when table_settings has flanking=on; then True if an ally of the attacker is on the opposite side of the target."""
    try:
        import dice
        with open(os.path.join(dice.data_dir(), "table_settings.json")) as fh:
            st = json.load(fh)
    except Exception:
        st = {}
    adopted = str(st.get("flanking", "off")).lower() in ("on", "true", "1", "yes")
    if not adopted:
        return {"adopted": False, "flanking": False, "note": "2024 rules have no flanking; set table_settings flanking=on to adopt it"}
    a, t = enc["combatants"][attacker_id], enc["combatants"][target_id]
    (tc, tr), (ac, ar) = grid.parse(t["pos"]), grid.parse(a["pos"])
    opp = grid.label(2 * tc - ac, 2 * tr - ar) if grid.in_bounds(2 * tc - ac, 2 * tr - ar) else None
    ally = next((c for c in enc["combatants"].values() if c.get("pos") == opp and c["side"] == a["side"] and not c.get("dead") and c["id"] != a["id"]), None)
    return {"adopted": True, "flanking": bool(ally), "ally": ally["id"] if ally else None}


def position_report(enc, rules, a_id, b_id):
    """Everything about A attacking B: distance, reach, cover (grid terrain + features + creatures), line of sight, obscurement, light on the target, elevation, flank."""
    import board
    a, b = enc["combatants"][a_id], enc["combatants"][b_id]
    s = sight(enc, a["pos"], b["pos"], rules, ignore=(a_id, b_id), a_elev=a.get("board_elev"), b_elev=b.get("board_elev"))
    rc = board.range_check(enc, rules, a_id, b_id) if rules is not None else {}
    return {**s, "distance_ft": rc.get("distance_ft"), "in_reach": rc.get("in_reach"), "reach_ft": rc.get("reach_ft"), "target_light": light_at(enc, b["pos"]),
            "attacker_light": light_at(enc, a["pos"]), "flank": flanking(enc, rules, a_id, b_id)}


# ------------------------------------------------------------------ rendering and narrator summary
def _pri(f):
    p = props(f)
    return (5 if is_burning(f) else 0) + p.get("pri", 1)


def cell_symbols(enc, dm=False):
    """{cell: (sym, feature)} winning (highest pri) visible feature per cell, skipping symbol-less zones and walls (walls render from terrain)."""
    out = {}
    for f in feats(enc):
        if f.get("hidden") and not dm:
            continue
        p = props(f)
        if p.get("sym_hidden") and not is_burning(f):
            continue
        sym = "^" if is_burning(f) else p.get("sym", "*")
        for c in f["cells"]:
            if c not in out or _pri(f) > _pri(out[c][1]):
                out[c] = (sym, f)
    return out


LEGEND_SHORT = {"#": "wall", "+": "door", "W": "window", "a": "arrow slit", "H": "hearth", "*": "chandelier", "b": "barrel", "o": "oil cask", "^": "fire", "~": "deep water", ",": "shallows",
                "T": "table", "-": "bench", "c": "crate", "O": "pillar", "S": "statue", "A": "altar", "&": "brazier", "=": "rail/bridge/pier", "M": "mast", "r": "rigging", "K": "cannon",
                "V": "ballista", "U": "wheel", "h": "hatch/hay", "p": "plank", "i": "piling", "L": "lamp/ledge", "v": "pit", ";": "rubble", "w": "web", "y": "sample_ables", "%": "smoke/fog", "x": "wreck",
                ">": "stairs", "t": "trapdoor/long table", "P": "platform", "Y": "balcony", "X": "portcullis", "Q": "cart", "d": "driftwood", "B": "boulder", "R": "reef/rafters", "C": "cliff", "!": "banner/torch",
                "j": "rope", "u": "mud", "_": "ice", "|": "stalagmite", "n": "bier", "g": "glyph", "'": "grass/open door", "/": "slope/broken door"}


def build_model(enc, rules=None, dm=False):
    import board
    model = board.snapshot(enc, rules, dm=dm)
    syms = cell_symbols(enc, dm)
    objs = dict(model["objects"])
    for cell, (sym, f) in syms.items():
        if sym == "#":
            continue
        objs[cell] = {"sym": sym, "name": label_of(f)}
    model["objects"] = objs
    return model


def _region(enc, model):
    pts = [grid.parse(c) for c in list(model["objects"]) + list((enc.get("terrain") or {}).keys())]
    pts += [grid.parse(c) for e in model["entities"] for c in e["cells"]]
    if not pts:
        return (0, 0, grid.COLS - 1, grid.ROWS - 1)
    cs, rs = [p[0] for p in pts], [p[1] for p in pts]
    return (max(0, min(cs)), max(0, min(rs)), min(grid.COLS - 1, max(cs)), min(grid.ROWS - 1, max(rs)))


def render_text(enc, rules=None, level="lite", dm=False, region=None):
    """Text board with the feature layer (symbols + legend of what is actually on the map). This is the ONLY drawing function: a rendered map replaces it."""
    import board
    model = build_model(enc, rules, dm)
    txt = board.render_text(model, level, None, region or _region(enc, model))
    lines = txt.split("\n")
    lines = [ln for ln in lines if not ln.startswith("# wall")]
    present = {}
    for cell, o in model["objects"].items():
        present.setdefault(o["sym"], set()).add(o["name"])
    if any(v.get("type") == "wall" for v in (enc.get("terrain") or {}).values()):
        present.setdefault("#", set()).add("wall")
    if any(v.get("type") == "difficult" for v in (enc.get("terrain") or {}).values()):
        present.setdefault("difficult", set())
    leg = "  ".join(f"{s} {sorted(n)[0] if len(n) == 1 else '/'.join(sorted(n)[:3])}" for s, n in sorted(present.items()) if s != "difficult")
    lines.append("LEGEND " + leg)
    return "\n".join(lines)


_MODE_PUBLIC = {"locked": "shut", "barred": "shut"}


def narrator_summary(enc, rules=None, dm=False):
    """'What the characters can see': visible features by name, place, and state. No DCs, no HP, no hidden traps, no oil-cask contents (dm=True adds the secrets)."""
    out = []
    vis = [f for f in feats(enc) if dm or not f.get("hidden")]
    groups = {}
    for f in vis:
        p = props(f)
        if p.get("kind") == "marker":
            continue
        mode = f["state"].get("mode")
        mode_s = mode if dm else _MODE_PUBLIC.get(mode, mode)
        nm = (p.get("desc_public") if not dm and p.get("desc_public") else label_of(f) if (dm or mode not in _MODE_PUBLIC) else (f.get("name") or lib()[f["type"]]["name"]))
        bits = [nm] + ([f"({mode_s})"] if mode_s and mode_s not in ("upright", "lit") else ["(lit)"] if mode_s == "lit" else [])
        if is_burning(f) and f["type"] != "fire":
            bits.append("(burning)")
        cells = f["cells"]
        loc = cells[0] if len(cells) == 1 else f"{cells[0]}-{cells[-1]}" if len(cells) > 2 else ",".join(cells)
        line = " ".join(bits) + f" at {loc}"
        if dm:
            line += f" [{f['id']}" + (f" hp {f['state'].get('hp')}/{f['state'].get('hp_max')}" if f["state"].get("hp") is not None else "") + (" HIDDEN" if f.get("hidden") else "") + "]"
            if p.get("dm_text"):
                line += " DM: " + p["dm_text"]
        groups.setdefault(p.get("kind", "object"), []).append(line)
    order = [("architecture", "Structure"), ("object", "Objects"), ("ship", "Ship"), ("terrain", "Ground"), ("hazard", "Dangers"), ("zone", "Air and light")]
    for k, title in order:
        if groups.get(k):
            out.append(f"{title}: " + "; ".join(groups[k]))
    fires = burning_cells(enc)
    if fires:
        out.append("On fire: " + ", ".join(fires[:12]))
    out.append(f"Light: {enc.get('lighting', 'bright')} ambient")
    m = meta(enc)
    if m.get("ship"):
        out.append(f"Sea: {m.get('sea', 'moderate')}; the deck {'is steady' if m.get('sea') == 'calm' else 'rolls underfoot'}")
    return out


# ------------------------------------------------------------------ attack a feature (resolve-attack hook, FB-33)
def attack_feature(ctx, attacker, f, attack=None, d20=None, dmg=None, adv=False, dis=False):
    """An attack roll against an object on the board (door, barrel, chandelier rope...): d20 + the attack bonus vs the feature's AC; on a hit the damage
    goes through damage_feature (materials, immunities, thresholds). A PC in PLAYER dice mode must supply d20 (and dmg faces on a hit) or NeedsRoll is
    raised before any die is rolled. Engine / NPC / monster attackers roll on the logged CSPRNG."""
    p = props(f)
    if f["state"].get("hp") is None or p.get("ac") is None:
        return {"ok": False, "why": "that feature cannot be attacked (no AC / hit points)"}
    atks = [a for a in attacker.get("attacks", []) if a.get("kind", "attack") == "attack"]
    atk = next((a for a in atks if attack and a["name"].lower() == str(attack).lower()), atks[0] if atks else None)
    if atk is None:
        return {"ok": False, "why": f"{attacker['name']} has no attack to use"}
    player = ctx.player_rolled(attacker)
    if player and not d20:
        raise NeedsRoll([{"who": attacker["id"], "kind": "attack", "attack": atk["name"], "target": f["id"], "ac_dm_only": p["ac"]}])
    who = attacker["id"]
    ad = "adv" if adv and not dis else "dis" if dis and not adv else None
    if d20:                                            # supplied faces are honoured unless the PC is in NO-DICE MODE (Roller.player_roll ignores them then)
        r = ctx.r.player_roll("1d20", [int(x) for x in d20[:2 if ad else 1]], who=who, context=f"attack vs {label_of(f)}", adv=ad)
    else:
        r = ctx.r.roll("1d20", who=who, context=f"attack vs {label_of(f)}", adv=ad)
    nat = r.get("natural") or r["total"]
    total = r["total"] + atk["bonus"]
    hit = nat == 20 or (nat != 1 and total >= p["ac"])
    crit = nat == 20
    ctx.fact("board_attack", attacker=who, feature=f["id"], natural=nat, total=total, hit=hit, crit=crit)
    ctx.say(f"{attacker['name']} attacks the {label_of(f)}: {total} ({'natural 20' if crit else 'hit' if hit else 'miss'}).")
    if not hit:
        return {"ok": True, "hit": False, "natural": nat}
    applied, destroyed = 0, False
    parts = atk.get("damage") or []
    need_dmg = player and not dmg
    if need_dmg:
        raise NeedsRoll([{"who": who, "kind": "damage", "dice": [x["dice"] for x in parts], "crit": crit, "target": f["id"]}])
    dvals = list(dmg or [])
    for part in parts:
        expr = part["dice"]
        if dvals or (player and dmg):
            k = sum(int(m or 1) for m in re.findall(r"(\d*)d\d+", expr)) * (2 if crit else 1)
            vals, dvals = dvals[:k], dvals[k:]
            rr = ctx.r.player_roll(expr, vals, who=who, context=f"damage vs {label_of(f)}", crit=crit)
        else:
            rr = ctx.r.roll(expr, who=who, context=f"damage vs {label_of(f)}", crit=crit)
        res = damage_feature(ctx, f, rr["total"], part.get("type", "bludgeoning"), source="attack", crit=crit)
        applied += res.get("applied", 0) or 0
        destroyed = destroyed or bool(res.get("destroyed"))
        if destroyed:
            break
    return {"ok": True, "hit": True, "crit": crit, "applied": applied, "destroyed": destroyed}


# ------------------------------------------------------------------ CLI runner
def _strip(o, dm):
    if dm:
        return o
    if isinstance(o, dict):
        return {k: _strip(v, dm) for k, v in o.items() if not str(k).endswith("_dm_only")}
    if isinstance(o, list):
        return [_strip(x, dm) for x in o]
    return o


def _parse_pairs(s):
    out = {}
    for part in (s or "").split(","):
        if part.strip():
            k, v = part.split("=")
            out[k.strip()] = int(v)
    return out


def build_parser():
    import argparse
    p = argparse.ArgumentParser(prog="boardfeat.py", description="FB-29 board feature layer (standalone runner)")
    p.add_argument("--seed", type=int)
    p.add_argument("--dm", action="store_true", help="show DM-only details (DCs, HP, hidden features)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("feature-add"); s.add_argument("type"); s.add_argument("cells", help="A1 or A1,A2"); s.add_argument("--mode"); s.add_argument("--hidden", action="store_true"); s.add_argument("--name")
    s = sub.add_parser("feature-show"); s.add_argument("--map", action="store_true"); s.add_argument("--display", default="lite"); s.add_argument("--types", action="store_true"); s.add_argument("--cell")
    s = sub.add_parser("feature-use"); s.add_argument("actor"); s.add_argument("feature"); s.add_argument("action"); s.add_argument("--d20", type=int); s.add_argument("--save-d20", help="id=N,id=N"); s.add_argument("--to")
    s = sub.add_parser("feature-damage"); s.add_argument("feature"); s.add_argument("amount", type=int); s.add_argument("--type", default="bludgeoning")
    s = sub.add_parser("feature-set"); s.add_argument("feature"); s.add_argument("--mode"); s.add_argument("--remove", action="store_true"); s.add_argument("--reveal", action="store_true"); s.add_argument("--hp", type=int)
    s = sub.add_parser("board-fire-tick"); s.add_argument("--wind", action="store_true"); s.add_argument("--save-d20")
    s = sub.add_parser("board-sea-tick"); s.add_argument("--sea"); s.add_argument("--save-d20"); s.add_argument("--sea-roll", type=int); s.add_argument("--tilt", type=int)
    s = sub.add_parser("feature-cover"); s.add_argument("attacker"); s.add_argument("target")
    s = sub.add_parser("feature-push"); s.add_argument("target"); s.add_argument("ft", type=int); s.add_argument("--from", dest="from_cell"); s.add_argument("--dir", help="dx,dy"); s.add_argument("--through", default=""); s.add_argument("--save-d20")
    s = sub.add_parser("feature-enter"); s.add_argument("actor"); s.add_argument("cell"); s.add_argument("--dash", action="store_true"); s.add_argument("--save-d20")
    s = sub.add_parser("feature-light"); s.add_argument("cell")
    s = sub.add_parser("boardmap"); s.add_argument("what", nargs="+", help="template name or free text, e.g. 'tavern with extra barrel and oil cask'"); s.add_argument("--origin", default="A1"); s.add_argument("--seed-layout", type=int); s.add_argument("--replace", action="store_true")
    s = sub.add_parser("feature-templates")
    return p


def main(argv=None):
    import dice, state as S, rules as R
    a = build_parser().parse_args(argv)
    store = S.Store()
    S.Store.label = a.cmd
    seed = a.seed if a.seed is not None else (int(os.environ["DND_ENGINE_SEED"]) if os.environ.get("DND_ENGINE_SEED") else None)
    roller = dice.Roller(seed=seed)
    try:
        import eventlog
        eventlog.attach(store.events())
    except Exception:
        eventlog = None
    out = {"ok": True, "command": a.cmd, "facts": []}
    try:
        readonly = a.cmd in ("feature-show", "feature-cover", "feature-light", "feature-templates")
        if readonly:
            st = store.load()
            out.update(_run(a, st, roller, R))
        else:
            with store.mutate() as st:
                try:
                    out.update(_run(a, st, roller, R))
                except NeedsRoll:
                    raise
    except NeedsRoll as e:
        out = {"ok": True, "command": a.cmd, "needs_roll": e.items, "summary": "A player roll is needed first; nothing has changed. Re-run with the d20 values.", "facts": []}
    except (FeatError, ValueError, KeyError, dice.DiceError, R.RulesError) as e:
        out = {"ok": False, "command": a.cmd, "error": str(e), "summary": f"ERROR: {e}", "facts": []}
    finally:
        try:
            eventlog.detach()
        except Exception:
            pass
    print(json.dumps(_strip(out, a.dm), ensure_ascii=False))
    return 0 if out.get("ok") else 2


def _run(a, st, roller, R):
    import boardmap
    enc = st.get("encounter")
    if a.cmd == "feature-templates":
        return {"summary": "templates: " + ", ".join(boardmap.template_names()), "templates": boardmap.template_names()}
    if not enc:
        raise FeatError("no encounter: run `new-encounter` first")
    rules = R.Rules(st, roller)
    ctx = Ctx(enc, roller, rules, d20=getattr(a, "d20", None), save_d20=_parse_pairs(getattr(a, "save_d20", None)), dm=a.dm)
    ctx.target_cell = None
    if a.cmd == "feature-add":
        cells = [c.strip() for c in a.cells.split(",") if c.strip()]
        f = add_feature(enc, a.type, cells, mode=a.mode, hidden=a.hidden or None, name=a.name)
        return {"summary": f"added {label_of(f)} {f['id']} at {','.join(cells)}", "feature": f["id"]}
    if a.cmd == "feature-show":
        if a.types:
            return {"summary": "types: " + ", ".join(sorted(lib())), "types": sorted(lib())}
        if a.cell:
            g = ground(enc, a.cell.upper())
            return {"summary": f"{a.cell}: " + ("; ".join(label_of(f) for f in g["features"] if a.dm or not f.get("hidden")) or "nothing special") + f"; light {light_at(enc, a.cell.upper())}",
                    "ground": {k: v for k, v in g.items() if k != "features"}}
        text = render_text(enc, rules, a.display, a.dm) if a.map or True else ""
        lines = narrator_summary(enc, rules, a.dm)
        return {"summary": text + "\n" + "\n".join(lines), "visible": lines}
    if a.cmd == "feature-use":
        r = use(ctx, a.actor, a.feature, a.action, to=a.to)
        return {"summary": " ".join(ctx.lines), "facts": ctx.facts, **r}
    if a.cmd == "feature-damage":
        f = find(enc, a.feature)
        r = damage_feature(ctx, f, a.amount, a.type)
        sync_terrain(enc)
        return {"summary": " ".join(ctx.lines) or json.dumps(r), "facts": ctx.facts, **r}
    if a.cmd == "feature-set":
        f = find(enc, a.feature)
        if a.remove:
            remove_feature(enc, f)
        if a.mode:
            f["state"]["mode"] = a.mode
        if a.reveal:
            f["hidden"] = False
        if a.hp is not None:
            f["state"]["hp"] = a.hp
        sync_terrain(enc)
        return {"summary": f"{f['id']} updated"}
    if a.cmd == "board-fire-tick":
        r = fire_tick(ctx, wind=a.wind)
        return {"summary": " ".join(ctx.lines) or f"fire tick: {len(r['spread'])} spread rolls", "facts": ctx.facts, "fire": r}
    if a.cmd == "board-sea-tick":
        if a.sea:
            meta(enc)["sea"] = a.sea
        r = sea_tick(ctx, roll=a.sea_roll, tilt=a.tilt)
        return {"summary": " ".join(ctx.lines), "facts": ctx.facts, "sea": r}
    if a.cmd == "feature-cover":
        r = position_report(enc, rules, rules.c(a.attacker)["id"], rules.c(a.target)["id"])
        return {"summary": f"cover {r['cover'] or 'none'}; line of sight {'clear' if r['los'] else 'BLOCKED'}; target obscured {r['obscured'] or 'no'}; target light {r['target_light']}; distance {r['distance_ft']} ft", "report": r}
    if a.cmd == "feature-push":
        c = rules.c(a.target)
        d = tuple(int(x) for x in a.dir.split(",")) if a.dir else None
        r = forced_move(ctx, c, a.ft, from_cell=a.from_cell, direction=d, through=[x for x in a.through.split(",") if x])
        return {"summary": " ".join(ctx.lines), "facts": ctx.facts, **r}
    if a.cmd == "feature-enter":
        c = rules.c(a.actor)
        prev = c["pos"]
        c["pos"] = a.cell.upper()
        enter_cell(ctx, c, c["pos"], dash=a.dash, prev=prev)
        return {"summary": " ".join(ctx.lines) or f"{c['name']} enters {c['pos']}", "facts": ctx.facts}
    if a.cmd == "feature-light":
        return {"summary": f"{a.cell.upper()}: {light_at(enc, a.cell.upper())}"}
    if a.cmd == "boardmap":
        r = boardmap.build(enc, " ".join(a.what), origin=a.origin, seed=a.seed_layout, replace=a.replace)
        return {"summary": f"built {r['template']} at {a.origin}: {r['features']} features, {r['walls']} wall cells" + ("; added " + ", ".join(r["extras"]) if r["extras"] else ""), **r}
    raise FeatError(f"unknown command {a.cmd}")


if __name__ == "__main__":
    sys.exit(main())
