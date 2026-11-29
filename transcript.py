#!/usr/bin/env python3.11
"""transcript.py: VERBATIM input path + narration store + human-readable transcript (v2.1 item J).
  transcript add --who player|narrator --text "..." [--beat N]   stores the EXACT text in the event log (kind TRANSCRIPT / NARRATION) with sha256 and word count;
                                                                 narration over 110 words is flagged (SOP-107 30-40 second tempo rule)
  automatic capture: `turn`, `say`, `read`, `plan-set` log the text they receive as a TRANSCRIPT event
  transcript show --last N | write | rebuild                      engine/logs/<session>/transcript.md is REBUILT from the log (never edited by hand)
Nothing here touches game state, dice or time."""
import hashlib, json, os, re
import common, clock

LIMIT_WORDS = 110


def sha(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()[:16]


def wc(text):
    return len(re.findall(r"\S+", text))


def _gt(sess):
    try:
        return sess.peek()[1]["t"]
    except Exception:
        return None


def prov_for(source=None, ref=None):
    """FB-17 provenance of a stored line: 'narrator' (default) = NARRATOR:improv; 'engine' = text restating an engine result (ENGINE:<ref>)."""
    if source is None or str(source).lower() in ("narrator", "improv"):
        return "NARRATOR:improv"
    if str(source).lower() == "engine":
        return "ENGINE:" + (ref or "unspecified")
    raise ValueError("--source must be engine or narrator")


def add(sess, who, text, beat=None, src="manual", actor=None, source=None, ref=None):
    who = who.lower()
    if who not in ("player", "narrator"):
        raise ValueError("--who must be player or narrator")
    n = wc(text)
    d = {"txt": text, "sha": sha(text), "wc": n, "src": src}
    if beat is not None:
        d["beat"] = beat
    if who == "narrator":
        d["over"] = n > LIMIT_WORDS
        d["prov"] = prov_for(source, ref)
        kind = "NARRATION"
    else:
        d["by"] = "player"
        kind = "TRANSCRIPT"
    sess.events.log(kind, actor=actor, data=d, g=_gt(sess))
    fact = {"type": "TRANSCRIPT_ADDED", "who": who, "words": n, "sha": d["sha"], "kind": kind, "src": src}
    if who == "narrator":
        fact["prov"] = d["prov"]
    if who == "narrator" and n > LIMIT_WORDS:
        fact["over_limit"] = True
        fact["note"] = f"{n} words: over the {LIMIT_WORDS}-word limit (30-40 second tempo rule, SOP-107); condense it"
    return fact


def capture(sess, text, src, actor=None):
    """Automatic capture of the exact text a command received (never raises)."""
    if not text:
        return None
    try:
        return add(sess, "player", text, src=src, actor=actor)
    except Exception:
        return None


def log_strip(sess, src, bullets):
    if bullets:
        try:
            sess.events.log("TRANSCRIPT", data={"strip": list(bullets), "src": src, "by": "engine"}, g=_gt(sess))
        except Exception:
            pass


# ------------------------------------------------------------------ rendering
def _stamp(ev):
    try:
        return clock.date_of(ev.get("g", 0))["label"].split(", year")[0] + " " + clock.date_of(ev.get("g", 0))["time"]
    except Exception:
        return str(ev.get("g"))


def entries(sess):
    """The rebuilt transcript as a list of (event_n, text) entries."""
    out = []
    pend_rolls = []

    def flush(n):
        if pend_rolls:
            out.append((n, "  - rolls: " + "; ".join(pend_rolls)))
            pend_rolls.clear()
    for ev in sess.events.events():
        k, d, n = ev["k"], ev.get("d") or {}, ev["n"]
        if ev.get("dm"):
            continue
        if k == "ROLL" and d.get("x"):
            pend_rolls.append(f"{ev.get('a') or '?'} {d['x']}={d.get('r')}")
            continue
        if k == "TRANSCRIPT" and "txt" in d:
            flush(n)
            tag = "" if d.get("src") == "manual" else f" [{d.get('src')}]"
            out.append((n, f"- [{_stamp(ev)}] **PLAYER**{tag}{' ' + str(ev.get('a')) if ev.get('a') else ''}: {d['txt']}"))
        elif k == "NARRATION":
            flush(n)
            out.append((n, f"- [{_stamp(ev)}] **NARRATOR** [{(d.get('prov') or 'NARRATOR:improv').replace('NARRATOR:', '')}] ({d.get('wc')} words{', OVER 110' if d.get('over') else ''}): {d['txt']}"))
        elif k == "TRANSCRIPT" and "strip" in d:
            flush(n)
            out.append((n, f"  - ENGINE ({d.get('src')}): " + " | ".join(d["strip"])))
        elif k == "SCENE":
            flush(n)
            if d.get("encounter_end"):
                out.append((n, f"### Encounter ended: {d['encounter_end']}"))
            elif d.get("type"):
                out.append((n, f"### Scene: {d.get('type')} {d.get('place') or ''}".rstrip()))
        elif k == "SESSION":
            flush(n)
            out.append((n, f"## Session event: {d.get('event')} {d.get('session') or ''}".rstrip()))
        elif k == "TIME" and d.get("why"):
            out.append((n, f"  - time: +{d.get('elapsed_s')} s ({d.get('why')}) -> {d.get('now')}"))
        elif k == "PLAN":
            out.append((n, f"  - plan: {d.get('event')} {d.get('detail') or ''}".rstrip()))
    flush(10 ** 9)
    return out


def digest(sess):
    """A readable story digest (J5): who did what, what was found, open threads, current state."""
    st, g = sess.peek()
    did, found = [], []
    for ev in sess.events.events():
        if ev.get("dm"):
            continue
        k, d = ev["k"], ev.get("d") or {}
        if k == "SEARCH":
            did.append(f"{ev.get('a')} searched {d.get('target')}: {'found something' if d.get('ok') else 'found nothing'}")
        elif k == "READ":
            did.append(f"{ev.get('a')} read {d.get('target')} ({d.get('skill')}): {d.get('level')}")
        elif k == "SAY":
            did.append(f"{ev.get('a')} spoke to {d.get('target')} ({d.get('skill')}): {d.get('level')}")
            for t in d.get("revealed") or []:
                found.append(f"{d.get('target')} revealed: {t}")
        elif k == "FACT" and d.get("clue"):
            found.append(f"clue {d['clue']}")
        elif k == "SCENE" and d.get("encounter_end"):
            did.append(f"the fight '{d['encounter_end']}' ended")
    open_ = []
    plan = g.get("plan")
    if plan and plan.get("status") == "stored":
        open_.append("stored plan: " + "; ".join(b["text"] for b in plan["beats"][plan["cursor"]:]))
    for cid, c in (g.get("clocks") or {}).items():
        if c["filled"] < c["segments"]:
            open_.append(f"clock {c.get('name', cid)}: {c['filled']}/{c['segments']}")
    ps = (st.get("campaign") or {}).get("pack") or {}
    flags = [k for k, v in {**(g.get("flags") or {}), **ps.get("flags", {})}.items() if v]
    cap = [cr.d["name"] for cr in sess.creatures.all() if cr.d.get("status") == "captured"]
    if cap:
        open_.append("prisoners: " + ", ".join(cap))
    if g.get("scene_pause"):
        open_.append("the scene is paused after the fight: nothing searched or taken yet")
    d_ = clock.date_of(g["t"])
    enc = st.get("encounter") or {}
    party = [f"{c['name']} {c['hp']}/{c['max_hp']}" for c in enc.get("combatants", {}).values() if c["side"] == "party"]
    xp = (g.get("xp") or {}).get("xp")
    L = ["## Story so far", ""]
    L += ["**Who did what**"] + ([f"- {x}" for x in did[-25:]] or ["- nothing yet"])
    L += ["", "**What was found**"] + ([f"- {x}" for x in found] or ["- nothing yet"])
    L += ["", "**Open threads and plans**"] + ([f"- {x}" for x in open_] or ["- none"])
    L += ["", "**Where things stand**", f"- time: {d_['label']}", f"- scene: {(g.get('scene') or {}).get('type') or enc.get('name') or 'none'}", f"- party: {', '.join(party) or 'unknown'}", f"- XP: {xp}",
          f"- flags: {', '.join(flags) or 'none'}"]
    return "\n".join(L) + "\n"


def render(sess):
    st, g = sess.peek()
    ok, msg = sess.events.verify()
    head = [f"# Transcript {sess.events.meta()['session']} ({g.get('campaign')})", "", f"Rebuilt from the event log: {msg}.", ""]
    body = [t for _, t in entries(sess)]
    return "\n".join(head) + digest(sess) + "\n## Log\n\n" + "\n".join(body) + "\n"


def path(sess):
    import scope
    d = scope.logs_dir(sess.events.meta()["session"])     # FB-45: scope-specific for non-legacy scopes
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "transcript.md")


def write(sess):
    p = path(sess)
    with open(p, "w", encoding="utf8") as f:
        f.write(render(sess))
    return p


def show(sess, last=20):
    es = entries(sess)
    return [t for _, t in es][-last:]
