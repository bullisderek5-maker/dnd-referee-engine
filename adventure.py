#!/usr/bin/env python3.11
"""adventure.py (DMG-2024 build, area 4, GENERAL, every campaign): the ADVENTURE ARCHITECT.  ONE adventure object that director.py and planner.py read.

Shape:  premise -> conflict (who/what wants something, how, and a CLOCK that fills offscreen) -> situations by level (each a scene with a kind,
an OBJECTIVE, OBSTACLES that each have 2+ ROUTES of different kinds (social / exploration / combat), a SPOTLIGHT list of player types and a
TENSION target) -> HOOKS (patron / supernatural / happenstance) -> a CLIMAX -> a DENOUEMENT with rewards (XP, treasure via treasure.py, story).

  * new(premise, conflict, levels, ...)   a skeleton (situations sized by the level span, a default tension curve, one hook slot per kind)
  * validate(adv, prof)                   the DM checklist as data: hooks, objectives, 2+ routes per obstacle, spotlight for every player type
                                           in the party, tension rising to the climax, denouement + rewards.  Returns gaps, never refuses.
  * run state (game.dmg.adventure)        active adventure id, situation statuses, hooks taken, clock fill, log
  * director_view(g) / planner_view(g)    what the director (drift/pivot) and the planner (lookahead) read: the next open situation, its
                                           tension target, open obstacles with their routes, the conflict clock, untaken hooks as pivot carriers.
Storage: authored adventures live in <scope dir>/adventures/<id>.json (DM-only).  A draft (provisional: true) is a proposal for the DM.
Per campaign: dmg_profile.json adventure {active, hook_seeds {kind: [...]}, notes}.
CLI: cli.py adventure list | show [id] | validate [id] | start <id> | mark <situation> open|done|skipped | hook <hook#> | clock [+n] | next |
     new <id> --premise ... --conflict ... --levels 6-7 [--title]"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "105-109", "section": "Lay Out the Premise"},
    {"pages": "110-111", "section": "Draw In the Players"},
    {"pages": "112-119", "section": "Plan Encounters"},
    {"pages": "120-121", "section": "Bring It to an End"},
    {"pages": "122-125", "section": "Adventure Examples"},
]
import copy, json, os

import common, dice, dmgprofile as DP


def T():
    return DP.table("adventure")


def dirs(sid=None):
    sid = sid or DP.active_scope()
    out = []
    if sid:
        out.append(os.path.join(dice.data_dir(), "world", "campaigns", sid, "adventures"))
        st = common.static_path("world", "campaigns", sid, "adventures")
        if st not in out:
            out.append(st)
    return out


def listing(sid=None):
    seen = {}
    for d in dirs(sid):
        if os.path.isdir(d):
            for f in sorted(os.listdir(d)):
                if f.endswith(".json") and f[:-5] not in seen:
                    seen[f[:-5]] = os.path.join(d, f)
    return seen


def load(aid, sid=None):
    p = listing(sid).get(aid)
    if not p:
        raise KeyError(f"adventure {aid!r} not found for {sid or DP.active_scope()}")
    with open(p, encoding="utf8") as fh:
        return json.load(fh)


def save(adv, root):
    os.makedirs(root, exist_ok=True)
    p = os.path.join(root, adv["id"] + ".json")
    if os.path.exists(p):
        import shutil
        shutil.copy(p, p + ".bak")
    common.atomic_write_json(p, adv)
    return p


def new(aid, premise, conflict, levels=(1, 1), title=None, sid=None, prof=None):
    prof = prof or DP.load(sid)
    lo, hi = int(levels[0]), int(levels[-1])
    n = T()["situations_by_span"].get(str(max(1, min(3, hi - lo + 1))), 4)
    shape = T()["tension_shape"]
    rising = (shape["rising"] * 3)[: max(0, n - 3)]
    curve = [shape["opening"]] + rising + [shape["climax"], shape["denouement"]]
    sits = []
    for i, t in enumerate(curve):
        role = "opening" if i == 0 else "climax" if i == len(curve) - 2 else "denouement" if i == len(curve) - 1 else "rising"
        sits.append({"id": f"s{i + 1}", "name": f"({role})", "role": role, "level": lo + (hi - lo) * i // max(1, len(curve) - 1), "kind": "mixed",
                     "objective": None, "obstacles": [], "spotlight": [], "tension": t, "rewards": {}})
    seeds = ((prof.get("adventure") or {}).get("hook_seeds") or {})
    hooks = [{"kind": k, "text": (seeds.get(k) or [None])[0], "carrier": None} for k in T()["hook_kinds"]]
    return {"id": aid, "title": title or aid.replace("_", " ").title(), "scope": prof.get("scope"), "status": "draft", "provisional": True,
            "premise": premise, "conflict": {"force": conflict, "goal": None, "method": None, "clock": {"name": "conflict", "segments": 6, "filled": 0}},
            "levels": [lo, hi], "hooks": hooks, "situations": sits, "climax": sits[-2]["id"], "denouement": {"text": None, "rewards": {"xp": None, "treasure": None, "story": []}}}


def party_types(prof):
    pt = (prof.get("party") or {}).get("player_types") or {}
    return sorted({t for v in pt.values() for t in v})


def validate(adv, prof=None):
    prof = prof or DP.load(adv.get("scope"))
    gaps = []
    kinds = {h["kind"] for h in adv.get("hooks", []) if h.get("text")}
    if not kinds:
        gaps.append("no hook is written: give at least one (patron / supernatural / happenstance)")
    elif len(kinds) < 2:
        gaps.append(f"only a {next(iter(kinds))} hook: add a second kind so a party that ignores one still finds the adventure")
    if not (adv.get("conflict") or {}).get("force"):
        gaps.append("the conflict has no force (who or what wants something)")
    sits = adv.get("situations", [])
    covered = set()
    for s in sits:
        if s["role"] != "denouement" and not s.get("objective"):
            gaps.append(f"{s['id']}: no objective")
        if s.get("objective") and s["objective"] not in T()["objectives"]:
            gaps.append(f"{s['id']}: objective {s['objective']!r} is not one of {', '.join(T()['objectives'])}")
        for ob in s.get("obstacles", []):
            r = {k for k, v in (ob.get("routes") or {}).items() if v}
            if len(r) < 2:
                gaps.append(f"{s['id']}/{ob.get('id')}: only {len(r)} route(s); every obstacle needs 2+ of social / exploration / combat")
        if s["role"] not in ("denouement",) and not s.get("obstacles"):
            gaps.append(f"{s['id']}: no obstacle")
        covered |= set(s.get("spotlight") or []) | set(T()["kind_spotlight"].get(s.get("kind"), []))
    missing = [t for t in party_types(prof) if t not in covered]
    if missing:
        gaps.append(f"spotlight never lands on: {', '.join(missing)}")
    t = [s["tension"] for s in sits]
    ci = next((i for i, s in enumerate(sits) if s["id"] == adv.get("climax")), len(sits) - 2)
    if t and t[ci] != max(t):
        gaps.append("the climax is not the tensest situation")
    dips = sum(1 for i in range(1, ci + 1) if t[i] < t[i - 1])
    if dips > 1:
        gaps.append(f"tension dips {dips} times before the climax (one breather is fine)")
    den = adv.get("denouement") or {}
    if not den.get("text"):
        gaps.append("no denouement written")
    rw = den.get("rewards") or {}
    if not (rw.get("treasure") or rw.get("story") or rw.get("xp")):
        gaps.append("the denouement pays nothing (XP, treasure or story)")
    return {"id": adv["id"], "ok": not gaps, "gaps": gaps, "player_types": party_types(prof), "spotlight_covered": sorted(covered)}


# ------------------------------------------------------------------ run state
def rstate(g):
    return DP.state(g, "adventure")


def start(g, aid, sid=None):
    adv = load(aid, sid)
    st = rstate(g)
    st["active"] = aid
    st.setdefault("runs", {}).setdefault(aid, {"situations": {s["id"]: "open" for s in adv["situations"]}, "hooks_taken": [], "clock": adv["conflict"]["clock"].get("filled", 0), "log": []})
    return st["runs"][aid]


def _run(g, aid=None):
    st = DP.peek_state(g, "adventure")
    aid = aid or st.get("active")
    return aid, (st.get("runs") or {}).get(aid)


def mark(g, sit, status, aid=None):
    aid, run = _run(g, aid)
    if not run:
        raise ValueError("no active adventure (adventure start <id>)")
    if sit not in run["situations"]:
        raise KeyError(f"no situation {sit} in {aid}")
    run["situations"][sit] = status
    run["log"].append({"t": g.get("t"), "situation": sit, "status": status})
    return run


def tick(g, n=1, aid=None, sid=None):
    aid, run = _run(g, aid)
    if not run:
        raise ValueError("no active adventure")
    adv = load(aid, sid)
    segs = adv["conflict"]["clock"].get("segments", 6)
    run["clock"] = min(segs, run["clock"] + n)
    return {"clock": run["clock"], "segments": segs, "full": run["clock"] >= segs}


def director_view(g, sid=None):
    aid, run = _run(g)
    if not aid or not run:
        return None
    try:
        adv = load(aid, sid)
    except KeyError:
        return None
    nxt = next((s for s in adv["situations"] if run["situations"].get(s["id"]) == "open"), None)
    hooks = [h for i, h in enumerate(adv.get("hooks", [])) if h.get("text") and i not in run["hooks_taken"]]
    return {"adventure": aid, "title": adv["title"], "next": {k: nxt.get(k) for k in ("id", "name", "kind", "objective", "tension", "spotlight")} if nxt else None,
            "open_obstacles": [{"id": o.get("id"), "text": o.get("text"), "routes": o.get("routes")} for o in (nxt or {}).get("obstacles", [])],
            "conflict_clock": f"{run['clock']}/{adv['conflict']['clock'].get('segments', 6)}", "untaken_hooks_as_carriers": hooks,
            "done": [k for k, v in run["situations"].items() if v == "done"], "provisional": adv.get("provisional", False)}


def planner_view(g, sid=None, prof=None):
    v = director_view(g, sid)
    if not v or not v["next"]:
        return v
    prof = prof or DP.load(sid)
    lvl = (prof.get("party") or {}).get("level") or 1
    adv = load(v["adventure"], sid)
    nxt = next(s for s in adv["situations"] if s["id"] == v["next"]["id"])
    stage = {"situation": nxt["id"], "needs": []}
    if nxt.get("kind") in ("combat", "mixed"):
        try:
            import budget
            size = (prof.get("party") or {}).get("size") or 4
            stage["xp_budget"] = {b: budget.party_budget(lvl, size, b) for b in ("low", "moderate", "high")}
        except Exception:
            stage["xp_budget"] = None
        stage["needs"].append("an encounter (budget.py) with the situation's objective, motivations (encounter-run) and a reinforcement plan")
    if nxt.get("role") == "climax":
        stage["needs"].append(f"the climax hoard: treasure hoard --level {lvl} --theme {(prof.get('treasure') or {}).get('default_theme')}")
    for ob in nxt.get("obstacles", []):
        stage["needs"].append(f"obstacle {ob.get('id')}: DCs from the ladder for each route ({', '.join(k for k, x in (ob.get('routes') or {}).items() if x)})")
    return {**v, "stage": stage}


# ------------------------------------------------------------------ CLI
def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "adventure", res)
    act, rest = (a.rest or ["next"])[0], (a.rest or [])[1:]
    prof = DP.load()
    try:
        if act == "list":
            return out({"ok": True, "summary": f"{len(listing())} adventures", "facts": [], "adventures": sorted(listing())})
        st, g = s.peek()
        aid = rest[0] if rest else DP.peek_state(g, "adventure").get("active") or (prof.get("adventure") or {}).get("active")
        if act in ("show", "validate"):
            adv = load(aid)
            res = {"adventure": adv} if act == "show" else validate(adv, prof)
            return out({"ok": True, "summary": f"{aid}: " + ("valid" if act == "validate" and res["ok"] else f"{len(res.get('gaps', []))} gaps" if act == "validate" else adv["title"]),
                        "facts": [{"type": "ADVENTURE", "dm_only": True, "id": aid}], **res})
        if act == "next":
            v = planner_view(g, prof=prof)
            return out({"ok": True, "summary": f"next: {v['next']['id']} {v['next']['name']}" if v and v.get("next") else "no active adventure (adventure start <id>)", "facts": [{"type": "ADVENTURE_NEXT", "dm_only": True, **(v or {})}], "view": v})
        if act == "new":
            lv = [int(x) for x in (a.levels or "1-1").split("-")]
            adv = new(rest[0], a.premise or "", a.conflict or "", lv, a.title, prof=prof)
            p = save(adv, dirs()[0])
            return out({"ok": True, "summary": f"draft adventure {rest[0]} written ({len(adv['situations'])} situations); fill it, then validate", "facts": [], "path": p, "validate": validate(adv, prof)})
        with s.mutate("adventure") as st2:
            g2 = s.game(st2)
            if act == "start":
                r = start(g2, rest[0])
            elif act == "mark":
                r = mark(g2, rest[0], rest[1])
            elif act == "hook":
                aid2, run = _run(g2)
                run["hooks_taken"].append(int(rest[0])); r = run
            elif act == "clock":
                r = tick(g2, int(rest[0]) if rest else 1)
            else:
                raise ValueError("usage: adventure list|show|validate|next|new|start|mark|hook|clock")
        return out({"ok": True, "summary": f"adventure {act}", "facts": [{"type": "ADVENTURE_" + act.upper(), "dm_only": True}], "state": r})
    except (KeyError, ValueError, IndexError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})


def register(add):
    s = add("adventure", cmd, help="DMG-2024 area 4 (DM-only): adventure architect: list | show|validate [id] | next | new <id> --premise --conflict --levels a-b | start <id> | mark <situation> open|done|skipped | hook <n> | clock [n]")
    s.add_argument("rest", nargs="*"); s.add_argument("--premise"); s.add_argument("--conflict"); s.add_argument("--levels"); s.add_argument("--title")
