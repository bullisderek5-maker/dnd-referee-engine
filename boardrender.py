#!/usr/bin/env python3.11
"""boardrender.py (FB-30): draw the live game state on a mapingest map -> player_view.png/.pdf (fog of war) and _dm_only/dm_view.png/.pdf.

READ-ONLY on the engine: loads campaign.json through state.Store().load() and never saves it. Writes only under
<DND_ENGINE_HOME or engine>/logs/<session>/board/   (player files)  and  .../board/_dm_only/  (DM files). A DM-only layer, area, feature or
creature is never drawn into a player file: the player renderer is a separate code path that FILTERS first, then draws.

Fog + discovery state lives in the sidecar board/fog.json (player-safe: only what players already know):
  explored cells, revealed_areas, revealed_creatures, enemy_numbers (assigned at first sighting, so numbers never leak hidden ones), last_pos/last_moves.
Hidden creatures (hidden_form, hidden, stealthed, hiding, sealed, dm_only, unrevealed, undiscovered, conditions hidden/invisible) and any enemy
not in a currently visible cell are ABSENT from the player image, PDF and player_tokens.json until `reveal <id>` (or c['revealed']=True) or line of sight.
DM view marks them: dashed ring + H (hidden) or ? (not yet seen).

CLI:  python3.11 boardrender.py render [--map ID|PATH] [--aoe cone:H8:15:L8 ...] [--no-bg] | reveal ID | unreveal ID | reveal-area AREA | status | reset-fog
"""
import argparse, json, os, sys, hashlib

import grid
import mapingest as MI

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
S = 40            # px per cell
M = 34            # margin for coordinates
SIGHT = {"bright": 24, "dim": 12, "dark": 2}
RING = {"unhurt": (60, 190, 80), "hurt": (235, 210, 50), "bloodied": (240, 140, 30), "critical": (220, 40, 40), "down": (110, 110, 110), "dead": (50, 50, 50)}
PC_COL = [(66, 133, 244), (171, 71, 188), (0, 172, 193), (255, 112, 67), (124, 179, 66), (240, 98, 146)]
ALLY_COL = (38, 166, 154)
FOE_COL = (178, 34, 34)
TER_COL = {"floor": (222, 212, 188), "wall": (58, 54, 52), "difficult": (200, 170, 110), "water": (90, 150, 215), "pit": (30, 30, 34), "stairs": (190, 180, 120),
           "hazard": (214, 90, 80), "cover_half": (170, 190, 150), "cover_three_quarters": (130, 165, 120)}
KIND_STYLE = {"pillar": ("circle", (120, 120, 125), "P"), "statue": ("circle", (150, 150, 160), "S"), "hearth": ("rect", (210, 110, 40), "H"),
              "fire": ("circle", (250, 140, 30), "F"), "chandelier": ("ring", (230, 190, 40), "C"), "door": ("door", (120, 80, 40), "D"),
              "doorway": ("door", (150, 110, 60), "D"), "secret_door": ("door", (160, 40, 40), "s"), "stairs": ("stairs", (150, 140, 90), ""),
              "table": ("rect", (140, 100, 60), "T"), "barrel": ("circle", (130, 90, 50), "B"), "crate": ("rect", (150, 110, 60), "X"), "cask": ("circle", (125, 85, 45), "c"),
              "cart": ("rect", (140, 105, 70), "W"), "tree": ("circle", (50, 130, 60), "t"), "tent": ("rect", (200, 170, 120), "^"), "bridge": ("rect", (150, 110, 70), "="),
              "cave": ("circle", (25, 25, 25), "O"), "bier": ("rect", (160, 160, 170), "b"), "altar": ("rect", (170, 170, 180), "A"), "chest": ("rect", (160, 120, 40), "$"),
              "bed": ("rect", (180, 120, 120), "z"), "rubble": ("circle", (140, 130, 120), "r"), "ford": ("rect", (140, 190, 220), "~"), "window": ("rect", (150, 200, 230), "w"),
              "trap": ("tri", (200, 40, 40), "!"), "exit": ("tri", (60, 160, 60), "E"), "object": ("rect", (150, 150, 150), "o")}
COND_ABBR = {"prone": "Pr", "poisoned": "Po", "grappled": "Gr", "restrained": "Re", "frightened": "Fr", "stunned": "St", "paralyzed": "Pa", "blinded": "Bl", "charmed": "Ch",
             "incapacitated": "In", "unconscious": "Un", "deafened": "De", "invisible": "Iv", "raging": "Rg", "concentrating": "Co", "exhaustion": "Ex", "petrified": "Pt", "hidden": "Hi"}


# ---------------------------------------------------------------- paths + state (read only)
def engine_base():
    import dice
    return dice.engine_home()


def read_state():
    """-> (state dict, session label). Read only."""
    import state as ST, eventlog
    st = ST.Store().load()
    try:
        sess = eventlog.EventLog().meta()["session"]
    except Exception:
        sess = "S001"
    return st, sess


def sequence():
    """Change token for the live-refresh poll: event log last sequence number + campaign.json mtime (a move may not log an event)."""
    import dice, eventlog
    n = 0
    try:
        n = eventlog.EventLog().meta()["n"]
    except Exception:
        pass
    import scope
    p = scope.state_path()
    mt = os.stat(p).st_mtime_ns if os.path.exists(p) else 0
    return f"{n}:{mt}"


def board_dir(session):
    import scope
    return os.path.join(scope.logs_dir(session), "board")     # FB-45: scope-specific for non-legacy scopes


def resolve_map(arg, st=None):
    if arg:
        return arg
    c = (st or {}).get("campaign", {}) or {}
    g = c.get("game", {}) or {}
    enc = (st or {}).get("encounter") or {}
    for cand in ((c.get("flags") or {}).get("map_id"), (enc.get("board") or {}).get("map_id"), g.get("pack"), g.get("campaign"), enc.get("name")):
        if cand and os.path.exists(os.path.join(MI.MAPS_DIR, str(cand) + ".json")):
            return str(cand)
    try:                                                   # FB-39: per-scope default map (<scope dir>/default_map.json {"map_id": ...})
        import scope as _sc
        sid = _sc.active()
        dm = json.load(open(os.path.join(_sc.scope_dir(sid), "default_map.json"), encoding="utf8")).get("map_id") if sid else None
        if dm and os.path.exists(os.path.join(MI.MAPS_DIR, str(dm) + ".json")):
            return str(dm)
    except Exception:
        pass
    raise SystemExit("no map found for this game: pass --map ID (data/maps/ID.json) or set campaign flag map_id")


def load_model(arg):
    p = MI.load(arg)
    if "_dm_only" in os.path.abspath(p["_path"]):
        raise SystemExit("refusing to read a map under a _dm_only folder (sealed material)")
    return MI.MapModel(p)


# ---------------------------------------------------------------- fog / discovery sidecar
def fog_path(session):
    return os.path.join(board_dir(session), "fog.json")


def load_fog(session, map_id):
    try:
        with open(fog_path(session), encoding="utf8") as fh:
            f = json.load(fh)
        if f.get("map_id") == map_id:
            return f
    except Exception:
        pass
    return {"map_id": map_id, "explored": [], "revealed_areas": [], "revealed_creatures": [], "enemy_numbers": {}, "last_pos": {}, "last_moves": {}}


def save_fog(session, fog):
    os.makedirs(board_dir(session), exist_ok=True)
    _atomic(fog_path(session), json.dumps(fog, indent=1).encode())


def _atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def reveal_creature(session, map_id, cid, on=True):
    """Narrator hook (no engine edit): mark a creature discovered (or hide it again)."""
    fog = load_fog(session, map_id)
    s = set(fog["revealed_creatures"])
    (s.add if on else s.discard)(cid)
    fog["revealed_creatures"] = sorted(s)
    save_fog(session, fog)
    return fog


def reveal_area(session, map_id, aid):
    fog = load_fog(session, map_id)
    if aid not in fog["revealed_areas"]:
        fog["revealed_areas"].append(aid)
    save_fog(session, fog)
    return fog


def is_concealed(c, fog):
    """True when players must not see this creature yet (never applies to the PCs)."""
    if c["id"] in fog["revealed_creatures"] or c.get("revealed"):
        return False
    conds = {str(k).lower() for k in (c.get("conditions") or {})}
    if c.get("hidden_form") or c.get("hidden") or c.get("stealthed") or c.get("hiding") or c.get("sealed") or c.get("dm_only") or c.get("unrevealed") or c.get("undiscovered"):
        return True
    if conds & {"hidden", "invisible"}:
        return True
    return c.get("revealed") is False


def hidden_flag(c):
    conds = {str(k).lower() for k in (c.get("conditions") or {})}
    return bool(c.get("hidden_form") or c.get("hidden") or c.get("stealthed") or c.get("hiding") or conds & {"hidden", "invisible"})


# ---------------------------------------------------------------- geometry
def _footprint(c, enc):
    n = grid.SIZE_N.get(c.get("size", "Medium"), 1) if enc.get("footprints") else 1
    try:
        return grid.footprint(c["pos"], n) if n > 1 else [c["pos"]]
    except ValueError:
        return [c["pos"]]


def hidden_area_cells(model, fog):
    """Cells of DM-only areas not yet revealed."""
    out = set()
    for aid, a in model.areas.items():
        if a["visibility"] == "dm" and aid not in fog["revealed_areas"]:
            out.update(a["cell_list"])
    return out


def secret_door_cells(model, fog):
    """Cells of secret doors not yet revealed (a feature id in revealed_areas reveals it). Players see these as plain wall."""
    out = set()
    for f in model.features:
        if f["is_door"] and f["door"].get("secret") and f["id"] not in fog["revealed_areas"]:
            out.update(f["cell_list"])
    return out


def visible_cells(model, enc, fog):
    """Cells any living party member currently sees: radius by light, blocked by walls / closed doors / sight-blocking features. -> set"""
    hide = hidden_area_cells(model, fog)
    secret = secret_door_cells(model, fog)
    vis = set()
    for c in (enc or {}).get("combatants", {}).values():
        if c.get("side") != "party" or not c.get("pos") or c.get("dead") or c.get("fled"):
            continue
        try:
            pc, pr = grid.parse(c["pos"])
        except ValueError:
            continue
        light = model.areas.get(model.area_of(c["pos"]) or "", {}).get("light") or model.light
        R = SIGHT.get(light, 24)
        for r in range(max(0, pr - R), min(model.rows, pr + R + 1)):
            for col in range(max(0, pc - R), min(model.cols, pc + R + 1)):
                cell = grid.label(col, r)
                if cell in vis:
                    continue
                if any(model.sight_blocked(x) or x in secret for x in grid.line(c["pos"], cell)):
                    continue
                vis.add(cell)
    return vis - hide


def update_fog(model, enc, fog):
    """Grow the explored set, remember last positions / moves, number enemies at first sighting. -> visible_now set"""
    vis = visible_cells(model, enc, fog)
    ex = set(fog["explored"]) | vis | set(model.start_cells)
    for aid in list(model.start_explored) + list(fog["revealed_areas"]):
        if aid in model.areas:
            ex.update(model.areas[aid]["cell_list"])
    ex -= hidden_area_cells(model, fog)
    fog["explored"] = sorted(ex, key=lambda x: (grid.parse(x)[1], grid.parse(x)[0]))
    combs = (enc or {}).get("combatants", {})
    lp, lm = fog["last_pos"], fog["last_moves"]
    for cid, c in combs.items():
        pos = c.get("pos")
        if not _player_sees(c, enc, fog, vis, model):      # never record a creature the players do not know about (the sidecar is player-safe)
            lp.pop(cid, None); lm.pop(cid, None)
            continue
        if pos and lp.get(cid) and lp[cid] != pos:
            lm[cid] = [lp[cid], pos]
        if pos:
            lp[cid] = pos
    for cid in [k for k in lm if k not in combs or combs[k].get("dead") or combs[k].get("fled")]:
        lm.pop(cid, None)
    nums = fog["enemy_numbers"]
    for cid, c in combs.items():
        if c.get("side") != "party" and cid not in nums and _player_sees(c, enc, fog, vis, model):
            nums[cid] = max(nums.values(), default=0) + 1
    return vis


def _player_sees(c, enc, fog, vis, model):
    if not c.get("pos") or c.get("dead") or c.get("fled"):
        return False
    if c.get("side") == "party" and c.get("kind") == "pc":
        return True
    if is_concealed(c, fog):
        return False
    cells = _footprint(c, enc)
    if set(cells) & hidden_area_cells(model, fog):
        return False
    if c.get("side") == "party":
        return True
    if c["id"] in fog["revealed_creatures"] or c.get("revealed"):
        return True
    return bool(set(cells) & vis)


def live_features(enc):
    """boardfeat.py (FB-29) keeps enc['board_features'] = [{id,type,cells,hidden,name}]. Drawn as extra features; hidden ones appear in the DM view only."""
    out = []
    for b in (enc or {}).get("board_features") or []:
        try:
            cells = MI.expand(b.get("cells"))
        except ValueError:
            continue
        out.append({"id": "live:" + str(b.get("id")), "kind": b.get("type", "object"), "label": b.get("name") or b.get("type", "object"), "cell_list": cells,
                    "visibility": "dm" if b.get("hidden") else "player", "is_door": False, "blocks": False, "cover": None, "blocks_sight": False})
    return out


def hp_band(c):
    if c.get("dead"):
        return "dead"
    if c["hp"] <= 0:
        return "down"
    f = c["hp"] / max(1, c["max_hp"])
    return "unhurt" if f >= 1 else "hurt" if f > 0.5 else "bloodied" if f > 0.25 else "critical"


def build_tokens(model, enc, fog, vis, view):
    """-> list of token dicts. view='player' contains ONLY what players may see (no hidden/undiscovered creature appears at all)."""
    toks = []
    if not enc:
        return toks
    order = enc.get("order") or []
    cur = order[enc.get("turn_index", 0) % len(order)] if order and enc.get("active") else None
    used, pcs = set(), 0
    for cid, c in enc["combatants"].items():
        if not c.get("pos") or c.get("dead") or c.get("fled"):
            continue
        seen = _player_sees(c, enc, fog, vis, model)
        if view == "player" and not seen:
            continue
        party = c.get("side") == "party"
        kind = "pc" if party and c.get("kind") == "pc" else "ally" if party else "foe"
        if kind in ("pc", "ally"):
            sym = next((ch for ch in c["name"].upper() if ch.isalpha() and ch not in used), "P")
            used.add(sym)
            col = PC_COL[int(hashlib.md5(cid.encode()).hexdigest(), 16) % len(PC_COL)] if kind == "pc" else ALLY_COL
        else:
            n = fog["enemy_numbers"].get(cid)
            sym = (str(n) if n and n < 10 else chr(ord("a") + n - 10) if n else "?")
            col = FOE_COL
        t = {"id": cid, "name": c["name"], "kind": kind, "sym": sym, "pos": c["pos"], "cells": _footprint(c, enc), "band": hp_band(c), "color": col,
             "conditions": sorted(str(k).lower() for k in (c.get("conditions") or {})), "turn": cid == cur, "hp": c["hp"], "max_hp": c["max_hp"],
             "marker": None}
        if view == "dm" and not seen:
            t["marker"] = "H" if hidden_flag(c) else "?"
        toks.append(t)
    return toks


def player_token_list(tokens):
    """The only creature data a player file is allowed to carry: symbol, kind, name (PCs/allies/identified foes), cell, band word, condition letters. No HP numbers for foes."""
    out = []
    for t in tokens:
        out.append({"sym": t["sym"], "kind": t["kind"], "name": t["name"] if t["kind"] != "foe" else None, "cell": t["pos"], "band": t["band"],
                    "hp": f"{t['hp']}/{t['max_hp']}" if t["kind"] == "pc" else None, "conditions": [COND_ABBR.get(c, c[:2].title()) for c in t["conditions"] if c != "invisible"]})
    return out


# ---------------------------------------------------------------- drawing
def _font(size):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _xy(cell):
    c, r = grid.parse(cell)
    return M + c * S, M + r * S


def _center(cell):
    x, y = _xy(cell)
    return x + S / 2, y + S / 2


def _aoe_cells(enc, aoes):
    import board
    out = {}
    specs = list(aoes or []) + [a for a in ((enc or {}).get("board") or {}).get("aoe", []) if isinstance(a, dict)]
    for a in specs:
        try:
            cells = board.template_cells(a["shape"], a["origin"], a["size_ft"], toward=a.get("toward"), width_ft=a.get("width_ft", 5))
            for cl in cells:
                out[cl] = a["shape"]
        except Exception:
            continue
    return out


def parse_aoe(spec):
    """'cone:H8:15:L8' -> dict(shape, origin, size_ft, toward)"""
    p = spec.split(":")
    return {"shape": p[0], "origin": p[1], "size_ft": int(p[2]), "toward": p[3] if len(p) > 3 else None}


def render(model, enc, fog, vis, view="player", aoes=None, bg=True):
    """-> PIL.Image. view 'player' (fogged, filtered) or 'dm' (everything, markers)."""
    from PIL import Image, ImageDraw
    dm = view == "dm"
    W, H = M * 2 + model.cols * S, M * 2 + model.rows * S
    base = Image.new("RGBA", (W, H), (30, 30, 34, 255))
    d = ImageDraw.Draw(base, "RGBA")
    f8, f10, f12, f16 = _font(9), _font(11), _font(13), _font(17)
    hide_cells = hidden_area_cells(model, fog)
    secret = secret_door_cells(model, fog)
    explored = set(fog["explored"])

    def shown(cell):                    # may this cell's contents appear in this view?
        return dm or (cell in explored and cell not in hide_cells)

    # background image
    bgim = None
    if bg and model.d.get("image"):
        try:
            im = MI._image_of(model.d)
            ig = model.d["image"]
            if im is not None:
                o, cp = ig.get("origin_px", [0, 0]), ig["cell_px"]
                bgim = im.crop((int(o[0]), int(o[1]), int(o[0] + model.cols * cp), int(o[1] + model.rows * cp))).resize((model.cols * S, model.rows * S))
        except Exception:
            bgim = None
    if bgim is not None:
        base.paste(bgim.convert("RGBA"), (M, M))
    # terrain
    for r in range(model.rows):
        for c in range(model.cols):
            cell = grid.label(c, r)
            if not shown(cell):
                continue
            t = model.terrain_at(cell)
            if cell in secret and not dm:
                t = "wall"
            x, y = M + c * S, M + r * S
            if bgim is None:
                d.rectangle([x, y, x + S, y + S], fill=TER_COL.get(t, TER_COL["floor"]))
                if t == "difficult":
                    for k in range(0, S, 8):
                        d.line([x + k, y + S, x + k + 6, y + S - 6], fill=(150, 120, 70), width=1)
                elif t == "water":
                    for k in (10, 22, 34):
                        d.line([x + 4, y + k, x + S - 4, y + k], fill=(60, 110, 180), width=1)
                elif t == "pit":
                    d.ellipse([x + 6, y + 6, x + S - 6, y + S - 6], fill=(5, 5, 8))
            elif t != "floor":
                d.rectangle([x, y, x + S, y + S], fill=TER_COL[t] + (130,))
    # areas (labels)
    for aid, a in model.areas.items():
        if a["visibility"] == "dm" and not dm and aid not in fog["revealed_areas"]:
            continue
        cells = [x for x in a["cell_list"] if shown(x)]
        if not cells:
            continue
        pts = [grid.parse(x) for x in a["cell_list"]]
        x0, y0 = M + min(p[0] for p in pts) * S, M + min(p[1] for p in pts) * S
        x1, y1 = M + (max(p[0] for p in pts) + 1) * S, M + (max(p[1] for p in pts) + 1) * S
        if dm and a["visibility"] == "dm":
            for k in range(int(x0), int(x1), 10):
                d.line([k, y0, min(k + 5, x1), y0], fill=(220, 40, 40, 255), width=2)
                d.line([k, y1, min(k + 5, x1), y1], fill=(220, 40, 40, 255), width=2)
        lab = a["label"] + (" [DM]" if dm and a["visibility"] == "dm" else "")
        d.text((x0 + 4, y0 + 2), lab, fill=(255, 255, 255, 235) if bgim is not None else (60, 40, 90, 255), font=f10, stroke_width=1 if bgim is not None else 0, stroke_fill=(0, 0, 0, 255))
    # features (map file + live enc["board_features"] from boardfeat.py, FB-29)
    kinds_seen = set()
    for f in model.features + live_features(enc):
        if f["visibility"] == "dm" and not dm and f["id"] not in fog["revealed_areas"]:
            continue
        shape, col, ch = KIND_STYLE.get(f.get("kind"), KIND_STYLE["object"])
        for cell in f["cell_list"]:
            if not shown(cell):
                continue
            x, y = _xy(cell)
            kinds_seen.add(f.get("kind", "object"))
            pad = 6
            if shape == "circle":
                d.ellipse([x + pad, y + pad, x + S - pad, y + S - pad], fill=col + (255,), outline=(20, 20, 20, 255))
            elif shape == "ring":
                d.ellipse([x + pad, y + pad, x + S - pad, y + S - pad], outline=col + (255,), width=3)
            elif shape == "door":
                d.rectangle([x + 3, y + 12, x + S - 3, y + S - 12], fill=col + (255,), outline=(20, 20, 20, 255))
            elif shape == "stairs":
                for k in range(5):
                    d.line([x + 4, y + 6 + k * 7, x + S - 4, y + 6 + k * 7], fill=col + (255,), width=3)
            elif shape == "tri":
                d.polygon([(x + S / 2, y + 5), (x + S - 6, y + S - 6), (x + 6, y + S - 6)], fill=col + (255,), outline=(20, 20, 20, 255))
            else:
                d.rectangle([x + pad, y + pad, x + S - pad, y + S - pad], fill=col + (255,), outline=(20, 20, 20, 255))
            if ch and shape != "stairs":
                d.text((x + S / 2, y + S / 2), ch, fill=(255, 255, 255, 255), font=f12, anchor="mm")
            if dm and f["visibility"] == "dm":
                d.rectangle([x + 1, y + 1, x + S - 1, y + S - 1], outline=(220, 40, 40, 255), width=2)
                d.text((x + 3, y + 2), "DM", fill=(220, 40, 40, 255), font=f8)
    # AoE
    aoe = _aoe_cells(enc, aoes)
    for cell, shape in aoe.items():
        if shown(cell):
            x, y = _xy(cell)
            d.rectangle([x, y, x + S, y + S], fill=(255, 90, 0, 90), outline=(255, 120, 0, 220))
    # grid + coordinates
    for i in range(model.cols + 1):
        d.line([M + i * S, M, M + i * S, M + model.rows * S], fill=(0, 0, 0, 70), width=1)
    for j in range(model.rows + 1):
        d.line([M, M + j * S, M + model.cols * S, M + j * S], fill=(0, 0, 0, 70), width=1)
    for c in range(model.cols):
        for yy in (M // 2, M + model.rows * S + M // 2):
            d.text((M + c * S + S / 2, yy), grid.col_name(c), fill=(235, 235, 235, 255), font=f10, anchor="mm")
    for r in range(model.rows):
        for xx in (M // 2, M + model.cols * S + M // 2):
            d.text((xx, M + r * S + S / 2), str(r + 1), fill=(235, 235, 235, 255), font=f10, anchor="mm")
    # fog
    if not dm:
        for r in range(model.rows):
            for c in range(model.cols):
                cell = grid.label(c, r)
                x, y = M + c * S, M + r * S
                if cell not in explored or cell in hide_cells:
                    d.rectangle([x, y, x + S, y + S], fill=(8, 8, 10, 255))
                elif cell not in vis:
                    d.rectangle([x, y, x + S, y + S], fill=(10, 10, 20, 120))
    else:
        for r in range(model.rows):
            for c in range(model.cols):
                cell = grid.label(c, r)
                if cell not in explored or cell in hide_cells:
                    x, y = M + c * S, M + r * S
                    d.rectangle([x, y, x + S, y + S], fill=(20, 20, 60, 55))
                    d.line([x, y + S, x + S, y], fill=(20, 20, 90, 90), width=1)
    # tokens
    toks = build_tokens(model, enc, fog, vis, view)
    for t in toks:                               # move arrows first (under discs)
        mv = fog["last_moves"].get(t["id"])
        if mv and (dm or t["pos"] in vis or t["kind"] in ("pc", "ally")):
            path = [mv[0]] + grid.line(mv[0], mv[1]) + [mv[1]]
            pts = [_center(p) for p in path]
            d.line(pts, fill=(255, 255, 255, 200), width=3)
            (x0, y0), (x1, y1) = pts[-2], pts[-1]
            import math
            ang = math.atan2(y1 - y0, x1 - x0)
            for da in (2.6, -2.6):
                d.line([x1, y1, x1 + 11 * math.cos(ang + da), y1 + 11 * math.sin(ang + da)], fill=(255, 255, 255, 230), width=3)
    for t in toks:
        cells = t["cells"]
        xs = [_xy(c) for c in cells]
        x0, y0 = min(p[0] for p in xs), min(p[1] for p in xs)
        x1, y1 = max(p[0] for p in xs) + S, max(p[1] for p in xs) + S
        pad = 3
        ring = RING[t["band"]]
        box = [x0 + pad, y0 + pad, x1 - pad, y1 - pad]
        if t["turn"]:
            d.ellipse([box[0] - 3, box[1] - 3, box[2] + 3, box[3] + 3], outline=(255, 255, 255, 255), width=2)
        if t["marker"]:
            # DM view of an undiscovered creature: dashed ring + marker
            import math
            cx, cy, rx, ry = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2, (box[2] - box[0]) / 2, (box[3] - box[1]) / 2
            for k in range(0, 360, 24):
                a0, a1 = math.radians(k), math.radians(k + 13)
                d.line([cx + rx * math.cos(a0), cy + ry * math.sin(a0), cx + rx * math.cos(a1), cy + ry * math.sin(a1)], fill=(255, 40, 200, 255), width=3)
            d.ellipse([box[0] + 4, box[1] + 4, box[2] - 4, box[3] - 4], fill=t["color"] + (140,))
            d.text((cx, cy), t["sym"] if t["sym"] != "?" else t["marker"], fill=(255, 255, 255, 255), font=f12, anchor="mm")
            d.text((box[2] - 2, box[1] + 1), t["marker"], fill=(255, 255, 0, 255), font=f12, anchor="rt", stroke_width=1, stroke_fill=(0, 0, 0, 255))
        else:
            d.ellipse(box, fill=ring + (255,))
            d.ellipse([box[0] + 4, box[1] + 4, box[2] - 4, box[3] - 4], fill=t["color"] + (255,))
            d.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), t["sym"], fill=(255, 255, 255, 255), font=f16, anchor="mm", stroke_width=1, stroke_fill=(0, 0, 0, 255))
        if t["conditions"]:
            lab = " ".join(COND_ABBR.get(c, c[:2].title()) for c in t["conditions"] if c != "invisible" or dm)[:12]
            if lab:
                d.rectangle([x0, y1 - 12, x0 + 7 * len(lab) + 4, y1 - 1], fill=(250, 220, 60, 235))
                d.text((x0 + 2, y1 - 11), lab, fill=(0, 0, 0, 255), font=f8)
        if dm and t["kind"] == "foe":
            d.text((x0 + 2, y0 + 1), f"{t['hp']}/{t['max_hp']}", fill=(255, 255, 255, 255), font=f8, stroke_width=1, stroke_fill=(0, 0, 0, 255))
    # legend strip
    leg_h = 74
    img = Image.new("RGBA", (W, H + leg_h), (28, 28, 32, 255))
    img.paste(base, (0, 0))
    ld = ImageDraw.Draw(img, "RGBA")
    title = f"{model.title}" + ("   |   DM VIEW - DO NOT SHOW TO PLAYERS" if dm else "   |   Players")
    rnd = (enc or {}).get("round")
    if rnd:
        title += f"   |   Round {rnd}"
    ld.text((8, 4), title, fill=(255, 120, 120, 255) if dm else (235, 235, 235, 255), font=f12)
    x = M
    y = H + 8
    for name in sorted({model.terrain_at(c) for c in model.cells() if shown(c)} - {"floor"}):
        ld.rectangle([x, y, x + 14, y + 14], fill=TER_COL[name], outline=(255, 255, 255, 255))
        ld.text((x + 18, y), name.replace("_", " "), fill=(230, 230, 230, 255), font=f10)
        x += 18 + 7 * len(name) + 14
    for k in sorted(kinds_seen):
        shape, col, ch = KIND_STYLE.get(k, KIND_STYLE["object"])
        ld.rectangle([x, y, x + 14, y + 14], fill=col, outline=(255, 255, 255, 255))
        ld.text((x + 7, y + 7), ch, fill=(255, 255, 255, 255), font=f8, anchor="mm")
        ld.text((x + 18, y), k, fill=(230, 230, 230, 255), font=f10)
        x += 18 + 7 * len(k) + 14
        if x > W - 120:
            x, y = M, y + 18
    y = max(y, H + 8) + 20
    x = M
    for lab, col in (("unhurt", RING["unhurt"]), ("hurt", RING["hurt"]), ("bloodied", RING["bloodied"]), ("critical", RING["critical"]), ("down", RING["down"])):
        ld.ellipse([x, y, x + 14, y + 14], outline=col + (255,), width=3)
        ld.text((x + 18, y), lab, fill=(230, 230, 230, 255), font=f10)
        x += 80
    ld.text((x + 10, y), "blue/colour disc = PC   teal = ally   red number = foe   letters = conditions   white arrow = last move   orange = area effect", fill=(200, 200, 200, 255), font=f10)
    if not dm:                                   # FB-56: the player board (and so the Drive sync) carries only vague companion WARMTH WORDS, never numbers
        try:
            import affinity as _aff
            _line = _aff.board_line()
            if _line:
                ld.text((M, y + 20), _line, fill=(200, 230, 200, 255), font=f10)
        except Exception:
            pass
    if dm:
        ld.text((M, y + 20), "dashed magenta ring: H = hidden creature, ? = not yet seen by players   red DM tags = DM-only features/areas", fill=(255, 150, 200, 255), font=f10)
    return img.convert("RGB"), toks


def save_pdf(img, path, title, dm=False):
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib.utils import ImageReader
    tmp = path + ".tmp"
    pw, ph = landscape(letter)
    c = canvas.Canvas(tmp, pagesize=(pw, ph), invariant=1)
    c.setTitle(title)
    iw, ih = img.size
    sc = min((pw - 36) / iw, (ph - 54) / ih)
    c.drawImage(ImageReader(img), (pw - iw * sc) / 2, 18, iw * sc, ih * sc)
    if dm:
        c.setFillColorRGB(0.8, 0, 0)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(18, ph - 24, title + ("  -  DM ONLY, DO NOT SHOW" if dm else ""))
    c.showPage()
    c.save()
    os.replace(tmp, path)


def party_card(enc=None):
    """FB-57: the PLAYER-SAFE boarding-party card (leader, slots 1-4 with control mode and HP/AC/status, tag-alongs, camp) + the POV caption. Never raises."""
    try:
        import party as PT, pov as PV
        if not PT.gated() or not PT.exists():
            return None
        return PV.player_card(PT.load(create=False), enc)
    except Exception:
        return None


def add_party_panel(img, card):
    """Append a text panel under the player view: POV line, boarding party rows, tag-alongs, camp. Only names, control mode, HP/AC, status words."""
    from PIL import Image, ImageDraw
    rows = [("POV: " + card["pov_name"] + ("   |   " + "   ;   ".join(f"{g['label'] or g['location']}: {', '.join(g['members'])}" for g in card["groups"]) if len(card["groups"]) > 1 else ""), (255, 255, 255)),
            ("BOARDING PARTY (max 4)   leader: " + next((m["name"] for m in card["boarding_party"] if m.get("leader")), "-"), (200, 220, 255))]
    for m in card["boarding_party"]:
        if m.get("open"):
            rows.append((f"  {m['slot']}. (open slot)", (150, 150, 150)))
        else:
            rows.append((f"  {m['slot']}. {m['name']}{' [LEADER]' if m['leader'] else ''}{' [POV]' if m['pov'] else ''}   {m['control'].upper()}   HP {m.get('hp') or '?'}   AC {m.get('ac') if m.get('ac') is not None else '?'}   {m.get('status', '')}"
                         + (("   " + ",".join(m["conditions"])) if m.get("conditions") else ""), (230, 230, 230)))
    if card["tag_alongs"]:
        rows.append(("TAG-ALONGS (engine-controlled): " + ", ".join(f"{m['name']} {m.get('hp') or ''}".strip() for m in card["tag_alongs"]), (200, 255, 200)))
    if card["at_camp"]:
        rows.append(("AT THE SHIP (camp, engine-controlled): " + ", ".join(m["name"] for m in card["at_camp"]), (190, 190, 190)))
    h = 16 * len(rows) + 14
    out = Image.new("RGB", (img.width, img.height + h), (30, 30, 34))
    out.paste(img.convert("RGB"), (0, 0))
    d = ImageDraw.Draw(out)
    f = _font(12)
    y = img.height + 6
    for text, col in rows:
        d.text((M, y), text, fill=col, font=f)
        y += 16
    return out


def write_board(map_arg=None, aoes=None, bg=True, state=None, session=None):
    """Render both views from live state. -> dict of paths + token counts. Never writes engine state."""
    st, sess = (state, session or "S001") if state is not None else read_state()
    sess = session or sess
    model = load_model(resolve_map(map_arg, st))
    enc = st.get("encounter")
    fog = load_fog(sess, model.id)
    vis = update_fog(model, enc, fog)
    save_fog(sess, fog)
    bd = board_dir(sess)
    dd = os.path.join(bd, "_dm_only")
    os.makedirs(dd, exist_ok=True)
    pimg, ptoks = render(model, enc, fog, vis, "player", aoes, bg)
    dimg, dtoks = render(model, enc, fog, vis, "dm", aoes, bg)
    pcard = party_card(enc)                                                     # FB-57: boarding-party stats card + POV caption (player-safe), None outside demo_harbor
    if pcard:
        pimg = add_party_panel(pimg, pcard)
    out = {"player_png": os.path.join(bd, "player_view.png"), "player_pdf": os.path.join(bd, "player_view.pdf"), "player_tokens": os.path.join(bd, "player_tokens.json"),
           "dm_png": os.path.join(dd, "dm_view.png"), "dm_pdf": os.path.join(dd, "dm_view.pdf")}
    import io
    for img, key in ((pimg, "player_png"), (dimg, "dm_png")):
        buf = io.BytesIO(); img.save(buf, "PNG"); _atomic(out[key], buf.getvalue())
    save_pdf(pimg, out["player_pdf"], f"{model.title} - player view" + (f" - {pcard['caption']}" if pcard else ""))
    save_pdf(dimg, out["dm_pdf"], f"{model.title} - DM view", dm=True)
    _atomic(out["player_tokens"], json.dumps({"map": model.id, "round": (enc or {}).get("round"), "tokens": player_token_list(ptoks), **({"party": pcard} if pcard else {})}, indent=1).encode())
    out["n_player_tokens"], out["n_dm_tokens"] = len(ptoks), len(dtoks)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="render the live board from engine state (read only)")
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("render"); s.add_argument("--map"); s.add_argument("--aoe", action="append", default=[]); s.add_argument("--no-bg", action="store_true")
    for n in ("reveal", "unreveal", "reveal-area"):
        s = sp.add_parser(n); s.add_argument("id"); s.add_argument("--map")
    for n in ("status", "reset-fog"):
        s = sp.add_parser(n); s.add_argument("--map")
    a = ap.parse_args(argv)
    st, sess = read_state()
    mid = load_model(resolve_map(a.map, st)).id
    if a.cmd == "render":
        out = write_board(a.map, [parse_aoe(x) for x in a.aoe], not a.no_bg)
        try:                                                  # FB-39: Drive sync (player view only, background, never fatal)
            import drivesync
            if drivesync.enabled():
                out["drive_sync"] = "pushing in background" if drivesync.push_background() else "not started"
        except Exception:
            pass
        print(json.dumps(out, indent=1))
    elif a.cmd in ("reveal", "unreveal"):
        reveal_creature(sess, mid, a.id, a.cmd == "reveal"); print(f"{a.cmd}: {a.id} (sidecar only; re-render to see it)")
    elif a.cmd == "reveal-area":
        reveal_area(sess, mid, a.id); print(f"area {a.id} revealed to players")
    elif a.cmd == "reset-fog":
        save_fog(sess, {"map_id": mid, "explored": [], "revealed_areas": [], "revealed_creatures": [], "enemy_numbers": {}, "last_pos": {}, "last_moves": {}}); print("fog reset")
    else:
        f = load_fog(sess, mid); print(json.dumps({k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in f.items()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
