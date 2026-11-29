#!/usr/bin/env python3.11
"""scenes.py: scene/town liveliness generators.  `scene <type> --place X` rolls every table, returns FACTS and auto-creates NPC records
(creature DB, T0 extras with mood lean, agenda, attitude and triggers).  Tables are plain JSON (data/tables/*.json) editable like a spreadsheet.
Types: tavern (inn), road, market, dungeon_room, town_reaction.
"""
import json, re, os
import common, npc, clock

_C = {}


def table_file(name):
    p = os.path.join(common.TABLES_DIR, name)
    mt = os.path.getmtime(p)
    if _C.get(name, (None,))[0] != mt:
        _C[name] = (mt, json.load(open(p, encoding="utf8")))
    return _C[name][1]


def roll_expr(roller, expr, who="scene", ctx=""):
    m = re.match(r"^(.*?)\*(\d+)$", expr)
    mult = 1
    if m:
        expr, mult = m.group(1), int(m.group(2))
    if re.fullmatch(r"-?\d+", expr):
        return int(expr) * mult
    expr = expr.replace("-", "+-") if re.search(r"\d-\d", expr) and "d" in expr and False else expr
    return max(0, roller.roll(expr, who=who, context=ctx)["total"]) * mult


def pick(roller, entries, who, ctx):
    """entries = [[value, weight], ...] -> value"""
    w = {str(i): float(e[1]) for i, e in enumerate(entries)}
    k = roller.draw(w, who=who, context=ctx)[0]
    return entries[int(k)][0]


def pick_dice(roller, spec, who, ctx):
    total = roller.roll(spec["dice"], who=who, context=ctx)["total"]
    best = None
    for key, val in spec["entries"]:
        if total >= key:
            best = val
    return total, best


def name(roller, who="scene"):
    n = table_file("names.json")
    f = n["first"][roller.roll(f"1d{len(n['first'])}", who=who, context="name")["total"] - 1]
    l = n["last"][roller.roll(f"1d{len(n['last'])}", who=who, context="name")["total"] - 1]
    return f"{f} {l}"


def _level_weights(tbl, band, weekday):
    base = dict(tbl["occupancy_by_time"][band])
    mult = tbl["weekday_mult"].get(weekday, {})
    return [[lv, w * mult.get(lv, 1.0)] for lv, w in base.items()]


def tavern(game, roller, store, place, d=None, rumors=None, force_level=None, create_npcs=True, session=None, skip_keeper=False):
    tbl = table_file("scene_tavern.json")
    d = d or clock.date_of(game["t"])
    who = "scene:tavern"
    level = force_level or pick(roller, _level_weights(tbl, d["part"], d["weekday"]), who, f"tavern occupancy ({d['part']}, {d['weekday']})")
    patrons = roll_expr(roller, tbl["patrons"][level], who, "patrons")
    mood_roll, mood = pick_dice(roller, tbl["room_mood"], who, "room mood")
    notable_n = roll_expr(roller, tbl["notable_count"][level], who, "notable patrons")
    place_id = common.slug(place)
    npc_ids, notable = [], []
    # the keeper is always behind the bar (even in an empty room) unless the story authors its own innkeeper
    kp = tbl["keeper"]
    if not skip_keeper:
        _, att = pick_dice(roller, {"dice": "2d6", "entries": [[a, b] for a, b in tbl["attitude_2d6"]]}, who, "keeper attitude")
        keeper_name = name(roller, who)
        if create_npcs and store is not None:
            k = npc.create(store, keeper_name, template=kp["template"], tier="T0", agenda=kp["agenda"], attitude=att, location=place, first_seen=session or game.get("session"))
            npc_ids.append(k.id)
            notable.append({"id": k.id, "name": keeper_name, "look": "the keeper", "role_dm_only": kp["role"], "attitude": att, "mood_lean": k.d["mood"]["lean"],
                            "doing": "behind the bar" if level != "empty" else "wiping the bar, expecting no one"})
    profs = [[p, p["weight"]] for p in tbl["professions"]]
    for i in range(notable_n):
        p = pick(roller, profs, who, "notable patron profession")
        _, att = pick_dice(roller, {"dice": "2d6", "entries": [[a, b] for a, b in tbl["attitude_2d6"]]}, who, "patron attitude")
        nm = name(roller, who)
        entry = {"name": nm, "look": p["public"], "role_dm_only": p["id"], "attitude": att, "agenda_dm_only": p["agenda"], "doing": "at a table"}
        if create_npcs and store is not None:
            c = npc.create(store, nm, template=p["template"], tier="T0", agenda=p["agenda"], attitude=att, location=place, first_seen=session or game.get("session"))
            npc_ids.append(c.id); entry["id"] = c.id; entry["mood_lean"] = c.d["mood"]["lean"]
        notable.append(entry)
    rumor = None
    rl = rumors or []
    if rl and roller.draw({"campaign": 0.5, "table": 0.5}, who=who, context="rumor source")[0] == "campaign":
        rumor = {"text": pick(roller, [[r, 1] for r in rl], who, "campaign rumor"), "truth": "per spine", "source": "campaign"}
    else:
        _, rumor = pick_dice(roller, tbl["rumor"], who, "rumor")
        rumor = dict(rumor, source="table")
    _, hook = pick_dice(roller, tbl["hook"], who, "hook")
    _, price = pick_dice(roller, tbl["prices"], who, "prices")
    tr = tbl["trouble"]
    chance = 0.0 if level == "empty" else max(0.0, min(0.9, tr["chance_by_level"][level] + tr["mood_mod"].get(mood, 0.0)))
    fire = roller.draw({"trouble": chance, "none": 1 - chance}, who=who, context="tavern trouble")[0] == "trouble"
    trouble = pick(roller, tr["types"], who, "trouble type") if fire else None
    scene = {"type": "tavern", "place": place, "place_id": place_id, "time_band": d["part"], "weekday": d["weekday"], "occupancy": level, "patrons": patrons, "room_mood": mood,
             "notable": notable, "npc_ids": npc_ids, "rumor": rumor, "hook": hook, "prices": price, "trouble_chance": round(chance, 3), "trouble": trouble,
             "triggers": tbl["triggers"], "when": d["label"]}
    return scene


def generic(kind, game, roller, place=None):
    spec = table_file("scene_generic.json")[kind]
    out = {"type": kind, "place": place, "when": clock.date_of(game["t"])["label"]}
    for t in spec["tables"]:
        who = f"scene:{kind}"
        if "weighted" in t:
            out[t["id"]] = pick(roller, t["weighted"], who, t["id"])
        elif "entries" in t:
            tot, val = pick_dice(roller, t, who, t["id"]); out[t["id"]] = val; out[t["id"] + "_roll"] = tot
        else:
            out[t["id"]] = roll_expr(roller, t["dice"], who, t["id"])
    return out


def generate(kind, game, roller, store=None, place=None, **kw):
    kind = {"inn": "tavern"}.get(kind, kind)
    if kind == "tavern":
        return tavern(game, roller, store, place or "the tavern", **kw)
    return generic(kind, game, roller, place)


def facts_for_narrator(scene):
    """Narrator-safe view: hides agendas and trigger tables."""
    s = {k: v for k, v in scene.items() if k not in ("triggers", "npc_ids")}
    if isinstance(s.get("rumor"), dict):
        s["rumor"] = {"text": s["rumor"]["text"]}
    if "notable" in s:
        s["notable"] = [{k: v for k, v in n.items() if not k.endswith("_dm_only") and k not in ("mood_lean", "id")} for n in s["notable"]]
    return s
