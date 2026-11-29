#!/usr/bin/env python3.11
"""boss_scaling.py (B2, FB-137 follow-up): opt-in BOSS / ELITE scaling.

Config (campaign_cfg `encounter_defaults.boss_scaling`), OFF unless enabled:
  {"enabled": true,
   "cr_cap_factor": 2.0,            # boss CR cap = floor(party level x factor); engine default is 1.5 (budget.cr_cap)
   "cr_cap_flat": 9,                # optional absolute CR cap (wins over the factor)
   "elite": {"hp_pct": 25, "to_hit": 1, "dc": 1},
   "boss":  {"hp_pct": 50, "to_hit": 2, "dc": 2}}
Used by: budget.build (cap factor), cli encounter-plan (a `boss_scaling` block in the DM-only plan fact) and `scale_combatant`
(raises a spawned combatant's HP, attack bonuses and save DCs).  When disabled every function is a no-op, so existing behavior is unchanged.
"""
import copy, math

DEFAULTS = {"enabled": False, "cr_cap_factor": None, "cr_cap_flat": None,
            "elite": {"hp_pct": 0, "to_hit": 0, "dc": 0}, "boss": {"hp_pct": 0, "to_hit": 0, "dc": 0}}
BASE_FACTOR = 1.5                     # budget.cr_cap default


def config(cfg_block):
    """cfg_block = the `boss_scaling` dict (or None) -> merged dict, or None when not enabled."""
    if not isinstance(cfg_block, dict) or not cfg_block.get("enabled"):
        return None
    out = {**DEFAULTS, **{k: v for k, v in cfg_block.items() if k not in ("elite", "boss")}}
    for t in ("elite", "boss"):
        out[t] = {**DEFAULTS[t], **(cfg_block.get(t) or {})}
    return out


def from_scope(sid=None):
    """Read encounter_defaults.boss_scaling from the active scope's campaign_cfg.json (None when off or unreadable)."""
    try:
        import json, os, scope as sc
        p = os.path.join(sc.scope_dir(sid or sc.active()), "campaign_cfg.json")
        with open(p, encoding="utf8") as fh:
            return config((json.load(fh).get("encounter_defaults") or {}).get("boss_scaling"))
    except Exception:
        return None


def cr_cap(level, bs=None, default_factor=BASE_FACTOR):
    if bs and bs.get("cr_cap_flat") is not None:
        return int(bs["cr_cap_flat"])
    f = (bs or {}).get("cr_cap_factor") or default_factor
    return math.floor(level * f)


def cap_factor(bs):
    """The factor to hand to budget.build (None = engine default)."""
    return (bs or {}).get("cr_cap_factor") if bs and bs.get("cr_cap_flat") is None else None


def tier_block(bs, tier):
    return dict(bs[tier]) if bs and tier in ("elite", "boss") else {"hp_pct": 0, "to_hit": 0, "dc": 0}


def plan_block(bs, level, band):
    """DM-only block for encounter-plan output; None when off."""
    if not bs:
        return None
    return {"FB-137b": True, "boss_cr_cap": cr_cap(level, bs), "engine_default_cap": cr_cap(level, None),
            "elite": bs["elite"], "boss": bs["boss"], "suggest_boss": band in ("high", "deadly"),
            "how": "spawn then scale_combatant(c, 'elite'|'boss', bs); HP, attack bonus and save DC rise by the tier bonuses"}


def scale_combatant(c, tier, bs):
    """Raise hp/max_hp, attack bonuses and save DCs of combatant `c` in place (idempotent per combatant).  Returns a fact or None."""
    if not bs or tier not in ("elite", "boss") or c.get("boss_scale"):
        return None
    b = bs[tier]
    c["attacks"] = copy.deepcopy(c.get("attacks") or [])                 # never mutate the shared monster record
    c["monster_actions"] = copy.deepcopy(c.get("monster_actions") or [])
    inc = int(b.get("hp_pct", 0))
    if inc and c.get("max_hp"):
        extra = int(round(c["max_hp"] * inc / 100.0))
        c["max_hp"] += extra; c["hp"] = c.get("hp", c["max_hp"] - extra) + extra
    th, dc = int(b.get("to_hit", 0)), int(b.get("dc", 0))
    for lst in (c["attacks"], c["monster_actions"]):
        for a in lst:
            if th and a.get("kind") == "attack" and a.get("bonus") is not None:
                a["bonus"] += th
            if dc and a.get("dc") is not None:
                a["dc"] += dc
    if dc and c.get("spell_dc") is not None:
        c["spell_dc"] += dc
    c["boss_scale"] = {"tier": tier, "hp_pct": inc, "to_hit": th, "dc": dc}
    return {"type": "boss_scaled", "dm_only": True, "who": c.get("id"), "tier": tier, "hp": c.get("max_hp"), "to_hit": th, "dc": dc}
