"""statusline.py (FB-131): the ENGINE status line for any campaign without a party module, so its chat tracker matches the demo campaign's.
Campaign cfg `status_board` lists who it shows, in order: {"id": combatant id, "name": display name} reads live HP from the save's combatants; {"name", "hp", "max"} is a fixed entry for someone not yet in the combatants. Same format as party.hp_line."""
import scope


def members():
    try:
        return scope.campaign_cfg().get("status_board") or []
    except Exception:
        return []


def _word(c):
    if c.get("dead"):
        return " dead"
    if c.get("hp", 1) == 0:
        return " stable" if c.get("stable") else " dying"
    return ""


def hp_line(st):
    rows = members()
    if not rows:
        return ""
    cb = ((st or {}).get("encounter") or {}).get("combatants") or {}
    out = []
    for r in rows:
        if r.get("beast"):
            b = ((st or {}).get("campaign", {}).get("game", {}).get("beasts") or {}).get(r["beast"])
            if b and not b.get("released"):
                out.append(f"{r.get('name') or b['name']} {b['hp']}/{b['max']}")
            continue
        c = cb.get(r.get("id")) if r.get("id") else None
        if c:
            out.append(f"{r.get('name') or c.get('name')} {c.get('hp')}/{c.get('max_hp')}{_word(c)}")
        elif "hp" in r:
            out.append(f"{r.get('name')} {r['hp']}/{r.get('max', r['hp'])}")
    if out:
        first = out[0].split(" dead")[0].split(" dying")[0].split(" stable")[0]
        out[0] = out[0].replace(first, first + " HP", 1)
    return " · ".join(out)
