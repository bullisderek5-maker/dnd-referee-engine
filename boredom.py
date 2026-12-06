#!/usr/bin/env python3.11
"""boredom.py (DM Engine #8, the Curious Director; GENERAL, every campaign): THE DRIFT DETECTOR + THE JOLT MENU.

score(turns)        drift over the last `window_turns` player turns against the `baseline_turns` before them:
                      explicit   "bored", "nothing happening", "jump cut", "move on", "speed this along" ... in the last 3 turns
                      short      the window's median reply length fell under `short_ratio` x the baseline median
                      gap        the median real-time gap between turns rose past `gap_minutes` (gaps over 2 hours are breaks, ignored)
                      skip_rest  `skip_rest_run` or more rest / travel / skip commands inside the window
                      engine_wait  two or more "status? / agent / patch / waiting" turns inside the window (the table is waiting on the engine)
                      low_novelty  mean cleverness novelty under 0.15 (when novelty scores are supplied)
                    weighted sum -> calm | watch | alarm.  Weights and thresholds: director_mix.json `boredom` (set by the Phase 0 study).
live_turns()        the player's recent turns from the live Claude Code session log (read-only; the terminal is where play happens), else the
                    campaign event log's transcripts.
pick_jolt(...)      past the alarm: a jolt kind the table hasn't seen in `jolt_cooldown_beats`, with concrete content from a source system when
                    one has it (adapters below: sealed envelopes #7, fortune #10, adaptive opposition #4, bestiary rare events); else the general
                    text in the campaign's flavor.  A logged draw.  STATE: game['curious']['jolts'] = {log: [...]}.
ADAPTERS are small and defensive: a source module that is missing or still being built 
simply contributes nothing, and the jolt says `source: pending`."""
import datetime as _dt
import glob, json, os, statistics

import curious_profile as CP
import lens_signals as LS

CHAT_LOGS_DIR = os.environ.get("DND_CHAT_LOGS_DIR", "")   # live-turn source: a folder of Claude Code *.jsonl logs (unset = no live signal)


def _cfg(sid=None, prof=None):
    return (prof or CP.load(sid)).get("boredom") or {}


def _ts(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    try:
        return _dt.datetime.fromisoformat(str(x).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def score(turns, sid=None, prof=None, novelty=None):
    """turns: [{text, wc?, ts?}] oldest first -> {score, level, signals, parts}."""
    c = _cfg(sid, prof)
    W, B = int(c.get("window_turns", 8)), int(c.get("baseline_turns", 30))
    cls = [dict(LS.classify(t.get("text", "")), ts=_ts(t.get("ts"))) for t in turns]
    win = cls[-W:]
    base = cls[-(W + B):-W] if len(cls) > W else []
    sig = {}
    sig["explicit"] = 1.0 if any(x["bored"] for x in cls[-3:]) else 0.0
    if base and win:
        bm = statistics.median([x["wc"] for x in base]) or 1
        wm = statistics.median([x["wc"] for x in win])
        r = wm / bm
        sig["short"] = 1.0 if r < c.get("short_ratio", 0.5) else 0.5 if r < c.get("short_ratio", 0.5) * 1.4 else 0.0
        sig["_ratio"] = round(r, 3)
    else:
        sig["short"] = 0.0
    def _gaps(seq):
        gs = [(b["ts"] - a["ts"]) / 60.0 for a, b in zip(seq, seq[1:]) if a.get("ts") and b.get("ts")]
        return [g for g in gs if 0 <= g <= 120]
    gaps, bgaps = _gaps(win), _gaps(base)
    gm = statistics.median(gaps) if gaps else 0
    bgm = statistics.median(bgaps) if bgaps else None
    sig["gap"] = 1.0 if gaps and gm > c.get("gap_minutes", 6) and (bgm is None or gm >= c.get("gap_ratio", 2.0) * max(bgm, 0.5)) else 0.0
    if gaps:
        sig["_gap_min"] = round(gm, 1)
    n = len(win) or 1
    sig["slog"] = 1.0 if sum(1 for x in win if "combat_math" in x["topics"]) / n >= c.get("slog_share", 0.5) else 0.0
    sig["flat"] = 1.0 if (not any(x["excite"] for x in win) and sum(1 for x in win if x["pillar"] == "meta") / n >= c.get("flat_meta_share", 0.3)) else 0.0
    sig["skip_rest"] = 1.0 if sum(1 for x in win if x["skip_rest"]) >= int(c.get("skip_rest_run", 3)) else 0.0
    sig["engine_wait"] = 1.0 if sum(1 for x in win if x["engine_wait"]) >= 2 else 0.0
    sig["low_novelty"] = 1.0 if (novelty and statistics.mean(novelty[-W:]) < 0.15) else 0.0
    w = c.get("weights") or {}
    s = round(sum(w.get(k, 0) * v for k, v in sig.items() if not k.startswith("_")), 3)
    level = "alarm" if s >= c.get("alarm", 3.0) else "watch" if s >= c.get("watch", 1.5) else "calm"
    return {"score": s, "level": level, "signals": sig, "n": len(turns)}


# ------------------------------------------------------------------ live turns
def live_turns(n=40, sid=None, logs_dir=None):
    """Recent D&D player turns from the newest Claude Code session log (tail only), oldest first: [{text, ts, f, l}]."""
    import player_lens_scrub as PS
    files = sorted(glob.glob(os.path.join(logs_dir or CHAT_LOGS_DIR, "*.jsonl")), key=os.path.getmtime) if (logs_dir or CHAT_LOGS_DIR) else []
    out = []
    for f in reversed(files[-2:]):
        size = os.path.getsize(f)
        start_byte = max(0, size - 25_000_000)
        rows = [r for r in PS.iter_human_turns(f, start_byte=start_byte) if PS.is_dnd(r["text"])]
        out = rows + out
        if len(out) >= n:
            break
    if not out and sid:
        out = [{"text": t["text"], "ts": None} for t in LS.ingame_turns(sid, last=n)]
    return out[-n:]


# ------------------------------------------------------------------ jolt sources (adapters)
def _src_envelopes(g, sid):
    import envelopes
    return [{"source": "envelopes", "content": x} for x in (envelopes.director_items(g) or [])][:3]


def _src_fortune(g, sid):
    import fortune
    return [{"source": "fortune", "content": x} for x in (fortune.director_items(g) or [])][:3]


def _src_adapt(g, sid):
    import adapt
    fn = getattr(adapt, "director_items", None) or getattr(adapt, "jolt_candidates", None)
    if not fn:
        return None                                                  # module present but no seam yet: pending
    return [{"source": "adapt", "content": x} for x in (fn(g) or [])][:3]


def _src_bestiary(g, sid):
    import bestiary_director as B
    evs = B.events(g, sid) or []
    return [{"source": "bestiary", "content": {"event": e.get("id") or e.get("name"), "hook": e.get("hook")}} for e in evs][:3]


ADAPTERS = {"envelopes": _src_envelopes, "fortune": _src_fortune, "adapt": _src_adapt, "bestiary": _src_bestiary}


def source_content(g, sid, source):
    if not source:
        return None, "none"
    fn = ADAPTERS.get(source)
    try:
        got = fn(g, sid) if fn else None
    except Exception:
        got = None
    if got is None:
        return None, "pending"
    return (got or None), ("ready" if got else "empty")


def jolt_menu(g, sid=None, prof=None):
    prof = prof or CP.load(sid)
    kinds = CP.table("jolts.json")["kinds"]
    cd = int(_cfg(sid, prof).get("jolt_cooldown_beats", 6))
    log = CP.peek(g, "jolts").get("log") or []
    recent = {x["kind"] for x in log[-cd:]}
    fl = CP.flavor(sid).get("jolts") or {}
    menu = []
    for k, spec in kinds.items():
        content, status = source_content(g, sid, spec.get("source"))
        menu.append({"kind": k, "pillar": spec["pillar"], "text": fl.get(k) or spec["text"], "source": spec.get("source"), "source_status": status,
                     "content": content, "recent": k in recent})
    return menu


def pick_jolt(g, sid, roller, prof=None, record=True, prefer_pillar=None, blocked_pillar=None):
    menu = jolt_menu(g, sid, prof)
    fresh = [m for m in menu if not m["recent"]] or menu
    fresh = [m for m in fresh if m["pillar"] != blocked_pillar] or fresh
    w = {m["kind"]: (2.0 if m["source_status"] == "ready" else 1.0) * (2.0 if m["pillar"] == prefer_pillar else 1.0) for m in fresh}
    k, _, _ = roller.draw(w, who="curious_jolt", context="boredom jolt")
    pick = next(m for m in fresh if m["kind"] == k)
    if record:
        st = CP.state(g, "jolts")
        st.setdefault("log", []).append({"t": int((g or {}).get("t") or 0), "kind": k, "source_status": pick["source_status"]})
        del st["log"][:-200]
    return pick
