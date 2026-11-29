#!/usr/bin/env python3.11
"""campaign_cmd.py (Phase 3, FB-92): CAMPAIGN COMMANDS AND SAVE SLOTS.  Thin wrappers over scope / activate / deactivate / snapshot.

  cli.py campaign list                         every registered campaign (active games and new shells): status, last played, slots
  cli.py campaign info <id>                    one campaign: registry entry, cfg (DM-only fields hidden), pack validation, slots
  cli.py campaign new <id> [--template T] [--title S] [--ruleset 2014|2024]   scaffold an EMPTY pack + register it (legacy_owner false)
  cli.py campaign validate <id>                pack validator (manifest, required files, id collisions, dangling refs, cfg)
  cli.py campaign open <id>[/<slot>] [--dice ...]   close the active campaign cleanly, then `activate` this one
  cli.py campaign close                        snapshot + deactivate (the scope pointer is KEPT: a cleared pointer would fall to the legacy store)
  cli.py campaign save [--label L]             named save point (event-log snapshot) for the active campaign
  cli.py campaign import <id>                  adopt a registered scope as slot saves/<id>/main (SYMLINK, nothing is moved or copied)
  cli.py campaign import --from PATH --as ID   COPY a scope-shaped folder into a new scope
  cli.py campaign fork <id>[/<slot>] --to <slot>   copy a CLOSED campaign to a new slot-scope with lineage.json
  cli.py campaign archive <id>                 freeze: record the chain tip, refuse `open`; nothing is moved

Save slots live in  <engine>/saves/<campaign>/<slot>  (a symlink to the scope dir) with  saves/index.json.  The sea scope directory is never moved or rewritten.
Empty shells (status "scaffold") are NEVER populated from books here: book intake is a later, reviewed pipeline."""
import argparse, glob, json, os, re, shutil, sys, time

ENGINE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE)
import scope as SC

ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,47}$")
TEMPLATES = ("empty", "oneshot", "dungeon", "intrigue", "horror", "war", "mystery")
SCHEMA_PACK = "dnd-world-pack/1"
H = {}

# file name -> (filename, list-key or None for dict files, is_dir)
WORLD_FILES = {
    "calendar": ("calendar.json", None), "dialects": ("dialects.json", None), "terms": ("terms.json", None),
    "regions": ("regions.json", "regions"), "locations": ("locations.json", "locations"), "factions": ("factions.json", "factions"),
    "cast": ("cast.json", "cast"), "voices": ("voices.json", "voices"), "knowledge": ("knowledge.json", None),
    "bestiary": ("bestiary.json", "creatures"), "clocks": ("clocks.json", "clocks"), "loot": ("loot.json", "tables"), "tone": ("tone.json", None),
    "rules_toggles": ("rules_toggles.json", None), "relationship_profile": ("relationship_profile.json", None),
}
WORLD_DIRS = {"maps": "maps/", "lore": "lore/", "encounter_tables": "encounter_tables/", "rumors_and_events": "rumors_and_events/"}
REQUIRED_TO_OPEN = ["calendar", "regions", "tone", "rules_toggles"]

# per-template placeholders: schema scaffolding only, status "placeholder", never book content
TEMPLATE_DEF = {
    "empty": {"level_band": [1, 20], "oneshot": False, "clocks": [], "horror": "standard", "note": "a blank pack"},
    "oneshot": {"level_band": [1, 5], "oneshot": True, "clocks": [("main_clock", "countdown", 6)], "horror": "standard", "note": "one session; one clock"},
    "dungeon": {"level_band": [1, 20], "oneshot": False, "clocks": [("alarm_clock", "alert", 6)], "horror": "standard", "note": "keyed rooms, alarm clock, encounter tables by level band"},
    "intrigue": {"level_band": [1, 20], "oneshot": False, "clocks": [("faction_clock_a", "faction", 6), ("faction_clock_b", "faction", 6)], "horror": "standard", "note": "factions and secrets"},
    "horror": {"level_band": [1, 20], "oneshot": False, "clocks": [("dread_track", "doom_track", 8), ("attention_clock", "alert", 6)], "horror": "high", "note": "dread track and attention clock"},
    "war": {"level_band": [1, 20], "oneshot": False, "clocks": [("war_front", "front", 10), ("omen_clock", "doom_track", 6)], "horror": "standard", "note": "war fronts and omens"},
    "mystery": {"level_band": [1, 20], "oneshot": False, "clocks": [("clue_clock", "countdown", 8)], "horror": "standard", "note": "clues, suspects, a deadline"},
}


# ------------------------------------------------------------------ paths
def packs_root():
    return os.path.join(SC.ENGINE_DIR, "packs")


def saves_root():
    return os.path.join(SC.ENGINE_DIR, "saves")


def index_path():
    return os.path.join(saves_root(), "index.json")


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def jload(p, default=None):
    try:
        with open(p, encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        return default


def jwrite(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(obj, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def wtext(p, text):
    with open(p, "w", encoding="utf8") as fh:
        fh.write(text)


def res(ok, summary, **kw):
    return dict({"ok": ok, "summary": summary, "facts": []}, **kw)


# ------------------------------------------------------------------ registry / index
def registry_doc():
    return jload(SC.REGISTRY, {"scopes": {}}) or {"scopes": {}}


def write_registry(doc):
    bak = SC.REGISTRY + ".bak-20261104-phase13"
    if os.path.exists(SC.REGISTRY) and not os.path.exists(bak) and os.path.abspath(SC.REGISTRY).startswith(os.path.join(ENGINE, "data")):
        shutil.copy2(SC.REGISTRY, bak)
    jwrite(SC.REGISTRY, doc)


def index():
    return jload(index_path(), {"schema": "dnd-saves-index/1", "campaigns": {}}) or {"schema": "dnd-saves-index/1", "campaigns": {}}


def write_index(doc):
    jwrite(index_path(), doc)


def slot_entry(doc, cid):
    return doc.setdefault("campaigns", {}).setdefault(cid, {"slots": {}})


def parse_target(t):
    """'demo_harbor' / 'demo_harbor/main' -> (campaign, slot or None)"""
    if not t:
        return None, None
    c, _, s = t.partition("/")
    return c, (s or None)


def resolve_sid(cid, slot=None):
    """campaign id (+slot) -> scope id.  slot None/'main' = the campaign's own scope; any other slot = the fork scope recorded in the index."""
    sid = SC.scope_for(cid)
    if slot and slot != "main":
        e = index().get("campaigns", {}).get(sid or cid, {}).get("slots", {}).get(slot) or {}
        return e.get("scope") or SC.scope_for(f"{cid}__{slot}")
    return sid


# ------------------------------------------------------------------ read-only listing
def newest_mtime(paths):
    best = None
    for p in paths:
        try:
            m = os.stat(p).st_mtime
        except OSError:
            continue
        best = m if best is None or m > best else best
    return best


def last_played(sid):
    cands = []
    try:
        d = SC.scope_dir(sid)
    except Exception:
        return None
    cands.append(os.path.join(d, "campaign.json"))
    cands += glob.glob(os.path.join(d, "events", "*.jsonl"))
    import dice as _dice
    base = _dice.engine_home()
    cands.append(os.path.join(base, "logs", sid, "terminal_activity.jsonl"))
    m = newest_mtime(cands)
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(m)) if m else None


def pack_state(sid):
    """-> 'scaffold' (empty world pack) | 'ready' (world pack with content) | 'legacy' (pack.json style) | 'none'"""
    reg = SC.registry().get(sid) or {}
    pack = reg.get("pack") or sid
    pr = os.path.join(packs_root(), pack)
    man = jload(os.path.join(pr, "world", "pack_manifest.json"))
    if man:
        return "scaffold" if man.get("status") == "empty" else "ready"
    if os.path.exists(os.path.join(pr, "pack.json")):
        return "legacy"
    return "none"


def list_campaigns():
    reg = SC.registry()
    act = SC.active()
    idx = index().get("campaigns", {})
    rows = []
    for sid, d in reg.items():
        try:
            sd = SC.scope_dir(sid)
        except Exception:
            sd = None
        has_save = bool(sd and os.path.exists(os.path.join(sd, "campaign.json")))
        ps = pack_state(sid)
        slots = sorted((idx.get(sid, {}).get("slots") or {}).keys()) or (["main (implicit)"] if has_save else [])
        kind = "fork" if d.get("fork_of") else "shell" if (ps == "scaffold" and not has_save) else "game"
        rows.append({"id": sid, "title": d.get("title"), "kind": kind, "pack": ps, "has_save": has_save, "active": sid == act, "legacy_owner": bool(d.get("legacy_owner")),
                     "archived": bool(d.get("archived")), "last_played": last_played(sid) if has_save else None, "slots": slots, "template": d.get("template"),
                     "fork_of": d.get("fork_of")})
    rows.sort(key=lambda r: (r["kind"] != "game", r["id"]))
    return rows


def cmd_list():
    rows = list_campaigns()
    lines = []
    for r in rows:
        tag = ("ACTIVE " if r["active"] else "") + ("ARCHIVED " if r["archived"] else "")
        lines.append(f"{r['id']}: {r['kind']}, pack {r['pack']}, last played {r['last_played'] or 'never'} {('[' + tag.strip() + ']') if tag else ''}".rstrip())
    return res(True, f"{len(rows)} campaigns: " + "; ".join(lines), campaigns=rows)


def cmd_info(cid):
    sid = SC.scope_for(cid)
    if not sid:
        return res(False, f"campaign {cid!r} is not registered (see `campaign list`)")
    cfg = SC.campaign_cfg(sid)
    v = validate(sid)
    row = next((r for r in list_campaigns() if r["id"] == sid), {})
    return res(True, f"{sid}: {row.get('kind')}, pack {row.get('pack')}, validation {v['status']} ({len(v['errors'])} errors, {len(v['warnings'])} warnings)",
               campaign=row, registry=SC.registry().get(sid), cfg_public=cfg.public(), cfg_source=cfg.source, validation=v)


# ------------------------------------------------------------------ scaffold
def empty_file(name, key, ruleset, template):
    base = {"schema": SCHEMA_PACK + "#" + name, "status": "empty"}
    if key:
        base[key] = []
    if name == "calendar":
        base.update({"months": [], "festivals": [], "seasons": [], "epoch_label": "", "day_names": [], "moon_cycle_days": None})
    elif name == "dialects":
        base.update({"dialects": {}, "forbidden_anachronisms": []})
    elif name == "terms":
        base.update({"terms": {}})
    elif name == "knowledge":
        base.update({"buckets": {}, "topics": {}})
    elif name == "tone":
        base.update({"tone": "", "horror_level": TEMPLATE_DEF[template]["horror"], "adults_only": False, "romance": "off", "safety_lines": [], "veils": []})
    elif name == "rules_toggles":
        base.update({"edition": ruleset, "rage_version": ruleset, "house_rules": {}, "optional_systems": {}})
    elif name == "relationship_profile":
        base.update({"profile": None, "axes": [], "note": "no relationship profile yet (profiles are built in a later phase); another campaign's profile is not reused"})
    return base


def scaffold_world(wd, cid, title, template, ruleset):
    os.makedirs(wd, exist_ok=True)
    td = TEMPLATE_DEF[template]
    for name, (fn, key) in WORLD_FILES.items():
        doc = empty_file(name, key, ruleset, template)
        if name == "clocks":
            doc["clocks"] = [{"id": i, "kind": k, "segments": n, "label": "", "status": "placeholder", "provenance": [], "confidence": "draft"} for (i, k, n) in td["clocks"]]
        jwrite(os.path.join(wd, fn), doc)
    for name, rel in WORLD_DIRS.items():
        d = os.path.join(wd, rel)
        os.makedirs(d, exist_ok=True)
        if name == "encounter_tables":
            jwrite(os.path.join(d, "_bands.json"), {"schema": SCHEMA_PACK + "#encounter_tables", "status": "empty", "level_band": td["level_band"], "regions": [], "tables": []})
        elif name == "rumors_and_events":
            jwrite(os.path.join(d, "_rumors.json"), {"schema": SCHEMA_PACK + "#rumors", "status": "empty", "rumors": [], "omens": [], "weather_states": [], "events": []})
        else:
            wtext(os.path.join(d, "README.md"), f"# {name}\n\nEmpty scaffold folder. Nothing here comes from any book.\n")
    open(os.path.join(wd, "provenance.jsonl"), "w", encoding="utf8").close()
    wtext(os.path.join(wd, "narrator_addendum.md"), f"<!-- narrator addendum for {cid}: empty. Setting-specific narrator rules go here; the core contract is contract/core.md -->\n")
    # Baseline architecture for the remaining campaign file types the engine can use. Empty templates +
    # one GENERIC companion example, so a new world is built with the full shape (fill in your own content).
    jwrite(os.path.join(wd, "timeline.json"), {"schema": SCHEMA_PACK + "#timeline", "status": "empty",
        "_comment": "Ordered world events. Each: {id, when, title, summary, tags:[]}.", "events": []})
    jwrite(os.path.join(wd, "world_eras.json"), {"schema": SCHEMA_PACK + "#world_eras", "status": "empty",
        "_comment": "Named ages/eras. Each: {id, name, span, summary}.", "eras": []})
    jwrite(os.path.join(wd, "mood.json"), {"schema": SCHEMA_PACK + "#mood", "status": "empty",
        "_comment": "Ambient mood by region/time; drives narration tone.", "default": "neutral", "regions": {}})
    jwrite(os.path.join(wd, "companions.json"), {"schema": SCHEMA_PACK + "#companions", "status": "empty",
        "_comment": "Recruitable companions. Build each full sheet with companion_build.py from a concept (see companion_template.json). Nothing here comes from any other campaign.",
        "pool": [], "permanent": []})
    jwrite(os.path.join(wd, "companion_template.json"), {"schema": SCHEMA_PACK + "#companion", "status": "example",
        "_comment": "Copy this shape to define a companion CONCEPT; companion_build.py turns it into a full player sheet from the SRD class tables.",
        "concept": {"id": "example_ally", "name": "<your NPC name>", "species": "human", "class": "Fighter",
                    "subclass": "Champion", "alignment": "N", "background": "Soldier", "saves_prof": ["str", "con"],
                    "water_bound": False, "abilities": {"str": 15, "dex": 13, "con": 14, "int": 10, "wis": 12, "cha": 8},
                    "role": "front-line protector", "personality": ["loyal", "blunt"], "bond_start": 2}})
    files = {n: fn for n, (fn, _) in WORLD_FILES.items()}
    files.update(WORLD_DIRS)
    files.update({"narrator_addendum": "narrator_addendum.md", "provenance": "provenance.jsonl",
                  "timeline": "timeline.json", "world_eras": "world_eras.json", "mood": "mood.json",
                  "companions": "companions.json", "companion_template": "companion_template.json"})
    jwrite(os.path.join(wd, "pack_manifest.json"), {
        "schema": SCHEMA_PACK, "id": cid, "title": title, "status": "empty", "template": template,
        "ruleset": {"edition": ruleset, "monster_source": "monsters_2024" if ruleset == "2024" else "monsters_2014 (normalizer not built)", "toggles_file": "rules_toggles.json"},
        "level_band": {"min": td["level_band"][0], "max": td["level_band"][1]}, "files": files, "required_to_open": REQUIRED_TO_OPEN,
        "sources": [], "content_flags": {"adults_only": False, "horror_level": td["horror"], "romance": "off"}, "created": now_iso()})
    todo = ["# TODO: unfilled tables", "", f"Template: {template} ({td['note']}). Status: EMPTY SCAFFOLD, awaiting book intake.", ""]
    todo += [f"- [ ] {n}: {fn}" for n, (fn, _) in WORLD_FILES.items()] + [f"- [ ] {n}: {rel}" for n, rel in WORLD_DIRS.items()]
    todo += ["", "Required before the campaign can open: " + ", ".join(REQUIRED_TO_OPEN) + ".", "No file in this folder was copied from a book or from another campaign."]
    wtext(os.path.join(wd, "TODO.md"), "\n".join(todo) + "\n")


def default_table(perspective="third", ruleset="2024"):
    """The resolved table rules a new campaign starts with: code defaults + the engine's static table_settings.json ONLY (never another campaign's runtime file)."""
    import settings, common
    t = dict(settings.DEFAULTS)
    t.update(settings._read(common.static_path("table_settings.json")))
    t.update({"chronicle_perspective": perspective, "rage_version": ruleset, "house_rules": {}, "dial_romance": "standard", "dial_violence": "standard", "dial_language": "standard"})
    t.update({"ruleset": ruleset, "dice_mode": "ask", "sheet_mode": "ask", "adult_content": False, "bond_strip": "off"})
    return {"_comment": "Per-campaign table rules (Phase 2, FB-92). Beats the global table_settings files for this campaign only. `table-settings set` edits THIS file while this campaign is active.", **t}


def new_cfg(cid, title, template):
    return {"schema": SC.SCHEMA_CFG, "id": cid, "title": title, "status": "scaffold", "template": template,
            "_comment": "Scaffold cfg: NO optional modules (no companions, crew, setting-specific terms or calendars, Drive sync). Enable a module by adding it to modules_enabled.",
            "modules_enabled": [], "pack": cid, "profiles": {"relationship": None, "table": "scope table.json", "narrator": ["core"], "world": cid},
            "perspective": "third", "pov": None, "contract_addenda": [], "owners": {}, "party_roster": [], "strip_names": {}, "pcs_json": {}, "linked_pcs": {}, "link_followers": [],
            "dm_only_fields": ["owners", "party_roster", "pcs_json", "linked_pcs", "link_followers", "profiles"]}


def readme_text(cid, title, template, ruleset):
    return (f"# {title}\n\n**This is an EMPTY SCAFFOLD awaiting book intake.** Nothing in this folder was taken from a book or from any other campaign. "
            f" It exists so the engine has a place to put the setting once the source material is entered through the reviewed intake pipeline.\n\n"
            f"- id: `{cid}`   template: `{template}`   ruleset: {ruleset}\n- world pack (empty tables): `world/` (see `world/TODO.md`)\n- campaign definition: `campaign.json`; engine config: `campaign_cfg.json` (no optional modules enabled)\n"
            f"- save slot: none yet (`campaign open {cid}` is refused until the required tables are filled)\n- check it: `cli.py campaign validate {cid}`\n")


def cmd_new(cid, template="empty", title=None, ruleset="2024", force=False):
    if not ID_RE.match(cid or ""):
        return res(False, f"campaign id {cid!r} must be lowercase letters, digits and underscores (3 to 48 chars, start with a letter)")
    if template not in TEMPLATES:
        return res(False, f"unknown template {template!r}; use one of {', '.join(TEMPLATES)}")
    if ruleset not in ("2014", "2024"):
        return res(False, "ruleset must be 2014 or 2024")
    if SC.scope_for(cid) or cid in SC.registry():
        return res(False, f"campaign {cid!r} is already registered; nothing was changed")
    pd = os.path.join(packs_root(), cid)
    if os.path.exists(pd):
        return res(False, f"packs/{cid} already exists; nothing was changed")
    title = title or cid.replace("_", " ").title() + " (empty shell)"
    os.makedirs(pd)
    scaffold_world(os.path.join(pd, "world"), cid, title, template, ruleset)
    jwrite(os.path.join(pd, "campaign.json"), {"schema": "dnd-campaign-def/1", "id": cid, "title": title, "world": cid, "ruleset": ruleset, "template": template, "status": "empty",
                                                "oneshot": TEMPLATE_DEF[template]["oneshot"], "modules": [], "profiles": {"relationship": None}, "party": [], "start_state": None,
                                                "created": now_iso()})
    jwrite(os.path.join(pd, SC.CFG_NAME), new_cfg(cid, title, template))
    wtext(os.path.join(pd, "README.md"), readme_text(cid, title, template, ruleset))
    sheets = os.path.join(SC.ENGINE_DIR, "pcs", "campaign_sheets", cid)
    os.makedirs(sheets, exist_ok=True)
    wtext(os.path.join(sheets, "README.md"), f"Character sheets for {cid} (empty scaffold). Play updates go to this campaign's copy only.\n")
    sd = SC.scope_dir(cid)
    os.makedirs(sd, exist_ok=True)
    jwrite(os.path.join(sd, "table.json"), default_table("third", ruleset))
    wtext(os.path.join(sd, "README.md"), f"# {title}: save folder\n\nEMPTY SCAFFOLD awaiting book intake. No game has been played here; see packs/{cid}/README.md.\n")
    doc = registry_doc()
    doc.setdefault("scopes", {})[cid] = {"aliases": [cid], "legacy_owner": False, "sheets": f"pcs/campaign_sheets/{cid}", "title": title, "pack": cid, "status": "scaffold",
                                         "template": template, "ruleset": ruleset, "created": now_iso()}
    write_registry(doc)
    ix = index()
    slot_entry(ix, cid)["created"] = now_iso()
    write_index(ix)
    v = validate(cid)
    return res(True, f"campaign {cid} scaffolded (template {template}, ruleset {ruleset}); EMPTY: awaiting book intake. packs/{cid}/ + save folder + registry entry created. Validation: {v['status']}",
               campaign=cid, pack=pd, scope_dir=sd, validation=v)


# ------------------------------------------------------------------ validator
def validate(cid):
    sid = SC.scope_for(cid) or cid
    errors, warnings, checks = [], [], []
    reg = SC.registry().get(sid)
    if not reg:
        return {"id": cid, "status": "invalid", "errors": [f"{cid!r} is not registered"], "warnings": [], "checks": []}
    pack = reg.get("pack") or sid
    pr = os.path.join(packs_root(), pack)
    wd = os.path.join(pr, "world")
    cfg = SC.campaign_cfg(sid)
    if cfg.sid and cfg.source:
        checks.append("cfg present")
        bad = [m for m in cfg.modules_enabled if m not in SC.MODULES]
        if bad:
            errors.append(f"cfg enables unknown modules: {bad}")
        if cfg.get("schema") != SC.SCHEMA_CFG:
            errors.append(f"cfg schema is {cfg.get('schema')!r}, expected {SC.SCHEMA_CFG!r}")
    else:
        warnings.append("no campaign_cfg.json: every optional module is OFF (safe default)")
    status = "legacy"
    man = jload(os.path.join(wd, "pack_manifest.json"))
    if man is None:
        if os.path.exists(os.path.join(pr, "pack.json")):
            if jload(os.path.join(pr, "pack.json")) is None:
                errors.append("pack.json does not parse")
            checks.append("legacy pack.json present")
        else:
            errors.append(f"no world pack: packs/{pack}/world/pack_manifest.json is missing and there is no legacy pack.json")
            status = "invalid"
        return {"id": sid, "status": "invalid" if errors else status, "errors": errors, "warnings": warnings, "checks": checks}
    if man.get("schema") != SCHEMA_PACK:
        errors.append(f"manifest schema {man.get('schema')!r} != {SCHEMA_PACK!r}")
    if (man.get("ruleset") or {}).get("edition") not in ("2014", "2024"):
        errors.append(f"unknown ruleset edition {(man.get('ruleset') or {}).get('edition')!r}")
    files = man.get("files") or {}
    for need in man.get("required_to_open") or []:
        if need not in files:
            errors.append(f"required_to_open names {need!r}, which is not in files")
    ids, records = {}, {}
    for name, rel in files.items():
        p = os.path.join(wd, rel)
        if not os.path.exists(p):
            errors.append(f"missing {rel}")
            continue
        if rel.endswith(".json"):
            doc = jload(p)
            if doc is None:
                errors.append(f"{rel} does not parse")
                continue
            key = (WORLD_FILES.get(name) or (None, None))[1]
            if key:
                recs = doc.get(key) or []
                records[name] = recs
                for r in recs:
                    rid = r.get("id") if isinstance(r, dict) else None
                    if not rid:
                        errors.append(f"{rel}: a record has no id")
                    elif rid in ids:
                        errors.append(f"id {rid!r} appears in both {ids[rid]} and {rel}")
                    else:
                        ids[rid] = rel
    locs = {r.get("id") for r in records.get("locations", []) if isinstance(r, dict)}
    regs = {r.get("id") for r in records.get("regions", []) if isinstance(r, dict)}
    cast = {r.get("id") for r in records.get("cast", []) if isinstance(r, dict)}
    for r in records.get("cast", []):
        if isinstance(r, dict) and r.get("location") and r["location"] not in locs:
            errors.append(f"cast {r.get('id')!r} points at missing location {r['location']!r}")
    for r in records.get("locations", []):
        if isinstance(r, dict) and r.get("region") and r["region"] not in regs:
            errors.append(f"location {r.get('id')!r} points at missing region {r['region']!r}")
    for r in records.get("factions", []):
        if isinstance(r, dict) and r.get("leader") and r["leader"] not in cast:
            errors.append(f"faction {r.get('id')!r} points at missing cast {r['leader']!r}")
    empty_req = [n for n in man.get("required_to_open") or [] if (jload(os.path.join(wd, files.get(n, "")), {}) or {}).get("status") == "empty"]
    if errors:
        status = "invalid"
    elif man.get("status") == "empty" or empty_req:
        status = "empty"
        warnings.append("EMPTY SCAFFOLD: required tables not filled: " + (", ".join(empty_req) or "(manifest status empty)"))
    else:
        status = "ready"
    if "drive_sync" in cfg.modules_enabled and reg.get("status") == "scaffold":
        errors.append("a scaffold must not enable drive_sync (needs the DM's say-so)")
        status = "invalid"
    if reg.get("status") == "scaffold" and not os.path.exists(os.path.join(SC.scope_dir(sid), "table.json")):
        warnings.append("no table.json in the save folder (the global table settings would apply)")
    return {"id": sid, "status": status, "errors": errors, "warnings": warnings, "checks": checks + [f"{len(ids)} record ids", f"{len(files)} files"]}


def cmd_validate(cid):
    v = validate(cid)
    return res(v["status"] in ("empty", "ready", "legacy"), f"{v['id']}: {v['status']}; {len(v['errors'])} errors, {len(v['warnings'])} warnings", validation=v)


# ------------------------------------------------------------------ slots: import / fork / archive / save
def chain_tip(sd):
    """Last event hash found in <scope dir>/events (read-only), or None."""
    files = sorted(glob.glob(os.path.join(sd, "events", "*.jsonl")))
    for f in reversed(files):
        try:
            with open(f, "rb") as fh:
                lines = [l for l in fh.read().splitlines() if l.strip()]
            if lines:
                rec = json.loads(lines[-1])
                return rec.get("hash") or (rec.get("d") or {}).get("hash")
        except Exception:
            continue
    return None


def link_slot(cid, slot, target, **meta):
    root = os.path.join(saves_root(), cid)
    os.makedirs(root, exist_ok=True)
    lp = os.path.join(root, slot)
    if os.path.lexists(lp):
        return lp, False
    os.symlink(os.path.abspath(target), lp)
    ix = index()
    e = slot_entry(ix, cid)
    e.setdefault("slots", {})[slot] = dict({"path": lp, "scope_dir": os.path.abspath(target), "created": now_iso()}, **meta)
    write_index(ix)
    return lp, True


def cmd_import(cid=None, src=None, as_id=None):
    if src:
        if not as_id or not ID_RE.match(as_id):
            return res(False, "import --from PATH needs --as <new id>")
        if SC.scope_for(as_id) or as_id in SC.registry():
            return res(False, f"{as_id!r} is already registered")
        if not os.path.isdir(src) or not os.path.exists(os.path.join(src, "campaign.json")):
            return res(False, f"{src!r} is not a scope-shaped folder (no campaign.json)")
        tgt = SC.scope_dir(as_id)
        shutil.copytree(src, tgt, ignore=shutil.ignore_patterns("drivesync*", "_scope_backups"))
        doc = registry_doc()
        doc.setdefault("scopes", {})[as_id] = {"aliases": [as_id], "legacy_owner": False, "sheets": None, "title": f"{as_id} (imported)", "pack": as_id, "status": "imported", "imported_from": os.path.abspath(src), "created": now_iso()}
        write_registry(doc)
        lp, _ = link_slot(as_id, "main", tgt)
        return res(True, f"copied {src} into scope {as_id} (source untouched); slot {lp}", scope=as_id, slot=lp)
    sid = SC.scope_for(cid)
    if not sid:
        return res(False, f"campaign {cid!r} is not registered")
    sd = SC.scope_dir(sid)
    if not os.path.isdir(sd):
        return res(False, f"{sid} has no save folder yet; nothing to adopt")
    lp, made = link_slot(sid, "main", sd, imported=True)
    return res(True, f"slot saves/{sid}/main -> {sd} ({'created' if made else 'already existed'}); nothing was moved or copied", scope=sid, slot=lp)


FORK_IGNORE = shutil.ignore_patterns("drivesync*", "backups", "_scope_backups", "*.tmp")


def cmd_fork(target, to_slot):
    cid, slot = parse_target(target)
    if not to_slot or not re.match(r"^[a-z0-9][a-z0-9_-]{0,30}$", to_slot):
        return res(False, "fork needs --to <slot name> (lowercase letters, digits, - or _)")
    src_sid = resolve_sid(cid, slot)
    if not src_sid or src_sid not in SC.registry():
        return res(False, f"campaign {target!r} is not registered")
    base = SC.registry()[src_sid].get("fork_root") or src_sid
    new_sid = f"{base}__{to_slot}"
    if new_sid in SC.registry():
        return res(False, f"slot {new_sid} already exists")
    if SC.active() == src_sid and not os.environ.get("DND_FORK_ACTIVE"):
        return res(False, f"{src_sid} is the ACTIVE campaign: close it first (`campaign close`), then fork, so the copy is a clean save point")
    sd = SC.scope_dir(src_sid)
    if not os.path.exists(os.path.join(sd, "campaign.json")):
        return res(False, f"{src_sid} has no saved game to fork (it is an empty shell?)")
    nd = SC.scope_dir(new_sid)
    shutil.copytree(sd, nd, ignore=FORK_IGNORE)
    src_cfg = SC.campaign_cfg(src_sid)
    cdata = json.loads(json.dumps(src_cfg.data)) if src_cfg.data else new_cfg(new_sid, f"{new_sid}", "empty")
    cdata["id"] = new_sid
    cdata["modules_enabled"] = [m for m in cdata.get("modules_enabled", []) if m != "drive_sync"]      # a fork never inherits Drive sync
    cdata["fork_of"] = src_sid
    jwrite(os.path.join(nd, SC.CFG_NAME), cdata)
    tip = chain_tip(sd)
    jwrite(os.path.join(nd, "lineage.json"), {"schema": "dnd-lineage/1", "forked_from": src_sid, "source_slot": slot or "main", "fork_point": "latest", "source_chain_tip": tip,
                                                "forked_at": now_iso(), "copied_excluding": ["drivesync*", "backups", "_scope_backups"], "character_map": {}})
    sheets_src = SC.registry()[src_sid].get("sheets")
    sheets_new = None
    if sheets_src and os.path.isdir(os.path.join(SC.ENGINE_DIR, sheets_src)):
        sheets_new = f"pcs/campaign_sheets/{new_sid}"
        shutil.copytree(os.path.join(SC.ENGINE_DIR, sheets_src), os.path.join(SC.ENGINE_DIR, sheets_new))
    doc = registry_doc()
    ent = dict(SC.registry()[src_sid])
    ent.update({"aliases": [new_sid], "legacy_owner": False, "sheets": sheets_new, "title": f"{ent.get('title')} [fork {to_slot}]", "fork_of": src_sid, "fork_root": base, "created": now_iso()})
    ent.pop("archived", None); ent.pop("archived_at", None)
    doc["scopes"][new_sid] = ent
    write_registry(doc)
    lp, _ = link_slot(base, to_slot, nd, scope=new_sid, forked_from=src_sid, chain_tip=tip)
    return res(True, f"forked {src_sid} -> {new_sid} (slot saves/{base}/{to_slot}); source untouched; lineage.json written; dice are not shared. Drive sync is OFF in the fork.",
               scope=new_sid, slot=lp, source_chain_tip=tip)


def cmd_archive(cid, force=False):
    sid = SC.scope_for(cid)
    if not sid:
        return res(False, f"campaign {cid!r} is not registered")
    if SC.active() == sid and not force:
        return res(False, f"{sid} is the ACTIVE campaign: close it first (or pass --force)")
    tip = chain_tip(SC.scope_dir(sid))
    doc = registry_doc()
    doc["scopes"][sid]["archived"] = True
    doc["scopes"][sid]["archived_at"] = now_iso()
    doc["scopes"][sid]["archive_chain_tip"] = tip
    write_registry(doc)
    return res(True, f"{sid} archived (frozen: `campaign open` refuses it); chain tip {tip}; nothing was moved", scope=sid, chain_tip=tip)


# ------------------------------------------------------------------ live commands (need a session)
def cmd_save(sess, label=None):
    sid = SC.active()
    if not sid:
        return res(False, "no active campaign: `campaign open <id>` first")
    st = sess.store.load()
    b = sess.events.snapshot(json.loads(json.dumps(st)), label=f"campaign save: {label or 'manual'}")
    ix = index()
    e = slot_entry(ix, sid)
    e.setdefault("saves", []).append({"at": now_iso(), "label": label or "manual", "snapshot": b["d"]["file"]})
    write_index(ix)
    return res(True, f"save point '{label or 'manual'}' written for {sid}: {b['d']['file']}", scope=sid, snapshot=b["d"]["file"])


def cmd_close(sess):
    sid = SC.active()
    if not sid:
        return res(False, "no active campaign")
    r = sess.deactivate()
    ix = index()
    slot_entry(ix, sid)["last_closed"] = now_iso()
    write_index(ix)
    r = dict(r)
    r["summary"] = f"{sid}: " + str(r.get("summary", "")) + " (the scope pointer is kept; use `campaign open <other>` to switch)"
    return r


def open_checks(target):
    """-> (ok, sid or message).  Pure; no state is changed."""
    cid, slot = parse_target(target)
    sid = resolve_sid(cid, slot) if cid else None
    if not sid:
        return False, f"campaign {target!r} is not registered (see `campaign list`)"
    d = SC.registry().get(sid) or {}
    if d.get("archived"):
        return False, f"{sid} is ARCHIVED (frozen); fork it to play on"
    v = validate(sid)
    if v["status"] == "invalid":
        return False, f"{sid}: pack validation failed: " + "; ".join(v["errors"][:3])
    if v["status"] == "empty":
        return False, f"{sid} is an EMPTY SCAFFOLD awaiting book intake (required tables not filled); it cannot be opened yet. `campaign validate {sid}` lists what is missing"
    return True, sid


# ------------------------------------------------------------------ CLI glue
def run(ctx, a):
    import cli_v2
    out = cli_v2.out
    act = a.action
    tgt = getattr(a, "campaign", None)
    if act == "list":
        return out(ctx, "campaign", cmd_list())
    if act == "info":
        return out(ctx, "campaign", cmd_info(parse_target(tgt)[0]) if tgt else res(False, "campaign info <id>"))
    if act == "validate":
        return out(ctx, "campaign", cmd_validate(parse_target(tgt)[0]) if tgt else res(False, "campaign validate <id>"))
    if act == "new":
        return out(ctx, "campaign", cmd_new(tgt, a.template, a.title, a.ruleset) if tgt else res(False, "campaign new <id> [--template T]"))
    if act == "import":
        return out(ctx, "campaign", cmd_import(tgt, a.src, a.as_id))
    if act == "fork":
        return out(ctx, "campaign", cmd_fork(tgt, a.to) if tgt else res(False, "campaign fork <id>[/<slot>] --to <slot>"))
    if act == "archive":
        return out(ctx, "campaign", cmd_archive(parse_target(tgt)[0], a.force) if tgt else res(False, "campaign archive <id>"))
    if act == "save":
        return out(ctx, "campaign", cmd_save(cli_v2.sess_of(ctx), a.label))
    if act == "close":
        return out(ctx, "campaign", cmd_close(cli_v2.sess_of(ctx)))
    if act == "open":
        if not tgt:
            return out(ctx, "campaign", res(False, "campaign open <id>[/<slot>]"))
        ok, sid = open_checks(tgt)
        if not ok:
            return out(ctx, "campaign", res(False, sid))
        cur = SC.active()
        if cur and cur != sid and not a.no_close:
            r = cli_v2.sess_of(ctx).deactivate()                       # clean close of the one being left (snapshot, recap, chronicle); a no-op if nothing was live
            ix = index(); slot_entry(ix, cur)["last_closed"] = now_iso(); write_index(ix)
        ix = index(); slot_entry(ix, sid)["last_opened"] = now_iso(); write_index(ix)
        ns = argparse.Namespace(campaign=((SC.registry().get(sid) or {}).get("pack") or sid), new=None, party=a.party, template="mountain_pass", pressure=None, no_open=True, no_pdf=a.no_pdf, dice=a.dice, dice_mode=a.dice_mode)
        return cli_v2.cmd_activate(ctx, ns)
    return out(ctx, "campaign", res(False, f"unknown campaign action {act!r}"))


def register(sp, add, helpers):
    H.update(helpers)
    s = add("campaign", run, help="Phase 3: campaign list|info|new|validate|open|close|save|import|fork|archive (save slots; see campaign_cmd.py)")
    s.add_argument("action", choices=["list", "info", "new", "validate", "open", "close", "save", "import", "fork", "archive"])
    s.add_argument("campaign", nargs="?", help="campaign id (open/fork: id[/slot])")
    s.add_argument("--template", default="empty", choices=list(TEMPLATES)); s.add_argument("--title"); s.add_argument("--ruleset", default="2024", choices=["2014", "2024"])
    s.add_argument("--label"); s.add_argument("--to"); s.add_argument("--from", dest="src"); s.add_argument("--as", dest="as_id"); s.add_argument("--force", action="store_true")
    s.add_argument("--no-close", action="store_true"); s.add_argument("--no-pdf", action="store_true"); s.add_argument("--party")
    s.add_argument("--dice", choices=["player", "engine"]); s.add_argument("--dice-mode", dest="dice_mode")
