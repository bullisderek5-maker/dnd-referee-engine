#!/usr/bin/env python3.11
"""voice.py (FB-88): LOCKED CHARACTER VOICES.  Every speaking character (PC, companion, crew, NPC, enemy, future companion) gets ONE voice profile that never
drifts: lexicon packs it draws from, favored words and idioms, oaths, forms of address, syntax, a LIGHT accent note (word choice and cadence, never phonetic caricature),
taboo words, emotional range by mood, religion/oath/college flavour and 3-5 example lines.  Profiles are `locked: true`; a change needs `--by owner --reason`.

Shared data : data/tables/voice_lexicon_packs.json   (versioned packs: the port_fleet_us_navy, sea_elf, fae_court_flamboyant, admiralty_court_law, ...)
Seed profiles: optional data/tables/voice_seed_profiles.json (not bundled; author your own per-NPC voice profiles). Region packs (Layer 2) and generation/era packs (Layer 3) are likewise optional per-campaign files.
Per-scope   : <scope dir>/voice_profiles.json        (visible roster)   and   <scope dir>/_dm_only/voice_profiles_dormant.json   (hidden companion roster, DM-ONLY)
Generator   : `voice ensure <id>` builds a deterministic, seeded, locked profile from species + role + origin + personality the first time anyone speaks; idempotent.
Companions can share voice packs and differ only by personality overlay.  The hidden roster is never named player-side.

CLI (cli_voice.py): voice show|ensure|list|lock|unlock|set|confirm|lint|seed|packs     Pure bookkeeping: no dice, no clock, no campaign.json.
"""
import os, re, sys, json, time, hashlib, random

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
PACKS_PATH = os.path.join(ENGINE_DIR, "data", "tables", "voice_lexicon_packs.json")
REGION_PACKS_PATH = os.path.join(ENGINE_DIR, "data", "tables", "voice_region_packs.json")        # FB-onion Layer 2 (region atlas)
GEN_PACKS_PATH = os.path.join(ENGINE_DIR, "data", "tables", "voice_generation_packs.json")        # FB-onion Layer 3 (per-era packs)
TAGS_PATH = os.path.join(ENGINE_DIR, "data", "tables", "language_tags.json")                      # R3 Language Tag Repository (dims A-N + animal/dead)
SEED_PATH = os.path.join(ENGINE_DIR, "data", "tables", "voice_seed_profiles.json")
FILE = "voice_profiles.json"
DORMANT_FILE = os.path.join("_dm_only", "voice_profiles_dormant.json")
VISIBLE_ROSTER = ("pc",)       # roster ids that are NOT hidden (configure per campaign)
UNKNOWN = "no voice profile for that id (and none can be created from here)"


class VoiceError(Exception):
    pass


# ---------------------------------------------------------------- files
def base_dir():
    import scope, dice
    sid = scope.active()
    return scope.scope_dir(sid) if sid else dice.data_dir()


def _read(path, default):
    try:
        with open(path, encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def packs_doc():
    return _read(PACKS_PATH, {"packs": {}, "modern_slang_global": []})


def pack_table():
    """The merged lexicon: the core lexicon packs plus the FB-onion region (Layer 2) and generation (Layer 3) packs, so
    `resolve()` can pull a region/era pack by key exactly like any other.  Additive: the core lexicon wins on any key
    collision, and a profile that lists none of the new packs resolves exactly as before (the extra entries are inert)."""
    tab = dict(packs_doc().get("packs", {}))
    for path in (REGION_PACKS_PATH, GEN_PACKS_PATH):
        for k, v in (_read(path, {}).get("packs", {}) or {}).items():
            tab.setdefault(k, v)
    return tab


# ---------------------------------------------------------------- R3: Language Tag Repository (data/tables/language_tags.json)
def tag_table():
    """The tag DB keyed by tag id (dimensions A-N + animal:/dead:).  {} if the file is absent -- so a profile with no tags
    (every profile today) is wholly unaffected.  Each tag is a rendering bucket (signature_words/phrases/idioms/cadence_rules/
    grammar_quirks/render_notes/example_conversions/peel_priority/inherits...)."""
    return _read(TAGS_PATH, {}).get("tags", {}) or {}


def _expand_tags(tag_ids, tab=None):
    """Expand a profile's tag-id list to include inherited ROOTS (Romance-model: a daughter tongue pulls in its family root
    first, so the daughter's distinct vocab layers OVER the shared root).  Root-first, deduped, unknown ids dropped silently."""
    tab = tab if tab is not None else tag_table()
    out, seen = [], set()
    def add(tid):
        if tid in seen or tid not in tab:
            return
        inh = tab[tid].get("inherits")
        if inh and inh in tab:
            add(inh)                       # root first, so the daughter overrides it on merge
        if tid not in seen:
            seen.add(tid); out.append(tid)
    for tid in tag_ids or []:
        add(tid)
    return out


# the onion-layer each tag dimension maps to (for the peel view); mood/audience are triggers (0), not layers.
_TAG_DIM_LAYER = {"A": 1, "B": 1, "C": 2, "D": 2, "E": 3, "F": 4, "G": 4, "H": 2, "I": 2, "J": 0, "K": 2, "L": 2, "M": 1, "N": 0,
                  "ANIMAL": 1, "DEAD": 1}


def _tags_view(p):
    """A resolved, DM-facing view of a profile's language tags: the referenced buckets (with inherited roots) merged into one
    rendering kit.  Returns None when the profile carries no `tags` (keeps non-tagged output byte-identical).  Never raises."""
    tags = p.get("tags")
    if not tags:
        return None
    tab = tag_table()
    order = _expand_tags(tags, tab)
    buckets = [tab[t] for t in order if t in tab]
    if not buckets:
        return None                                  # no resolvable tag buckets (DB absent, or only-unknown ids) -> inert, like a no-tags profile
    def mu(field):
        return _merge_unique(*[b.get(field) for b in buckets])
    by_dim = {}
    for t in order:
        d = tab[t].get("dimension", "?")
        by_dim.setdefault(d, []).append(t)
    convs = []
    for b in buckets:
        for c in (b.get("example_conversions") or []):
            convs.append({"tag": b.get("id"), "intent": c.get("intent"), "rendered": c.get("rendered")})
    return {
        "tags": list(tags),                          # as written on the profile
        "resolved_order": order,                     # with inherited roots pulled in, root-first
        "by_dimension": by_dim,
        "signature_words": mu("signature_words"),
        "phrases": mu("phrases"),
        "idioms": mu("idioms"),
        "cadence_rules": mu("cadence_rules"),
        "grammar_quirks": mu("grammar_quirks"),
        "render_notes": [b.get("render_notes") for b in buckets if b.get("render_notes")],
        "example_conversions": convs,
        "peel_trigger": {b["id"]: b["peel_trigger"] for b in buckets if b.get("peel_trigger")},
        "filter": {b["id"]: b["filter"] for b in buckets if b.get("filter")},
        "peel_note": ("tags stack and compound; under stress the layers peel by peel_priority (4 jargon -> 3 era -> 2 region/race "
                      "-> 1 core/quirk), and the MOOD tag (dim J) decides which peel and which core leaks surface."),
    }


def store_path(dormant=False):
    return os.path.join(base_dir(), DORMANT_FILE if dormant else FILE)


def load(dormant=False):
    d = _read(store_path(dormant), None)
    if not isinstance(d, dict):
        d = {}
    d.setdefault("schema", 1)
    d.setdefault("profiles", {})
    d.setdefault("log", [])
    if dormant:
        d["dm_only"] = True
    return d


def save(d, dormant=False):
    _write(store_path(dormant), d)


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def norm_id(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s or "").lower()).strip("_")


# ---------------------------------------------------------------- hidden roster
def hidden_ids():
    """Ids of the hidden companion roster (DM-ONLY): the pool/v2 arrivals that are not part of the visible cast.  Read-only, never raises."""
    out = set()
    try:
        import resonance as RZ
        afst = None
        try:
            import affinity as AF
            afst = AF.load(create=False)
        except Exception:
            afst = None
        out |= set(RZ.roster_map(afst))
    except Exception:
        pass
    try:
        import companion as CP
        cs = CP.load(create=False) or {}
        out |= set((cs.get("pool") or {}))
    except Exception:
        pass
    out -= set(VISIBLE_ROSTER)
    return out


def is_dormant(cid):
    cid = norm_id(cid)
    if cid in VISIBLE_ROSTER:
        return False
    return cid in load(dormant=True)["profiles"] or cid in hidden_ids()


# ---------------------------------------------------------------- lookups
def get(cid, dm=False):
    """-> profile dict or None.  Dormant (hidden roster) profiles are returned ONLY when dm is True."""
    cid = norm_id(cid)
    p = load()["profiles"].get(cid)
    if p:
        return p
    if dm:
        return load(dormant=True)["profiles"].get(cid)
    return None


# ---------------------------------------------------------------- resolve (profile + packs)
def _merge_unique(*lists):
    seen, out = set(), []
    for lst in lists:
        for x in lst or []:
            k = str(x).lower()
            if k not in seen:
                seen.add(k); out.append(x)
    return out


# ---------------------------------------------------------------- FB-onion: the 4-layer "onion" (LANGUAGE_ONION_STANDARD.md)
# Layer 2 origin->region map (mirrors ORIGIN_PACK; picks a region pack from an NPC's stated origin at build time).
REGION_PACK = {"the port": "region_the port_reach", "reach": "region_the port_reach", "fleet": "region_the port_reach",
               "haven": "region_the_harbor_quay", "quay": "region_the_harbor_quay", "dock": "region_the_harbor_quay",
               "the free city": "region_the free city_free_city", "charter": "region_the free city_free_city",
               "teeth": "region_the_teeth_deepwater", "deepwater": "region_the_teeth_deepwater", "deep water": "region_the_teeth_deepwater",
               "highland": "region_highland_hold", "hold": "region_highland_hold", "mountain": "region_highland_hold"}


def _scope_eras_path():
    """The active scope's own world_eras.json (packs/<pack>/world_eras.json) if present, else None (-> generation's default)."""
    try:
        import scope
        sid = scope.active()
        if not sid:
            return None
        pack = (scope.registry().get(sid) or {}).get("pack") or sid
        p = os.path.join(ENGINE_DIR, "packs", pack, "world_eras.json")
        return p if os.path.exists(p) else None
    except Exception:
        return None


def _load_eras():
    """-> the world-era timeline doc for the active scope (scope file if present, else generation's default).  Never raises."""
    try:
        import generation
        return generation.load_eras(_scope_eras_path())
    except Exception:
        return {}


def current_world_year(eras=None):
    """The world year the generational lens reads 'now' as.  Additive hook: campaign cfg key `current_world_year`;
    ABSENT -> the timeline's anchor year (today's behavior, unchanged).  Never raises."""
    try:
        import scope
        cfg = scope.campaign_cfg()
        v = cfg.get("current_world_year", None) if cfg else None
        if v is not None:
            return float(v)
    except Exception:
        pass
    try:
        import generation
        return generation.anchor_year(eras if eras is not None else _load_eras(), default=1)
    except Exception:
        return 1.0


def _onion_pack_keys(onion):
    """The extra pack keys an onion contributes (region + frozen generation cohort + jargon[]), in onion peel order."""
    if not isinstance(onion, dict):
        return []
    keys = []
    reg = (onion.get("region") or {}).get("pack")
    if reg:
        keys.append(reg)
    gen = (onion.get("generation") or {}).get("cohort_pack")
    if gen:
        keys.append(gen)
    for j in onion.get("jargon") or []:
        if j:
            keys.append(j)
    return _merge_unique(keys)


def _onion_view(p):
    """A resolved, DM-facing view of the four onion layers for `voice show` / `voice onion`.  The frozen `formative_era`
    is read straight off the profile; only the live BAND label / years-ago is recomputed off the current world year."""
    onion = p.get("onion")
    if not isinstance(onion, dict):
        return None
    tab = pack_table()
    def lab(pk):
        return (tab.get(pk) or {}).get("label") if pk else None
    core = dict(onion.get("core") or {})
    core_pk = core.get("pack")
    region = dict(onion.get("region") or {})
    gen = dict(onion.get("generation") or {})
    jargon = [{"pack": j, "label": lab(j)} for j in (onion.get("jargon") or [])]
    # live recompute of the generation band (never the frozen era), best-effort
    live = {}
    try:
        import generation
        eras = _load_eras()
        now = current_world_year(eras)
        race = gen.get("race") or p.get("species")
        age = gen.get("age")
        if race is not None and age is not None:
            c = generation.cohort(race, age, now, eras)
            if "error" not in c:
                live = {"current_world_year": now, "years_ago": c.get("years_ago"), "band_label": c.get("band_label"),
                        "worldly_he": c.get("worldly_he"), "cohort_kit": c.get("cohort_kit")}
    except Exception:
        live = {}
    return {
        "core": {"native": core.get("native"), "common_fluency": core.get("common_fluency"),
                 "l2_leak": core.get("l2_leak"), "render_style": core.get("render_style"),
                 "pack": core_pk, "pack_label": lab(core_pk)},
        "region": {"id": region.get("id"), "pack": region.get("pack"), "pack_label": lab(region.get("pack")),
                   "shibboleths": (tab.get(region.get("pack")) or {}).get("shibboleths"),
                   "status_tell": (tab.get(region.get("pack")) or {}).get("status_tell")},
        "generation": {"mode": gen.get("mode"), "race": gen.get("race"), "age": gen.get("age"),
                       "formative_era": gen.get("formative_era"), "era_label": (tab.get(gen.get("cohort_pack")) or {}).get("label"),
                       "cohort_pack": gen.get("cohort_pack"), **live},
        "blend": onion.get("blend"),
        "jargon": jargon,
        "peel_order": "under stress the layers peel 4 (jargon) -> 3 (generation) -> 2 (region); Layer 1 (core) shows through last.",
    }


def resolve(p, use_tags=True, use_onion=True):
    """The effective voice: pack content (in profile order) merged under the profile's own fields.  Returns a plain dict for the narrator.

    FB-onion: when the profile carries an `onion` block, the region (Layer 2), frozen generation cohort (Layer 3) and jargon
    (Layer 4) packs are appended to the pack merge (deduped) and a resolved `onion` view is attached.  A profile with NO onion
    block resolves byte-for-byte as before (the extra keys are only added when an onion is present).

    R3 (Language Tag Repository): when the profile carries a `tags` list, a merged `tags` rendering view is attached and the
    tag buckets' signature words/phrases/idioms fold additively into the narrator word pools.  Only touched when tags exist.

    A/B TOGGLE (for QA): `resolve(p, use_tags=False, use_onion=False)` reproduces the OLD/BASELINE voice (no onion, no tags) --
    byte-for-byte identical to pre-onion resolve, for ANY profile, even one that now carries an onion/tags.  `resolve(p)` is the
    NEW voice (onion + tags).  This lets an independent old-vs-new render comparison run on the same beat.  See LANGUAGE_TAGS_STANDARD.md."""
    tab = pack_table()
    onion_keys = _onion_pack_keys(p.get("onion")) if use_onion else []
    pack_keys = _merge_unique(list(p.get("packs", [])), onion_keys)
    pk = [tab[k] for k in pack_keys if k in tab]
    syntax = {}
    for x in pk:
        syntax.update({k: v for k, v in (x.get("syntax") or {}).items() if v})
    syntax.update(p.get("syntax") or {})
    out = {
        "id": p["id"], "name": p.get("name"), "species": p.get("species"), "role": p.get("role"), "origin": p.get("origin"), "locked": p.get("locked", True),
        "packs": list(p.get("packs", [])), "personality": p.get("personality", {}),
        "favored_words": _merge_unique(p.get("favored_words")),
        "idioms": _merge_unique(p.get("idioms")), "oaths": _merge_unique(p.get("oaths")),
        "pack_words": _merge_unique(*[x.get("words") for x in pk]), "pack_idioms": _merge_unique(*[x.get("idioms") for x in pk]),
        "address": p.get("address", {}), "syntax": syntax, "accent": p.get("accent", {}),
        "taboo": _merge_unique(p.get("taboo"), *[x.get("taboo") for x in pk]),
        "allow_modern": _merge_unique(p.get("allow_modern"), *[x.get("allow_modern") for x in pk]),
        "emotional_range": p.get("emotional_range", {}), "flavor": p.get("flavor", {}), "examples": p.get("examples", []),
        "exclusive_markers": p.get("exclusive_markers", []), "address_avoid": p.get("address_avoid", []), "notes": p.get("notes", ""),
        "provisional": p.get("provisional", []), "pack_versions": p.get("pack_versions", {}),
        "voice_kit": p.get("voice_kit", {}), "voice_kit_status": p.get("voice_kit_status"),
    }
    # FB-onion: attach the resolved 4-layer view ONLY when the profile carries an onion block (keeps non-onion output byte-identical).
    if use_onion:
        ov = _onion_view(p)
        if ov is not None:
            out["onion"] = ov
    # R3: attach the merged language-tag kit ONLY when the profile carries tags, and fold its words additively into the narrator
    # pools (so `voice show` and the narrator see them).  A profile with no tags is wholly unaffected; use_tags=False skips it.
    if use_tags:
        tv = _tags_view(p)
        if tv is not None:
            out["tags"] = tv
            out["pack_words"] = _merge_unique(out["pack_words"], tv["signature_words"])
            out["pack_idioms"] = _merge_unique(out["pack_idioms"], tv["phrases"], tv["idioms"])
    return out


def card(p, use_tags=True, use_onion=True):
    """A short narrator card (text) for `voice show`.  A/B toggle: card(p, use_tags=False, use_onion=False) renders the
    OLD/BASELINE card (no onion header, no tag block) -- byte-identical to the pre-onion card for any profile."""
    r = resolve(p, use_tags=use_tags, use_onion=use_onion)
    syn, a = r["syntax"], r["address"]
    lines = [f"VOICE {r['name']} ({r['id']}){' [LOCKED]' if r['locked'] else ' [unlocked]'}  packs: {', '.join(r['packs'])}",
             f"personality: {(r['personality'] or {}).get('label', '')}",
             f"accent: {(r['accent'] or {}).get('notes', '')}" + (" (PROVISIONAL, the DM to confirm)" if "accent" in (r["provisional"] or []) else ""),
             "syntax: " + "; ".join(x for x in (syn.get("sentence_length"), ("contractions " + str(syn["contractions"])) if syn.get("contractions") else "", syn.get("formality"), syn.get("rhythm")) if x),
             f"favored: {', '.join(r['favored_words'][:12])}", f"idioms: {' | '.join(r['idioms'][:6])}", f"oaths: {' | '.join(r['oaths'][:4])}",
             f"address: the hero={a.get('pc', '-')}; strangers={a.get('strangers', '-')}; superior={a.get('superior', '-')}",
             f"avoid: {', '.join((r['taboo'] or [])[:14])} (+ global modern slang unless allowed)"]
    kit = r.get("voice_kit") or {}
    if kit:
        # FB-178: the voice kit is AUTHORITATIVE; word lists above are seasoning, rationed to once per scene.
        lines.insert(1, "VOICE KIT (FB-178, authoritative; favored/idioms below are seasoning, max once per scene each):")
        at = 2
        for k, v in kit.items():
            if isinstance(v, dict):
                v = "; ".join(f"{a}: {b}" for a, b in v.items())
            elif isinstance(v, list):
                v = " | ".join(str(x) for x in v)
            lines.insert(at, f"  {k}: {v}")
            at += 1
        lines.insert(at, "  CLARITY: plain words; jargon self-translates; no modern slang unless allowed; no phonetic accent; never label the language; one emphasis per line.")
    ov = r.get("onion")
    if ov:
        # FB-onion: a 4-layer header block, above the voice-kit card (peel 4->1 under stress).
        core, reg, gen = ov.get("core") or {}, ov.get("region") or {}, ov.get("generation") or {}
        band, ago = gen.get("band_label"), gen.get("years_ago")
        olines = ["ONION (FB-onion, 4 concentric layers; under stress they peel 4->1 and the core shows through):",
                  "  L1 core : " + (core.get("native") or "-") + " | Common: " + (core.get("common_fluency") or "-") + (f" | pack {core.get('pack')}" if core.get("pack") else ""),
                  "  L2 region: " + (reg.get("id") or "-") + (f" ({reg.get('pack_label')})" if reg.get("pack_label") else ""),
                  "  L3 generation: era " + (gen.get("formative_era") or "-") + (f" ({gen.get('era_label')})" if gen.get("era_label") else "") + (f" | {band}, ~{ago} yrs ago" if band else ""),
                  "  L4 jargon: " + (", ".join(j.get("pack") for j in (ov.get("jargon") or []) if j.get("pack")) or "-")]
        if ov.get("blend"):
            olines.append(f"  blend : {ov['blend']}")
        for i, l in enumerate(olines):
            lines.insert(1 + i, l)
    tv = r.get("tags")
    if tv:
        # R3: a compact LANGUAGE-TAG block (additive flavour; the narrator reads the buckets to convert plain intent -> voice).
        bydim = tv.get("by_dimension") or {}
        lines.append("LANGUAGE TAGS (R3, additive; narrator merges the tag buckets to render plain intent -> this voice):")
        lines.append("  tags: " + ", ".join(tv.get("tags") or []))
        if tv.get("signature_words"):
            lines.append("  tag words: " + ", ".join(tv["signature_words"][:14]))
        if tv.get("phrases"):
            lines.append("  tag phrases: " + " | ".join(tv["phrases"][:6]))
        if tv.get("peel_trigger"):
            lines.append("  mood peel: " + "; ".join(f"{k.split(':',1)[-1]} -> {v}" for k, v in list(tv["peel_trigger"].items())[:4]))
        if tv.get("filter"):
            lines.append("  MAGICAL FILTER: " + ", ".join(tv["filter"].keys()) + " (render the MIND through the spell's lens, not fluent speech)")
        for c in (tv.get("example_conversions") or [])[:3]:
            lines.append(f'  convert: "{c.get("intent")}" -> "{c.get("rendered")}"')
    if r["flavor"]:
        lines.append(f"flavor ({r['flavor'].get('kind', '')}): {r['flavor'].get('text', '')}")
    for ex in r["examples"][:5]:
        lines.append(f'  e.g. "{ex}"')
    return "\n".join(lines)


# ---------------------------------------------------------------- FB-onion: the `voice onion` / `voice gen` read-outs
def onion_of(cid, dm=False):
    """-> the resolved 4-layer onion view for `cid`, or None when the profile carries no onion block.  Raises on unknown id."""
    p = get(cid, dm=dm)
    if not p:
        raise VoiceError(UNKNOWN)
    return _onion_view(p)


def tags_of(cid, dm=False):
    """R3: -> the resolved merged language-tag kit for `cid`, or None when the profile carries no `tags`.  Raises on unknown id."""
    p = get(cid, dm=dm)
    if not p:
        raise VoiceError(UNKNOWN)
    return _tags_view(p)


def gen_of(cid, dm=False):
    """-> the generational cohort read-out for `cid` (generation.cohort at the live world year), with the frozen era attached."""
    p = get(cid, dm=dm)
    if not p:
        raise VoiceError(UNKNOWN)
    gen = (p.get("onion") or {}).get("generation") or {}
    race = gen.get("race") or p.get("species")
    age = gen.get("age")
    eras = _load_eras()
    now = current_world_year(eras)
    frozen = gen.get("formative_era")
    if race is None or age is None:
        return {"id": norm_id(cid), "race": race, "age": age, "pending": True, "frozen_era": frozen,
                "current_world_year": now, "note": "no age on this profile; the generational era is pending (set onion.generation.age)."}
    try:
        import generation
        c = generation.cohort(race, age, now, eras)
    except Exception as e:
        return {"id": norm_id(cid), "error": str(e)}
    c["id"] = norm_id(cid)
    c["frozen_era"] = frozen
    if frozen and c.get("era_id") and frozen != c.get("era_id"):
        c["note"] = f"frozen era {frozen!r} differs from the live bucket {c.get('era_id')!r} (world year advanced); the FROZEN era is canon."
    return c


# ---------------------------------------------------------------- ensure (deterministic generator)
SPECIES_ALIAS = {"sea elf": "elf", "sea_elf": "elf", "high elf": "elf", "wood elf": "elf", "half-elf": "human", "half elf": "human", "half-orc": "orc", "fairy": "fey", "faerie": "fey",
                 "satyr": "fey", "pixie": "fey", "sprite": "fey", "dragonborn": "goliath", "firbolg": "goliath", "hill dwarf": "dwarf", "mountain dwarf": "dwarf",
                 "wolf": "beast", "shark": "beast", "kraken": "beast", "crab": "beast", "bear": "beast", "raven": "beast", "gull": "beast", "dog": "beast", "boar": "beast", "snake": "beast",
                 "undead": "beast", "zombie": "beast", "skeleton": "beast", "ooze": "beast"}
ROLE_ALIAS = {"captain": "noble", "marine": "guard", "soldier": "guard", "watchman": "guard", "bailiff": "guard", "pirate": "pirate_raider", "bandit": "pirate_raider", "raider": "pirate_raider",
              "smuggler": "thief", "rogue": "thief", "fixer": "thief", "broker": "merchant", "moneylender": "merchant", "trader": "merchant", "shopkeeper": "merchant", "innkeeper": "commoner",
              "barmaid": "commoner", "dockhand": "commoner", "deckhand": "sailor", "mate": "sailor", "gunner": "sailor", "navigator": "scholar", "mage": "scholar",
              "wizard": "scholar", "sage": "scholar", "clerk": "scholar", "cleric": "priest", "acolyte": "priest", "druid": "priest", "zealot": "cultist",
              "bard": "commoner", "lord": "noble", "lady": "noble", "knight": "noble", "boss": "pirate_raider", "scout": "thief", "commoner": "commoner"}
ORIGIN_PACK = {"the port": ["the port_fleet_us_navy"], "navy": ["the port_fleet_us_navy"], "fleet": ["the port_fleet_us_navy"], "sea_elf": ["sea_elf"], "sea elf": ["sea_elf"],
               "quay": ["moneylender_quay"], "fae": ["fae_court_flamboyant"], "admiralty court": ["admiralty_court_law"], "forge": ["dwarven_craftsman"], "marine": ["ex_navy_marine"]}
TRAIT_TEMPER = [({"gruff", "stoic", "guarded", "wary", "reserved", "dry", "terse", "cold", "private", "proud"}, "dry_guarded"),
                ({"warm", "friendly", "kind", "open", "cheerful", "playful", "warm_hearted", "earnest"}, "warm_open"),
                ({"bold", "blunt", "brash", "aggressive", "angry", "hot-headed", "reckless", "loud"}, "blunt_bold"),
                ({"careful", "anxious", "timid", "formal", "meek", "pedantic", "precise"}, "careful_formal"),
                ({"sly", "smooth", "cunning", "flirtatious", "charming", "scheming", "greedy", "wry"}, "sly_smooth"),
                ({"devout", "grim", "pious", "zealous", "somber", "solemn", "fanatic"}, "grim_devout")]
EMO = {
    "dry_guarded": {"calm": "even, few words", "angry": "quieter and colder, never louder", "afraid": "goes terse, gives orders", "amused": "one dry line", "grieving": "silence, then a practical task"},
    "warm_open": {"calm": "easy and friendly", "angry": "hurt first, then sharp", "afraid": "talks too much, jokes", "amused": "laughs readily", "grieving": "open, shares it"},
    "blunt_bold": {"calm": "plain and direct", "angry": "loud and short", "afraid": "bluster", "amused": "bark of a laugh", "grieving": "rage as cover"},
    "careful_formal": {"calm": "polite, qualified", "angry": "icily polite", "afraid": "stammer, over-apology", "amused": "a small smile in the voice", "grieving": "formality as armour"},
    "sly_smooth": {"calm": "pleasant, probing", "angry": "softer and more dangerous", "afraid": "flattery speeds up", "amused": "a knowing aside", "grieving": "deflects with business"},
    "grim_devout": {"calm": "grave, measured", "angry": "scriptural, slow", "afraid": "prayer under the breath", "amused": "rare, dry", "grieving": "ritual words"},
}


def _rng(seed_text):
    return random.Random(int(hashlib.sha256(seed_text.encode("utf8")).hexdigest()[:16], 16))


def temper_from(traits=(), vector=None):
    """Pick a personality overlay from tags, or from the 5-axis vector (order, mercy, loyalty, faith, bold) when given."""
    tags = {str(t).lower() for t in (traits or [])}
    best, bs = None, 0
    for st, name in TRAIT_TEMPER:
        n = len(tags & st)
        if n > bs:
            best, bs = name, n
    if best:
        return best
    if vector:
        v = {k: float(vector.get(k, 0) or 0) for k in ("order", "mercy", "loyalty", "faith", "bold")}
        if v["faith"] > 0.5:
            return "grim_devout"
        if v["bold"] > 0.4:
            return "blunt_bold"
        if v["bold"] < -0.4:
            return "careful_formal"
        if v["mercy"] > 0.3:
            return "warm_open"
        if v["mercy"] < -0.3:
            return "sly_smooth"
    return "dry_guarded"


def creature_hint(cid):
    """Read-only look at the creature/NPC record (name, role, template, monster_key)."""
    try:
        import scope
        d = _read(os.path.join(scope.creatures_root(), f"{cid}.json"), None)
        if d:
            return {"name": d.get("name"), "role": d.get("role"), "template": d.get("template"), "monster_key": d.get("monster_key")}
    except Exception:
        pass
    return {}


def _species_pack(species):
    s = str(species or "human").lower().strip()
    s = SPECIES_ALIAS.get(s, s)
    tab = pack_table()
    for key in (s, s.split()[0] if s.split() else s):
        if "species_" + key in tab:
            return "species_" + key
        k2 = SPECIES_ALIAS.get(key)
        if k2 and "species_" + k2 in tab:
            return "species_" + k2
    return "species_human"


def _role_pack(role):
    r = str(role or "commoner").lower().strip()
    tab = pack_table()
    for w in [r] + re.split(r"[ /,_-]+", r):
        w = ROLE_ALIAS.get(w, w)
        if "role_" + w in tab:
            return "role_" + w
    return "role_commoner"


# FB-onion: species whose Layer-1 core tongue IS Common (so their Common reads 'native'); others default to 'fluent_accented'.
CORE_COMMON = {"human", "tiefling", "half-elf", "half elf", "halfling", "dragonborn", "goliath"}


def _build_onion(species, origin, packs, sp, temper, age):
    """FB-onion: the additive onion block for a generated profile.  Every field optional; absent age -> generation pending.
    Core = the species pack; region = picked from origin (REGION_PACK); jargon = the role/culture register packs; generation is
    FROZEN here from (species, age) exactly once (like the ancestry roll), or left pending when no age is known."""
    o = str(origin or "").lower()
    region_pack = None
    for key, rp2 in REGION_PACK.items():
        if key in o:
            region_pack = rp2
            break
    jargon = [k for k in packs if k != temper and not str(k).startswith("species_")]
    fluency = "native" if str(species or "").strip().lower() in CORE_COMMON else "fluent_accented"
    gen = {"mode": "auto", "race": species, "age": (round(float(age), 1) if age is not None else None),
           "formative_era": None, "cohort_pack": None}
    if age is not None:
        try:
            import generation as _GEN
            eras = _load_eras()
            era = _GEN.era_for(species, age, current_world_year(eras), eras)
            if era:
                gen["formative_era"] = era.get("era_id")
                gen["cohort_pack"] = era.get("cohort_pack")
        except Exception:
            pass
    return {
        "core": {"native": None, "common_fluency": fluency, "l2_leak": None, "render_style": "style_not_labels", "pack": sp},
        "region": ({"id": region_pack.replace("region_", ""), "pack": region_pack} if region_pack else None),
        "generation": gen,
        "blend": None,
        "jargon": jargon,
    }


# ---------------------------------------------------------------- R3: auto-tag derivation (build auto-assigns a starting tag-set)
# species -> (race tag, core-tongue daughter tag).  Mirrors SPECIES_ALIAS/age_scale; a missing core is fine (left off).
_SPECIES_TAGS = {
    "human": ("race:human", None), "sea elf": ("race:sea-elf", "core:old-sea-elvish"), "sea_elf": ("race:sea-elf", "core:old-sea-elvish"),
    "elf": ("race:high-elf", "core:high-elvish"), "high elf": ("race:high-elf", "core:high-elvish"), "wood elf": ("race:wood-elf", "core:wood-elvish"),
    "wood": ("race:wood-elf", "core:wood-elvish"), "drow": ("race:drow", "core:drow-elvish"), "eladrin": ("race:eladrin", "core:eladrin-elvish"),
    "half-elf": ("race:half-elf", None), "half elf": ("race:half-elf", None), "dwarf": ("race:dwarf", "core:hill-dwarvish"),
    "hill dwarf": ("race:dwarf", "core:hill-dwarvish"), "mountain dwarf": ("race:dwarf", "core:mountain-dwarvish"), "duergar": ("race:duergar", "core:duergar-undercommon"),
    "gnome": ("race:gnome", "core:rock-gnomish"), "rock gnome": ("race:gnome", "core:rock-gnomish"), "forest gnome": ("race:gnome", "core:forest-gnomish"),
    "deep gnome": ("race:gnome", "core:deep-gnomish"), "halfling": ("race:halfling", "core:halfling"), "tiefling": ("race:tiefling", None),
    "orc": ("race:orc", "core:orc"), "half-orc": ("race:half-orc", "core:half-orc"), "half orc": ("race:half-orc", "core:half-orc"),
    "goblin": ("race:goblinoid", "core:goblin"), "hobgoblin": ("race:goblinoid", "core:hobgoblin"), "bugbear": ("race:goblinoid", "core:bugbear"),
    "dragonborn": ("race:dragonborn", "core:dragonborn-draconic"), "kobold": ("race:kobold", "core:kobold-draconic"),
    "goliath": ("race:goliath", None), "firbolg": ("race:goliath", None), "triton": ("race:triton", "core:triton-primordial"),
    "merfolk": ("race:merfolk", "core:merfolk-tidesong"), "genasi": ("race:genasi", "core:genasi-primordial"), "fairy": ("race:fairy", "core:sylvan"),
    "fey": ("race:fairy", "core:sylvan"), "pixie": ("race:fairy", "core:sylvan"), "sprite": ("race:fairy", "core:sylvan"), "satyr": ("race:fey-court", "core:sylvan"),
    "tabaxi": ("race:tabaxi", None), "tortle": ("race:tortle", None), "aarakocra": ("race:aarakocra", None), "githyanki": ("race:githyanki", "core:gith"),
    "githzerai": ("race:githyanki", "core:gith"), "warforged": ("race:warforged", None), "owlin": ("race:owlin", None), "aarakocra": ("race:aarakocra", None),
    "reborn": ("race:reborn", None), "sahuagin": ("race:sahuagin", None), "ogre": ("race:ogre", "core:giant"),
}
# origin substrings -> region tag (mirrors REGION_PACK; sea + inland + frontier/mountain for both campaigns).
_ORIGIN_REGION_TAG = {"the port": "region:the port-reach", "reach": "region:the port-reach", "fleet": "region:the port-reach",
                      "haven": "region:port-haven", "quay": "region:port-haven", "dock": "region:port-haven",
                      "the free city": "region:the free city-free-city", "charter": "region:the free city-free-city",
                      "teeth": "region:the-teeth-deepwater", "deepwater": "region:the-teeth-deepwater", "deep water": "region:the-teeth-deepwater",
                      "highland": "region:highland-hold", "hold": "region:highland-hold", "clan": "region:highland-hold",
                      "mountain": "region:mountain-hold", "pass": "region:mountain-hold", "frontier": "region:frontier-wilds",
                      "wild": "region:frontier-wilds", "bandit": "region:frontier-wilds", "port": "region:port-common", "city": "region:great-city",
                      "farm": "region:farm-pastoral", "village": "region:farm-pastoral"}
# role/class words -> jargon (F) / class (G) tags.  First match wins per word; a character stacks up to a couple.
_ROLE_JARGON_TAG = {"captain": "jargon:navy-clip", "navy": "jargon:navy-clip", "sailor": "jargon:navy-clip", "deckhand": "jargon:navy-clip",
                    "mate": "jargon:navy-clip", "bosun": "jargon:navy-clip", "gunner": "jargon:navy-clip", "marine": "jargon:ex-marine",
                    "boarding": "jargon:ex-marine", "navigator": "jargon:navigator-navigation", "moneylender": "jargon:moneylender-ledger",
                    "moneylender": "jargon:moneylender-ledger", "fixer": "jargon:moneylender-ledger", "merchant": "jargon:merchant-factor",
                    "broker": "jargon:merchant-factor", "trader": "jargon:merchant-factor", "duelist": "jargon:privateer-duelist",
                    "privateer": "jargon:privateer-duelist", "carpenter": "jargon:dwarven-craft", "craftsman": "jargon:dwarven-craft",
                    "smith": "jargon:dwarven-craft", "surgeon": "jargon:chirurgeon", "chirurgeon": "jargon:chirurgeon", "healer": "jargon:chirurgeon",
                    "bailiff": "jargon:prize-court-law", "prize": "jargon:prize-court-law", "dockhand": "jargon:dockwork-labor",
                    "laborer": "jargon:dockwork-labor", "smuggler": "jargon:smuggler-fence", "fence": "jargon:smuggler-fence",
                    "scholar": "jargon:arcane-scholar", "sage": "jargon:sage-archivist", "clerk": "jargon:sage-archivist",
                    "innkeeper": "jargon:innkeep-service", "barkeep": "jargon:barkeep-tavern", "farmer": "jargon:farmer-herder",
                    "herder": "jargon:farmer-herder", "hunter": "jargon:hunter-ranger-field", "miner": "jargon:miner-delver",
                    "courtier": "jargon:courtier-diplomat", "diplomat": "jargon:courtier-diplomat", "spy": "jargon:spy-intelligencer",
                    # class words -> class (G) jargon
                    "warlock": "class:warlock-reticence", "wizard": "class:wizard-precise", "mage": "class:wizard-precise",
                    "cleric": "class:cleric-liturgical", "priest": "class:cleric-liturgical", "druid": "class:druid-ritual",
                    "bard": "class:bard-patter", "rogue": "class:rogue-cant", "thief": "class:rogue-cant", "barbarian": "class:barbarian-blunt",
                    "paladin": "class:paladin-oath", "fighter": "class:fighter-drill", "monk": "class:monk-spare", "ranger": "class:ranger-field",
                    "scout": "class:ranger-field", "sorcerer": "class:sorcerer-volatile", "artificer": "class:artificer-technical"}
_ERA_TAG = {"tide_now": "era:tide-now", "the_free_years": "era:the-free-years", "the_long_calms": "era:the-long-calms",
            "the_drowning": "era:the-drowning", "founding_tide": "era:founding-tide", "the_making": "era:founding-tide"}
_TEMPER_REGISTER_TAG = {"temper_dry_guarded": "register:deflecting-dry", "temper_warm_open": "register:plain",
                        "temper_blunt_bold": "register:blunt", "temper_careful_formal": "register:formal",
                        "temper_sly_smooth": "register:plain", "temper_grim_devout": "register:ceremonial"}


def derive_tags(species="", role="", origin="", onion=None, temper=None, status=None, tab=None):
    """R3: derive a starting LANGUAGE-TAG set for a character from (race -> family tongue, origin -> region, frozen era ->
    generation tag, role/class -> jargon, temper -> register, status).  Pure and deterministic.  Only ids that EXIST in the tag
    DB are returned (so a missing DB -> []; unknown inputs are dropped) -- keeping auto-tagging strictly additive and safe.
    The order is core-first (deepest) to jargon-last, matching peel order.  Minimal-drift by design: ~4-7 legible tags."""
    tab = tab if tab is not None else tag_table()
    picked = []
    def add(tid):
        if tid and tid in tab and tid not in picked:
            picked.append(tid)
    s = str(species or "").strip().lower()
    race_tag, core_tag = _SPECIES_TAGS.get(s, (None, None))
    if race_tag is None:                                   # try first word (e.g. "elf, wood" / "drow elf")
        for w in re.split(r"[ ,/()]+", s):
            if w in _SPECIES_TAGS:
                race_tag, core_tag = _SPECIES_TAGS[w]; break
    add(core_tag); add(race_tag)
    o = str(origin or "").lower()
    for key, rt in _ORIGIN_REGION_TAG.items():
        if key in o:
            add(rt); break
    era = ((onion or {}).get("generation") or {}).get("formative_era")
    add(_ERA_TAG.get(era))
    # role/class -> up to 2 jargon tags (first by whole string, then by word)
    r = str(role or "").lower()
    jcount = 0
    for key, jt in _ROLE_JARGON_TAG.items():
        if jcount >= 2:
            break
        if re.search(r"(?<![a-z])" + re.escape(key) + r"(?![a-z])", r):
            if jt not in picked:
                add(jt); jcount += 1
    add(_TEMPER_REGISTER_TAG.get(temper))
    add(status)
    return picked


def build(cid, name=None, species="human", role="commoner", origin="", personality=(), vector=None, extra_packs=(), age=None):
    """Deterministic profile.  Same inputs -> same profile, byte for byte.  FB-onion: an additive `onion` block is attached
    (core/region/jargon always; generation frozen when `age` is known).  A profile is resolved identically with or without it
    being consumed; the onion only ADDS region/generation/jargon packs to the merge when those axes are populated."""
    cid = norm_id(cid)
    tab = pack_table()
    traits = [t.strip() for t in (personality.split(",") if isinstance(personality, str) else personality) if str(t).strip()]
    tname = temper_from(traits, vector)
    temper = "temper_" + tname
    sp, rp = _species_pack(species), _role_pack(role)
    o = str(origin or "").lower()
    op = []
    for key, pks in ORIGIN_PACK.items():
        if key in o:
            op += pks
    packs = [x for x in _merge_unique(op, list(extra_packs), [sp, rp], [temper]) if x in tab]
    seed_text = f"{cid}|{species}|{role}|{origin}|{','.join(sorted(traits))}|{tname}"
    rng = _rng(seed_text)
    def pick(pool, n):
        pool = sorted(pool, key=str)
        rng.shuffle(pool)
        return pool[:n]
    non_t = [k for k in packs if k != temper]
    words = pick(_merge_unique(*[tab[k].get("words") for k in non_t]), 6)
    idioms = pick(_merge_unique(*[tab[k].get("idioms") for k in packs]), 3)
    oaths = pick(_merge_unique(*[tab[k].get("oaths") for k in non_t]), 2)
    pk_addr = {}
    for k in packs:
        for a, b in (tab[k].get("address") or {}).items():
            pk_addr.setdefault(a, b)
    address = {"pc": pk_addr.get("superior", "Captain"), "companions": {}, "strangers": pk_addr.get("stranger", "friend"),
               "superior": pk_addr.get("superior", "sir"), "peer": pk_addr.get("peer", "by name"), "inferior": pk_addr.get("inferior", "by name")}
    accents = [tab[k].get("accent") for k in packs if tab[k].get("accent")]
    nm = name or creature_hint(cid).get("name") or cid.replace("_", " ").title()
    ex = list(idioms[:3]) + ([oaths[0]] if oaths else []) + [f"{address['strangers'].split(' / ')[0].capitalize()}, what do you want of me?"]
    onion = _build_onion(species, origin, packs, sp, temper, age)
    # R3: auto-assign a starting language-tag set (race->family tongue, origin->region, frozen era->generation, role/class->jargon,
    # temper->register).  Deterministic; only ids present in the tag DB survive, so a missing DB leaves this [] (fully backward-compat).
    auto_tags = derive_tags(species=species, role=role, origin=origin, onion=onion, temper=temper, tab=tab)
    return {"id": cid, "name": nm, "species": species, "role": role, "origin": origin, "background": "", "locked": True, "source": "generated", "seed": seed_text,
            "packs": packs, "pack_versions": {k: tab[k].get("v", 1) for k in packs}, "personality": {"label": tname, "traits": traits},
            "favored_words": words, "idioms": idioms, "oaths": oaths, "address": address, "syntax": {},
            "accent": {"notes": " ".join(accents[:2]) or "Plain; local flavour in word choice only.", "status": "generated"}, "taboo": [], "allow_modern": [],
            "exclusive_markers": [], "address_avoid": [], "emotional_range": dict(EMO[tname]), "flavor": {}, "examples": ex[:5],
            "notes": "Generated profile; locked so the voice cannot drift.", "provisional": ["generated"],
            "onion": onion,
            "tags": auto_tags,
            "changelog": [{"ts": now(), "by": "voice ensure", "reason": "first speech", "change": "created (generated)"}]}


def ensure(cid, dm=False, **kw):
    """-> (profile, created).  Existing profile -> unchanged (idempotent).  Otherwise generated and stored LOCKED (hidden roster -> the DM-only file; needs dm)."""
    cid = norm_id(cid)
    if not cid:
        raise VoiceError("an id is required")
    p = get(cid, dm=dm)
    if p:
        return p, False
    if not dm and is_dormant(cid):
        raise VoiceError(UNKNOWN)
    hint = creature_hint(cid)
    kw = dict(kw)
    kw["name"] = kw.get("name") or hint.get("name")
    if not kw.get("role") or kw.get("role") == "commoner":
        kw["role"] = hint.get("template") or hint.get("role") or kw.get("role") or "commoner"
    if kw.get("vector") is None:
        try:
            import resonance as RZ
            kw["vector"] = ((RZ.load().get("vectors") or {}).get(cid))
        except Exception:
            pass
    # FB-ancestry (2026-11-28): when no species was given, choose one from canon race -> the campaign's ancestry palette ->
    # the PHB/DMG common-ancestry table, instead of the old silent "human" default.  The pick is seeded by id (stable and
    # reproducible), rolled ONCE here and frozen into the locked profile below; a real/LOCKED canon race is read, never rerolled.
    if not str(kw.get("species") or "").strip():
        try:
            import ancestry as _ANC
            _sp, _ = _ANC.resolve_species(cid, species=kw.get("species"))
            if _sp:
                kw["species"] = _sp
        except Exception:
            pass
    p = build(cid, **kw)
    dormant = cid in hidden_ids()
    if dormant:
        p["dormant"] = True
    d = load(dormant=dormant)
    d["profiles"][cid] = p
    d["log"].append({"ts": now(), "id": cid, "event": "ensure", "by": "voice ensure"})
    save(d, dormant=dormant)
    return p, True


# ---------------------------------------------------------------- seed
def seed(overwrite=False):
    """Install the seed profiles (data/tables/voice_seed_profiles.json) into the scope store.  Never touches an existing profile unless overwrite."""
    src = _read(SEED_PATH, {}).get("profiles", {})
    tab = pack_table()
    d = load()
    added, kept = [], []
    for cid, p in src.items():
        if cid in d["profiles"] and not overwrite:
            kept.append(cid)
            continue
        p = json.loads(json.dumps(p))
        p.setdefault("id", cid)
        p["locked"] = True
        p["pack_versions"] = {k: tab[k].get("v", 1) for k in p.get("packs", []) if k in tab}
        p.setdefault("changelog", []).append({"ts": now(), "by": "seed", "reason": "FB-88 seed from player canon + sheets", "change": "created (seed)"})
        d["profiles"][cid] = p
        added.append(cid)
    if added:
        d["log"].append({"ts": now(), "event": "seed", "added": added})
        save(d)
    return {"added": added, "kept": kept}


# ---------------------------------------------------------------- lock / set / confirm
def _need_owner(by, reason, what):
    if str(by or "").lower() != "owner" or not str(reason or "").strip():
        raise VoiceError(f"{what} needs --by owner --reason \"...\" (voices are locked so they cannot drift)")


def _find_store(cid, dm):
    cid = norm_id(cid)
    for dormant in (False, True):
        if dormant and not dm:
            continue
        d = load(dormant=dormant)
        if cid in d["profiles"]:
            return d, dormant, d["profiles"][cid]
    raise VoiceError(UNKNOWN)


def set_lock(cid, on, by, reason, dm=False):
    _need_owner(by, reason, "lock" if on else "unlock")
    d, dormant, p = _find_store(cid, dm)
    p["locked"] = bool(on)
    p.setdefault("changelog", []).append({"ts": now(), "by": by, "reason": reason, "change": "locked" if on else "UNLOCKED"})
    save(d, dormant=dormant)
    return p


def set_field(cid, path, value, by, reason, dm=False):
    """Change one field.  Locked profile: --by owner --reason required.  Unlocked: a reason is required.  Logged in the profile changelog."""
    d, dormant, p = _find_store(cid, dm)
    if p.get("locked", True):
        _need_owner(by, reason, f"changing a LOCKED voice ({path})")
    elif not str(reason or "").strip():
        raise VoiceError("a --reason is required")
    keys = [k for k in path.split(".") if k]
    if not keys or keys[0] in ("id", "changelog", "locked", "pack_versions"):
        raise VoiceError(f"field {path!r} cannot be set directly")
    val = value
    if isinstance(value, str) and value.strip()[:1] in ("[", "{", '"'):
        try:
            val = json.loads(value)
        except Exception:
            val = value
    cur = p
    for k in keys[:-1]:
        cur = cur.setdefault(k, {})
    old = cur.get(keys[-1])
    cur[keys[-1]] = val
    if keys[0] == "packs":
        tab = pack_table()
        p["pack_versions"] = {k: tab[k].get("v", 1) for k in p.get("packs", []) if k in tab}
    p.setdefault("changelog", []).append({"ts": now(), "by": by, "reason": reason,
                                          "change": f"{path}: {json.dumps(old, ensure_ascii=False)[:120]} -> {json.dumps(val, ensure_ascii=False)[:120]}"})
    save(d, dormant=dormant)
    return p


def confirm(cid, field, by, reason, dm=False):
    _need_owner(by, reason, "confirming a provisional voice field")
    d, dormant, p = _find_store(cid, dm)
    p["provisional"] = [x for x in p.get("provisional", []) if x != field]
    p.setdefault("changelog", []).append({"ts": now(), "by": by, "reason": reason, "change": f"confirmed {field}"})
    save(d, dormant=dormant)
    return p


# ---------------------------------------------------------------- list
def list_profiles(dm=False):
    rows = []
    for dormant in (False, True):
        if dormant and not dm:
            continue
        for cid, p in load(dormant=dormant)["profiles"].items():
            rows.append({"id": cid, "name": p.get("name"), "species": p.get("species"), "role": p.get("role"), "packs": p.get("packs"), "locked": p.get("locked", True),
                         "source": p.get("source"), "provisional": p.get("provisional", []), **({"dormant": True} if dormant else {})})
    return rows


# ---------------------------------------------------------------- lint (advisory, DM-only)
def _wb(term):
    t = re.escape(term.lower()).replace("\\ ", r"\s+")
    return re.compile(r"(?<![\w'])" + t + r"(?![\w'])", re.I)


CONTR = re.compile(r"\b\w+(?:n't|'ll|'re|'ve|'d|'m)\b", re.I)


def lint(line, cid, dm=False):
    """Advisory checks of one line of dialogue against the locked voice.  Returns {who, flags:[{kind, text, advice}], ok}."""
    p = get(cid, dm=dm)
    if not p:
        raise VoiceError(UNKNOWN)
    r = resolve(p)
    text = str(line or "")
    flags = []
    allow = {x.lower() for x in r["allow_modern"]}
    for w in packs_doc().get("modern_slang_global", []):
        if w.lower() not in allow and _wb(w).search(text):
            flags.append({"kind": "modern_slang", "text": w, "advice": f"{w!r} is modern slang; {r['name']} would not say it"})
    seen = {f["text"].lower() for f in flags}
    for w in r["taboo"]:
        if len(w) >= 2 and len(w.split()) <= 5 and w.lower() not in seen and _wb(w).search(text):
            flags.append({"kind": "taboo", "text": w, "advice": f"{w!r} is on {r['name']}'s avoid list"})
    for w in r["address_avoid"]:
        if _wb(w).search(text):
            flags.append({"kind": "wrong_address", "text": w, "advice": f"{r['name']} does not use the address {w!r}"})
    mine = {x.lower() for x in r["exclusive_markers"] + r["favored_words"] + r["idioms"]}
    for dormant in (False, True):
        if dormant and not dm:
            continue
        for oid, op in load(dormant=dormant)["profiles"].items():
            if oid == r["id"]:
                continue
            for m in op.get("exclusive_markers", []):
                if m.lower() not in mine and _wb(m).search(text):
                    flags.append({"kind": "other_voice", "text": m, "advice": f"{m!r} is {op.get('name', oid)}'s signature; it drifts {r['name']}'s voice"})
    syn = r["syntax"]
    contr = str(syn.get("contractions", "")).lower()
    m = CONTR.search(text)
    if m and contr in ("none", "almost none", "rare", "few"):
        flags.append({"kind": "contractions", "text": m.group(0), "advice": f"{r['name']} uses contractions {contr} ({syn.get('formality', '')})"})
    sl = str(syn.get("sentence_length", "")).lower()
    cap = 12 if sl.startswith("very short") else 18 if sl.startswith("short") and "medium" not in sl else None
    sents = [s for s in re.split(r"[.!?]+", text) if s.strip()]
    if cap and any(len(s.split()) > cap for s in sents):
        flags.append({"kind": "sentence_length", "text": f">{cap} words", "advice": f"{r['name']}'s sentences run {sl}; split or trim"})
    tab = pack_table()
    for pid, ver in (p.get("pack_versions") or {}).items():
        if pid in tab and tab[pid].get("v", 1) != ver:
            flags.append({"kind": "pack_drift", "text": pid, "advice": f"pack {pid} changed since this profile was locked (v{ver} -> v{tab[pid].get('v', 1)}); review"})
    return {"who": r["id"], "flags": flags, "ok": not flags}
