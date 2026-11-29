#!/usr/bin/env python3.11
"""mapingest.py (FB-30): map image -> grid description ("dnd-map/1" JSON) with a human-checkable step at every stage.

STAGES (each prints something a human or agent can verify):
  prep      IMAGE            normalise (HEIC via sips, crop, rotate, autocontrast) -> data/maps/<id>/source.png
  detect    IMAGE            find a PRINTED grid (cell size + origin + confidence) from edge periodicity (numpy only)
  new       --id ID IMAGE    skeleton map JSON (grid block from --cell-px/--origin or detect) -> data/maps/<id>.json
  overlay   MAP.json         draw the proposed grid + cell labels over the image  (look at it!)
  validate  MAP.json         flag impossible output: door not on a wall, unreachable rooms, overlapping footprints, bad labels...
  selfcheck MAP.json         validate + overlay + grid/edge alignment score (writes <id>/selfcheck_overlay.png)
  fit-grid  IMAGE [--corners tl,tr,br,bl] [--cell-px N] [--out DIR]  (FB-32) robust lattice fit of a PHOTO'd grid: error ratio + verdict + remapped PNG + overlay
  from-pack PACK.json        convert a pack's map block (30x16 terrain + areas) into a dnd-map/1 file
  schema                     print the schema reference

The SEMANTIC pass (rooms, doors, pillars, water...) is done by a Claude agent LOOKING at the image (Read tool on an image is allowed) and
filling the JSON by hand. Software only supplies scaffolding. Private, local only: nothing is uploaded; maps never leave data/maps/.

SCHEMA dnd-map/1 (all cell specs are labels in the engine grid A1..AD16; "C3..L12" is a rectangle; lists mix both):
{
  "schema": "dnd-map/1", "id": "demo_camp", "title": "...", "cols": 30, "rows": 16, "feet_per_cell": 5,
  "image": {"file": "demo_camp/source.png", "cell_px": 200, "origin_px": [0, 0], "size_px": [6000, 3200]},   # optional
  "light": {"default": "bright|dim|dark"},                      # sight radius for fog: bright 24 cells, dim 12, dark 2
  "cells": [ {"at": "C3..L12", "terrain": "floor|wall|difficult|water|pit|stairs|hazard|cover_half|cover_three_quarters"} ],   # later wins
  "areas": { "hearth_room": {"label": "Hearth room", "cells": "N4..U11", "aliases": ["hearth hall"], "visibility": "player|dm",
                              "light": "dim", "note": "DM text, never rendered to players"} },
  "features": [ {"id": "pillar_1", "kind": "pillar", "label": "Pillar", "at": "P6", "aliases": [], "visibility": "player|dm",
                 "blocks": true, "cover": "three_quarters", "blocks_sight": false, "door": {"state": "closed|open|locked", "secret": false}} ],
  "start": {"cells": ["D8"]}, "start_explored": ["courtyard"],   # areas players already know (fog)
  "notes": "free text (DM only)"
}
visibility "dm" = hidden from every player-facing file until revealed (boardrender --reveal ID). DM view always shows all.
"""
import argparse, json, os, subprocess, sys, tempfile
from collections import deque

import grid

SCHEMA = "dnd-map/1"
ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
MAPS_DIR = os.path.join(ENGINE_DIR, "data", "maps")

TERRAINS = ("floor", "wall", "difficult", "water", "pit", "stairs", "hazard", "cover_half", "cover_three_quarters")
LIGHTS = ("bright", "dim", "dark")
VIS = ("player", "dm")
# kind -> defaults. blocks = impassable for movement; cover = cover granted; sight = blocks line of sight when in the middle of a line
KIND_DEFAULTS = {
    "pillar": dict(blocks=True, cover="three_quarters", sight=False), "statue": dict(blocks=True, cover="three_quarters", sight=False),
    "hearth": dict(blocks=True, cover="half", sight=False), "fire": dict(blocks=False, cover=None, sight=False),
    "chandelier": dict(blocks=False, cover=None, sight=False), "door": dict(blocks=False, cover=None, sight=False, door=True),
    "doorway": dict(blocks=False, cover=None, sight=False, door=True), "secret_door": dict(blocks=False, cover=None, sight=False, door=True),
    "stairs": dict(blocks=False, cover=None, sight=False), "table": dict(blocks=False, cover="half", sight=False),
    "barrel": dict(blocks=True, cover="half", sight=False), "crate": dict(blocks=True, cover="half", sight=False),
    "cask": dict(blocks=True, cover="half", sight=False), "cart": dict(blocks=True, cover="half", sight=False),
    "tree": dict(blocks=True, cover="three_quarters", sight=False), "tent": dict(blocks=False, cover=None, sight=True),
    "bridge": dict(blocks=False, cover=None, sight=False), "cave": dict(blocks=False, cover=None, sight=False),
    "bier": dict(blocks=True, cover="half", sight=False), "altar": dict(blocks=True, cover="half", sight=False),
    "chest": dict(blocks=True, cover="half", sight=False), "bed": dict(blocks=False, cover=None, sight=False),
    "rubble": dict(blocks=False, cover="half", sight=False), "ford": dict(blocks=False, cover=None, sight=False),
    "window": dict(blocks=False, cover=None, sight=False), "exit": dict(blocks=False, cover=None, sight=False), "trap": dict(blocks=False, cover=None, sight=False), "object": dict(blocks=True, cover="half", sight=False),
    # FB-46 underwater kinds
    "kelp": dict(blocks=False, cover="half", sight=False), "current": dict(blocks=False, cover=None, sight=False), "silt": dict(blocks=False, cover=None, sight=False),
    "air_pocket": dict(blocks=False, cover=None, sight=False), "wreck_timber": dict(blocks=False, cover="half", sight=False), "dive_line": dict(blocks=False, cover=None, sight=False),
}
COVER_VALUES = (None, "half", "three_quarters")


# ---------------------------------------------------------------- cell specs
def _rect(a, b):
    (c0, r0), (c1, r1) = grid.parse(a), grid.parse(b)
    return [grid.label(c, r) for r in range(min(r0, r1), max(r0, r1) + 1) for c in range(min(c0, c1), max(c0, c1) + 1)]


def expand(spec):
    """'C3..L12' | 'A1' | 'A1,B2,D4..E5' | list of those -> ordered unique list of labels. Raises ValueError on a bad label."""
    if spec is None:
        return []
    if isinstance(spec, (list, tuple, set)):
        out = []
        for s in spec:
            out += expand(s)
    else:
        out = []
        for part in str(spec).replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if ".." in part:
                a, b = part.split("..", 1)
                out += _rect(a.strip(), b.strip())
            else:
                grid.parse(part)
                out.append(part.upper())
    seen, res = set(), []
    for x in out:
        x = x.upper()
        if x not in seen:
            seen.add(x); res.append(x)
    return res


def compact(cells):
    """labels -> short spec: per-row runs 'C3..L3' (readable, round-trips through expand)."""
    pts = sorted({grid.parse(c) for c in cells}, key=lambda p: (p[1], p[0]))
    runs, i = [], 0
    while i < len(pts):
        j = i
        while j + 1 < len(pts) and pts[j + 1] == (pts[j][0] + 1, pts[j][1]):
            j += 1
        a, b = grid.label(*pts[i]), grid.label(*pts[j])
        runs.append(a if i == j else f"{a}..{b}")
        i = j + 1
    return ",".join(runs)


# ---------------------------------------------------------------- model
class MapModel:
    """Parsed, derived view of a dnd-map/1 dict. Pure; never touches the engine state."""

    def __init__(self, d):
        self.d = d
        self.id = d.get("id", "map")
        self.title = d.get("title", self.id)
        self.cols = min(int(d.get("cols", grid.COLS)), grid.COLS)
        self.rows = min(int(d.get("rows", grid.ROWS)), grid.ROWS)
        self.terrain = {}
        for blk in d.get("cells", []):
            t = blk.get("terrain", "floor")
            for c in expand(blk.get("at")):
                self.terrain[c] = t
        self.areas = {}
        for aid, a in (d.get("areas") or {}).items():
            self.areas[aid] = dict(a, id=aid, cell_list=expand(a.get("cells")), visibility=a.get("visibility", "player"), label=a.get("label", aid))
        self.features = []
        for f in d.get("features", []):
            kd = KIND_DEFAULTS.get(f.get("kind"), KIND_DEFAULTS["object"])
            ff = dict(f)
            ff["cell_list"] = expand(f.get("at"))
            ff["visibility"] = f.get("visibility", "player")
            ff["label"] = f.get("label") or f.get("kind", "object").replace("_", " ").title()
            ff["blocks"] = bool(f["blocks"]) if "blocks" in f else bool(kd["blocks"])
            ff["cover"] = f["cover"] if "cover" in f else kd["cover"]
            ff["blocks_sight"] = bool(f["blocks_sight"]) if "blocks_sight" in f else bool(kd["sight"])
            ff["is_door"] = bool(kd.get("door"))
            if ff["is_door"]:
                dd = ff.setdefault("door", {})
                dd.setdefault("state", "closed")
                dd["secret"] = bool(dd.get("secret") or f.get("kind") == "secret_door")
            self.features.append(ff)
        self.light = (d.get("light") or {}).get("default", "bright")
        self.start_explored = list(d.get("start_explored") or [])
        self.start_cells = expand((d.get("start") or {}).get("cells"))
        self._area_of = {}
        for aid, a in self.areas.items():
            for c in a["cell_list"]:
                self._area_of.setdefault(c, aid)

    # --- queries
    def in_bounds(self, cell):
        c, r = grid.parse(cell)
        return c < self.cols and r < self.rows

    def cells(self):
        return [grid.label(c, r) for r in range(self.rows) for c in range(self.cols)]

    def terrain_at(self, cell):
        return self.terrain.get(cell, "floor")

    def area_of(self, cell):
        return self._area_of.get(cell)

    def features_at(self, cell):
        return [f for f in self.features if cell in f["cell_list"]]

    def is_wall(self, cell):
        return self.terrain_at(cell) == "wall"

    def blocked(self, cell, secret_ok=True):
        """Impassable for movement: wall terrain or a blocking feature (doors never block movement here)."""
        if self.is_wall(cell):
            return True
        return any(f["blocks"] for f in self.features_at(cell))

    def sight_blocked(self, cell):
        if self.is_wall(cell):
            return True
        for f in self.features_at(cell):
            if f["blocks_sight"]:
                return True
            if f["is_door"] and f["door"].get("state", "closed") in ("closed", "locked"):
                return True
        return False

    def engine_terrain(self, include_dm=False):
        """-> engine encounter['terrain'] {label:{'type':...}}: wall, difficult (also water/pit/stairs/hazard), cover_half, cover_three_quarters.
        Cover features add cover; blocking features that give no cover (none by default) become walls. DM-only features included only if include_dm."""
        out = {}
        for c, t in self.terrain.items():
            if t == "wall":
                out[c] = {"type": "wall"}
            elif t in ("difficult", "water", "pit", "hazard"):
                out[c] = {"type": "difficult"}
            elif t in ("cover_half", "cover_three_quarters"):
                out[c] = {"type": t}
        for f in self.features:
            if f["visibility"] == "dm" and not include_dm:
                continue
            if f["cover"] in ("half", "three_quarters"):
                for c in f["cell_list"]:
                    out[c] = {"type": "cover_" + f["cover"] if f["cover"] == "half" else "cover_three_quarters"}
        return out

    def passable_neighbors(self, cell, allow_secret=True):
        c, r = grid.parse(cell)
        for nc, nr in grid.neighbors(c, r):
            if nc < self.cols and nr < self.rows:
                n = grid.label(nc, nr)
                if not self.blocked(n):
                    if not allow_secret and any(f["is_door"] and f["door"].get("secret") for f in self.features_at(n)):
                        continue
                    yield n


def load(path_or_id):
    p = path_or_id
    if not os.path.exists(p):
        p = os.path.join(MAPS_DIR, p if p.endswith(".json") else p + ".json")
    with open(p, encoding="utf8") as fh:
        d = json.load(fh)
    d["_path"] = p
    return d


def load_model(path_or_id):
    return MapModel(load(path_or_id))


# ---------------------------------------------------------------- validator
def validate(d):
    """-> {'errors': [...], 'warnings': [...], 'info': [...]}. Never raises on bad content, reports it."""
    E, W, I = [], [], []
    if d.get("schema") != SCHEMA:
        E.append(f"schema must be {SCHEMA!r}, got {d.get('schema')!r}")
    if int(d.get("cols", 0) or 0) > grid.COLS or int(d.get("rows", 0) or 0) > grid.ROWS:
        E.append(f"map is {d.get('cols')}x{d.get('rows')} but the engine grid is {grid.COLS}x{grid.ROWS} (A1..AD16): crop or split the map")
    try:
        m = MapModel(d)
    except ValueError as ex:
        return {"errors": E + [f"bad cell label: {ex}"], "warnings": W, "info": I}
    except Exception as ex:
        return {"errors": E + [f"malformed map: {type(ex).__name__}: {ex}"], "warnings": W, "info": I}
    allc = set(m.cells())

    def inb(cells, what):
        for c in cells:
            if c not in allc:
                E.append(f"{what}: cell {c} is outside the {m.cols}x{m.rows} map")

    for blk in d.get("cells", []):
        if blk.get("terrain", "floor") not in TERRAINS:
            E.append(f"cells {blk.get('at')}: unknown terrain {blk.get('terrain')!r} (use {', '.join(TERRAINS)})")
    seen_ids = set()
    for aid, a in m.areas.items():
        if a["visibility"] not in VIS:
            E.append(f"area {aid}: visibility must be player|dm")
        if not a["cell_list"]:
            E.append(f"area {aid}: no cells")
        if a.get("light", "bright") not in LIGHTS:
            E.append(f"area {aid}: unknown light {a.get('light')!r}")
        inb(a["cell_list"], f"area {aid}")
    for aid, a in m.areas.items():
        for bid, b in m.areas.items():
            if aid < bid and set(a["cell_list"]) & set(b["cell_list"]):
                n = len(set(a["cell_list"]) & set(b["cell_list"]))
                W.append(f"areas {aid} and {bid} overlap on {n} cell(s): name lookups use the first")
    blockers = {}
    for f in m.features:
        fid = f.get("id") or f["label"]
        if fid in seen_ids:
            E.append(f"duplicate feature id {fid}")
        seen_ids.add(fid)
        if f["visibility"] not in VIS:
            E.append(f"feature {fid}: visibility must be player|dm")
        if f.get("kind") not in KIND_DEFAULTS:
            W.append(f"feature {fid}: unknown kind {f.get('kind')!r} (treated as generic object)")
        if f["cover"] not in COVER_VALUES:
            E.append(f"feature {fid}: cover must be half|three_quarters|null")
        if not f["cell_list"]:
            E.append(f"feature {fid}: no cells")
        inb(f["cell_list"], f"feature {fid}")
        if f.get("area") and f["area"] not in m.areas:
            E.append(f"feature {fid}: area {f['area']!r} does not exist")
        for c in f["cell_list"]:
            if c in allc and f["blocks"]:
                blockers.setdefault(c, []).append(fid)
            if c in allc and not f["is_door"] and m.is_wall(c):
                E.append(f"feature {fid} sits on wall cell {c} (overlapping footprint): move it or repaint the cell")
            a = m.area_of(c)
            if a and m.areas[a]["visibility"] == "dm" and f["visibility"] == "player":
                W.append(f"feature {fid} is player-visible but its cell {c} is in DM-only area {a}")
        if f["is_door"]:
            cells = set(f["cell_list"])
            for c in f["cell_list"]:
                if c not in allc:
                    continue
                if m.is_wall(c):
                    E.append(f"door {fid} at {c} is painted as wall terrain (a door cell must be floor flanked by walls)")
                    continue
                col, row = grid.parse(c)

                def solid(dc, dr):
                    n = (col + dc, row + dr)
                    if not (0 <= n[0] < m.cols and 0 <= n[1] < m.rows):
                        return True
                    lab = grid.label(*n)
                    return m.is_wall(lab) or lab in cells
                if not ((solid(-1, 0) and solid(1, 0)) or (solid(0, -1) and solid(0, 1))):
                    E.append(f"door {fid} at {c} is not on a wall (needs wall on both sides along one axis)")
            if f["door"].get("state") not in ("closed", "open", "locked"):
                E.append(f"door {fid}: state must be closed|open|locked")
    for c, ids in blockers.items():
        if len(ids) > 1:
            E.append(f"overlapping footprints at {c}: {', '.join(ids)}")
    for e in m.start_explored:
        if e not in m.areas:
            E.append(f"start_explored: unknown area {e!r}")
    inb(m.start_cells, "start")
    # reachability (8-neighbour like the engine). Secret doors count only in the second pass.
    starts = [c for c in m.start_cells if c in allc and not m.blocked(c)]
    if not starts:
        for aid in m.start_explored or list(m.areas):
            starts = [c for c in m.areas.get(aid, {}).get("cell_list", []) if c in allc and not m.blocked(c)]
            if starts:
                break
    if not starts:
        W.append("no start cell or open area to test reachability from")
    else:
        def flood(allow_secret):
            seen, q = set(starts[:1]), deque(starts[:1])
            while q:
                cur = q.popleft()
                for n in m.passable_neighbors(cur, allow_secret=allow_secret):
                    if n not in seen:
                        seen.add(n); q.append(n)
            return seen
        full, open_only = flood(True), flood(False)
        for aid, a in m.areas.items():
            open_cells = [c for c in a["cell_list"] if c in allc and not m.blocked(c)]
            if not open_cells:
                continue
            reach = [c for c in open_cells if c in full]
            if not reach:
                E.append(f"area {aid} ({a['label']}) is unreachable from the start: no walkable path (check doors/walls)")
            elif not any(c in open_only for c in open_cells):
                I.append(f"area {aid} ({a['label']}) is reachable only through a secret door")
            elif len(reach) < len(open_cells):
                W.append(f"area {aid} ({a['label']}): {len(open_cells) - len(reach)} of {len(open_cells)} walkable cells are cut off")
        stray = [c for c in allc if c not in full and not m.blocked(c) and m.area_of(c)]
        if stray and not any("unreachable" in e for e in E):
            W.append(f"{len(stray)} walkable area cell(s) cut off from the start, e.g. {sorted(stray)[:4]}")
    if not m.areas:
        W.append("no named areas: players cannot call out places by name")
    I.append(f"{len(m.areas)} areas, {len(m.features)} features, {len(m.terrain)} painted cells, "
             f"{sum(1 for a in m.areas.values() if a['visibility'] == 'dm')} DM-only areas, {sum(1 for f in m.features if f['visibility'] == 'dm')} DM-only features")
    return {"errors": E, "warnings": W, "info": I}


# ---------------------------------------------------------------- image scaffolding
def normalise_path(src, workdir=None):
    """HEIC/HEIF -> PNG via macOS sips; everything else returned unchanged. -> path"""
    ext = os.path.splitext(src)[1].lower()
    if ext in (".heic", ".heif"):
        out = os.path.join(workdir or tempfile.mkdtemp(prefix="mapingest_"), os.path.splitext(os.path.basename(src))[0] + ".png")
        subprocess.run(["sips", "-s", "format", "png", src, "--out", out], check=True, capture_output=True)
        return out
    return src


def open_image(src):
    from PIL import Image, ImageOps
    im = Image.open(normalise_path(src))
    im = ImageOps.exif_transpose(im)
    return im.convert("RGB")


def _period(profile, pmin=8):
    """Dominant period of a 1-D edge profile by FFT autocorrelation. -> (period_px, confidence 0..1, lag_int)"""
    import numpy as np
    p = np.asarray(profile, dtype=float)
    n = len(p)
    if n < pmin * 4:
        return None, 0.0
    k = min(51, max(5, n // 20) | 1)
    p = p - np.convolve(p, np.ones(k) / k, mode="same")
    if p.std() < 1e-9:
        return None, 0.0
    f = np.fft.rfft(p, 2 * n)
    ac = np.fft.irfft(f * np.conj(f))[: n // 2]
    ac = ac / ac[0]
    pmax = min(n // 3, 600)
    if pmax <= pmin + 2:
        return None, 0.0
    # local maxima in range
    cand = [i for i in range(pmin, pmax) if ac[i] >= ac[i - 1] and ac[i] >= ac[i + 1] and ac[i] > 0.05]
    if not cand:
        return None, 0.0
    best = max(cand, key=lambda i: ac[i])
    lag = best
    for div in (6, 5, 4, 3, 2):                   # prefer the fundamental over a multiple
        q = best / div
        if q < pmin:
            continue
        w = [i for i in cand if abs(i - q) <= max(2, q * 0.04)]
        if w:
            j = max(w, key=lambda i: ac[i])
            if ac[j] >= 0.55 * ac[best]:
                lag = j
                break
    conf = float(ac[lag])
    # refine with the largest multiple that still has a clear peak
    est = float(lag)
    for mult in range(2, n // 2 // max(lag, 1) + 1):
        lo, hi = int(mult * est - 0.6 * mult - 2), int(mult * est + 0.6 * mult + 3)
        if hi >= len(ac):
            break
        j = lo + int(np.argmax(ac[lo:hi]))
        if ac[j] < 0.25 * conf:
            break
        est = j / mult
    return est, conf


def _origin(profile, period):
    import numpy as np
    p = np.asarray(profile, dtype=float)
    n = len(p)
    best_o, best_s = 0.0, -1.0
    steps = int(max(1, round(period)) * 4)
    for k in range(steps):
        o = k * period / steps
        idx = np.round(o + np.arange(0, int((n - o) / period)) * period).astype(int)
        idx = idx[idx < n]
        s = p[idx].mean() if len(idx) else -1
        if s > best_s:
            best_s, best_o = s, o
    return best_o + 0.5            # diff index i sits between pixels i and i+1


def detect_grid(src, max_side=2400):
    """Printed-grid detector. Returns dict(ok, cell_px, cell_px_x, cell_px_y, origin_px [x,y], confidence, cols, rows, size_px, note)."""
    import numpy as np
    from PIL import Image
    im = open_image(src) if not hasattr(src, "convert") else src.convert("RGB")
    W, H = im.size
    sc = min(1.0, max_side / max(W, H))
    g = im.convert("L")
    if sc < 1.0:
        g = g.resize((int(W * sc), int(H * sc)), Image.LANCZOS)
    a = np.asarray(g, dtype=float)
    colp = np.abs(np.diff(a, axis=1)).mean(axis=0)
    rowp = np.abs(np.diff(a, axis=0)).mean(axis=1)
    px, cx = _period(colp)
    py, cy = _period(rowp)
    res = {"ok": False, "size_px": [W, H], "confidence": round(min(cx, cy), 3), "conf_x": round(cx, 3), "conf_y": round(cy, 3)}
    if px is None or py is None:
        res["note"] = "no periodic grid found: use --cell-px and --origin (measure one cell on the image)"
        return res
    px, py = px / sc, py / sc
    if abs(px - py) / max(px, py) <= 0.04:
        px = py = (px + py) / 2
    ox = _origin(colp, px * sc) / sc
    oy = _origin(rowp, py * sc) / sc
    ox, oy = ox % px, oy % py
    res.update({"cell_px_x": round(px, 2), "cell_px_y": round(py, 2), "cell_px": round((px + py) / 2, 2), "origin_px": [round(ox, 1), round(oy, 1)],
                "cols": int((W - ox) // px), "rows": int((H - oy) // py)})
    res["ok"] = bool(min(cx, cy) >= 0.12 and abs(px - py) / max(px, py) <= 0.06)
    res["note"] = "printed grid detected: verify with `overlay`" if res["ok"] else "weak/ambiguous periodicity (no printed grid, or non-square): treat as a hint only; measure manually"
    return res


def alignment_score(im, cell_px, origin, cols, rows):
    """Mean edge strength ON the proposed grid lines divided by the mean elsewhere. ~1.0 = no printed grid evidence; >1.5 = lines coincide with printed lines."""
    import numpy as np
    a = np.asarray(im.convert("L"), dtype=float)
    gx = np.abs(np.diff(a, axis=1)).mean(axis=0)
    gy = np.abs(np.diff(a, axis=0)).mean(axis=1)

    def score(prof, o, n):
        idx = {int(round(o + i * cell_px)) - 1 for i in range(n + 1)}
        idx = {i for i in idx if 0 <= i < len(prof)}
        on = np.mean([prof[i] for i in idx]) if idx else 0.0
        near = set()
        for i in idx:
            near.update(range(i - 2, i + 3))
        off = [prof[i] for i in range(len(prof)) if i not in near]
        return on / (np.mean(off) + 1e-9)
    return round(float((score(gx, origin[0], cols) + score(gy, origin[1], rows)) / 2), 3)


def draw_overlay(im, cell_px, origin, cols, rows, model=None, out_max=2400, label_every=None):
    """Grid + labels on the image. If model is given, tint walls/water/etc. and outline areas so semantic mistakes are visible too."""
    from PIL import Image, ImageDraw, ImageFont
    W, H = im.size
    sc = min(1.0, out_max / max(W, H))
    base = im.resize((int(W * sc), int(H * sc))) if sc < 1 else im.copy()
    ov = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    cp = cell_px * sc
    ox, oy = origin[0] * sc, origin[1] * sc
    if model is not None:
        tint = {"wall": (20, 20, 20, 150), "water": (40, 120, 255, 110), "difficult": (200, 140, 40, 90), "pit": (0, 0, 0, 170), "stairs": (200, 200, 60, 100),
                "hazard": (255, 40, 40, 100), "cover_half": (80, 200, 80, 80), "cover_three_quarters": (40, 160, 40, 110)}
        for c, t in model.terrain.items():
            if t in tint and model.in_bounds(c):
                col, row = grid.parse(c)
                d.rectangle([ox + col * cp, oy + row * cp, ox + (col + 1) * cp, oy + (row + 1) * cp], fill=tint[t])
    for i in range(cols + 1):
        x = ox + i * cp
        d.line([(x, oy), (x, oy + rows * cp)], fill=(0, 255, 255, 200), width=1)
    for j in range(rows + 1):
        y = oy + j * cp
        d.line([(ox, y), (ox + cols * cp, y)], fill=(0, 255, 255, 200), width=1)
    try:
        font = ImageFont.load_default(size=max(8, int(cp * 0.28)))
    except TypeError:
        font = ImageFont.load_default()
    every = label_every or (1 if cp >= 26 else 2 if cp >= 14 else 5)
    for r in range(rows):
        for c in range(cols):
            if c % every == 0 and r % every == 0:
                d.text((ox + c * cp + 2, oy + r * cp + 1), grid.label(c, r), fill=(255, 255, 0, 255), font=font, stroke_width=1, stroke_fill=(0, 0, 0, 255))
    if model is not None:
        for aid, a in model.areas.items():
            if a["cell_list"]:
                cs = [grid.parse(x) for x in a["cell_list"]]
                x0, y0 = min(p[0] for p in cs), min(p[1] for p in cs)
                x1, y1 = max(p[0] for p in cs) + 1, max(p[1] for p in cs) + 1
                colr = (255, 60, 60, 255) if a["visibility"] == "dm" else (255, 0, 255, 255)
                d.rectangle([ox + x0 * cp, oy + y0 * cp, ox + x1 * cp, oy + y1 * cp], outline=colr, width=2)
                d.text((ox + x0 * cp + 3, oy + y0 * cp + cp * 0.45), a["label"] + (" [DM]" if a["visibility"] == "dm" else ""), fill=colr, font=font, stroke_width=1, stroke_fill=(0, 0, 0, 255))
        for f in model.features:
            for c in f["cell_list"]:
                col, row = grid.parse(c)
                d.ellipse([ox + col * cp + cp * .3, oy + row * cp + cp * .3, ox + (col + 1) * cp - cp * .3, oy + (row + 1) * cp - cp * .3], outline=(255, 128, 0, 255), width=2)
    return Image.alpha_composite(base.convert("RGBA"), ov).convert("RGB")


# ---------------------------------------------------------------- commands
def map_dir(mid):
    return os.path.join(MAPS_DIR, mid)


def cmd_prep(a):
    from PIL import ImageOps
    im = open_image(a.image)
    if a.rotate:
        im = im.rotate(-a.rotate, expand=True)
    if a.crop:
        x0, y0, x1, y1 = [int(v) for v in a.crop.split(",")]
        im = im.crop((x0, y0, x1, y1))
    if a.autocontrast:
        im = ImageOps.autocontrast(im, cutoff=1)
    if a.max_side and max(im.size) > a.max_side:
        s = a.max_side / max(im.size)
        im = im.resize((int(im.size[0] * s), int(im.size[1] * s)))
    out = a.out or os.path.join(map_dir(a.id), "source.png") if a.id or a.out else None
    if not out:
        print("need --id or --out"); return 2
    os.makedirs(os.path.dirname(out), exist_ok=True)
    im.save(out)
    print(f"prepared {out} {im.size[0]}x{im.size[1]} (local only; nothing uploaded)")
    return 0


def cmd_detect(a):
    r = detect_grid(a.image)
    print(json.dumps(r, indent=1))
    return 0 if r["ok"] else 1


def skeleton(mid, image_path=None, cell_px=None, origin=(0, 0), cols=None, rows=None, title=None, light="bright"):
    d = {"schema": SCHEMA, "id": mid, "title": title or mid, "cols": cols or grid.COLS, "rows": rows or grid.ROWS, "feet_per_cell": 5,
         "light": {"default": light}, "cells": [], "areas": {}, "features": [], "start": {"cells": []}, "start_explored": [],
         "notes": "FILL ME IN: cells (terrain), areas (named, visibility), features (kind, at, visibility). See mapingest.py docstring."}
    if image_path:
        from PIL import Image
        w, h = Image.open(image_path).size
        d["image"] = {"file": os.path.relpath(image_path, MAPS_DIR) if image_path.startswith(MAPS_DIR) else image_path, "cell_px": cell_px, "origin_px": list(origin), "size_px": [w, h]}
    return d


def cmd_new(a):
    src = a.image
    cell, origin, cols, rows = a.cell_px, [float(v) for v in a.origin.split(",")], a.cols, a.rows
    if a.detect or not cell:
        r = detect_grid(src)
        print("detect:", json.dumps(r))
        if r.get("cell_px") and (a.detect or r["ok"]):
            cell, origin = r["cell_px"], r["origin_px"]
            cols, rows = cols or r.get("cols"), rows or r.get("rows")
    if not cell:
        print("no --cell-px and nothing detected: measure one cell on the image and pass --cell-px N [--origin X,Y]"); return 2
    # keep a local normalised copy next to the map
    dest = os.path.join(map_dir(a.id), "source.png")
    os.makedirs(map_dir(a.id), exist_ok=True)
    open_image(src).save(dest)
    from PIL import Image
    w, h = Image.open(dest).size
    cols = min(cols or int((w - origin[0]) // cell), grid.COLS)
    rows = min(rows or int((h - origin[1]) // cell), grid.ROWS)
    d = skeleton(a.id, dest, cell, origin, cols, rows, title=a.title, light=a.light)
    out = os.path.join(MAPS_DIR, a.id + ".json")
    if os.path.exists(out) and not a.force:
        print(f"{out} exists: use --force (a .bak-<date> copy is made first)"); return 2
    if os.path.exists(out):
        import shutil
        shutil.copy2(out, out + ".bak-20261101-fb30")
    with open(out, "w", encoding="utf8") as fh:
        json.dump(d, fh, indent=1)
    print(f"wrote {out}  grid {cols}x{rows} @ {cell}px origin {origin}. NEXT: `overlay {out}` and LOOK at it; then fill areas/features/cells.")
    return 0


def _image_of(d):
    img = (d.get("image") or {})
    f = img.get("file")
    if not f:
        return None
    p = f if os.path.isabs(f) else os.path.join(MAPS_DIR, f)
    return open_image(p) if os.path.exists(p) else None


def cmd_overlay(a):
    d = load(a.map)
    im = _image_of(d)
    if im is None:
        print("map has no usable image: nothing to overlay"); return 2
    m = MapModel(d)
    ig = d["image"]
    out = a.out or os.path.join(map_dir(m.id), "overlay.png")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    draw_overlay(im, ig["cell_px"], ig.get("origin_px", [0, 0]), m.cols, m.rows, model=m if a.semantic else None).save(out)
    print(f"overlay written: {out}  (cyan = proposed grid, yellow = cell labels" + (", tint = terrain, magenta = areas, red = DM-only" if a.semantic else "") + ")")
    return 0


def selfcheck(path_or_dict, out=None):
    """-> dict(report). validate + alignment score + overlay path."""
    d = load(path_or_dict) if not isinstance(path_or_dict, dict) else path_or_dict
    rep = {"validate": validate(d), "overlay": None, "alignment": None, "grid_fits_image": None}
    im = _image_of(d)
    if im is not None:
        ig = d["image"]
        m = MapModel(d)
        o = ig.get("origin_px", [0, 0])
        W, H = im.size
        need_w, need_h = o[0] + m.cols * ig["cell_px"], o[1] + m.rows * ig["cell_px"]
        rep["grid_fits_image"] = need_w <= W + ig["cell_px"] * 0.5 and need_h <= H + ig["cell_px"] * 0.5
        if not rep["grid_fits_image"]:
            rep["validate"]["errors"].append(f"proposed grid ({need_w:.0f}x{need_h:.0f}px) runs off the image ({W}x{H}px): wrong cell size/origin/cols/rows")
        rep["alignment"] = alignment_score(im, ig["cell_px"], o, m.cols, m.rows)
        op = out or os.path.join(map_dir(m.id), "selfcheck_overlay.png")
        os.makedirs(os.path.dirname(op), exist_ok=True)
        draw_overlay(im, ig["cell_px"], o, m.cols, m.rows, model=m).save(op)
        rep["overlay"] = op
    return rep


def cmd_selfcheck(a):
    rep = selfcheck(a.map)
    print(json.dumps(rep, indent=1))
    if rep["alignment"] is not None:
        print("alignment " + ("GOOD: grid lines coincide with printed lines" if rep["alignment"] >= 1.5 else "not informative (<1.5): unprinted grid, or misaligned. LOOK AT THE OVERLAY and compare cell edges with map features"))
    return 1 if rep["validate"]["errors"] else 0


def cmd_validate(a):
    r = validate(load(a.map))
    for k in ("errors", "warnings", "info"):
        for x in r[k]:
            print(f"{k[:-1].upper() if k != 'info' else 'INFO'}: {x}")
    print("OK" if not r["errors"] else f"{len(r['errors'])} error(s)")
    return 1 if r["errors"] else 0


def from_pack(pack_path, mid=None):
    """Pack map block (terrain walls/cover/difficult, areas, rooms) -> dnd-map/1 dict. Positions of pillars/carts/casks are cover cells grouped by room."""
    with open(pack_path, encoding="utf8") as fh:
        pk = json.load(fh)
    mp = pk["map"]
    mid = mid or pk.get("id", "pack_map")
    d = skeleton(mid, title=pk.get("title", mid), light=mp.get("lighting", "bright") if mp.get("lighting") in LIGHTS else "bright")
    groups = {}
    for cell, v in (mp.get("terrain") or {}).items():
        groups.setdefault(v.get("type"), []).append(cell)
    d["cells"] = [{"at": compact(v), "terrain": k} for k, v in groups.items() if k in TERRAINS and v]
    rooms = {}
    for rid, spec in (mp.get("rooms") or {}).items():
        rng = str(spec).split(" ")[0]
        if ".." in rng:
            rooms[rid] = rng
    names = {a.get("name", "").lower(): a for a in (mp.get("areas") or {}).values()}
    area_for = {"courtyard": "gatehouse courtyard", "keep_hall": "keep hall", "cellar": "cellar"}
    for rid, rng in rooms.items():
        pub = names.get(area_for.get(rid, rid), {})
        d["areas"][rid] = {"label": pub.get("name", rid.replace("_", " ").title()), "cells": rng, "aliases": [rid.replace("_", " ")], "visibility": "player", "note": pub.get("note", "")}
    kind_by_room = {"keep_hall": "pillar", "courtyard": "cart", "cellar": "cask"}
    n = 0
    for t in ("cover_half", "cover_three_quarters"):
        for cell in groups.get(t, []):
            room = next((r for r, rng in rooms.items() if cell in expand(rng)), None)
            kind = kind_by_room.get(room, "object")
            n += 1
            d["features"].append({"id": f"{kind}_{n}", "kind": kind, "at": cell, "area": room, "visibility": "player", "cover": "three_quarters" if t.endswith("quarters") else "half"})
        d["cells"] = [b for b in d["cells"] if b["terrain"] != t]
    for eid, e in (mp.get("egress") or {}).items():
        d["features"].append({"id": eid.lower(), "kind": "exit", "label": e.get("name", eid), "at": e["cell"], "visibility": "dm" if e.get("secret") else "player"})
    if "gate_passage" in rooms:
        d["features"].append({"id": "gate", "kind": "doorway", "label": "Gate passage", "at": rooms["gate_passage"], "visibility": "player", "door": {"state": "open"}})
    if "stair" in rooms:
        d["features"].append({"id": "cellar_stairs", "kind": "stairs", "label": "Cellar stairs", "at": rooms["stair"], "visibility": "player", "aliases": ["steps", "wet steps"]})
    ent = list((mp.get("party_entries") or {}).values())
    d["start"] = {"cells": ent[0][:1] if ent else []}
    d["start_explored"] = ["courtyard"] if "courtyard" in d["areas"] else []
    d["notes"] = f"converted from {os.path.basename(pack_path)} (read-only)"
    return d


def cmd_from_pack(a):
    d = from_pack(a.pack, a.id)
    out = a.out or os.path.join(MAPS_DIR, d["id"] + ".json")
    if os.path.exists(out) and not a.force:
        print(f"{out} exists: use --force"); return 2
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf8") as fh:
        json.dump(d, fh, indent=1)
    print(f"wrote {out}")
    return cmd_validate(argparse.Namespace(map=out))


# ---------------------------------------------------------------- FB-32 fit-grid: lowest-loss lattice fit for photographed maps
FIT_SCHEMA = "dnd-grid-fit/1"
PASS_RMS, PASS_MAX = 0.15, 0.30          # cells: FUNCTIONAL if rms < 0.15 and max < 0.30
MARG_RMS, MARG_MAX = 0.25, 0.50          # cells: MARGINAL (usable, check the overlay) below these
MODEL_ORDER = ["poly1", "poly2", "poly3", "spline"]


def _cv():
    import cv2, numpy as np
    return cv2, np


class _Model:
    """x(k) for one axis. poly: coef ascending [a, b, c, ...] so x_k = a + b k + c k^2; spline: cubic B-spline (knots t, coef c)."""
    def __init__(self, name, coef, knots=None):
        self.name, self.coef, self.knots = name, list(map(float, coef)), (None if knots is None else list(map(float, knots)))

    def __call__(self, k):
        _, np = _cv()
        k = np.asarray(k, float)
        if self.name == "spline":
            from scipy.interpolate import BSpline
            return BSpline(np.array(self.knots), np.array(self.coef), 3, extrapolate=True)(k)
        return np.polynomial.polynomial.polyval(k, self.coef)

    def as_dict(self):
        d = {"model": self.name, "coef": self.coef}
        if self.knots is not None:
            d["knots"], d["degree"] = self.knots, 3
        return d


def _fit_model(name, k, x, w):
    _, np = _cv()
    if name == "spline":
        from scipy.interpolate import LSQUnivariateSpline
        n_int = 2
        t = np.linspace(k.min(), k.max(), n_int + 2)[1:-1]
        s = LSQUnivariateSpline(k, x, t, w=np.sqrt(w), k=3)
        tt, cc, _d = s._eval_args
        return _Model("spline", cc, tt)
    d = int(name[-1])
    return _Model(name, np.polynomial.polynomial.polyfit(k, x, d, w=np.sqrt(w)))


def _irls(name, k, x, iters=8):
    """Huber-loss fit by iteratively reweighted least squares (robust to a few bad line positions)."""
    _, np = _cv()
    w = np.ones(len(k))
    m = None
    for _ in range(iters):
        m = _fit_model(name, k, x, w)
        r = np.abs(x - m(k))
        c = 1.345 * (1.4826 * np.median(r) + 0.05)
        w = np.minimum(1.0, c / np.maximum(r, 1e-9))
    return m


def _min_pts(name):
    return {"poly1": 3, "poly2": 5, "poly3": 7, "spline": 10}[name]


def _cv_rms(name, k, x, folds=5):
    _, np = _cv()
    idx = np.arange(len(k))
    res = []
    for f in range(folds):
        te = idx % folds == f
        tr = ~te
        if tr.sum() < _min_pts(name) or not te.any():
            return float("inf")
        try:
            m = _irls(name, k[tr], x[tr])
        except Exception:
            return float("inf")
        res.extend((x[te] - m(k[te])).tolist())
    r = np.array(res)
    return float(np.sqrt(np.mean(r ** 2)))


def _select_model(k, x, which="auto"):
    """Pick the model with the lowest cross-validated residual (simplest wins within 5%). -> (model, {name: cv_rms})"""
    cands = MODEL_ORDER if which == "auto" else [which]
    cvs = {n: _cv_rms(n, k, x) for n in cands if len(k) >= _min_pts(n)}
    if not cvs or all(v == float("inf") for v in cvs.values()):
        n = "poly1" if which == "auto" else which
        return _irls(n, k, x), {n: None}
    best = min(cvs.values())
    pick = next(n for n in cands if n in cvs and cvs[n] <= best * 1.05 + 1e-9)
    return _irls(pick, k, x), {n: (None if v == float("inf") else round(v, 4)) for n, v in cvs.items()}


def _rectify(img, corners, max_side=2400):
    """Perspective-warp the 4 page corners (tl,tr,br,bl in source px) to a rectangle. -> (img, H 3x3, scale)"""
    cv2, np = _cv()
    if corners is None:
        h, w = img.shape[:2]
        s = min(1.0, max_side / max(h, w))
        if s < 1:
            img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        return img, np.diag([s, s, 1.0]), s
    pts = np.array(corners, float).reshape(4, 2)
    tl, tr, br, bl = pts
    W = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))
    H = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
    s = min(1.0, max_side / max(W, H))
    W, H = int(round(W * s)), int(round(H * s))
    dst = np.array([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]], np.float32)
    M = cv2.getPerspectiveTransform(pts.astype(np.float32), dst)
    return cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE), M, s


def _ink(gray, cell=None):
    """Adaptive threshold: dark printed marks -> 255."""
    cv2, _ = _cv()
    h, w = gray.shape
    blk = int(max(15, (cell * 1.5) if cell else min(h, w) // 15)) | 1
    return cv2.adaptiveThreshold(cv2.GaussianBlur(gray, (3, 3), 0), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, blk, 6)


def _line_masks(ink, length):
    """Morphological opening with a long 1-px kernel keeps only long straight-ish strokes. -> (vertical, horizontal)"""
    cv2, _ = _cv()
    L = int(max(9, length))
    v = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, L)))
    h = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (L, 1)))
    return v, h


def _deskew_angle(gray):
    """Rotation (deg) that makes ink row/column profiles sharpest = lines axis-aligned. Search +-8 deg."""
    cv2, np = _cv()
    s = min(1.0, 800 / max(gray.shape))
    g = cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else gray
    ink = _ink(g).astype(np.float32) / 255
    h, w = ink.shape
    c = (w / 2, h / 2)

    def score(a):
        r = cv2.warpAffine(ink, cv2.getRotationMatrix2D(c, a, 1.0), (w, h), flags=cv2.INTER_LINEAR)
        return float(np.var(r.sum(0)) + np.var(r.sum(1)))
    coarse = max(np.arange(-8, 8.01, 0.5), key=score)
    fine = max(np.arange(coarse - 0.5, coarse + 0.51, 0.1), key=score)
    return float(round(fine, 2))


def _fit_period(profile, pmin=6):
    """Fundamental period of a 1-D profile by autocorrelation (lowest strong peak). -> float px or None"""
    _, np = _cv()
    from scipy.signal import find_peaks
    p = np.asarray(profile, float)
    p = p - p.mean()
    if len(p) < 4 * pmin or not p.any():
        return None
    n = 1 << (2 * len(p) - 1).bit_length()
    f = np.fft.rfft(p, n)
    ac = np.fft.irfft(f * np.conj(f))[: len(p) // 2]
    ac = ac / (ac[0] + 1e-9)
    pk, _ = find_peaks(ac, distance=3)
    pk = [i for i in pk if i >= pmin]
    if not pk:
        return None
    top = max(ac[i] for i in pk)
    if top < 0.1:
        return None
    i = next(i for i in pk if ac[i] >= 0.5 * top)
    if 0 < i < len(ac) - 1:
        a, b, c = ac[i - 1], ac[i], ac[i + 1]
        den = a - 2 * b + c
        if den != 0:
            return float(i + 0.5 * (a - c) / den)
    return float(i)


def _peaks(profile, period):
    """1-D peak positions (sub-pixel centroid) of a line-mask profile."""
    _, np = _cv()
    from scipy.signal import find_peaks
    from scipy.ndimage import gaussian_filter1d
    p = np.asarray(profile, float)
    sm = gaussian_filter1d(p, max(1.0, period * 0.03))
    base, hi = np.median(sm), np.percentile(sm, 98)
    if hi <= base:
        return np.array([])
    idx, _ = find_peaks(sm, distance=max(3, int(period * 0.6)), prominence=0.2 * (hi - base), height=base + 0.3 * (hi - base))
    r = max(2, int(period * 0.12))
    out = []
    for i in idx:
        lo, up = max(0, i - r), min(len(p), i + r + 1)
        seg = p[lo:up] - p[lo:up].min()
        out.append(float((np.arange(lo, up) * seg).sum() / seg.sum()) if seg.sum() > 0 else float(i))
    return np.array(out)


def _grow(pos, period):
    """Region-grow consecutive line indices outward from the most regular 6-line seeds, predicting each next line from a
    LOCAL fit (linear near the seed, quadratic once 12+ lines are accepted); tolerates curvature, missing and spurious
    lines. Best of the 4 most regular seeds. Returns (k array, x array) or None."""
    _, np = _cv()
    P = np.polynomial.polynomial
    pos = np.sort(np.asarray(pos, float))
    n = len(pos)
    seeds = []
    for i in range(n - 5):
        d = np.diff(pos[i:i + 6])
        if np.all(np.abs(d / period - 1) < 0.2):
            seeds.append((float(np.std(d)), i))
    if not seeds:
        return None
    best = None
    for _sc, i0 in sorted(seeds)[:4]:
        pts = {k: pos[i0 + k] for k in range(6)}
        used = set(range(i0, i0 + 6))
        for sign in (1, -1):
            k = 5 if sign > 0 else 0
            miss = 0
            while miss <= 6:
                k += sign
                ks = sorted(pts)
                near = (ks[-14:] if sign > 0 else ks[:14])
                kk = np.array(near, float)
                xx = np.array([pts[q] for q in near])
                deg = 2 if len(near) >= 12 else 1
                c = P.polyfit(kk, xx, deg)
                pred = P.polyval(k, c)
                spacing = abs(P.polyval(k, P.polyder(c)))
                cand = [(abs(pos[j] - pred), j) for j in range(n) if j not in used]
                dist, j = min(cand) if cand else (1e9, -1)
                if dist < 0.25 * spacing:
                    pts[k] = pos[j]; used.add(j); miss = 0
                else:
                    miss += 1
        if best is None or len(pts) > len(best):
            best = pts
    ks = np.array(sorted(best), float)
    return ks, np.array([best[int(q)] for q in ks])


def _recover(profile, k, x, period):
    """Second look with a LOWER threshold: faint printed lines missed by the first peak pass, at gaps and beyond both ends,
    predicted from the current fit (poly2, local at the ends). Returns extended (k, x)."""
    _, np = _cv()
    from scipy.ndimage import gaussian_filter1d
    P = np.polynomial.polynomial
    sm = gaussian_filter1d(np.asarray(profile, float), max(1.0, period * 0.03))
    base, hi = np.median(sm), np.percentile(sm, 98)
    floor = base + 0.12 * (hi - base)
    pts = {int(a): float(b) for a, b in zip(k, x)}
    r = max(2, int(period * 0.25))

    def look(pred):
        lo, up = int(round(pred)) - r, int(round(pred)) + r + 1
        if lo < 0 or up > len(sm):
            return None
        j = lo + int(np.argmax(sm[lo:up]))
        return float(j) if sm[j] >= floor and lo < j < up - 1 else None
    for sign in (1, -1):
        kk = max(pts) if sign > 0 else min(pts)
        miss = 0
        while miss <= 2:
            kk += sign
            ks = sorted(pts)
            near = ks[-10:] if sign > 0 else ks[:10]
            c = P.polyfit(np.array(near, float), np.array([pts[q] for q in near]), 2 if len(near) >= 8 else 1)
            j = look(P.polyval(kk, c))
            if j is None:
                miss += 1
            else:
                pts[kk] = j; miss = 0
    # interior gaps
    for kk in range(min(pts), max(pts) + 1):
        if kk not in pts:
            lo_, hi_ = max(q for q in pts if q < kk), min(q for q in pts if q > kk)
            pred = pts[lo_] + (pts[hi_] - pts[lo_]) * (kk - lo_) / (hi_ - lo_)
            j = look(pred)
            if j is not None:
                pts[kk] = j
    ks = np.array(sorted(pts), float)
    return ks, np.array([pts[int(q)] for q in ks])


def _fit_axis(pos, period, which="auto", profile=None):
    """Robust separable-axis fit. Assign integer line indices, fit x_k (Huber IRLS), reassign, repeat; then pick the model by
    cross-validated residual. Returns a dict or None."""
    _, np = _cv()
    g = _grow(pos, period) if len(pos) >= 6 else None
    if g is None:
        return None
    k, x = g
    pos = np.sort(np.asarray(pos, float))
    for _ in range(4):
        m = _irls("poly2" if len(k) >= 8 else "poly1", k, x)
        kg = np.arange(k.min() - 1, k.max() + 2)
        xg = m(kg)
        ka, xa, ra = [], [], []
        thr = 0.2 * period
        for p in pos:
            j = int(np.argmin(np.abs(xg - p)))
            if abs(xg[j] - p) < thr:
                ka.append(kg[j]); xa.append(p); ra.append(abs(xg[j] - p))
        best = {}
        for kk_, xx_, rr_ in zip(ka, xa, ra):
            if kk_ not in best or rr_ < best[kk_][1]:
                best[kk_] = (xx_, rr_)
        k = np.array(sorted(best), float)
        x = np.array([best[q][0] for q in k])
        if len(k) < 4:
            return None
    if profile is not None:
        k, x = _recover(profile, k, x, period)
    k0 = k.min()
    k = k - k0
    model, cvs = _select_model(k, x, which)
    res = x - model(k)
    # one more robust pass: drop gross outliers (> 0.25 period) and refit
    keep = np.abs(res) < 0.25 * period
    if keep.sum() >= 4 and not keep.all():
        k, x = k[keep], x[keep]
        model, cvs = _select_model(k, x, which)
        res = x - model(k)
    kmax = float(k.max())
    spacing = float((model(kmax) - model(0.0)) / max(kmax, 1.0))
    return {"model": model, "k": k, "x": x, "res": res, "k_shift": float(k0), "spacing": spacing, "cv": cvs,
            "n_lines": int(len(k)), "expected": int(kmax) + 1}


def _line_support(mask, model, kmax, other_range, vertical, r):
    """Fraction of samples along each fitted line that have ink within r px (true 2-D check of the separable model)."""
    cv2, np = _cv()
    lo, hi = int(max(0, other_range[0])), int(other_range[1])
    ker = (2 * r + 1, 1) if vertical else (1, 2 * r + 1)
    dil = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_RECT, ker))
    H, W = mask.shape
    hits = tot = 0
    for k in range(int(kmax) + 1):
        c = int(round(float(model(k))))
        if vertical and 0 <= c < W:
            seg = dil[lo:min(hi, H), c]
        elif not vertical and 0 <= c < H:
            seg = dil[c, lo:min(hi, W)]
        else:
            continue
        hits += int((seg > 0).sum()); tot += len(seg)
    return hits / tot if tot else 0.0


def _scale_bar(ink, w, h, bar_ft=5.0):
    """Scale-bar heuristic: long thin solid horizontal stroke, preferring the lowest one on the page. Assumes it spans bar_ft feet."""
    cv2, np = _cv()
    hm = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(15, w // 50), 1)))
    n, _lab, st, _c = cv2.connectedComponentsWithStats(hm)
    cand = []
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        if max(30, w * 0.04) <= bw <= w * 0.25 and bh <= max(8, h * 0.02) and bw / max(bh, 1) >= 8 and area / (bw * bh) >= 0.7:
            m = bh + 3   # free-standing: nearly no ink in the bands just above and below
            band = np.concatenate([ink[max(0, y - m): max(0, y - 1), x: x + bw].ravel(), ink[y + bh + 1: y + bh + m, x: x + bw].ravel()])
            if band.size == 0 or (band > 0).mean() < 0.08:
                cand.append((y, bw))
    if not cand:
        return None
    y, bw = max(cand)
    return float(bw) * 5.0 / bar_ft


def _token_size(gray):
    """Token/pawn heuristic: modal circle diameter from a Hough transform = one medium (5 ft) cell. Low confidence."""
    cv2, np = _cv()
    s = min(1.0, 1000 / max(gray.shape))
    g = cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else gray
    c = cv2.HoughCircles(cv2.medianBlur(g, 5), cv2.HOUGH_GRADIENT, 1.2, 12, param1=120, param2=60, minRadius=6, maxRadius=int(min(g.shape) / 8))
    if c is None or len(c[0]) < 4:
        return None
    d = np.sort(c[0][:, 2] * 2 / s)
    # largest cluster within 15% of its median
    best = max((d[(d > v * 0.85) & (d < v * 1.15)] for v in d), key=len)
    return float(np.median(best)) if len(best) >= 4 else None


LEGEND_RE = r"(\d+(?:\.\d+)?)\s*(?:squares?|sq\.?|cells?|hex(?:es)?)\s*=\s*(\d+(?:\.\d+)?)\s*(?:feet|foot|ft\.?|')"


def parse_legend(text):
    """'1 Square = 5 Feet' -> feet per cell (5.0), or None. The legend TEXT is read by the agent/human (no OCR here) and passed in."""
    import re
    m = re.search(LEGEND_RE, text or "", re.I)
    return float(m.group(2)) / float(m.group(1)) if m else None


def _objects_scale(gray, ink):
    """Rank-4 source: standard-size objects. Doors/doorways (long side = 5 ft) = filled thin rectangles; tokens (diameter = 5 ft,
    Medium footprint) = Hough circles. -> {"px_per_5ft": median, "n", "spread", "objects": {kind: [px...]}} or None"""
    cv2, np = _cv()
    h, w = gray.shape
    n, _lab, st, _c = cv2.connectedComponentsWithStats(ink)
    doors = []
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        long_, short_ = max(bw, bh), min(bw, bh)
        if short_ >= 3 and 2.5 <= long_ / short_ <= 7 and area / (bw * bh) >= 0.85 and 10 <= long_ <= w / 6:
            doors.append(float(long_))
    objs = {}
    if doors:
        med = float(np.median(doors))
        objs["door"] = [d for d in doors if 0.8 * med <= d <= 1.25 * med]
    tk = _token_size(gray)
    if tk:
        objs["token"] = [tk]
    allv = [v for vs in objs.values() for v in vs]
    if not allv:
        return None
    med = float(np.median(allv))
    return {"px_per_5ft": med, "n": len(allv), "spread": float(np.std(allv) / med), "objects": {k: [round(v, 1) for v in vs] for k, vs in objs.items()}}


def _draw_lines(img, mx, my, color, ticks=None):
    cv2, np = _cv()
    out = img.copy()
    H, W = out.shape[:2]
    ys = np.arange(0, H)
    xs = np.arange(0, W)
    for c in mx:
        cv2.line(out, (int(round(c)), 0), (int(round(c)), H - 1), color, 1, cv2.LINE_AA)
    for c in my:
        cv2.line(out, (0, int(round(c))), (W - 1, int(round(c))), color, 1, cv2.LINE_AA)
    return out


def fit_grid(src, corners=None, cell_px=None, out=None, model="auto", deskew=True, bar_ft=None, legend=None):
    """Fit a grid lattice to a map photo at the statistically lowest loss. -> report dict (also written to <out>/lattice.json).

    PRINTED grid found  -> ALWAYS reused (the printed lines are fitted; cell_px is only a search hint and never overrides them).
    NO printed grid     -> a grid is ESTABLISHED, never guessed. SCALE SOURCE RANK (first usable wins, reported in rep["scale"]):
        1 printed legend text ('1 Square = 5 Feet', passed as legend=) gives ft/cell;  2 printed grid (px measured from the grid itself);
        3 scale bar (px per bar; bar_ft= explicit = medium confidence, assumed 5 ft = low);  4 standard-size objects (doors/doorways 5 ft,
        Medium tokens 5 ft; median, needs >= 2 agreeing objects within 25%);  5 cell_px supplied by user/agent.
        Only a weak (low confidence) source -> NO_SCALE with a clear message, never a silent guess.
    """
    cv2, np = _cv()
    im = open_image(src)
    img = cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)
    rect, Hm, _s = _rectify(img, corners)
    ang = 0.0
    if corners is None and deskew:
        gray0 = cv2.cvtColor(rect, cv2.COLOR_BGR2GRAY)
        ang = _deskew_angle(gray0)
        if abs(ang) >= 0.05:
            h, w = rect.shape[:2]
            R = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
            rect = cv2.warpAffine(rect, R, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    gray = cv2.cvtColor(rect, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    # pass 1: coarse periods
    ink = _ink(gray)
    v1, h1 = _line_masks(ink, min(h, w) / 12)
    px, py = _fit_period(v1.sum(0)), _fit_period(h1.sum(1))
    cell0 = np.median([p for p in (px, py) if p]) if (px or py) else (cell_px or None)
    printed = None
    if cell0:
        # pass 2: tuned masks
        ink = _ink(gray, cell0)
        vm, hm = _line_masks(ink, 1.5 * cell0)
        px, py = _fit_period(vm.sum(0)) or cell0, _fit_period(hm.sum(1)) or cell0
        fx = _fit_axis(_peaks(vm.sum(0), px), px, model, vm.sum(0) / 255.0)
        fy = _fit_axis(_peaks(hm.sum(1), py), py, model, hm.sum(1) / 255.0)
        if fx and fy and min(fx["n_lines"], fy["n_lines"]) >= 6 and fx["n_lines"] >= 0.6 * fx["expected"] and fy["n_lines"] >= 0.6 * fy["expected"]:
            printed = (fx, fy, vm, hm)
    rep = {"schema": FIT_SCHEMA, "source": os.path.basename(src), "corners": None if corners is None else list(map(float, corners)),
           "homography": Hm.tolist(), "deskew_deg": ang, "work_size_px": [w, h], "thresholds": {"pass": [PASS_RMS, PASS_MAX], "marginal": [MARG_RMS, MARG_MAX]}}
    outdir = out or os.path.join(MAPS_DIR, os.path.splitext(os.path.basename(src))[0] + "_fit")
    os.makedirs(outdir, exist_ok=True)
    if printed:
        fx, fy, vm, hm = printed
        rep["mode"] = "printed"
        rep["note"] = "printed grid detected and reused (not invented)" + (f"; cell_px={cell_px} ignored as a hint only" if cell_px else "")
        r_all = np.concatenate([fx["res"], fy["res"]])
        cx_, cy_ = fx["spacing"], fy["spacing"]
        rms_c = float(np.sqrt(np.mean(np.concatenate([fx["res"] / cx_, fy["res"] / cy_]) ** 2)))
        max_c = float(max(np.abs(fx["res"]).max() / cx_, np.abs(fy["res"]).max() / cy_))
        ls_x = _line_support(vm, fx["model"], fx["expected"] - 1, (fy["model"](0), fy["model"](fy["expected"] - 1)), True, max(2, int(0.12 * cx_)))
        ls_y = _line_support(hm, fy["model"], fy["expected"] - 1, (fx["model"](0), fx["model"](fx["expected"] - 1)), False, max(2, int(0.12 * cy_)))
        verdict = "FUNCTIONAL" if (rms_c < PASS_RMS and max_c < PASS_MAX) else ("MARGINAL" if (rms_c < MARG_RMS and max_c < MARG_MAX) else "NOT_FUNCTIONAL")
        for ax, f, c in (("x", fx, cx_), ("y", fy, cy_)):
            rep[ax] = dict(f["model"].as_dict(), n_lines=f["n_lines"], expected_lines=f["expected"], cell_px=round(c, 3),
                           rms_px=round(float(np.sqrt(np.mean(f["res"] ** 2))), 3), max_px=round(float(np.abs(f["res"]).max()), 3),
                           cv_rms_px_by_model=f["cv"], k_means="line index from the first fitted line (0)")
        rep["cols"], rep["rows"] = fx["expected"] - 1, fy["expected"] - 1
        rep["cell_px"] = round((cx_ + cy_) / 2, 3)
        fpc = parse_legend(legend) if legend else None
        rep["feet_per_cell"] = fpc or 5.0
        rep["scale"] = ({"source": "printed legend text + printed grid", "rank": 1, "confidence": "high", "feet_per_cell": fpc, "legend": legend}
                        if fpc else {"source": "printed grid (value assumed 5 ft/square: pass --legend to confirm)", "rank": 2, "confidence": "medium", "feet_per_cell": 5.0})
        rep["error_ratio"] = {"rms_cell": round(rms_c, 4), "max_cell": round(max_c, 4), "line_support": {"x": round(ls_x, 3), "y": round(ls_y, 3)}, "verdict": verdict}
        out_cell = int(max(8, round((cx_ + cy_) / 2))) if not cell_px else int(max(8, round((cx_ + cy_) / 2)))
        W2, H2 = fx["expected"] - 1, fy["expected"] - 1
        u = fx["model"](np.arange(W2 * out_cell) / out_cell)
        v = fy["model"](np.arange(H2 * out_cell) / out_cell)
        mapx = np.tile(u.astype(np.float32), (len(v), 1))
        mapy = np.tile(v.astype(np.float32)[:, None], (1, len(u)))
        remap = cv2.remap(rect, mapx, mapy, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        cv2.imwrite(os.path.join(outdir, "remapped.png"), remap)
        rep["remapped"] = {"file": "remapped.png", "cell_px": out_cell, "size_px": [remap.shape[1], remap.shape[0]]}
        ov = _draw_lines(rect, fx["model"](np.arange(fx["expected"])), fy["model"](np.arange(fy["expected"])), (0, 200, 0))
        for p_ in fx["x"]:
            cv2.circle(ov, (int(round(p_)), 4), 3, (0, 0, 255), -1)
        for p_ in fy["x"]:
            cv2.circle(ov, (4, int(round(p_))), 3, (0, 0, 255), -1)
        cv2.imwrite(os.path.join(outdir, "overlay.png"), ov)
    else:
        rep["mode"] = "established"
        scale, how, conf, rank, detail = None, None, None, None, {}
        ink0 = _ink(gray)
        sb = _scale_bar(ink0, w, h, bar_ft or 5.0)
        ob = _objects_scale(gray, ink0)
        weak = []
        if sb and sb >= 8:
            if bar_ft:
                scale, how, conf, rank = sb, f"scale bar declared {bar_ft:g} ft", "medium", 3
            else:
                weak.append(f"scale bar found ({sb:.0f} px) but its feet value is unknown: pass --bar-ft")
        if not scale and ob:
            if ob["n"] >= 2 and ob["spread"] <= 0.25 and ob["px_per_5ft"] >= 8:
                scale, how, conf, rank = ob["px_per_5ft"], f"standard objects ({ob['n']}, median, spread {ob['spread']:.0%})", "medium", 4
                detail = {"objects": ob["objects"], "spread": round(ob["spread"], 3)}
            else:
                weak.append(f"only weak object evidence ({ob['n']} object(s), spread {ob['spread']:.0%}): {ob['objects']}")
        if not scale and cell_px:
            scale, how, conf, rank = float(cell_px), "user/agent-supplied --cell-px", "high", 5
        elif scale and cell_px and abs(cell_px - scale) / scale > 0.25:
            detail["conflict"] = f"--cell-px {cell_px:g} disagrees with {how} ({scale:.1f} px): higher-ranked source used, CHECK the overlay"
        if scale:
            rep["scale"] = {"source": how, "rank": rank, "confidence": conf, "px_per_cell": round(scale, 3), "feet_per_cell": 5.0, **detail}
        elif weak:
            rep["note"] = "no printed grid and only weak scale evidence: " + "; ".join(weak) + ". Supply --cell-px, --bar-ft, or point at 2+ standard objects."
        if not scale:
            rep["error_ratio"] = {"verdict": "NO_SCALE"}
            rep.setdefault("note", "no printed grid and no scale source found: supply --cell-px (agent: measure one door/token/scale bar by eye)")
            with open(os.path.join(outdir, "lattice.json"), "w", encoding="utf8") as fh:
                json.dump(rep, fh, indent=1)
            rep["out_dir"] = outdir
            return rep
        cols, rows = int(w // scale), int(h // scale)
        rep["note"] = f"no printed grid: grid ESTABLISHED from {how}; error ratio not measurable (nothing printed to fit)"
        rep["scale_source"], rep["scale_confidence"] = how, conf
        rep["feet_per_cell"] = 5.0
        for ax in ("x", "y"):
            rep[ax] = {"model": "poly1", "coef": [0.0, round(scale, 4)], "cell_px": round(scale, 4), "n_lines": None, "expected_lines": (cols if ax == "x" else rows) + 1}
        rep["cols"], rep["rows"], rep["cell_px"] = cols, rows, round(scale, 3)
        rep["error_ratio"] = {"rms_cell": None, "max_cell": None, "verdict": "SCALE_ESTABLISHED"}
        cv2.imwrite(os.path.join(outdir, "remapped.png"), rect)
        rep["remapped"] = {"file": "remapped.png", "cell_px": round(scale, 3), "size_px": [w, h], "note": "no distortion to remove: copy of rectified image"}
        ov = _draw_lines(rect, np.arange(cols + 1) * scale, np.arange(rows + 1) * scale, (255, 160, 0))
        cv2.imwrite(os.path.join(outdir, "overlay.png"), ov)
    cv2.imwrite(os.path.join(outdir, "rectified.png"), rect)
    rep["files"] = {"lattice": "lattice.json", "remapped": "remapped.png", "overlay": "overlay.png", "rectified": "rectified.png"}
    with open(os.path.join(outdir, "lattice.json"), "w", encoding="utf8") as fh:
        json.dump(rep, fh, indent=1)
    rep["out_dir"] = outdir
    return rep


def cmd_fit_grid(a):
    try:
        corners = [float(t) for t in a.corners.split(",")] if a.corners else None
        if corners is not None and len(corners) != 8:
            raise ValueError
    except ValueError:
        print("--corners needs 8 numbers: tl_x,tl_y,tr_x,tr_y,br_x,br_y,bl_x,bl_y"); return 2
    rep = fit_grid(a.image, corners=corners, cell_px=a.cell_px, out=a.out, model=a.model, deskew=not a.no_deskew, bar_ft=a.bar_ft, legend=a.legend)
    er = rep["error_ratio"]
    print(f"fit-grid {rep['source']}: mode={rep['mode']}  verdict={er['verdict']}")
    if er["verdict"] == "NO_SCALE":
        print(rep["note"]); return 3
    print(f"  grid {rep['cols']} x {rep['rows']} cells, {rep['cell_px']} px/cell (deskew {rep['deskew_deg']} deg)")
    print(f"  {rep['note']}")
    sc = rep.get("scale")
    if sc:
        print(f"  SCALE: rank {sc['rank']} {sc['source']} (confidence {sc['confidence']}); {sc['feet_per_cell']} ft/cell" + (f"; {sc['conflict']}" if sc.get("conflict") else ""))
    if rep["mode"] == "printed":
        for ax in "xy":
            r = rep[ax]
            print(f"  {ax}: {r['model']} {r['n_lines']}/{r['expected_lines']} lines  rms {r['rms_px']} px  max {r['max_px']} px  cv {r['cv_rms_px_by_model']}")
        print(f"  ERROR RATIO: rms {er['rms_cell']} cell (pass < {PASS_RMS}), max {er['max_cell']} cell (pass < {PASS_MAX}); line support x/y {er['line_support']['x']}/{er['line_support']['y']}")
        print({"FUNCTIONAL": "  FUNCTIONAL: run with this lattice (remapped.png has a uniform grid).",
               "MARGINAL": "  MARGINAL: usable, but check overlay.png by eye before trusting edge cells.",
               "NOT_FUNCTIONAL": "  NOT FUNCTIONAL: re-shoot flatter, supply --corners, or measure by hand."}[er["verdict"]])
    print(f"  files in {rep['out_dir']}: lattice.json remapped.png overlay.png rectified.png")
    return {"FUNCTIONAL": 0, "SCALE_ESTABLISHED": 0, "MARGINAL": 1, "NOT_FUNCTIONAL": 2}[er["verdict"]]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("prep"); s.add_argument("image"); s.add_argument("--id"); s.add_argument("--out"); s.add_argument("--crop"); s.add_argument("--rotate", type=float)
    s.add_argument("--autocontrast", action="store_true"); s.add_argument("--max-side", type=int)
    s = sp.add_parser("detect"); s.add_argument("image")
    s = sp.add_parser("new"); s.add_argument("image"); s.add_argument("--id", required=True); s.add_argument("--title"); s.add_argument("--cell-px", type=float)
    s.add_argument("--origin", default="0,0"); s.add_argument("--cols", type=int); s.add_argument("--rows", type=int); s.add_argument("--detect", action="store_true")
    s.add_argument("--light", default="bright", choices=LIGHTS); s.add_argument("--force", action="store_true")
    s = sp.add_parser("overlay"); s.add_argument("map"); s.add_argument("--out"); s.add_argument("--semantic", action="store_true")
    s = sp.add_parser("validate"); s.add_argument("map")
    s = sp.add_parser("selfcheck"); s.add_argument("map")
    s = sp.add_parser("from-pack"); s.add_argument("pack"); s.add_argument("--id"); s.add_argument("--out"); s.add_argument("--force", action="store_true")
    s = sp.add_parser("fit-grid"); s.add_argument("image"); s.add_argument("--corners"); s.add_argument("--cell-px", type=float); s.add_argument("--out")
    s.add_argument("--model", default="auto", choices=["auto"] + MODEL_ORDER); s.add_argument("--no-deskew", action="store_true"); s.add_argument("--bar-ft", type=float); s.add_argument("--legend", help="printed legend text, e.g. \"1 Square = 5 Feet\"")
    sp.add_parser("schema")
    a = ap.parse_args(argv)
    if a.cmd == "schema":
        print(__doc__); return 0
    return {"prep": cmd_prep, "detect": cmd_detect, "new": cmd_new, "overlay": cmd_overlay, "validate": cmd_validate, "selfcheck": cmd_selfcheck, "from-pack": cmd_from_pack, "fit-grid": cmd_fit_grid}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
