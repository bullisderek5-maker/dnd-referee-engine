#!/usr/bin/env python3.11
"""appearance.py: seeded APPEARANCE and NAME generation for T0/T1 NPCs (v2.1, D).  Tables: data/tables/appearance.json + names_cultures.json (editable).
A record's appearance is drawn ONCE from a roller seeded by (campaign seed, npc id, 'appearance'), stored on the record and never re-rolled.
Tables-drawn text is a FACT the narrator may voice; nothing here changes stats."""
import hashlib, json, os
import common, dice

_C = {}


def table(name):
    p = os.path.join(common.TABLES_DIR, name)
    mt = os.path.getmtime(p)
    if _C.get(name, (None,))[0] != mt:
        _C[name] = (mt, json.load(open(p, encoding="utf8")))
    return _C[name][1]


def seed_for(cid, tag="appearance", campaign_seed=None):
    import npc
    h = hashlib.sha256(f"{campaign_seed or npc.world_seed()}|{cid}|{tag}".encode()).hexdigest()
    return int(h[:12], 16)


def _roller(cid, tag, campaign_seed=None):
    return dice.Roller(seed=seed_for(cid, tag, campaign_seed), log_enabled=False)


def _pick(r, entries):
    tot = sum(w for _, w in entries)
    x = r.uniform() * tot
    acc = 0
    for v, w in entries:
        acc += w
        if x < acc:
            return v
    return entries[-1][0]


def cultures():
    return table("names_cultures.json")["cultures"]


def make_name(cid, culture=None, gender=None, campaign_seed=None):
    t = table("names_cultures.json")
    culture = culture or t["default_culture"]
    if culture not in t["cultures"]:
        raise KeyError(f"unknown name culture {culture!r}; known: {', '.join(t['cultures'])}")
    r = _roller(cid, "name", campaign_seed)
    g = gender or _pick(r, table("appearance.json")["gender"])
    c = t["cultures"][culture]
    pool = c["given"].get(g) or c["given"]["neutral"]
    if g != "neutral" and r.uniform() < 0.2:
        pool = pool + c["given"]["neutral"]
    return f"{pool[int(r.uniform() * len(pool))]} {c['family'][int(r.uniform() * len(c['family']))]}", g, culture


def generate(cid, template=None, culture=None, gender=None, campaign_seed=None):
    """-> appearance dict (stored on the record)."""
    A = table("appearance.json")
    r = _roller(cid, "appearance", campaign_seed)
    band = _pick(r, A["age_bands"])
    lo, hi = A["age_years"][band]
    cl_kind = A["template_clothing"].get(template or "", "working")
    g = gender or _pick(r, A["gender"])
    return {"gender": g, "culture": culture or table("names_cultures.json")["default_culture"], "age_band": band, "age": lo + int(r.uniform() * (hi - lo + 1)),
            "build": _pick(r, A["build"]), "hair": f"{_pick(r, A['hair']['color'])} hair, {_pick(r, A['hair']['style'])}", "skin": _pick(r, A["skin"]),
            "marks": _pick(r, A["marks"]), "clothing": _pick(r, A["clothing"][cl_kind]), "voice": _pick(r, A["voice"]), "mannerism": _pick(r, A["mannerisms"])}


def ensure(rec, culture=None, campaign_seed=None):
    """Attach appearance once; a record that already has one is returned UNCHANGED (never re-rolled)."""
    if rec.get("appearance"):
        return rec
    rec["appearance"] = generate(rec["id"], rec.get("template"), culture=culture, campaign_seed=campaign_seed)
    return rec


def surface_text(a):
    return f"{a['build']} {a['age_band'].split(' (')[0]} with {a['hair']}, {a['skin']} skin, {a['clothing']}"


def ensure_look(c):
    """FB-22: attach a seeded creature `look` once (silhouette, traits, movement tell, gear). See looks.py."""
    import looks
    return looks.ensure(c)
