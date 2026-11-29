#!/usr/bin/env python3.11
"""pxp_cli.py (FB-139, Agent C): the CLI verbs of Pursuit XP.  New verbs, none of them `pursuit` (that is FB-104's fled-creature ledger):  pxp | practice | bounty.
Registered from cli_v2.register in one small hunk.  Every verb refuses politely while pursuit_xp.enabled is off."""
import json
import xp_channels as XC
import pursuit_xp as PX
import practice as PR
import bounty as BT

OFF = "Pursuit XP is off for this campaign (data/xp_config.json pursuit_xp.enabled, or the campaign's campaign_cfg.json pursuit_xp {enabled: true}). Nothing was changed."


def register(add, sess_of, out):
    def wrap(name, fn):
        def cmd(ctx, a):
            sess = sess_of(ctx)
            if not XC.enabled():
                return out(ctx, name, {"ok": False, "summary": OFF, "facts": []})
            try:
                with sess.mutate(name) as st:
                    g = sess.game(st)
                    g.setdefault("xp", __import__("xp").new_ledger(sess.party_level(g)))
                    res = fn(sess, g, a, XC.cfg())
            except (PX.PxpError, BT.BountyError, ValueError, KeyError) as e:
                return out(ctx, name, {"ok": False, "summary": f"{name}: {e}", "facts": []})
            return out(ctx, name, res)
        return cmd

    s = add("pxp", wrap("pxp", _pxp), help="FB-139 Pursuit XP (opt-in): declare|list|show|progress|resolve|link|threat|event|today|status|levelup|config  (NOT the fled-creature `pursuit`)")
    s.add_argument("rest", nargs="*")
    for f, kw in (("--tier", {}), ("--stake", {}), ("--distance", {}), ("--risk", {}), ("--time", {}), ("--kind", {}), ("--node", {}), ("--grade", {}), ("--method", {}), ("--note", {"default": ""}),
                  ("--cr", {}), ("--who", {}), ("--optional-total", {"type": int, "default": 0}), ("--count", {"type": int, "default": 1}), ("--xp", {"type": int})):
        s.add_argument(f, **kw)
    s.add_argument("--optional", action="store_true", help="progress: one optional objective done")
    s = add("practice", wrap("practice", _practice), help="FB-139 practice marks per character (status [who]|add <who> <skill> [n]|top <who> <skill> proficiency|expertise_lite|catalog)")
    s.add_argument("rest", nargs="*")
    s = add("bounty", wrap("bounty", _bounty), help="FB-139 bounty board (board <town> [--size hamlet|village|town|city|port]|list|show <id>|accept|decline|investigate|complete|fail|tick|spoken <name>|seeds)")
    s.add_argument("rest", nargs="*")
    for f, kw in (("--size", {"default": "town"}), ("--n", {"type": int}), ("--stake", {"default": "medium"}), ("--mod", {"type": int, "default": 0}), ("--clue", {}), ("--method", {"default": "fight"}),
                  ("--grade", {"default": "full"}), ("--hold", {}), ("--note", {"default": ""})):
        s.add_argument(f, **kw)
    s.add_argument("--found", action="store_true"); s.add_argument("--new-visit", action="store_true"); s.add_argument("--all", action="store_true")


def _res(summary, facts=None, **kw):
    return {"ok": True, "summary": summary, "facts": facts or [], **kw}


def _pxp(sess, g, a, c):
    rest = list(a.rest)
    sub = rest[0] if rest else "status"
    arg = rest[1:]
    led = g["xp"]
    if sub == "declare":
        title = " ".join(arg) or a.note
        if not title or not a.tier:
            raise PX.PxpError("usage: pxp declare <title> --tier minor|standard|major|milestone [--stake low|medium|high] [--distance here|near|far|remote] [--risk low|moderate|high|extreme] [--time hours|day|days|weeks] [--optional-total N] [--kind K] [--node ID]")
        p = PX.declare(g, title, a.tier, a.stake or "medium", kind=a.kind, distance=a.distance or "near", risk=a.risk or "low", time=a.time or "hours", optional=a.optional_total, node=a.node, c=c)
        return _res(f"{p['id']}: {p['title']}. {PX.range_text(p['range'])}", [{"type": "PURSUIT_DECLARED", **PX.player_view(p), "text": PX.range_text(p["range"])}])
    if sub == "list":
        return _res(f"{len(PX.listing(g))} pursuits", [], pursuits=PX.listing(g))
    if sub == "show":
        p = PX._get(g, arg[0])
        return _res(PX.range_text(p["range"]), [], pursuit={**PX.player_view(p), "notes": p["notes"], "kind": p["kind"]})
    if sub == "progress":
        p = PX.progress(g, arg[0], optional=a.optional, note=a.note)
        return _res(f"{p['id']} progress noted", [], pursuit=PX.player_view(p))
    if sub == "link":
        p = PX._get(g, arg[0]); p["node"] = a.node
        return _res(f"{p['id']} linked to quest node {a.node}", [])
    if sub == "resolve":
        p, f = PX.resolve(g, arg[0], a.grade or "full", method=a.method, note=a.note, c=c)
        line = XC.today_summary(g, c)
        return _res(f"{p['id']} {p['state']} ({f['grade']}): +{f['awarded']} XP" + (f" (reduced: {', '.join(f['reductions'])})" if f["reductions"] else ""), [f], today=line)
    if sub == "threat":
        f = PX.threat(g, a.method or "talk", cr=a.cr, count=a.count, raw_xp=a.xp, note=a.note, c=c)
        return _res(f"resolution by {f['method']}: +{f['awarded']} XP", [f])
    if sub == "event":
        if len(arg) < 2:
            raise PX.PxpError("usage: pxp event <crew|discovery|bonds> <kind> [--who X] [--note ...]")
        f = PX.event(g, arg[0], arg[1], who=a.who, note=a.note, c=c)
        return _res(f"{arg[0]}/{arg[1]}: +{f['awarded']} XP" + (f" ({', '.join(f['reductions'])})" if f["reductions"] else ""), [f])
    if sub == "today":
        line = XC.today_summary(g, c)
        return _res(line or "Nothing earned yet today.", [], today=line)
    if sub == "status":
        rep = XC.channel_report(led, c)
        import xp as XP
        return _res(f"level {rep['level']}, {led['xp']} XP; {rep['gap']} to the next level (table {'retuned' if XC.xp_table() else 'SRD'})", [], channels=rep["channels"], xp=led["xp"], gap=rep["gap"],
                    levelup_flag=XC.state(g)["levelup_flag"], pace=XC.state(g)["day"].get(str(XC.day_of(g))))
    if sub == "levelup":
        px = XC.state(g)
        if arg and arg[0] == "ack":
            px["levelup_flag"] = None
            return _res("level-up flag cleared (sheets were not touched)", [])
        return _res(json.dumps(px["levelup_flag"]) if px["levelup_flag"] else "no level-up pending", [], levelup_flag=px["levelup_flag"])
    if sub == "config":
        return _res("config", [], config={k: v for k, v in c.items() if k not in ("cr_xp",)})
    raise PX.PxpError("pxp: declare|list|show|progress|resolve|link|threat|event|today|status|levelup|config")


def _practice(sess, g, a, c):
    rest = list(a.rest)
    sub = rest[0] if rest else "status"
    if sub == "status":
        st = PR.status(g, rest[1] if len(rest) > 1 else None)
        return _res(f"{len(st['characters'])} characters with marks; {st['pending_marks']} marks awaiting the next rest", [], **st)
    if sub == "add":
        who, skill = rest[1], rest[2]
        n = int(rest[3]) if len(rest) > 3 else 1
        added, un = PR.add_marks(g, c, who, skill, n)
        return _res(f"{who} {skill}: +{added} marks", [{"type": "PRACTICE", "who": who, "skill": skill, "marks_added": added, "unlocked": un}])
    if sub == "top":
        r = PR.set_top(g, rest[1], rest[2], rest[3])
        return _res(f"{rest[1]} {rest[2]}: mastery step recorded as {rest[3]} (the sheet is NOT edited; apply it by hand)", [])
    if sub == "catalog":
        cat = PR.catalog()
        return _res(f"{len(cat['skills'])} skills; perks at {cat['thresholds']} marks, top step at {cat['top_threshold']}", [], catalog=cat)
    raise PX.PxpError("practice: status [who] | add <who> <skill> [n] | top <who> <skill> proficiency|expertise_lite | catalog")


def _bounty(sess, g, a, c):
    rest = list(a.rest)
    sub = rest[0] if rest else "list"
    dm = bool(sess_dm(a))
    sid = c.get("_sid")
    level, size = sess.party_level(g), max(2, len(g.get("party") or []))
    if sub == "board":
        town = " ".join(rest[1:]) or "the town"
        offers, board = BT.generate_board(g, sess.roller, town, a.size, level, size, n=a.n, sid=sid, force=a.new_visit, c=c)
        facts = [{"type": "BOUNTY_OFFER", **BT.player_view(o)} for o in offers]
        facts += [{"type": "BOUNTY_DM", "dm_only": True, **BT.dm_view(o)} for o in offers]
        sess.log("FACT", data={"bounty_board": {"town": town, "seed": board["seed"], "offers": [o["id"] for o in offers]}}, dm=True)
        return _res(f"{len(offers)} offers in {town}: " + "; ".join(f"{o['id']} {o['pitcher']['name']} wants {o['target']['label']}" for o in offers), facts)
    if sub == "list":
        return _res(f"{len(BT.listing(g))} bounties", [], bounties=BT.listing(g, None if a.all else BT.OPEN))
    if sub == "spoken":
        names = BT.spoken(g, " ".join(rest[1:]) or None)
        return _res(f"spoken in play: {names or 'nothing yet'}", [])
    if sub == "seeds":
        T = BT.tables(sid)
        return _res("optional side-quest seeds that are unlocked", [], seeds=[p for p in T.get("extra_pursuits", []) if BT._known(g, p.get("requires_spoken"))])
    if sub == "tick":
        return _res(f"expired: {BT.expire_check(g) or 'none'}", [])
    oid = rest[1] if len(rest) > 1 else None
    if sub == "show":
        o = BT._get(g, oid)
        facts = [{"type": "BOUNTY_OFFER", **BT.player_view(o)}, {"type": "BOUNTY_DM", "dm_only": True, **BT.dm_view(o)}]
        return _res(f"{o['id']} {o['state']}", facts)
    if sub == "accept":
        o, p = BT.accept(g, oid, a.stake, c=c)
        return _res(f"{oid} accepted as pursuit {p['id']}. {PX.range_text(p['range'])} Reward {o['gp']} gp.", [{"type": "BOUNTY_ACCEPTED", **BT.player_view(o), "pursuit": p["id"]}])
    if sub == "decline":
        o = BT.decline(g, oid)
        return _res(f"{oid} declined", [])
    if sub == "investigate":
        o, cl, r = BT.investigate(g, oid, sess.roller, a.mod, a.clue, a.found)
        if cl is None:
            return _res(r["note"], [])
        facts = [{"type": "BOUNTY_CLUE", "bounty": oid, "known": cl["text"] if r["ok"] else None, "where": cl["where"], "success": r["ok"]}]
        if r.get("roll"):
            facts.append({"type": "BOUNTY_ROLL", "dm_only": True, **r["roll"], "clue": cl["id"], "skill": cl["skill"]})
        return _res(("Lead found: " + cl["text"]) if r["ok"] else "Nothing useful turns up yet.", facts)
    if sub == "complete":
        o, f, pay = BT.complete(g, oid, a.method, a.grade, a.hold, a.note, c=c)
        line = XC.today_summary(g, c)
        return _res(f"{oid} completed by {a.method} ({a.grade}): +{f['awarded']} XP; coin: {pay}", [f], payout=pay, today=line)
    if sub == "fail":
        o, f = BT.fail(g, oid, a.note, c=c)
        return _res(f"{oid} failed: +{f['awarded']} XP (fail-forward)", [f])
    raise PX.PxpError("bounty: board <town> | list | show <id> | accept <id> | decline <id> | investigate <id> [--mod N] [--found] | complete <id> --method M | fail <id> | tick")


def sess_dm(a):
    return getattr(a, "dm", False)
