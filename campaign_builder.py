#!/usr/bin/env python3.11
"""campaign_builder.py: BUILD mode (`activate --new <name>`): generate the MISSING world/route/tables/cast from templates.

A campaign lives in engine/campaigns/<name>/:  campaign.json (kind, region, party, start date), spine.json (azimuth, strong start, drivers, beats, checkpoints ...),
cast.json (every planned NPC/enemy with tier, mood lean, agenda, triggers).  Existing authored sections are NEVER overwritten; generated ones are flagged
"generated": true so Claude knows which flavour is still to be authored.
"""
import copy, json, os
import common

CAMPAIGNS = os.path.join(common.ENGINE_DIR, "campaigns")
TEMPLATES = os.path.join(common.STATIC_DIR, "campaign_templates")


def campaign_dir(name, root=None):
    return os.path.join(root or CAMPAIGNS, name)


def template(name="mountain_pass"):
    return json.load(open(os.path.join(TEMPLATES, name + ".json"), encoding="utf8"))


def load(name, root=None):
    d = campaign_dir(name, root)
    out = {}
    for f in ("campaign", "spine", "cast"):
        p = os.path.join(d, f + ".json")
        out[f] = json.load(open(p, encoding="utf8")) if os.path.exists(p) else None
    return out


def gaps(name, root=None):
    """List of what is missing, in build order (priority: world, route, tables, cast)."""
    c = load(name, root)
    g = []
    if not c["campaign"]:
        g.append("campaign.json (kind, region, party, start date)")
    if not c["spine"]:
        g.append("spine.json (azimuth, strong start, drivers, beats, checkpoints)")
    else:
        sp = c["spine"]
        for k in ("azimuth", "strong_start", "drivers", "beats", "graph", "pivot_stock", "activity_tags", "drift", "topic_from_tags", "checkpoints"):
            if not sp.get(k):
                g.append(f"spine.{k}")
    if not c["cast"]:
        g.append("cast.json (planned NPCs and enemies)")
    return g


def build(name, tpl="mountain_pass", root=None, fill_only=True):
    """Create/fill campaign files from a template. Returns the list of files written."""
    t = template(tpl)
    d = campaign_dir(name, root)
    os.makedirs(d, exist_ok=True)
    written = []
    have = load(name, root)
    camp = have["campaign"] or {}
    for k, v in {**t["campaign"], "id": name, "title": name.replace("_", " ").title(), "template": tpl, "generated": True}.items():
        camp.setdefault(k, v)
    spine = have["spine"] or {"id": name, "generated": True, "template": tpl}
    for k in ("azimuth", "strong_start", "drivers", "constraints", "graph", "beats", "pivot_stock", "activity_tags", "topic_from_tags", "drift", "pivot_keywords", "checkpoints"):
        if not spine.get(k):
            spine[k] = copy.deepcopy(t[k]); written.append(f"spine.{k}")
    cast = have["cast"] or {"generated": True, "npcs": []}
    ids = {n["id"] for n in cast["npcs"]}
    for n in t["cast"]:
        if n["id"] not in ids:
            cast["npcs"].append(copy.deepcopy(n)); written.append(f"cast.{n['id']}")
    # a generated checkpoint that was deleted/damaged is restored part by part (never overwriting authored parts)
    tcps = {c["id"]: c for c in t["checkpoints"]}
    for cp in spine["checkpoints"]:
        src = tcps.get(cp["id"])
        if src:
            for k, v in src.items():
                if not cp.get(k):
                    cp[k] = copy.deepcopy(v); written.append(f"{cp['id']}.{k}")
    for fname, obj in (("campaign.json", camp), ("spine.json", spine), ("cast.json", cast)):
        common.atomic_write_json(os.path.join(d, fname), obj)
    return written


def create_cast_records(name, store, tier_override=None, root=None, campaign_seed=None):
    """Make sure every planned NPC has a creature record (T0 extras stay T0; T1 are hydrated from their template, stored once)."""
    import npc
    c = load(name, root)
    made = []
    for n in c["cast"]["npcs"]:
        if store.exists(n["id"]):
            continue
        rec = npc.create(store, n["name"], template=n["template"], tier=tier_override or n.get("tier", "T0"), agenda=n.get("agenda"), attitude=n.get("attitude"),
                         triggers=(n.get("triggers") or None), role=n.get("role", "npc"), cid=n["id"], secret=n.get("secret"), price=n.get("price"), campaign_seed=campaign_seed,
                         location=None)
        if n.get("mood_fixed"):
            rec.d["mood"]["fixed"] = n["mood_fixed"]; store.save(rec.d)
        if n.get("role") == "boss":
            d = store.get(n["id"]).d; d["role"] = "boss"; d["mood"]["lean"] = max(6, d["mood"].get("lean", 0)); store.save(d)
        made.append(n["id"])
    return made
