#!/usr/bin/env python3.11
"""roll_request.py (FB-16, the DM 2026-11-01): roll requests to players are NUMBERED, one per line, in the order the checks resolve.
Never ask for several different checks at once (the players cannot tell which number is which).  A genuine SET (attack roll plus damage, an
advantage/disadvantage pair) is ONE numbered line.  Where order matters (Perception first, Religion second) the list says so."""


def build(items, sets=None, note=None, mode="player", dice_players=None, engine_chars=None):
    """FB-27: mode 'engine' (NO-DICE MODE) prints NO roll requests: the engine rolls for every character, the narrator asks for nothing.
    mode 'mixed': the list is still printed, with a note naming who rolls (dice_players) and who the engine rolls for (engine_chars)."""
    if mode == "engine":
        return {"ok": True, "summary": "no-dice mode: the engine rolls everything for the characters; ask for NO rolls (run the check / attack / save command with no --d20)",
                "text": "", "requests": [], "ordered": False,
                "facts": [{"type": "NO_ROLL_REQUEST", "mode": "engine", "note": "the narrator never asks a player to roll in no-dice mode"}]}
    lines = []
    for it in (items or []):
        lines.append(it.strip())
    for st in (sets or []):
        parts = [p.strip() for p in st.split("|") if p.strip()]
        lines.append(" + ".join(parts) + " (roll these together as one set)")
    if len(lines) > 1 and not note:
        note = "In this order: give me the first roll, I will resolve it, then ask for the next."
    if mode == "mixed" and engine_chars:
        note = (note + " " if note else "") + f"Only {', '.join(dice_players or []) or 'the players on dice mode'} roll physical dice; the engine rolls for {', '.join(engine_chars)} (do not ask them)."
    numbered = [f"{i}. {t}" for i, t in enumerate(lines, 1)]
    text = "\n".join(numbered) + (f"\n({note})" if note and (len(lines) > 1 or mode == "mixed") else "")
    return {"ok": bool(lines), "summary": text or "no roll requested", "text": text, "requests": [{"n": i, "ask": t} for i, t in enumerate(lines, 1)],
            "facts": [], "ordered": len(lines) > 1}
