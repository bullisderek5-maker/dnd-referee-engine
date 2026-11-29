#!/usr/bin/env python3.11
"""intent.py: the INTENT FILTER.  Free text in -> RANKED CANDIDATE MOVES out (move id, confidence, missing parameters, evidence, action tags).

Not an LLM: a lexicon (data/intent_lexicon.json: phrases + regexes mapped to moves in moves.json) plus parameter extraction (target, weapon, spell)
against a context of creatures present.  Claude reads the candidates, confirms or disambiguates with the player ("yep, that is a Persuasion check"),
and then calls the engine with the CONFIRMED move.  Every parse is logged (INPUT + PARSE events) by the caller.
"""
import json, os, re
import common, moves

_C = {"mt": None, "d": None}


def lexicon():
    p = common.static_path("intent_lexicon.json")
    mt = os.path.getmtime(p)
    if _C["mt"] != mt:
        _C["d"], _C["mt"] = json.load(open(p, encoding="utf8")), mt
    return _C["d"]


def norm(text):
    return re.sub(r"\s+", " ", text.lower().replace("’", "'")).strip()


def tag_text(text, move_ids=()):
    """Auto-tag the player's action (threat, theft, flattery, violence, stealth, noise, magic, bribery, ...)."""
    t = " " + norm(text) + " "
    tags = []
    for tag, words in lexicon()["tags"].items():
        if any(w in t for w in words):
            tags.append(tag)
    implied = {"intimidation": "threat", "sleight_of_hand": "theft", "stealth": "stealth", "hide": "stealth", "attack": "violence", "rage": "violence", "grapple": "violence",
               "shove": "violence", "faerie_fire": "magic", "enlarge_reduce": "magic", "thaumaturgy": "magic", "fire_bolt": "magic", "deception": "deception", "persuasion": "social",
               "performance": "social", "athletics": "noise"}
    for m in move_ids:
        if m in implied and implied[m] not in tags:
            tags.append(implied[m])
    return tags


def _score_rule(rule, t):
    ev = []
    hit = 0.0
    for ph in rule.get("any", []):
        if re.search(r"(?<![a-z])" + re.escape(ph) + r"(?![a-z])", t):
            ev.append(ph); hit = max(hit, rule["weight"])
    for rx in rule.get("regex", []):
        m = re.search(rx, t)
        if m:
            ev.append(m.group(0).strip()); hit = max(hit, rule["weight"])
    if len(ev) > 1:
        hit = min(0.99, hit + 0.04 * (len(ev) - 1))
    return hit, ev


def find_targets(text, context):
    """Resolve 'the guard', 'Marta', 'Bandit 3', 'him' against creatures present.  v2.1: EXACT ids / full names win (bandit_3 is never confused with bandit_captain_1);
    otherwise the best word-overlap wins; a tie is returned as several candidates so the caller can ASK."""
    t = norm(text)
    cs = context.get("creatures", [])

    def has(form):
        return re.search(r"(?<![a-z0-9_])" + re.escape(form) + r"(?![a-z0-9_])", t) is not None
    exact = []
    for c in cs:
        forms = {c["id"].lower(), c["id"].lower().replace("_", " "), c["name"].lower()}
        if any(has(f) for f in forms):
            exact.append(c)
    if exact:
        return exact
    nums = set(re.findall(r"(?<![a-z0-9_])(\d+)(?![a-z0-9_])", t))
    scored = []
    for c in cs:
        nm = c["name"].lower()
        words = [w for w in re.split(r"[\s_-]+", nm) if len(w) > 2 and w not in ("the", "and") and not w.isdigit()]
        cnum = re.findall(r"\d+", nm)
        if nums and cnum and not (set(cnum) & nums):
            continue
        n = sum(1 for w in words if re.search(r"\b" + re.escape(w) + r"s?\b", t))
        if n:
            scored.append((n, c))
    if not scored:
        return []
    best = max(n for n, _ in scored)
    return [c for n, c in scored if n == best]


def find_weapon(text, actor_attacks=()):
    t = norm(text)
    for a in actor_attacks:
        if a.lower() in t:
            return a
    for wid, w in moves.weapons().items():
        if w["name"].lower() in t:
            return w["name"]
    return None


def find_spell(text, known=()):
    t = norm(text)
    lex = lexicon()["known_spells"]
    for nm in sorted(lex, key=len, reverse=True):
        if nm in t:
            return nm, lex[nm]
    for k in known:
        if k.lower() in t:
            return k.lower(), None
    m = re.search(r"\b(?:cast|use) (?:the )?([a-z' /]+?)(?: on| at| against|$|\.|,)", t)
    if m:
        return m.group(1).strip(), None
    return None, None


def parse(text, actor=None, context=None, top=6):
    """-> {text, actor, candidates:[{move,name,confidence,missing,params,evidence,tags,kind,action_type}], tags, roleplay_only, ambiguous_targets}"""
    context = context or {}
    t = " " + norm(text) + " "
    cands = {}
    for rule in lexicon()["rules"]:
        w, ev = _score_rule(rule, t)
        if not w:
            continue
        mid = rule["move"]
        if not moves.exists(mid):
            continue
        cur = cands.get(mid)
        if not cur or w > cur["confidence"]:
            cands[mid] = {"move": mid, "confidence": round(w, 3), "evidence": ev, "requires": rule.get("requires", []), "tags": list(rule.get("tags", []))}
        else:
            cur["evidence"] += [e for e in ev if e not in cur["evidence"]]
    targets = find_targets(text, context)
    weapon = find_weapon(text, context.get("attacks", []))
    spell_text, spell_move = find_spell(text, context.get("spells", []))
    pron = re.search(r"\b(him|her|them|it)\b", t)
    params = {"target": None, "weapon": weapon, "spell": spell_text}
    amb = []
    if len(targets) == 1:
        params["target"] = targets[0]["id"]
    elif len(targets) > 1:
        params["target"] = None; amb = [x["id"] for x in targets]          # v2.1: ambiguous -> ask, never guess
    elif pron and context.get("last_target"):
        params["target"] = context["last_target"]
    if weapon and "attack" in cands and moves.exists("weapon_" + common.slug(weapon)):
        cands["attack"]["confidence"] = min(0.99, cands["attack"]["confidence"] + 0.05)
    if spell_move and spell_move in cands:
        cands[spell_move]["confidence"] = min(0.99, cands[spell_move]["confidence"] + 0.02)
    if spell_text and spell_move and spell_move not in cands:
        cands[spell_move] = {"move": spell_move, "confidence": 0.9, "evidence": [spell_text], "requires": ["target"], "tags": ["magic"]}
    if "magic" in cands and spell_move:
        cands.pop("magic", None)
    # a specific skill beats the generic 'search' / 'influence' fallbacks when both match
    for generic, specific in (("search", "investigation"), ("influence", "persuasion")):
        if generic in cands and specific in cands:
            cands[generic]["confidence"] = round(cands[generic]["confidence"] * 0.6, 3)
    out = []
    for mid, c in cands.items():
        mv = moves.get(mid)
        missing = []
        for req in c["requires"]:
            if req == "target" and not params["target"]:
                missing.append("target")
            if req == "spell" and not params["spell"]:
                missing.append("spell")
            if req == "weapon" and not params["weapon"]:
                missing.append("weapon")
        out.append({"move": mid, "name": mv["name"], "kind": mv["kind"], "action_type": mv["action_type"], "confidence": round(c["confidence"], 3), "missing": missing,
                    "params": {k: v for k, v in params.items() if v}, "evidence": c["evidence"], "tags": c["tags"], "needs_roll": mv["kind"] in ("skill_check", "weapon_attack", "spell", "cantrip", "action")})
    out.sort(key=lambda c: -c["confidence"])
    tags = tag_text(text, [c["move"] for c in out[:2]])
    return {"text": text, "actor": actor, "candidates": out[:top], "tags": tags, "roleplay_only": not out, "ambiguous_targets": amb,
            "advice": ("no rule trigger: pure roleplay unless the player confirms a move" if not out else
                       "confirm the top candidate with the player (or pick another), then call `turn --move <id>`" if out[0]["confidence"] < 0.9 or out[0]["missing"] else
                       "top candidate is clear: confirm in one line and call `turn --move <id>`")}
