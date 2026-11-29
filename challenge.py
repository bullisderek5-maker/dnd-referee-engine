#!/usr/bin/env python3.11
"""challenge.py (A6, FB-135): the challenge ladder (challenge / order_off / detain / search) for authority NPCs that notice an intruder. OPT-IN (cfg "challenge_ladder").
extra_options(rec) -> {option: {...}} to JOIN the npc-act draw, or {}.  follow_up(pick) -> the DM-only next step."""
import common

AUTHORITY = ("guard", "knight", "veteran", "captain", "soldier", "scout")


def _cfg(key):
    try:
        import scope
        return scope.campaign_cfg(scope.active()).get(key)
    except Exception:
        return None


def enabled():
    return bool(_cfg("challenge_ladder"))


def table():
    return common.load_static("tables/challenge_ladder.json")


def extra_options(rec, noticed):
    if not noticed or not enabled() or rec.get("template") not in AUTHORITY:
        return {}
    return dict(table()["options"])


def extra_mods():
    return dict(table().get("mods", {}))


def follow_up(pick):
    o = table()["options"].get(pick)
    if not o:
        return None
    walk = bool(_cfg("challenge_walk_away"))
    if o["dialogue"]:
        return {"forces_dialogue": True, "pc_no_longer_hidden_to_this_watcher": True,
                "next": "run the beat: `check <pc> persuasion|deception|intimidation --vs <npc>`" + ("; the player may instead withdraw (cfg challenge_walk_away is on)" if walk else "; the player must answer with a roll (no free walk-away)")}
    return {"forces_dialogue": False, "next": "resolve through `security assess`/`hostile`; the watcher acts now"}
