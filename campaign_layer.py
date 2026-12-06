#!/usr/bin/env python3.11
"""campaign_layer.py (DMG-2024 build, area 5, GENERAL, every campaign): the CAMPAIGN LAYER above single adventures.

  * CONFLICTS ON CLOCKS   campaign-scale forces (authored per campaign: dmg_profile campaign_layer.conflicts) each own a clock of N segments
                          that ticks OFFSCREEN: every tick_days of game time a logged chance fills one segment; filling a stage threshold surfaces
                          the stage's consequence (DM-only).  `advance(g, roller, days)` on command; with campaign_layer.auto_tick ON the clock.py
                          time hook ticks them as days pass (default OFF: the DM's call).
  * STYLE                 episodic / serial / mixed: what an adventure's denouement must do (resolve its conflict / leave a thread).
  * PERSONAL THREADS      one per PC (goal, tie to the world, next beat, steps); the parity test demands one for every PC in the party.
  * DOWNTIME              activities between adventures (buy/sell magic items, carousing, crafting, research, training, working, recuperating,
                          religious service, scribing, bastion turn, pursue a thread): days, lifestyle cost (SRD 5.1 daily rates), a check
                          against the ladder and an outcome by margin (adjudicate.consequence).
  * JOURNAL               campaign milestones (player-safe or DM-only), append-only.
  * ENDINGS               authored ending conditions (flags set, clocks full, adventures done) the engine can check.
State: game.dmg.campaign_layer {clocks, threads, downtime, journal}.  CLI: cli.py campaign-layer status | conflicts | tick <id> [n] | advance <days> |
     thread <pc> [step] | downtime <who> <activity> [--days N --lifestyle L --d20 N --mod N] | journal [add <kind> <text> --dm] | endings | style"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "127-128", "section": "Your Campaign Journal"},
    {"pages": "131", "section": "Campaign Conflicts"},
    {"pages": "139-142", "section": "Plan Adventures"},
    {"pages": "139", "section": "Episodes and Serials"},
    {"pages": "142", "section": "Time in the Campaign"},
    {"pages": "142", "section": "Ending a Campaign"},
    {"pages": "48-49", "section": "Character Advancement"},
]
import common, dmgprofile as DP


def T():
    return DP.table("campaign_layer")


def section(prof=None):
    return (prof or DP.load()).get("campaign_layer") or {}


def st(g):
    return DP.state(g, "campaign_layer")


def clocks(g, prof=None):
    """Clock state per authored conflict (created lazily from the profile)."""
    cl = st(g).setdefault("clocks", {})
    for c in section(prof).get("conflicts", []):
        cl.setdefault(c["id"], {"filled": int(c.get("start", 0)), "segments": int(c.get("segments") or T()["clock"]["default_segments"]), "days_banked": 0.0, "log": []})
    return cl


def _stage_hits(conf, before, after):
    return [s for s in conf.get("stages", []) if before < int(s["at"]) <= after]


def tick(g, cid, n=1, prof=None, why="manual"):
    conf = next((c for c in section(prof).get("conflicts", []) if c["id"] == cid), None)
    if not conf:
        raise KeyError(f"no campaign conflict {cid!r}; authored: {', '.join(c['id'] for c in section(prof).get('conflicts', []))}")
    c = clocks(g, prof)[cid]
    before = c["filled"]
    c["filled"] = min(c["segments"], before + int(n))
    hits = _stage_hits(conf, before, c["filled"])
    c["log"].append({"t": g.get("t"), "from": before, "to": c["filled"], "why": why})
    return {"conflict": cid, "from": before, "to": c["filled"], "segments": c["segments"], "full": c["filled"] >= c["segments"], "stages": hits, "force": conf.get("force")}


def advance(g, roller, days, prof=None):
    """Offscreen time: each conflict banks days; each full tick_days interval is one logged chance to fill a segment."""
    out = []
    for conf in section(prof).get("conflicts", []):
        c = clocks(g, prof)[conf["id"]]
        if c["filled"] >= c["segments"]:
            continue
        every = float(conf.get("tick_days") or T()["clock"]["default_tick_days"])
        p = float(conf.get("chance", T()["clock"]["default_chance"]))
        c["days_banked"] += float(days)
        while c["days_banked"] >= every:
            c["days_banked"] -= every
            if DP.chance(roller, p, f"campaign conflict '{conf['id']}' advances offscreen", "campaign"):
                out.append(tick(g, conf["id"], 1, prof, why=f"offscreen ({every:g} days)"))
    return out


def on_time(game, t0, t1, roller):
    """clock.py hook: ticks the campaign conflicts as whole days pass, ONLY when campaign_layer.auto_tick is on for the active campaign."""
    prof = DP.load()
    if not (DP.enabled("campaign_layer", prof=prof) and section(prof).get("auto_tick")):
        return []
    days = (int(t1) // 86400) - (int(t0) // 86400)
    if days <= 0:
        return []
    return [{"type": "CAMPAIGN_CLOCK", "dm_only": True, **r} for r in advance(game, roller, days, prof)]


def style_check(adv, prof=None):
    style = section(prof).get("style") or "mixed"
    rule = T()["styles"][style]
    den = adv.get("denouement") or {}
    threads = (den.get("rewards") or {}).get("story") or []
    text = (den.get("text") or "").lower()
    leaves = bool(threads) or any(w in text for w in ("points onward", "next", "thread", "finally matter", "returns", "waits"))
    ok = rule["denouement_must"] != "leave_thread" or leaves
    return {"style": style, "rule": rule["rule"], "ok": ok, "note": None if ok else "a serial campaign's denouement must leave a thread into the next adventure"}


# ------------------------------------------------------------------ personal threads
def threads(g, prof=None):
    auth = section(prof).get("pc_threads") or {}
    stt = st(g).setdefault("threads", {})
    out = {}
    for pc, th in auth.items():
        s = stt.setdefault(pc, {"step": 0, "log": []})
        steps = th.get("steps") or []
        out[pc] = {**th, "step": s["step"], "next": steps[s["step"]] if s["step"] < len(steps) else None, "complete": s["step"] >= len(steps) and bool(steps)}
    return out


def thread_step(g, pc, note="", prof=None):
    if pc not in (section(prof).get("pc_threads") or {}):
        raise KeyError(f"{pc} has no personal thread authored")
    s = st(g).setdefault("threads", {}).setdefault(pc, {"step": 0, "log": []})
    s["step"] += 1
    s["log"].append({"t": g.get("t"), "note": note})
    return threads(g, prof)[pc]


# ------------------------------------------------------------------ downtime
def downtime(g, roller, who, activity, days=None, lifestyle="modest", mod=0, d20=None, tier=None, prof=None):
    acts = T()["downtime"]["activities"]
    if activity not in acts:
        raise KeyError(f"downtime activities: {', '.join(acts)}")
    a = acts[activity]
    d = days if days is not None else (a["days"] if isinstance(a["days"], int) else 1)
    life = T()["lifestyle_gp_per_day"].get(lifestyle)
    if life is None:
        raise KeyError(f"lifestyles: {', '.join(k for k in T()['lifestyle_gp_per_day'] if not k.startswith('_'))}")
    rec = {"who": who, "activity": activity, "days": d, "lifestyle": lifestyle, "lifestyle_gp": round(life * d, 2), "activity_gp": a.get("cost_gp", 0), "result_rule": a["result"]}
    if a.get("check"):
        import adjudicate as AJ
        dc = AJ.dc(tier or a.get("tier") or "medium")["dc"]
        r = roller.roll(f"d20{int(mod):+d}" if mod else "d20", who=who, context=f"downtime {activity} ({a['check']}) DC {dc}")
        total = (int(d20) + int(mod)) if d20 is not None else r["total"]
        c = AJ.consequence(total - dc, prof)
        rec.update(check=a["check"], dc=dc, total=total, outcome=c["band"], menu=c["menu"])
    st(g).setdefault("downtime", []).append({**rec, "t": g.get("t")})
    return rec


# ------------------------------------------------------------------ journal + endings
def journal_add(g, kind, text, dm=False):
    if kind not in T()["journal_kinds"]:
        raise ValueError(f"journal kinds: {', '.join(T()['journal_kinds'])}")
    j = st(g).setdefault("journal", [])
    j.append({"n": len(j) + 1, "kind": kind, "text": text, "dm_only": bool(dm), "t": g.get("t")})
    return j[-1]


def journal(g, dm=False):
    return [e for e in DP.peek_state(g, "campaign_layer").get("journal", []) if dm or not e["dm_only"]]


def endings(g, prof=None):
    out = []
    flags = g.get("flags") or {}
    cl = DP.peek_state(g, "campaign_layer").get("clocks", {})
    runs = (DP.peek_state(g, "adventure").get("runs") or {})
    for e in section(prof).get("endings", []):
        cond = e.get("when") or {}
        met = []
        need = 0
        for f in cond.get("flags", []):
            need += 1; met.append(bool(flags.get(f)))
        for c in cond.get("clocks_full", []):
            need += 1; met.append(bool(cl.get(c)) and cl[c]["filled"] >= cl[c]["segments"])
        for a in cond.get("adventures_done", []):
            need += 1; met.append(bool(runs.get(a)) and all(v in ("done", "skipped") for v in runs[a]["situations"].values()))
        out.append({"id": e["id"], "kind": e.get("kind"), "text": e.get("text"), "conditions": need, "met": sum(met), "reached": need > 0 and all(met)})
    return out


# ------------------------------------------------------------------ CLI
def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "campaign-layer", res)
    act, rest = (a.rest or ["status"])[0], (a.rest or [])[1:]
    prof = DP.load()
    try:
        if act == "style":
            sty = section(prof).get("style") or "mixed"
            return out({"ok": True, "summary": f"style: {sty}", "facts": [], "style": sty, "rule": T()["styles"][sty]})
        with s.mutate("campaign-layer") as st2:
            g = s.game(st2)
            facts = []
            if act == "status":
                res = {"style": section(prof).get("style"), "clocks": clocks(g, prof), "threads": threads(g, prof), "endings": endings(g, prof), "journal": journal(g, dm=True)[-5:]}
                summ = f"{len(res['clocks'])} campaign clocks, {len(res['threads'])} personal threads"
            elif act == "conflicts":
                res = {"conflicts": section(prof).get("conflicts", []), "clocks": clocks(g, prof)}; summ = "campaign conflicts"
            elif act == "tick":
                res = tick(g, rest[0], int(rest[1]) if len(rest) > 1 else 1, prof); summ = f"{rest[0]}: {res['to']}/{res['segments']}"
                facts = [{"type": "CAMPAIGN_CLOCK", "dm_only": True, **res}]
            elif act == "advance":
                rows = advance(g, ctx.roller, float(rest[0]), prof)
                facts = [{"type": "CAMPAIGN_CLOCK", "dm_only": True, **r} for r in rows]
                res = {"ticked": rows}; summ = f"{len(rows)} conflict clock(s) advanced over {rest[0]} days"
            elif act == "thread":
                res = thread_step(g, rest[0], " ".join(rest[1:]), prof) if len(rest) > 1 else threads(g, prof).get(rest[0])
                summ = f"{rest[0]}'s thread"
            elif act == "downtime":
                res = downtime(g, ctx.roller, rest[0], rest[1], a.days, a.lifestyle or "modest", a.mod or 0, a.d20, a.tier, prof)
                summ = f"{rest[0]} downtime: {rest[1]} ({res['days']} days)" + (f" -> {res['outcome']}" if res.get("outcome") else "")
                facts = [{"type": "DOWNTIME", **res}]
            elif act == "journal":
                if rest and rest[0] == "add":
                    res = journal_add(g, rest[1], " ".join(rest[2:]), dm=a.dm_entry); summ = "journal entry added"
                else:
                    res = {"journal": journal(g, dm=ctx.args.dm)}; summ = f"{len(res['journal'])} journal entries"
            elif act == "endings":
                res = {"endings": endings(g, prof)}; summ = f"{sum(e['reached'] for e in res['endings'])} ending(s) reached"
            else:
                raise ValueError("usage: campaign-layer status|conflicts|tick <id> [n]|advance <days>|thread <pc> [note]|downtime <who> <activity>|journal [add <kind> <text> --dm-entry]|endings|style")
        return out({"ok": True, "summary": summ, "facts": facts, **(res if isinstance(res, dict) else {"result": res})})
    except (KeyError, ValueError, IndexError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})


def register(add):
    s = add("campaign-layer", cmd, help="DMG-2024 area 5: campaign conflicts on offscreen clocks, style, personal threads, downtime, journal, endings")
    s.add_argument("rest", nargs="*"); s.add_argument("--days", type=int); s.add_argument("--lifestyle"); s.add_argument("--mod", type=int); s.add_argument("--d20", type=int)
    s.add_argument("--tier"); s.add_argument("--dm-entry", dest="dm_entry", action="store_true")
