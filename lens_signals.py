#!/usr/bin/env python3.11
"""lens_signals.py (DM Engine #8, the Curious Director; GENERAL, every campaign): the LIVE SENSORS.  Pure functions, no state, no dice.

classify(text, names=())  -> one player action/turn tagged: word count, topic hits (combat, combat_math, social, exploration, story, lore,
                             romance, utility, building, meta_engine), the dominant PILLAR (combat | social | exploration | meta), the
                             question type (what_if | how_strong | None), excitement / boredom / skip-or-rest / engine-wait markers, and
                             the other characters the player DIRECTED ("<companion>, go scout..."): the "uses other characters' abilities" signal.
ledger(turns)            -> aggregate shares over a list of classified turns (pillar mix, non-combat share, direction share, mean words,
                             excitement and boredom rates).
ingame_turns(sid)        -> the player turns the campaign's own event log recorded (TRANSCRIPT by=player), oldest first, read-only.
Lexicon: data/tables/lens_lexicon.json (general)."""
import json, os, re, statistics

import curious_profile as CP

_RX = {}


def lexicon():
    return CP.table("lens_lexicon.json")


def _rx(words):
    key = tuple(words)
    if key not in _RX:
        alts = sorted({re.escape(w.lower()) for w in words}, key=len, reverse=True)
        _RX[key] = re.compile(r"(?<![\w'])(?:" + "|".join(alts) + r")(?![\w'])", re.I) if alts else None
    return _RX[key]


def hits(text, words):
    r = _rx(words)
    return len(r.findall(text)) if r else 0


def words(text):
    return len((text or "").split())


GAME_PILLARS = ("combat", "social", "exploration")


def classify(text, names=()):
    """-> {wc, topics, pillars, pillar, question, excite, bored, skip_rest, engine_wait, directs}."""
    t = (text or "").replace("’", "'")
    lx = lexicon()
    topics = {k: hits(t, v) for k, v in lx["topics"].items()}
    topics = {k: v for k, v in topics.items() if v}
    pillars = {}
    for k, v in topics.items():
        p = lx["topic_pillar"].get(k)
        if p:
            pillars[p] = pillars.get(p, 0) + v
    game = {p: pillars.get(p, 0) for p in GAME_PILLARS}
    if pillars.get("meta", 0) > max(game.values()) * 1.5 and pillars.get("meta", 0) >= 2:
        pillar = "meta"
    elif max(game.values()) > 0:
        pillar = max(GAME_PILLARS, key=lambda p: (game[p], -GAME_PILLARS.index(p)))
    else:
        pillar = "meta" if pillars.get("meta") else None
    q = None
    for qt, ws in lx["question_types"].items():
        if hits(t, ws):
            q = qt
            break
    return {"wc": words(t), "topics": topics, "pillars": pillars, "pillar": pillar, "question": q,
            "excite": hits(t, lx["excitement"]) + (1 if t.count("!") >= 2 else 0), "bored": hits(t, lx["boredom"]),
            "skip_rest": hits(t, lx["skip_rest"]), "engine_wait": hits(t, lx["engine_wait"]), "directs": directs(t, names)}


def directs(text, names):
    """Names of OTHER characters the player tells to act: '<name>, go ...', 'tell <name> to ...', '<name>, find the bird', 'have <name> ...'."""
    out = []
    low = (text or "").lower()
    for n in names or ():
        n0 = n.lower()
        if len(n0) < 3:
            continue
        pat = (rf"(?:^|[.!?]\s+|\b(?:tell|ask|order|orders|have|get|let|send)\s+){re.escape(n0)}\b(?:,|\s+(?:go|should|will|can|you|use|cast|scout|find|"
               rf"take|watch|guard|hold|track|heal|check|keep|is going to|gonna|wild ?shape|swim|fly|sneak|lead))")
        if re.search(pat, low):
            out.append(n)
    return out


def ledger(turns):
    """turns: [classify() dicts] -> aggregate shares."""
    n = len(turns)
    if not n:
        return {"n": 0}
    pc = {}
    for x in turns:
        if x.get("pillar"):
            pc[x["pillar"]] = pc.get(x["pillar"], 0) + 1
    game_n = sum(pc.get(p, 0) for p in GAME_PILLARS) or 1
    wcs = [x["wc"] for x in turns]
    return {"n": n, "pillar_counts": pc,
            "pillar_share": {p: round(pc.get(p, 0) / game_n, 3) for p in GAME_PILLARS},
            "non_combat_share": round(1 - pc.get("combat", 0) / game_n, 3),
            "meta_share": round(pc.get("meta", 0) / n, 3),
            "direction_share": round(sum(1 for x in turns if x.get("directs")) / n, 3),
            "what_if_share": round(sum(1 for x in turns if x.get("question") == "what_if") / n, 3),
            "how_strong_share": round(sum(1 for x in turns if x.get("question") == "how_strong") / n, 3),
            "excite_rate": round(sum(1 for x in turns if x.get("excite")) / n, 3),
            "bored_rate": round(sum(1 for x in turns if x.get("bored")) / n, 3),
            "skip_rest_rate": round(sum(1 for x in turns if x.get("skip_rest")) / n, 3),
            "wc_median": statistics.median(wcs), "wc_mean": round(statistics.mean(wcs), 1)}


def ingame_turns(sid=None, session=None, last=None):
    """Player turns from the campaign's event log (TRANSCRIPT events written by the player), oldest first: [{text, wc, actor, g, n}]."""
    sid = sid or CP.active_scope()
    root = CP.common.static_path("world", "campaigns", sid, "events") if sid else None
    if not root or not os.path.isdir(root):
        return []
    try:
        import eventlog
        L = eventlog.EventLog(root)
        out = []
        for ses in ([session] if session else L.sessions()):
            for ev in L.events(ses):
                d = ev.get("d") or {}
                if ev.get("k") == "TRANSCRIPT" and d.get("by") == "player" and d.get("txt"):
                    out.append({"text": d["txt"], "wc": d.get("wc") or words(d["txt"]), "actor": ev.get("a"), "g": ev.get("g"), "n": ev.get("n"),
                                "src": d.get("src")})
        return out[-last:] if last else out
    except Exception:
        return []
