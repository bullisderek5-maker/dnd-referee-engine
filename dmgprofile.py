#!/usr/bin/env python3.11
"""dmgprofile.py (DMG-2024 build, 2026-12-05, GENERAL, every campaign): the per-campaign PROFILE and STATE helpers shared by the ten DMG-2024 systems.

ONE SYSTEM, UNIQUE PREMISES.  Every DMG system (rulestack, treasure, equipment, encounter running, adjudication, adventure, campaign layer, exploration,
social/languages, world/dangers/bastions) is a general module.  What differs per campaign is DATA:

  data/tables/dmg/profile_defaults.json                 the base profile every campaign inherits (switches + neutral defaults)
  data/world/campaigns/<scope>/dmg_profile.json         that campaign's own set points (e.g. a mountain campaign: cold, altitude, mountain themes;
                                                         a sea campaign: water, storms, salvage themes, its own languages ...)

The profile is AUTHORED, read-only data (read from the static engine tree, so tests read the real campaign data and never write it).
Play STATE lives in the save: game['dmg'][<system>] (additive, defaulted; absent = nothing happened yet).  A campaign with no profile file
(a fresh scaffold) runs on the defaults, so no system is ever missing from any campaign.

Switches: profile['switches'][<system>] (true/false).  A table setting `dmg_<system>` (on/off) overrides the profile when present."""
import copy, json, os

import common

DEFAULTS = os.path.join("tables", "dmg", "profile_defaults.json")
SYSTEMS = ("rulestack", "treasure", "equipment", "encounter_running", "adjudication", "adventure", "campaign_layer", "exploration", "social", "languages",
           "world", "dangers", "bastions")


def _read(path):
    try:
        with open(path, encoding="utf8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def merge(base, over):
    """Deep merge: dicts merge key by key, everything else (lists, scalars) is replaced by the campaign's value."""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def active_scope():
    try:
        import scope
        return scope.active()
    except Exception:
        return None


def profile_path(sid):
    return common.static_path("world", "campaigns", sid, "dmg_profile.json")


def defaults():
    return _read(common.static_path(DEFAULTS)) or {}


def load(sid=None):
    """-> the merged profile for campaign `sid` (default: the active scope).  Unknown/no scope -> the defaults (tagged scope None)."""
    sid = sid or active_scope()
    base = defaults()
    own = _read(profile_path(sid)) if sid else None
    prof = merge(base, own or {})
    prof["scope"] = sid
    prof["has_own_profile"] = own is not None
    return prof


def section(name, sid=None, prof=None):
    return (prof or load(sid)).get(name) or {}


def enabled(system, sid=None, prof=None):
    """A system's switch: table setting dmg_<system> (on/off) beats the campaign profile, which beats the defaults."""
    try:
        import settings
        v = settings.load().get(f"dmg_{system}")
        if v in ("on", True):
            return True
        if v in ("off", False):
            return False
    except Exception:
        pass
    return bool(((prof or load(sid)).get("switches") or {}).get(system, False))


def state(g, system):
    """The additive save slot game['dmg'][system] (created on first write only)."""
    return g.setdefault("dmg", {}).setdefault(system, {})


def peek_state(g, system):
    return ((g or {}).get("dmg") or {}).get(system) or {}


def party_level(g, default=1):
    """Average level of the party in the save when the engine knows it (game['party_level'] or the creatures' levels), else `default`."""
    for k in ("party_level", "level"):
        if isinstance((g or {}).get(k), int):
            return g[k]
    return default


def tier(level):
    level = int(level or 1)
    return 1 if level <= 4 else 2 if level <= 10 else 3 if level <= 16 else 4


def table(name):
    """A general DMG table from data/tables/dmg/<name>.json."""
    return dice_read(common.static_path("tables", "dmg", name if name.endswith(".json") else name + ".json"))


def dice_read(path):
    with open(path, encoding="utf8") as fh:
        return json.load(fh)


SRD_ATTRIBUTION = ("This work includes material from the System Reference Document 5.2.1 (\"SRD 5.2.1\") by Wizards of the Coast LLC, available at "
                   "https://www.dndbeyond.com/srd. The SRD 5.2.1 is licensed under the Creative Commons Attribution 4.0 International License, "
                   "available at https://creativecommons.org/licenses/by/4.0/legalcode.")


def chance(roller, p, context, who="dmg"):
    """A logged yes/no draw with probability p (never an unlogged random number)."""
    p = max(0.0, min(1.0, float(p)))
    if p <= 0:
        return False
    if p >= 1:
        return True
    pick, _, _ = roller.draw({"yes": p, "no": 1 - p}, who=who, context=context)
    return pick == "yes"


def pick(roller, options, context, who="dmg"):
    """A logged fair pick from a list (or weighted dict)."""
    w = options if isinstance(options, dict) else {str(x): 1 for x in options}
    k, _, _ = roller.draw(w, who=who, context=context)
    return k
