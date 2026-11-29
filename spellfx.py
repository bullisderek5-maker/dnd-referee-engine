#!/usr/bin/env python3.11
"""spellfx.py (FB-34): data-driven SPELL AREA EFFECTS that change the board and the fight.

A spell is data (data/tables/spell_effects.json): shape, origin, features it spawns on the board (boardfeat feature type `sfx_area` + per-spell props:
difficult, obscure, light, slick, wall, flammable, hp...), duration, concentration, saves, damage and statuses on cast / enter / start / end of turn,
interactions with other features (fire burns webs and ignites flammables, water douses fire, cold freezes water into difficult ice, light dispels darkness),
and removal.  Everything is stored in the encounter dict (enc["spell_effects"], enc["board_features"], creature c["status_fx"]) so it saves and undoes with the state.

Statuses ride on statusfx.py (conditions, durations, concentration).  Areas use board.aoe / template_cells; features use boardfeat.py.
PC saves/attacks in 'player' dice mode return needs_roll BEFORE anything changes (boardfeat.NeedsRoll); the engine rolls enemy and no-dice-mode PC dice.
Standalone runner:  python3.11 spellfx.py cast|tick|end|list|trigger|enter|move|strike|sight|spells|show ...     Design: DESIGN_STATUS_AND_SPELL_FX.md
Free-form: `spellfx.py cast narrator custom --shape sphere --size 20 --origin D4 --damage 3d6 --type acid --save dex --dc 14 --condition poisoned ...`"""
import copy, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import common, grid, board
import boardfeat as BF
import statusfx as SF

KEY = "spell_effects"
COMMANDS = ("spell-cast", "spell-tick", "spell-end", "spell-list", "spell-show", "spell-trigger", "spell-enter", "spell-move", "spell-strike", "spell-sight", "spell-spells")
COMPASS = {"N": (0, -1), "NE": (1, -1), "E": (1, 0), "SE": (1, 1), "S": (0, 1), "SW": (-1, 1), "W": (-1, 0), "NW": (-1, -1)}
NARRATOR = ("narrator", "dm", "table", "none", "-")
WATER_TYPES = ("shallow_water", "deep_water", "tide_pool")
_CACHE = {}
# frozen water: Difficult Terrain AND slick (same Dex check as boardfeat's 'ice' on a dash or forced move); table ruling for non-Control-Water cold
ICE_PROPS = {"sym": "_", "color": [170, 220, 245], "difficult": True, "slick": True, "material": "ice", "tags": ["ice", "frozen"], "desc": "frozen, slick, difficult ice",
             "hazard": {"on_enter": {"save": {"ability": "dex", "dc": 10, "skill": "acrobatics"}, "fail": [{"op": "condition", "name": "prone", "target": "actor"}], "when": "dash_or_forced"}}}


class SpellError(ValueError):
    pass


# ------------------------------------------------------------------ data
def catalog():
    if "c" not in _CACHE:
        with open(common.static_path("tables", "spell_effects.json"), encoding="utf8") as fh:
            _CACHE["c"] = json.load(fh)["spells"]
    return _CACHE["c"]


def norm(key):
    return re.sub(r"[^a-z0-9]+", "_", str(key).lower().replace("'", "")).strip("_")


def spell_def(key, option=None, custom=None):
    """The resolved definition (option merged over base). `custom` (dict) is a free-form definition and wins."""
    if custom is not None:
        sp = copy.deepcopy(custom)
    else:
        k = norm(key)
        cat = catalog()
        if k not in cat:
            near = [n for n in cat if k in n or n in k]
            raise SpellError(f"unknown spell {key!r}" + (f"; did you mean {', '.join(near)}?" if near else "") + "; use `custom` / --def-json for homebrew")
        sp = copy.deepcopy(cat[k])
        sp["key"] = k
    opt = option or sp.get("default_option")
    if opt:
        ov = (sp.get("options") or {}).get(opt)
        if ov is None and option:
            raise SpellError(f"{sp['name']} has no option {option!r}; options: {', '.join(sp.get('options') or {})}")
        if ov:
            for k2, v in ov.items():
                if k2 in ("damage_type", "on_hit_extra"):
                    continue
                sp[k2] = v
            if ov.get("damage_type"):
                for e in sp.get("effects") or []:
                    if e.get("damage"):
                        e["damage"]["type"] = ov["damage_type"]
            if ov.get("on_hit_extra"):
                sp.setdefault("on_hit", {}).setdefault("ops", []).append(ov["on_hit_extra"])
        sp["option"] = opt
    return sp


def build_custom(name="Custom effect", shape="sphere", size=20, duration="instant", concentration=False, damage=None, dtype="force", save=None, half=True, condition=None,
                 cond_duration=None, difficult=False, obscure=None, light=None, flammable=None, hidden=False, when="cast", level=0, tags=None, wall_hp=None, blocks=False,
                 sym="*", color=(200, 120, 255), per_level=None, no_feature=False, push=None):
    """The narrator's one-off creator: every field optional, so legacy / homebrew / invented spells always work."""
    props = {"color": list(color), "tags": list(tags or []) + ["custom"]}
    if difficult: props["difficult"] = True
    if obscure: props["obscure"] = obscure
    if light: props["light"] = ({"bright": 20, "dim": 20} if light == "bright" else light)
    if flammable: props["flammable"] = flammable
    if blocks or wall_hp:
        props.update(blocks_move=True, blocks_los=True)
    if wall_hp:
        props.update(hp=int(wall_hp), ac=15, material="stone", size="Large")
    whens = [w for w in re.split(r"[,\s]+", when) if w] if isinstance(when, str) else list(when)
    eff = {"when": whens, "once_per_turn": True}
    if save:
        eff["save"] = {"ability": save[:3].lower(), "half": bool(half) and bool(damage)}
    if damage:
        eff["damage"] = {"dice": damage, "type": dtype}
        if per_level: eff["damage"]["per_level"] = per_level
    ops = []
    if condition:
        for cn in re.split(r"[,\s]+", condition):
            if cn:
                ops.append({"status": cn, "duration": cond_duration, "link": cond_duration is None and duration not in ("instant", "")})
    if push:
        ops.append({"push": int(push)})
    if ops:
        eff["on_fail" if save else "on_always"] = ops
    sp = {"name": name, "level": level, "school": "homebrew", "src": "free-form (narrator)", "verified": False, "key": "custom", "concentration": bool(concentration), "duration": duration, "origin": "point",
          "shape": {"type": shape, "size_ft": int(size), "centered": shape == "cube", "width_ft": 5}, "text": "free-form area effect"}
    if not no_feature and (props.keys() - {"color", "tags"}):
        sp["spawn"] = [{"name": name.lower(), "sym": sym, "cells": "area", "hidden": hidden, "props": props}]
    if damage or save or ops:
        sp["effects"] = [eff]
    return sp


# ------------------------------------------------------------------ small helpers
def effects(enc):
    return enc.setdefault(KEY, [])


def live(enc):
    return [e for e in effects(enc) if not e.get("ended")]


def get_effect(enc, eid):
    for e in effects(enc):
        if e["id"] == eid or e["id"] == str(eid).lower():
            return e
    raise SpellError(f"no spell effect {eid!r}; `spellfx list` shows the live ones")


def _creature_cells(ctx, c):
    return ctx.fpc(c) if c.get("pos") else []


def _caster(ctx, ref):
    if ref is None or str(ref).lower() in NARRATOR:
        return None
    return ctx.creature(ref)


def _cell_of(ctx, ref):
    """cell label or a creature id/name -> cell"""
    if ref is None:
        return None
    s = str(ref)
    try:
        grid.parse(s.upper())
        return s.upper()
    except Exception:
        c = ctx.creature(s)
        if not c.get("pos"):
            raise SpellError(f"{c['name']} is not on the board")
        return c["pos"]


def toward_cell(origin, d):
    if d is None:
        return None
    s = str(d).upper()
    if s in COMPASS:
        dx, dy = COMPASS[s]
        c0, r0 = grid.parse(origin)
        last = origin
        for i in range(1, 40):
            if not grid.in_bounds(c0 + dx * i, r0 + dy * i):
                break
            last = grid.label(c0 + dx * i, r0 + dy * i)
        return last
    grid.parse(s)
    return s


def tier(level):
    return 1 + (level >= 5) + (level >= 11) + (level >= 17)


def scaled_dice(d, spell_level, cast_level, char_level):
    """-> dice expression or None. cantrip: x1/2/3/4 at 1/5/11/17; cantrip_tiers: explicit counts per tier; per_level: added per slot above the spell's level."""
    m = re.match(r"(\d+)d(\d+)", d["dice"])
    n, s = int(m.group(1)), int(m.group(2))
    if d.get("cantrip"):
        n *= tier(char_level)
    if d.get("cantrip_tiers"):
        n = d["cantrip_tiers"][tier(char_level) - 1]
        if n == 0:
            return None
    if d.get("per_level") and cast_level > spell_level:
        pm = re.match(r"(\d+)d(\d+)", d["per_level"])
        n += (cast_level - spell_level) * int(pm.group(1))
        s = int(pm.group(2)) or s
    return f"{n}d{s}"


def _water_cells(enc):
    out = set()
    for f in BF.feats(enc):
        p = BF.props(f)
        if f["type"] in WATER_TYPES or "water" in (p.get("tags") or []) or p.get("deep_water") or p.get("shallow"):
            out |= set(f["cells"])
    return out


def _fid_set(eff):
    return set(eff.get("features") or [])


# ------------------------------------------------------------------ area
def area_of(ctx, sp, origin, toward, size_ft, caster):
    st = sp.get("shape") or {}
    t = st.get("type", "sphere")
    enc, rules = ctx.enc, ctx.rules
    if t in ("none", "targets"):
        return []
    if t == "point":
        return [origin]
    if t == "cube" and st.get("centered", True):
        n = max(1, size_ft // 5)
        oc, orow = grid.parse(origin)
        x0, y0 = oc - (n - 1) // 2, orow - (n - 1) // 2
        cells = [grid.label(c, r) for c in range(x0, x0 + n) for r in range(y0, y0 + n) if grid.in_bounds(c, r)]
        terr = enc.get("terrain") or {}
        return [c for c in cells if grid.terrain_at(terr, c) != "wall" and (c == origin or not grid.line_of_effect_blocked(origin, c, terr))]
    if t == "wall":
        res = board.aoe(enc, rules, "line", origin, size_ft, toward=toward, width_ft=st.get("width_ft", 5))
        return [origin] + [c for c in res["cells"] if c != origin]
    if t == "targets":
        return []
    res = board.aoe(enc, rules, t, origin, size_ft, toward=toward, width_ft=st.get("width_ft", 5))
    return res["cells"]


def aoe_spec(sp, origin, toward, size_ft):
    """The board.py template spec that reproduces this area, for enc['board']['aoe'] (so boardrender draws it with NO hook), or None."""
    st = sp.get("shape") or {}
    t = st.get("type")
    if t == "sphere":
        return {"shape": "sphere", "origin": origin, "size_ft": size_ft}
    if t in ("cone", "line"):
        return {"shape": t, "origin": origin, "size_ft": size_ft, "toward": toward, "width_ft": st.get("width_ft", 5)}
    if t == "wall":
        return {"shape": "line", "origin": origin, "size_ft": size_ft, "toward": toward, "width_ft": st.get("width_ft", 5)}
    if t == "cube" and st.get("centered", True):
        n = max(1, size_ft // 5)
        oc, orow = grid.parse(origin)
        c0, r0 = max(0, oc - (n - 1) // 2), max(0, orow - (n - 1) // 2)
        return {"shape": "cube", "origin": grid.label(c0, r0), "size_ft": size_ft, "toward": grid.label(min(grid.COLS - 1, c0 + 1), r0)}
    return None


def affected(ctx, eff, cells, c_filter=True):
    caster = ctx.enc["combatants"].get(eff.get("caster")) if eff.get("caster") else None
    out = ctx.in_cells(cells)
    res = []
    for c in out:
        if c_filter and not _passes(eff, c, caster):
            continue
        res.append(c)
    return res


def _passes(eff, c, caster):
    d = eff.get("def") or {}
    if d.get("exclude_caster") and caster and c["id"] == caster["id"]:
        return False
    af = d.get("affects", "all")
    if af == "enemies" and caster:
        return c["side"] != caster["side"]
    if af == "allies" and caster:
        return c["side"] == caster["side"]
    if af == "not_caster" and caster:
        return c["id"] != caster["id"]
    return True


# ------------------------------------------------------------------ line of sight with obscurement (Fog Cloud, Darkness, ...)
def sight(enc, a, b, rules=None):
    """boardfeat.sight plus heavy obscurement: a heavily obscured cell on the line (or the target's cell) hides what is behind it, so `sees` is False."""
    s = BF.sight(enc, a, b, rules)
    blockers = []
    for cell in BF.supercover(a, b) + [b]:
        if cell == a:
            continue
        for f in BF.at(enc, cell):
            if BF.props(f).get("obscure") == "heavy":
                blockers.append({"cell": cell, "feature": f["id"], "name": BF.label_of(f)})
                break
    s["sees"] = bool(s["los"] and not blockers)
    s["heavy_obscurement"] = blockers
    return s


def overlay_cells(enc, dm=False):
    """For the board renderer: [{id,name,cells,color,sym,hidden}] for every live spell feature (hidden ones only when dm)."""
    out = []
    for f in BF.feats(enc):
        if (f.get("state") or {}).get("sfx") is None:
            continue
        if f.get("hidden") and not dm:
            continue
        p = BF.props(f)
        out.append({"id": f["id"], "effect": f["state"]["sfx"], "name": BF.label_of(f), "cells": list(f["cells"]), "color": tuple(p.get("color") or (200, 120, 255)), "sym": p.get("sym", "*"),
                    "hidden": bool(f.get("hidden"))})
    return out


# ------------------------------------------------------------------ element interactions
def _strip_cells(ctx, f, cells):
    """Take cells out of a feature (removing it when empty) and keep the owning spell effect's cell list honest."""
    keep = [c for c in f["cells"] if c not in cells]
    sid = (f.get("state") or {}).get("sfx")
    if keep:
        f["cells"] = keep
        BF.sync_terrain(ctx.enc)
    else:
        BF.remove_feature(ctx.enc, f)
    if sid:
        for e in effects(ctx.enc):
            if e["id"] == sid and not e.get("ended"):
                if e.get("features"):
                    e["features"] = [x for x in e["features"] if any(g["id"] == x for g in BF.feats(ctx.enc))]
                    e["cells"] = sorted({c for g in BF.feats(ctx.enc) if g["id"] in e["features"] for c in g["cells"]})
                    if not e["features"] and (e["def"].get("spawn")):
                        _finish(ctx, e, "its area was destroyed")


def douse(ctx, cells):
    cells = set(cells)
    ev = []
    for f in list(BF.feats(ctx.enc)):
        hit = [c for c in f["cells"] if c in cells]
        if not hit:
            continue
        tags = set(BF.props(f).get("tags") or [])
        if f["type"] == "fire" or "fire" in tags:
            _strip_cells(ctx, f, hit)
            ev.append({"doused": f["id"], "cells": hit})
        elif (f.get("state") or {}).get("burning", 0) > 0:
            f["state"]["burning"] = 0
            ev.append({"doused": f["id"], "cells": hit})
    for c in ctx.in_cells(cells):
        if c.get("burning"):
            c["burning"] = False
            SF.remove(ctx, c, key="burning", why="doused")
            ev.append({"doused": c["id"]})
    if ev:
        ctx.say("Water hisses on the flames and douses them.")
    return ev


def elements_hit(ctx, element, cells, source_eid=None, amount=None, caster=None):
    """The interaction table. fire: ignites flammable features, burns webs away (2d4 to anyone caught), melts ice, hurts ice walls. cold: freezes water to ice.
    water: douses fire. -> list of events."""
    enc, cells, ev = ctx.enc, set(cells), []
    if element in ("fire", "fire_ignite"):
        for f in list(BF.feats(enc)):
            if (f.get("state") or {}).get("sfx") == source_eid and source_eid:
                continue
            hit = [c for c in f["cells"] if c in cells]
            if not hit:
                continue
            p = BF.props(f)
            tags = set(p.get("tags") or [])
            if "web" in tags or f["type"] == "webbing":
                caught = ctx.in_cells(hit)
                web_eid = (f.get("state") or {}).get("sfx")
                _strip_cells(ctx, f, hit)
                for c in caught:
                    n = ctx.roll("2d4", c["id"], "burning web")
                    SF_hurt(ctx, c, "fire", n, "spell:burning_web")
                    for r in [r for r in SF.fx(c) if (r.get("data") or {}).get("effect") == web_eid and r["key"] == "restrained"]:
                        SF.remove(ctx, c, rec_id=r["id"], why="web burned away")
                    ctx.say(f"The web around {c['name']} flares away: {n} fire.")
                ev.append({"web_burned": hit, "creatures": [c["id"] for c in caught]})
                ctx.say("The webs burn away.")
            elif "ice_wall" in tags and amount:
                BF.damage_feature(ctx, f, amount * 2, "fire", source="spell fire")
                ev.append({"ice_wall_hit": f["id"]})
            elif "ice" in tags or f["type"] == "ice":
                _strip_cells(ctx, f, hit)
                BF.add_feature(enc, "shallow_water", hit)
                ev.append({"melted": hit})
                ctx.say("The ice melts into slush and shallow water.")
            elif BF.flam_of(f) != "none" and not BF.is_burning(f):
                if BF.ignite(ctx, f, why=f"{element}"):
                    ev.append({"ignited": f["id"], "name": BF.label_of(f)})
    elif element == "cold":
        for f in list(BF.feats(enc)):
            if (f.get("state") or {}).get("sfx") == source_eid and source_eid:
                continue
            hit = [c for c in f["cells"] if c in cells]
            if hit and (f["type"] in WATER_TYPES or "water" in (BF.props(f).get("tags") or [])) and f["type"] != "ice":
                _strip_cells(ctx, f, hit)
                BF.add_feature(enc, "sfx_area", hit, name="ice", props_over=copy.deepcopy(ICE_PROPS))
                ev.append({"frozen": hit})
                ctx.say("The water freezes to slick, difficult ice.")
    elif element == "water":
        ev += douse(ctx, cells)
    return ev


def SF_hurt(ctx, c, typ, amount, source):
    return SF.hurt(ctx, c, typ, amount, source)


# ------------------------------------------------------------------ running an effect on creatures
def _need_saves(ctx, creatures, save, dc, why):
    items = []
    if not save:
        return items
    for c in creatures:
        if ctx.player_rolled(c) and c["id"] not in ctx.save_d20:
            items.append({"who": c["id"], "kind": "save", "ability": save["ability"], "dc_dm_only": dc, "reason": why})
    return items


def _status_op(ctx, eff, c, op, dc):
    caster = eff.get("caster")
    link = op.get("link")
    dur = op.get("duration")
    if dur is None and link:
        dur = eff.get("remaining")
    data_ = {"effect": eff["id"]} if link or op.get("effect") else {}
    if op.get("escape_dc"):
        data_.update(escape_dc=dc, escape_ability=op.get("escape_ability", "str"))
    over = {}
    if op.get("on_move"):
        om = dict(op["on_move"])
        if om.get("damage_cantrip"):
            tr = tier(int((ctx.enc["combatants"].get(caster) or {}).get("level") or 1)) + om.get("tier_plus", 0) - 1
            m = re.match(r"(\d+)d(\d+)", om["damage_cantrip"])
            om["damage"] = f"{int(m.group(1)) * max(1, tr)}d{m.group(2)}"
        over["on_move"] = om
        over["trigger"] = "on_move"
    r = SF.apply(ctx, c, op["status"], source=eff["name"], by=caster, duration=dur, conc_by=caster if (link and eff.get("concentration")) else None,
                 data_=data_, ends=op.get("ends"), spec_over=over or None)
    return r


def _do_ops(ctx, eff, c, ops, dc, out):
    for op in ops or []:
        if "status" in op:
            r = _status_op(ctx, eff, c, op, dc)
            if r.get("applied"):
                out.setdefault("conditions", []).append(op["status"])
        elif "push" in op:
            origin = (ctx.enc["combatants"].get(eff.get("caster")) or {}).get("pos") or eff.get("origin")
            if origin and origin != c["pos"]:
                res = BF.forced_move(ctx, c, int(op["push"]), from_cell=origin, source=eff["name"])
                out["pushed"] = res["path"]
        elif "pull_to_origin" in op:
            o = eff.get("origin")
            if o and o != c["pos"]:
                (oc, orow), (cc, cr) = grid.parse(o), grid.parse(c["pos"])
                d = ((oc > cc) - (oc < cc), (orow > cr) - (orow < cr))
                res = BF.forced_move(ctx, c, int(op["pull_to_origin"]), direction=d, source=eff["name"])
                out["pulled"] = res["path"]


def run_effect(ctx, eff, e, creatures, phase, shared_amount=None):
    """Resolve ONE effect clause for the given creatures. Single shared damage roll when `shared_amount` is None and phase == 'cast' (2024 area rule), else per creature.
    -> list of per-creature result dicts."""
    sp = eff["def"]
    cast_level = eff.get("level") or sp.get("level", 0)
    caster = ctx.enc["combatants"].get(eff.get("caster"))
    clv = int((caster or {}).get("level") or 1)
    dc = eff.get("dc") or 13
    sv = e.get("save")
    expr = scaled_dice(e["damage"], sp.get("level", 0), cast_level, clv) if e.get("damage") else None
    shared = None
    if expr and phase == "cast" and shared_amount is None and creatures:
        shared = ctx.roll(expr, eff.get("caster") or "spell", sp["name"])
    out = []
    for c in creatures:
        row = {"id": c["id"], "name": c["name"], "side": c["side"]}
        ok = None
        if sv:
            ok = ctx.save(c, sv["ability"], dc, sp["name"])
            row["save"] = {"ability": sv["ability"], "success": ok, "dc_dm_only": dc}
        if expr:
            amt = shared if shared is not None else ctx.roll(expr, eff.get("caster") or "spell", sp["name"])
            if ok is True:
                amt = amt // 2 if sv.get("half") else 0
            if e.get("damage_on") == "fail" and ok is True:
                amt = 0
            if amt > 0:
                got = SF_hurt(ctx, c, e["damage"]["type"], amt, f"spell:{sp.get('key', 'custom')}")
                row["damage"] = {"rolled": amt, "type": e["damage"]["type"], "applied": got}
                ctx.say(f"{c['name']} takes {amt} {e['damage']['type']}" + (" (saved, half)" if ok else "") + ".")
        if ok is False:
            _do_ops(ctx, eff, c, e.get("on_fail"), dc, row)
        elif ok is True:
            _do_ops(ctx, eff, c, e.get("on_success"), dc, row)
        _do_ops(ctx, eff, c, e.get("on_always"), dc, row)
        out.append(row)
    return out


# ------------------------------------------------------------------ effect lifecycle
def _new_id(enc):
    enc["spell_seq"] = enc.get("spell_seq", 0) + 1
    return f"s{enc['spell_seq']}"


def _spawn(ctx, eff, cells, origin):
    sp = eff["def"]
    made = []
    wet = _water_cells(ctx.enc)
    for s in sp.get("spawn") or []:
        mode = s.get("cells", "area")
        use = [origin] if mode == "origin" else list(cells)
        props_ = copy.deepcopy(s.get("props") or {})
        tags = props_.get("tags") or []
        if "fire" in tags and s.get("type") is None:
            use = [c for c in use if c not in wet]
        if not use:
            continue
        props_["sym"] = s.get("sym", "*")
        props_["desc"] = props_.get("desc") or sp.get("text", "")[:80]
        chunks = [use]
        if s.get("panel_cells"):
            n = int(s["panel_cells"])
            chunks = [use[i:i + n] for i in range(0, len(use), n)]
        for ch in chunks:
            f = BF.add_feature(ctx.enc, s.get("type") or "sfx_area", ch, hidden=bool(s.get("hidden")) or None, name=s.get("name"), props_over=props_,
                               state={"sfx": eff["id"], "sfx_mode": mode})
            made.append(f)
    eff["features"] = [f["id"] for f in made]
    return made


def _dispel(ctx, sp, origin, level_ok):
    d = sp.get("dispels")
    if not d:
        return []
    ev = []
    radius = int(d.get("radius_ft") or max([int((s.get("props") or {}).get("light", {}).get("bright", 0)) for s in sp.get("spawn") or [] if isinstance((s.get("props") or {}).get("light"), dict)] or [0]))
    zone = {c for c in (grid.label(a, b) for a in range(grid.COLS) for b in range(grid.ROWS)) if grid.dist_ft(origin, c) <= radius}
    for e in live(ctx.enc):
        if d["tag"] in [t for s in e["def"].get("spawn") or [] for t in (s.get("props") or {}).get("tags", [])] and int(e["def"].get("level", 0)) <= d["max_level"]:
            hit = [c for c in e["cells"] if c in zone]
            if not hit:
                continue
            for fid in list(e.get("features") or []):
                f = next((g for g in BF.feats(ctx.enc) if g["id"] == fid), None)
                if f:
                    _strip_cells(ctx, f, [c for c in f["cells"] if c in zone])
            ev.append({"dispelled": e["id"], "name": e["name"], "cells": hit})
            ctx.say(f"{e['name']} is dispelled where the light reaches.")
    return ev


def _mirror_aoe(ctx, eff):
    spec = eff.get("aoe_spec")
    if not spec or not eff["def"].get("spawn"):
        return
    b = ctx.enc.setdefault("board", {})
    b.setdefault("aoe", []).append({**spec, "sfx": eff["id"]})


def _unmirror(ctx, eid):
    b = ctx.enc.get("board")
    if isinstance(b, dict) and b.get("aoe"):
        b["aoe"] = [a for a in b["aoe"] if not (isinstance(a, dict) and a.get("sfx") == eid)]


def _finish(ctx, eff, why, drop_conc=True):
    """End an effect: features, statuses it created, board mirror; concentration released unless the caller already did."""
    if eff.get("ended"):
        return
    eff["ended"] = True
    eff["ended_why"] = why
    for fid in list(eff.get("features") or []):
        f = next((g for g in BF.feats(ctx.enc) if g["id"] == fid), None)
        if f:
            BF.remove_feature(ctx.enc, f)
    SF.remove_by_effect(ctx, eff["id"], why=why)
    for c in ctx.enc["combatants"].values():
        for r in [r for r in SF.fx(c) if (r.get("data") or {}).get("presence") == eff["id"]]:
            SF.remove(ctx, c, rec_id=r["id"], why=why)
    _unmirror(ctx, eff["id"])
    BF.sync_terrain(ctx.enc)
    ctx.fact("SPELL_EFFECT_ENDED", effect=eff["id"], spell=eff["name"], why=why)
    ctx.say(f"{eff['name']} ends ({why}).")
    cas = ctx.enc["combatants"].get(eff.get("caster"))
    if drop_conc and eff.get("concentration") and cas and cas.get("concentrating") == eff["name"]:
        if not any(e for e in live(ctx.enc) if e.get("caster") == cas["id"] and e["name"] == eff["name"]):
            SF.end_concentration(ctx, cas, why)


def end_effect(ctx, eid, why="ended"):
    eff = get_effect(ctx.enc, eid)
    _finish(ctx, eff, why)
    return eff


def end_for_caster(ctx, caster, why="concentration lost", quiet=False):
    """Hook target for statusfx.end_concentration: end every concentration effect this creature holds."""
    n = 0
    for e in live(ctx.enc):
        if e.get("caster") == caster["id"] and e.get("concentration"):
            _finish(ctx, e, why, drop_conc=False)
            n += 1
    return n


def reconcile(ctx):
    """Cheap consistency pass (run by tick/list): orphaned concentration effects end, caster-anchored areas follow the caster, presence statuses are synced."""
    ev = []
    for e in live(ctx.enc):
        cas = ctx.enc["combatants"].get(e.get("caster"))
        if e.get("concentration") and cas is not None:
            if cas.get("dead") or cas.get("concentrating") != e["name"]:
                _finish(ctx, e, "caster no longer concentrating" if not cas.get("dead") else "caster died", drop_conc=False)
                ev.append({"ended": e["id"]})
                continue
        if e["def"].get("anchor") == "caster" and cas is not None and cas.get("pos") and cas["pos"] != e.get("origin"):
            relocate(ctx, e, cas["pos"])
            ev.append({"moved": e["id"], "to": cas["pos"]})
    sync_presence(ctx)
    return ev


def relocate(ctx, eff, new_origin, toward=None):
    sp = eff["def"]
    cells = area_of(ctx, sp, new_origin, toward or eff.get("toward"), eff["size_ft"], ctx.enc["combatants"].get(eff.get("caster")))
    eff["origin"], eff["cells"] = new_origin, cells
    for fid in eff.get("features") or []:
        f = next((g for g in BF.feats(ctx.enc) if g["id"] == fid), None)
        if f:
            mode = (f.get("state") or {}).get("sfx_mode", "area")
            f["cells"] = [new_origin] if mode == "origin" else list(cells)
    _unmirror(ctx, eff["id"])
    eff["aoe_spec"] = aoe_spec(sp, new_origin, eff.get("toward"), eff["size_ft"])
    _mirror_aoe(ctx, eff)
    BF.sync_terrain(ctx.enc)


def sync_presence(ctx):
    """Silence-style statuses that exist only while a creature stands inside."""
    for e in live(ctx.enc):
        pres = e["def"].get("presence")
        if not pres:
            continue
        inside = {c["id"] for c in affected(ctx, e, e["cells"])}
        for c in ctx.live():
            has = [r for r in SF.fx(c) if (r.get("data") or {}).get("presence") == e["id"]]
            if c["id"] in inside and not has:
                for p in pres:
                    SF.apply(ctx, c, p["status"], source=e["name"], by=e.get("caster"), duration=None, data_={"presence": e["id"]}, stacking="independent")
            elif c["id"] not in inside and has:
                for r in has:
                    SF.remove(ctx, c, rec_id=r["id"], why="left the area")


# ------------------------------------------------------------------ cast
def _need_all(ctx, eff_def, creatures, dc, level_args=None):
    items = []
    for e in eff_def.get("effects") or []:
        if "cast" in e["when"]:
            items += _need_saves(ctx, creatures, e.get("save"), dc, eff_def["name"])
    seen, uniq = set(), []
    for i in items:
        if i["who"] not in seen:
            seen.add(i["who"]); uniq.append(i)
    return uniq


def _origin_for(ctx, sp, caster, origin):
    o = sp.get("origin", "point")
    if o == "self":
        if not caster:
            if origin is None:
                raise SpellError("a narrator-cast self-origin spell needs --origin")
            return _cell_of(ctx, origin)
        return caster["pos"]
    if origin is None:
        if caster and o == "creature":
            return caster["pos"]
        raise SpellError(f"{sp['name']} needs --origin CELL (or a creature id)")
    return _cell_of(ctx, origin)


def cast(ctx, caster_ref, spell_key, origin=None, toward=None, level=None, targets=None, option=None, dc=None, to=None, length=None, custom=None, side=None,
         hit=None, atk_d20=None, atk_bonus=None, force_range=False):
    """Cast (spawn + resolve). -> dict (effect, features, affected, events, warnings). Raises NeedsRoll (nothing changed) when a PC must roll."""
    sp = spell_def(spell_key, option=option, custom=custom)
    enc = ctx.enc
    caster = _caster(ctx, caster_ref)
    lvl = int(level) if level is not None else int(sp.get("level", 0))
    base = int(sp.get("level", 0))
    warnings = []
    if caster and not caster.get("pos"):
        raise SpellError(f"{caster['name']} is not on the board")
    if dc is None:
        dc = (caster or {}).get("spell_dc")
    if dc is None:
        dc = 13
        warnings.append("no spell save DC given or on the sheet: used DC 13 (pass --dc)")
    if sp.get("reposition"):
        return _reposition(ctx, caster, sp, to, warnings)
    if sp.get("attack"):
        return _attack_spell(ctx, caster, sp, targets, option, dc, lvl, hit, atk_d20, atk_bonus, warnings)
    o = _origin_for(ctx, sp, caster, origin)
    if sp.get("range_ft") and caster and sp.get("origin") == "point" and grid.dist_ft(caster["pos"], o) > sp["range_ft"] and not force_range:
        warnings.append(f"{o} is {grid.dist_ft(caster['pos'], o)} ft away; range is {sp['range_ft']} ft (table adjustable; --force-range silences this)")
    shape = sp.get("shape") or {}
    size = int(length or shape.get("size_ft") or 0) + int(shape.get("per_level_ft", 0)) * max(0, lvl - base)
    tw = toward_cell(o, toward) if (toward and shape.get("type") in ("cone", "line", "wall", "cube")) else None
    if shape.get("type") in ("cone", "line", "wall") and tw is None:
        raise SpellError(f"{sp['name']} needs --dir (a compass letter like E or a target cell)")
    cells = []
    creatures = []
    if shape.get("type") == "targets":
        refs = [t for t in (targets or [])]
        if not refs:
            raise SpellError(f"{sp['name']} needs --target id[,id...]")
        creatures = [ctx.creature(t) for t in refs][: int(shape.get("max", 1))]
    else:
        cells = area_of(ctx, sp, o, tw, size, caster)
    eff = {"id": "?", "spell": sp.get("key", "custom"), "name": sp["name"], "caster": caster["id"] if caster else None, "level": lvl, "dc": dc,
           "concentration": bool(sp.get("concentration")), "origin": o, "toward": tw, "size_ft": size, "cells": cells, "features": [], "option": sp.get("option"),
           "created_round": enc.get("round", 0), "ended": False, "def": {k: v for k, v in sp.items() if k != "text"}}
    dur = SF.parse_duration(sp.get("duration"))
    eff["remaining"] = dur["rounds"] if dur["unit"] not in ("instant", "manual") else None
    eff["duration_text"] = dur["text"]
    instant = dur["unit"] == "instant"
    # who is affected at cast
    pool = creatures if shape.get("type") == "targets" else affected(ctx, eff, cells)
    if sp.get("exclude_caster") and caster:
        pool = [c for c in pool if c["id"] != caster["id"]]
    need = _need_all(ctx, {"effects": sp.get("effects"), "name": sp["name"]}, pool, dc)
    if need:
        raise BF.NeedsRoll(need)
    # ---- point of no return: mutate
    eff["id"] = _new_id(enc)
    facts0 = len(ctx.facts)
    if caster and eff["concentration"]:
        SF.begin_concentration(ctx, caster, sp["name"])
    result = {"effect": eff["id"], "spell": sp["name"], "level": lvl, "origin": o, "shape": shape.get("type"), "size_ft": size, "affected": [], "events": [], "warnings": warnings,
              "concentration": eff["concentration"], "duration": dur["text"], "dc_dm_only": dc}
    amount = None
    for idx, e in enumerate(sp.get("effects") or []):
        if "cast" not in e["when"]:
            continue
        rows = run_effect(ctx, eff, e, pool, "cast")
        result["affected"] += rows
        amount = max([r["damage"]["rolled"] for r in rows if r.get("damage")] or [0]) or amount
    for el in sp.get("elements") or []:
        result["events"] += elements_hit(ctx, el, cells, source_eid=eff["id"], amount=amount, caster=caster)
    if sp.get("remove_water"):
        for f in list(BF.feats(enc)):
            hit_ = [c for c in f["cells"] if c in set(cells)]
            if hit_ and (f["type"] in WATER_TYPES or "water" in (BF.props(f).get("tags") or [])):
                _strip_cells(ctx, f, hit_)
                result["events"].append({"parted": hit_})
    if sp.get("destroy_tags"):
        for f in list(BF.feats(enc)):
            hit_ = [c for c in f["cells"] if c in set(cells)]
            tags = set(BF.props(f).get("tags") or [])
            if hit_ and (tags & set(sp["destroy_tags"]) or f["type"] in ("fog",) + WATER_TYPES):
                _strip_cells(ctx, f, hit_)
                result["events"].append({"destroyed": f["id"], "cells": hit_})
    result["events"] += _dispel(ctx, sp, o, True)
    made = _spawn(ctx, eff, cells, o)
    if sp.get("spawn") and not made and not instant:
        warnings.append("nothing could be placed (the area is water or off the map)")
    if side and shape.get("type") == "wall" and side.upper() in COMPASS:
        v = COMPASS[side.upper()]
        hot = set()
        for cl in cells:
            c0, r0 = grid.parse(cl)
            for i in (1, 2):
                if grid.in_bounds(c0 + v[0] * i, r0 + v[1] * i):
                    hot.add(grid.label(c0 + v[0] * i, r0 + v[1] * i))
        eff["hot_side"] = sorted(hot - set(cells))
        result["hot_side"] = eff["hot_side"]
    result["features"] = [{"id": f["id"], "type": f["type"], "name": BF.label_of(f), "cells": f["cells"], "hidden": f.get("hidden", False)} for f in made]
    eff["aoe_spec"] = aoe_spec(sp, o, tw, size)
    keep = (bool(made) or bool(sp.get("presence")) or eff["concentration"] or bool(sp.get("anchor")) or bool(sp.get("strike"))
            or any(w in e["when"] for e in sp.get("effects") or [] for w in ("enter", "start", "end"))) and not instant
    if keep:
        effects(enc).append(eff)
        _mirror_aoe(ctx, eff)
        if sp.get("presence"):
            sync_presence(ctx)
        BF.sync_terrain(enc)
        result["remaining_rounds"] = eff["remaining"]
    else:
        result["effect"] = None
        enc["spell_seq"] = max(0, enc.get("spell_seq", 1) - 1)
    if sp.get("strike") and targets and keep:
        result["strike"] = strike(ctx, eff["id"], targets[0], atk_d20=atk_d20, atk_bonus=atk_bonus, hit=hit)
    result["summary"] = " ".join(ctx.lines) or f"{sp['name']} cast."
    ctx.fact("SPELL_CAST", effect=result["effect"], spell=sp["name"], caster=eff["caster"], origin=o, cells=len(cells))
    return result


def _reposition(ctx, caster, sp, to, warnings):
    if not caster:
        raise SpellError("only a creature can teleport")
    if not to:
        raise SpellError(f"{sp['name']} needs --to CELL")
    dest = to.upper()
    grid.parse(dest)
    ft = grid.dist_ft(caster["pos"], dest)
    maxft = sp["reposition"]["teleport_ft"]
    if ft > maxft:
        raise SpellError(f"{dest} is {ft} ft away; {sp['name']} reaches {maxft} ft")
    if dest in {cell for o in ctx.live() if o["id"] != caster["id"] for cell in ctx.fpc(o)}:
        raise SpellError(f"{dest} is occupied")
    if dest in BF.blocked_cells(ctx.enc) or grid.terrain_at(ctx.enc.get("terrain") or {}, dest) == "wall":
        raise SpellError(f"{dest} is solid")
    prev = caster["pos"]
    caster["pos"] = dest
    BF.enter_cell(ctx, caster, dest, forced=True, prev=None)
    trig = trigger(ctx, caster, "enter", dest, internal=True)
    ctx.say(f"{caster['name']} vanishes in silver mist and reappears at {dest}.")
    ctx.fact("TELEPORTED", who=caster["id"], frm=prev, to=dest)
    return {"effect": None, "spell": sp["name"], "moved": {"from": prev, "to": dest}, "affected": [], "events": trig, "warnings": warnings, "summary": " ".join(ctx.lines)}


# ------------------------------------------------------------------ attack spells (Ray of Frost, Eldritch Blast, Booming Blade, tentacle strike)
def _atk_bonus(caster, dc, given):
    if given is not None:
        return int(given)
    if caster and caster.get("spell_attack") is not None:
        return int(caster["spell_attack"])
    return int(dc) - 8


def _attack_once(ctx, caster, target, atk, bonus, d20, hit_forced, dc_for=None):
    """-> {hit,crit,natural,total,ac,cover}. hit_forced True/False skips the roll (the attack was resolved elsewhere)."""
    if hit_forced is not None:
        return {"hit": bool(hit_forced), "crit": False, "natural": None, "forced": True}
    sg = BF.sight(ctx.enc, caster["pos"], target["pos"], ctx.rules) if caster and caster.get("pos") and target.get("pos") else {"bonus": {"ac": 0}, "cover": None}
    cover = sg["bonus"]["ac"]
    if cover is None:
        return {"hit": False, "crit": False, "natural": None, "total": None, "ac": target["ac"], "cover": "total", "note": "total cover"}
    expr = f"d20{bonus:+d}" if bonus else "d20"
    ac = target["ac"] + cover
    if d20 is not None:
        res = ctx.r.player_roll(expr, d20, who=caster["id"], context=f"spell attack vs {target['name']}")
    else:
        res = ctx.r.roll(expr, who=caster["id"], context=f"spell attack vs {target['name']}")
    nat = res.get("natural")
    ok = (nat == 20) or (nat != 1 and res["total"] >= ac)
    return {"hit": ok, "crit": nat == 20, "natural": nat, "total": res["total"], "cover": sg["cover"]}


def _attack_spell(ctx, caster, sp, targets, option, dc, lvl, hit, atk_d20, atk_bonus, warnings):
    if not caster:
        raise SpellError("attack spells need a creature caster")
    if not targets:
        raise SpellError(f"{sp['name']} needs --target id[,id...]")
    cl = int(caster.get("level") or 1)
    tl = [ctx.creature(t) for t in targets]
    if sp["attack"].get("beams") == "cantrip":
        seq = [tl[i % len(tl)] for i in range(tier(cl))]
    else:
        seq = tl[: int(sp["shape"].get("max", 1))]
    faces = list(atk_d20 or [])
    if hit is None and ctx.player_rolled(caster) and len(faces) < len(seq):
        raise BF.NeedsRoll([{"who": caster["id"], "kind": "attack", "reason": f"{sp['name']} ({len(seq)} attack{'s' if len(seq) > 1 else ''})", "count": len(seq)}])
    bonus = _atk_bonus(caster, dc, atk_bonus)
    eff = {"id": "-", "name": sp["name"], "caster": caster["id"], "def": sp, "level": lvl, "dc": dc, "origin": caster["pos"], "concentration": False, "remaining": None}
    out = {"effect": None, "spell": sp["name"], "beams": len(seq), "affected": [], "events": [], "warnings": warnings}
    h = sp.get("on_hit") or {}
    for i, t in enumerate(seq):
        a = _attack_once(ctx, caster, t, sp["attack"], bonus, faces[i] if i < len(faces) else None, hit)
        row = {"id": t["id"], "name": t["name"], "side": t["side"], "attack": {k: v for k, v in a.items() if k in ("hit", "crit", "natural", "total", "forced")}}
        if a["hit"]:
            if h.get("damage"):
                expr = scaled_dice(h["damage"], sp.get("level", 0), lvl, cl)
                if expr:
                    r = ctx.r.roll(expr, who=caster["id"], context=sp["name"], crit=a.get("crit", False))
                    got = SF_hurt(ctx, t, h["damage"]["type"], r["total"], f"spell:{sp.get('key')}")
                    row["damage"] = {"rolled": r["total"], "type": h["damage"]["type"], "applied": got}
                    ctx.say(f"{sp['name']} hits {t['name']} for {r['total']} {h['damage']['type']}" + (" (critical)" if a.get("crit") else "") + ".")
            for op in h.get("status") or []:
                _status_op(ctx, eff, t, op, dc)
                row.setdefault("conditions", []).append(op["status"])
            for op in h.get("ops") or []:
                _do_ops(ctx, eff, t, [op], dc, row)
            for el in sp.get("elements") or []:
                pass
        else:
            ctx.say(f"{sp['name']} misses {t['name']}.")
        out["affected"].append(row)
    out["summary"] = " ".join(ctx.lines)
    ctx.fact("SPELL_CAST", effect=None, spell=sp["name"], caster=caster["id"], beams=len(seq))
    return out


def strike(ctx, eid, target_ref, atk_d20=None, atk_bonus=None, hit=None):
    """Bonus-action follow-up of a standing effect (Tentacle of the Deeps)."""
    eff = get_effect(ctx.enc, eid)
    sp = eff["def"]
    st = sp.get("strike")
    if not st:
        raise SpellError(f"{eff['name']} has no strike action")
    cas = ctx.enc["combatants"].get(eff["caster"])
    t = ctx.creature(target_ref)
    reach = int(sp.get("strike_range_ft", 5))
    near = min([grid.dist_ft(c, tc) for c in eff["cells"] for tc in ctx.fpc(t)] or [999])
    if near > reach:
        raise SpellError(f"{t['name']} is {near} ft from the {eff['name']} (reach {reach} ft)")
    faces = atk_d20 if isinstance(atk_d20, list) else ([atk_d20] if atk_d20 is not None else [])
    if hit is None and ctx.player_rolled(cas) and not faces:
        raise BF.NeedsRoll([{"who": cas["id"], "kind": "attack", "reason": f"{eff['name']} strike", "count": 1}])
    a = _attack_once(ctx, cas, t, st["attack"], _atk_bonus(cas, eff["dc"], atk_bonus), faces[0] if faces else None, hit)
    row = {"id": t["id"], "name": t["name"], "attack": {k: v for k, v in a.items() if k in ("hit", "crit", "natural", "total", "forced")}}
    if a["hit"]:
        oh = st["on_hit"]
        expr = scaled_dice(oh["damage"], sp.get("level", 0), eff["level"], int(cas.get("level") or 1))
        r = ctx.r.roll(expr, who=cas["id"], context=eff["name"], crit=a.get("crit", False))
        row["damage"] = {"rolled": r["total"], "type": oh["damage"]["type"], "applied": SF_hurt(ctx, t, oh["damage"]["type"], r["total"], "spell:strike")}
        for op in oh.get("status") or []:
            _status_op(ctx, eff, t, op, eff["dc"])
        ctx.say(f"The {eff['name'].lower()} lashes {t['name']} for {r['total']} {oh['damage']['type']}.")
    else:
        ctx.say(f"The {eff['name'].lower()} misses {t['name']}.")
    return row


# ------------------------------------------------------------------ triggers: enter / start / end
def trigger(ctx, c, phase, cell=None, internal=False):
    """A creature enters a cell (`enter`), starts its turn (`start`) or ends it (`end`) inside live effects: run their clauses. Returns result rows.
    HOOKS: rules.move -> trigger(c, 'enter'); start_turn_effects -> 'start'; end_turn_effects -> 'end'."""
    enc = ctx.enc
    group = "in" if phase in ("enter", "start") else phase
    rnd = enc.get("round", 0)
    cells_c = {cell} if (phase == "enter" and cell) else set(_creature_cells(ctx, c))
    plan = []
    for eff in live(enc):
        if not (set(eff["cells"]) & cells_c) and not (phase == "end" and _near_hot_side(eff, c)):
            continue
        cas = enc["combatants"].get(eff.get("caster"))
        if not _passes(eff, c, cas):
            continue
        for idx, e in enumerate(eff["def"].get("effects") or []):
            if phase not in e["when"]:
                continue
            gk = f"{eff['id']}|{idx}|{group}"
            if e.get("once_per_turn", False) and not e.get("per_cell") and (c.setdefault("sfx_seen", {}).get(gk) == rnd):
                continue
            plan.append((eff, idx, e, gk))
    need = []
    for eff, idx, e, gk in plan:
        need += _need_saves(ctx, [c], e.get("save"), eff.get("dc") or 13, eff["name"])
    if need:
        raise BF.NeedsRoll(need[:1])
    rows = []
    for eff, idx, e, gk in plan:
        c.setdefault("sfx_seen", {})[gk] = rnd
        r = run_effect(ctx, eff, e, [c], phase)
        for row in r:
            row["effect"] = eff["id"]
            row["spell"] = eff["name"]
        rows += r
    if not internal:
        sync_presence(ctx)
    return rows


def _near_hot_side(eff, c):
    hs = eff.get("hot_side")
    return bool(hs and c.get("pos") in hs)


def tick(ctx, area=False):
    """Once per round: reconcile, count durations down (ends at 0), re-apply fire to flammables for burning spells, optionally run `start` clauses for everyone inside."""
    ev = reconcile(ctx)
    ended, rows = [], []
    for e in list(live(ctx.enc)):
        if e.get("remaining") is not None:
            e["remaining"] -= 1
            if e["remaining"] <= 0:
                _finish(ctx, e, "duration over")
                ended.append(e["id"])
                continue
        if e["def"].get("elements_each_tick"):
            for el in e["def"].get("elements") or []:
                ev += elements_hit(ctx, el, e["cells"], source_eid=e["id"], caster=ctx.enc["combatants"].get(e.get("caster")))
    if area:
        need = []
        for e in live(ctx.enc):
            for c in affected(ctx, e, e["cells"]):
                for x in e["def"].get("effects") or []:
                    if "start" in x["when"]:
                        need += _need_saves(ctx, [c], x.get("save"), e.get("dc") or 13, e["name"])
        if need:
            raise BF.NeedsRoll(need)
        for e in list(live(ctx.enc)):
            for c in affected(ctx, e, e["cells"]):
                rows += trigger(ctx, c, "start", internal=True)
    sync_presence(ctx)
    return {"ended": ended, "events": ev, "rows": rows, "live": [x["id"] for x in live(ctx.enc)]}


def describe(eff, dm=False):
    d = {"id": eff["id"], "spell": eff["name"], "caster": eff.get("caster"), "cells": len(eff["cells"]), "remaining_rounds": eff.get("remaining"), "concentration": eff.get("concentration"),
         "features": eff.get("features"), "origin": eff.get("origin")}
    if dm:
        d["dc_dm_only"] = eff.get("dc")
    return d


# ------------------------------------------------------------------ CLI
def _pairs(s):
    out = {}
    for part in (s or "").split(","):
        if part.strip():
            k, v = part.split("=")
            out[k.strip()] = [int(x) for x in v.split("/")] if "/" in v else int(v)      # id=12 or id=12/7 (two dice when Advantage/Disadvantage applies)
    return out


def build_parser():
    import argparse
    p = argparse.ArgumentParser(prog="spellfx.py", description="FB-34 spell area effects (standalone runner)")
    p.add_argument("--seed", type=int)
    p.add_argument("--dm", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("cast"); s.add_argument("caster"); s.add_argument("spell")
    s.add_argument("--origin"); s.add_argument("--dir"); s.add_argument("--level", type=int); s.add_argument("--target"); s.add_argument("--option"); s.add_argument("--dc", type=int)
    s.add_argument("--to"); s.add_argument("--length", type=int); s.add_argument("--side"); s.add_argument("--hit", action="store_true"); s.add_argument("--miss", action="store_true")
    s.add_argument("--attack-d20", help="n,n (player attack d20s)"); s.add_argument("--atk-bonus", type=int); s.add_argument("--save-d20", help="id=N,id=N"); s.add_argument("--force-range", action="store_true")
    s.add_argument("--def-json", help="a complete free-form definition"); s.add_argument("--def-file")
    c = s.add_argument_group("free-form (spell = custom)")
    c.add_argument("--name"); c.add_argument("--shape"); c.add_argument("--size", type=int); c.add_argument("--duration"); c.add_argument("--concentration", action="store_true")
    c.add_argument("--damage"); c.add_argument("--type", default="force"); c.add_argument("--save"); c.add_argument("--no-half", action="store_true"); c.add_argument("--condition"); c.add_argument("--cond-duration")
    c.add_argument("--difficult", action="store_true"); c.add_argument("--obscure", choices=["light", "heavy"]); c.add_argument("--light", choices=["dark", "dim", "bright"]); c.add_argument("--flammable")
    c.add_argument("--hidden", action="store_true"); c.add_argument("--when", default="cast"); c.add_argument("--wall-hp", type=int); c.add_argument("--blocks", action="store_true"); c.add_argument("--tag", action="append", default=[])
    c.add_argument("--push", type=int); c.add_argument("--per-level")
    s = sub.add_parser("tick"); s.add_argument("--area", action="store_true", help="also run start-of-turn clauses for everyone inside (when turn-start hooks are not wired)"); s.add_argument("--save-d20")
    s = sub.add_parser("end"); s.add_argument("effect"); s.add_argument("--why", default="ended by the narrator")
    s = sub.add_parser("list"); s.add_argument("--all", action="store_true")
    s = sub.add_parser("show"); s.add_argument("effect")
    for n in ("trigger",):
        s = sub.add_parser(n); s.add_argument("creature"); s.add_argument("phase", choices=["enter", "start", "end"]); s.add_argument("--cell"); s.add_argument("--save-d20")
    s = sub.add_parser("enter"); s.add_argument("creature"); s.add_argument("cell"); s.add_argument("--save-d20"); s.add_argument("--with-board", action="store_true")
    s = sub.add_parser("move"); s.add_argument("effect"); s.add_argument("--to", required=True); s.add_argument("--dir")
    s = sub.add_parser("strike"); s.add_argument("effect"); s.add_argument("target"); s.add_argument("--attack-d20", type=int); s.add_argument("--atk-bonus", type=int); s.add_argument("--hit", action="store_true"); s.add_argument("--miss", action="store_true")
    s = sub.add_parser("sight"); s.add_argument("a"); s.add_argument("b")
    s = sub.add_parser("spells")
    return p


def _unprefix(argv):
    """Accept both `spell-apply`-style names (as cli.py would delegate them) and the bare subcommand."""
    argv = list(sys.argv[1:] if argv is None else argv)
    i = 0
    while i < len(argv):
        if argv[i] == "--seed":
            i += 2
            continue
        if argv[i].startswith("-"):
            i += 1
            continue
        if argv[i].startswith("spell-"):
            argv[i] = argv[i][6:]
        break
    return argv


def main(argv=None):
    import dice, state as S, rules as R
    a = build_parser().parse_args(_unprefix(argv))
    store = S.Store()
    S.Store.label = "spell-" + a.cmd
    seed = a.seed if a.seed is not None else (int(os.environ["DND_ENGINE_SEED"]) if os.environ.get("DND_ENGINE_SEED") else None)
    roller = dice.Roller(seed=seed)
    out = {"ok": True, "command": a.cmd, "facts": []}
    try:
        if a.cmd in ("list", "show", "sight", "spells"):
            out.update(_run(a, store.load(), roller, R))
        else:
            with store.mutate() as st:
                out.update(_run(a, st, roller, R))
    except BF.NeedsRoll as e:
        out = {"ok": True, "command": a.cmd, "needs_roll": e.items, "summary": "A player roll is needed first; nothing has changed. Re-run with --save-d20 id=N (saves) or --attack-d20 N.", "facts": []}
    except (SpellError, SF.StatusError, BF.FeatError, ValueError, KeyError, dice.DiceError, R.RulesError) as e:
        out = {"ok": False, "command": a.cmd, "error": str(e), "summary": f"ERROR: {e}", "facts": []}
    print(json.dumps(BF._strip(out, a.dm), ensure_ascii=False, default=list))
    return 0 if out.get("ok") else 2


def _run(a, st, roller, R):
    if a.cmd == "spells":
        rows = [{"key": k, "name": v["name"], "level": v["level"], "concentration": bool(v.get("concentration")), "shape": (v.get("shape") or {}).get("type"), "size_ft": (v.get("shape") or {}).get("size_ft"),
                 "verified": bool(v.get("verified")), "src": v.get("src")} for k, v in catalog().items()]
        return {"summary": "\n".join(f"{r['name']} (L{r['level']}{', C' if r['concentration'] else ''})" for r in rows), "spells": rows}
    enc = st.get("encounter")
    if not enc:
        raise SpellError("no encounter: run `new-encounter` first")
    rules = R.Rules(st, roller)
    ctx = BF.Ctx(enc, roller, rules, save_d20=_pairs(getattr(a, "save_d20", None)), dm=a.dm)
    if a.cmd == "list":
        rows = [describe(e, a.dm) for e in (effects(enc) if a.all else live(enc))]
        return {"summary": "\n".join(f"{r['id']}: {r['spell']} ({r['cells']} cells, {r['remaining_rounds'] if r['remaining_rounds'] is not None else 'open'} rounds left)" for r in rows) or "no live spell effects", "effects": rows}
    if a.cmd == "show":
        return {"summary": json.dumps(get_effect(enc, a.effect)), "effect": get_effect(enc, a.effect)}
    if a.cmd == "sight":
        s = sight(enc, a.a.upper(), a.b.upper(), rules)
        return {"summary": f"line of sight {'clear' if s['sees'] else 'BLOCKED'}" + (" by " + ", ".join(b['name'] for b in s['heavy_obscurement']) if s['heavy_obscurement'] else "") + f"; cover {s['cover'] or 'none'}", "sight": s}
    if a.cmd == "cast":
        custom = None
        key = a.spell
        if a.def_json:
            custom = json.loads(a.def_json)
        elif a.def_file:
            custom = json.load(open(a.def_file))
        elif norm(a.spell) == "custom":
            custom = build_custom(name=a.name or "Custom effect", shape=a.shape or "sphere", size=a.size or 20, duration=a.duration or "instant", concentration=a.concentration,
                                  damage=a.damage, dtype=a.type, save=a.save, half=not a.no_half, condition=a.condition, cond_duration=a.cond_duration, difficult=a.difficult,
                                  obscure=a.obscure, light=a.light, flammable=a.flammable, hidden=a.hidden, when=a.when, tags=a.tag, wall_hp=a.wall_hp, blocks=a.blocks, push=a.push,
                                  per_level=a.per_level)
        hit = True if a.hit else False if a.miss else None
        faces = [int(x) for x in a.attack_d20.split(",")] if a.attack_d20 else None
        r = cast(ctx, a.caster, key, origin=a.origin, toward=a.dir, level=a.level, targets=[t for t in (a.target or "").split(",") if t] or None, option=a.option, dc=a.dc, to=a.to,
                 length=a.length, custom=custom, side=a.side, hit=hit, atk_d20=faces, atk_bonus=a.atk_bonus, force_range=a.force_range)
        return {"summary": r.pop("summary"), "facts": ctx.facts, "cast": r}
    if a.cmd == "tick":
        r = tick(ctx, area=a.area)
        return {"summary": " ".join(ctx.lines) or f"spell tick: {len(r['live'])} live, {len(r['ended'])} ended", "facts": ctx.facts, "tick": r}
    if a.cmd == "end":
        end_effect(ctx, a.effect, a.why)
        return {"summary": " ".join(ctx.lines), "facts": ctx.facts}
    if a.cmd in ("trigger", "enter"):
        c = rules.c(a.creature)
        if a.cmd == "enter":
            prev = c["pos"]
            c["pos"] = a.cell.upper()
            if a.with_board:
                BF.enter_cell(ctx, c, c["pos"], prev=prev)
            rows = trigger(ctx, c, "enter", c["pos"])
        else:
            rows = trigger(ctx, c, a.phase, a.cell.upper() if a.cell else None)
        return {"summary": " ".join(ctx.lines) or "nothing triggers", "facts": ctx.facts, "rows": rows}
    if a.cmd == "move":
        e = get_effect(enc, a.effect)
        mv = e["def"].get("movable_ft")
        if not mv:
            raise SpellError(f"{e['name']} cannot be moved")
        if grid.dist_ft(e["origin"], a.to.upper()) > mv:
            raise SpellError(f"{e['name']} moves up to {mv} ft")
        relocate(ctx, e, a.to.upper(), toward_cell(a.to.upper(), a.dir) if a.dir else None)
        return {"summary": f"{e['name']} moves to {a.to.upper()}", "facts": ctx.facts}
    if a.cmd == "strike":
        r = strike(ctx, a.effect, a.target, atk_d20=a.attack_d20, atk_bonus=a.atk_bonus, hit=True if a.hit else False if a.miss else None)
        return {"summary": " ".join(ctx.lines), "facts": ctx.facts, "strike": r}
    raise SpellError(f"unknown command {a.cmd}")


if __name__ == "__main__":
    sys.exit(main())
