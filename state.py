#!/usr/bin/env python3.11
"""state.py: persistent campaign + combat state (one JSON file) with automatic backups and undo.

File: <DND_ENGINE_HOME or engine/data>/campaign.json     Backups: data/backups/state-<NNNNNN>.json (last 100 kept)
Every mutating CLI command runs inside `Store.mutate()`: snapshot BEFORE, write AFTER. `undo()` restores the newest snapshot.
(The dice audit log is append-only and is NOT rewound by undo: an undo is itself logged, so the record stays honest.)

PC import: read-only from the configured character directory (env DND_CHAR_DIR, default engine/pcs/characters; and engine/pcs/players). Sheets are generated PDFs with no
machine-readable data, so `import_pc_from_pdf` is a BEST-EFFORT text heuristic that returns a DRAFT the human must confirm;
`make_pc` (manual entry) is the reliable path.
"""
import json, os, re, glob, shutil, time, copy
from contextlib import contextmanager
from datetime import datetime, timezone

import dice, grid, monsters

CHAR_DIR = os.environ.get("DND_CHAR_DIR", os.path.join(dice.ENGINE_DIR, "pcs", "characters"))
PLAYERS_DIR = os.environ.get("DND_PLAYERS_DIR", os.path.join(dice.ENGINE_DIR, "pcs", "players"))
ABIL = ["str", "dex", "con", "int", "wis", "cha"]


def new_state(name="Untitled campaign"):
    return {"schema": 1, "campaign": {"name": name, "created": now(), "flags": {}, "quests": {}, "loot": [], "notes": []},
            "party": {}, "encounter": None, "seq": 0}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_encounter(name="Encounter", diagonal="simple", lighting="bright", terrain=None):
    return {"name": name, "active": False, "round": 0, "turn_index": 0, "order": [], "combatants": {}, "terrain": terrain or {},
            "diagonal": diagonal, "lighting": lighting, "log": [], "round_flags": {}, "created": now(), "status": "setup",
            "initiative_done": False}


class StaleStateError(RuntimeError):
    """FB-110: another command wrote the save after this one loaded it. Writing would erase that command's work."""


class Store:
    _last_written = {}   # FB-110: path -> seq this process wrote last, so nested mutate() blocks are not mistaken for a stale write

    def __init__(self, path=None):
        import scope
        self.path = path or scope.state_path()          # FB-33: the active campaign scope's store (legacy data/campaign.json when none)
        self.bdir = os.path.join(os.path.dirname(self.path), "backups")

    def exists(self):
        return os.path.exists(self.path)

    def load(self):
        if not self.exists():
            return new_state()
        return dice.read_json(self.path)

    def _snap_names(self):
        return sorted(glob.glob(os.path.join(self.bdir, "state-*.json")))

    def _snapshot(self):
        os.makedirs(self.bdir, exist_ok=True)
        names = self._snap_names()
        n = int(os.path.basename(names[-1])[6:12]) + 1 if names else 1
        if self.exists():
            shutil.copy2(self.path, os.path.join(self.bdir, f"state-{n:06d}.json"))
        else:  # snapshot of "nothing": an empty fresh state so undo of the very first change works
            with open(os.path.join(self.bdir, f"state-{n:06d}.json"), "w") as fh:
                json.dump(new_state(), fh)
        for old in self._snap_names()[:-100]:
            os.remove(old)

    label = ""   # set by the CLI to the command name; recorded on the STATE event

    def events(self):
        import eventlog
        return eventlog.EventLog(os.path.join(os.path.dirname(self.path), "events"))

    @contextmanager
    def mutate(self):
        st = self.load()
        loaded_seq = st.get("seq", 0)
        self._snapshot()
        track = os.environ.get("DND_EVENTS", "1") != "0"
        before = copy.deepcopy(st) if track else None
        try:                                                     # FB-76: events written by any command carry the WORLD clock (they were stuck at g=0 outside Session.mutate)
            import eventlog as _el
            _g = ((st.get("campaign") or {}).get("game") or {})
            if isinstance(_g.get("t"), (int, float)):
                _el.set_game_clock(lambda _g=_g: _g["t"])
        except Exception:
            pass
        yield st
        try:                                                     # FB-76: timed effects: expire, and re-apply to whoever now stands for the target (new encounters, forms)
            import statusfx as _sfx
            _sfx.timed_reconcile(st)
        except Exception:
            pass
        if os.path.exists(self.path):                            # FB-110: refuse to overwrite newer play with a stale copy
            try:
                with open(self.path, encoding="utf8") as fh:
                    disk_seq = json.load(fh).get("seq", 0)
            except (OSError, ValueError):
                disk_seq = loaded_seq
            if disk_seq != loaded_seq and disk_seq != Store._last_written.get(self.path):
                raise StaleStateError(f"save changed while this command ran (loaded seq {loaded_seq}, now {disk_seq}); nothing written")
        st["seq"] = st.get("seq", 0) + 1
        st["updated"] = now()
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf8") as fh:
            json.dump(st, fh, indent=1, ensure_ascii=False)
        os.replace(tmp, self.path)
        Store._last_written[self.path] = st["seq"]
        if track:
            try:   # running event log (BLUEPRINT 3d): never allowed to break a command
                ev = self.events()
                ev.record_state(before, json.loads(json.dumps(st)), self.label)
                enc = st.get("encounter") or {}
                ev.set_encounter(enc.get("name") if enc and enc.get("status") != "ended" else None)
            except Exception:
                pass

    def save(self, st):
        """Direct save (used by tests/importers); still snapshots first."""
        with self.mutate() as s:
            s.clear(); s.update(st)

    def undo(self):
        names = self._snap_names()
        if not names:
            return False, "no backups to restore"
        last = names[-1]
        shutil.copy2(last, self.path)
        os.remove(last)
        return True, f"restored {os.path.basename(last)}"


# ---------------------------------------------------------------- combatant factories
def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def unique_id(enc, base):
    if base not in enc["combatants"]:
        return base
    i = 2
    while f"{base}_{i}" in enc["combatants"]:
        i += 1
    return f"{base}_{i}"


def _ability_block(scores):
    out = {}
    for a in ABIL:
        sc = int(scores.get(a, 10))
        out[a] = {"score": sc, "mod": (sc - 10) // 2, "save": (sc - 10) // 2}
    return out


def base_combatant(cid, name, side, kind):
    return {"id": cid, "name": name, "side": side, "kind": kind, "pos": None, "hp": 1, "max_hp": 1, "temp_hp": 0, "ac": 10,
            "speed": {"walk": 30}, "size": "Medium", "abilities": _ability_block({}), "pb": 2, "level": 1,
            "initiative_bonus": 0, "initiative": None, "conditions": {}, "attacks": [], "traits": [],
            "damage_resistances": [], "damage_vulnerabilities": [], "damage_immunities": [], "condition_immunities": [],
            "death_saves": {"success": 0, "fail": 0}, "stable": False, "dead": False, "fled": False,
            "reaction_used": False, "action_used": False, "bonus_used": False, "moved_ft": 0, "disengaged": False, "dashed": False,
            "uses": {}, "recharge_ready": {}, "concentrating": None, "role": None, "class": None, "player": None,
            "death_saves_enabled": side == "party", "xp": 0, "notes": []}


def make_monster(enc, mon_key, name=None, pos=None, side="enemy", hp_mode="average", roller=None, group=None, profile=None):
    m = monsters.get(mon_key)
    base = slug(name or m["name"])
    if name is None:
        n = 1
        while f"{base}_{n}" in enc["combatants"]:
            n += 1
        cid, display = f"{base}_{n}", f"{m['name']} {n}"
    else:
        cid, display = unique_id(enc, base), name
    c = base_combatant(cid, display, side, "monster")
    hp = m["hp"]
    if hp_mode == "roll" and roller:
        hd = m["hit_dice"]
        hp = max(1, roller.roll(f"{hd['n']}d{hd['sides']}{hd['mod']:+d}" if hd["mod"] else f"{hd['n']}d{hd['sides']}", who=cid, context="monster HP")["total"])
    elif hp_mode == "max":
        hd = m["hit_dice"]; hp = hd["n"] * hd["sides"] + hd["mod"]
    c.update(monster_key=m["name"], hp=hp, max_hp=hp, ac=m["ac"], speed=dict(m["speed"]), size=m["size"], pb=m["pb"],
             abilities=json.loads(json.dumps(m["abilities"])), initiative_bonus=m["initiative_bonus"], cr=m["cr"], xp=m["xp"],
             damage_resistances=m["damage_resistances"], damage_vulnerabilities=m["damage_vulnerabilities"],
             damage_immunities=m["damage_immunities"], condition_immunities=m["condition_immunities"],
             traits=[t["name"] for t in m["traits"]], pos=pos, group=group or slug(m["name"]), profile=profile,
             creature_type=m["creature_type"], level=None)
    c["attacks"] = [a for a in m["actions"] if a["kind"] == "attack"]
    c["monster_actions"] = m["actions"]
    c["bonus_actions"] = m["bonus_actions"]
    c["reactions"] = [r["name"] for r in m["reactions"]]
    for a in m["actions"]:
        if a.get("recharge"):
            c["recharge_ready"][a["name"]] = True
        if a.get("uses_per_day"):
            c["uses"][a["name"]] = a["uses_per_day"]
    c["death_saves_enabled"] = False
    return c


def make_pc(enc, name, player=None, cls="Fighter", level=3, ac=15, hp=24, abilities=None, saves_prof=None, pb=None,
            speed=30, attacks=None, pos=None, side="party", initiative_bonus=None, resistances=None, size="Medium",
            role=None, notes=None):
    """Manual-entry PC. abilities: {"str":16,...}. saves_prof: ["str","con"]. attacks: list of attack dicts (see parse_attack_spec)."""
    cid = unique_id(enc, slug(name.split()[0]))
    c = base_combatant(cid, name, side, "pc")
    ab = _ability_block(abilities or {})
    pb = pb or (2 + (level - 1) // 4)
    for a in saves_prof or []:
        ab[a]["save"] = ab[a]["mod"] + pb
    c.update(abilities=ab, pb=pb, level=level, ac=ac, hp=hp, max_hp=hp, speed={"walk": speed}, **{"class": cls},
             player=player, attacks=attacks or [], pos=pos, size=size, role=role, notes=notes or [],
             initiative_bonus=ab["dex"]["mod"] if initiative_bonus is None else initiative_bonus,
             damage_resistances=resistances or [])
    return c


def parse_attack_spec(spec):
    """'Longsword|+5|1d8+3 slashing|melee|5'  or  'Shortbow|+5|1d6+3 piercing|ranged|80/320'  (extra parts: '1d8+3 slashing + 1d6 fire').
    Optional 6th field: notes. Used for manual PCs and CLI add-combatant."""
    f = [x.strip() for x in spec.split("|")]
    if len(f) < 4:
        raise ValueError("attack spec: Name|+bonus|dice type[ + dice type]|melee/ranged/melee_or_ranged[|reach or short/long]")
    name, bonus, dmg, kind = f[0], int(f[1].replace("+", "")), f[2], f[3]
    parts = []
    for chunk in re.split(r"\s\+\s(?=\d*d\d)", dmg):
        m = re.match(r"^\s*([0-9d+\-\s]+?)\s+([A-Za-z]+)\s*$", chunk)
        if not m:
            raise ValueError(f"damage part {chunk!r}: want '<dice> <type>'")
        parts.append({"avg": None, "dice": m.group(1).replace(" ", ""), "type": m.group(2).lower(), "cond": None, "alt": False})
    reach = rng = None
    if len(f) > 4 and f[4]:
        if "/" in f[4]:
            a, b = f[4].split("/"); rng = [int(a), int(b)]
        else:
            reach = int(f[4])
    if kind.startswith("melee") and reach is None:
        reach = 5
    return {"name": name, "kind": "attack", "attack_kind": kind, "bonus": bonus, "reach": reach, "range": rng, "damage": parts,
            "on_hit_conditions": [], "supported": True, "section": "Actions", "text": spec, "bonus_note": None}


# ---------------------------------------------------------------- PC import (read-only)
def list_sheets():
    out = []
    for base in (CHAR_DIR, PLAYERS_DIR):
        if os.path.isdir(base):
            for p in glob.glob(os.path.join(base, "**", "*.pdf"), recursive=True):
                bn = os.path.basename(p)
                if bn.startswith("._") or "PRINT" in bn or "Cards" in bn or "Compendium" in bn:
                    continue
                out.append(p)
    return sorted(out)


def import_pc_from_pdf(path):
    """READ-ONLY best-effort parse of a generated character-sheet PDF into a DRAFT PC dict.
    Returns {"draft": {...}, "confidence": {...}, "warnings": [...]}; never writes to the sheet."""
    import pypdf
    r = pypdf.PdfReader(path)
    text = r.pages[0].extract_text() or ""
    L = [l.strip() for l in text.split("\n") if l.strip()]
    warn = []
    d = {"name": None, "cls": None, "level": None, "ac": None, "hp": None, "abilities": {}, "attacks": [], "speed": 30}
    # Name: the line right after the last stand-alone label cluster; heuristic = first line that contains no lowercase label words
    lab = {"character name", "tools", "weapons", "armor training", "background", "modifier", "score", "Saving Throw"}
    # numeric block following "Sample Artificer / X / background / class / species / (level..)" in generated sheets
    try:
        i = next(k for k, l in enumerate(L) if re.match(r"^\(level \d+", l) or re.match(r"^\(level", l))
        d["species"], d["cls"], d["name"] = L[i - 1], L[i - 2], L[i - 4] if len(L) > 4 else None
        m = re.search(r"level (\d+)", L[i]); d["level"] = int(m.group(1)) if m else None
        nums = []
        for l in L[i + 1:i + 24]:
            if re.fullmatch(r"[+-]?\d+", l):
                nums.append(int(l))
            elif re.fullmatch(r"\d+ ft", l):
                d["speed"] = int(l.split()[0]); break
        # order observed: level, xp, ac?, hp?... -> only trust if enough numbers
        d["_nums"] = nums
    except StopIteration:
        warn.append("could not locate header block")
    for k, l in enumerate(L):
        m = re.match(r"^([+-]\d+)$", l)
        if m and k > 0 and k + 1 < len(L) and re.match(r"^\d+d\d+", L[k + 1]):
            d["attacks"].append({"name": L[k - 1], "bonus": int(m.group(1)), "damage": L[k + 1]})
    warn.append("DRAFT ONLY: sheet PDFs have no structured data; confirm AC/HP/abilities with the player and use `add-combatant --pc` to commit.")
    return {"draft": d, "confidence": "low", "warnings": warn, "source": path}


def party_json_pcs():
    """Fallback: PCs listed in 20_CAMPAIGN_CASE_FILES/party.json (names/classes/AC/HP only; Reclamation table, level 1)."""
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "20_CAMPAIGN_CASE_FILES", "party.json")
    try:
        return dice.read_json(p).get("pcs", [])
    except Exception:
        return []


def apply_level(d, level):
    """Apply d['level_table'][str(level)] overrides (dict-merge for abilities/spells/slots, replace otherwise)."""
    d = json.loads(json.dumps(d))
    tbl = d.get("level_table", {})
    if level is not None and level != d["level"]:
        ov = tbl.get(str(level))
        if ov is None and not tbl:
            return d            # a companion fix: a sheet with no level_table at all is used as written (CLI add-combatant defaults --level to 3)
        if ov is None:
            raise ValueError(f"{d['name']}: no level_table entry for level {level} (have {d['level']} + {sorted(tbl)})")
        for k, v in ov.items():
            if k in ("abilities", "spells") and isinstance(v, dict):
                for kk, vv in v.items():
                    d[k][kk] = {**d[k].get(kk, {}), **vv} if isinstance(vv, dict) else vv
            elif k != "build_note":
                d[k] = v
    return d


def make_pc_from_json(enc, d, pos=None, level=None):
    """Build a PC combatant from a pcs/*.json definition (also the format for manual entry files)."""
    d = apply_level(d, level)
    atks = [parse_attack_spec(x) if isinstance(x, str) else x for x in d.get("attacks", [])]
    c = make_pc(enc, d["name"], player=d.get("player"), cls=d["class"], level=d["level"], ac=d["ac"], hp=d["hp"],
                abilities=d["abilities"], saves_prof=d.get("saves_prof"), speed=d.get("speed", 30), attacks=atks, pos=pos,
                initiative_bonus=d.get("initiative_bonus"), resistances=d.get("resistances"), size=d.get("size", "Medium"),
                role=d.get("role"), notes=d.get("notes"))
    for k in ("spells", "slots", "crit_min", "spell_dc", "subclass", "species", "attacks_per_action", "skills", "wild_shape"):      # FB-76: wild_shape = forms / CR cap block
        if k in d:
            c[k] = json.loads(json.dumps(d[k]))
    c["uses"] = dict(d.get("resources", {}))
    c["source_file"] = d.get("_file")
    return c


def load_pc_file(path):
    d = dice.read_json(path)
    d["_file"] = path
    return d
