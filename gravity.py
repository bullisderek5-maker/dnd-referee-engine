#!/usr/bin/env python3.11
"""gravity.py (FB-115, FB-122, FB-125; GENERAL): MISSION GRAVITY. The four-tier quest ladder with Ask, Tell, Make pressure, for any campaign whose cfg enables the `gravity` module.

Tiers: main, companion, side, fetch (plus free roam).  `domain(node)` reads a node's own `domain`, or derives it.  Beats (meaningful decisions) drift counters: beats since main progress, beats on the current focus.
Crossing a threshold proposes a nudge from ONE TIER UP, chosen from a logged, weighted shuffle bag (everyone eligible once before a repeat; unmet companions and nodes awaiting owner approval are never eligible).
READ-ONLY toward the story: the engine hands the narrator a DM-only packet; the narrator delivers it in the fiction; the player decides.  Make forces the situation, never the choice.
State: <scope>/gravity.json.  Numbers: data/tables/gravity.json, overridden by cfg `gravity`.  CLI: gravity status|due|focus <id>|beat|ack [ignored|obeyed]|check|fetch|fetch-done <id>."""
import json, os, time

import common
import quests as Q
import scope


def gated(sid=None):
    try:
        return scope.campaign_cfg(sid or scope.active()).enabled("gravity")
    except Exception:
        return False


def cfg():
    c = dict(common.load_static("tables/gravity.json"))
    try:
        c.update(scope.campaign_cfg().get("gravity") or {})
    except Exception:
        pass
    return c


def path(sid=None):
    return os.path.join(scope.scope_dir(sid or scope.active()), "gravity.json")


def fresh():
    return {"schema": 1, "dm_only": True, "beats": 0, "since_main": 0, "focus": None, "on_focus": 0, "last_beat_t": None, "level": None, "pending": None, "bag": {}, "make_ready": True,
            "generated": [], "next_gen": 1, "log": []}


def load(sid=None):
    try:
        with open(path(sid), encoding="utf8") as fh:
            return {**fresh(), **json.load(fh)}
    except Exception:
        return fresh()


def save(st, sid=None):
    tmp = path(sid) + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path(sid))


def _log(st, text):
    st["log"] = (st["log"] + [{"at": time.strftime("%Y-%m-%d %H:%M:%S"), "beat": st["beats"], "text": text}])[-200:]


# ---------------------------------------------------------------- tiers
def domain(n):
    """main | companion | side | fetch | None for structure (peak, arc, foundation, gate, clue, event)."""
    if not n or n.get("type") not in ("quest", "job") or n.get("structural"):
        return None
    if n.get("domain"):
        return n["domain"]
    if n.get("main"):
        return "main"
    if n.get("companion"):
        return "companion"
    return "side" if n.get("tier") in ("medium", "long") else "fetch"


def focus_domain(st, graph):
    f = st.get("focus")
    if not f:
        return "free"
    if str(f).startswith("gen:"):
        return "fetch"
    return domain((graph or {}).get("nodes", {}).get(f)) or "free"


def set_focus(st, nid):
    if st.get("focus") != nid:
        st["focus"], st["on_focus"] = nid, 0
        _log(st, f"focus -> {nid}")


# ---------------------------------------------------------------- beats and progress
def beat(st, t=None, force=False):
    c = cfg()
    if not force and t is not None and st.get("last_beat_t") is not None and t - st["last_beat_t"] < c["beat_gap_s"]:
        return False
    st["beats"] += 1
    st["since_main"] += 1
    st["on_focus"] += 1
    st["last_beat_t"] = t if t is not None else st.get("last_beat_t")
    return True


def progress(st, dom):
    """A quest moved. Main resets everything; a higher tier than free eases pressure by one level (SOP-052 de-escalation)."""
    if dom == "main":
        st.update(since_main=0, level=None, pending=None, make_ready=True)
        _log(st, "main progress: pressure reset")
    elif st.get("level"):
        st["level"] = {"make": "tell", "tell": "ask", "ask": None}[st["level"]]
        st["pending"] = None
        _log(st, f"{dom} progress: eased to {st['level']}")


def level_now(st, dom, c=None):
    """-> (force level, reason) from the counters.  Only the main measure can reach Make."""
    c = c or cfg()
    best, why = None, ""
    order = {None: 0, "ask": 1, "tell": 2, "make": 3}
    for lv in ("ask", "tell", "make"):
        if st["since_main"] >= c["main"][lv]:
            best, why = lv, f"{st['since_main']} beats since main progress"
    if dom != "main":
        tt = c["tier"].get(dom) or {}
        for lv in ("ask", "tell"):
            if lv in tt and st["on_focus"] >= tt[lv] and order[lv] > order[best]:
                best, why = lv, f"{st['on_focus']} beats on this {dom} focus"
    if best == "make" and not st.get("make_ready", True):
        best, why = "tell", why + " (Make used; waiting for main progress)"
    return best, why


# ---------------------------------------------------------------- the picker
def eligible(graph, qs, w, tier):
    """Nodes of `tier` that could carry pressure now, grouped by source (a companion id, else the node id)."""
    eff = Q.all_effective(graph, qs, w)
    out = {}
    for nid, n in graph["nodes"].items():
        if domain(n) != tier or eff.get(nid) not in ("discoverable", "offered", "active", "branched", "seeded"):
            continue
        if Q.dormant(n, w):
            continue
        if n.get("owner_approval") and not (qs["nodes"].get(nid) or {}).get("approved_by"):
            continue
        out.setdefault(n.get("companion") or nid, []).append(nid)
    return out


def _fit(n, ctx):
    """Scene fit: a surface rule matching the context counts double."""
    try:
        return 2.0 if Q.via_match(n, ctx or {}) else 1.0
    except Exception:
        return 1.0


def pick(st, graph, qs, w, roller, tier, ctx=None):
    """One source from the shuffle bag of `tier`; falls back up the ladder when a tier is empty, then to the main plot.  Logged through the engine Roller."""
    lad = cfg()["ladder"]
    seq, cur = [], tier
    while cur and cur not in seq:
        seq.append(cur)
        cur = lad.get(cur)
    if "main" not in seq:
        seq.append("main")
    for tr in seq:
        pool = eligible(graph, qs, w, tr)
        if not pool:
            continue
        used = set(st["bag"].get(tr, []))
        left = {k: v for k, v in pool.items() if k not in used} or pool
        if len(left) == len(pool):
            used = set()
        weights = {k: max(_fit(graph["nodes"][i], ctx) for i in v) for k, v in left.items()}
        src = roller.draw(weights, who="gravity", context=f"gravity: who applies the pressure ({tr})")[0]
        used.add(src)
        st["bag"][tr] = sorted(used)
        ids = sorted(left[src])
        return {"tier": tr, "source": src, "node": ids[0], "options": ids}
    return None


def due(st, graph, qs, w, roller, ctx=None):
    """The current nudge, if any.  A pending nudge stays the same until `ack`, so re-asking doesn't re-roll."""
    c = cfg()
    dom = focus_domain(st, graph)
    lv, why = level_now(st, dom, c)
    if not lv:
        return None
    if st.get("pending") and st["pending"]["level"] == lv:
        return st["pending"]
    tier = c["ladder"].get(dom) or "main"
    if lv == "make":
        tier = "main"
    src = pick(st, graph, qs, w, roller, tier, ctx)
    if not src:
        return None
    n = graph["nodes"][src["node"]]
    opts = c["delivery"][lv]
    how = opts[int(roller.draw({str(i): 1 for i in range(len(opts))}, who="gravity", context=f"gravity: delivery ({lv})")[0])]
    pk = {"type": "gravity_due", "dm_only": True, "level": lv, "why": why, "from_tier": dom, "to_tier": src["tier"], "source": src["source"], "node": src["node"], "title": n.get("title"), "dm_text": n.get("dm_text", ""), "delivery": how,
          "rule": "Deliver inside the fiction, never as a menu or a scold, and never name the system. The player decides."}
    if lv == "make":
        pk["make_rule"], pk["make_limit"], pk["pc_capture"] = c["make_rule"], c["make_limit"], c["pc_capture"]
    st["pending"], st["level"] = pk, lv
    _log(st, f"due {lv}: {src['source']} via {how}")
    return pk


def ack(st, how="delivered"):
    """Narrator delivered it. `ignored` keeps pressure, `obeyed` eases by a level."""
    p = st.get("pending")
    if not p:
        return None
    if p["level"] == "make":
        st["make_ready"] = False
    st["pending"] = None
    if how == "obeyed":
        st["level"] = {"make": "tell", "tell": "ask", "ask": None}[p["level"]]
        st["on_focus"] = 0
    _log(st, f"ack {p['level']}: {how}")
    return p


# ---------------------------------------------------------------- authoring checks (FB-122 leads_to, FB-125 campaign fit)
def check(graph):
    """Every side and fetch quest must lead up the ladder and say how it fits the campaign."""
    nodes, bad = graph["nodes"], []
    for nid, n in nodes.items():
        d = domain(n)
        if d not in ("side", "fetch"):
            continue
        lt = n.get("leads_to")
        if not lt:
            bad.append(f"{nid}: no leads_to")
        elif lt not in nodes:
            bad.append(f"{nid}: leads_to {lt} isn't a node")
        if not n.get("fit"):
            bad.append(f"{nid}: no campaign-fit note")
    return bad


def counts(graph):
    out = {"main": 0, "companion": 0, "side": 0, "fetch": 0}
    for n in graph["nodes"].values():
        d = domain(n)
        if d:
            out[d] += 1
    return out


# ---------------------------------------------------------------- fetch generator
def gen_fetch(st, graph, roller, npc, place, leads_to=None):
    """A quick job built from the current scene, linked up the ladder.  It lives in gravity.json, never in the authored graph."""
    c = cfg()
    tpl = c["fetch_templates"]
    t = tpl[int(roller.draw({str(i): 1 for i in range(len(tpl))}, who="gravity", context="gravity: fetch template")[0])]
    if not leads_to:
        sides = [i for i, n in graph["nodes"].items() if domain(n) == "side"]
        leads_to = sides[int(roller.draw({str(i): 1 for i in range(len(sides))}, who="gravity", context="gravity: fetch leads to")[0])] if sides else None
    g = {"id": f"gen:F{st['next_gen']}", "text": t["text"].format(npc=npc, place=place), "npc": npc, "place": place, "leads_to": leads_to, "state": "offered"}
    st["next_gen"] += 1
    st["generated"].append(g)
    _log(st, f"generated {g['id']}")
    return g


# ---------------------------------------------------------------- hooks
def on_emit(ctx, command, raw_facts, out=None):
    """Counts beats and watches quest progress. Adds out['gravity'] when pressure is due. Never raises."""
    try:
        if not gated() or (out or {}).get("ok") is False or command not in cfg()["beat_commands"]:
            return
        a = getattr(ctx, "args", None)
        stt = getattr(ctx, "st", None) or {}
        game = (stt.get("campaign") or {}).get("game") or {}
        if not game:
            try:
                game = (ctx.store.load().get("campaign") or {}).get("game") or {}
            except Exception:
                game = {}
        if game.get("_selftest"):
            return
        rest = list(getattr(a, "rest", None) or [])
        if command == "quests" and (not rest or rest[0] != "mark"):
            return
        if command == "affinity" and getattr(a, "action", None) != "decide":
            return
        st = load()
        if command == "quests":
            g = Q.load_graph() or {"nodes": {}}
            nid, state = (rest + [None, None])[1:3]
            n = g["nodes"].get(nid)
            if n and domain(n) and state in ("active", "branched", "resolved"):
                if state != "resolved":
                    set_focus(st, nid)
                elif st.get("focus") == nid:
                    st["focus"], st["on_focus"] = None, 0
                progress(st, domain(n))
                save(st)
            return
        if beat(st, game.get("t")):
            graph = Q.load_graph()
            if graph:
                lv, _ = level_now(st, focus_domain(st, graph))
                if lv and lv != st.get("level") or (lv and not st.get("pending")):
                    qs = Q.load_state()
                    import affinity as AF
                    p = due(st, graph, qs, Q.World(game, stt, qs=qs), AF.roller())
                    if p and out is not None:
                        out["gravity"] = p
            save(st)
    except Exception as e:
        if out is not None:
            out["gravity_error"] = str(e)[:160]


def run(args, g, st0):
    if not gated():
        return {"ok": False, "summary": "gravity isn't enabled in this campaign", "facts": []}
    verb = (args or ["status"])[0]
    r = args[1:]
    st, qs = load(), Q.load_state()
    graph = Q.load_graph()
    if not graph:
        return {"ok": False, "summary": "this campaign has no quest graph", "facts": []}
    w = Q.World(g, st0, qs=qs)
    import affinity as AF
    if verb == "status":
        dom = focus_domain(st, graph)
        lv, why = level_now(st, dom)
        return {"ok": True, "summary": f"focus {st['focus'] or 'free roam'} ({dom}); {st['since_main']} beats since main progress; pressure {lv or 'none'}", "dm_only": True, "facts": [],
                "counts": counts(graph), "level": lv, "why": why, "pending": st.get("pending"), "generated": st["generated"]}
    if verb == "due":
        p = due(st, graph, qs, w, AF.roller())
        save(st)
        return {"ok": True, "summary": f"{p['level']} from {p['source']}" if p else "no pressure due", "dm_only": True, "facts": [p] if p else []}
    if verb == "focus":
        set_focus(st, r[0] if r and r[0] != "free" else None)
        save(st)
        return {"ok": True, "summary": f"focus {st['focus'] or 'free roam'}", "facts": []}
    if verb == "beat":
        beat(st, force=True)
        save(st)
        return {"ok": True, "summary": f"beat {st['beats']}", "facts": []}
    if verb == "ack":
        p = ack(st, r[0] if r else "delivered")
        save(st)
        return {"ok": bool(p), "summary": "acknowledged" if p else "nothing pending", "facts": []}
    if verb == "check":
        bad = check(graph)
        return {"ok": not bad, "summary": f"{len(bad)} ladder problems" if bad else "ladder sound", "problems": bad, "counts": counts(graph), "facts": []}
    if verb == "fetch":
        if len(r) < 2:
            return {"ok": False, "summary": "usage: gravity fetch \"<npc>\" \"<place>\" [leads_to]", "facts": []}
        x = gen_fetch(st, graph, AF.roller(), r[0], r[1], r[2] if len(r) > 2 else None)
        set_focus(st, x["id"])
        save(st)
        return {"ok": True, "summary": x["text"], "dm_only": True, "facts": [x]}
    if verb == "fetch-done":
        for x in st["generated"]:
            if x["id"] == r[0]:
                x["state"] = "done"
                if st.get("focus") == x["id"]:
                    st["focus"], st["on_focus"] = None, 0
                progress(st, "fetch")
                save(st)
                return {"ok": True, "summary": f"{x['id']} done; leads to {x.get('leads_to')}", "facts": []}
        return {"ok": False, "summary": f"no generated job {r[:1]}", "facts": []}
    return {"ok": False, "summary": "usage: gravity status|due|focus <id>|beat|ack [ignored|obeyed]|check|fetch <npc> <place>|fetch-done <id>", "facts": []}
