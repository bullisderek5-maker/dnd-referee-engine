#!/usr/bin/env python3.11
"""beats.py: BEAT GATING and the stored PLAN (v2.1 item A, SOP-107 section 3).

The player's words are INTENT, not a script.  `turn` resolves exactly ONE beat and returns control.  A multi-step statement ("tie up the prisoners, loot the
bodies, regroup, then talk to the captive") is split into beats and STORED as a plan -- never auto-executed.  `plan-next --confirm` executes only the next beat,
after the player agreed.  Any failed check, enemy action, trigger, or scene change auto-cancels what is left of the plan and returns an INTERRUPT fact.
Nothing in this module rolls dice, advances time, awards clues or resolves loot/social checks: parsing and storing a plan has NO side effects on the world.
"""
import re, time
import intent

SPLIT = re.compile(r"\s*(?:;|\n|\|| \.\.\. |\.\s+(?=[A-Za-z])|,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+then\s+|\s+then\s+|\s+after that\s+|\s+afterwards?\s+)\s*", re.I)
INTERRUPT_COMMANDS = ("enemy-turn", "initiative", "scene", "checkpoint", "noise", "wander", "new-encounter", "pack-spawn", "enter-area", "pack-enter")
SCENE_FACTS = {"SCENE", "PIVOT", "FIGHT_STARTS", "WANDER", "CHECKPOINT", "SCHEDULED_EVENT", "ALERT_THRESHOLD", "TRIGGER_FIRED", "ENEMY_PLAN", "ENCOUNTER_OVER", "spawned"}


def split_beats(text):
    """Split free text into beats.  Quoted speech is never split."""
    quotes = []

    def stash(m):
        quotes.append(m.group(0))
        return f"\u0001{len(quotes) - 1}\u0001"
    t = re.sub(r"[\"“][^\"”]*[\"”]", stash, text or "")
    parts = [p.strip(" .") for p in SPLIT.split(t)]
    out = []
    for p in parts:
        p = re.sub(r"\u0001(\d+)\u0001", lambda m: quotes[int(m.group(1))], p)
        if len(p.strip()) >= 3:
            out.append(p.strip())
    return out or ([text.strip()] if (text or "").strip() else [])


def _hint(text, actor, ctx):
    p = intent.parse(text, actor, ctx)
    top = p["candidates"][0] if p["candidates"] else None
    return {"move": top["move"] if top else None, "confidence": top["confidence"] if top else 0, "target": (top or {}).get("params", {}).get("target"), "roleplay_only": p["roleplay_only"]}


def new_plan(text, actor, beats, ctx_for_hint):
    return {"actor": actor, "text": text, "status": "stored", "cursor": 0, "created": int(time.time()),
            "beats": [{"i": i, "text": b, "hint": _hint(b, actor, ctx_for_hint), "state": "pending"} for i, b in enumerate(beats)]}


def view(plan):
    if not plan:
        return None
    return {"actor": plan["actor"], "status": plan["status"], "cursor": plan["cursor"], "cancelled_reason": plan.get("cancelled_reason"),
            "beats": [{"i": b["i"], "text": b["text"], "likely_move": b["hint"]["move"], "state": b["state"]} for b in plan["beats"]]}


def pending(plan):
    return bool(plan and plan.get("status") == "stored" and plan["cursor"] < len(plan["beats"]))


def cancel(g, reason):
    """Cancel the rest of the stored plan (if any) and return an INTERRUPT fact (or None when there is nothing to cancel)."""
    plan = g.get("plan")
    if not pending(plan):
        return None
    left = [b["text"] for b in plan["beats"][plan["cursor"]:]]
    for b in plan["beats"][plan["cursor"]:]:
        b["state"] = "cancelled"
    plan["status"] = "cancelled"; plan["cancelled_reason"] = reason
    return {"type": "INTERRUPT", "reason": reason, "cancelled_beats": left,
            "note": "the rest of the plan is cancelled; pivot to what the world does next, then ask the player what they do"}


def interrupt_reason(res_ok, success, facts, triggers=()):
    """Why this beat's outcome should cancel the remaining plan (None = keep going)."""
    if any(f.get("type") in ("NEEDS_TIER", "NEEDS_TARGET", "AMBIGUOUS_TARGET", "NEEDS_WORDS", "LADDER_REFUSED", "NEEDS_DM_RULING") for f in facts):
        return None                      # the engine is only waiting for input: the plan is not broken
    if res_ok is False:
        return "the beat could not be done as planned"
    if success is False:
        return "a check failed"
    if any(t.get("outcome") == "fired" for t in triggers):
        return "a trigger fired"
    for f in facts:
        ty = f.get("type")
        if ty in SCENE_FACTS:
            return f"the situation changed ({ty})"
        if ty in ("attack", "damage_applied") and f.get("source") not in (None, ""):
            pass
    return None


def interrupt_from_cli(store, command, facts):
    """Used by cli.emit for commands that mean the world acted (enemy turns, new combat, scene change): cancels a stored plan, returns the INTERRUPT fact."""
    if command not in INTERRUPT_COMMANDS:
        return None
    st = store.load()
    g = (st.get("campaign") or {}).get("game") or {}
    if not pending(g.get("plan")):
        return None
    if command == "enemy-turn" and not any(f.get("type") in ("attack", "damage_applied", "moved", "OPPORTUNITY_ATTACK", "SURRENDER", "FLED", "dodge", "hold", "turn_skipped") for f in facts):
        return None
    with store.mutate() as s2:
        g2 = s2["campaign"]["game"]
        f = cancel(g2, f"{command}: the world acted")
    return f
