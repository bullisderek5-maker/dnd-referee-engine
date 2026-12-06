#!/usr/bin/env python3.11
"""fortune.py (Phase 3 #10, 2026-12-05, GENERAL, every campaign): FORTUNE'S LEDGER.  Luck with a memory, without cheating.

The engine never fudges.  Every d20 a party member rolls is already in the dice audit log (engine rolls AND physical player rolls).  This module
reads ONLY that log: each natural is compared with what was expected (10.5 straight, 13.825 with advantage, 7.175 with disadvantage) and a
character's LUCK DEFICIT moves with an exponential memory (old rolls fade).  A natural 1 counts a little extra (it stings).

  * cold streak: the deficit passes the threshold -> an OWED FORTUNE is created for that character and the deficit resets.
  * hot streak:  nothing is taken away (no punishment); past the hot mark the ledger simply resets to zero.
  * paying:      the director surfaces owed fortunes; the DM spends one at a fitting moment as a STORY BEAT from data/tables/fortune_boons.json
                 (+ the campaign's own flavor).  A boon is a small in-world thing: a lucky find, a stranger's kindness, a timely omen.
                 It NEVER changes a roll (the validator refuses any boon that carries a bonus, advantage, reroll or result).
  * companions:  the party's companions keep ledgers too (phase 3 of the plan: companion luck).

Which log lines belong to which character: profile party.dice_aliases (per campaign).  The ledger keeps a cursor (audit seq) so it only reads new rolls.
State: game['phase3']['fortune'] = {cursor, chars{id: {deficit, rolls, since_boon, recent[]}}, owed[], paid[]}.
CLI: fortune ledger | owed | spend <owed id> [--scene travel|town|rest|combat_aftermath|dungeon|social] | catch-up   (DM-only)"""
import dice

import phase3profile as P3

SYS = "fortune"


def T():
    return P3.table("fortune_boons")


def st(g):
    s = P3.state(g, SYS)
    s.setdefault("cursor", 0); s.setdefault("chars", {}); s.setdefault("owed", []); s.setdefault("paid", []); s.setdefault("seq", 0)
    return s


def settings(prof=None):
    out = dict(T()["settings"])
    out.update(((prof or {}).get(SYS) or {}).get("settings") or {})
    return out


def alias_map(prof):
    """-> {log 'who' string (lower): character id} for the PCs and companions of this campaign."""
    p = prof.get("party") or {}
    out = {}
    for cid in list(p.get("pcs") or []) + (list(p.get("companions") or []) if ((prof.get(SYS) or {}).get("companions", True)) else []):
        out[cid.lower()] = cid
        out[f"pc:{cid}".lower()] = cid
    for cid, names in (p.get("dice_aliases") or {}).items():
        for n in names:
            out[str(n).lower()] = cid
    return out


def natural_of(rec):
    """-> (natural d20, mode) for a logged roll whose first dice term is a d20 test, else None."""
    if rec.get("kind") != "roll":
        return None
    expr = str(rec.get("expr") or "").lower().replace(" ", "")
    if "d20" not in expr:
        return None
    head = expr.split("+")[0].split("-")[0]
    if head not in ("1d20", "d20", "2d20kh1", "2d20kl1", "2d20kh", "2d20kl"):
        return None
    faces = (rec.get("dice") or [[]])[0]
    if not faces:
        return None
    adv = rec.get("adv")
    if head.startswith("2d20") or (adv in ("adv", "dis") and len(faces) >= 2):
        mode = "adv" if ("kh" in head or adv == "adv") else "dis"
        nat = max(faces[:2]) if mode == "adv" else min(faces[:2])
    else:
        mode, nat = "straight", faces[0]
    if not (1 <= int(nat) <= 20):
        return None
    return int(nat), mode


def apply_roll(ch, nat, mode, cfg, exp):
    """One natural into one character's ledger.  Pure on the dict.  -> 'owed' | 'hot_reset' | None."""
    d = float(ch.get("deficit", 0.0)) * cfg["decay"] + (exp[mode] - nat)
    if nat == 1:
        d += cfg["nat1_extra"]
    elif nat == 20:
        d -= cfg["nat20_extra"]
    ch["rolls"] = int(ch.get("rolls", 0)) + 1
    ch["since_boon"] = int(ch.get("since_boon", 0)) + 1
    ch.setdefault("recent", []).append(nat)
    ch["recent"] = ch["recent"][-12:]
    ev = None
    if d >= cfg["threshold"] and ch["since_boon"] >= cfg["min_rolls_between"]:
        ev, d, ch["since_boon"] = "owed", 0.0, 0
    elif d <= -cfg["hot_reset"]:
        ev, d = "hot_reset", 0.0
    ch["deficit"] = round(max(cfg["floor"], d), 4)
    return ev


def catch_up(g, prof=None, log=None, records=None):
    """Read the dice log from the cursor; update every character's ledger; create owed fortunes.  -> new owed entries.
    The ledger is computed ONLY from logged dice: `records` (tests) or the audit log."""
    prof = prof or P3.load()
    s = st(g)
    cfg = settings(prof)
    exp = T()["expected_natural"]
    amap = alias_map(prof)
    if records is None:
        records = (log or dice.AuditLog()).read()
    if records and records[-1].get("seq", 0) < s["cursor"]:
        s["cursor"] = 0                                     # a fresh log (new home): start over
    new = []
    for rec in records:
        if rec.get("seq", 0) <= s["cursor"]:
            continue
        s["cursor"] = rec.get("seq", s["cursor"])
        cid = amap.get(str(rec.get("who") or "").lower())
        if not cid:
            continue
        nm = natural_of(rec)
        if not nm:
            continue
        ch = s["chars"].setdefault(cid, {"deficit": 0.0, "rolls": 0, "since_boon": 0, "recent": []})
        ev = apply_roll(ch, nm[0], nm[1], cfg, exp)
        ch["last_seq"] = rec.get("seq")
        if ev == "owed":
            open_for = [o for o in s["owed"] if o["who"] == cid and o["status"] == "owed"]
            if len(open_for) < cfg["max_owed_per_char"]:
                o = {"id": P3.next_id(s, "LUCK"), "who": cid, "t": P3.now(g), "seq": rec.get("seq"), "status": "owed", "recent": list(ch["recent"])}
                s["owed"].append(o); new.append(o)
        elif ev == "hot_reset":
            ch.setdefault("hot_resets", 0); ch["hot_resets"] += 1
    return new


def boons(scene, prof=None):
    own = (((prof or {}).get(SYS) or {}).get("boons") or {}).get(scene) or []
    return list(own) + list(T()["scenes"].get(scene) or [])


def validate_boons(prof=None):
    """-> problems: any boon that would touch a number (bonus, advantage, reroll ...) or lacks text."""
    bad = []
    forb = set(T()["forbidden_keys"])
    scenes = set(T()["scenes"]) | set((((prof or {}).get(SYS) or {}).get("boons") or {}))
    for sc in scenes:
        for b in boons(sc, prof):
            if forb & set(b):
                bad.append((sc, b.get("id"), sorted(forb & set(b))))
            if not b.get("text") or not b.get("id"):
                bad.append((sc, b.get("id"), "missing text/id"))
    return bad


def spend(g, roller, oid, scene="town", prof=None):
    """Pay one owed fortune as a story beat (one logged pick).  -> {player_safe, dm}.  Never touches a roll."""
    prof = prof or P3.load()
    s = st(g)
    o = next(x for x in s["owed"] if x["id"] == oid)
    if o["status"] != "owed":
        raise ValueError(f"{oid} is already {o['status']}")
    opts = boons(scene, prof)
    if not opts:
        raise ValueError(f"no boons for scene {scene!r}")
    bid = P3.pick(roller, {b["id"]: 1 for b in opts}, f"fortune boon for {o['who']} ({scene})", who="fortune")
    b = next(x for x in opts if x["id"] == bid)
    o.update({"status": "paid", "paid_t": P3.now(g), "boon": bid, "scene": scene})
    s["paid"].append(oid)
    return {"player_safe": {"who": o["who"], "line": b["text"]}, "dm": {"id": oid, "boon": b, "who": o["who"], "scene": scene}}


def peek_owed(g, prof=None):
    """Read-only: booked unpaid fortunes, plus any the log would create now (computed on a COPY; booking happens on time passing or `fortune ledger`)."""
    import copy
    prof = prof or P3.load()
    booked = [{"id": o["id"], "who": o["who"]} for o in P3.peek_state(g, SYS).get("owed", []) if o["status"] == "owed"]
    try:
        g2 = {"t": P3.now(g), "phase3": {SYS: copy.deepcopy(P3.peek_state(g, SYS))}}
        pending = [{"who": o["who"], "pending": True} for o in catch_up(g2, prof)]
    except Exception:
        pending = []
    return booked + pending


def on_time(g, t0, t1, roller=None, prof=None):
    """Time passing books the ledger from the dice log (deterministic: no dice of its own).  -> DM-only FORTUNE_OWED facts."""
    new = catch_up(g, prof)
    return [{"type": "FORTUNE_OWED", "dm_only": True, "id": o["id"], "who": o["who"]} for o in new]


def ledger(g):
    s = P3.peek_state(g, SYS)
    return {cid: {k: v for k, v in ch.items()} for cid, ch in (s.get("chars") or {}).items()}


def director_items(g):
    return [{"id": o["id"], "who": o["who"], "since_t": o["t"], "advice": "spend at a fitting moment as a small in-world beat (fortune spend)"}
            for o in P3.peek_state(g, SYS).get("owed", []) if o.get("status") == "owed"]


# ------------------------------------------------------------------ CLI
USAGE = "fortune ledger | owed | spend <LUCK-id> [--scene travel|town|rest|combat_aftermath|dungeon|social] | catch-up   (DM-only)"


def _body(g, a, prof, roller, dm):
    import cli_phase3 as C
    C.need_dm(dm, "fortune")
    act, rest = (a.rest or ["ledger"])[0], (a.rest or [])[1:]
    new = catch_up(g, prof)
    if act in ("ledger", "catch-up"):
        return {"summary": f"fortune ledger: {len(ledger(g))} character(s); {len(new)} new owed", "ledger": ledger(g), "new_owed": new, "owed": director_items(g)}
    if act == "owed":
        return {"summary": f"{len(director_items(g))} owed fortune(s)", "owed": director_items(g)}
    if act == "spend":
        r = spend(g, roller, rest[0], a.scene or "town", prof)
        return {"summary": r["player_safe"]["line"], "facts": [{"type": "FORTUNE_BEAT", **r["player_safe"]}, {"type": "FORTUNE_BEAT_DM", "dm_only": True, **r["dm"]}]}
    raise ValueError("usage: " + USAGE)


def cmd(ctx, a):
    import cli_phase3 as C
    return C.run(ctx, "fortune", _body)


def register(add):
    import cli_phase3 as C
    s = add("fortune", cmd, help="Phase 3 #10 Fortune's Ledger (luck memory from the dice log; pays back in story, never in numbers): " + USAGE)
    s.add_argument("rest", nargs="*"); s.add_argument("--scene"); C.scope_arg(s)
