#!/usr/bin/env python3.11
"""curious_profile.py (DM Engine #8 "The Curious Director", 2026-12-05; GENERAL, every campaign): the shared base of the Curious Director modules.

ONE SYSTEM, UNIQUE PREMISES.  speaker_attrib, player_lens_scrub, lens_signals, kit_index, war_council, curious_director, probes, boredom and
cleverness are general modules.  What differs per campaign is DATA:

  data/tables/director_mix.json                         the defaults every campaign inherits: the mix (25 known / 45 stretch / 30 wild), the
                                                         mix floors, pacing rules, boredom thresholds (calibrated by the Phase 0 study), probe
                                                         learner settings, the mode switch
  data/tables/probe_hooks.json, jolts.json, council_styles.json, lens_lexicon.json   the general tables
  data/world/campaigns/<scope>/curious_flavor.json      that campaign's own flavor: probe and jolt wording, council voice cues per companion,
                                                         the world's words (a mountain campaign: roads, the keep, infernal pressure; a sea campaign: ship, crew, sea lanes)
  data/players/<player>.json                            PLAYER LENS PROFILES: GLOBAL (the same people play every campaign), DM-only

PROFILE = authored, read-only data.  STATE = the save: game['curious'][<part>] (additive, defaulted; absent = nothing happened yet).
MODE    = off | observe | steer.  `observe` (default): sensing, profiles, council, kit and reports on demand; nothing steers play.  `steer`: the
          director / planner seams add the governor's slot and the stretch design to their DM-only output.  A table setting `curious_director`
          beats the profile; `director_mix` in the table settings beats the profile mix.
Randomness: every draw goes through the dice Roller (logged).  Nothing here touches a die result.
SEALED CONTENT: nothing in this package opens a companion chain file, a `_dm_only` seed or a sealed name/race file.  The kit comes from
movesets (live sheets) and the character sheets' public fields; a companion's DM-only random spell rotation is excluded from every proposal."""
import copy, json, os

import common

MIX_TABLE = "director_mix.json"
MODES = ("off", "observe", "steer")
SLOTS = ("known", "stretch", "wild")
ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))


def _read(path):
    try:
        with open(path, encoding="utf8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


_TABLES = {}


def table(name):
    """A general table from data/tables/<name> (authored, read-only; cached by mtime).  Callers never mutate it."""
    p = common.static_path("tables", name if name.endswith(".json") else name + ".json")
    mt = os.path.getmtime(p)
    hit = _TABLES.get(p)
    if hit and hit[0] == mt:
        return hit[1]
    with open(p, encoding="utf8") as fh:
        obj = json.load(fh)
    _TABLES[p] = (mt, obj)
    return obj


def active_scope():
    try:
        import scope
        return scope.active()
    except Exception:
        return None


def registry():
    try:
        import scope
        return list(scope.registry())
    except Exception:
        return []


def alias_of(sid):
    return (table(MIX_TABLE).get("aliases") or {}).get(sid)


def flavor_path(sid):
    return common.static_path("world", "campaigns", sid, "curious_flavor.json")


def flavor(sid=None):
    """-> the campaign's flavor file (own, else an alias's, else {}), with `source` set."""
    sid = sid or active_scope()
    own = _read(flavor_path(sid)) if sid else None
    if own is not None:
        return dict(own, source="own", scope=sid)
    al = alias_of(sid) if sid else None
    if al:
        other = _read(flavor_path(al))
        if other is not None:
            return dict(other, source="alias:" + al, scope=sid)
    return {"source": "defaults", "scope": sid}


def load(sid=None):
    """-> the merged settings (director_mix defaults + campaign flavor `settings` overrides + table settings)."""
    sid = sid or active_scope()
    base = {k: v for k, v in table(MIX_TABLE).items() if not k.startswith("_") and k != "aliases"}
    fl = flavor(sid)
    prof = merge(base, fl.get("settings") or {})
    try:
        import settings as ST
        ts = ST.load()
        if isinstance(ts.get("director_mix"), dict):
            prof["mix"] = _norm_mix(ts["director_mix"])
        if isinstance(ts.get("curious_director"), str) and ts["curious_director"].lower() in MODES:
            prof["mode"] = ts["curious_director"].lower()
    except Exception:
        pass
    prof["scope"] = sid
    prof["flavor_source"] = fl.get("source")
    return prof


def _norm_mix(m):
    vals = {k: max(0.0, float(m.get(k, 0))) for k in SLOTS}
    tot = sum(vals.values()) or 1.0
    return {k: round(v / tot, 4) for k, v in vals.items()}


def mode(prof=None, sid=None):
    m = (prof or load(sid)).get("mode", "observe")
    return m if m in MODES else "observe"


def steering(prof=None, sid=None):
    return mode(prof, sid) == "steer"


def state(g, part):
    """The additive save slot game['curious'][part] (created on first write only)."""
    return g.setdefault("curious", {}).setdefault(part, {})


def peek(g, part):
    return ((g or {}).get("curious") or {}).get(part) or {}


# ------------------------------------------------------------------ party (who is in this campaign; owner = the player)
def party(sid=None):
    """-> [{id, name, sys_id, kind (pc|companion), owner, control, scene}] from the campaign's party.json (read-only).  An alias with no
    party file of its own resolves to its root's party."""
    sid = sid or active_scope()
    for s in (sid, alias_of(sid)):
        if not s:
            continue
        p = _read(common.static_path("world", "campaigns", s, "party.json"))
        if p and p.get("members"):
            out = []
            for k, m in p["members"].items():
                out.append({"id": k, "name": m.get("name") or k, "sys_id": m.get("sys_id") or k, "kind": m.get("kind", "companion"),
                            "owner": (m.get("owner") or "").lower() or None, "control": m.get("control"), "scene": m.get("scene")})
            return out
    return []


def leader(sid=None):
    sid = sid or active_scope()
    for s in (sid, alias_of(sid)):
        if s:
            p = _read(common.static_path("world", "campaigns", s, "party.json"))
            if p and p.get("members"):
                return p.get("leader")
    return None


def owners(sid=None):
    """-> {character id / sys id / name tokens (lowercase): player} for this campaign's party (PCs and companions)."""
    out = {}
    for m in party(sid):
        if not m.get("owner"):
            continue
        for key in {m["id"], m["sys_id"], m["name"]} | set((m["name"] or "").replace("'", " ").split()):
            if key and len(key) > 2:
                out[key.lower()] = m["owner"]
    return out


def players_dir(path=None):
    """Where the GLOBAL player lens profiles live.  Override with $CURIOUS_PLAYERS_DIR (tests) or an explicit path."""
    d = path or os.environ.get("CURIOUS_PLAYERS_DIR") or common.static_path("players")
    os.makedirs(d, exist_ok=True)
    return d


def player_profile(player, path=None):
    return _read(os.path.join(players_dir(path), f"{player.lower()}.json")) or {}


SEALED_WORDS_KEY = "sealed_guard"


def sealed_guard_words():
    """Words that must never appear in player-facing or report text (configured in director_mix.json; the TRUE sealed values are never
    stored here, only the public-facing guard terms such as 'true race' / 'true name')."""
    return [w.lower() for w in table(MIX_TABLE).get(SEALED_WORDS_KEY, [])]
