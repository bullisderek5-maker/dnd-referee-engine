#!/usr/bin/env python3.11
"""ancestry.py (FB-ancestry, 2026-11-28): WHERE AN NPC'S ANCESTRY COMES FROM.

WHY (the DM, 2026-11-28): invented / on-the-fly NPCs used to default to the species string "human", so every campaign felt flat
("everyone's just a human").  The engine's NPC templates carry no race, so a species had to be chosen somewhere -- it was chosen as
"human".  This module replaces that silent default with a rule:

  HIERARCHY for choosing an NPC's ancestry when it is not explicitly set:
    1. the NPC's own canon race, if already real (not "unset") -- an explicit book/LOCKED species ALWAYS wins and is never rolled over;
    2. the CAMPAIGN's own ancestry palette (its region/faction/cast "ancestry palette") -- the baseline frame of reference;
    3. the general D&D PHB/DMG common-ancestry variety (a weighted table) -- the fallback when the campaign is silent.

STABILITY / DETERMINISM: the roll is seeded from the character id (+ the active scope), so the SAME npc always rolls the SAME
ancestry, and a session re-roll is reproducible.  `voice.ensure` calls this ONCE at a character's first speech and stores the result
in the (locked) voice profile; when a canon entry exists for the id and its race is still "unset" (and the entry is not locked), the
rolled race is also written back to canon so the crew roster, sheets and fatigue ecology all agree.  A canon race that is already set,
or a LOCKED entry, is read, never rewritten.

Per-campaign hook: a pack / scope cfg may define its palette under the key `ancestry_palette` (or `ancestry_mix`), either as
  {"human": 34, "sea elf": 12, ...}  (name -> weight)  or  ["human", "human", "sea elf", ...]  (a bag, counted into weights).
If a pack defines none, the PHB/DMG fallback applies.  This is what makes the behaviour engine-wide yet per-campaign.

Pure, dependency-light: reads scope cfg + the canon registry lazily; never raises out (a failure just falls back to a rolled
PHB ancestry), so it can sit on the voice creation chokepoint without ever breaking a live session.
"""
import os, re, sys, json, hashlib, random

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

# values that mean "no real race recorded yet"
_UNSET = ("", "unset", "unknown", "none", "tbd")

# A weighted PHB/DMG common-ancestry table (NOT uniform): human-dominant, with the common player ancestries represented.
# Used only when a campaign defines no palette of its own.
PHB_DEFAULT = {
    "human": 30, "elf": 9, "half-elf": 8, "dwarf": 9, "halfling": 8, "gnome": 5,
    "tiefling": 6, "dragonborn": 5, "half-orc": 4, "orc": 3, "tabaxi": 2, "goliath": 2,
}

# aliases so a palette / canon race written loosely still resolves to one key when weighting
_ALIAS = {
    "halfelf": "half-elf", "half elf": "half-elf", "halforc": "half-orc", "half orc": "half-orc",
}


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def is_set(race):
    """True when `race` is a real ancestry (not blank / 'unset' / 'unknown')."""
    return _norm(race) not in _UNSET


# ---------------------------------------------------------------- palette loading
def _coerce_palette(raw):
    """Accept {name: weight} or [name, name, ...] (a bag) -> {name: weight>0}.  Returns None when nothing usable."""
    if not raw:
        return None
    weights = {}
    if isinstance(raw, dict):
        items = raw.items()
    elif isinstance(raw, (list, tuple)):
        items = [(x, 1) for x in raw]
    else:
        return None
    for name, w in items:
        name = _ALIAS.get(_norm(name), _norm(name))
        if not name or name in _UNSET:
            continue
        try:
            w = float(w)
        except (TypeError, ValueError):
            w = 1.0
        if w <= 0:
            continue
        weights[name] = weights.get(name, 0.0) + w
    return weights or None


def campaign_palette(sid=None, cfg=None):
    """-> the active campaign's ancestry palette {name: weight}, or None when the campaign defines none.
    Reads the scope / pack cfg key `ancestry_palette` (or `ancestry_mix`).  Never raises."""
    try:
        if cfg is None:
            import scope
            cfg = scope.campaign_cfg(sid)
        raw = cfg.get("ancestry_palette", None)
        if raw is None:
            raw = cfg.get("ancestry_mix", None)
        return _coerce_palette(raw)
    except Exception:
        return None


# ---------------------------------------------------------------- the roll (deterministic)
def _rng(cid, salt=""):
    seed = f"ancestry|{_norm(cid)}|{salt}"
    return random.Random(int(hashlib.sha256(seed.encode("utf8")).hexdigest()[:16], 16))


def weighted_pick(cid, table, salt=""):
    """Deterministic weighted choice from {name: weight}, seeded by the character id (+ salt)."""
    items = sorted(((k, float(v)) for k, v in (table or {}).items() if float(v) > 0), key=lambda kv: kv[0])
    if not items:
        return "human"
    total = sum(w for _, w in items)
    r = _rng(cid, salt).random() * total
    upto = 0.0
    for name, w in items:
        upto += w
        if r <= upto:
            return name
    return items[-1][0]


def assign_ancestry(cid, palette=None, canon_race=None, salt=""):
    """Core rule, no side effects.  Returns the species string to use for `cid`.
    1) a real canon_race wins;  2) else roll the campaign palette;  3) else roll the PHB/DMG default."""
    if is_set(canon_race):
        return str(canon_race)
    table = palette if palette else PHB_DEFAULT
    return weighted_pick(cid, table, salt=salt)


# ---------------------------------------------------------------- canon read / write-back
def _canon_race(cid, sid=None):
    """-> (race, entry_exists, locked, kind).  Never raises; (None, False, False, None) when there is no registry / entry."""
    try:
        import canon
        d = canon.load(sid)
        e = d["entries"].get(cid)       # registry keys are ids (underscored), matching voice.norm_id(cid)
        if not e:
            return None, False, False, None
        return e.get("race", "unset"), True, bool(e.get("locked")), e.get("kind")
    except Exception:
        return None, False, False, None


def _persist_canon_race(cid, race, sid=None):
    """Write `race` to the canon entry for `cid` ONLY when the entry exists, is not locked, and its race is still unset.
    Never creates an entry, never overwrites a real or locked race, never raises.  Returns True on write."""
    try:
        import canon
        sid = sid or (__import__("scope").active())
        if not sid:
            return False
        d = canon.load(sid)
        key = cid if cid in d["entries"] else None
        if key is None:
            return False
        e = d["entries"][key]
        if e.get("locked") or is_set(e.get("race")):
            return False
        canon.set_field(d, sid, key, "race", race, by="ancestry", reason="rolled from campaign palette (was unset)")
        canon.save(d, sid)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- high-level resolver (the chokepoint helper)
def resolve_species(cid, species=None, sid=None, persist=True):
    """The one call the creation chokepoint uses.  Returns (species, source).

    source is one of: 'explicit' (a species was passed in), 'canon' (a real race already on the canon entry),
    'palette' (rolled from the campaign's ancestry palette) or 'phb' (rolled from the PHB/DMG default).

    When the species is rolled and an UNLOCKED canon entry exists whose race is still 'unset', the rolled race is written back
    to canon so every system agrees.  An explicit / canon / locked race is honoured and never rewritten."""
    # 1) explicit wins
    if is_set(species):
        return str(species), "explicit"
    # 2) a real canon race wins
    race, exists, locked, kind = _canon_race(cid, sid)
    if is_set(race):
        return str(race), "canon"
    # a canon CREATURE (beast/monster) is not given a humanoid ancestry: leave it to the caller's own default
    if kind == "creature":
        return "", "creature"
    # 3) roll: palette first, PHB second
    try:
        sid = sid or (__import__("scope").active())
    except Exception:
        sid = None
    palette = campaign_palette(sid)
    rolled = assign_ancestry(cid, palette=palette, canon_race=None, salt=str(sid or ""))
    if persist and exists and not locked:
        _persist_canon_race(cid, rolled, sid)
    return rolled, ("palette" if palette else "phb")


# ---------------------------------------------------------------- tiny CLI for inspection / smoke tests
def _main(argv):
    import argparse
    p = argparse.ArgumentParser(prog="ancestry", description="inspect the ancestry assignment rule (read-only unless --persist)")
    p.add_argument("cid", nargs="?", help="a character id to resolve")
    p.add_argument("--scope", dest="sid", default=None)
    p.add_argument("--palette", action="store_true", help="print the active campaign palette (or the PHB default)")
    p.add_argument("--persist", action="store_true", help="allow a canon write-back (default: read-only preview)")
    p.add_argument("--sample", type=int, default=0, help="roll N throwaway ids and show the ancestry spread")
    a = p.parse_args(argv)
    sid = a.sid
    if a.palette:
        pal = campaign_palette(sid)
        print(json.dumps({"scope": sid, "palette": pal or PHB_DEFAULT, "source": "campaign" if pal else "phb_default"}, indent=1, ensure_ascii=False))
    if a.sample:
        pal = campaign_palette(sid)
        from collections import Counter
        c = Counter(assign_ancestry(f"_sample_{i}", palette=pal, salt=str(sid or "")) for i in range(a.sample))
        print(json.dumps({"n": a.sample, "spread": dict(c.most_common()), "palette": "campaign" if pal else "phb_default"}, indent=1, ensure_ascii=False))
    if a.cid:
        sp, src = resolve_species(a.cid, sid=sid, persist=a.persist)
        print(json.dumps({"id": a.cid, "species": sp, "source": src, "persisted": a.persist}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
