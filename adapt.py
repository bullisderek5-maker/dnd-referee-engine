#!/usr/bin/env python3.11
"""adapt.py (Phase 3 #4, 2026-12-05, GENERAL, every campaign): ADAPTIVE OPPOSITION.  Enemies learn from what the party actually does.

  1 TAG     every combat and social action carries tactic tags (area_damage, fire, charm, stealth, ranged, ambush, scout_alone, bribery, intimidation,
            deception, grapple, flight, healing_focus, summons).  `cast` and a few commands are tagged automatically (data/tables/countermeasures.json
            spell_tags / command_tags): the emit seam offers the DM a DM-only `adapt_suggest` line; the DM (or another system on the bus) records
            what a faction actually WITNESSED with `witness`.
  2 LEARN   a faction that witnessed it, or heard through SURVIVORS or RUMORS (a rumor tagged with tactics reaching the faction's home places),
            updates its tactic profile:  k' = 1 - (1 - k)(1 - learn_rate x sophistication x channel x survivors).  NO WITNESS, NO LEARNING.
  3 COUNTER when the faction builds an encounter, counters for what it knows (knowledge >= 0.3) and can field (counter.min_soph <= faction
            sophistication) are chosen, strongest knowledge first, at most 3, and FIT TO THE DIFFICULTY BAND: a counter that would raise the
            encounter's budget rating (budget.rate) is dropped.  Every counter carries a SIGN the players can read beforehand.
  4 FORGET  knowledge halves every half_life_days of game time (computed lazily); enemies who never met you know nothing.
Per campaign: profile adapt.factions {id: {sophistication 0..1, home places, name}} (e.g. a city watch adapts fast, organised
cults and fiends hardest; pirate crews between voyages, sea beasts barely).
State: game['phase3']['adapt'] = {profiles{faction: {tag: {k, t}}}, log[]}.
CLI: adapt witness <faction> <tag,tag> [--survivors N] [--channel direct|survivor|rumor] | profile <faction> | counters <faction> [--xp N --level L --size S]
     | factions | learn-rumors   (DM-only)"""
import math

import phase3profile as P3

SYS = "adapt"


def T():
    return P3.table("countermeasures")


def cfg(prof):
    return prof.get(SYS) or {}


def factions(prof):
    return cfg(prof).get("factions") or {}


def st(g):
    s = P3.state(g, SYS)
    s.setdefault("profiles", {}); s.setdefault("log", [])
    return s


def soph(prof, fid):
    f = factions(prof).get(fid)
    if not f:
        raise KeyError(f"unknown faction {fid!r}; campaign factions: {sorted(factions(prof))}")
    return float(f.get("sophistication", 0.5))


def knowledge(g, fid, tag, t=None, prof=None):
    """Current knowledge 0..1 with lazy decay (half-life in game days)."""
    rec = ((P3.peek_state(g, SYS).get("profiles") or {}).get(fid) or {}).get(tag)
    if not rec:
        return 0.0
    t = P3.now(g) if t is None else t
    hl = float((cfg(prof or {}).get("half_life_days")) or T()["settings"]["half_life_days"]) * P3.DAY
    return round(rec["k"] * 0.5 ** (max(0, t - rec["t"]) / hl), 4)


def witness(g, fid, tags, survivors=1, channel="direct", prof=None, t=None, note=""):
    """A faction saw (or heard of) the party using these tactics.  survivors=0 on a direct witness = nobody lived to report: no learning."""
    prof = prof or P3.load()
    se = T()["settings"]
    t = P3.now(g) if t is None else t
    so = soph(prof, fid)
    if channel not in se["channel_mult"]:
        raise ValueError(f"channel: {sorted(se['channel_mult'])}")
    s = st(g)
    out = {}
    surv = 1.0 if channel == "rumor" else min(1.0, max(0, int(survivors)) / se["survivor_full"])
    for tag in tags:
        if tag not in T()["tags"]:
            raise ValueError(f"unknown tactic tag {tag!r}")
        k0 = knowledge(g, fid, tag, t, prof)
        gain = se["learn_rate"] * so * se["channel_mult"][channel] * surv
        k1 = 1 - (1 - k0) * (1 - gain)
        s["profiles"].setdefault(fid, {})[tag] = {"k": round(k1, 4), "t": t}
        out[tag] = {"from": k0, "to": round(k1, 4)}
    s["log"].append({"t": t, "faction": fid, "tags": list(tags), "survivors": survivors, "channel": channel, "note": note})
    s["log"] = s["log"][-200:]
    return {"faction": fid, "learned": out, "sophistication": so}


def profile(g, fid, prof=None, t=None):
    prof = prof or P3.load()
    return {tag: knowledge(g, fid, tag, t, prof) for tag in ((st(g)["profiles"].get(fid)) or {})}


def counters(g, fid, prof=None, t=None):
    """Counters this faction can field now, strongest knowledge first (before the band fit)."""
    prof = prof or P3.load()
    se = T()["settings"]
    so = soph(prof, fid)
    out = []
    for tag, k in sorted(profile(g, fid, prof, t).items(), key=lambda x: -x[1]):
        if k < se["use_threshold"]:
            continue
        opts = [c for c in T()["tags"][tag] if c["min_soph"] <= so]
        if not opts:
            continue
        n = 2 if k >= 0.7 and len(opts) > 1 else 1
        for c in opts[:n]:                                  # the simplest counter first; deep knowledge adds the next
            out.append({"tag": tag, "knowledge": k, **c})
    return out[: se["max_counters"] + 2]


def fit_to_band(cands, xp, level, size, max_pct=None):
    """Keep counters while the encounter's budget RATING does not rise and the total stays under max_xp_pct.  -> (kept, dropped, xp_after)."""
    import budget
    max_pct = T()["settings"]["max_xp_pct"] if max_pct is None else max_pct
    base = budget.rate(xp, level, size)
    kept, dropped, pct = [], [], 0.0
    for c in cands:
        if len(kept) >= T()["settings"]["max_counters"]:
            dropped.append(c); continue
        npct = pct + float(c.get("xp_delta_pct", 0))
        if npct > max_pct or budget.rate(xp * (1 + npct / 100.0), level, size) != base:
            dropped.append(c); continue
        kept.append(c); pct = npct
    return kept, dropped, round(xp * (1 + pct / 100.0))


def tags_for(command, args=None):
    """Automatic tactic tags for an engine command (cast <spell>, stealth ...)."""
    tb = T()
    if command == "cast":
        sp = str(getattr(args, "spell", "") or "").lower().replace("_", " ")
        return list(tb["spell_tags"].get(sp, []))
    return list(tb["command_tags"].get(command, []))


def learn_from_rumors(g, prof=None, t=None):
    """Rumors tagged with tactics ({'tactics': [...]}) that reach a faction's home places teach it at the rumor channel rate, once per rumor."""
    prof = prof or P3.load()
    s = st(g)
    done = set(s.setdefault("rumors_learned", []))
    out = []
    for r in (P3.peek_state(g, "rumors").get("items") or {}).values():
        tac = (r.get("tags") or {}).get("tactics")
        if not tac or r.get("status") not in ("active", "common_knowledge"):
            continue
        for fid, f in factions(prof).items():
            key = f"{r['id']}:{fid}"
            if key in done or not set(f.get("home") or []) & set(r.get("reach") or {}):
                continue
            out.append(witness(g, fid, tac, channel="rumor", prof=prof, t=t, note=f"rumor {r['id']}"))
            done.add(key)
    s["rumors_learned"] = sorted(done)
    return out


def director_items(g):
    prof = P3.load()
    out = []
    for fid in (P3.peek_state(g, SYS).get("profiles") or {}):
        if fid not in factions(prof):
            continue
        p = {k: v for k, v in profile(g, fid, prof).items() if v >= T()["settings"]["use_threshold"]}
        if p:
            out.append({"faction": fid, "knows": p, "signs": [c["sign"] for c in counters(g, fid, prof)][:3]})
    return out


def on_time(g, t0, t1, roller=None, prof=None):
    """Rumors carry tactics to factions as time passes (deterministic; no dice)."""
    if not P3.peek_state(g, "rumors").get("items"):
        return []
    return [{"type": "ADAPT_LEARNED", "dm_only": True, **r} for r in learn_from_rumors(g, prof, t1)]


def _on_tagged(g, ev, ctx):
    d = ev["d"]
    prof = ctx.get("prof") or P3.load()
    out = []
    for fid in d.get("factions") or []:
        if fid in factions(prof):
            r = witness(g, fid, d.get("tags") or [], d.get("survivors", 1), d.get("channel", "direct"), prof)
            out.append({"type": "ADAPT_LEARNED", "dm_only": True, **r})
    return out


SUBSCRIBES = {"action_tagged": _on_tagged}


# ------------------------------------------------------------------ CLI
USAGE = ("adapt witness <faction> <tag,tag> [--survivors N] [--channel direct|survivor|rumor] | profile <faction> | counters <faction> [--xp N --level L --size S] "
         "| factions | learn-rumors   (DM-only)")


def _body(g, a, prof, roller, dm):
    import cli_phase3 as C
    C.need_dm(dm, "adapt")
    act, rest = (a.rest or ["factions"])[0], (a.rest or [])[1:]
    if act == "witness":
        r = witness(g, rest[0], [x for x in rest[1].split(",") if x], a.survivors if a.survivors is not None else 1, a.channel or "direct", prof)
        return {"summary": f"{rest[0]} learned: " + ", ".join(f"{k} {v['from']:.2f}->{v['to']:.2f}" for k, v in r["learned"].items()), "result": r}
    if act == "profile":
        return {"summary": f"{rest[0]} tactic profile", "profile": profile(g, rest[0], prof)}
    if act == "counters":
        cands = counters(g, rest[0], prof)
        if a.xp:
            pp = P3.party(prof)[0]
            kept, dropped, xp2 = fit_to_band(cands, a.xp, a.level or 3, a.size or max(1, len(pp)))
            return {"summary": f"{len(kept)} counter(s) fit the band (xp {a.xp} -> {xp2})", "counters": kept, "dropped": dropped,
                    "signs": [c["sign"] for c in kept]}
        return {"summary": f"{len(cands)} candidate counter(s)", "counters": cands, "signs": [c["sign"] for c in cands]}
    if act == "factions":
        return {"summary": f"{len(factions(prof))} faction(s)", "factions": factions(prof)}
    if act == "learn-rumors":
        r = learn_from_rumors(g, prof)
        return {"summary": f"{len(r)} faction lesson(s) from rumors", "results": r}
    raise ValueError("usage: " + USAGE)


def cmd(ctx, a):
    import cli_phase3 as C
    return C.run(ctx, "adapt", _body)


def register(add):
    import cli_phase3 as C
    s = add("adapt", cmd, help="Phase 3 #4 adaptive opposition (factions learn the party's tactics and field counters within the difficulty band): " + USAGE)
    s.add_argument("rest", nargs="*"); C.scope_arg(s)
    s.add_argument("--survivors", type=int); s.add_argument("--channel"); s.add_argument("--xp", type=int); s.add_argument("--level", type=int); s.add_argument("--size", type=int)
