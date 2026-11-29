#!/usr/bin/env python3.11
"""settings.py: TABLE SETTINGS (rage_version, display level, require_words ...).  Precedence: code defaults < engine/data/table_settings.json < $DND_ENGINE_HOME/table_settings.json."""
import json, os
import common, dice

DEFAULTS = {"rage_version": "2024", "display": "lite", "require_words": True, "post_combat_pause": True, "quirks": "on", "quirk_rate": 1.0, "house_rules": {}, "board": "off", "dial_violence": "standard", "dial_romance": "standard", "dial_language": "standard", "chronicle_auto": "on", "chronicle_perspective": "pc", "combat_trigger": "on", "combat_trigger_window_s": 60, "resume_rebuild_hours": 2, "bond_strip": "off"}
VALID = {"rage_version": ("2024", "2014", "coin"), "display": ("full", "lite", "off"), "require_words": (True, False), "post_combat_pause": (True, False), "quirks": ("on", "off"), "board": ("off", "auto"), "dial_violence": ("off", "standard", "vivid"), "dial_romance": ("off", "standard", "sensual"), "dial_language": ("off", "standard", "vivid"), "chronicle_auto": ("on", "off"), "chronicle_perspective": ("pc", "third"), "combat_trigger": ("on", "off"), "bond_strip": ("on", "off")}


def runtime_path():
    return os.path.join(dice.data_dir(), "table_settings.json")


def _read(p):
    try:
        with open(p, encoding="utf8") as f:
            return {k: v for k, v in json.load(f).items() if not k.startswith("_")}
    except Exception:
        return {}


def load():
    out = dict(DEFAULTS)
    sp = common.static_path("table_settings.json")
    out.update(_read(sp))
    rp = runtime_path()
    if os.path.abspath(rp) != os.path.abspath(sp):
        out.update(_read(rp))
    tp = scope_table_path()                             # per-campaign table rules beat the global files (and only exist for campaigns that have a table.json)
    if tp and os.path.exists(tp):
        out.update(_read(tp))
    return out


def scope_table_path():
    """Phase 2 (FB-92): a campaign's own table.json (<scope dir>/table.json).  None when no scope is active.  The sea scope has none, so it keeps using the global files."""
    try:
        import scope
        sid = scope.active()
        return os.path.join(scope.scope_dir(sid), "table.json") if sid else None
    except Exception:
        return None


def scope_table_active():
    p = scope_table_path()
    return bool(p and os.path.exists(p))


def get(key):
    return load()[key]


def _coerce(key, value):
    if isinstance(value, str) and key in ("require_words", "post_combat_pause"):
        value = value.lower() in ("1", "true", "yes", "on")
    elif key in ("rage_version", "display", "quirks", "board", "dial_violence", "dial_romance", "dial_language", "chronicle_auto", "chronicle_perspective", "combat_trigger", "bond_strip"):
        value = str(value).lower()
        if key == "combat_trigger" and value in ("true", "1", "yes"): value = "on"
        if key == "combat_trigger" and value in ("false", "0", "no"): value = "off"
    elif key == "combat_trigger_window_s":           # FB-51: seconds of game time inside which a second hostile act triggers combat
        value = int(value)
        if not 6 <= value <= 3600:
            raise ValueError("combat_trigger_window_s must be between 6 and 3600")
        return value
    elif key == "resume_rebuild_hours":              # FB-60: real (wall-clock) hours away before a scene rebuild is required; 0 = off
        value = float(value)
        if not 0 <= value <= 720:
            raise ValueError("resume_rebuild_hours must be between 0 and 720 (0 = off)")
        return value
    elif key == "quirk_rate":                       # FB-18: 'quirks' on/off/rate: a multiplier 0..2 on the margin-band probabilities (quirks on/off is the key 'quirks')
        value = float(value)
        if not 0 <= value <= 2:
            raise ValueError("quirk_rate must be between 0 and 2")
        return value
    if key.startswith("rule_") and key != "rule_":              # FB-21: per-topic reading: 'fixed' (engine default), 'a', 'b' or 'coin' (one logged coin flip per action)
        value = str(value).lower()
        if value not in ("fixed", "a", "b", "coin"):
            raise ValueError(f"table setting {key!r}: {value!r} not allowed (use fixed, a, b or coin)")
        return value
    if key not in VALID or value not in VALID[key]:
        raise ValueError(f"table setting {key!r}: {value!r} not allowed (use one of {VALID.get(key)})")
    return value


def set_value(key, value):
    value = _coerce(key, value)
    rp = scope_table_path() if scope_table_active() else runtime_path()          # a campaign with its own table.json keeps its changes to itself
    cur = {}
    if os.path.exists(rp):
        try:
            cur = json.load(open(rp, encoding="utf8"))
        except Exception:
            cur = {}
    cur[key] = value
    common.atomic_write_json(rp, cur)
    return value


def display_level(override=None):
    return override if override in ("full", "lite", "off") else get("display")


def house_rules_for(*ids):
    """FB-20: per-character house rules from table_settings.json {"house_rules": {"<character id>": ["pc_d20_nat1_reroll"]}}. Empty by default (off)."""
    hr = get("house_rules") or {}
    out = []
    for i in ids:
        out += list(hr.get(i) or [])
    return out


def set_house_rule(char_id, rule, on=True):
    rp = scope_table_path() if scope_table_active() else runtime_path()
    cur = {}
    if os.path.exists(rp):
        try:
            cur = json.load(open(rp, encoding="utf8"))
        except Exception:
            cur = {}
    hr = cur.setdefault("house_rules", {})
    lst = [x for x in hr.get(char_id, []) if x != rule]
    if on:
        lst.append(rule)
    if lst:
        hr[char_id] = lst
    else:
        hr.pop(char_id, None)
    common.atomic_write_json(rp, cur)
    return lst
