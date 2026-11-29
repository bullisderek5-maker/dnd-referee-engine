#!/usr/bin/env python3.11
"""rest_tables.py (FB-142): per-campaign rest-event tables. Called from rest.py; every behavior here is switched ON BY PACK DATA (the pack's _dm_only/rest_events.json),
so a campaign whose pack file has none of these keys behaves exactly as before.
Pack file keys (all optional, besides "entries"):
  "locations": {place: {...}}   merged over the generic places (e.g. a real wilderness for the mountain)
  "categories": {cat: {...}}    NEW categories (typed entries: creature, quest hooks ...)
  "cooldown": {"pity_nights": N}   after N quiet LONG nights in a row the next long rest cannot be quiet: 'none' is removed and only categories that have an eligible entry are drawn
  "default_where": place        the resting place of a brand-new rest.json
Entry keys added here:  "quest": "<node id>"  the entry is only eligible while that quest node is neither resolved nor closed (quest-linked entries from the pack);
                        "quest_active": true  the node must be active.
Nothing here rolls dice; the draw stays in rest.roll_event (logged weighted draws)."""
import json, os

CLOSED = {"resolved", "missed", "failed", "closed", "done", "abandoned"}


def merge_pack(gen, pack):
    """Merge pack-level table keys into the generic table dict (in place)."""
    for k, v in (pack.get("locations") or {}).items():
        gen.setdefault("locations", {})[k] = {**gen.get("locations", {}).get(k, {}), **v}
    for k, v in (pack.get("categories") or {}).items():
        gen.setdefault("categories", {}).setdefault(k, v)
    if pack.get("cooldown"):
        gen["cooldown"] = {**gen.get("cooldown", {}), **pack["cooldown"]}
    if pack.get("default_where"):
        gen["default_where"] = pack["default_where"]
    return gen


def quest_states(sid=None):
    try:
        import quests
        st = quests.load_state(sid) or {}
        return {k: (v or {}).get("state", "hidden") for k, v in (st.get("nodes") or {}).items()}
    except Exception:
        return {}


def quest_ok(entry, cx):
    nid = entry.get("quest")
    if not nid:
        return True
    state = (cx.get("quests") or {}).get(nid, "hidden")
    if state in CLOSED:
        return False
    if entry.get("quest_active") and state != "active":
        return False
    return True


def apply_pity(w, explain, rst, cx, kind, t, entry_weights):
    """Pity timer: after cooldown.pity_nights quiet long nights, remove 'none' and every category with no eligible entry. No-op when the pack sets no pity_nights."""
    n = int((t.get("cooldown") or {}).get("pity_nights") or 0)
    if not n or kind != "long":
        return w
    if rst.get("quiet_streak", 0) < n:
        return w
    out = {c: x for c, x in w.items() if c != "none" and entry_weights(c, kind, rst, cx)}
    if not out:
        return w
    explain["none"] = f"pity timer: {rst.get('quiet_streak', 0)} quiet nights in a row (limit {n}); this night cannot be quiet"
    return out
