#!/usr/bin/env python3.11
"""chatlog.py: the short, bullet-style CHAT LOG (v2.1 item L): engine/logs/<session>/chat_log.md, rebuilt from the event log (never edited).
Per block (an encounter, or the time between fights): verbatim player inputs (short), narrator output condensed to a line or two, per-turn BATTLE BULLETS with no narration
(who, move, outcome hit/miss/save, damage, reaction such as Deflect / flee / surrender / mood shift), then compact LEDGERS: magic and limited resources, HP lost and regained
per character with its source, conditions, XP, time passed, clues/flags, loot, open threads.  The HP and resource ledgers are rebuilt by walking the STATE deltas of the log,
so they equal the live state.  Mood bands are DM-only: they appear only with dm=True."""
import json, os, re
import common, clock, eventlog

MAXIN = 240
BATTLE_CMDS = {"resolve-attack", "cast", "save", "check", "save-effect", "death-save", "stabilize", "move", "enemy-turn", "end-turn", "heal", "initiative", "use-move", "deflect-throw", "turn"}


def _short(t, n):
    t = " ".join(str(t).split())
    return t if len(t) <= n else t[:n].rstrip() + f" ...[+{len(t) - n} chars: transcript.md]"


def _condense(text, words=38):
    """First sentence or two of the narration, at most ~`words` words."""
    sents = re.split(r"(?<=[.!?])\s+", " ".join(text.split()))
    out = []
    for s_ in sents:
        out.append(s_)
        if len(" ".join(out).split()) >= 18:
            break
    w = " ".join(out).split()
    return " ".join(w[:words]) + (" ..." if len(w) > words or len(sents) > len(out) else "")


# ------------------------------------------------------------------ the shadow walk (exact HP / resource trails from STATE deltas)
def walk(evs):
    """-> (trail dict, final shadow state). trail[cid] = {'hp': [(n, old, new, cmd)], 'uses': {name: [(n, old, new, cmd)]}, 'cond': [(n, '+/-', name)], 'max': {...}}"""
    shadow = {}
    trail = {}
    for ev in evs:
        if ev["k"] != "STATE":
            continue
        before = json.loads(json.dumps(shadow))
        try:
            eventlog.apply_delta(shadow, ev["d"]["ops"])
        except (KeyError, IndexError, TypeError):
            # a state restored from a backup (undo, a door-beat reset) leaves later deltas that point at paths the replayed shadow never had: skip that delta, keep walking
            shadow = before
            continue
        cmd = ev["d"].get("cmd")
        bc = ((before.get("encounter") or {}).get("combatants")) or {}
        ac = ((shadow.get("encounter") or {}).get("combatants")) or {}
        for cid, c in ac.items():
            if c.get("side") != "party":
                continue
            o = bc.get(cid)
            t = trail.setdefault(cid, {"hp": [], "uses": {}, "cond": [], "max": c.get("max_hp"), "name": c.get("name")})
            t["max"] = c.get("max_hp"); t["name"] = c.get("name")
            if o is None:
                t["start_hp"] = c["hp"]; t["start_uses"] = dict(c.get("uses") or {})
                continue
            if o.get("hp") != c.get("hp"):
                t["hp"].append((ev["n"], o["hp"], c["hp"], cmd))
            for k, v in (c.get("uses") or {}).items():
                ov = (o.get("uses") or {}).get(k)
                if ov is not None and ov != v:
                    t["uses"].setdefault(k, []).append((ev["n"], ov, v, cmd))
            for k in c.get("conditions", {}):
                if k not in (o.get("conditions") or {}):
                    t["cond"].append((ev["n"], "+", k))
            for k in (o.get("conditions") or {}):
                if k not in c.get("conditions", {}):
                    t["cond"].append((ev["n"], "-", k))
            if bool(o.get("rage")) != bool(c.get("rage")):
                t["cond"].append((ev["n"], "+" if c.get("rage") else "-", "raging"))
    return trail, shadow


def _damage_sources(evs):
    """damage_applied facts -> list of (event n, target, hp_after, source) to attribute HP changes."""
    out = []
    for ev in evs:
        if ev["k"] == "FACT":
            for f in (ev.get("d") or {}).get("facts", []) or []:
                if isinstance(f, dict) and f.get("type") == "damage_applied":
                    out.append((ev["n"], f.get("target"), f.get("hp_after"), f.get("source")))
    return out


def _source_for(srcs, n, cid, new_hp, cmd):
    best = None
    for (m, t, hpa, s) in srcs:
        if t == cid and abs(m - n) <= 12 and (hpa == new_hp or hpa is None):
            if best is None or abs(m - n) < abs(best[0] - n):
                best = (m, s)
    return (best[1] if best and best[1] else cmd) or "?"


# ------------------------------------------------------------------ battle bullets
def _battle_bullets(facts, names, rnd, dm=False):
    out = []
    last = {}
    for f in facts:
        t = f.get("type")
        if t == "new_round":
            rnd[0] = f.get("round", rnd[0]); out.append(f"- round {rnd[0]}")
        elif t == "turn":
            out.append(f"- r{rnd[0]} turn: {names.get(f.get('who'), f.get('who'))}")
        elif t == "attack":
            b = f"- r{rnd[0]} {f.get('attacker')} {f.get('attack')} -> {f.get('target')}: " + ("CRIT" if f.get("crit") else "hit" if f.get("hit") else "miss") + f" (d20 {f.get('natural')}, total {f.get('total')})"
            out.append(b); last[f.get("target")] = len(out) - 1
        elif t == "damage_applied":
            i = last.get(f.get("target"))
            txt = f"{f.get('total')} dmg"
            if i is not None:
                out[i] += ", " + txt + (", dead" if f.get("dead") else "")
            else:
                out.append(f"- r{rnd[0]} {f.get('target')}: {txt}")
        elif t == "save":
            out.append(f"- r{rnd[0]} save {f.get('target') or f.get('who')}: {f.get('total')} -> {'success' if f.get('success') else 'fail'}")
        elif t in ("CHECK", "check"):
            out.append(f"- r{rnd[0]} {f.get('who')} {f.get('skill') or f.get('ability')}: total {f.get('total')} -> " + ("success" if f.get("success") else "fail" if f.get("success") is False else "rolled"))
        elif t == "deflect_attacks":
            out.append(f"- r{rnd[0]} {f.get('who')} reaction Deflect: -{f.get('reduced_by')}")
        elif t == "deflect_throw_back":
            out.append(f"- r{rnd[0]} {f.get('who')} reaction throw-back -> {f.get('target')}: " + ("saved" if f.get("saved") else f"{f.get('damage')} dmg"))
        elif t == "FLED":
            out.append(f"- r{rnd[0]} {f.get('who')} flees")
        elif t == "SURRENDER":
            out.append(f"- r{rnd[0]} {f.get('who')} surrenders")
        elif t == "mood_shift" and dm:
            out.append(f"- r{rnd[0]} mood shift {f.get('who')}: {f.get('from')} -> {f.get('to')}")
        elif t == "mood_shift":
            out.append(f"- r{rnd[0]} mood shift {f.get('who')}")
        elif t in ("rage_started", "rage_ended", "rage_extended"):
            out.append(f"- r{rnd[0]} {f.get('who')} {t.replace('_', ' ')}")
        elif t in ("condition_added", "condition_removed"):
            out.append(f"- r{rnd[0]} {f.get('target')} {t.split('_')[1]} {f.get('condition')}")
        elif t in ("stunned", "stun_resisted", "hand_of_harm"):
            out.append(f"- r{rnd[0]} {t.replace('_', ' ')} {f.get('target') or ''}".rstrip())
        elif t in ("OPPORTUNITY_ATTACK", "OPPORTUNITY_ATTACK_SKIPPED"):
            out.append(f"- r{rnd[0]} {t.replace('_', ' ').lower()} {f.get('by') or f.get('mover') or ''}".rstrip())
        elif t in ("DEAD", "DOWN"):
            out.append(f"- r{rnd[0]} {f.get('target')} {t.lower()}")
    return out


# ------------------------------------------------------------------ build
def build(sess, dm=False):
    evs = list(sess.events.events())
    st, g = sess.peek()
    trail, shadow = walk(evs)
    srcs = _damage_sources(evs)
    enc = st.get("encounter") or {}
    names = {i: c["name"] for i, c in (enc.get("combatants") or {}).items()}
    L = [f"# Chat log {sess.events.meta()['session']} ({g.get('campaign')})", "",
         f"Rebuilt from the event log ({len(evs)} events). Bullets only: inputs verbatim, narration condensed, battle turns without prose, then ledgers.", ""]
    # blocks
    blocks, cur = [], None
    for ev in evs:
        label = ev.get("e") or "between fights"
        if cur is None or cur["label"] != label:
            cur = {"label": label, "evs": []}
            blocks.append(cur)
        cur["evs"].append(ev)
    xp_total = None
    time_by_why = {}
    clues, loot, flags = [], [], []
    for bl in blocks:
        L += [f"## {bl['label']}", ""]
        rnd = [1]
        body = []
        for ev in bl["evs"]:
            k, d = ev["k"], ev.get("d") or {}
            if ev.get("dm") and not dm and k != "MOOD":
                continue
            if k == "TRANSCRIPT" and "txt" in d:
                tag = "" if d.get("src") in ("manual", None) else f" [{d['src']}]"
                body.append(f"- IN{tag} {ev.get('a') or 'player'}: \"{_short(d['txt'], MAXIN)}\"")
            elif k == "NARRATION":
                body.append(f"- NARRATOR ({d.get('wc')}w{', over 110' if d.get('over') else ''}): {_condense(d['txt'])}")
            elif k == "FACT":
                facts = d.get("facts") or []
                if isinstance(facts, list) and facts and isinstance(facts[0], dict):
                    cmd = d.get("cmd")
                    body += _battle_bullets(facts, names, rnd, dm)
                    for f in facts:
                        if f.get("type") == "XP" and f.get("awarded"):
                            xp_total = f.get("total")
                        if f.get("type") == "CLUE":
                            clues.append(f.get("flag") or f.get("text", "")[:40])
                        if f.get("type") == "SEARCH_RESULT" and f.get("found"):
                            for x in f["found"]:
                                loot.append(f"{x.get('name')}: {x.get('coin')}, {x.get('gear')}")
                        if f.get("type") == "INTERRUPT":
                            body.append(f"- plan interrupted: {f.get('reason')}")
            elif k == "MOOD" and dm and d.get("to"):
                body.append(f"- mood shift {ev.get('a')}: {d.get('from')} -> {d.get('to')}")
            elif k == "SCENE" and d.get("encounter_end"):
                body.append(f"- encounter ended: {d['encounter_end']}")
            elif k == "SCENE" and d.get("type"):
                body.append(f"- scene: {d.get('type')} {d.get('place') or ''}".rstrip())
            elif k == "SEARCH":
                body.append(f"- search {d.get('target')} by {ev.get('a')}: {'found' if d.get('ok') else 'nothing'}")
            elif k == "READ":
                body.append(f"- read {d.get('target')} ({d.get('skill')}) by {ev.get('a')}: {d.get('level')}")
            elif k == "SAY":
                body.append(f"- said to {d.get('target')} ({d.get('skill')}) by {ev.get('a')}: {d.get('level')}" + (f"; revealed {', '.join(d['revealed'])}" if d.get("revealed") else ""))
            elif k == "PLAN":
                body.append(f"- plan {d.get('event')}: {_short(d.get('detail') or '', 120)}")
            elif k == "TIME" and d.get("ft") == "TIME" and d.get("why"):
                time_by_why[d["why"]] = time_by_why.get(d["why"], 0) + int(d.get("elapsed_s", 0))
        L += body or ["- (no recorded beats)"]
        L.append("")
    # ledgers
    L += ["## Ledgers", "", "### HP (lost / regained, with source)"]
    for cid, t in trail.items():
        lost, gain, bysrc = 0, 0, {}
        for (n, old, new, cmd) in t["hp"]:
            if new < old:
                lost += old - new
                s_ = _source_for(srcs, n, cid, new, cmd)
                bysrc[s_] = bysrc.get(s_, 0) + (old - new)
            else:
                gain += new - old
        start = t["hp"][0][1] if t["hp"] else enc.get("combatants", {}).get(cid, {}).get("hp", t.get("start_hp"))
        final = (enc.get("combatants") or {}).get(cid, {}).get("hp", start)
        L.append(f"- HP {cid}: start {start}, lost {lost} ({'; '.join(f'{s_} {v}' for s_, v in bysrc.items()) or 'none'}), regained {gain}, final {final}/{t['max']}")
    L += ["", "### Magic and limited resources"]
    any_res = False
    for cid, t in trail.items():
        for name, ch in t["uses"].items():
            start = ch[0][1]
            spent = sum(o - n_ for (_, o, n_, _) in ch if n_ < o)
            back = sum(n_ - o for (_, o, n_, _) in ch if n_ > o)
            final = (enc.get("combatants") or {}).get(cid, {}).get("uses", {}).get(name, ch[-1][2])
            L.append(f"- RES {cid} {name}: start {start}, spent {spent}, regained {back}, final {final}")
            any_res = True
    if not any_res:
        L.append("- none used")
    L += ["", "### Conditions"]
    conds = []
    for cid, t in trail.items():
        for (n, sign, name) in t["cond"]:
            conds.append(f"- {cid} {sign}{name}")
        live = sorted((enc.get("combatants") or {}).get(cid, {}).get("conditions", {}))
        conds.append(f"- {cid} now: {', '.join(live) or 'none'}")
    L += conds or ["- none"]
    xp = (g.get("xp") or {}).get("xp", xp_total)
    L += ["", "### XP, time, clues, loot", f"- XP total: {xp}"]
    L += [f"- time: {why}: {secs} s" for why, secs in time_by_why.items()] or ["- time: none recorded"]
    L.append(f"- time now: {clock.date_of(g['t'])['label']}")
    ps = (st.get("campaign") or {}).get("pack") or {}
    L.append("- clues/flags: " + (", ".join(sorted(set(clues + [k for k, v in {**g.get('flags', {}), **ps.get('flags', {})}.items() if v]))) or "none"))
    L.append("- loot: " + ("; ".join(loot) if loot else "none found yet"))
    L += ["", "### Open threads"]
    plan = g.get("plan")
    th = []
    if plan and plan.get("status") == "stored":
        th.append("- stored plan (not executed): " + "; ".join(b["text"] for b in plan["beats"][plan["cursor"]:]))
    for cr in sess.creatures.all():
        if cr.d.get("status") == "captured":
            th.append(f"- prisoner: {cr.d['name']} ({cr.d['id']})")
    for cid, c in (g.get("clocks") or {}).items():
        if c["filled"] < c["segments"]:
            th.append(f"- clock {c.get('name', cid)}: {c['filled']}/{c['segments']}")
    if g.get("scene_pause"):
        th.append("- scene paused after the fight: nothing searched or taken yet")
    L += th or ["- none"]
    return "\n".join(L) + "\n"


def path(sess):
    import transcript
    return os.path.join(os.path.dirname(transcript.path(sess)), "chat_log.md")


def write(sess, dm=False):
    p = path(sess)
    with open(p, "w", encoding="utf8") as f:
        f.write(build(sess, dm))
    return p
