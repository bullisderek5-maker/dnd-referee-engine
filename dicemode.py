#!/usr/bin/env python3.11
"""dicemode.py (FB-27, the DM 2026-11-01): DICE MODE vs NO-DICE MODE, per character.

  player : the player rolls physical dice and reports raw d20s / damage dice (how the live game ran).  The engine uses what is supplied and rolls itself when nothing is.
  engine : NO-DICE MODE.  The engine's CSPRNG (dice.Roller, OS secrets, logged and hash-chained, never biased) rolls EVERYTHING for that PC: attacks, damage, checks,
           saves, initiative, death saves, Hit Dice.  Any dice the caller still supplies for that PC are ignored (a DICE_MODE_NOTE fact says so).  The narrator never asks for rolls.

State: st['campaign']['game']['dice_mode'] = {player_name_or_id: mode}, ['dice_mode_by_id'] = {character_id: mode}, ['dice_mode_chosen'] = True once explicit.
No dice_mode in state (legacy / unit tests) = 'player' behaviour (supplied dice honoured, unsupplied dice engine-rolled, exactly as before FB-27)."""

MODES = ("player", "engine")
QUESTION = "Dice mode or no-dice mode?  (dice mode = you roll your own physical d20s and damage dice; no-dice mode = the engine rolls everything for you, fair and logged.)"
ALIASES = {"player": "player", "dice": "player", "physical": "player", "engine": "engine", "nodice": "engine", "no-dice": "engine", "no_dice": "engine", "auto": "engine"}


def norm(v):
    k = str(v).strip().lower()
    if k not in ALIASES:
        raise ValueError(f"dice mode {v!r}: use player (dice mode) or engine (no-dice mode)")
    return ALIASES[k]


def parse_pairs(s):
    """'sample_a=player,sample_c=engine' -> {sample_a: player, sample_c: engine}."""
    out = {}
    for part in (s or "").split(","):
        if part.strip():
            if "=" not in part:
                raise ValueError(f"--dice-mode wants id=player|engine pairs, got {part!r}")
            k, v = part.split("=", 1)
            out[k.strip()] = norm(v)
    return out


def resolve(dice=None, pairs=None, ids=(), players=None):
    """-> {character_id: mode} or None when nothing was chosen.  --dice sets everyone; --dice-mode id=mode overrides.  Unknown ids raise.
    With only some characters named in --dice-mode and no --dice, the choice is incomplete (returns missing ids in the second slot)."""
    players = players or {}
    base = norm(dice) if dice else None
    pr = {}
    if pairs:
        pr = parse_pairs(pairs) if isinstance(pairs, str) else {k: norm(v) for k, v in pairs.items()}
    by_name = {}
    for cid in ids:
        by_name[cid] = cid
        if players.get(cid):
            by_name[str(players[cid]).lower()] = cid
    chosen = {}
    for k, v in pr.items():
        cid = by_name.get(k) or by_name.get(k.lower())
        if cid is None:
            raise ValueError(f"--dice-mode names {k!r}, who is not in the party ({', '.join(ids)})")
        chosen[cid] = v
    if base:
        for cid in ids:
            chosen.setdefault(cid, base)
    missing = [c for c in ids if c not in chosen]
    return chosen, missing


def mode_in_game(g, cid=None, player=None):
    """The mode recorded for a character in a game dict; None when no choice is recorded (legacy behaviour)."""
    if not g:
        return None
    by_id = g.get("dice_mode_by_id") or {}
    if cid is not None and cid in by_id:
        return by_id[cid]
    dm = g.get("dice_mode") or {}
    for k in (cid, player):
        if k is not None and k in dm:
            return dm[k]
    return None


def label(g):
    """For the ENGINE strip: 'player' | 'engine' | 'mixed' | None (no choice recorded)."""
    by_id = (g or {}).get("dice_mode_by_id") or {}
    vals = set(by_id.values())
    if not vals:
        return None
    return vals.pop() if len(vals) == 1 else "mixed"


def summary_text(g):
    by_id = (g or {}).get("dice_mode_by_id") or {}
    if not by_id:
        return "dice mode: not chosen"
    return "dice mode: " + ", ".join(f"{k}={'DICE (player rolls)' if v == 'player' else 'NO-DICE (engine rolls)'}" for k, v in by_id.items())
