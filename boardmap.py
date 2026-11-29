#!/usr/bin/env python3.11
"""boardmap.py (FB-29): build a starter board (terrain + feature layer) from a TEMPLATE or a short text description, so the narrator can set up any scene fast.

    python3.11 boardfeat.py boardmap tavern
    python3.11 boardfeat.py boardmap "ship deck with 2 extra barrels and an oil cask" --origin B2
    python3.11 boardfeat.py boardmap "cave with a brazier"            (no template word -> 'room WxH' gives an empty walled room)

Templates are data: data/tables/board_template_<name>.json = {rows (ASCII), legend {glyph: {feat: type}}, extras [{feat, at:[x,y]}], lighting, ship, sea}.
Walls go straight into enc['terrain'] (so movement/AoE/LOS honour them with no hook); everything else becomes a feature (boardfeat.add_feature). Layout dice (extras placement)
use a seeded layout RNG: scenery is not a game roll, so it never touches the dice service. Pure data + placement; no rules."""
import glob, os, random, re, sys, zlib

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import grid, common, boardfeat as BF

import json

GROUPED_OBJECTS = {"table", "table_long", "bench", "bier", "altar", "cart", "driftwood"}
SYNONYMS = {"cask": "barrel", "ale": "barrel", "keg": "barrel", "oil": "barrel_oil", "lamp oil": "barrel_oil", "fireplace": "hearth", "chair": "bench", "stool": "bench",
            "lantern": "lamp_post", "torch": "torch_sconce", "web": "webbing", "spiderweb": "webbing", "sample_able": "sample_ables", "thorns": "sample_ables", "campfire": "fire", "flames": "fire",
            "boulders": "boulder", "rock": "boulder", "rocks": "boulder", "crates": "crate", "box": "crate", "boxes": "crate", "fog": "fog", "mist": "fog", "smoke": "smoke",
            "ice": "ice", "mud": "mud", "pillars": "pillar", "column": "pillar", "columns": "pillar", "statues": "statue", "tables": "table", "benches": "bench", "barrels": "barrel",
            "pits": "pit", "pit trap": "trap_pit", "trap": "trap_pit", "glyph": "glyph", "rubble": "rubble", "cannons": "cannon", "chandeliers": "chandelier", "braziers": "brazier"}
NUMWORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6}


def template_names():
    return sorted(os.path.basename(p)[len("board_template_"):-5] for p in glob.glob(common.static_path("tables", "board_template_*.json")))


def load_template(name):
    with open(common.static_path("tables", f"board_template_{name}.json"), encoding="utf8") as fh:
        return json.load(fh)


def pick_template(text):
    low = text.lower()
    best = None
    for n in template_names():
        t = load_template(n)
        keys = [n, n.replace("_", " ")] + t.get("keywords", [])
        for k in keys:
            m = re.search(r"\b" + re.escape(k) + r"\b", low)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), n)
    return best[1] if best else None


def _groups(cells):
    left, out = set(cells), []
    while left:
        seed = left.pop()
        grp, stack = [seed], [seed]
        while stack:
            c, r = stack.pop()
            for dc, dr in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                n = (c + dc, r + dr)
                if n in left:
                    left.remove(n); grp.append(n); stack.append(n)
        out.append(sorted(grp, key=lambda p: (p[1], p[0])))
    return sorted(out, key=lambda g: (g[0][1], g[0][0]))


def _type_for_word(word):
    w = word.lower().strip()
    w = SYNONYMS.get(w, w)
    lib = BF.lib()
    for cand in (w, w.replace(" ", "_"), w.rstrip("s")):
        if cand in lib:
            return cand
    for k, v in lib.items():
        if w == v["name"].lower() or w.rstrip("s") == v["name"].lower():
            return k
    return None


def parse_extras(text):
    """'with 2 extra barrels and an oil cask, a brazier' -> [(type, n)]. Unknown words are ignored (reported by build)."""
    m = re.search(r"\bwith\b(.*)$", text, re.I)
    if not m:
        return [], []
    body = re.sub(r"\b(extra|more|some|few)\b", " ", m.group(1), flags=re.I)
    out, unknown = [], []
    for part in re.split(r",|\band\b|\bplus\b", body):
        toks = part.strip().split()
        if not toks:
            continue
        n = 1
        if toks[0].lower() in NUMWORDS:
            n = NUMWORDS[toks.pop(0).lower()]
        toks = [t for t in toks if t.lower() not in ("a", "an", "the")]
        if not toks:
            continue
        phrase = " ".join(toks)
        ft = _type_for_word(phrase) or (_type_for_word(" ".join(toks[-2:])) if len(toks) > 1 else None) or _type_for_word(toks[-1])
        (out if ft else unknown).append((ft, n) if ft else phrase)
    return out, unknown


def build(enc, text, origin="A1", seed=None, replace=False, template=None):
    name = template or pick_template(text)
    c0, r0 = grid.parse(origin)
    if replace:
        enc[BF.KEY] = []
        enc["terrain"] = {}
    terr = enc.setdefault("terrain", {})
    nfeat, nwall = 0, 0
    if name:
        t = load_template(name)
        W, H = t["size"]
        if c0 + W > grid.COLS or r0 + H > grid.ROWS:
            raise BF.FeatError(f"template {name} is {W}x{H}; origin {origin} leaves the {grid.COLS}x{grid.ROWS} grid")
        by_glyph = {}
        for r, row in enumerate(t["rows"]):
            assert len(row) == W, f"template {name} row {r} is {len(row)} wide, expected {W}"
            for c, ch in enumerate(row):
                spec = t["legend"].get(ch)
                if spec:
                    by_glyph.setdefault(ch, []).append((c, r))
        for ch, cells in by_glyph.items():
            ftype = t["legend"][ch]["feat"]
            if ftype == "wall":
                for c, r in cells:
                    terr[grid.label(c0 + c, r0 + r)] = {"type": "wall"}
                    nwall += 1
                continue
            kind = BF.lib()[ftype].get("kind")
            groups = _groups(cells) if (kind != "object" or ftype in GROUPED_OBJECTS) else [[x] for x in cells]
            for grp in groups:
                BF.add_feature(enc, ftype, [grid.label(c0 + c, r0 + r) for c, r in grp], mode=t["legend"][ch].get("mode"))
                nfeat += 1
        for ex in t.get("extras", []):
            c, r = ex["at"]
            BF.add_feature(enc, ex["feat"], [grid.label(c0 + c, r0 + r)], mode=ex.get("mode"))
            nfeat += 1
        enc["lighting"] = t.get("lighting", enc.get("lighting", "bright"))
        m = BF.meta(enc)
        m.update({"template": name, "ship": bool(t.get("ship")), "origin": origin})
        if t.get("ship"):
            m["sea"] = t.get("sea", "moderate")
            m.setdefault("wind", "steady")
        bounds = (c0, r0, c0 + W - 1, r0 + H - 1)
    else:
        mm = re.search(r"(\d{1,2})\s*[x×]\s*(\d{1,2})", text)
        if not mm:
            raise BF.FeatError(f"no template recognised in {text!r} and no size like '12x8'. Templates: {', '.join(template_names())}")
        W, H = int(mm.group(1)), int(mm.group(2))
        if c0 + W > grid.COLS or r0 + H > grid.ROWS:
            raise BF.FeatError(f"room {W}x{H} at {origin} leaves the grid")
        for c in range(W):
            for r in range(H):
                if c in (0, W - 1) or r in (0, H - 1):
                    terr[grid.label(c0 + c, r0 + r)] = {"type": "wall"}; nwall += 1
        BF.meta(enc).update({"template": "room", "ship": False, "origin": origin})
        name = "room"
        bounds = (c0, r0, c0 + W - 1, r0 + H - 1)
    extras, unknown = parse_extras(text)
    rng = random.Random(seed if seed is not None else zlib.crc32(text.encode()))
    placed = []
    for ftype, n in extras:
        for _ in range(n):
            free = [grid.label(c, r) for c in range(bounds[0] + 1, bounds[2]) for r in range(bounds[1] + 1, bounds[3])
                    if not BF.ground(enc, grid.label(c, r))["blocks_move"] and not BF.at(enc, grid.label(c, r)) and not (enc["terrain"].get(grid.label(c, r)) or {}).get("type") == "wall"]
            if not free:
                break
            cell = rng.choice(free)
            BF.add_feature(enc, ftype, [cell])
            nfeat += 1
            placed.append(f"{BF.lib()[ftype]['name']}@{cell}")
    BF.sync_terrain(enc)
    return {"template": name, "features": nfeat, "walls": nwall, "extras": placed, "unknown_words": unknown, "bounds": [grid.label(bounds[0], bounds[1]), grid.label(bounds[2], bounds[3])]}


if __name__ == "__main__":
    print("use: python3.11 boardfeat.py boardmap <template|text>   templates:", ", ".join(template_names()))
