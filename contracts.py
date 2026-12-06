#!/usr/bin/env python3.11
"""contracts.py (Phase 3 #1, 2026-12-05, GENERAL, every campaign): CONTRACTS AND BARGAINS.  A deal run like law.

OFFER -> READ -> NEGOTIATE -> BIND -> WATCH -> ENFORCE or EXPLOIT -> RESOLVE.
  offer      a POWER (devil, demon, fey, hag, sea power, or a ship's ARTICLES with mundane enforcement) proposes exact clauses built from
             data/tables/contract_clauses.json: obligations, prohibitions, the price (term + collateral: soul, true name, years, a memory, a firstborn
             favour, a service, a possession, a share) and the power's own escape.  Each clause is plain, fine print or hidden (logged draws).
  read       a character inspects: a check (rolled through the logged dice service, or the player's own total) against each clause's spot DC finds
             fine print and hidden clauses; a harder reading of a clause finds its LOOPHOLE (Investigation / Insight / Arcana ...; a campaign may give a
             reader extra skills, e.g. a con artist's instincts).  What each character found is remembered (knowledge per reader).
  negotiate  counteroffers strike or soften clauses; the power's ATTITUDE and LEVERAGE decide how far it bends (a budget) and its PATIENCE runs out.
  sign       the contract binds; obligations and terms with a due date get a deadline.
  watch      every Phase 3 bus event is checked against bound contracts: a prohibition's watch event, an obligation's breach event, a missed due date.
             Breaches fire ONLY on events that match the signer (event data `who` == signer, or `contract` == id).
  enforce    the clause's penalty in the fiction (pain, a mark, a lost memory, a collector, a curse, forfeit, marooning); dice through the Roller.
  exploit    a discovered loophole: void the clause, void the contract, reopen negotiation, or TURN it on the power.
  resolve    fulfilled | voided | broken | inherited.  The power REMEMBERS how it was treated (memory -> its attitude at the next offer).
NPC contracts (phase 3 of the plan): any two parties can be bound; the party can `discover` them, `steal` the document, carry it as treasure.

SEALED CONTENT: a campaign's DM-only seed (data/world/campaigns/<scope>/_dm_only/phase3/contracts_seed.json) may import the STRUCTURE of a sealed
companion contract: clause slots that point at the sealed chain by reference (`sealed_ref`) and carry no text.  This module never opens a sealed
chain file; sealed slots are reported only as "sealed: see the chain's sealed view" in DM output and never appear in player-safe output.

State: game['phase3']['contracts'] = {seq, items{id: contract}, powers{power_id: {memory[], attitude}}, imported[]}.
CLI: contract offer <power> --signer <id> [--boon text] | read <id> --who <id> [--skill investigation] [--total N | --mod N] | negotiate <id> <clause> [--total N]
     | sign <id> | status [<id>] | exploit <id> <clause> --who <id> | fulfill <id> <clause> | breach-check <event> [--who] | event <kind> --who <id>
     | discover <id> --who <id> | steal <id> --who <id> | powers | sealed <id> (DM) | import (DM)"""
import copy

import phase3profile as P3

SYS = "contracts"


def T():
    return P3.table("contract_clauses")


def st(g):
    s = P3.state(g, SYS)
    s.setdefault("items", {}); s.setdefault("powers", {}); s.setdefault("seq", 0); s.setdefault("imported", [])
    return s


def powers(prof):
    return (prof.get(SYS) or {}).get("powers") or {}


def power(prof, pid):
    p = powers(prof).get(pid)
    if not p:
        raise KeyError(f"unknown power {pid!r}; campaign powers: {sorted(powers(prof))}")
    return p


def _fmt(text, **kw):
    out = str(text)
    for k, v in kw.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def attitude_of(g, pid, prof):
    """The power's attitude now: its authored attitude, shifted by how the party treated it before (its memory)."""
    base = power(prof, pid).get("attitude", "indifferent")
    order = ["hostile", "indifferent", "friendly"]
    i = order.index(base) if base in order else 1
    mem = (st(g)["powers"].get(pid) or {}).get("memory", [])
    shift = sum({"respected": 1, "fulfilled": 1, "cheated": -1, "broke_contract": -1, "exploited_loophole": -1, "bargained_hard": 0}.get(m["how"], 0) for m in mem)
    return order[max(0, min(2, i + max(-2, min(2, shift))))]


def remember(g, pid, how, t=None, note=""):
    s = st(g)
    p = s["powers"].setdefault(pid, {"memory": []})
    p["memory"].append({"how": how, "t": P3.now(g) if t is None else t, "note": note})
    return p


# ------------------------------------------------------------------ offer
def offer(g, roller, pid, signer, boon="what was asked for", prof=None, t=None, extra_obligation=None):
    prof = prof or P3.load()
    tb = T()
    pw = power(prof, pid)
    ptype = pw["type"]
    pool = tb["clauses"][ptype]
    s = st(g)
    cid = P3.next_id(s, "CON")
    cw = {c: tb["collateral"][c]["weight"] or 1 for c in (pw.get("collateral") or tb["collateral_by_type"][ptype])}
    coll = P3.pick(roller, cw, f"contract {cid} collateral ({pid})", who="contracts")
    days = P3.roll_total(roller, pw.get("days_dice", "1d10+3"), f"contract {cid} days", who="contracts")
    fill = {"signer": signer, "power": pw.get("name", pid), "boon": boon, "days": days}
    fill["collateral"] = _fmt(tb["collateral"][coll]["text"], **fill)
    chosen = []
    for kind in ("obligation", "prohibition"):
        opts = [c for c in pool if c["kind"] == kind]
        if opts:
            pid_ = P3.pick(roller, [c["id"] for c in opts], f"contract {cid} {kind}", who="contracts")
            chosen.append(next(c for c in opts if c["id"] == pid_))
    extra = pw.get("extra_obligation_chance", 0.35 if ptype == "devil" else 0.0) if extra_obligation is None else (1.0 if extra_obligation else 0.0)
    rest = [c for c in pool if c["kind"] == "obligation" and c not in chosen]
    if rest and P3.chance(roller, extra, f"contract {cid} extra obligation", who="contracts"):
        chosen.append(rest[0])
    chosen += [c for c in pool if c["kind"] == "term"][:1]
    chosen += [c for c in pool if c["kind"] == "escape"][:1]
    chosen = chosen[: tb["settings"]["max_clauses"]]
    vw = tb["visibility_weights"][ptype]
    clauses = []
    for i, c in enumerate(chosen):
        if c.get("visibility"):
            vis = c["visibility"]
        elif c["kind"] == "term":
            vis = "plain"
        else:
            vis = P3.pick(roller, {k: v for k, v in vw.items() if v > 0}, f"contract {cid} clause {c['id']} visibility", who="contracts")
        clauses.append({"n": i + 1, "id": c["id"], "kind": c["kind"], "text": _fmt(c["text"], **fill), "visibility": vis,
                        "watch": list(c.get("watch") or []), "breach_on": list(c.get("breach_on") or []), "due_days": c.get("due_days"),
                        "penalty": copy.deepcopy(c.get("penalty")), "loophole": ({**c["loophole"], "text": _fmt(c["loophole"]["text"], **fill)} if c.get("loophole") else None),
                        "status": "active", "found_by": [], "loophole_found_by": []})
    att = attitude_of(g, pid, prof)
    con = {"id": cid, "power": pid, "power_type": ptype, "power_name": pw.get("name", pid), "signer": signer, "parties": [signer, pid], "boon": boon,
           "collateral": coll, "collateral_text": fill["collateral"], "clauses": clauses, "status": "offered", "t": P3.now(g) if t is None else t,
           "attitude": att, "leverage": int(pw.get("leverage", 1)), "bend_left": T()["settings"]["attitude_bend"][att] + max(0, 2 - int(pw.get("leverage", 1))),
           "patience": int(pw.get("patience", T()["settings"]["patience"])), "breaches": [], "holder": pid, "known_to": [signer], "turned": False}
    s["items"][cid] = con
    P3.publish(g, "contract_offered", {"id": cid, "who": signer, "power": pid}, prof=prof)
    return con


# ------------------------------------------------------------------ read / negotiate / sign
def _readers(prof):
    return (prof.get(SYS) or {}).get("readers") or {}


def read(g, cid, who, skill="investigation", total=None, roller=None, mod=0, prof=None):
    """A reading check.  -> {total, found[], loopholes[]} (what this reader newly found)."""
    prof = prof or P3.load()
    con = st(g)["items"][cid]
    tb = T()["settings"]
    rd = _readers(prof).get(who) or {}
    if total is None:
        if roller is None:
            raise ValueError("read needs --total (the player's roll) or the engine roller")
        total = int(roller.d20(mod, who=who, context=f"contract read {cid} ({skill})")["total"])
    eff = int(total) + int(rd.get("read_bonus", 0))
    found, holes = [], []
    for c in con["clauses"]:
        if c.get("sealed"):
            continue                                                       # sealed slots are read only through the chain's own reveal
        dc = tb["spot_dc"][c["visibility"]] + (tb["hidden_dc_bonus"] if c["visibility"] == "hidden" else 0)
        if who not in c["found_by"] and eff >= dc:
            c["found_by"].append(who); found.append(c["n"])
        lh = c.get("loophole")
        skills = set((lh or {}).get("skills") or []) | set(rd.get("loophole_skills") or [])
        if lh and who in c["found_by"] and who not in c["loophole_found_by"] and skill in skills and eff >= int(lh.get("dc", tb.get("loophole_dc_default", 18))):
            c["loophole_found_by"].append(who); holes.append(c["n"])
    if who not in con["known_to"]:
        con["known_to"].append(who)
    return {"id": cid, "who": who, "skill": skill, "total": eff, "found": found, "loopholes": holes, "reader_note": rd.get("note")}


def negotiate(g, cid, clause_n, total, approach="persuade", prof=None):
    """A counteroffer on one clause.  Success (total >= DC 15 + 2 x leverage) and bend budget left -> the clause is struck (a term is softened).
    Failure costs the power's patience; at zero the offer is withdrawn."""
    con = st(g)["items"][cid]
    if con["status"] not in ("offered", "negotiating"):
        raise ValueError(f"{cid} is {con['status']}: nothing to negotiate")
    tb = T()["settings"]
    c = next(x for x in con["clauses"] if x["n"] == int(clause_n))
    dc = tb["negotiation_dc"] + tb["leverage_dc_step"] * con["leverage"]
    con["status"] = "negotiating"
    if int(total) >= dc and con["bend_left"] > 0:
        con["bend_left"] -= 1
        if c["kind"] == "term":
            c["text"] += " (softened: half now, half on fulfilment)"; c["softened"] = True
        else:
            c["status"] = "struck"
        remember(g, con["power"], "bargained_hard")
        return {"id": cid, "clause": c["n"], "result": "conceded", "dc": dc, "bend_left": con["bend_left"]}
    con["patience"] -= 1
    if con["patience"] <= 0:
        con["status"] = "withdrawn"
        return {"id": cid, "clause": c["n"], "result": "withdrawn", "dc": dc}
    return {"id": cid, "clause": c["n"], "result": "refused", "dc": dc, "patience": con["patience"]}


def sign(g, cid, t=None, prof=None):
    con = st(g)["items"][cid]
    if con["status"] not in ("offered", "negotiating"):
        raise ValueError(f"{cid} is {con['status']}: cannot sign")
    t = P3.now(g) if t is None else t
    con["status"] = "bound"; con["signed_t"] = t
    for c in con["clauses"]:
        if c["status"] == "active" and c.get("due_days"):
            c["due_at"] = t + float(c["due_days"]) * P3.DAY
    P3.publish(g, "contract_signed", {"id": cid, "who": con["signer"], "power": con["power"]}, prof=prof)
    return con


# ------------------------------------------------------------------ watch / enforce / exploit / resolve
def _enforce(g, con, c, why, roller=None, t=None):
    pen = c.get("penalty") or {}
    hit = {"contract": con["id"], "clause": c["n"], "clause_id": c["id"], "why": why, "t": P3.now(g) if t is None else t, "penalty": pen.get("kind"), "text": pen.get("text")}
    if pen.get("dice") and roller is not None:
        hit["roll"] = P3.roll_total(roller, pen["dice"], f"contract {con['id']} enforcement ({c['id']})", who="contracts")
    con["breaches"].append(hit)
    c["breached"] = c.get("breached", 0) + 1
    return hit


def check_event(g, kind, data=None, roller=None, prof=None):
    """Run one event past every bound contract.  -> [breach or escape facts].  Matches ONLY the signer (or the contract id)."""
    data = data or {}
    out = []
    for con in st(g)["items"].values():
        if con["status"] != "bound":
            continue
        if data.get("contract") not in (None, con["id"]):
            continue
        if data.get("contract") != con["id"] and data.get("who") != con["signer"]:
            continue
        for c in con["clauses"]:
            if c["status"] != "active" or c.get("sealed"):
                continue
            if c["kind"] == "escape" and kind in c["watch"]:
                con["status"] = "voided"; con["voided_by"] = f"escape clause {c['n']} ({kind})"
                out.append({"type": "CONTRACT_ESCAPED", "dm_only": True, "contract": con["id"], "clause": c["n"], "event": kind})
                remember(g, con["power"], "exploited_loophole", note="escape clause")
                break
            if (c["kind"] == "prohibition" and kind in c["watch"]) or (c["kind"] in ("obligation", "term") and kind in c["breach_on"]):
                hit = _enforce(g, con, c, kind, roller)
                out.append({"type": "CONTRACT_BREACH", "dm_only": True, **hit})
                out.append({"type": "CONTRACT_BITES", "who": con["signer"], "line": f"The contract {con['signer']} signed tightens: {hit['text'] or 'something is owed'}."})
    return out


def exploit(g, cid, clause_n, who):
    con = st(g)["items"][cid]
    c = next(x for x in con["clauses"] if x["n"] == int(clause_n))
    if not c.get("loophole") or who not in c["loophole_found_by"]:
        raise ValueError(f"{who} has not found a loophole in clause {clause_n}")
    eff = c["loophole"]["effect"]
    if eff == "void_clause":
        c["status"] = "voided"
    elif eff == "void":
        con["status"] = "voided"; con["voided_by"] = f"loophole in clause {c['n']}"
    elif eff == "renegotiate":
        con["status"] = "negotiating" if con["status"] in ("offered", "negotiating", "bound") else con["status"]; con["bend_left"] += 1; con["patience"] += 1
    elif eff == "turn":
        con["turned"] = True; con["holder"] = who
    remember(g, con["power"], "exploited_loophole", note=f"{who}: clause {c['n']}")
    return {"id": cid, "clause": c["n"], "effect": eff, "status": con["status"], "turned": con["turned"]}


def fulfill(g, cid, clause_n=None):
    con = st(g)["items"][cid]
    if clause_n is None:
        con["status"] = "fulfilled"; remember(g, con["power"], "fulfilled")
        return {"id": cid, "status": "fulfilled"}
    c = next(x for x in con["clauses"] if x["n"] == int(clause_n))
    c["status"] = "fulfilled"
    if all(x["status"] != "active" or x["kind"] in ("escape", "prohibition") for x in con["clauses"]):
        con["status"] = "fulfilled"; remember(g, con["power"], "fulfilled")
    return {"id": cid, "clause": c["n"], "status": c["status"], "contract": con["status"]}


def resolve(g, cid, how, heir=None):
    con = st(g)["items"][cid]
    if how not in ("fulfilled", "voided", "broken", "inherited"):
        raise ValueError("resolve how: fulfilled | voided | broken | inherited")
    con["status"] = how
    if how == "inherited":
        con["signer"] = heir or con["signer"]; con["status"] = "bound"; con["inherited"] = True
    if how == "broken":
        remember(g, con["power"], "broke_contract")
    return {"id": cid, "status": con["status"], "signer": con["signer"]}


def discover(g, cid, who):
    con = st(g)["items"][cid]
    if who not in con["known_to"]:
        con["known_to"].append(who)
    return {"id": cid, "known_to": con["known_to"]}


def steal(g, cid, who):
    con = st(g)["items"][cid]
    con["holder"] = who
    return {"id": cid, "holder": who, "item": as_item(con)}


def as_item(con):
    return f"a signed contract between {con['signer']} and {con['power_name']} ({con['id']})"


def on_time(g, t0, t1, roller=None, prof=None):
    """Missed due dates become breaches (obligations and terms with due_days).  Deterministic apart from penalty dice."""
    out = []
    for con in P3.peek_state(g, SYS).get("items", {}).values():
        if con["status"] != "bound":
            continue
        for c in con["clauses"]:
            if c["status"] == "active" and c.get("due_at") and t0 < c["due_at"] <= t1:
                kind = (c.get("breach_on") or ["due_missed"])[0]
                hit = _enforce(g, con, c, f"due date passed ({kind})", roller, t1)
                out.append({"type": "CONTRACT_BREACH", "dm_only": True, **hit})
    return out


# ------------------------------------------------------------------ sealed import (structure only)
def import_seeds(g, sid=None, prof=None):
    """Import the DM-only contract seeds of a campaign (structure only).  Idempotent.  -> imported ids."""
    prof = prof or P3.load(sid)
    sid = sid or prof.get("scope")
    seed = P3.dm_seed(sid, "contracts_seed.json") or {}
    s = st(g)
    out = []
    for sc in seed.get("contracts", []):
        if sc["id"] in s["imported"]:
            continue
        con = {"id": sc["id"], "power": sc.get("power", "sealed_power"), "power_type": sc.get("power_type", "sealed"), "power_name": sc.get("power_name", "an unnamed power"),
               "signer": sc["signer"], "parties": [sc["signer"], sc.get("power", "sealed_power")], "boon": "(sealed)", "collateral": sc.get("collateral", "sealed"),
               "collateral_text": "(sealed)", "status": sc.get("status", "bound"), "t": P3.now(g), "attitude": sc.get("attitude", "hostile"), "leverage": int(sc.get("leverage", 3)),
               "bend_left": 0, "patience": 0, "breaches": [], "holder": sc.get("holder", sc.get("power", "sealed_power")), "known_to": [sc["signer"]], "turned": False,
               "sealed_ref": sc.get("sealed_ref"), "player_safe": sc.get("player_safe"),
               "clauses": [{"n": i + 1, "id": f"sealed_{i + 1}", "kind": k.get("kind", "obligation"), "text": None, "visibility": "hidden", "sealed": True,
                            "sealed_ref": sc.get("sealed_ref"), "watch": [], "breach_on": [], "due_days": None, "penalty": None, "loophole": None, "status": "active",
                            "found_by": [], "loophole_found_by": []} for i, k in enumerate(sc.get("clause_slots", []))]}
        s["items"][con["id"]] = con
        s["imported"].append(con["id"])
        out.append(con["id"])
    return out


# ------------------------------------------------------------------ views
def player_view(con, party_ids=()):
    """What the party can read: plain clauses, plus fine print / hidden clauses someone in the party found.  Sealed slots never appear."""
    seen = set(party_ids) | {con["signer"]}
    cls = []
    for c in con["clauses"]:
        if c.get("sealed") or c["status"] == "struck":
            continue
        if c["visibility"] == "plain" or seen & set(c["found_by"]):
            row = {"n": c["n"], "kind": c["kind"], "text": c["text"], "status": c["status"]}
            if c.get("loophole") and seen & set(c["loophole_found_by"]):
                row["loophole"] = c["loophole"]["text"]
            cls.append(row)
    out = {"id": con["id"], "between": f"{con['signer']} and " + (con["power_name"] if not con.get("sealed_ref") else "an unknown power"), "status": con["status"], "clauses": cls}
    if con.get("sealed_ref"):
        out["note"] = con.get("player_safe") or "bound by a contract whose terms are not known"
    return out


def dm_view(con):
    v = copy.deepcopy(con)
    for c in v["clauses"]:
        if c.get("sealed"):
            c["text"] = "SEALED: read only through the companion chain's own sealed view"
    return v


def director_items(g):
    out = []
    for con in P3.peek_state(g, SYS).get("items", {}).values():
        if con.get("status") != "bound":
            continue
        dues = [c for c in con["clauses"] if c.get("status") == "active" and c.get("due_at")]
        row = {"id": con["id"], "signer": con["signer"], "power": con["power"], "breaches": len(con.get("breaches", []))}
        if dues:
            row["next_due_t"] = min(c["due_at"] for c in dues)
        if con.get("sealed_ref"):
            row["sealed"] = True
        out.append(row)
    return out


# ------------------------------------------------------------------ bus: every event is watched
def _on_any(g, ev, ctx):
    if ev["k"].startswith("contract_"):
        return []
    return check_event(g, ev["k"], ev["d"], ctx.get("roller"), ctx.get("prof"))


SUBSCRIBES = {"*": _on_any}


# ------------------------------------------------------------------ CLI
USAGE = ("contract offer <power> --signer <id> [--boon text] | read <id> --who <id> [--skill s] [--total N | --mod N] | negotiate <id> <clause n> --total N | "
         "sign <id> | status [<id>] | exploit <id> <clause n> --who <id> | fulfill <id> [clause n] | resolve <id> fulfilled|voided|broken|inherited [--heir id] | "
         "event <kind> --who <id> | discover <id> --who <id> | steal <id> --who <id> | powers | sealed <id> | import")


def _body(g, a, prof, roller, dm):
    import cli_phase3 as C
    act, rest = (a.rest or ["status"])[0], (a.rest or [])[1:]
    pcs, comps = P3.party(prof)
    if act == "offer":
        C.need_dm(dm, "contract offer")
        con = offer(g, roller, rest[0], a.signer or (pcs[0] if pcs else "party"), a.boon or "what was asked for", prof)
        return {"summary": f"{con['power_name']} offers terms ({len(con['clauses'])} clauses; some may not be plain)", "contract": player_view(con, pcs + comps),
                "facts": [{"type": "CONTRACT_OFFER_DM", "dm_only": True, "contract": dm_view(con)}]}
    if act == "read":
        r = read(g, rest[0], a.who, a.skill or "investigation", a.total, roller, a.mod or 0, prof)
        con = st(g)["items"][rest[0]]
        return {"summary": f"{a.who} reads {rest[0]}: {len(r['found'])} clause(s) newly found, {len(r['loopholes'])} loophole(s)", "reading": r, "contract": player_view(con, pcs + comps)}
    if act == "negotiate":
        r = negotiate(g, rest[0], rest[1], a.total, prof=prof)
        return {"summary": f"clause {rest[1]}: {r['result']}", "result": r}
    if act == "sign":
        con = sign(g, rest[0], prof=prof)
        return {"summary": f"{rest[0]} is signed and binding", "contract": player_view(con, pcs + comps)}
    if act == "status":
        if rest:
            con = st(g)["items"][rest[0]]
            return {"summary": f"{rest[0]}: {con['status']}", "contract": dm_view(con) if dm else player_view(con, pcs + comps)}
        items = list(st(g)["items"].values())
        return {"summary": f"{len(items)} contract(s)", "contracts": [dm_view(c) if dm else player_view(c, pcs + comps) for c in items if dm or set(c["known_to"]) & set(pcs + comps)]}
    if act == "exploit":
        r = exploit(g, rest[0], rest[1], a.who)
        return {"summary": f"loophole used: {r['effect']}", "result": r}
    if act == "fulfill":
        C.need_dm(dm, "contract fulfill")
        return {"summary": "fulfilled", "result": fulfill(g, rest[0], rest[1] if len(rest) > 1 else None)}
    if act == "resolve":
        C.need_dm(dm, "contract resolve")
        return {"summary": f"{rest[0]} {rest[1]}", "result": resolve(g, rest[0], rest[1], a.heir)}
    if act == "event":
        C.need_dm(dm, "contract event")
        facts = P3.publish(g, rest[0], {"who": a.who}, roller=roller, prof=prof)
        return {"summary": f"event {rest[0]}: {sum(1 for f in facts if f['type'] == 'CONTRACT_BREACH')} breach(es)", "facts": facts}
    if act == "discover":
        return {"summary": f"{a.who} learns of {rest[0]}", "result": discover(g, rest[0], a.who)}
    if act == "steal":
        C.need_dm(dm, "contract steal")
        return {"summary": f"{a.who} holds {rest[0]}", "result": steal(g, rest[0], a.who)}
    if act == "powers":
        C.need_dm(dm, "contract powers")
        return {"summary": f"{len(powers(prof))} power(s)", "powers": {k: {**v, "attitude_now": attitude_of(g, k, prof)} for k, v in powers(prof).items()}}
    if act == "sealed":
        C.need_dm(dm, "contract sealed")
        return {"summary": f"{rest[0]} (DM view; sealed slots stay sealed)", "contract": dm_view(st(g)["items"][rest[0]])}
    if act == "import":
        C.need_dm(dm, "contract import")
        ids = import_seeds(g, prof=prof)
        return {"summary": f"{len(ids)} contract seed(s) imported (structure only)", "imported": ids}
    raise ValueError("usage: " + USAGE)


def cmd(ctx, a):
    import cli_phase3 as C
    return C.run(ctx, "contract", _body)


def register(add):
    import cli_phase3 as C
    s = add("contract", cmd, help="Phase 3 #1 contracts and bargains (clauses, reading checks, negotiation, breaches, loopholes): " + USAGE)
    s.add_argument("rest", nargs="*"); C.scope_arg(s)
    for f in ("--signer", "--boon", "--who", "--skill", "--heir"):
        s.add_argument(f)
    s.add_argument("--total", type=int); s.add_argument("--mod", type=int)
