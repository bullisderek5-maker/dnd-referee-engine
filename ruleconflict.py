#!/usr/bin/env python3.11
"""ruleconflict.py -- FB-21 RULE-CONFLICT COIN FLIP.
the DM plays a very wide rule scope, so conflicting editions are not blocked: a topic set to 'coin' gets ONE logged fair coin flip (d2,
dice service) for ONE action; the winner applies to that action only and is never stored. Clear rules are never flipped.
Setting per topic: table setting rule_<id> (or the topic's own 'setting', e.g. rage_version) = fixed (default) | a | b | coin."""
import json, os
import common, settings

TABLE = "rule_conflicts.json"


def table():
    with open(common.static_path(os.path.join("tables", TABLE)), encoding="utf8") as f:
        return json.load(f)["topics"]


def find(topic):
    t = str(topic).lower().replace(" ", "_")
    for e in table():
        if e["id"] == t or e["topic"].lower() == str(topic).lower():
            return e
    raise KeyError(f"unknown rule-conflict topic {topic!r}; known: {[e['id'] for e in table()]}")


def mode_for(entry):
    """The explicit table setting stays authoritative: coin only if the topic is set to 'coin'."""
    key = entry.get("setting") or f"rule_{entry['id']}"
    try:
        return settings.get(key)
    except KeyError:
        return "fixed"


def resolve(roller, topic, who="rule-coin", pick=None, force_coin=False):
    """-> {topic, winner: 'a'|'b', option, mode, flipped, tag, fact}. pick='a'|'b' overrides (logged, no flip). force_coin flips regardless of setting
    (used by the `rule-coin` command). Otherwise: mode 'a'/'b' pins; 'coin' flips; 'fixed'/other returns winner None (engine's built-in reading)."""
    e = find(topic)
    mode = mode_for(e)
    flipped = False
    if pick in ("a", "b"):
        win, how = pick, "override"
    elif force_coin or mode == "coin":
        r = roller.roll("1d2", who=who, context=f"rule-coin: {e['topic']} (a={e['option_a'][:40]} | b={e['option_b'][:40]})")
        win, how, flipped = ("a" if r["total"] == 1 else "b"), "coin", True
    elif mode in ("a", "b"):
        win, how = mode, "setting"
    else:
        return {"topic": e["id"], "winner": None, "option": None, "mode": mode, "flipped": False, "tag": None, "fact": None}
    opt = e["option_" + win]
    heads = "heads" if win == "a" else "tails"
    tag = f"[rule-coin: {e['topic']} {heads}]" if how == "coin" else f"[rule-pick: {e['topic']} {win}]"
    fact = {"type": "RULE_COIN", "topic": e["id"], "winner": win, "option": opt, "how": how, "applies_to": e["applies_to"], "tag": tag,
            "scope": "this single action only; never stored"}
    return {"topic": e["id"], "winner": win, "option": opt, "mode": mode, "flipped": flipped, "tag": tag, "fact": fact}
