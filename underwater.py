#!/usr/bin/env python3.11
"""underwater.py (FB-46): small PURE rules helpers for water-based play in 'the demo campaign' (usable in any scope; no state, no dice).

Official rules used (2024 SRD 5.2.1 / D&D Beyond Free Rules 2024; verified with rules_lookup.py):
  Underwater Combat - Impeded Weapons: a MELEE weapon attack by a creature WITHOUT a Swim Speed has Disadvantage unless the weapon deals Piercing damage.
                      A RANGED weapon attack automatically misses a target beyond normal range; Disadvantage against a target within normal range.
  Fire Resistance   - anything underwater has Resistance to Fire damage.
  Suffocation       - hold breath 1 + Con mod minutes (min 30 s); then 1 Exhaustion level at the end of each of its turns; levels vanish when it breathes again.
  Swimming          - each foot of movement costs 1 extra (2 in Difficult Terrain) unless it has and uses a Swim Speed; DM's option: DC 15 Athletics in rough water.
HOUSE (flagged, optional, off until the rollout schedule turns them on): depth bands with light and 'deep pressure'; air-barrel / bell air budgets.
"""
RULES_NOTE = "Underwater Combat: melee without a Swim Speed has Disadvantage unless Piercing; ranged auto-misses beyond normal range, Disadvantage within; all Fire damage is Resisted"

# depth bands (ft below the surface). 'pressure' is a HOUSE rule, switched on by the rollout schedule (Act III), never by default.
BANDS = [
    {"id": "surface", "from": 0, "to": 30, "light": "bright by day / dark by night", "pressure": False, "note": "sunlit; the ship's lines and a rope-and-line reach everywhere"},
    {"id": "shelf", "from": 30, "to": 100, "light": "dim", "pressure": False, "note": "reef shelf and sea caves; most seabed play happens here"},
    {"id": "deep", "from": 100, "to": 300, "light": "dark (darkvision and lanterns of Everburning light matter)", "pressure": True,
     "note": "HOUSE: a creature not native to the sea makes a DC 12 Constitution save per 10 minutes here or gains 1 Exhaustion (potion or bell does not help; Gift of the Sea / sea-born creatures auto-succeed)"},
    {"id": "abyss", "from": 300, "to": 100000, "light": "lightless", "pressure": True, "note": "the Sunless's own water; only its leave, a bound elemental or a sea-born body goes this far"},
]

# air supplies (HOUSE numbers, in person-minutes of breathable air)
AIR = {"air_barrel": 20, "bell_small": 240, "water_breathing_potion": 60, "water_breathing_spell": 1440}


def band_of(depth_ft):
    d = max(0, int(depth_ft))
    for b in BANDS:
        if b["from"] <= d < b["to"]:
            return b
    return BANDS[-1]


def breathes_water(c):
    """True for a creature flagged or described as breathing water (Amphibious, Water Breathing, merfolk, Gift of the Sea). Works on a combatant dict or a plain dict."""
    if c.get("water_breathing"):
        return True
    blob = " ".join(str(c.get(k, "")) for k in ("traits", "features", "tags", "effects", "species")).lower()
    return any(w in blob for w in ("amphibious", "water breathing", "water_breathing", "gift of the sea", "merfolk", "sea elf"))


def hold_breath_seconds(con_mod):
    return max(30, (1 + int(con_mod)) * 60)


def exhaustion_from_suffocation(elapsed_s, con_mod, breathes=False):
    """Exhaustion levels gained after `elapsed_s` seconds without air (one level at the end of each 6-second turn once breath runs out)."""
    if breathes:
        return 0
    over = elapsed_s - hold_breath_seconds(con_mod)
    return 0 if over <= 0 else -(-int(over) // 6)


def attack_mods(has_swim_speed, damage_type, ranged=False, beyond_normal_range=False):
    """-> {'auto_miss': bool, 'disadvantage': bool, 'why': str} for a WEAPON attack made underwater."""
    if ranged:
        if beyond_normal_range:
            return {"auto_miss": True, "disadvantage": False, "why": "ranged weapon attack beyond normal range automatically misses underwater"}
        return {"auto_miss": False, "disadvantage": True, "why": "ranged weapon attack underwater has Disadvantage"}
    if not has_swim_speed and str(damage_type).lower() != "piercing":
        return {"auto_miss": False, "disadvantage": True, "why": "melee weapon without a Swim Speed and not Piercing: Disadvantage"}
    return {"auto_miss": False, "disadvantage": False, "why": "unimpeded (Swim Speed or Piercing)"}


def fire_damage(amount):
    """All fire damage underwater is Resisted (halved, round down)."""
    return int(amount) // 2


def dist_3d(cell_a, z_a, cell_b, z_b, ft_per_cell=5):
    """Distance in feet between two points: cells are labelled boards (A1..), z in feet above the seabed; the larger of horizontal squares and vertical squares."""
    import grid
    ca, ra = grid.parse(cell_a)
    cb, rb = grid.parse(cell_b)
    sq = max(abs(ca - cb), abs(ra - rb), abs(int(z_a) - int(z_b)) // ft_per_cell)
    return sq * ft_per_cell


def dive_check(person, depth_ft, minutes, gear=None):
    """Can one person do this dive?  person: {'id','water_breathing':bool,'con_mod':int,'sea_born':bool,'potion':bool,'in_bell':bool}.
    gear: {'air_barrel':bool}.  Returns {'ok','method','band','warnings'}; advisory only (no dice)."""
    gear = gear or {}
    band = band_of(depth_ft)
    warn = []
    method, ok = None, True
    if person.get("water_breathing") or person.get("sea_born"):
        method = "natural water breathing"
    elif person.get("potion"):
        method = "Potion of Water Breathing (1 hour)"
        if minutes > 60:
            ok = False; warn.append("a potion lasts 1 hour")
    elif person.get("in_bell"):
        method = "diving bell air"
    elif gear.get("air_barrel") and minutes <= AIR["air_barrel"]:
        method = "air barrel (inverted cask, shared)"
    else:
        secs = hold_breath_seconds(person.get("con_mod", 0))
        method = f"holding breath ({secs} s)"
        if minutes * 60 > secs:
            ok = False; warn.append(f"breath runs out after {secs} s, then 1 Exhaustion at the end of each turn")
    if band["pressure"] and not (person.get("water_breathing") or person.get("sea_born")):
        warn.append(band["note"])
    return {"id": person.get("id"), "ok": ok, "method": method, "band": band["id"], "light": band["light"], "warnings": warn}
