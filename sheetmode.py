#!/usr/bin/env python3.11
"""sheetmode.py (FB-75, the DM 2026-11-04): SHEET MODE vs NO-SHEET MODE, per character, modeled on dicemode.py.

  sheet     : the DM has the character sheet in hand.  The existing no-menus rule stands: no option lists, no tactical hints.  (DEFAULT)
  no-sheet  : the DM is mobile and has no sheet, so he cannot see what the character can do.  The narration may end each beat with a SHORT tactical hint
              drawn ONLY from the character's real sheet + current state (known/prepared spells, invocations, attacks, features, class resources,
              equipment, weapon properties, speeds, slots and resources LEFT, and the live action economy).  NEVER invented.

State (campaign scope, same place as dice mode): st['campaign']['game']['sheet_mode_by_id'] = {character_id: 'sheet'|'no-sheet'}, ['sheet_mode_default'].
CLI `sheet-mode [character|all] [on|off|status]`: `on` = NO-SHEET mode active (hints shown), `off` = sheet mode.
`available_moves(char_id)` / CLI `sheet-hint <char>`: the one-line tracker + every currently legal move by Action / Bonus Action / Reaction / Movement / Free,
each tagged with the sheet field it comes from.  Pure reader: it never writes state and never rolls dice.
Hard rule: nothing is listed that is not on the sheet (the only non-sheet items are the universal 2024 actions in moves.json, tagged as such)."""
import glob, json, os, re

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
MODES = ("sheet", "no-sheet")
GROUPS = ("Action", "Bonus Action", "Reaction", "Movement", "Free")
QUESTION = "Sheet or no-sheet?  (sheet = you have the character sheet in hand, so no option hints; no-sheet = you are mobile without it, so each beat may end with a short tactical hint taken strictly from the sheet.)"
ALIASES = {"sheet": "sheet", "off": "sheet", "false": "sheet", "no": "sheet",
           "no-sheet": "no-sheet", "nosheet": "no-sheet", "no_sheet": "no-sheet", "on": "no-sheet", "true": "no-sheet", "yes": "no-sheet", "mobile": "no-sheet"}
NAME_ALIASES = {}
INCAP = {"incapacitated", "paralyzed", "stunned", "unconscious", "petrified"}
SPEED_ZERO = {"grappled", "restrained", "paralyzed", "stunned", "unconscious", "petrified"}
UNIVERSAL = ("dash", "disengage", "dodge", "help", "hide", "search", "ready", "utilize", "grapple", "shove", "unarmed_strike", "influence", "study")


def norm(v):
    k = str(v).strip().lower()
    if k not in ALIASES:
        raise ValueError(f"sheet mode {v!r}: use on (no-sheet, hints shown) or off (sheet in hand)")
    return ALIASES[k]


# ---------------------------------------------------------------- persistence (campaign scope game dict)
def mode_in_game(g, cid=None):
    g = g or {}
    by_id = g.get("sheet_mode_by_id") or {}
    if cid is not None and cid in by_id:
        return by_id[cid]
    return g.get("sheet_mode_default") or "sheet"


def label(g):
    """For the strip / JSON: 'no-sheet' | 'mixed' | None (everyone in sheet mode = nothing to show)."""
    g = g or {}
    ids = list(g.get("party") or []) or list((g.get("sheet_mode_by_id") or {}).keys())
    vals = {mode_in_game(g, i) for i in ids} or {g.get("sheet_mode_default") or "sheet"}
    if vals == {"sheet"}:
        return None
    return "no-sheet" if vals == {"no-sheet"} else "mixed"


def summary_text(g, names=None):
    g = g or {}
    ids = list(g.get("party") or [])
    names = names or {}
    per = ", ".join(f"{names.get(i, i)}={'NO-SHEET (hints on)' if mode_in_game(g, i) == 'no-sheet' else 'SHEET (no hints)'}" for i in ids)
    return f"sheet mode: table default {g.get('sheet_mode_default') or 'sheet'}" + (f"; {per}" if per else "")


def resolve_who(who, ids, creatures=None):
    """'pc' / '<companion>' / 'all' -> list of character ids (raises ValueError for strangers)."""
    w = (who or "all").strip().lower()
    if w in ("all", "everyone", "table"):
        return list(ids)
    w = NAME_ALIASES.get(w, w)
    for i in ids:
        if w == i.lower():
            return [i]
    for i in ids:
        nm = ""
        try:
            nm = str(creatures.get(i).d.get("name", "")).lower() if creatures is not None and creatures.exists(i) else ""
        except Exception:
            nm = ""
        if nm and (w == nm or w in re.findall(r"[a-z]+", nm)):
            return [i]
    raise ValueError(f"sheet-mode names {who!r}, who is not in the party ({', '.join(ids)})")


def set_mode(sess, who="all", mode=None, reason=""):
    """Switch (or, with mode=None, view) the sheet mode through a Session.  Logged like dice-mode (SESSION event + transcript strip)."""
    if mode is None:                                    # status: read-only, no state write
        st, g = sess.peek()
        ids = list((g or {}).get("party") or [])
        names = {}
        for i in ids:
            try:
                names[i] = sess.creatures.get(i).d.get("name", i).split()[0] if sess.creatures.exists(i) else i
            except Exception:
                names[i] = i
        return {"ok": True, "summary": summary_text(g, names),
                "facts": [{"type": "SHEET_MODE", "modes": {i: mode_in_game(g, i) for i in ids}, "default": (g or {}).get("sheet_mode_default") or "sheet", "chosen": bool((g or {}).get("sheet_mode_chosen"))}]
                + ([] if (g or {}).get("sheet_mode_chosen") else [{"type": "ASK_SHEET_MODE", "question": QUESTION}]),
                "question": None if (g or {}).get("sheet_mode_chosen") else QUESTION}
    with sess.mutate("sheet-mode") as st:
        g = sess.game(st)
        ids = list(g.get("party") or [])
        names = {}
        for i in ids:
            try:
                names[i] = sess.creatures.get(i).d.get("name", i).split()[0] if sess.creatures.exists(i) else i
            except Exception:
                names[i] = i
        cur = dict(g.get("sheet_mode_by_id") or {})
        m = norm(mode)
        try:
            targets = resolve_who(who, ids, sess.creatures)
        except ValueError as e:
            return {"ok": False, "summary": str(e), "facts": []}
        if (who or "all").strip().lower() in ("all", "everyone", "table"):
            g["sheet_mode_default"] = m
        new = {i: cur.get(i, g.get("sheet_mode_default") or "sheet") for i in ids}
        for i in targets:
            new[i] = m
        changes = [f"{names.get(i, i)}: {cur.get(i, 'unset')} -> {new[i]}" for i in ids if cur.get(i) != new[i]]
        g["sheet_mode_by_id"] = new
        g["sheet_mode_chosen"] = True
        sess.log("SESSION", data={"event": "SHEET_MODE", "modes": new, "default": g.get("sheet_mode_default") or "sheet", "changes": changes, "reason": reason})
        try:
            import transcript
            transcript.log_strip(sess, "sheet-mode", ["SHEET MODE CHANGE: " + ("; ".join(changes) if changes else "no change") + (f" ({reason})" if reason else "")])
        except Exception:
            pass
        return {"ok": True, "summary": summary_text(g, names) + ("" if changes else " (unchanged)"),
                "facts": [{"type": "SHEET_MODE_CHANGED", "modes": new, "changes": changes,
                           "narrator_note": "no-sheet characters: each beat may end with ONE short tactical hint from `sheet-hint <char>` (real sheet only); sheet characters: no hints, no menus"}]}


# ---------------------------------------------------------------- loading (read-only)
def _first_name(rec):
    nm = rec.get("name") or rec.get("id") or "?"
    q = re.search(r"['‘’\"]([^'\"‘’]+)['‘’\"]", nm)
    return q.group(1) if q else nm.split()[0]


def find_sheet(creature, scope_id=None):
    """The campaign-sheet JSON for a creature record (pcs/campaign_sheets/<scope>/<file>, else pcs/<file>), or None."""
    try:
        src = os.path.basename(str((creature or {}).get("source") or (creature or {}).get("module") or ""))
        cands = []
        if src:
            if scope_id:
                cands.append(os.path.join(ENGINE_DIR, "pcs", "campaign_sheets", scope_id, src))
            cands.append(os.path.join(ENGINE_DIR, "pcs", src))
        for p in cands:
            if os.path.isfile(p):
                return json.load(open(p, encoding="utf8"))
    except Exception:
        pass
    return None


def load_moves_db():
    try:
        d = json.load(open(os.path.join(ENGINE_DIR, "data", "moves.json"), encoding="utf8"))["moves"]
        return {m["id"]: m for m in (d if isinstance(d, list) else d.values())}
    except Exception:
        return {}


def load_weapons():
    try:
        return json.load(open(os.path.join(ENGINE_DIR, "data", "weapons.json"), encoding="utf8"))
    except Exception:
        return {}


def load_live(char_id):
    """(state, creature_dict, sheet_dict, scope_id) for the ACTIVE scope.  Read-only."""
    import state as S, creatures as C, scope
    st = S.Store().load()
    cs = C.CreatureStore()
    cid = char_id
    if not cs.exists(cid):
        w = NAME_ALIASES.get(str(char_id).lower(), str(char_id).lower())
        hit = [c.d["id"] for c in cs.all("pc") + cs.all("npc") if c.d["id"].lower() == w or w in re.findall(r"[a-z]+", str(c.d.get("name", "")).lower())]
        if not hit:
            raise ValueError(f"no character {char_id!r} in the active scope")
        cid = hit[0]
    cr = cs.get(cid).d
    sid = None
    try:
        sid = scope.active()
    except Exception:
        pass
    return st, cr, find_sheet(cr, sid), sid


# ---------------------------------------------------------------- the generator
def _attack_info(a):
    if isinstance(a, dict):
        dm = a["damage"][0] if a.get("damage") else {}
        return {"name": a.get("name"), "bonus": a.get("bonus"), "dice": dm.get("dice"), "dtype": dm.get("type"),
                "kind": a.get("attack_kind") or ("melee" if a.get("reach") else "ranged"), "reach": a.get("reach"), "range": a.get("range")}
    p = [x.strip() for x in str(a).split("|")]
    bonus = int(re.sub(r"[^\d+-]", "", p[1]) or 0) if len(p) > 1 else None
    dd = (p[2] if len(p) > 2 else "").split(" ", 1)
    kind = p[3] if len(p) > 3 else "melee"
    rng = [int(x) for x in p[4].split("/")] if len(p) > 4 and re.match(r"^\d+/\d+$", p[4]) else None
    return {"name": p[0], "bonus": bonus, "dice": dd[0] or None, "dtype": dd[1] if len(dd) > 1 else None, "kind": kind, "reach": 5 if "melee" in kind else None, "range": rng}


def _cast_time(sp):
    c = str(sp.get("casting") or "").lower()
    if "reaction" in c:
        return "Reaction"
    if "bonus" in c:
        return "Bonus Action"
    if "action" in c:
        return "Action"
    head = str(sp.get("text") or "").lower().lstrip()[:30]
    if head.startswith("bonus action"):
        return "Bonus Action"
    if head.startswith("reaction"):
        return "Reaction"
    return "Action"


def _spell_detail(sp):
    t = sp.get("type")
    if t == "attack":
        return f"spell attack +{sp.get('bonus')}, {sp.get('damage')}, {sp.get('range')} ft"
    if t == "save":
        return f"{str(sp.get('ability', '')).upper()} save DC {sp.get('dc')}, {sp.get('damage')} {sp.get('damage_type') or ''}".strip() + (f", {sp.get('range')} ft" if sp.get("range") else "")
    if t == "heal":
        return f"heals {sp.get('dice')}, {sp.get('range')} ft"
    txt = re.sub(r"\s*\[[^\]]*\]\s*", " ", str(sp.get("text") or "")).strip()
    return (txt[:90] + "...") if len(txt) > 90 else txt


def _invocations(sheet):
    m = re.search(r"Invocations \(\d+\):\s*([^.]+)\.", str((sheet or {}).get("build_notes") or ""))
    return [x.strip() for x in m.group(1).split(",")] if m else []


def _slot_state(slots, slots_max):
    return {int(k): (int(v), int((slots_max or {}).get(k, v))) for k, v in (slots or {}).items()}


def _lowest_slot(sl, need):
    for lv in sorted(sl):
        if lv >= need and sl[lv][0] > 0:
            return lv
    return None


def _ord(n):
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, f"{n}th")


def available_moves(char_id, st=None, creature=None, sheet=None, moves_db=None, weapons=None, scope_id=None):
    """The tracker + every currently legal move for one character.  With no st/creature it reads the ACTIVE scope read-only.
    -> {id, name, mode, in_combat, tracker, legal_moves: {group: [{move, detail, source}]}, rules: [...], text: [...]}"""
    if st is None or creature is None:
        st, cr, sh, sid = load_live(char_id)
        creature = creature or cr
        sheet = sheet if sheet is not None else sh
        scope_id = scope_id or sid
    if sheet is None:
        sheet = find_sheet(creature, scope_id)
    sheet = sheet or {}
    moves_db = moves_db if moves_db is not None else load_moves_db()
    weapons = weapons if weapons is not None else load_weapons()
    cid = creature.get("id", char_id)
    name = _first_name(creature)
    g = ((st or {}).get("campaign") or {}).get("game") or {}
    enc = (st or {}).get("encounter") or {}
    comb = (enc.get("combatants") or {}).get(cid) if enc.get("active") else None
    in_combat = comb is not None
    stats = creature.get("stats") or {}
    G = {k: [] for k in GROUPS}
    rules = []

    # ---- live numbers: the combatant when fighting, else the creature record
    slots = comb.get("slots") if in_combat and comb.get("slots") is not None else creature.get("slots")
    sl = _slot_state(slots, creature.get("slots_max") or creature.get("slots"))
    res_def = creature.get("resources") or {}
    uses = comb.get("uses") if in_combat else None

    def res_left(rname):
        r = res_def.get(rname)
        mx = int(r.get("max", 0)) if isinstance(r, dict) else int(r or 0)
        if uses is not None and rname in uses:
            return int(uses[rname]), mx or int(uses[rname])
        return (int(r.get("cur", mx)) if isinstance(r, dict) else mx), mx

    if in_combat:
        conds = set(comb.get("conditions") or {})
        hp = comb.get("hp")
    else:
        conds = {c if isinstance(c, str) else c.get("name", "") for c in (creature.get("conditions") or [])}
        hp = (stats.get("hp") or {}).get("current")
    down = hp is not None and hp <= 0
    incap = bool(conds & INCAP) or down
    speeds = dict((comb or {}).get("speed") or stats.get("speed") or {"walk": 30})
    for k, v in (sheet.get("speeds") or {}).items():
        speeds.setdefault(k, v)
    econ = (comb or {}).get("econ") or {}
    action_used = bool((comb or {}).get("action_used"))
    bonus_used = bool((comb or {}).get("bonus_used"))
    react_used = bool((comb or {}).get("reaction_used"))
    conc = (comb or {}).get("concentrating")

    # ---- movement
    walk = int(speeds.get("walk", 30))
    exh = 0
    if in_combat and isinstance(comb.get("conditions"), dict):
        exh = (comb["conditions"].get("exhaustion") or {}).get("level", 0)
    base = max(0, walk - 5 * exh - int(comb.get("speed_penalty", 0))) if in_combat else walk
    if conds & SPEED_ZERO:
        base = 0
    mult = 2 if (comb or {}).get("dashed") else 1
    stand = base // 2 if "prone" in conds and not down else 0
    left = max(0, base * mult + int(comb.get("extra_move_ft", 0)) - int(comb.get("moved_ft", 0)) - stand) if in_combat else base
    if not incap and left > 0:
        G["Movement"].append({"move": f"Move up to {left} ft", "detail": f"walk {base} ft/turn" + (", Dashed" if mult == 2 else ""), "source": "stats.speed.walk"})
        for k, v in speeds.items():
            if k != "walk" and int(v) > 0:
                G["Movement"].append({"move": f"{k.title()} up to {min(int(v), left)} ft", "detail": f"{k} speed {v}", "source": f"sheet.speeds.{k}"})
        if stand:
            G["Movement"].append({"move": "Stand up from prone", "detail": f"costs {stand} ft", "source": "condition: prone"})

    # ---- attacks, spells
    attacks = [_attack_info(a) for a in (creature.get("attacks") or sheet.get("attacks") or [])]

    def props(n):
        n = str(n).lower()
        cands = [x.strip() for x in re.findall(r"\(([^)]*)\)", n)] + [n.split(" (")[0].strip()]
        w = next((w for c in cands for w in weapons.values() if str(w.get("name", "")).lower() == c), None)
        return [p.split(" (")[0] for p in (w or {}).get("properties", [])]

    per_action = int(creature.get("attacks_per_action") or stats.get("attacks_per_action") or sheet.get("attacks_per_action") or 1)
    spells = dict(creature.get("spells") or {})
    for k, v in (sheet.get("spells") or {}).items():
        spells.setdefault(k, v)
    invs = _invocations(sheet)
    invoc_text = " ".join(invs).lower()

    def spell_entry(nm, sp):
        need = int(sp.get("slot") or 0)
        if need == 0:
            cost = "cantrip / no slot"
        else:
            lv = _lowest_slot(sl, need)
            if lv is None:
                return None
            cost = f"{_ord(lv)}-level slot, {sl[lv][0]}/{sl[lv][1]} left"
        extra = f"; ends your Concentration on {conc}" if conc and sp.get("concentration") else ""
        return {"move": f"Cast {nm}", "detail": f"{_spell_detail(sp)} ({cost}){extra}", "source": f"spells[{nm}]"}

    # ---- Action / Bonus Action / Reaction / Free
    if in_combat and incap:
        if down and not comb.get("dead") and not comb.get("stable"):
            G["Free"].append({"move": "Death saving throw (start of your turn)", "detail": "0 HP", "source": "combatant.death_saves"})
    else:
        if not action_used:
            for a in attacks:
                rng = f"range {a['range'][0]}/{a['range'][1]} ft" if a.get("range") else ""
                reach = f"reach {a['reach']} ft" if a.get("reach") else ""
                pr = "/".join(props(a["name"]))
                bits = [b for b in (reach, rng, pr) if b]
                G["Action"].append({"move": f"Attack: {a['name']}", "detail": f"+{a['bonus']} {a['dice']} {a['dtype'] or ''}".strip() + (", " + ", ".join(bits) if bits else "")
                                    + (f"; {per_action} attacks per Attack action" if per_action > 1 else ""), "source": f"attacks[{a['name']}]"})
            for nm, sp in spells.items():
                if _cast_time(sp) != "Action":
                    continue
                e = spell_entry(nm, sp)
                if not e:
                    continue
                if nm == "Mage Armor" and "armor of shadows" in invoc_text:
                    if (comb or {}).get("ac", 0) >= 15:
                        continue
                    e["detail"] = "2024: takes an ACTION (not a Bonus Action); Armor of Shadows = no slot, 8 hours, AC 15 while unarmored"
                    e["source"] = "spells[Mage Armor] via invocation Armor of Shadows"
                G["Action"].append(e)
            for mid in UNIVERSAL:
                mv = moves_db.get(mid)
                if mv and str(mv.get("action_type")) == "Action":
                    G["Action"].append({"move": mv["name"], "detail": "universal 2024 action", "source": f"moves.json[{mid}]"})
        if not bonus_used:
            bonus_spell = False
            for nm, sp in spells.items():
                if _cast_time(sp) == "Bonus Action":
                    e = spell_entry(nm, sp)
                    if e:
                        G["Bonus Action"].append(e)
                        bonus_spell = True
            if "wild_shape" in (creature.get("features") or []) or creature.get("wild_shape"):
                cur, mx = res_left("Wild Shape")
                ws = creature.get("wild_shape") or sheet.get("wild_shape") or {}
                if cur > 0:
                    forms = ", ".join(f["name"] for f in ws.get("forms", [])) or "known forms"
                    G["Bonus Action"].append({"move": "Wild Shape", "detail": f"{cur}/{mx} uses left; forms: {forms}; {ws.get('temp_hp_on_shift', 'some')} temp HP on shifting; no spellcasting while shifted",
                                              "source": "creature.wild_shape / resources[Wild Shape]"})
            if econ.get("attack_action") and econ.get("light_used"):
                lights = [a["name"] for a in attacks if "Light" in props(a["name"]) and "melee" in str(a["kind"])]
                if lights:
                    G["Bonus Action"].append({"move": "Off-hand attack (Light weapon, no ability modifier to damage)", "detail": "with a different Light weapon: " + ", ".join(lights),
                                              "source": "attacks (weapon property Light) + moves.json[two_weapon]"})
            if bonus_spell and in_combat:
                rules.append("2024: after casting a spell with a Bonus Action, the only other spell you can cast this turn is a cantrip with a 1-action casting time.")
        if not react_used:
            for nm, sp in spells.items():
                if _cast_time(sp) == "Reaction":
                    e = spell_entry(nm, sp)
                    if e:
                        e["detail"] = str(sp.get("text") or "")[:100] + " | " + e["detail"]
                        G["Reaction"].append(e)
            reach_atk = [a["name"] for a in attacks if a.get("reach")]
            if reach_atk:
                G["Reaction"].append({"move": "Opportunity Attack", "detail": "when a hostile you can see leaves your reach: one melee attack with " + ", ".join(reach_atk),
                                      "source": "attacks[reach] + moves.json[opportunity_attack]"})
        G["Free"].append({"move": "Interact with one object (draw or stow a weapon, open a door, pick something up)", "detail": "one per turn; drawing a weapon can be part of the Attack action",
                          "source": "moves.json[utilize]; weapons " + ", ".join(a["name"] for a in attacks[:4])})
        G["Free"].append({"move": "Speak a few words / brief gesture", "detail": "no cost", "source": "2024 rules"})

    if any(m["move"] == "Cast Hellish Rebuke" for m in G["Reaction"]) or "Hellish Rebuke" in spells:
        rules.append("2024: Hellish Rebuke is a REACTION (when a creature you can see within 60 ft damages you), not an action.")
    if "Mage Armor" in spells and "armor of shadows" in invoc_text:
        rules.append("2024: Mage Armor (including via Armor of Shadows) takes an ACTION to cast, never a Bonus Action.")

    # ---- out of combat: the broad categories the sheet supports
    categories = {}
    if not in_combat:
        sk = stats.get("skills") or {}
        categories["Checks"] = [f"{s.replace('_', ' ').title()} {sk[s]:+d}" for s in (sheet.get("skills_prof") or []) if s in sk] or ["ability checks (see sheet skills)"]
        categories["Spells"] = [f"{nm} ({_ord(int(sp.get('slot')))}-level)" if sp.get("slot") else f"{nm} (cantrip / no slot)" for nm, sp in spells.items()]
        categories["Attacks"] = [a["name"] for a in attacks]
        categories["Resources"] = [f"{rn} {res_left(rn)[0]}/{res_left(rn)[1]}" for rn in res_def]
        if invs:
            categories["Invocations"] = invs

    # ---- tracker
    def names(gname):
        out = []
        for m in G[gname]:
            n = m["move"].replace("Cast ", "")
            if n not in out:
                out.append(n)
        return out

    def react_txt(n):
        sp = spells.get(n)
        if sp and int(sp.get("slot") or 0) > 0:
            lv = _lowest_slot(sl, int(sp["slot"]))
            if lv:
                return f"{n} (slot {sl[lv][0]}/{sl[lv][1]})"
        return n

    slot_txt = "slots " + " ".join(f"{_ord(lv)} {c}/{m}" for lv, (c, m) in sorted(sl.items())) if sl else ""
    if in_combat:
        parts = ["cannot move" if incap or base == 0 else f"move {left} ft left",
                 "action used" if action_used else ("no action" if incap else "action ready"),
                 "bonus used" if bonus_used else "bonus: " + (", ".join(names("Bonus Action")) or "none"),
                 "reaction used" if react_used else "reaction: " + (", ".join(react_txt(n) for n in names("Reaction")) or "none")]
        if conc:
            parts.append(f"concentrating: {conc}")
        if conds:
            parts.append("conditions: " + ", ".join(sorted(conds)))
        if slot_txt:
            parts.append(slot_txt)
    else:
        parts = ["out of combat"] + ([slot_txt] if slot_txt else [])
    tracker = f"{name}: " + " | ".join(parts)

    res = {"id": cid, "name": creature.get("name"), "mode": mode_in_game(g, cid), "in_combat": in_combat, "tracker": tracker,
           "legal_moves": {k: G[k] for k in GROUPS} if in_combat else {}, "rules": rules}
    if not in_combat:
        res["categories"] = categories
    res["text"] = render(res)
    return res


def render(res):
    lines = [res["tracker"]]
    if res.get("in_combat"):
        for gname in GROUPS:
            items = res["legal_moves"].get(gname) or []
            if not items:
                lines.append(f"{gname}: none")
                continue
            lines.append(f"{gname}:")
            for m in items:
                lines.append(f"  - {m['move']}" + (f" ({m['detail']})" if m.get("detail") else "") + f"  [{m['source']}]")
    else:
        for k, v in (res.get("categories") or {}).items():
            lines.append(f"{k}: " + ("; ".join(v) if v else "none"))
    for r in res.get("rules") or []:
        lines.append("Rule: " + r)
    return lines


# ---------------------------------------------------------------- strip hook (display)
def strip_tracker(st):
    """The one-line tracker for the ACTIVE player character when that character is in NO-SHEET mode and a fight is running; else None.  Never raises."""
    try:
        g = ((st or {}).get("campaign") or {}).get("game") or {}
        if label(g) is None:
            return None
        enc = (st or {}).get("encounter") or {}
        if not enc.get("active"):
            return None
        order = enc.get("order") or []
        cur = order[enc.get("turn_index", 0) % len(order)] if order else None
        party = list(g.get("party") or [])
        combs = enc.get("combatants") or {}
        cid = cur if cur in party and mode_in_game(g, cur) == "no-sheet" else next((i for i in party if mode_in_game(g, i) == "no-sheet" and i in combs), None)
        if cid is None:
            return None
        import creatures as C
        return available_moves(cid, st=st, creature=C.CreatureStore().get(cid).d)["tracker"]
    except Exception:
        return None
