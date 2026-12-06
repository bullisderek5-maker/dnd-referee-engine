#!/usr/bin/env python3.11
"""treasure.py (DMG-2024 build, area 2, GENERAL, every campaign): the TREASURE AND MAGIC ITEM ECONOMY.  Extends purse.py (coin and inventory land there).

Loot becomes a decision the DM makes ahead of time, not an afterthought:
  * hoard(roller, level, theme)    a hoard sized by TIER and flavored by THEME: coins (some pp), gems and art objects by value band, trade goods,
                                   trade bars, and magic items whose RARITY is gated by party level and whose CATEGORY follows the theme.
  * individual(roller, cr)         pocket coin for one creature.
  * award(g, hoard)                coin -> purse, items -> the party inventory (each tagged with its rules layer), and the CADENCE ledger.
  * cadence(g, level, size)        is the party behind / on / ahead of the expected magic-item curve for its level.
  * attune / unattune / attuned    three slots per creature (profile override per character); a cursed item locks its attunement.
  * craft_plan / craft_start / craft_work   SRD 5.2.1 crafting: days and gp by rarity (consumables halved), assistants divide the time,
                                   materials availability (city 75 %, elsewhere 25 %, retry after 7 days), the tool by category.
  * sentient(roller, item)         SRD sentient-item generator (abilities, alignment, communication, senses, purpose) + conflict(DC 12 + Cha mod).
  * value(item) / resilience(item) / curse_overlay(roller)
Every random pick is the engine's logged dice (roller.roll / roller.draw).  Per campaign: dmg_profile.json treasure {themes, default_theme,
trade_goods (local lots), coin_names, sentient_chance, cursed_chance, attunement_slots {char: n}, notes}.
CLI: cli.py treasure hoard [--level N] [--theme T] [--award] | individual --cr X | cadence | item <name> | value <name> | attune <who> <item> |
     unattune <who> <item> | attuned [who] | craft <item> [--assistants N] [--city] | craft-work <id> <days> | sentient <item> | themes"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "120-121", "section": "Adventure Rewards"},
    {"pages": "213", "section": "Treasure Themes"},
    {"pages": "213", "section": "Coins"},
    {"pages": "214", "section": "Gemstones"},
    {"pages": "215", "section": "Art Objects"},
    {"pages": "216-226", "section": "Magic Items"},
    {"pages": "218", "section": "Awarding Magic Items"},
    {"pages": "220-221", "section": "Crafting Magic Items"},
    {"pages": "224-225", "section": "Artifacts"},
    {"pages": "226", "section": "Sentient Magic Items"},
    {"pages": "326-331", "section": "Random Magic Items"},
]
import math, re

import common, dmgprofile as DP

RAR_ORDER = ("common", "uncommon", "rare", "very_rare", "legendary", "artifact")


def T():
    return DP.table("treasure")


def items_db():
    return DP.table("magic_items_srd521")["items"]


def _band(level, table):
    level = int(level or 1)
    for k, v in table.items():
        if k.startswith("_"):
            continue
        lo, hi = (int(x) for x in k.split("-"))
        if lo <= level <= hi:
            return v
    return None


def _roll(roller, expr, ctx):
    return max(0, roller.roll(expr, who="treasure", context=ctx)["total"])


def find_item(name):
    db = items_db()
    sid = common.slug(name)
    if sid in db:
        return dict(db[sid])
    m = re.match(r"^(.*?)[ ,]*\(?(\+\d)\)?$", name.strip())             # "Weapon +2" / "+1 Longsword" style
    for k, v in db.items():
        if v["name"].lower() == name.lower():
            return dict(v)
    hits = [v for v in db.values() if name.lower() in v["name"].lower()]
    if len(hits) == 1:
        return dict(hits[0])
    if m:
        base = [v for v in db.values() if v["name"].lower().startswith(m.group(1).lower().strip()) and isinstance(v.get("rarity"), dict)]
        if base:
            out = dict(base[0]); out["variant"] = m.group(2); return out
    raise KeyError(f"magic item {name!r}: {'ambiguous: ' + ', '.join(h['name'] for h in hits[:8]) if hits else 'not in the SRD 5.2.1 index (homebrew items: add to the campaign profile)'}")


def rarity_of(item, variant=None):
    r = item.get("rarity")
    if isinstance(r, dict):
        v = variant or item.get("variant")
        if v in r:
            return r[v]
        return sorted(r.values(), key=RAR_ORDER.index)[0]
    return "rare" if r in (None, "rarity_varies") else r


def themes(sid=None, prof=None):
    prof = prof or DP.load(sid)
    out = dict(T()["themes"])
    out.update((prof.get("treasure") or {}).get("themes") or {})
    return out


def draw_rarity(roller, level):
    w = _band(level, T()["rarity_by_level"])
    pick, _, _ = roller.draw(w, who="treasure", context=f"magic item rarity for party level {level}")
    return pick


def draw_item(roller, level, theme="mixed", sid=None, prof=None):
    """One magic item: rarity by level, category by theme, then a fair draw among the SRD items that match (variant items take the variant
    that has that rarity).  Falls back to any category with that rarity, then one rarity lower, so it never comes back empty."""
    th = themes(sid, prof).get(theme) or T()["themes"]["mixed"]
    rar = draw_rarity(roller, level)
    cat, _, _ = roller.draw(th, who="treasure", context=f"magic item category ({theme})")
    db = items_db()

    def pool(c, r):
        out = {}
        for k, v in db.items():
            if c and v["category"] != c:
                continue
            rv = v.get("rarity")
            if isinstance(rv, dict):
                if r in rv.values():
                    out[k] = 1
            elif (rv if rv != "rarity_varies" else "rare") == r and rv != "artifact":
                out[k] = 1
        return out
    order = [(cat, rar), (None, rar)] + [(None, RAR_ORDER[i]) for i in range(RAR_ORDER.index(rar) - 1, -1, -1)]
    for c, r in order:
        p = pool(c, r)
        if p:
            k, _, _ = roller.draw(p, who="treasure", context=f"magic item ({c or 'any'}, {r})")
            it = dict(db[k])
            if isinstance(it.get("rarity"), dict):
                it["variant"] = next(vk for vk, vr in it["rarity"].items() if vr == r)
            it["rarity_drawn"] = r
            it["_layer"] = "2024_primary"
            return it
    raise ValueError("no magic item could be drawn")


def _gem(roller, band):
    names = T()["gems"].get(str(band)) or ["gemstone"]
    n, _, _ = roller.draw({x: 1 for x in names}, who="treasure", context=f"gem ({band} gp)")
    return {"kind": "gem", "name": n, "value_gp": band}


def _art(roller, band):
    a = T()["art"]
    mats = a["materials"].get(str(band)) or ["fine work"]
    m, _, _ = roller.draw({x: 1 for x in mats}, who="treasure", context=f"art material ({band} gp)")
    f, _, _ = roller.draw({x: 1 for x in a["forms"]}, who="treasure", context="art form")
    mo, _, _ = roller.draw({x: 1 for x in a["motifs"]}, who="treasure", context="art motif")
    return {"kind": "art", "name": f"{m} {f} showing {mo}", "value_gp": band}


def individual(roller, cr):
    try:
        lvl = math.ceil(float(str(cr).split("/")[0]) / (float(str(cr).split("/")[1]) if "/" in str(cr) else 1))
    except ValueError:
        lvl = 1
    tier = DP.tier(max(1, lvl))
    spec = T()["individual"]["by_tier"][str(tier)]
    n = _roll(roller, spec["dice"], f"individual treasure (CR {cr})") * spec["mult"]
    return {"coins": {spec["coin"]: n}, "value_gp": n * (10 if spec["coin"] == "pp" else 1), "tier": tier}


def hoard(roller, level, theme=None, sid=None, prof=None):
    prof = prof or DP.load(sid)
    tp = prof.get("treasure") or {}
    theme = theme or tp.get("default_theme") or "mixed"
    tier = DP.tier(level)
    spec = T()["hoard"]["by_tier"][str(tier)]
    gp = _roll(roller, spec["coins"]["dice"], f"hoard coins tier {tier}") * spec["coins"]["mult"]
    pp = int(gp * T()["hoard"]["pp_share"]) // 10 if tier >= 2 else 0
    coins = {"gp": gp - pp * 10, "pp": pp, "sp": _roll(roller, "2d6", "hoard silver") * (10 if tier == 1 else 0)}
    gems, art, trade, bars, magic = [], [], [], [], []
    for _ in range(_roll(roller, spec["gems"]["count"], "hoard gem count")):
        b, _, _ = roller.draw({str(x): 1 for x in spec["gems"]["bands"]}, who="treasure", context="gem value band")
        gems.append(_gem(roller, int(b)))
    for _ in range(_roll(roller, spec["art"]["count"], "hoard art count")):
        b, _, _ = roller.draw({str(x): 1 for x in spec["art"]["bands"]}, who="treasure", context="art value band")
        art.append(_art(roller, int(b)))
    goods = dict(T()["trade_goods"]["items"])
    goods.update(tp.get("trade_goods") or {})
    if DP.chance(roller, spec["trade"]["p"], "hoard has trade goods", "treasure"):
        for _ in range(_roll(roller, spec["trade"]["count"], "trade-good lots")):
            g, _, _ = roller.draw({k: 1 for k in goods}, who="treasure", context="trade good")
            units = _roll(roller, "1d10", "trade-good units")
            trade.append({"kind": "trade", "name": g, "units": units, "value_gp": round(goods[g] * units, 2)})
    if DP.chance(roller, spec["bars"]["p"], "hoard has trade bars", "treasure"):
        for _ in range(_roll(roller, spec["bars"]["count"], "trade bars")):
            m, _, _ = roller.draw({x: 1 for x in spec["bars"]["metal"]}, who="treasure", context="bar metal")
            bars.append({"kind": "bar", "name": f"{m} bar (1 lb)", "value_gp": T()["bars"][m]})
    for _ in range(_roll(roller, spec["magic"]["count"], "hoard magic item count")):
        it = draw_item(roller, level, theme, prof=prof)
        if not it.get("cursed") and DP.chance(roller, float(tp.get("cursed_chance", 0.05)), "magic item carries a curse", "treasure"):
            it["curse_overlay"] = curse_overlay(roller)
            it["cursed"] = True
        if not it.get("consumable") and DP.chance(roller, float(tp.get("sentient_chance", 0.02)), "magic item is sentient", "treasure"):
            it["sentient"] = sentient(roller, it)
        magic.append(it)
    val = gp + pp * 10 + coins["sp"] / 10 + sum(x["value_gp"] for x in gems + art + trade + bars)
    return {"tier": tier, "level": level, "theme": theme, "coins": coins, "gems": gems, "art": art, "trade": trade, "bars": bars,
            "magic": [{k: v for k, v in m.items() if k in ("id", "name", "category", "rarity_drawn", "variant", "attunement", "attune_by", "cursed", "curse_overlay", "sentient", "consumable", "charges", "_layer")} for m in magic],
            "value_gp_non_magic": round(val, 2)}


def _magic_label(m):
    return m["name"] + (f" ({m['variant']})" if m.get("variant") else "")


def award(g, h, to="party", why="hoard"):
    """Coins -> purse; gems/art/trade/bars/magic -> inventory of `to`; magic items -> the cadence ledger.  Returns the ledger entry."""
    import purse
    for c, n in (h.get("coins") or {}).items():
        if n:
            purse.add(g, f"{int(n)}{c}", why)
    for x in h.get("gems", []) + h.get("art", []) + h.get("trade", []) + h.get("bars", []):
        purse.item_add(g, to, f"{x['name']}{' x' + str(x['units']) if x.get('units') else ''} [{x['value_gp']} gp]")
    st = DP.state(g, "treasure")
    led = st.setdefault("awarded", [])
    for m in h.get("magic", []):
        purse.item_add(g, to, f"{_magic_label(m)} [magic, {m.get('rarity_drawn') or rarity_of(m)}]")
        led.append({"item": _magic_label(m), "rarity": m.get("rarity_drawn") or rarity_of(m), "consumable": bool(m.get("consumable")), "to": to, "t": g.get("t"),
                    "why": why, "cursed": bool(m.get("cursed")), "layer": m.get("_layer", "2024_primary")})
        if m.get("sentient"):
            st.setdefault("sentient", {})[_magic_label(m)] = m["sentient"]
        if m.get("cursed"):
            st.setdefault("cursed", {})[_magic_label(m)] = m.get("curse_overlay") or {"id": "srd", "effect": "see the item's text"}
    try:                                                   # Phase 3 #5 (2026-12-05): notable items get a provenance chain (queued here, no dice; generated on sweep / time)
        import provenance as _prov
        _prov.on_award(g, [{"item": _magic_label(m), "rarity": m.get("rarity_drawn") or rarity_of(m)} for m in h.get("magic", [])])
    except Exception:
        pass
    return {"magic": [_magic_label(m) for m in h.get("magic", [])], "ledger_size": len(led)}


def cadence(g, level, party_size=4):
    c = T()["cadence"]
    target = c["target_by_level"][str(max(1, min(20, int(level))))] * party_size / 4.0
    have = sum(1 for x in DP.peek_state(g, "treasure").get("awarded", []) if not x.get("consumable"))
    gap = have - target
    status = "behind" if gap < -c["behind_margin"] else "ahead" if gap > c["ahead_margin"] else "on_track"
    advice = {"behind": "the party is light on permanent magic for its level: seed one in the next hoard or quest reward",
              "ahead": "the party is item-rich: lean on coin, consumables, story rewards and gifts next",
              "on_track": "pace is right: keep one permanent item per significant milestone"}[status]
    return {"level": level, "party_size": party_size, "target": round(target, 1), "permanent_items": have, "status": status, "advice": advice}


# ------------------------------------------------------------------ attunement
def slots_for(who, sid=None, prof=None):
    prof = prof or DP.load(sid)
    return int(((prof.get("treasure") or {}).get("attunement_slots") or {}).get(who, T()["attunement"]["slots"]))


def attuned(g, who=None):
    a = DP.peek_state(g, "treasure").get("attunement", {})
    return a if who is None else a.get(who, [])


def attune(g, who, item_name, char_class=None, sid=None, prof=None, force=False):
    try:
        it = find_item(item_name)
    except KeyError:
        it = {"name": item_name, "attunement": True, "homebrew": True}
    if not it.get("attunement") and not force:
        raise ValueError(f"{it['name']} does not require attunement")
    need = (it.get("attune_by") or "").lower()
    if need and char_class and not force:
        ok = char_class.lower() in need or ("spellcaster" in need and char_class.lower() in ("bard", "cleric", "druid", "paladin", "ranger", "sorcerer", "warlock", "wizard", "artificer"))
        if not ok:
            raise ValueError(f"{it['name']} requires attunement by {it['attune_by']}; {who} is a {char_class}")
    st = DP.state(g, "treasure")
    cur = st.setdefault("attunement", {}).setdefault(who, [])
    if it["name"] in cur:
        return cur
    if len(cur) >= slots_for(who, sid, prof):
        raise ValueError(f"{who} is already attuned to {len(cur)} items ({', '.join(cur)}); end one first")
    cur.append(it["name"])
    return cur


def unattune(g, who, item_name):
    st = DP.state(g, "treasure")
    cur = st.setdefault("attunement", {}).setdefault(who, [])
    hit = next((x for x in cur if x.lower() == item_name.lower() or common.slug(x) == common.slug(item_name)), None)
    if not hit:
        raise ValueError(f"{who} is not attuned to {item_name}")
    cursed = st.get("cursed", {})
    try:
        base_cursed = find_item(hit).get("cursed")
    except KeyError:
        base_cursed = False
    if hit in cursed or base_cursed:
        raise ValueError(f"{hit} is cursed: attunement cannot be ended until the curse is broken (Remove Curse or the item's own condition)")
    cur.remove(hit)
    return cur


def break_curse(g, item_name):
    st = DP.state(g, "treasure")
    st.setdefault("cursed", {}).pop(item_name, None)
    st.setdefault("curses_broken", []).append(item_name)
    return True


# ------------------------------------------------------------------ value, crafting, resilience, sentience, curses
def value(item_name, base_cost_gp=0):
    it = find_item(item_name) if isinstance(item_name, str) else item_name
    r = rarity_of(it)
    v = T()["values_gp"].get(r)
    if v is None:
        return {"item": it["name"], "rarity": r, "value_gp": None, "note": "priceless"}
    if it.get("consumable") and it["name"] != "Spell Scroll":
        v = v * T()["consumable_value_factor"]
    return {"item": it["name"], "rarity": r, "value_gp": v + base_cost_gp}


def resilience(item_name):
    it = find_item(item_name) if isinstance(item_name, str) else item_name
    r = rarity_of(it)
    return {"item": it["name"], "artifact": r == "artifact", "resistance_all_damage": r != "artifact" and it.get("category") not in ("Potion", "Scroll"),
            "rule": T()["resilience"]["rule"]}


def craft_plan(item_name, assistants=0, city=False, base_cost_gp=0):
    it = find_item(item_name) if isinstance(item_name, str) else item_name
    c = T()["crafting"]
    r = rarity_of(it)
    if r not in c["time_days"]:
        raise ValueError(f"{it['name']} ({r}) cannot be crafted by these rules")
    f = c["consumable_factor"] if it.get("consumable") and it["name"] != "Spell Scroll" else 1
    days = c["time_days"][r] * f
    workers = 1 + max(0, int(assistants))
    return {"item": it["name"] + (f" ({it['variant']})" if it.get("variant") else ""), "rarity": r, "days": math.ceil(days / workers), "workdays_total": days,
            "hours_per_day": c["hours_per_day"], "cost_gp": c["cost_gp"][r] * f + base_cost_gp, "tool": c["tools"].get(it["category"]),
            "needs": c["needs"], "materials_chance": c["materials_chance"]["city" if city else "other"], "assistants": workers - 1,
            "assistant_note": "normally only one assistant; more is the DM's call" if workers - 1 > c["default_max_assistants"] else None}


def craft_start(g, roller, who, item_name, assistants=0, city=False):
    plan = craft_plan(item_name, assistants, city)
    ok = DP.chance(roller, plan["materials_chance"], f"crafting materials available for {plan['item']}", "treasure")
    st = DP.state(g, "treasure")
    jobs = st.setdefault("crafting", {})
    jid = f"craft_{len(jobs) + 1}"
    jobs[jid] = {"who": who, **plan, "materials": ok, "done_days": 0, "status": "working" if ok else "waiting_materials",
                 "retry_after_days": None if ok else T()["crafting"]["materials_retry_days"], "t": g.get("t")}
    return jid, jobs[jid]


def craft_work(g, jid, days):
    job = DP.state(g, "treasure").get("crafting", {}).get(jid)
    if not job:
        raise ValueError(f"no crafting job {jid}")
    if job["status"] != "working":
        raise ValueError(f"{jid} is {job['status']}")
    job["done_days"] += int(days)
    if job["done_days"] >= job["days"]:
        job["status"] = "finished"
    return job


def _table_pick(table, roll):
    for hi, v in table:
        if roll <= hi:
            return v
    return table[-1][1]


def sentient(roller, item):
    s = T()["sentient"]
    ab = {k: roller.roll("4d6kh3", who="treasure", context=f"sentient item {k}")["total"] for k in ("int", "wis", "cha")}
    al = _table_pick(s["alignment_d100"], roller.roll("1d100", who="treasure", context="sentient item alignment")["total"])
    com = _table_pick(s["communication_d10"], roller.roll("1d10", who="treasure", context="sentient item communication")["total"])
    sen = s["senses_d4"][roller.roll("1d4", who="treasure", context="sentient item senses")["total"] - 1]
    pur = s["purpose_d10"][roller.roll("1d10", who="treasure", context="sentient item purpose")["total"] - 1]
    cha_mod = (ab["cha"] - 10) // 2
    return {"abilities": ab, "alignment": al, "communication": com, "senses": sen, "purpose": pur, "conflict_dc": 12 + cha_mod}


def sentient_conflict(roller, bearer, item_label, dc, save_mod=0, d20=None):
    r = roller.roll(f"d20{save_mod:+d}" if save_mod else "d20", who=bearer, context=f"Charisma save vs sentient {item_label} (DC {dc})")
    total = r["total"] if d20 is None else int(d20) + save_mod
    ok = total >= dc
    out = {"bearer": bearer, "item": item_label, "dc": dc, "total": total, "pass": ok}
    if not ok:
        d, _, _ = roller.draw({x: 1 for x in T()["sentient"]["demands"]}, who="treasure", context="sentient item demand")
        out["demand"] = d
        out["if_refused"] = T()["sentient"]["refusal"]
    return out


def curse_overlay(roller):
    lst = T()["curse_overlays"]["list"]
    k, _, _ = roller.draw({c["id"]: 1 for c in lst}, who="treasure", context="curse overlay")
    return next(c for c in lst if c["id"] == k)


# ------------------------------------------------------------------ CLI
def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "treasure", res)
    act, rest = (a.rest or ["cadence"])[0], (a.rest or [])[1:]
    st, g = s.peek()
    prof = DP.load()
    lvl = a.level or ((prof.get("party") or {}).get("level")) or 1
    size = a.size or ((prof.get("party") or {}).get("size")) or 4
    try:
        if act == "hoard":
            if a.award:
                with s.mutate("treasure") as st2:
                    g2 = s.game(st2)
                    h = hoard(ctx.roller, lvl, a.theme, prof=prof)
                    led = award(g2, h, why=a.why or "hoard")
                    s.log("FACT", data={"type": "TREASURE_AWARD", "tier": h["tier"], "theme": h["theme"], "magic": led["magic"]})
            else:
                h = hoard(ctx.roller, lvl, a.theme, prof=prof)
            return out({"ok": True, "summary": f"tier {h['tier']} {h['theme']} hoard: {h['coins']}, {len(h['gems'])} gems, {len(h['art'])} art, {len(h['magic'])} magic"
                        + (" (AWARDED)" if a.award else " (DM-only preview; --award to give it)"), "facts": [{"type": "TREASURE_HOARD", "dm_only": not a.award, **h}], "hoard": h})
        if act == "individual":
            return out({"ok": True, "summary": "individual treasure", "facts": [], **individual(ctx.roller, a.cr or "1")})
        if act == "cadence":
            c = cadence(g, lvl, size)
            return out({"ok": True, "summary": f"magic-item cadence: {c['status']} ({c['permanent_items']}/{c['target']})", "facts": [{"type": "TREASURE_CADENCE", "dm_only": True, **c}], **c})
        if act in ("item", "value", "resilience") and rest:
            nm = " ".join(rest)
            it = find_item(nm)
            return out({"ok": True, "summary": it["name"], "facts": [], "item": it, "value": value(it), "resilience": resilience(it)})
        if act == "themes":
            return out({"ok": True, "summary": "treasure themes", "facts": [], "themes": themes(prof=prof)})
        if act == "attuned":
            return out({"ok": True, "summary": "attunement", "facts": [], "attunement": attuned(g, rest[0] if rest else None)})
        if act == "log" and rest:                                   # record an item the party ALREADY has (found before this ledger existed) for the cadence
            with s.mutate("treasure") as st2:
                g2 = s.game(st2)
                nm = " ".join(rest)
                try:
                    it = find_item(nm); rar = rarity_of(it); cons = bool(it.get("consumable"))
                except KeyError:
                    rar, cons = a.rarity or "uncommon", False
                DP.state(g2, "treasure").setdefault("awarded", []).append({"item": nm, "rarity": rar, "consumable": cons, "to": a.who or "party", "t": g2.get("t"), "why": a.why or "logged (found earlier)", "layer": "2024_primary"})
            return out({"ok": True, "summary": f"logged {nm} ({rar}) in the treasure ledger", "facts": [], "cadence": cadence(g2, lvl, size)})
        if act in ("attune", "unattune", "craft", "craft-work", "sentient", "break-curse") and rest:
            with s.mutate("treasure") as st2:
                g2 = s.game(st2)
                if act == "attune":
                    r = {"attuned": attune(g2, rest[0], " ".join(rest[1:]), char_class=a.char_class, force=a.force)}
                elif act == "unattune":
                    r = {"attuned": unattune(g2, rest[0], " ".join(rest[1:]))}
                elif act == "break-curse":
                    r = {"broken": break_curse(g2, " ".join(rest))}
                elif act == "craft":
                    jid, job = craft_start(g2, ctx.roller, a.who or "party", " ".join(rest), a.assistants or 0, a.city)
                    r = {"job": jid, **job}
                elif act == "craft-work":
                    r = craft_work(g2, rest[0], int(rest[1]))
                else:
                    it = find_item(" ".join(rest))
                    sn = sentient(ctx.roller, it)
                    DP.state(g2, "treasure").setdefault("sentient", {})[it["name"]] = sn
                    r = {"item": it["name"], "sentient": sn}
            return out({"ok": True, "summary": f"treasure {act}", "facts": [{"type": "TREASURE_" + act.upper().replace("-", "_"), "dm_only": act in ("sentient",), **r}], **r})
    except (KeyError, ValueError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})
    return out({"ok": False, "summary": "usage: treasure hoard|individual|cadence|log|item|value|themes|attune|unattune|attuned|craft|craft-work|sentient|break-curse", "facts": []})


def register(add):
    s = add("treasure", cmd, help="DMG-2024 area 2: treasure and magic items: hoard [--level --theme --award] | individual --cr | cadence | log <item> [--rarity --who] | item|value <name> | themes | attune|unattune <who> <item> | attuned | craft <item> | craft-work <id> <days> | sentient <item> | break-curse <item>")
    s.add_argument("rest", nargs="*"); s.add_argument("--level", type=int); s.add_argument("--size", type=int); s.add_argument("--theme"); s.add_argument("--award", action="store_true")
    s.add_argument("--cr"); s.add_argument("--why"); s.add_argument("--who"); s.add_argument("--assistants", type=int); s.add_argument("--city", action="store_true")
    s.add_argument("--class", dest="char_class"); s.add_argument("--force", action="store_true"); s.add_argument("--rarity")
