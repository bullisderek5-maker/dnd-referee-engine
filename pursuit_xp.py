#!/usr/bin/env python3.11
"""pursuit_xp.py (FB-139, Agent C): PURSUIT XP, the self-directed XP system.  OPT-IN (data/xp_config.json pursuit_xp.enabled, default false).  NOT the fled-creature `pursuit.py` (FB-104).

You DECLARE a pursuit (a goal you state or accept), pick a TIER (minor/standard/major/milestone, the existing xp_config percentages of the level gap) and a STAKE (low/medium/high).
The visible payout range is shown up front.  Effort (distance, risk, time, optional objectives, novelty) scales it; the OUTCOME is graded: full 100 percent, partial 60, fail-forward 25.
Every method of resolution pays.  Awards run through xp_channels.grant (day cap, channel soft caps, diminishing returns on repeats), so the pace guard holds.

CLI (`pxp`):  declare <title> --tier T --stake S [--distance --risk --time --optional N --kind K --node ID] | list | show <id> | progress <id> [--optional] [--note] | resolve <id> --grade G [--method M] [--note]
              | link <id> --node NODE | threat --cr 3 --count 2 [--xp N] --method talk|stealth|trick|trade|avoid|nonlethal [--note] | event <channel> <kind> [--who] [--note]
              | today | status | levelup [ack] | config
Automatic triggers (cli.emit hook `on_emit`): quest-node resolution (`quests mark <id> resolved|failed`), non-lethal encounter ends that paid no combat XP, rests (practice conversion + the 'Today you earned' line),
crew-pay and crew-motives events (crew channel), affinity decisions and companion arc beats (bonds, read-only), skill checks (practice marks).
"""
import json
import xp_channels as XC
import practice as PR


class PxpError(Exception):
    pass


# ---------------------------------------------------------------- the visible payout
def effort_mult(c, distance="near", risk="low", time="hours", optional=0, novelty=False):
    e = c["effort"]
    try:
        bonus = e["distance"][distance] + e["risk"][risk] + e["time"][time]
    except KeyError as k:
        raise PxpError(f"unknown effort tag {k}; distance {list(e['distance'])}, risk {list(e['risk'])}, time {list(e['time'])}")
    bonus += min(e["optional_max"], e["optional_each"] * max(0, int(optional)))
    if novelty:
        bonus += e["novelty"]
    return round(1 + min(e["cap"], bonus), 3)


def visible_range(led, c, tier, stake, extra_cap=None):
    base = XC.tier_xp(led, tier, c)
    sm = c["stakes"][stake]["mult"]
    lo = int(round(base * sm))
    hi = int(round(base * sm * (1 + c["effort"]["cap"])))
    return {"tier": tier, "stake": stake, "min": lo, "max": hi, "base": base,
            "grades": {k: v for k, v in c["grades"].items() if k != "abandon"}}


def range_text(r, title=""):
    return f"{r['tier'].capitalize()} pursuit, {r['stake']} stake: {r['min']} to {r['max']} XP for a full result (partial about {int(r['grades']['partial'] * 100)} percent, fail-forward about {int(r['grades']['fail_forward'] * 100)} percent)."


# ---------------------------------------------------------------- registry
def declare(g, title, tier, stake="medium", kind=None, distance="near", risk="low", time="hours", optional=0, node=None, bounty=None, source="declared", c=None):
    c = c or XC.cfg()
    if stake not in c["stakes"]:
        raise PxpError(f"stake must be one of {list(c['stakes'])}")
    XC.tier_pct(tier, c)
    px = XC.state(g)
    led = g.setdefault("xp", __import__("xp").new_ledger(g.get("party_level") or 1))
    kind = (kind or title).strip().lower()[:60]
    novelty = kind not in px["firsts"]
    pid = XC.next_id(px, "P")
    p = {"id": pid, "title": title, "tier": tier, "stake": stake, "kind": kind, "distance": distance, "risk": risk, "time": time, "optional_total": int(optional), "optional_done": 0,
         "node": node, "bounty": bounty, "source": source, "state": "open", "declared_day": XC.day_of(g), "novelty": novelty, "notes": []}
    p["effort"] = effort_mult(c, distance, risk, time, optional, novelty)
    p["range"] = visible_range(led, c, tier, stake)
    px["pursuits"][pid] = p
    return p


def _get(g, pid):
    p = XC.state(g)["pursuits"].get(pid)
    if not p:
        raise PxpError(f"no pursuit {pid!r}")
    return p


def progress(g, pid, optional=False, note=""):
    p = _get(g, pid)
    if p["state"] != "open":
        raise PxpError(f"{pid} is {p['state']}")
    if optional:
        p["optional_done"] = min(p["optional_total"], p["optional_done"] + 1) if p["optional_total"] else p["optional_done"] + 1
    if note:
        p["notes"].append({"day": XC.day_of(g), "note": note})
    return p


def resolve(g, pid, grade="full", method=None, note="", c=None):
    """Grade the outcome and pay the Pursuit channel.  Returns (pursuit, PXP_AWARD fact)."""
    c = c or XC.cfg()
    p = _get(g, pid)
    if p["state"] != "open":
        raise PxpError(f"{pid} is already {p['state']}")
    if grade not in c["grades"]:
        raise PxpError(f"grade must be one of {list(c['grades'])}")
    px = XC.state(g)
    led = g["xp"]
    base = XC.tier_xp(led, p["tier"], c)
    optional_bonus = min(c["effort"]["optional_max"], c["effort"]["optional_each"] * p["optional_done"])
    eff = effort_mult(c, p["distance"], p["risk"], p["time"], p["optional_done"], p["novelty"])
    gmult = c["grades"][grade]
    st = c["stakes"][p["stake"]]
    if grade == "fail_forward":
        gmult *= st["fail"]
    rf = XC.repeat_factor(g, f"pursuit:{p['kind']}", c, record=True) if grade != "abandon" else 0.0
    raw = base * st["mult"] * eff * gmult * rf
    fact = XC.grant(g, "pursuit", raw, note=f"{p['title']} ({grade})", label=p["title"], c=c)
    fact.update(pursuit=pid, grade=grade, method=method, effort=eff, repeat_factor=rf, optional_bonus=optional_bonus)
    if p["novelty"] and p["kind"] not in px["firsts"]:
        px["firsts"].append(p["kind"])
    p["state"] = {"full": "resolved", "partial": "resolved", "fail_forward": "failed", "abandon": "abandoned"}[grade]
    p["grade"], p["method"], p["resolved_day"], p["paid"] = grade, method, XC.day_of(g), fact["awarded"]
    if note:
        p["notes"].append({"day": XC.day_of(g), "note": note})
    return p, fact


def listing(g, state=None):
    out = []
    for p in XC.state(g)["pursuits"].values():
        if state and p["state"] != state:
            continue
        out.append(player_view(p))
    return out


def player_view(p):
    r = p["range"]
    return {"id": p["id"], "title": p["title"], "tier": p["tier"], "stake": p["stake"], "state": p["state"], "payout": f"{r['min']} to {r['max']} XP",
            "optional": f"{p['optional_done']}/{p['optional_total']}" if p["optional_total"] else None, "novel": p["novelty"], "grade": p.get("grade"), "paid": p.get("paid")}


# ---------------------------------------------------------------- resolution of a threat by any method
def cr_xp(c, cr):
    t = c["cr_xp"]
    k = str(cr)
    if k not in t:
        raise PxpError(f"unknown CR {cr!r}; use one of {list(t)}")
    return t[k]


def threat(g, method, cr=None, count=1, raw_xp=None, note="", c=None):
    """Resolution channel for a threat or conflict ended by TALK, STEALTH, TRICK, TRADE, AVOIDANCE or a NON-LETHAL end.  Pays what the fight would have paid (monster XP x combat_factor x method)."""
    import xp as XP
    c = c or XC.cfg()
    m = c["resolution"]["methods"]
    if method not in m:
        raise PxpError(f"method must be one of {list(m)}")
    if method == "fight":
        raise PxpError("a fight is paid by the existing encounter-end award (never twice); use `xp-award combat` only if it was missed")
    raw = int(raw_xp) if raw_xp is not None else cr_xp(c, cr) * max(1, int(count))
    rf = XC.repeat_factor(g, f"threat:{method}:{note[:30].lower()}", c, record=True) if note else 1.0
    amount = raw * XP.config()["combat_factor"] * m[method] * rf
    fact = XC.grant(g, "resolution", amount, note=f"resolved by {method}: {note}".strip(": "), label=f"{method}: {note}" if note else method, c=c)
    fact.update(method=method, raw_xp=raw, repeat_factor=rf)
    return fact


def event(g, channel, kind, who=None, note="", c=None):
    """Crew/camp/craft, discovery and bonds channels: a kind of event pays a share of the level gap, once per kind per world day."""
    c = c or XC.cfg()
    table = c["events"].get(channel)
    if table is None or channel in ("per_kind_per_day", "note"):
        raise PxpError(f"event channel must be one of {[k for k in c['events'] if k not in ('per_kind_per_day', 'note')]}")
    if kind not in table:
        raise PxpError(f"{channel} event kind must be one of {list(table)}")
    px = XC.state(g)
    key = f"{channel}:{kind}:{who or ''}"
    day = str(XC.day_of(g))
    seen = px["event_days"].setdefault(day, [])
    for k in [k for k in px["event_days"] if int(k) < int(day) - 3]:
        del px["event_days"][k]
    if key in seen:
        return {"type": "PXP_AWARD", "channel": channel, "requested": 0, "awarded": 0, "label": kind, "reductions": ["already paid today"]}
    seen.append(key)
    led = g["xp"]
    amount = XC.gap_for(led)[1] * table[kind]
    return XC.grant(g, channel, amount, note=f"{channel}/{kind}" + (f" ({note})" if note else ""), label=(note or kind.replace("_", " ")), c=c)


# ---------------------------------------------------------------- the quest-node trigger
def on_quest(g, nid, node, state, c=None):
    """`quests mark <id> resolved|failed`: a linked pursuit is graded; an unlinked quest node pays its tier once; a clue pays Discovery.  Returns facts."""
    c = c or XC.cfg()
    px = XC.state(g)
    facts = []
    linked = [p for p in px["pursuits"].values() if p["state"] == "open" and p.get("node") == nid]
    for p in linked:
        pp, f = resolve(g, p["id"], "full" if state == "resolved" else "fail_forward", method="quest", note=f"quest {nid} {state}", c=c)
        facts.append(f)
    if linked:
        return facts
    ntype, tier = node.get("type"), node.get("tier")
    key = f"quest:{nid}"
    if key in px["keys"]:
        return facts
    if ntype == "clue" and state == "resolved":
        px["keys"][key] = [XC.day_of(g)]
        facts.append(event(g, "discovery", "clue", note=node.get("player_title") or node.get("title") or nid, c=c))
    elif ntype in c["quest_pursuit_types"] and tier in c["quest_tier_map"]:
        px["keys"][key] = [XC.day_of(g)]
        t = c["quest_tier_map"][tier]
        grade = "full" if state == "resolved" else "fail_forward"
        p = declare(g, node.get("player_title") or node.get("title") or nid, t, "medium", kind=f"quest:{nid}", node=nid, source="quest", c=c)
        pp, f = resolve(g, p["id"], grade, method="quest", note=f"quest {nid} {state}", c=c)
        facts.append(f)
    return facts


# ---------------------------------------------------------------- the emit hook
def _game(ctx):
    stt = getattr(ctx, "st", None) or {}
    g = ((stt.get("campaign") or {}).get("game")) or {}
    if not g:
        try:
            g = (ctx.store.load().get("campaign") or {}).get("game") or {}
        except Exception:
            g = {}
    return g


def on_emit(ctx, command, raw_facts, out=None):
    """Called from cli.emit (after xpledger).  INERT unless pursuit_xp.enabled.  Never raises.  Adds out['pxp'] (facts) and, at a rest, out['pxp_today']."""
    try:
        if not XC.enabled() or (out or {}).get("ok") is False:
            return
        if command not in ("check", "say", "read", "search", "stealth", "parley", "roll", "player-roll", "quests", "encounter-end", "rest", "crew-pay", "crew-motives", "affinity", "companion", "go", "advance-time"):
            return
        g0 = _game(ctx)
        if g0.get("_selftest") or not g0:
            return
        import cli_v2
        sess = cli_v2.sess_of(ctx)
        a = getattr(ctx, "args", None)
        c = XC.cfg()
        res = []
        with sess.mutate("pxp") as st:
            g = sess.game(st)
            g.setdefault("xp", __import__("xp").new_ledger(sess.party_level(g)))
            res += _route(sess, g, c, command, a, raw_facts or [], out or {})
            if res:
                sess.log("FACT", data={"pxp": res})
        if res:
            out["pxp"] = res
            line = [r["line"] for r in res if r.get("line")]
            if line:
                out["pxp_today"] = line[-1]
    except Exception as e:                       # additive layer: it must never break a command
        try:
            if out is not None:
                out["pxp_error"] = str(e)[:160]
        except Exception:
            pass


def _route(sess, g, c, command, a, raw_facts, out):
    res = []
    party = set(g.get("party") or [])
    companions = PR.companion_ids()
    roster = party | companions
    if command == "quests":
        rest = list(getattr(a, "rest", None) or [])
        if len(rest) >= 3 and rest[0] == "mark" and rest[2] in ("resolved", "failed"):
            import quests as Q
            graph = Q.load_graph() or {"nodes": {}}
            node = graph["nodes"].get(rest[1])
            if node:
                res += on_quest(g, rest[1], node, rest[2], c)
    elif command == "encounter-end":
        paid = sum(f.get("awarded", 0) for f in raw_facts if isinstance(f, dict) and f.get("type") == "XP" and f.get("source") == "combat")
        pkt = next((f for f in raw_facts if isinstance(f, dict) and f.get("type") == "POST_COMBAT_SCENE"), None)
        if pkt and paid == 0 and (pkt.get("prisoners") or pkt.get("fled_from_sight")) and not pkt.get("bodies"):
            import aftermath as AF
            enc = sess.store.load().get("encounter") or {}
            raw = AF.combat_xp_total(sess, enc) if enc else 0
            if raw:
                res.append(threat(g, "nonlethal", raw_xp=raw, note="an encounter ended without a kill", c=c))
    elif command in ("crew-pay", "crew-motives"):
        k = getattr(a, "action", "")
        if command == "crew-pay" and k == "pay":
            res.append(event(g, "crew", "crew_paid", c=c))
        elif command == "crew-motives" and k == "event" and getattr(a, "kind", "") in ("truth_told", "promise_kept", "praised", "treated_fairly", "crew_saved", "danger_shared"):
            res.append(event(g, "crew", "crew_loyalty", who=getattr(a, "target", None), c=c))
    elif command == "affinity" and getattr(a, "action", None) == "decide":
        res.append(event(g, "bonds", "companion_beat", who=getattr(a, "target", None) or getattr(a, "who", None), c=c))
    elif command == "rest":
        kind = getattr(a, "kind", "long")
        facts = PR.convert_at_rest(g, c, "long" if kind == "long" else "short")
        res += facts
        line = XC.today_summary(g, c)
        if line:
            res.append({"type": "PXP_TODAY", "line": line})
    else:
        for f in raw_facts:
            if isinstance(f, dict) and str(f.get("type", "")).upper() == "CHECK" and f.get("who") in roster:
                tgt = getattr(a, "target", None) or getattr(a, "ref", None) or getattr(a, "text", None) or ""
                r = PR.on_check(g, c, f, str(tgt))
                if r:
                    res.append(r)
    return [r for r in res if r]
