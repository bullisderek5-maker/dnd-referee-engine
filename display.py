#!/usr/bin/env python3.11
"""display.py: the ENGINE STRIP (v2.1 item G, SOP-107 section 2) and the NO-MENUS filter (item K).

strip(): 3 to 6 plain bullets per beat, separate from the story: who rolled what (d20, modifier, total), PLAYER-FACING target numbers only (never a DC, an enemy AC/HP, a mood band or a
secret), state changes, flags, XP.  Levels: full (formula + advantage reasons) / lite (default: key rolls and state) / off (no strip).
Everything is built from facts that went through redact_for_narrator, so DM-only fields can never reach it.

strip_menus(): players have their character sheets, so the engine output carries no lettered options, 'you could' lists, tactical hints or proposed next actions.
Fields in MENU_KEYS and fact types in MENU_FACTS are removed from narrator-facing output unless the caller passes --show-moves."""
import settings

MENU_KEYS = {"options", "ways", "advice", "next_step", "next_steps", "next", "suggestions", "suggested", "available_moves", "parley_options", "natural_reads", "hint", "hints", "tactical_hint"}
MENU_FACTS = {"MASTERY_OPTION", "HEW_AVAILABLE", "OPPORTUNITY_ATTACK_AVAILABLE"}


def strip_menus(obj, show=False):
    if show:
        return obj
    if isinstance(obj, list):
        return [strip_menus(x) for x in obj if not (isinstance(x, dict) and x.get("type") in MENU_FACTS)]
    if isinstance(obj, dict):
        return {k: strip_menus(v) for k, v in obj.items() if k not in MENU_KEYS}
    return obj


def _nm(names, i):
    return names.get(i, i) if i is not None else "?"


def _plus(n):
    return f"{n:+d}" if isinstance(n, int) else str(n)


def _state_word(c):
    return "dead" if c["dead"] else "down" if c["hp"] <= 0 else "bloodied" if c["hp"] <= c["max_hp"] // 2 else "wounded" if c["hp"] < c["max_hp"] else "unhurt"


IMPROV = {"src": "improv", "short": "improv", "long": "NARRATOR:improv"}


def provenance(f):
    """FB-17: where did this beat come from?  ENGINE:table / ENGINE:matrix / ENGINE:rules / NARRATOR:improv -> {src, short, long}."""
    p = f.get("prov_dm_only") or f.get("prov")
    if isinstance(p, dict) and p.get("short"):
        return p
    nat = f.get("natural")
    if nat is not None:
        return {"src": "rules", "short": f"rules d20={nat}", "long": f"ENGINE:rules d20={nat}"}
    return {"src": "rules", "short": "rules", "long": "ENGINE:rules"}


def tag_text(p, full=False):
    return "[" + (p["long"] if full else p["short"]) + "]"


def strip(command, facts, level=None, combatants=None, summary="", dice_note=None):
    """-> list of 3-6 bullet strings ([] when the level is off).  Every engine beat ends with a provenance tag (FB-17): [T7 d6=1] [mood PANIC row 3] [rules d20=14] [improv]."""
    level = settings.display_level(level)
    if level == "off":
        return []
    import game
    facts = [dict(f, __tag=provenance(f)) for f in facts if isinstance(f, dict) and not f.get("dm_only")]      # tag read BEFORE redaction (prov is DM-only in the JSON)
    facts = [f for f in game.redact_for_narrator(facts)]
    cb = combatants or {}
    names = {i: c["name"] for i, c in cb.items()}
    side = {i: c["side"] for i, c in cb.items()}
    full = level == "full"
    B = []                      # [priority, text]
    last_attack = {}

    cur = [None]
    ros = [False]               # FB-25: roster after a round start / kill / flee / surrender / join

    def add(pri, text):
        B.append([pri, text, cur[0]])
    for f in facts:
        t = f.get("type")
        cur[0] = f.get("__tag")
        if t in ("new_round", "DEAD", "FLED", "SURRENDER", "NPC_JOINED") or (t == "damage_applied" and f.get("dead")):
            ros[0] = True
        if t == "attack":
            a, tg = f.get("attacker"), f.get("target")
            nat = f.get("natural"); tot = f.get("total"); bonus = f.get("bonus")
            adv = f.get("advantage")
            body = f"{_nm(names, a)} attacks {_nm(names, tg)} with {f.get('attack')}: d20 {nat} {_plus(bonus)} = {tot}"
            if adv:
                body += " (" + ("Advantage" if adv == "adv" else "Disadvantage") + (": " + ", ".join(f.get("adv_reasons") or f.get("dis_reasons") or []) if full else "") + ")"
            if full and side.get(tg) == "party" and f.get("target_ac") is not None:
                body += f" vs AC {f['target_ac']}"
            body += " -> "
            body += "CRITICAL HIT" if f.get("crit") else "hit" if f.get("hit") else "miss"
            b = [1, body, cur[0]]; B.append(b); last_attack[tg] = b
        elif t == "damage_applied":
            tg = f.get("target")
            tot = f.get("total")
            if side.get(tg) == "party":
                txt = f"{_nm(names, tg)} takes {tot} ({f.get('hp_after')}/{cb.get(tg, {}).get('max_hp', '?')} HP)"
            else:
                st = "dead" if f.get("dead") else "bloodied" if f.get("bloodied") else "wounded"
                txt = f"{tot} damage, {_nm(names, tg)} is {st}"
            if tg in last_attack:
                last_attack[tg][1] += "; " + txt
            else:
                add(2, txt if side.get(tg) == "party" else f"{_nm(names, tg)}: {txt}")
        elif t in ("CHECK", "check"):
            who = f.get("who")
            body = f"{_nm(names, who)} {f.get('skill') or f.get('ability', '').upper()} check: d20 {f.get('natural')} {_plus((f.get('total') or 0) - (f.get('natural') or 0))} = {f.get('total')}"
            if full and f.get("advantage"):
                body += f" ({'Advantage' if f['advantage'] == 'adv' else 'Disadvantage'})"
            if f.get("success") is not None:
                body += " -> " + ("success" if f["success"] else "fail")
            add(1, body)
        elif t == "save":
            add(1, f"{_nm(names, f.get('target') or f.get('who'))} saves: {f.get('total')} -> {'success' if f.get('success') else 'fail'}" if f.get("total") is not None else "a save was rolled")
        elif t == "READ":
            add(1, f"{_nm(names, f.get('who'))} reads {f.get('name')} ({f.get('skill')}): a {f.get('result')} read")
        elif t == "SAY_GRADE":
            add(1, f"words graded: {', '.join(f.get('approach') or [])}; {f.get('skill')}; modifier {_plus(f.get('modifier') or 0)}" + (f", {'Advantage' if f.get('advantage') == 'adv' else 'Disadvantage'}" if f.get("advantage") else ""))
        elif t == "SAY_RESULT":
            add(2, f"{f.get('name')}: {f.get('outcome').replace('_', ' ')}" + (f"; {len(f['reveals'])} thing(s) revealed" if f.get("reveals") else "") + (f"; manner {f['manner_change']}" if f.get("manner_change") else ""))
        elif t == "SEARCH_RESULT":
            add(2, f"search of {f.get('target')}: {'found ' + str(len(f.get('found') or [])) + ' item(s)' if f.get('success') else 'nothing worth taking'} ({f.get('minutes')} min)")
        elif t in ("rage_started", "rage_ended", "rage_extended"):
            add(3, {"rage_started": "Rage begins", "rage_ended": "Rage ends", "rage_extended": "Rage kept alive"}[t] + f" ({_nm(names, f.get('who'))})" + (f": {f['why']}" if f.get("why") and full else ""))
        elif t == "condition_added":
            add(3, f"{_nm(names, f.get('target'))} is now {f.get('condition')}")
        elif t == "condition_removed":
            add(4, f"{_nm(names, f.get('target'))} is no longer {f.get('condition')}")
        elif t in ("stunned", "stun_resisted"):
            add(3, f"{_nm(names, f.get('target'))} " + ("is stunned until the start of the monk's next turn" if t == "stunned" else "resists the stun"))
        elif t == "deflect_attacks":
            add(2, f"{_nm(names, f.get('who'))} deflects: damage cut by {f.get('reduced_by')}")
        elif t == "hand_of_harm":
            add(2, f"Hand of Harm: {f.get('total')} necrotic")
        elif t in ("FLED", "SURRENDER"):
            add(2, f"{_nm(names, f.get('who'))} " + ("flees" if t == "FLED" else "surrenders"))
        elif t in ("OPPORTUNITY_ATTACK", "OPPORTUNITY_ATTACK_OFFER"):
            add(2, "opportunity attack by " + _nm(names, f.get("by") or ", ".join(f.get("who_may_strike") or [])) if t == "OPPORTUNITY_ATTACK" else f"{_nm(names, f.get('mover'))} is leaving reach: an opportunity attack is on offer")
        elif t == "XP":
            if f.get("awarded"):
                add(3, f"XP +{f['awarded']} ({f.get('source')}); party total {f.get('total')}")
        elif t == "CLUE":
            add(2, "clue registered" + (f" ({f.get('flag')})" if f.get("flag") else ""))
        elif t == "TIME":
            add(4, f"time: +{f.get('elapsed_s')} s ({f.get('why')}) -> {f.get('now')}")
        elif t == "DAY_ROLL":
            add(0, "DAY ROLL: " + str(f.get("announce")))
        elif t == "INTERRUPT":
            add(1, f"plan interrupted: {f.get('reason')}")
        elif t == "PLAN_STORED":
            add(4, f"plan stored: {len(f.get('beats') or [])} beat(s), none executed")
        elif t == "TARGET_DEAD":
            add(1, f"no attack: {_nm(names, f.get('target'))} is already {f.get('reason')}")
        elif t in ("NEEDS_WORDS", "NEEDS_TIER", "AMBIGUOUS_TARGET"):
            add(1, {"NEEDS_WORDS": "no roll yet: waiting for the player's words", "NEEDS_TIER": "no roll yet: difficulty tier needed", "AMBIGUOUS_TARGET": "no roll yet: which target?"}[t])
        elif t == "PROMPT":
            add(1, f.get("text", "prompt"))
        elif t == "POST_COMBAT_SCENE":
            add(1, f"fight over: {len(f.get('bodies') or [])} down, {len(f.get('prisoners') or [])} prisoner(s), {len(f.get('fled_from_sight') or [])} fled; scene paused")
        elif t == "new_round" and full:
            add(4, f"round {f.get('round')} begins")
        elif t == "moved" and full:
            add(4, f"{_nm(names, f.get('who'))} moves to {f.get('to')} ({f.get('cost_ft')} ft)")
        elif t == "QUIRK":
            add(2, f"success with a quirk: {f.get('says')}")
        elif t == "FAIL_PAD":
            add(2, ("padded fail: " if f.get("kind") == "padded" else "fail with a sting: ") + str(f.get("says")))
        elif t == "ABUSE":
            add(3, f"{f.get('name')} abuse {f.get('level')}/{f.get('cap')}" + (f": {f['says']}" if f.get("says") else ""))
        elif t == "ABUSE_DEFIANCE":
            add(1, f"{f.get('name')}: {f.get('reaction')}")
        elif t == "NPC_DECISION":
            add(1, f"{f.get('name')} {f.get('does')} ({f.get('because')})")
        elif t == "ALLY_DECISION":
            add(1, f"{f.get('name')} {f.get('does')} ({f.get('because')})")
        elif t == "NPC_OPPORTUNITY":
            add(1, f"{f.get('name')} tries to {str(f.get('move')).replace('_', ' ')}: {f.get('result')}")
        elif t == "NARRATION_TAG":
            cur[0] = f.get("prov_tag") or IMPROV
            add(2, f"narration logged ({f.get('words')} words)" + ("" if (cur[0] or {}).get("src") != "improv" else ": flavor only, no engine state touched"))
        elif t == "DEAD":
            add(2, f"{_nm(names, f.get('target'))} is dead")
        elif t == "NPC_JOINED":
            add(2, f"{f.get('name')} joins the party side ({f.get('controller')})")
        elif t == "DOWN":
            add(2, f"{_nm(names, f.get('target'))} drops to 0 HP")
        elif t == "ECONOMY":
            add(1, f"not allowed: {f.get('fact')}")
        elif t == "initiative" and full:
            add(4, f"initiative {_nm(names, f.get('who'))}: {f.get('total')}")
    B.sort(key=lambda b: b[0])
    out = [b[1] + (" " + tag_text(b[2], full) if b[2] else "") for b in B]
    if len(out) > 6:
        out = out[:5] + [f"+{len(out) - 5} more state change(s) in the log"]
    pads = [(f"beat: {summary}" if summary else f"command: {command}") + " " + tag_text({"short": "rules", "long": "ENGINE:rules"}, full), (dice_note or "dice: fair engine rolls, logged") + " " + tag_text({"short": "rules", "long": "ENGINE:rules"}, full),
            "DM-only data is not shown"]
    for p in pads:
        if len(out) >= 3:
            break
        if p not in out:
            out.append(p)
    out = out[:6]
    if ros[0] and cb:
        try:
            import roster
            m = roster.model({"combatants": cb})
            if m["opponents"]:
                out += ["ROSTER " + x for x in roster.render(m)]
        except Exception:
            pass
    return out
