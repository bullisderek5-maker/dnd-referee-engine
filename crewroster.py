#!/usr/bin/env python3.11
"""crewroster.py: FB-54 CREW IDENTITY CANON for 'the demo campaign' (scope demo_harbor).
ONE gender/pronouns, ONE race, ONE primary job per person.  The narrator reads this BEFORE using a crew member's pronouns, race or job and never
changes them mid-campaign without the DM's say (dm_loop 000m).  Secondary skills are 'discoverable': DM-only until `reveal`.
Files:  packs/<scope>/_dm_only/crew_roster_canon.json   (DM only; ships with the pack)
        <scope dir>/crew_roster_player.json              (player-safe copy: only what the DM has been told; rebuilt by `export`)
CLI:  cli.py crew-roster list | show <id> | lock <id> <field> <value> | reveal <id> <skill words> | export | check"""
import json, os, re, time

SCOPE_ID = "demo_harbor"
ENGINE = os.path.dirname(os.path.abspath(__file__))
CANON_REL = os.path.join("packs", SCOPE_ID, "_dm_only", "crew_roster_canon.json")
PLAYER_FILE = "crew_roster_player.json"
LOCKABLE = ("name", "gender", "pronouns", "race", "age_band", "primary_role")
PRONOUNS = {"male": "he/him", "female": "she/her", "nonbinary": "they/them"}


LIFESPAN = {"human": 90, "dwarf": 350, "sea elf": 750, "elf": 750, "half-elf": 180, "fairy": 300}
ADULT = {"human": 18, "dwarf": 50, "sea elf": 100, "elf": 100, "half-elf": 20, "fairy": 20}


class RosterError(Exception):
    pass


def _scope():
    import scope
    return scope


def canon_path():
    return os.path.join(ENGINE, CANON_REL)


def player_path(sid=None):
    return os.path.join(_scope().scope_dir(sid or SCOPE_ID), PLAYER_FILE)


def gated():
    return _scope().campaign_cfg().enabled("crewroster")


def load():
    try:
        return json.load(open(canon_path(), encoding="utf8"))
    except (OSError, ValueError) as e:
        raise RosterError(f"cannot read {canon_path()}: {e}")


def save(d):
    p = canon_path()
    json.dump(d, open(p + ".tmp", "w", encoding="utf8"), indent=1, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def find(d, who):
    w = str(who).strip().lower()
    for m in d["people"]:
        if w in (m["id"].lower(), m["name"].lower()):
            return m
    hits = [m for m in d["people"] if w and w in m["name"].lower()]
    if len(hits) == 1:
        return hits[0]
    raise RosterError(f"no unique crew member {who!r}; ids: " + ", ".join(m["id"] for m in d["people"]))


def line(m):
    return f"{m['name']} ({m['id']}): {m['pronouns']}, {m['race']}, {m['primary_role']}" + (f" [{m['status']}]" if m.get("status") != "active" else "")


def player_view(d):
    """Player-safe projection: only identity the narration has already given the DM, plus skills flagged revealed.  Never motives, secrets, S-codes, stat blocks."""
    out = []
    for m in d["people"]:
        p = {"id": m["id"], "name": m["name"], "pronouns": m["pronouns"], "primary_role": m["primary_role"], "ship": m.get("ship"), "status": m["status"]}
        if m.get("race_told") and m["race"] != "unset":
            p["race"] = m["race"]
        if m.get("age_told") and m.get("age_band"):
            p["age_band"] = m["age_band"]
        if m.get("player_notes"):
            p["notes"] = m["player_notes"]
        if m.get("age_told") and m.get("age_years"):
            p["age_years"] = m["age_years"]
        p["known_skills"] = [s["skill"] for s in m.get("discoverable", []) if s.get("revealed")]
        out.append(p)
    return {"schema": 1, "scope": SCOPE_ID, "note": "Player-safe crew roster: only what the hero has been told. One identity per person; the narrator never changes it.", "people": out}


def export(d=None, sid=None):
    d = d or load()
    p = player_path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    json.dump(player_view(d), open(p, "w", encoding="utf8"), indent=1, ensure_ascii=False)
    return p


def lock(d, who, field, value):
    """Fill an UNSET field once.  A set field is refused: changing identity needs the DM's say (edit the file by hand, log it)."""
    m = find(d, who)
    if field not in LOCKABLE:
        raise RosterError(f"field must be one of {LOCKABLE}")
    cur = m.get(field)
    if cur not in (None, "", "unset", "name tbd") and not str(cur).endswith("(name tbd)"):
        raise RosterError(f"{m['id']}.{field} is already canon ({cur!r}); changing it needs the DM's say. Edit {CANON_REL} by hand and log it.")
    m[field] = value
    if field == "gender":
        if value not in PRONOUNS:
            raise RosterError("gender must be male, female or nonbinary")
        m["pronouns"] = PRONOUNS[value]
    if field in ("race", "pronouns", "gender"):
        m["race_told"] = m.get("race_told", False) or field == "race"
    m.setdefault("lock_log", []).append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "field": field, "value": value})
    return m


def reveal(d, who, words):
    m = find(d, who)
    w = " ".join(words).lower().strip()
    for s in m.get("discoverable", []):
        if w and w in s["skill"].lower():
            s["revealed"] = True
            return m, s
    raise RosterError(f"no discoverable skill matching {w!r} for {m['id']}: " + "; ".join(s["skill"] for s in m.get("discoverable", [])))


def check(d):
    """Consistency: every person has exactly one role, a pronoun set consistent with gender, unique ids."""
    probs, seen = [], set()
    for m in d["people"]:
        if m["id"] in seen:
            probs.append(f"duplicate id {m['id']}")
        seen.add(m["id"])
        bare = re.sub(r"\(.*?\)", "", m.get("primary_role") or "")
        if not bare.strip() or (m["kind"] == "crew" and (" and " in bare or "/" in bare or "," in bare)):
            probs.append(f"{m['id']}: primary_role must be ONE job ({m.get('primary_role')!r})")
        if m["gender"] in PRONOUNS and m["pronouns"] != PRONOUNS[m["gender"]]:
            probs.append(f"{m['id']}: pronouns {m['pronouns']} do not match gender {m['gender']}")
        if m["gender"] == "unset" and m["pronouns"] != "unset":
            probs.append(f"{m['id']}: pronouns set but gender unset")
    lir = next((m.get("age_years") for m in d["people"] if m["id"] == "pc"), None)
    for m in d["people"]:
        age, k, r = m.get("age_years"), m.get("known_pc_years"), m.get("race")
        if age is not None and r in LIFESPAN and age > LIFESPAN[r]:
            probs.append(f"{m['id']}: age {age} exceeds a {r} lifespan")
        if k:
            if r not in LIFESPAN:
                probs.append(f"{m['id']}: has known the hero {k} years but race {r!r} has no lifespan entry")
            elif age is None or lir is None or age - k < ADULT[r] or k > lir:
                probs.append(f"{m['id']}: knew the hero {k} years but age {age} leaves them a child then")
    return probs
