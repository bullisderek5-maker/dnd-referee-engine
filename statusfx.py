#!/usr/bin/env python3.11
"""statusfx.py (FB-34): ONE status-effect model for every creature (PCs, allies, NPC teammates, enemies).

Covers the 2024 conditions plus buffs, debuffs, ongoing effects, concentration, durations, save-ends, stacking, cheap per-round ticks, and the
COLOR / BADGE vocabulary for the board and the chat roster (friendly = green ring, hostile = red, NPC teammate = teal, neutral = blue, hidden = dashed).

Storage (no schema break):
    c["conditions"][name]  - the engine's own record (rules.add_condition). The 15 conditions are WRITTEN THROUGH to it so rules.py keeps working unchanged.
    c["status_fx"]         - list of records {id,key,name,kind,source,by,ends,remaining,unit,stacks,level,save,conc_by,data}: timing, source, stacking.
    c["fx_seq"]            - per-creature id counter.
    Read-only adapters also surface the engine's own state: c["rage"], c["concentrating"], c["effects"] (bless, guidance), c["hunters_mark"],
    c["faerie_fire"], c["burning"], hidden flags, c["mood"]["current"].
Dice: PC saves in 'player' dice mode return needs_roll (boardfeat.NeedsRoll) before anything changes. Fairness code is untouched.
Standalone runner:  python3.11 statusfx.py <apply|remove|list|tick|roster|colors|conc-check|escape|move> ...   Design: DESIGN_STATUS_AND_SPELL_FX.md"""
import copy, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import common
import boardfeat as BF

_CACHE = {}
HIDDEN_FLAGS = ("hidden_form", "hidden", "stealthed", "hiding", "sealed", "dm_only", "unrevealed", "undiscovered")
COMMANDS = ("status-apply", "status-remove", "status-list", "status-tick", "status-roster", "status-colors", "status-conc-check", "status-escape", "status-move")


class StatusError(ValueError):
    pass


def data():
    if "d" not in _CACHE:
        with open(common.static_path("tables", "status_effects.json"), encoding="utf8") as fh:
            _CACHE["d"] = json.load(fh)
    return _CACHE["d"]


def spec_of(key):
    d = data()
    key = str(key).lower().replace(" ", "_").replace("'", "")
    if key in d["conditions"]:
        return {"key": key, **d["conditions"][key]}
    if key in d["effects"]:
        return {"key": key, **d["effects"][key]}
    te = timed_table()["effects"].get(key)                       # FB-76: timed spells/abilities show as buffs with their own letter
    if te:
        return {"key": key, "name": te["name"], "letter": te.get("letter", key[:2].title()), "kind": "buff", "summary": te.get("note", ""), "stacking": "refresh"}
    return {"key": key, "name": key.replace("_", " ").title(), "letter": key[:2].title(), "kind": "debuff", "summary": "custom effect", "stacking": "refresh", "custom": True}


def is_condition(key):
    return str(key).lower() in data()["conditions"]


# ------------------------------------------------------------------ durations
def parse_duration(text):
    """'1 minute' -> 10 rounds; 'concentration, up to 1 hour'; 'until long rest'; 'instant'; None -> until removed.  -> {unit, rounds, concentration, text}"""
    if isinstance(text, dict):
        return text
    if text is None:
        return {"unit": "manual", "rounds": None, "concentration": False, "text": "until removed"}
    if isinstance(text, (int, float)):
        return {"unit": "round", "rounds": int(text), "concentration": False, "text": f"{int(text)} rounds"}
    t = str(text).lower().strip()
    conc = "concentration" in t
    if t in ("", "instant", "instantaneous"):
        return {"unit": "instant", "rounds": 0, "concentration": False, "text": "instant"}
    if "long rest" in t:
        return {"unit": "until_long_rest", "rounds": None, "concentration": conc, "text": t}
    if "short rest" in t:
        return {"unit": "until_short_rest", "rounds": None, "concentration": conc, "text": t}
    if "dispel" in t or "until removed" in t or "permanent" in t:
        return {"unit": "manual", "rounds": None, "concentration": conc, "text": t}
    m = re.search(r"(\d+)\s*(round|minute|min|hour|hr|day)", t)
    if not m:
        raise StatusError(f"cannot read duration {text!r} (try '1 minute', '10 rounds', '8 hours', 'until long rest')")
    unit = {"min": "minute", "hr": "hour"}.get(m.group(2), m.group(2))
    return {"unit": unit, "rounds": int(m.group(1)) * data()["units"][unit], "concentration": conc, "text": t}


# ------------------------------------------------------------------ records
def fx(c):
    return c.get("status_fx") or []          # read access never mutates the creature


def _new_id(c):
    c["fx_seq"] = c.get("fx_seq", 0) + 1
    return f"x{c['fx_seq']}"


def _engine_add(ctx, c, key, source, rid, level):
    extra = {"fx": rid}
    if key == "exhaustion":
        extra["level"] = level or 1
    if ctx.rules is not None:
        ctx.facts += ctx.rules.add_condition(c, key, source=source or key, rounds=None, ends="manual", **extra) or []
    else:
        cur = c.setdefault("conditions", {})
        if key in c.get("condition_immunities", []):
            return False
        rec = {"source": source or key, "rounds": None, "ends": "manual", **extra}
        if key == "exhaustion":
            rec["level"] = cur.get("exhaustion", {}).get("level", 0) + (level or 1)
        cur[key] = rec
    return key in c.get("conditions", {})


def _engine_remove(ctx, c, key):
    if ctx.rules is not None:
        ctx.facts += ctx.rules.remove_condition(c, key) or []
    else:
        c.get("conditions", {}).pop(key, None)


def _mech(c, spec, sign):
    for k, v in (spec.get("mech") or {}).items():
        c[k] = max(0, c.get(k, 0) + sign * v)


def apply(ctx, c, key, source=None, by=None, duration=None, save=None, level=None, conc_by=None, stacking=None, data_=None, ends=None, spec_over=None, trigger_dc=None):
    """Put a status on a creature.  -> {applied, why?, rec?}.  Same-name rules per `stacking`: refresh | highest | stack | independent | ignore.
    Conditions are written through to c['conditions'] (so rules.py sees them); a condition held from several sources stays until the LAST source ends."""
    spec = dict(spec_of(key))
    spec.update(spec_over or {})
    key = spec["key"]
    res = {"applied": False, "key": key, "target": c["id"]}
    if c.get("dead"):
        res["why"] = "dead"
        return res
    dur = parse_duration(duration if duration is not None else spec.get("duration"))
    stacking = stacking or spec.get("stacking") or "refresh"
    exist = [r for r in fx(c) if r["key"] == key]
    new_rounds = dur["rounds"]

    def longer(a, b):                                   # None = open ended = longest
        return (a is None) or (b is not None and a >= b)

    if exist and stacking == "ignore":
        res["why"] = "already has it"
        return res
    if exist and stacking in ("refresh", "highest", "stack"):
        same = [r for r in exist if r.get("by") == by] or exist
        r = same[0]
        if stacking == "highest" and r.get("by") != by and not longer(new_rounds, r["remaining"]):
            res["why"] = f"weaker than the {r['name']} already on it (same effect from different sources does not combine)"
            return res
        if stacking == "highest" and r.get("by") != by:
            for o in exist:
                remove(ctx, c, rec_id=o["id"], why="superseded")
        else:
            if stacking == "stack":
                r["stacks"] = min(int(spec.get("max", 99)), r.get("stacks", 1) + 1)
                if key == "exhaustion":
                    r["level"] = (r.get("level") or 1) + (level or 1)
                    if ctx.rules is not None:
                        ctx.facts += ctx.rules.add_condition(c, key, source=source or key, rounds=None, ends="manual", level=level or 1, fx=r["id"]) or []
            if new_rounds is not None and (r["remaining"] is not None):
                r["remaining"] = max(r["remaining"], new_rounds)
            elif new_rounds is None:
                r["remaining"] = None
            r["source"] = source or r["source"]
            res.update(applied=True, rec=r, refreshed=True)
            return res
    rec = {"id": _new_id(c), "key": key, "name": spec["name"], "kind": spec.get("kind", "debuff"), "source": source, "by": by,
           "ends": ends or spec.get("ends") or ("round" if new_rounds is not None else "manual"), "remaining": new_rounds, "unit": dur["unit"],
           "stacks": 1, "level": level, "save": save or spec.get("save_ends"), "conc_by": conc_by, "data": data_ or {}}
    if rec["save"]:
        rec["save"] = {"when": "end", **rec["save"]}
        if "dc" not in rec["save"] and trigger_dc:
            rec["save"]["dc"] = trigger_dc
    if key == "exhaustion":
        rec["level"] = level or 1
    if is_condition(key):
        if not _engine_add(ctx, c, key, source, rec["id"], level):
            res["why"] = "immune"
            return res
    c.setdefault("status_fx", []).append(rec)
    _mech(c, spec, +1)
    if spec.get("trigger"):
        rec["trigger"] = spec["trigger"]
        rec["on_move"] = spec.get("on_move")
    ctx.fact("STATUS_APPLIED", target=c["id"], key=key, source=source, rounds=rec["remaining"])
    res.update(applied=True, rec=rec)
    return res


def remove(ctx, c, key=None, rec_id=None, why="ended", levels=1):
    """Remove by key or record id. A condition leaves c['conditions'] only when its LAST fx record is gone (engine-native conditions with no record go at once)."""
    key = spec_of(key)["key"] if key else None
    gone = [r for r in fx(c) if (rec_id and r["id"] == rec_id) or (key and r["key"] == key)]
    if key == "exhaustion" and levels and not rec_id:
        cur = c.get("conditions", {}).get("exhaustion")
        if cur and cur.get("level", 1) > levels:
            cur["level"] -= levels
            for r in gone:
                r["level"] = cur["level"]
            return {"removed": 0, "reduced_to": cur["level"]}
    keys = set()
    for r in gone:
        fx(c).remove(r)
        keys.add(r["key"])
        _mech(c, spec_of(r["key"]), -1)
        ctx.fact("STATUS_ENDED", target=c["id"], key=r["key"], why=why)
        ctx.say(f"{c['name']} is no longer {r['name'].lower()}." if r["kind"] == "condition" else f"{r['name']} ends on {c['name']}.")
    if key and not gone:
        keys.add(key)
    for k in keys:
        if is_condition(k) and not any(r["key"] == k for r in fx(c)):
            _engine_remove(ctx, c, k)
        elif k == "burning":
            c["burning"] = False
    return {"removed": len(gone)}


def remove_by_effect(ctx, effect_id, why="effect ended"):
    n = 0
    for c in ctx.enc["combatants"].values():
        for r in [r for r in fx(c) if (r.get("data") or {}).get("effect") == effect_id]:
            remove(ctx, c, rec_id=r["id"], why=why)
            n += 1
    return n


# ------------------------------------------------------------------ unified read (adapter)
def _hidden(c):
    return bool(any(c.get(k) for k in HIDDEN_FLAGS))


def statuses(c, dm=False):
    """Every status on a creature as one list: fx records + the engine's own state. Each: key,name,letter,color,kind,source,remaining,stacks,level,from."""
    d = data()
    out, seen = [], set()

    def add(key, rec=None, frm="fx", **kw):
        s = spec_of(key)
        e = {"key": s["key"], "name": s["name"], "letter": s["letter"], "kind": s.get("kind", "debuff"), "from": frm, "summary": s.get("summary", ""), **kw}
        e["color"] = tuple(d["badge_colors"].get(e["kind"] if e["kind"] in d["badge_colors"] else "debuff"))
        if rec:
            e.update(source=rec.get("source"), remaining=rec.get("remaining"), stacks=rec.get("stacks", 1), level=rec.get("level"), id=rec.get("id"), conc_by=rec.get("conc_by"),
                     save=rec.get("save") if dm else None)
            if (rec.get("data") or {}).get("timed"):                        # FB-76: world-clock timed effect (mirror of game['timed_fx'])
                e.update(timed=rec["data"]["timed"], left_s=rec["data"].get("left_s"), dm_only=bool(rec["data"].get("dm_only")))
        out.append(e)
        seen.add(s["key"])

    for r in fx(c):
        if (r.get("data") or {}).get("dm_only") and not dm:
            continue
        add(r["key"], r, "fx")
    for name, rec in (c.get("conditions") or {}).items():
        if str(name).lower() not in seen:
            add(str(name).lower(), None, "engine", source=(rec or {}).get("source") if isinstance(rec, dict) else None, remaining=(rec or {}).get("rounds") if isinstance(rec, dict) else None,
                level=(rec or {}).get("level") if isinstance(rec, dict) else None)
    if c.get("rage") and "rage" not in seen:
        add("rage", None, "engine")
    if c.get("concentrating") and "concentrating" not in seen:
        add("concentrating", None, "engine", source=str(c["concentrating"]))
    for k in (c.get("effects") or {}):
        if k.lower() not in seen and k.lower() in d["effects"]:
            add(k.lower(), None, "engine")
    for k, flag in (("hunters_mark", "hunters_mark"), ("faerie_fire", "faerie_fire"), ("burning", "burning")):
        if c.get(flag) and k not in seen:
            add(k, None, "engine")
    if dm and _hidden(c) and "hidden" not in seen:
        add("hidden", None, "engine")
    mood = (c.get("mood") or {}).get("current") if isinstance(c.get("mood"), dict) else None
    if dm and mood and c.get("side") == "enemy":
        out.append({"key": "mood", "name": f"mood {mood}", "letter": d["mood_bands"].get(str(mood).upper(), str(mood)[:2].title()), "kind": "mood", "from": "engine", "summary": "", "color": tuple(d["badge_colors"]["mood"])})
    ab = (c.get("abuse") or {}).get("stage") if isinstance(c.get("abuse"), dict) else None
    if dm and ab:
        out.append({"key": "abuse", "name": f"abuse {ab}", "letter": "Ab", "kind": "mood", "from": "engine", "summary": "", "color": tuple(d["badge_colors"]["mood"])})
    return out


def badges(c, dm=False):
    """Colored letters for the board token / roster. Invisible shows to the DM only; hidden creatures carry no badges in the player view."""
    out = []
    for s in statuses(c, dm):
        if s["key"] == "invisible" and not dm:
            continue
        out.append({"letter": s["letter"] + (str(s["level"]) if s["key"] == "exhaustion" and s.get("level") else ""), "color": s["color"], "name": s["name"], "key": s["key"],
                    "remaining": s.get("remaining")})
    return out


# ------------------------------------------------------------------ disposition / colors
def disposition(c):
    """-> {key, ring, word, dashed, mark, label}.  friendly = party PC (green); teammate = NPC who joined the party (teal); hostile = enemy (red);
    neutral = captive / surrendered / other side (blue); hidden = dashed overlay.  c['disposition'] overrides (friendly|teammate|neutral|hostile)."""
    d = data()["disposition"]
    forced = c.get("disposition")
    side = c.get("side")
    if forced in d and forced != "hidden_dash":
        key = forced
    elif side == "party":
        key = "friendly" if (c.get("kind") == "pc" or c.get("creature_role") == "pc") and not c.get("ally") else "teammate"
    elif side == "enemy":
        key = "neutral" if c.get("surrendered") else "hostile"
    else:
        key = "neutral"
    hid = _hidden(c)
    return {"key": key, "ring": tuple(d[key]["ring"]), "word": d[key]["word"], "mark": d[key]["mark"], "label": d[key]["label"], "dashed": hid,
            "dash_ring": tuple(d["hidden_dash"]["ring"]) if hid else None}


def token_style(c, dm=False):
    """What boardrender needs for one token: ring color by disposition (HP band stays as the inner/secondary cue), dashed flag, badge list."""
    ds = disposition(c)
    return {"disposition": ds["key"], "ring": ds["ring"], "dashed": ds["dashed"], "badges": badges(c, dm)}


def annotate_tokens(tokens, enc, dm=False):
    """Add disp_ring / disposition / dashed / badges to boardrender token dicts (matched by id). Pure data; boardrender can call this once per render."""
    cb = (enc or {}).get("combatants", {})
    for t in tokens:
        c = cb.get(t.get("id"))
        if c:
            t.update({"disp_ring": disposition(c)["ring"], "disposition": disposition(c)["key"], "dashed": disposition(c)["dashed"], "badges": badges(c, dm)})
    return tokens


def _ansi(rgb, s):
    return f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m{s}\x1b[0m"


def roster_lines(enc, dm=False, ansi=False):
    """Chat roster with disposition and status badges. Groups: PARTY (green), TEAMMATES (teal), NEUTRAL (blue), OPPONENTS (red).
    Players never see a hidden creature, DCs, or HP of opponents; the DM view adds source, rounds left and save-ends."""
    groups = {"friendly": [], "teammate": [], "neutral": [], "hostile": []}
    for c in (enc or {}).get("combatants", {}).values():
        if c.get("dead") or c.get("fled") or not c.get("pos") and not dm:
            continue
        if _hidden(c) and not dm:
            continue
        groups[disposition(c)["key"]].append(c)
    titles = {"friendly": "PARTY (green ring)", "teammate": "TEAMMATES (teal ring)", "neutral": "NEUTRAL (blue ring)", "hostile": "OPPONENTS (red ring)"}
    out = []
    for g, lst in groups.items():
        if not lst:
            continue
        ds = data()["disposition"][g]
        head = titles[g]
        out.append(_ansi(ds["ring"], head) if ansi else head)
        for c in lst:
            bs = badges(c, dm)
            tag = " ".join((_ansi(b["color"], b["letter"]) if ansi else b["letter"]) for b in bs)
            hp = f" {c['hp']}/{c['max_hp']}" if (dm or g in ("friendly", "teammate")) else ""
            line = f"  ({ds['mark']}) {c['name']}{hp}" + (f"  [{tag}]" if tag else "") + ("  (hidden: dashed)" if _hidden(c) and dm else "")
            if dm and bs:
                line += "  " + "; ".join(_detail(s) for s in statuses(c, True) if s["key"] != "mood")
            out.append(line)
    return out


def _detail(s):
    bits = [s["name"]]
    if s.get("source"):
        bits.append(f"from {s['source']}")
    if s.get("remaining") is not None:
        bits.append(f"{s['remaining']} rd")
    if s.get("left_s") is not None:
        bits.append(f"{fmt_left(s['left_s'])} left")
    if s.get("save"):
        bits.append(f"{s['save']['ability'].upper()} save ends" + (f" DC {s['save']['dc']}" if s['save'].get("dc") else ""))
    return " ".join(bits)


# ------------------------------------------------------------------ concentration
def begin_concentration(ctx, c, name):
    """Start concentrating (ends the previous one, and everything it created). -> facts"""
    n0 = len(ctx.facts)
    if c.get("concentrating") and c["concentrating"] != name:
        end_concentration(ctx, c, "started another concentration spell")
    c["concentrating"] = name
    ctx.fact("CONCENTRATION_BEGAN", who=c["id"], spell=name)
    return ctx.facts[n0:]


def end_concentration(ctx, c, why="ended"):
    name = c.get("concentrating")
    if not name:
        return False
    if ctx.rules is not None:
        import features as F
        ctx.facts += F.end_concentration(ctx.rules, c, why)
    c["concentrating"] = None
    ctx.fact("concentration_ended", who=c["id"], spell=name, why=why)
    ctx.say(f"{c['name']} loses concentration on {name} ({why}).")
    release(ctx, c, why)
    return True


def release(ctx, c, why):
    """Everything a concentration spell created goes away (statuses held by others, spell area effects). Safe to call twice."""
    for o in ctx.enc["combatants"].values():
        for r in [r for r in fx(o) if r.get("conc_by") == c["id"]]:
            remove(ctx, o, rec_id=r["id"], why=f"{c['name']} lost concentration")
    try:
        import spellfx
        spellfx.end_for_caster(ctx, c, why, quiet=True)
    except ImportError:
        pass


def settle_concentration(ctx, since):
    """After damage went through rules.apply_damage: if it left CONCENTRATION_CHECK_DUE facts, resolve them now (a PC in 'player' dice mode keeps the fact: the player rolls).
    If apply_damage already resolved it itself (auto_concentration) and the caster lost it, clean up what the spell created."""
    for f in list(ctx.facts[since:]):
        if f.get("type") == "CONCENTRATION_CHECK_DUE":
            c = ctx.creature(f["who"])
            if c.get("concentrating"):
                if ctx.player_rolled(c) and c["id"] not in ctx.save_d20:
                    ctx.say(f"{c['name']} must make a Concentration save (DC {f['dc']}).")
                else:
                    concentration_check(ctx, c, f["dc"] * 2)
        elif f.get("type") == "concentration_ended":
            c = ctx.creature(f["who"])
            release(ctx, c, f.get("why", "ended"))


def hurt(ctx, c, typ, amount, source):
    """ctx.hurt + concentration: use this instead of ctx.hurt wherever a concentrating creature may be hit."""
    n = len(ctx.facts)
    got = ctx.hurt(c, typ, amount, source)
    if ctx.rules is None:
        if amount > 0:
            concentration_check(ctx, c, amount)
    else:
        settle_concentration(ctx, n)
    return got


def concentration_check(ctx, c, damage):
    """Damage while concentrating: Con save DC max(10, damage // 2). Down / Incapacitated / dead ends it with no roll. In 'player' dice mode the PC supplies the d20 (needs_roll)."""
    if not c.get("concentrating") or damage <= 0:
        return {"checked": False}
    dc = max(10, damage // 2)
    inc = ctx.rules.is_incapacitated(c) if ctx.rules is not None else "incapacitated" in c.get("conditions", {})
    if c.get("dead") or c.get("hp", 1) <= 0 or inc:
        end_concentration(ctx, c, "dropped or incapacitated")
        return {"checked": True, "dc": dc, "ended": True, "auto": True}
    ok = ctx.save(c, "con", dc, "concentration")
    if not ok:
        end_concentration(ctx, c, "failed the Concentration save")
    return {"checked": True, "dc": dc, "success": ok, "ended": not ok}


def resolve_concentration_facts(ctx, facts):
    """Feed it facts from rules.apply_damage: every CONCENTRATION_CHECK_DUE becomes a real save + end."""
    out = []
    for f in facts:
        if f.get("type") == "CONCENTRATION_CHECK_DUE":
            c = ctx.creature(f["who"])
            if c.get("concentrating"):
                out.append(concentration_check(ctx, c, f["dc"] * 2))
    return out


def damage_hook(ctx, c, amount):
    return concentration_check(ctx, c, amount)


# ------------------------------------------------------------------ escape (Restrained / Grappled / Webbed / Bleeding)
def escape(ctx, c, key, dc=None, ability=None):
    """Spend the action to shake off a Restrained/Grappled-type status with an ability check (record's escape DC, else DC given)."""
    rec = next((r for r in fx(c) if r["key"] == key), None)
    sp = spec_of(key).get("escape") or {}
    dc = dc or (rec or {}).get("data", {}).get("escape_dc") or sp.get("dc") or 12
    ab = ability or (rec or {}).get("data", {}).get("escape_ability") or sp.get("ability", "str")
    ok, total = ctx.check(c, ab, dc, skill=sp.get("skill"), reason=f"escape {key}")
    if ok:
        for r in [r for r in fx(c) if r["key"] == key]:
            remove(ctx, c, rec_id=r["id"], why="escaped")
        if key in (c.get("conditions") or {}) and not any(r["key"] == key for r in fx(c)):
            _engine_remove(ctx, c, key)
    return {"success": ok, "total": total, "dc": dc}


def on_move(ctx, c):
    """HOOK: call when a creature willingly moves 5+ ft. Booming Blade style riders fire and end."""
    hit = []
    for r in [r for r in fx(c) if r.get("trigger") == "on_move"]:
        om = r.get("on_move") or {}
        amt = ctx.roll(om.get("damage", "1d8"), c["id"], r["name"])
        hurt(ctx, c, om.get("type", "thunder"), amt, f"status:{r['key']}")
        ctx.say(f"{c['name']} moves and {r['name'].lower()} detonates for {amt} {om.get('type', 'thunder')}.")
        remove(ctx, c, rec_id=r["id"], why="triggered")
        hit.append(r["key"])
    return hit


# ------------------------------------------------------------------ ticks
def _creatures(ctx, who):
    if who:
        return [ctx.creature(who)]
    return [c for c in ctx.enc["combatants"].values() if not c.get("dead") and not c.get("fled")]


def tick(ctx, phase="round", who=None):
    """Cheap tick. phase 'start' = start of a creature's turn (ongoing damage, start-of-turn expiry/saves); 'end' = end of its turn (save-ends, end-of-turn expiry,
    Exhaustion ticks); 'round' = once per round for every creature (decrement round-timed statuses). Only creatures that carry a record are touched.
    PC saves in player dice mode raise NeedsRoll BEFORE anything changes."""
    cs = [c for c in _creatures(ctx, who) if fx(c)]
    need = []
    for c in cs:
        for r in fx(c):
            sv = r.get("save")
            if sv and sv.get("when") == ("start" if phase == "start" else "end") and phase in ("start", "end") and sv.get("dc") and ctx.player_rolled(c) and c["id"] not in ctx.save_d20:
                need.append({"who": c["id"], "kind": "save", "ability": sv["ability"], "dc_dm_only": sv["dc"], "reason": f"{r['name']} (save ends)"})
            tk = spec_of(r["key"]).get("tick") or {}
            if tk.get("when") == phase and tk.get("save") and ctx.player_rolled(c) and c["id"] not in ctx.save_d20 and phase in ("start", "end"):
                need.append({"who": c["id"], "kind": "save", "ability": tk["save"]["ability"], "dc_dm_only": tk["save"]["dc"], "reason": r["name"]})
    if need:
        seen, uniq = set(), []
        for n in need:
            if n["who"] not in seen:
                seen.add(n["who"]); uniq.append(n)
        raise BF.NeedsRoll(uniq)
    res = {"phase": phase, "damage": [], "ended": [], "saved": []}
    for c in cs:
        for r in list(fx(c)):
            if r not in fx(c):
                continue
            spec = spec_of(r["key"])
            tk = spec.get("tick") or {}
            if tk.get("when") == phase and not c.get("dead"):
                _do_tick(ctx, c, r, spec, tk, res)
            sv = r.get("save")
            if sv and sv.get("when") == ("start" if phase == "start" else "end") and phase in ("start", "end") and sv.get("dc") and r in fx(c):
                if ctx.save(c, sv["ability"], sv["dc"], r["name"]):
                    remove(ctx, c, rec_id=r["id"], why="saved")
                    res["saved"].append({"who": c["id"], "key": r["key"]})
                    ctx.say(f"{c['name']} shakes off {r['name'].lower()}.")
                    continue
            ends = r.get("ends")
            if r in fx(c) and r.get("remaining") is not None and ends == {"start": "start_of_turn", "end": "end_of_turn", "round": "round"}[phase]:
                r["remaining"] -= 1
                if r["remaining"] <= 0:
                    remove(ctx, c, rec_id=r["id"], why="expired")
                    res["ended"].append({"who": c["id"], "key": r["key"]})
    ctx.fact("STATUS_TICK", phase=phase, damage=res["damage"], ended=res["ended"])
    return res


def _do_tick(ctx, c, r, spec, tk, res):
    if tk.get("save") and ctx.save(c, tk["save"]["ability"], tk["save"]["dc"], r["name"]):
        return
    if tk.get("damage"):
        expr = tk["damage"]
        amt = ctx.roll(expr, c["id"], r["name"]) if "d" in expr else int(expr)
        if tk.get("per_stack"):
            amt *= r.get("stacks", 1)
        hurt(ctx, c, tk.get("type", "bludgeoning") if tk.get("type") != "bleed" else "necrotic", amt, f"status:{r['key']}")
        res["damage"].append({"who": c["id"], "key": r["key"], "amount": amt})
        ctx.say(f"{c['name']} takes {amt} from {r['name'].lower()}.")
    if tk.get("fail_status"):
        apply(ctx, c, tk["fail_status"], source=r["name"], duration=None)


# ================================================================== WORLD-CLOCK TIMED EFFECTS (FB-76)
# A timed effect is a record in game['timed_fx'] (the campaign state, NOT the encounter), so it SURVIVES new-encounter / encounter-end / travel / rests:
#   {id, key, name, target, caster, source, started_t, ends_t|None, duration_s|None, until|None, concentration, mech, note, dm_only, data}
# Time is the WORLD clock (clock.py seconds).  Expiry happens wherever the clock moves (clock.advance -> timed_expire) and again whenever state is saved
# (state.Store.mutate -> timed_reconcile), which also RE-APPLIES the mechanical effect to whichever combatant now stands for the target (Mage Armor AC 13 + DEX,
# Longstrider speed, Shield of Faith AC, the Bless flag, a Wild Shape form).  Each creature also carries a MIRROR in c['status_fx'] so the roster/board badges show it.
# Table of common effects: data/tables/timed_effects.json (2024 SRD 5.2.1 durations).  CLI: `effects list|add|end`.
def timed_table():
    if "timed" not in _CACHE:
        with open(common.static_path("tables", "timed_effects.json"), encoding="utf8") as fh:
            _CACHE["timed"] = json.load(fh)
    return _CACHE["timed"]


def _norm(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower().replace("'", "")).strip("_")


def timed_key(name):
    """Spell / effect name (or alias) -> table key, or None."""
    k = _norm(name)
    t = timed_table()["effects"]
    if k in t:
        return k
    for kk, v in t.items():
        if k == _norm(v["name"]) or k in [_norm(a) for a in v.get("aliases", [])]:
            return kk
    return None


def tgame(st):
    """The campaign game dict if it carries a world clock, else None."""
    g = ((st or {}).get("campaign") or {}).get("game")
    return g if isinstance(g, dict) and isinstance(g.get("t"), (int, float)) else None


def fmt_left(s):
    if s is None:
        return "until ended"
    s = max(0, int(s))
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {sec:02d}s" if sec else f"{m}m"
    return f"{sec}s"


def _clock():
    import clock
    return clock


def _label(t):
    try:
        return _clock().date_of(t)["label"]
    except Exception:
        return str(t)


def timed_records(g, target=None):
    return [r for r in (g or {}).get("timed_fx", []) if target is None or r["target"] == target]


def _find_c(enc, tid):
    return ((enc or {}).get("combatants") or {}).get(tid)


def _name_of(enc, tid):
    c = _find_c(enc, tid)
    return c["name"] if c else tid


def timed_add(st, target, key, caster=None, source=None, duration=None, concentration=None, note=None, dm_only=False, name=None, data=None, mech=None, check_armor=True):
    """Start (or refresh) a timed effect on `target`.  -> {ok, rec, facts, why}.  `duration` = text ('8 hours') or seconds; defaults to the table row."""
    g = tgame(st)
    if g is None:
        return {"ok": False, "why": "no world clock in this state (activate a campaign first)", "facts": []}
    enc = (st or {}).get("encounter")
    ck = _clock()
    k = timed_key(key) or _norm(key)
    row = timed_table()["effects"].get(k) or {}
    dur = duration if duration is not None else row.get("duration")
    until = None
    ends_t = secs = None
    if isinstance(dur, (int, float)):
        secs = int(dur)
    elif dur is None:
        pass
    elif "rest" in str(dur).lower():
        until = "long_rest" if "long" in str(dur).lower() else "short_rest"
    elif str(dur).lower() not in ("manual", "until ended", "until removed", "permanent"):
        secs = ck.parse_amount(dur)
    if secs is None and until is None and duration is None and not row:
        return {"ok": False, "why": f"{key!r} is not in the timed-effects table: give --duration (e.g. '10 minutes')", "facts": []}
    m = copy.deepcopy(mech if mech is not None else row.get("mech") or {})
    c = _find_c(enc, target)
    f_ac = m.get("ac_formula") or {}
    if check_armor and f_ac.get("needs_unarmored") and c is not None and c.get("armor_worn"):
        return {"ok": False, "why": f"{c['name']} is wearing armor ({c['armor_worn']}): {row.get('name', key)} needs an unarmored target", "facts": [
            {"type": "EFFECT_NOT_APPLIED", "who": target, "effect": k, "why": f"wearing armor ({c['armor_worn']})"}]}
    now = g["t"]
    conc = bool(row.get("concentration")) if concentration is None else bool(concentration)
    rec = next((r for r in g.setdefault("timed_fx", []) if r["key"] == k and r["target"] == target and (r.get("caster") == caster or caster is None or r.get("caster") is None)), None)
    refreshed = rec is not None
    if rec is None:
        g["timed_fx_seq"] = g.get("timed_fx_seq", 0) + 1
        rec = {"id": f"tf{g['timed_fx_seq']}", "key": k}
        g["timed_fx"].append(rec)
    rec.update(name=name or row.get("name") or k.replace("_", " ").title(), target=target, caster=caster or rec.get("caster"), source=source or rec.get("source"), started_t=now,
               ends_t=(now + secs) if secs is not None else None, duration_s=secs, until=until, concentration=conc, mech=m, note=note or row.get("note", ""), dm_only=bool(dm_only),
               letter=row.get("letter"), data=data or rec.get("data") or {})
    facts = [{"type": "EFFECT_STARTED" if not refreshed else "EFFECT_REFRESHED", "who": target, "who_name": _name_of(enc, target), "effect": k, "name": rec["name"], "id": rec["id"],
              "duration": fmt_left(secs) if secs is not None else (f"until {until.replace('_', ' ')}" if until else "until ended"),
              "ends_at": _label(rec["ends_t"]) if rec["ends_t"] is not None else None, "concentration": conc, "note": rec["note"], **({"dm_only": True} if dm_only else {})}]
    facts += _reconcile(g, enc)
    return {"ok": True, "rec": rec, "facts": facts, "refreshed": refreshed}


def _end_rec(g, enc, rec, why, facts):
    if rec in g.get("timed_fx", []):
        g["timed_fx"].remove(rec)
    facts.append({"type": "EFFECT_ENDED", "who": rec["target"], "who_name": _name_of(enc, rec["target"]), "effect": rec["key"], "name": rec["name"], "why": why,
                  **({"dm_only": True} if rec.get("dm_only") else {})})


def timed_end(st, ref, target=None, why="ended"):
    """End by record id (tf3) or by effect key/name (optionally on one target).  -> {ok, ended, facts}."""
    g = tgame(st)
    if g is None:
        return {"ok": False, "ended": 0, "facts": [], "why": "no world clock"}
    enc = (st or {}).get("encounter")
    k = timed_key(ref) or _norm(ref)
    hit = [r for r in g.get("timed_fx", []) if (r["id"] == ref or r["key"] == k) and (target is None or r["target"] == target)]
    facts = []
    for r in hit:
        _end_rec(g, enc, r, why, facts)
    facts += _reconcile(g, enc)
    return {"ok": bool(hit), "ended": len(hit), "facts": facts, "why": None if hit else f"no active effect matches {ref!r}"}


def end_by_caster(st, caster, spell=None, why="concentration ended"):
    """Concentration ended (features.end_concentration hook): everything this caster is concentrating on in the timed list goes away."""
    g = tgame(st)
    if g is None:
        return []
    enc = (st or {}).get("encounter")
    facts = []
    for r in list(g.get("timed_fx", [])):
        if r.get("concentration") and r.get("caster") == caster and (spell is None or _norm(r["name"]) == _norm(spell) or r["key"] == _norm(spell)):
            _end_rec(g, enc, r, why, facts)
    if facts:
        facts += _reconcile(g, enc)
    return facts


def timed_expire(g, enc=None):
    """Called by clock.advance (and reconcile): end every effect whose time has come.  -> facts."""
    if not isinstance(g, dict) or not g.get("timed_fx"):
        if enc is not None and isinstance(g, dict):
            return _reconcile(g, enc)
        return []
    now = g["t"]
    facts = []
    for r in list(g["timed_fx"]):
        if r.get("ends_t") is not None and r["ends_t"] <= now:
            _end_rec(g, enc, r, f"duration elapsed ({fmt_left(r.get('duration_s'))})", facts)
            facts[-1]["ended_at"] = _label(r["ends_t"])
    return facts + _reconcile(g, enc)


def timed_on_rest(st, kind):
    """A rest ends effects that last 'until a short/long rest'."""
    g = tgame(st)
    if g is None:
        return []
    enc = (st or {}).get("encounter")
    facts = []
    for r in list(g.get("timed_fx", [])):
        if r.get("until") == "short_rest" or (r.get("until") == "long_rest" and kind == "long"):
            _end_rec(g, enc, r, f"{kind} rest finished", facts)
    return facts + (_reconcile(g, enc) if facts else [])


def timed_view(st, dm=False, target=None):
    g = tgame(st)
    if g is None:
        return []
    enc = (st or {}).get("encounter")
    out = []
    for r in timed_records(g, target):
        if r.get("dm_only") and not dm:
            continue
        left = None if r.get("ends_t") is None else max(0, r["ends_t"] - g["t"])
        out.append({"id": r["id"], "effect": r["key"], "name": r["name"], "target": r["target"], "target_name": _name_of(enc, r["target"]), "caster": r.get("caster"),
                    "left_s": left, "left": fmt_left(left) if r.get("ends_t") is not None else (f"until {r['until'].replace('_', ' ')}" if r.get("until") else "until ended"),
                    "ends_at": _label(r["ends_t"]) if r.get("ends_t") is not None else None, "concentration": bool(r.get("concentration")), "note": r.get("note", ""),
                    "mech": r.get("mech") or {}, "source": r.get("source")})
    return out


def timed_lines(st, dm=False, target=None):
    rows = timed_view(st, dm, target)
    return [f"{r['target_name']}: {r['name']} [{r['id']}] {r['left']} left" + (f" (ends {r['ends_at']})" if r["ends_at"] else "") + (" (concentration)" if r["concentration"] else "") for r in rows]


# ---- reconcile: make every combatant agree with game['timed_fx'] (idempotent) ----
def _mod(c, ab):
    a = (c.get("abilities") or {}).get(ab)
    return a.get("mod", 0) if isinstance(a, dict) else 0


def _reconcile_mech(c, mine, facts_end):
    shifted = bool(c.get("wild_shape_active"))
    mrecs = [r for r in mine if r.get("mech")]
    ids = {r["id"] for r in mine}
    # the Bless-style engine flags set by us follow the record
    for k, ef in list((c.get("effects") or {}).items()):
        if isinstance(ef, dict) and ef.get("timed") and ef["timed"] not in ids:
            c["effects"].pop(k, None)
    base = c.get("tfx_base")
    if shifted or not mrecs:
        if base:
            c["ac"] = base["ac"]
            c["speed"] = base["speed"]
            c.pop("tfx_base", None)
        return
    if base is None:
        base = c["tfx_base"] = {"ac": c.get("ac"), "speed": dict(c.get("speed") or {}), "applied_ac": None}
    elif base.get("applied_ac") is not None and c.get("ac") != base["applied_ac"]:
        base["ac"] = c.get("ac")                     # someone set AC by hand (override): that is the new base
    ac = base["ac"]
    spd = dict(base["speed"])
    bonus = 0
    for r in mrecs:
        m = r["mech"]
        f = m.get("ac_formula")
        if f:
            if f.get("needs_unarmored") and c.get("armor_worn"):
                facts_end.append((r, f"{c['name']} dons armor ({c['armor_worn']})"))
                continue
            ac = max(ac, f["base"] + _mod(c, f.get("ability", "dex")))
        bonus += int(m.get("ac_bonus", 0))
        for k, v in (m.get("speed_bonus") or {}).items():
            if k in spd:
                spd[k] += v
        fl = m.get("effect_flag")
        if fl:
            ef = c.setdefault("effects", {})
            if fl not in ef:
                ef[fl] = {"by": r.get("caster") or c["id"], "concentration": bool(r.get("concentration")), "timed": r["id"]}
    c["ac"] = ac + bonus
    c["speed"] = spd
    base["applied_ac"] = c["ac"]


def _reconcile_mirror(c, mine, now):
    want = {r["id"]: r for r in mine}
    cur = c.get("status_fx") or []
    for x in [x for x in cur if (x.get("data") or {}).get("timed") and x["data"]["timed"] not in want]:
        cur.remove(x)
    have = {x["data"]["timed"]: x for x in cur if (x.get("data") or {}).get("timed")}
    for tid, r in want.items():
        left = None if r.get("ends_t") is None else max(0, r["ends_t"] - now)
        x = have.get(tid)
        if x is None:
            c["fx_seq"] = c.get("fx_seq", 0) + 1
            x = {"id": f"x{c['fx_seq']}", "key": r["key"], "name": r["name"], "kind": "buff", "source": r.get("source"), "by": r.get("caster"), "ends": "manual", "remaining": None,
                 "unit": "world", "stacks": 1, "level": None, "save": None, "conc_by": None, "data": {}}
            c.setdefault("status_fx", []).append(x)
        x["data"].update(timed=tid, left_s=left, ends_t=r.get("ends_t"), dm_only=bool(r.get("dm_only")))
        x["conc_by"] = r.get("caster") if r.get("concentration") else None


def _reconcile_form(g, c, mine, facts):
    ws = next((r for r in mine if r["key"] == "wild_shape"), None)
    if not (ws or c.get("wild_shape_active")):
        return
    import wildshape
    down = c.get("dead") or c.get("hp", 1) <= 0 or bool(set(c.get("conditions") or {}) & wildshape.INCAPACITATING)
    if c.get("wild_shape_active") and (ws is None or down):
        why = "the form ended" if ws is None else "dropped to 0 HP or was incapacitated"
        facts += wildshape.revert(c, why)
        if ws is not None:
            g["timed_fx"].remove(ws)
            facts.append({"type": "EFFECT_ENDED", "who": c["id"], "who_name": c["name"], "effect": "wild_shape", "name": "Wild Shape", "why": why})
    elif ws is not None and not c.get("wild_shape_active") and not down:
        facts += wildshape.reapply(c, ws)


def _reconcile(g, enc):
    """Bring every combatant in line with game['timed_fx'].  -> facts (armor donned, form reverted ...).  Idempotent; cheap when nothing is timed."""
    facts = []
    if not enc or not isinstance(g, dict):
        return facts
    recs = g.get("timed_fx") or []
    now = g.get("t", 0)
    for c in (enc.get("combatants") or {}).values():
        if not (recs or c.get("tfx_base") or c.get("wild_shape_active") or c.get("status_fx") or c.get("effects")):
            continue
        mine = [r for r in recs if r["target"] == c["id"]]
        _reconcile_form(g, c, mine, facts)
        mine = [r for r in g.get("timed_fx") or [] if r["target"] == c["id"]]
        ended = []
        _reconcile_mech(c, mine, ended)
        for r, why in ended:
            _end_rec(g, enc, r, why, facts)
        if ended:
            mine = [r for r in g.get("timed_fx") or [] if r["target"] == c["id"]]
            _reconcile_mech(c, mine, [])
        _reconcile_mirror(c, mine, now)
    return facts


def timed_reconcile(st):
    """state.Store.mutate calls this before every save, so ANY command leaves effects and combatants consistent (new encounters pick the effect up again)."""
    g = tgame(st)
    if g is None:
        return []
    enc = st.get("encounter")
    f = timed_expire(g, enc) if (g.get("timed_fx")) else (_reconcile(g, enc) if enc else [])
    return f


# ---- the world clock moves during a fight: 6 s per completed combat round ----
def combat_round_clock(rules):
    """Rules.end_turn calls this when a new round begins: the round that just finished is charged to the world clock (6 s each) through clock.advance, the same
    path `advance-time` uses.  Rounds already charged (enc['charged_rounds']) are never charged twice, so encounter-end's charge_rounds only pays the remainder."""
    st = rules.s
    g = tgame(st)
    enc = st.get("encounter") or {}
    if g is None or not enc.get("active") or not all(k in g for k in ("weather", "wander", "schedule", "clocks", "supplies", "consumables", "flags")):
        return []
    done = enc.get("charged_rounds")
    if done is None:                                   # an encounter that predates the combat clock: pay only the round that just ended, never its whole history
        done = max(0, int(enc.get("round", 1)) - 2)
    n = (int(enc.get("round", 1)) - 1) - done
    if n <= 0:
        return []
    enc["charged_rounds"] = done + n
    ck = _clock()
    per = timed_table().get("defaults", {}).get("combat_round_s", 6)
    facts = ck.advance(g, n * per, f"combat: {n} round(s) of {per} s", rules.r, {"enc": None, "town_table": g.get("town_events") or [], "no_wander": True})
    try:
        import eventlog
        lg = eventlog.current()
        if lg is not None:
            kinds = {"TIME": "TIME", "PART_OF_DAY": "TIME", "WEATHER": "WEATHER", "DAY_ROLL": "TIME", "weather_shift": "WEATHER", "SCHEDULED_EVENT": "TRIG", "WORLD_TURN": "DIRECTOR"}
            for f in facts:
                lg.log(kinds.get(f["type"]) or ("CLOCK" if f["type"].startswith("CLOCK") else "TIME"), data={k: v for k, v in f.items() if k != "type"} | {"ft": f["type"]}, dm=bool(f.get("dm_only")))
    except Exception:
        pass
    return facts


# ---- cast hook ----
def after_cast(rules, c, spell_key, sp, targets, res):
    """Rules.cast calls this after a successful cast: a spell with a duration creates its timed effect(s) on the world clock.  Never raises."""
    try:
        if not res.get("ok", True):
            return res
        k = timed_key(spell_key)
        dur = (sp or {}).get("duration")
        if k is None and not dur:
            return res
        row = timed_table()["effects"].get(k or "", {})
        if row.get("managed_by"):
            return res
        g = tgame(rules.s)
        if g is None:
            return res
        tg = list(targets or [])
        mode = row.get("targets", "one")
        if mode == "self" or not tg:
            tg = [c["id"]]
        limit = {"one": 1, "up_to_3": 3, "up_to_10": 10}.get(mode, 1)
        tg = tg[:limit]
        conc = bool(row.get("concentration")) or bool((sp or {}).get("concentration"))
        if conc and c.get("concentrating") != spell_key:
            import features as F
            res["facts"] = list(res.get("facts", [])) + F.begin_concentration(rules, c, spell_key)
        for tid in tg:
            r = timed_add(rules.s, tid, k or spell_key, caster=c["id"], source=f"cast {spell_key}", duration=None if k else dur, concentration=conc, name=None if k else spell_key)
            res["facts"] = list(res.get("facts", [])) + r["facts"]
    except Exception as e:                                       # a timing helper must never break a cast
        res.setdefault("facts", []).append({"type": "info", "note": f"timed-effect bookkeeping failed: {e}"})
    return res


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
    p = argparse.ArgumentParser(prog="statusfx.py", description="FB-34 status effects (standalone runner)")
    p.add_argument("--seed", type=int)
    p.add_argument("--dm", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("apply"); s.add_argument("target"); s.add_argument("key"); s.add_argument("--source"); s.add_argument("--by"); s.add_argument("--duration"); s.add_argument("--level", type=int)
    s.add_argument("--save", help="ability:dc[:start|end] - save ends"); s.add_argument("--conc-by"); s.add_argument("--stacking")
    s = sub.add_parser("remove"); s.add_argument("target"); s.add_argument("key"); s.add_argument("--levels", type=int, default=1)
    s = sub.add_parser("list"); s.add_argument("target", nargs="?")
    s = sub.add_parser("tick"); s.add_argument("--phase", default="round", choices=["start", "end", "round"]); s.add_argument("--who"); s.add_argument("--save-d20")
    s = sub.add_parser("roster"); s.add_argument("--ansi", action="store_true")
    sub.add_parser("colors")
    s = sub.add_parser("conc-check"); s.add_argument("target"); s.add_argument("damage", type=int); s.add_argument("--save-d20")
    s = sub.add_parser("escape"); s.add_argument("target"); s.add_argument("key"); s.add_argument("--dc", type=int); s.add_argument("--d20", type=int)
    s = sub.add_parser("move"); s.add_argument("target")
    return p


def _unprefix(argv):
    """Accept both `status-apply`-style names (as cli.py would delegate them) and the bare subcommand."""
    argv = list(sys.argv[1:] if argv is None else argv)
    i = 0
    while i < len(argv):
        if argv[i] == "--seed":
            i += 2
            continue
        if argv[i].startswith("-"):
            i += 1
            continue
        if argv[i].startswith("status-"):
            argv[i] = argv[i][7:]
        break
    return argv


def main(argv=None):
    import dice, state as S, rules as R
    a = build_parser().parse_args(_unprefix(argv))
    store = S.Store()
    S.Store.label = "status-" + a.cmd
    seed = a.seed if a.seed is not None else (int(os.environ["DND_ENGINE_SEED"]) if os.environ.get("DND_ENGINE_SEED") else None)
    roller = dice.Roller(seed=seed)
    out = {"ok": True, "command": a.cmd, "facts": []}
    try:
        if a.cmd in ("list", "roster", "colors"):
            out.update(_run(a, store.load(), roller, R))
        else:
            with store.mutate() as st:
                out.update(_run(a, st, roller, R))
    except BF.NeedsRoll as e:
        out = {"ok": True, "command": a.cmd, "needs_roll": e.items, "summary": "A player roll is needed first; nothing has changed. Re-run with the d20 values.", "facts": []}
    except (StatusError, BF.FeatError, ValueError, KeyError, dice.DiceError, R.RulesError) as e:
        out = {"ok": False, "command": a.cmd, "error": str(e), "summary": f"ERROR: {e}", "facts": []}
    print(json.dumps(BF._strip(out, a.dm), ensure_ascii=False, default=list))
    return 0 if out.get("ok") else 2


def _run(a, st, roller, R):
    if a.cmd == "colors":
        return {"summary": json.dumps(data()["disposition"]), "disposition": data()["disposition"], "badges": {**{k: v["letter"] for k, v in data()["conditions"].items()}, **{k: v["letter"] for k, v in data()["effects"].items()}}}
    enc = st.get("encounter")
    if not enc:
        raise StatusError("no encounter: run `new-encounter` first")
    rules = R.Rules(st, roller)
    ctx = BF.Ctx(enc, roller, rules, d20=getattr(a, "d20", None), save_d20=_pairs(getattr(a, "save_d20", None)), dm=a.dm)
    if a.cmd == "roster":
        lines = roster_lines(enc, a.dm, a.ansi)
        return {"summary": "\n".join(lines), "roster": lines}
    if a.cmd == "list":
        cs = [rules.c(a.target)] if a.target else list(enc["combatants"].values())
        rows = [{"id": c["id"], "name": c["name"], "disposition": disposition(c)["key"], "statuses": [{k: v for k, v in s.items() if k in ("key", "name", "letter", "source", "remaining", "stacks", "level", "from", "save")} for s in statuses(c, a.dm)]} for c in cs]
        return {"summary": "\n".join(f"{r['name']} ({r['disposition']}): " + (", ".join(s['name'] for s in r['statuses']) or "none") for r in rows), "creatures": rows}
    if a.cmd == "apply":
        c = rules.c(a.target)
        sv = None
        if a.save:
            q = a.save.split(":")
            sv = {"ability": q[0], "dc": int(q[1]), "when": q[2] if len(q) > 2 else "end"}
        r = apply(ctx, c, a.key, source=a.source, by=a.by, duration=a.duration, save=sv, level=a.level, conc_by=a.conc_by, stacking=a.stacking)
        return {"summary": (f"{c['name']}: {r['key']} applied" if r["applied"] else f"{c['name']}: {r['key']} NOT applied ({r.get('why')})"), "facts": ctx.facts, "result": {k: v for k, v in r.items() if k != "rec"}}
    if a.cmd == "remove":
        c = rules.c(a.target)
        if any((x.get("data") or {}).get("timed") for x in fx(c) if x["key"] == spec_of(a.key)["key"]):
            raise StatusError(f"{a.key} is a timed (world-clock) effect: end it with `effects end {a.key} {c['id']}`")
        r = remove(ctx, c, key=a.key, levels=a.levels)
        return {"summary": " ".join(ctx.lines) or f"removed {r}", "facts": ctx.facts, "result": r}
    if a.cmd == "tick":
        r = tick(ctx, a.phase, a.who)
        return {"summary": " ".join(ctx.lines) or f"{a.phase} tick: {len(r['damage'])} damage, {len(r['ended'])} ended", "facts": ctx.facts, "tick": r}
    if a.cmd == "conc-check":
        c = rules.c(a.target)
        r = concentration_check(ctx, c, a.damage)
        return {"summary": " ".join(ctx.lines) or json.dumps(r), "facts": ctx.facts, "result": r}
    if a.cmd == "escape":
        r = escape(ctx, rules.c(a.target), a.key, dc=a.dc)
        return {"summary": f"escape {'succeeds' if r['success'] else 'fails'} ({r['total']} vs DC {r['dc']})", "facts": ctx.facts, "result": r}
    if a.cmd == "move":
        h = on_move(ctx, rules.c(a.target))
        return {"summary": " ".join(ctx.lines) or "no move-triggered riders", "facts": ctx.facts, "triggered": h}
    raise StatusError(f"unknown command {a.cmd}")


if __name__ == "__main__":
    sys.exit(main())
