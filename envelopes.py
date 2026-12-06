#!/usr/bin/env python3.11
"""envelopes.py (Phase 3 #7, 2026-12-05, GENERAL, every campaign): SEALED-ENVELOPE CONSEQUENCES.

Decide the consequence the moment the choice is made, then hide it.  The dice decide NOW (one logged draw), the result is hash-sealed, and it
waits for its trigger (time, place, story flag, event).  When the trigger fires the envelope opens and becomes a scene, a hook or an encounter.

TEMPERAMENT DECIDES THE ODDS, NOT THE PLAYER'S GOOD INTENTIONS.  Sparing someone is no guarantee.  The outcome weights are
  base(cause)                                    data/tables/consequence_tables.json  causes.<cause>.weights
  x TEMPERAMENT   the NPC's personality axes (the token/personality engine's 18 axes: compass good/evil, merciful/ruthless, grudge, warmth, pride ...),
                  their VALUES (companion_values for the matching act) and STAR bars (conscience, allegiance) when they are a star point.
                  Some people are simply ROTTEN (evil + ruthless or grudge-holding): mercy feeds their contempt.
  x RECORD        the per-NPC REPEAT-OFFENDER record: every encounter with the party (spared, caught, released, bribed, threatened ...).  A relapse
                  after a release HARDENS the record (repeat offender and vengeance grow, gratitude decays).  A REAL CAUSE (a life saved, a debt
                  paid, a loss that broke them) softens it, once; on a rotten NPC only at a quarter strength.
  x CONTEXT       how they were spared (dignity, humiliated, robbed, warned, healed, paid), who saw it, what they gain by coming back.
Outcomes span: grateful ally, quiet informant, neutral and gone, resentful debtor, fair rival, repeat offender, vengeful enemy with friends.

SEALING: the envelope stores the weights used, the draw (x of total) and a random salt; hash = sha256(canonical {id, npc, cause, outcome(s),
weights, draw, salt, delay}).  The HASH is shown at sealing (player-safe: "an envelope is sealed: 3f9c..."), the outcome is not.  `verify` re-computes it.
PROMISES seal BOTH branches at once (kept / broken): which one opens depends on whether the promise is broken before the trigger fires.
CHAINS (phase 3): a hostile or rival opening can seal the NEXT envelope (one opening seals another), unless the DM marks it resolved.
CAP: profile envelopes.max_open; over the cap, low-weight sealed envelopes (neutral and gone) expire quietly, oldest first.

State: game['phase3']['envelopes'] = {seq, items{id: env}, records{npc: record}}.  Player-safe views strip every `sealed` key.
CLI (cli_phase3): envelopes seal|list|due|open|verify|record|cause|relapse|broken|resolve (DM-only except the sealing receipt and the opening reveal)."""
import math

import phase3profile as P3

SYS = "envelopes"
STANCE_HOSTILE = ("hostile", "rival")


def T():
    return P3.table("consequence_tables")


def st(g):
    s = P3.state(g, SYS)
    s.setdefault("items", {}); s.setdefault("records", {}); s.setdefault("seq", 0)
    return s


# ------------------------------------------------------------------ temperament
def _personality_points(sid):
    """Authored set points for a driven character (DM-only store).  Never raises."""
    if not sid:
        return {}
    try:
        import personality
        return (personality.load_points(sid).get("characters") or {})
    except Exception:
        pass
    try:
        import json, common
        with open(common.static_path("world", "campaigns", sid, "_dm_only", "personality_points.json"), encoding="utf8") as fh:
            return json.load(fh).get("characters") or {}
    except Exception:
        return {}


def _archetypes():
    try:
        return P3.table("personality/archetypes")["archetypes"]
    except Exception:
        return {}


def _values_for(npc):
    try:
        return ((P3.table("companion_values").get("companions") or {}).get(npc) or {}).get("values") or {}
    except Exception:
        return {}


def _star_bars(sid, npc):
    try:
        import star
        s = star.load(sid)
        if npc in (s.get("points") or {}):
            b = (s.get("bars") or {}).get(npc) or {}
            return {d: float(b[d]) for d in T()["star"]["domains"] if d in b}
    except Exception:
        pass
    return {}


def is_rotten(axes, tbl=None):
    w = (tbl or T())["temperament"]["rotten"]["when"]
    if float(axes.get("compass_y", 0)) > w["compass_y_max"]:
        return False
    a = w["any_of"]
    return float(axes.get("compass_z", 0)) <= a["compass_z_max"] or float(axes.get("needs_z", 0)) >= a["needs_z_min"]


def temperament(g, npc, sid=None, prof=None, axes=None, template=None, roller=None):
    """-> {axes, source, archetype, rotten}.  Source order: explicit axes > the record's stored temperament > authored personality set points >
    ONE logged archetype draw from the template's prior (stored on the record, never re-rolled) > neutral."""
    prof = prof or P3.load(sid)
    sid = sid or prof.get("scope")
    rec = record(g, npc)
    tbl = T()
    if axes:
        tm = {"axes": {k: float(v) for k, v in axes.items()}, "source": "given", "archetype": None}
    elif rec.get("temperament"):
        tm = dict(rec["temperament"])
    else:
        pts = _personality_points(sid).get(npc) or {}
        if pts.get("set_points"):
            tm = {"axes": {k: float(v) for k, v in pts["set_points"].items()}, "source": "personality_points", "archetype": None}
        else:
            tpl = template or rec.get("template") or "default"
            priors = dict(tbl["template_priors"].get("default"))
            priors = (prof.get(SYS, {}).get("template_priors") or {}).get(tpl) or tbl["template_priors"].get(tpl) or priors
            arch = _archetypes()
            priors = {k: v for k, v in priors.items() if k in arch}
            if roller is not None and priors:
                a = P3.pick(roller, priors, f"envelope temperament draw for {npc} ({tpl})")
                tm = {"axes": {k: float(v) for k, v in arch[a]["point"].items()}, "source": f"drawn:{tpl}", "archetype": a}
            else:
                tm = {"axes": {}, "source": "neutral", "archetype": None}
        rec["temperament"] = tm
    tm["rotten"] = is_rotten(tm["axes"], tbl)
    return tm


# ------------------------------------------------------------------ the repeat-offender record
def record(g, npc, name=None, template=None):
    s = st(g)
    r = s["records"].setdefault(npc, {"name": name or npc, "template": template, "encounters": [], "releases": 0, "relapses": 0,
                                      "causes": [], "causes_used": [], "hostile_opened": 0, "friendly_opened": 0})
    if name and r.get("name") in (None, npc):
        r["name"] = name
    if template and not r.get("template"):
        r["template"] = template
    return r


def log_encounter(g, npc, kind, note="", t=None, envelope=None):
    """Log one encounter with the party.  A relapse kind after an earlier act of mercy (spared/released/bribed/helped/promised) HARDENS the record."""
    tbl = T()
    if kind not in tbl["encounter_kinds"]:
        raise ValueError(f"unknown encounter kind {kind!r}; one of {tbl['encounter_kinds']}")
    r = record(g, npc)
    rc = tbl["record"]
    relapse = False
    if kind in rc["relapse_kinds"]:
        mercies = [e for e in r["encounters"] if e["kind"] in rc["after_kinds"]]
        if mercies or kind == "relapse":
            relapse = True
            r["relapses"] += 1
    if kind in ("released", "spared", "bribed"):
        r["releases"] += 1
    r["encounters"].append({"kind": kind, "t": t if t is not None else P3.now(g), "note": note, "relapse": relapse, "envelope": envelope})
    return {"npc": npc, "kind": kind, "relapse": relapse, "relapses": r["relapses"], "releases": r["releases"]}


def add_cause(g, npc, kind, note="", t=None):
    """A REAL CAUSE for change (life_saved, debt_paid, broken_by_loss ...).  It is consumed by the next envelope sealed for this NPC."""
    cc = T()["change_causes"]
    if kind not in cc or kind in ("effect", "_comment"):
        raise ValueError(f"unknown change cause {kind!r}")
    r = record(g, npc)
    r["causes"].append({"kind": kind, "strength": float(cc[kind]), "t": t if t is not None else P3.now(g), "note": note})
    r["encounters"].append({"kind": "cause", "t": t if t is not None else P3.now(g), "note": f"{kind}: {note}".strip(": "), "relapse": False, "envelope": None})
    return {"npc": npc, "cause": kind, "strength": cc[kind]}


# ------------------------------------------------------------------ weights (pure)
def _clampm(x, tb):
    return max(tb["mult_floor"], min(tb["mult_ceiling"], x))


def weights(cause, temper, rec, how="plain", witnesses=0, stakes="normal", branch=None, values=None, bars=None, tbl=None):
    """-> (weights {outcome: w}, factors {layer: {outcome: mult}}).  Pure: same inputs, same weights."""
    tbl = tbl or T()
    cz = tbl["causes"][cause]
    base = dict((cz.get("branches") or {}).get(branch) or cz["weights"])
    tb = tbl["temperament"]
    axes = temper.get("axes") or {}
    f = {}
    f["temperament"] = {o: _clampm(math.exp(sum(c * float(axes.get(ax, 0)) / 100.0 for ax, c in tb["coef"].get(o, {}).items())), tb) for o in base}
    rotten = temper.get("rotten") if "rotten" in temper else is_rotten(axes, tbl)
    f["rotten"] = {o: (tb["rotten"]["mercy_mult"].get(o, 1.0) if (rotten and cz.get("mercy")) else 1.0) for o in base}
    # change causes (unused ones; consumed at sealing)
    s_eff = 0.0
    for c in (rec or {}).get("causes", []):
        s_eff += float(c["strength"])
    s_eff = min(1.0, s_eff) * (tb["rotten"]["cause_strength_factor"] if rotten else 1.0)
    ce = tbl["change_causes"]["effect"]
    f["cause"] = {o: max(0.05, 1.0 + s_eff * ce.get(o, 0.0)) for o in base}
    # the record: relapses harden, hostile history leans hostile
    rc = tbl["record"]
    relapses = max(0.0, float((rec or {}).get("relapses", 0)) * (1.0 - s_eff * ce.get("relapse_softening", 0)))
    f["record"] = {}
    for o in base:
        m = 1.0 + rc["relapse_mult"].get(o, 0.0) * relapses
        if o in rc["relapse_decay"]:
            m *= rc["relapse_decay"][o] ** relapses
        if tbl["outcomes"][o]["stance"] == "hostile":
            m *= rc["hostile_history_mult"] ** min(rc["hostile_history_max"], int((rec or {}).get("hostile_opened", 0)))
        f["record"][o] = m
    # context
    cx = tbl["context"]
    hw = cx["how"].get(how, {})
    wa = cx["witness_amplifies"].get(how, {})
    wn = min(int(witnesses or 0), cx["witness_amplifies"]["max_witnesses"])
    sk = cx["stakes"].get(stakes, {})
    f["context"] = {o: hw.get(o, 1.0) * (1.0 + wa.get(o, 0.0) * wn) * sk.get(o, 1.0) for o in base}
    # values and star bars
    act = tbl["values"]["act_for_cause"].get(cause)
    vv = float((values or {}).get(act, 0)) if act else 0.0
    f["values"] = {o: max(0.2, 1.0 + tbl["values"]["per_point"].get(o, 0.0) * vv) for o in base}
    if bars:
        b = sum(bars.values()) / len(bars)
        f["star"] = {o: ((0.5 + b) if tbl["outcomes"][o]["stance"] == "friendly" else (1.5 - b) if tbl["outcomes"][o]["stance"] == "hostile" else 1.0) for o in base}
    out = {}
    for o, w in base.items():
        m = 1.0
        for lay in f.values():
            m *= lay.get(o, 1.0)
        out[o] = round(float(w) * m, 4)
    return {k: v for k, v in out.items() if v > 0}, f


# ------------------------------------------------------------------ seal / due / open / verify
def _payload(env):
    s = env["sealed"]
    return {"id": env["id"], "npc": env["npc"], "cause": env["cause"], "outcomes": s["outcomes"], "weights": s["weights"], "draws": s["draws"],
            "delay_days": s["delay_days"], "salt": s["salt"]}


def seal(g, roller, cause, npc, name=None, template=None, how="plain", witnesses=0, stakes="normal", trigger=None, axes=None, prof=None, sid=None,
         note="", t=None, chained_from=None):
    """Seal an envelope NOW.  -> the full envelope (DM) ; use receipt(env) for the player-safe line."""
    prof = prof or P3.load(sid)
    sid = sid or prof.get("scope")
    tbl = T()
    if cause not in tbl["causes"]:
        raise ValueError(f"unknown cause {cause!r}; one of {sorted(tbl['causes'])}")
    if P3.mode(SYS, prof=prof) == "light" and cause not in (prof.get(SYS, {}).get("light_causes") or ["spare", "betray", "promise"]):
        return None
    t = P3.now(g) if t is None else t
    s = st(g)
    rec = record(g, npc, name, template)
    eid = P3.next_id(s, "ENV")
    log_encounter(g, npc, tbl["cause_to_encounter"].get(cause, "caught"), note, t, envelope=eid)
    temper = temperament(g, npc, sid, prof, axes, template, roller)
    vals = _values_for(npc)
    bars = _star_bars(sid, npc)
    branches = list((tbl["causes"][cause].get("branches") or {}).keys()) or [None]
    outcomes, weights_used, draws, factors = {}, {}, {}, {}
    for br in branches:
        w, f = weights(cause, temper, rec, how, witnesses, stakes, br, vals, bars, tbl)
        o, x, tot = roller.draw(w, who="envelopes", context=f"envelope {eid} {cause} {npc}" + (f" [{br}]" if br else ""))
        key = br or "default"
        outcomes[key], weights_used[key], draws[key], factors[key] = o, w, [round(x, 6), round(tot, 6)], {k: {o2: round(v, 4) for o2, v in d.items()} for k, d in f.items()}
    first = outcomes[branches[0] or "default"]
    delay = P3.roll_total(roller, tbl["outcomes"][first]["delay"], f"envelope {eid} delay (days)", who="envelopes")
    causes_used = list(rec.get("causes", []))
    rec["causes_used"] += causes_used
    rec["causes"] = []
    trig = {"after_days": None, "place": None, "flag": None, "event": None, "mode": "all"}
    trig.update({k: v for k, v in (trigger or {}).items() if v not in (None, "")})
    env = {"id": eid, "npc": npc, "name": rec["name"], "cause": cause, "how": how, "witnesses": int(witnesses or 0), "stakes": stakes, "t": t,
           "status": "sealed", "trigger": trig, "branch_state": "kept" if branches[0] == "kept" else None, "chained_from": chained_from, "note": note,
           "sealed": {"outcomes": outcomes, "weights": weights_used, "draws": draws, "delay_days": delay, "salt": P3.new_salt(),
                      "temperament": {"source": temper["source"], "archetype": temper.get("archetype"), "rotten": temper["rotten"]},
                      "factors": factors, "record_at_seal": {"relapses": rec["relapses"], "releases": rec["releases"], "causes_used": causes_used},
                      "open_at": t + delay * P3.DAY}}
    env["hash"] = P3.seal_hash(_payload(env))
    s["items"][eid] = env
    expired = enforce_cap(g, prof)
    if expired:
        env["_dm_expired_by_cap"] = expired
    P3.publish(g, "envelope_sealed", {"id": eid, "npc": npc, "cause": cause}, prof=prof)
    return env


def receipt(env):
    """The player-safe line at the moment of the choice: proof that the result is already decided, without the result."""
    if not env:
        return None
    return {"id": env["id"], "who": env["name"], "cause": env["cause"], "hash": env["hash"][:16],
            "line": f"Somewhere, the dice have already spoken about {env['name']}. (sealed {env['hash'][:12]})"}


def verify(g, eid):
    env = st(g)["items"][eid]
    ok = P3.seal_hash(_payload(env)) == env["hash"]
    return {"id": eid, "ok": ok, "hash": env["hash"], "outcomes": env["sealed"]["outcomes"], "status": env["status"]}


def _trigger_met(env, t, place=None, flags=(), event=None):
    tr = env["trigger"]
    conds = []
    days = tr.get("after_days")
    open_at = env["sealed"]["open_at"] if days is None else env["t"] + float(days) * P3.DAY
    conds.append(t >= open_at)
    if tr.get("place"):
        conds.append(bool(place) and str(place).lower() == str(tr["place"]).lower())
    if tr.get("flag"):
        conds.append(tr["flag"] in set(flags or ()))
    if tr.get("event"):
        conds.append(event == tr["event"])
    if tr.get("mode") == "any":                            # any: the time OR any story condition
        return any(conds)
    return all(conds)                                      # all (default): not before its time AND every story condition


def due(g, t=None, place=None, flags=(), event=None):
    t = P3.now(g) if t is None else t
    return [e["id"] for e in st(g)["items"].values() if e["status"] == "sealed" and _trigger_met(e, t, place, flags, event)]


def mark_broken(g, npc):
    """A promise to `npc` was broken: every sealed promise envelope for them opens on its BROKEN branch (sealed at the time of the promise)."""
    hit = []
    for e in st(g)["items"].values():
        if e["npc"] == npc and e["status"] == "sealed" and e.get("branch_state") == "kept":
            e["branch_state"] = "broken"; hit.append(e["id"])
    return hit


def _flavor(prof, outcome, env):
    lines = ((prof.get(SYS) or {}).get("flavor") or {}).get(outcome) or []
    if not lines:
        return T()["outcomes"][outcome]["scene"]
    return lines[int(env["hash"][:8], 16) % len(lines)]


def open_envelope(g, eid, roller=None, prof=None, t=None, place=None, flags=(), event=None, force=False, chain=True):
    """Open an envelope whose trigger is met (force=True: the DM opens it now).  -> {player_safe, dm}."""
    prof = prof or P3.load()
    s = st(g)
    env = s["items"][eid]
    if env["status"] != "sealed":
        raise ValueError(f"{eid} is {env['status']}, not sealed")
    t = P3.now(g) if t is None else t
    if not force and not _trigger_met(env, t, place, flags, event):
        raise ValueError(f"{eid}: trigger not met (no envelope opens without its trigger)")
    key = env.get("branch_state") or "default"
    outcome = env["sealed"]["outcomes"][key]
    od = T()["outcomes"][outcome]
    env.update({"status": "opened", "opened_at": t, "outcome": outcome, "branch_opened": key})
    rec = record(g, env["npc"])
    if od["stance"] == "hostile":
        rec["hostile_opened"] += 1
    elif od["stance"] == "friendly":
        rec["friendly_opened"] += 1
    if outcome == "repeat_offender":                       # the opening IS a relapse: it hardens the record for the next envelope
        rec["relapses"] += 1
        rec["encounters"].append({"kind": "relapse", "t": t, "note": f"envelope {eid} opened: {outcome}", "relapse": True, "envelope": eid})
    reveal = {"id": eid, "who": env["name"], "stance": od["stance"], "line": f"{env['name']}: {_flavor(prof, outcome, env)}", "hash": env["hash"][:16]}
    dm = {"id": eid, "outcome": outcome, "label": od["label"], "branch": key, "verify": verify(g, eid)["ok"], "scene": od["scene"],
          "hook": ((prof.get(SYS) or {}).get("hooks") or {}).get(outcome), "temperament": env["sealed"]["temperament"], "record": {k: rec[k] for k in ("releases", "relapses", "hostile_opened")}}
    nxt = od.get("chain")
    if chain and nxt and roller is not None and P3.mode(SYS, prof=prof) == "on":
        spec = T()["chains"][nxt]
        ch = seal(g, roller, spec["cause"], env["npc"], how=spec.get("how", "plain"), prof=prof, note=f"chain from {eid}", t=t, chained_from=eid)
        if ch:
            dm["chained"] = ch["id"]
    P3.publish(g, "envelope_opened", {"id": eid, "npc": env["npc"], "stance": od["stance"], "outcome": outcome}, prof=prof)
    return {"player_safe": reveal, "dm": dm}


def resolve(g, eid, note=""):
    """The DM closes an envelope (or a chained one) because the story already settled it.  It never opens."""
    env = st(g)["items"][eid]
    if env["status"] == "sealed":
        env["status"] = "resolved"; env["resolved_note"] = note
    return {"id": eid, "status": env["status"]}


def enforce_cap(g, prof=None):
    """Over profile envelopes.max_open: the oldest sealed LOW-WEIGHT envelopes (neutral and gone) expire quietly.  -> expired ids."""
    prof = prof or P3.load()
    cap = int((prof.get(SYS) or {}).get("max_open", 12))
    s = st(g)
    sealed = sorted([e for e in s["items"].values() if e["status"] == "sealed"], key=lambda e: e["t"])
    out = []
    low = [e for e in sealed if T()["outcomes"][e["sealed"]["outcomes"][e.get("branch_state") or "default"]].get("low_weight")]
    while len(sealed) - len(out) > cap and low:
        e = low.pop(0)
        e["status"] = "expired"; out.append(e["id"])
    return out


def views(g, dm=False):
    items = list(st(g)["items"].values())
    if dm:
        return items
    return [{"id": e["id"], "who": e["name"], "cause": e["cause"], "status": e["status"], "hash": e["hash"][:16]} for e in items]


def director_items(g, t=None):
    """Advisory for the director: envelopes due now, and those due within 3 days (DM-only)."""
    t = P3.now(g) if t is None else t
    s = P3.peek_state(g, SYS)
    out = []
    for e in (s.get("items") or {}).values():
        if e.get("status") != "sealed":
            continue
        dt = (e["sealed"]["open_at"] - t) / P3.DAY
        if dt <= 3:
            out.append({"id": e["id"], "who": e["name"], "cause": e["cause"], "due_in_days": round(dt, 1), "trigger": e["trigger"]})
    return sorted(out, key=lambda x: x["due_in_days"])


def on_time(g, t0, t1, roller=None, prof=None):
    """Envelopes whose TIME trigger was crossed between t0 and t1 (and that have no place/flag/event condition) -> DM-only ENVELOPE_DUE facts.  Never opens one."""
    facts = []
    s = P3.peek_state(g, SYS)
    for e in (s.get("items") or {}).values():
        if e.get("status") != "sealed":
            continue
        tr = e["trigger"]
        if tr.get("place") or tr.get("flag") or tr.get("event"):
            continue
        at = e["sealed"]["open_at"] if tr.get("after_days") is None else e["t"] + float(tr["after_days"]) * P3.DAY
        if t0 < at <= t1:
            facts.append({"type": "ENVELOPE_DUE", "dm_only": True, "id": e["id"], "who": e["name"], "cause": e["cause"], "note": "open with `envelopes open " + e["id"] + " --dm`"})
    return facts


# ------------------------------------------------------------------ bus subscribers
_AUTO = {"npc_spared": "spare", "npc_released": "release", "npc_bribed": "bribe", "npc_threatened": "threaten", "npc_caught": "caught", "npc_betrayed": "betray",
         "npc_insulted": "insult", "npc_humiliated": "humiliate", "npc_helped": "help", "npc_robbed": "rob", "witness_killed": "kill_witness", "promise_made": "promise"}


def _on_npc(g, ev, ctx):
    d = ev["d"]
    roller = ctx.get("roller")
    if roller is None or not d.get("npc"):
        return []
    env = seal(g, roller, _AUTO[ev["k"]], d["npc"], name=d.get("name"), template=d.get("template"), how=d.get("how", "plain"),
               witnesses=d.get("witnesses", 0), stakes=d.get("stakes", "normal"), trigger=d.get("trigger"), prof=ctx.get("prof"), note=d.get("note", ""))
    if not env:
        return []
    return [{"type": "ENVELOPE_SEALED", **receipt(env)}, {"type": "ENVELOPE_SEALED_DM", "dm_only": True, "id": env["id"], "npc": env["npc"]}]


def _on_trigger(g, ev, ctx):
    d = ev["d"]
    ids = due(g, place=d.get("place"), flags=tuple(d.get("flags") or ([d["flag"]] if d.get("flag") else [])), event=d.get("event") or ev["k"])
    ids = [i for i in ids if st(g)["items"][i]["trigger"].get("place") or st(g)["items"][i]["trigger"].get("flag") or st(g)["items"][i]["trigger"].get("event")]
    return [{"type": "ENVELOPE_DUE", "dm_only": True, "id": i, "why": ev["k"]} for i in ids]


def _on_broken(g, ev, ctx):
    hit = mark_broken(g, ev["d"].get("npc"))
    return [{"type": "PROMISE_BROKEN", "dm_only": True, "npc": ev["d"].get("npc"), "envelopes": hit}] if hit else []


def _on_cause(g, ev, ctx):
    d = ev["d"]
    return [{"type": "CHANGE_CAUSE", "dm_only": True, **add_cause(g, d["npc"], d["cause"], d.get("note", ""))}]


SUBSCRIBES = {k: _on_npc for k in _AUTO}
SUBSCRIBES.update({"place_entered": _on_trigger, "flag_set": _on_trigger, "promise_broken": _on_broken, "npc_changed": _on_cause})


# ------------------------------------------------------------------ CLI
USAGE = ("envelopes seal <cause> <npc> [--name N] [--template T] [--how dignity|humiliated|robbed|warned|healed|paid|plain] [--witnesses N] "
         "[--stakes high_gain|low_gain|risky_return|normal] [--place P] [--flag F] [--event E] [--after-days D] [--any] | list | due [--place P] [--flag F] | "
         "open <id> [--force] [--no-chain] | verify <id> | record <npc> | cause <npc> <life_saved|debt_paid|broken_by_loss|...> [note] | "
         "relapse <npc> [note] | broken <npc> | resolve <id> [note]")


def _body(g, a, prof, roller, dm):
    import cli_phase3 as C
    act, rest = (a.rest or ["list"])[0], (a.rest or [])[1:]
    if act == "seal":
        trig = {"place": a.place, "flag": a.flag, "event": a.event, "after_days": a.after_days, "mode": "any" if a.any else "all"}
        env = seal(g, roller, rest[0], rest[1], name=a.name, template=a.template, how=a.how or "plain", witnesses=a.witnesses or 0,
                   stakes=a.stakes or "normal", trigger=trig, prof=prof, note=" ".join(rest[2:]))
        if env is None:
            return {"summary": f"{rest[0]}: not sealed (envelopes are in LIGHT mode for this campaign)", "facts": []}
        rc = receipt(env)
        return {"summary": rc["line"], "facts": [{"type": "ENVELOPE_SEALED", **rc}, {"type": "ENVELOPE_SEALED_DM", "dm_only": True, "id": env["id"],
                "outcomes": env["sealed"]["outcomes"], "delay_days": env["sealed"]["delay_days"], "temperament": env["sealed"]["temperament"]}],
                "receipt": rc, **({"dm": env} if dm else {})}
    if act == "list":
        v = views(g, dm)
        return {"summary": f"{sum(1 for e in v if e['status'] == 'sealed')} sealed envelope(s)", "envelopes": v if dm else P3.strip_sealed(v)}
    if act == "due":
        C.need_dm(dm, "envelopes due")
        ids = due(g, place=a.place, flags=[a.flag] if a.flag else [], event=a.event)
        return {"summary": f"{len(ids)} envelope(s) due", "due": ids, "soon": director_items(g)}
    if act == "open":
        C.need_dm(dm, "envelopes open")
        r = open_envelope(g, rest[0], roller, prof, place=a.place, flags=[a.flag] if a.flag else [], event=a.event, force=a.force, chain=not a.no_chain)
        return {"summary": r["player_safe"]["line"], "facts": [{"type": "ENVELOPE_OPENED", **r["player_safe"]}, {"type": "ENVELOPE_OPENED_DM", "dm_only": True, **r["dm"]}], "reveal": r["player_safe"]}
    if act == "verify":
        v = verify(g, rest[0])
        if not dm:
            v = {k: v[k] for k in ("id", "ok", "hash", "status")} if st(g)["items"][rest[0]]["status"] == "sealed" else v
        return {"summary": f"{rest[0]}: hash {'VERIFIED' if v['ok'] else 'MISMATCH'}", "verify": v}
    if act == "record":
        C.need_dm(dm, "envelopes record")
        return {"summary": f"record for {rest[0]}", "record": record(g, rest[0])}
    if act == "cause":
        C.need_dm(dm, "envelopes cause")
        return {"summary": f"{rest[0]}: real cause for change logged ({rest[1]})", "cause": add_cause(g, rest[0], rest[1], " ".join(rest[2:]))}
    if act == "relapse":
        C.need_dm(dm, "envelopes relapse")
        return {"summary": f"{rest[0]}: relapse logged (the record hardens)", "encounter": log_encounter(g, rest[0], "relapse", " ".join(rest[1:]))}
    if act == "broken":
        C.need_dm(dm, "envelopes broken")
        return {"summary": f"promise to {rest[0]} broken", "envelopes": mark_broken(g, rest[0])}
    if act == "resolve":
        C.need_dm(dm, "envelopes resolve")
        return {"summary": f"{rest[0]} resolved", "result": resolve(g, rest[0], " ".join(rest[1:]))}
    raise ValueError("usage: " + USAGE)


def cmd(ctx, a):
    import cli_phase3 as C
    return C.run(ctx, "envelopes", _body)


def register(add):
    import cli_phase3 as C
    s = add("envelopes", cmd, help="Phase 3 #7 sealed-envelope consequences (temperament + repeat-offender record; hash-sealed at the choice): " + USAGE)
    s.add_argument("rest", nargs="*"); C.scope_arg(s)
    for f in ("--name", "--template", "--how", "--stakes", "--place", "--flag", "--event"):
        s.add_argument(f)
    s.add_argument("--witnesses", type=int); s.add_argument("--after-days", dest="after_days", type=float)
    s.add_argument("--any", action="store_true"); s.add_argument("--force", action="store_true"); s.add_argument("--no-chain", dest="no_chain", action="store_true")
