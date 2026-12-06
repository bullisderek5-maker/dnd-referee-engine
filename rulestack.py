#!/usr/bin/env python3.11
"""rulestack.py (DMG-2024 build, area 1, GENERAL, every campaign): the RULES LAYER STACK.  Generalizes ruleconflict.py (FB-21).

The design philosophy: older rules are the FOUNDATION, 2024 is the FUNNEL and primary backbone, homebrew is SANCTIONED.  Nothing is X'd out.

Layers, low -> high (data/tables/dmg/rule_layers.json):  2014_base < 2024_primary < homebrew < table_ruling.
  * resolve(kind, id)      the effective reading: start from the 2014 base, overlay every field the 2024 layer defines (2024 wins where it speaks,
                           2014 shows through where 2024 is silent), overlay the campaign's homebrew, then any table ruling made in play.
                           A registry entry linked to an FB-21 rule-conflict topic honours that topic's setting: pinned a/b -> that layer wins for the
                           action; 'coin' -> one logged d2 (ruleconflict.resolve) for this ONE action; 'fixed' -> the stack as above.
  * provenance(rec)        tags any record (monster, item, spell, rule) with its layer from its `source` (free2024/mm2024book/srd521 -> 2024,
                           open5e-srd -> 2014, custom/pack -> homebrew) or an explicit `_layer`.
  * translate(rec)         reads a 2014-only record through 2024 conventions (term swaps, initiative/PB/speed fields) and keeps the original under _2014.
  * lookup_monster(name)   2024 block if one exists, else the 2014 block translated, plus the campaign homebrew overlay; never refuses older content.
  * rule(g, kind, id, reading, why, by)   records a TABLE RULING in the save (game.dmg.rulestack.rulings); adjudicate.py writes here too.

CLI: cli.py rules-layer list | show <kind:id> | rule <kind:id> <field=value ...> --why ... | monster <name> | conventions
Per campaign: dmg_profile.json -> rulestack {ruleset, homebrew {kind:id: {field: value}}, notes}."""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
# Note: the DMG speaks to house rules and rulings, not to 2014/2024 layering (that is engine design).
DMG_REF = [
    {"pages": "13", "section": "Every DM Is Unique"},
    {"pages": "18-19", "section": "Respect for the DM"},
    {"pages": "27-31", "section": "Resolving Outcomes"},
]
import copy, json, os

import common, dmgprofile as DP

LAYERS = ("2014_base", "2024_primary", "homebrew", "table_ruling")


def layers_table():
    return DP.table("rule_layers")


def registry():
    return DP.table("rule_registry")["entries"]


def _key(kind, rid=None):
    if rid is None and ":" in str(kind):
        return str(kind)
    return f"{kind}:{common.slug(rid) if rid else ''}"


def provenance(rec, source=None):
    """-> layer id for a record (dict) or a bare source tag."""
    if isinstance(rec, dict) and rec.get("_layer") in LAYERS:
        return rec["_layer"]
    src = source or (rec.get("source") if isinstance(rec, dict) else rec) or ""
    m = layers_table()["source_layers"]
    if src in m:
        return m[src]
    s = str(src).lower()
    if any(x in s for x in ("2024", "5.2", "521", "free2024")):
        return "2024_primary"
    if any(x in s for x in ("2014", "5.1", "open5e", "srd51")):
        return "2014_base"
    if any(x in s for x in ("custom", "homebrew", "pack")):
        return "homebrew"
    return "2024_primary"


def _overlay(eff, prov, reading, layer):
    for k, v in (reading or {}).items():
        if k.startswith("_"):
            continue
        eff[k] = copy.deepcopy(v)
        prov[k] = layer


def table_rulings(g):
    return DP.peek_state(g, "rulestack").get("rulings", {})


def stack_for(key, sid=None, g=None, prof=None):
    """-> {layer: reading} for every layer that speaks about `key`."""
    prof = prof or DP.load(sid)
    out = {}
    ent = registry().get(key) or {}
    for ly in ("2014_base", "2024_primary"):
        if ent.get(ly) is not None:
            out[ly] = ent[ly]
    hb = ((prof.get("rulestack") or {}).get("homebrew") or {}).get(key)
    if hb:
        out["homebrew"] = hb
    tr = table_rulings(g).get(key)
    if tr:
        out["table_ruling"] = tr.get("reading", tr)
    return out


def resolve(kind, rid=None, sid=None, g=None, roller=None, who="rulestack", prof=None):
    """-> {key, effective, winner, layers, provenance, conflict, tag}.  Unknown keys return effective {} with layers [] (never raises)."""
    key = _key(kind, rid)
    prof = prof or DP.load(sid)
    st = stack_for(key, g=g, prof=prof)
    ent = registry().get(key) or {}
    eff, prov = {}, {}
    order = [ly for ly in LAYERS if ly in st]
    conflict = None
    pinned = None
    if ent.get("conflict_topic"):
        try:
            import ruleconflict
            topic = ruleconflict.find(ent["conflict_topic"])
            mode = ruleconflict.mode_for(topic)
            conflict = {"topic": topic["id"], "mode": mode}
            if mode in ("a", "b"):
                pinned = ent["conflict_map"].get(mode)
            elif str(mode) in ("2024", "2014"):                     # topics with their own setting (rage_version = 2024 | 2014 | coin)
                pinned = "2024_primary" if str(mode) == "2024" else "2014_base"
            elif mode == "coin" and roller is not None:
                rc = ruleconflict.resolve(roller, topic["id"], who=who)
                pinned = ent["conflict_map"].get(rc["winner"])
                conflict.update(winner=rc["winner"], tag=rc["tag"], fact=rc["fact"])
        except Exception as e:                                  # a missing topic never breaks the stack
            conflict = {"error": str(e)}
    for ly in order:
        _overlay(eff, prov, st[ly], ly)
    if pinned and pinned in st and "table_ruling" not in st:     # a pinned/flipped edition beats the default stack for THIS action (a table ruling still wins)
        keep = ["2014_base"] if pinned == "2014_base" else [ly for ly in ("2014_base", "2024_primary") if ly in st] if pinned == "2024_primary" else [pinned]
        if "homebrew" in st and "homebrew" not in keep:
            keep.append("homebrew")
        eff, prov = {}, {}
        for ly in keep:
            _overlay(eff, prov, st[ly], ly)
    winner = max(set(prov.values()), key=LAYERS.index) if prov else None
    return {"key": key, "effective": eff, "winner": winner, "layers": order, "provenance": prov, "conflict": conflict, "pinned": pinned,
            "tag": f"[rules: {key} -> {winner or 'no reading'}]"}


def rule(g, kind, rid=None, reading=None, why="", by="DM", t=None):
    """Record a TABLE RULING (highest layer) for `kind:id` in the save.  Never deletes an earlier ruling: it is kept in history."""
    key = _key(kind, rid)
    st = DP.state(g, "rulestack")
    rl = st.setdefault("rulings", {})
    hist = st.setdefault("history", [])
    if key in rl:
        hist.append({"key": key, **rl[key], "superseded_t": t if t is not None else g.get("t")})
    rl[key] = {"reading": dict(reading or {}), "why": why, "by": by, "t": t if t is not None else g.get("t")}
    return rl[key]


def translate(rec):
    """A 2014-layer record read through 2024 conventions.  Returns a NEW dict tagged _layer 2014_base, translated True, original under _2014."""
    if not isinstance(rec, dict):
        return rec
    tl = layers_table()["translate_2014"]
    out = copy.deepcopy(rec)
    terms = tl["terms"]

    def swap(v):
        if isinstance(v, str):
            for a, b in terms.items():
                if a in v and len(a) > 3:
                    v = v.replace(a, b)
            return v
        if isinstance(v, list):
            return [swap(x) for x in v]
        if isinstance(v, dict):
            return {terms.get(k, k): swap(x) for k, x in v.items()}
        return v
    out = swap(out)
    mf = tl["monster_fields"]
    ab = out.get("abilities") or {}
    if mf.get("add_initiative_from_dex") and "initiative_bonus" not in out and isinstance(ab.get("dex"), dict):
        out["initiative_bonus"] = ab["dex"].get("mod", 0)
        out["initiative_passive"] = 10 + out["initiative_bonus"]
    if mf.get("add_pb_from_cr") and "pb" not in out and out.get("cr") is not None:
        try:
            import monsters
            out["pb"] = monsters.pb_for_cr(out["cr"])
        except Exception:
            pass
    if mf.get("speed_default_walk") and isinstance(out.get("speed"), (int, float)):
        out["speed"] = {"walk": out["speed"]}
    out["_layer"] = "2014_base"
    out["translated"] = True
    out["_2014"] = {k: v for k, v in rec.items() if not str(k).startswith("_")}
    return out


def lookup_monster(name, sid=None, prof=None):
    """2024 block when one exists; else the 2014 block translated; the campaign homebrew overlay (rulestack.homebrew['monster:<slug>']) on top."""
    import monsters
    prof = prof or DP.load(sid)
    rec = monsters.get(name)
    layer = provenance(rec)
    out = translate(rec) if layer == "2014_base" else copy.deepcopy(rec)
    out.setdefault("_layer", layer)
    hb = ((prof.get("rulestack") or {}).get("homebrew") or {}).get(_key("monster", rec.get("name", name)))
    if hb:
        out.update(hb)
        out["_homebrew"] = sorted(hb)
    return out


def conventions():
    return layers_table()["translate_2014"]["conventions"]


def listing(sid=None, g=None):
    prof = DP.load(sid)
    keys = set(registry()) | set(((prof.get("rulestack") or {}).get("homebrew") or {})) | set(table_rulings(g))
    return [{"key": k, "layers": list(stack_for(k, g=g, prof=prof)), "winner": resolve(k, g=g, prof=prof)["winner"]} for k in sorted(keys)]


# ------------------------------------------------------------------ CLI
def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "rules-layer", res)
    act, rest = (a.rest or ["list"])[0], (a.rest or [])[1:]
    st, g = s.peek()
    if act == "list":
        rows = listing(g=g)
        return out({"ok": True, "summary": f"{len(rows)} layered rules (2014 base < 2024 primary < homebrew < table ruling)", "facts": [], "rules": rows})
    if act == "conventions":
        return out({"ok": True, "summary": "2014 -> 2024 reading conventions", "facts": [], "conventions": conventions()})
    if act == "show" and rest:
        with s.mutate("rules-layer") as st2:
            r = resolve(rest[0], g=s.game(st2), roller=ctx.roller)
        facts = [r["conflict"]["fact"]] if (r.get("conflict") or {}).get("fact") else []
        return out({"ok": True, "summary": r["tag"], "facts": facts, **r})
    if act == "monster" and rest:
        rec = lookup_monster(" ".join(rest))
        return out({"ok": True, "summary": f"{rec.get('name')}: layer {rec['_layer']}{' (translated from 2014)' if rec.get('translated') else ''}", "facts": [],
                    "monster": {k: rec.get(k) for k in ("name", "_layer", "translated", "cr", "ac", "hp", "initiative_bonus", "pb", "speed", "_homebrew")}})
    if act == "rule" and rest:
        reading = dict(x.split("=", 1) for x in rest[1:] if "=" in x)
        with s.mutate("rules-layer") as st2:
            g2 = s.game(st2)
            r = rule(g2, rest[0], reading=reading, why=a.why or "", by=a.by or "DM")
            s.log("FACT", data={"type": "TABLE_RULING", "key": _key(rest[0]), **r})
        return out({"ok": True, "summary": f"table ruling recorded for {_key(rest[0])}", "facts": [{"type": "TABLE_RULING", "dm_only": True, "key": _key(rest[0]), **r}]})
    return out({"ok": False, "summary": "usage: rules-layer list | show <kind:id> | rule <kind:id> field=value ... [--why] | monster <name> | conventions", "facts": []})


def register(add):
    s = add("rules-layer", cmd, help="DMG-2024 area 1: rules layer stack (2014 base < 2024 primary < homebrew < table ruling): list | show <kind:id> | rule <kind:id> k=v --why | monster <name> | conventions")
    s.add_argument("rest", nargs="*"); s.add_argument("--why"); s.add_argument("--by")
