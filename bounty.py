#!/usr/bin/env python3.11
"""bounty.py (FB-139, Agent C): the BOUNTY BOARD (Witcher contracts, Ghost of Tsushima / Yotei style).  OPT-IN (needs pursuit_xp.enabled), tables are GENERIC and per-campaign overridable.

You come into town, talk to someone, and they have work.  `bounty board <town>` rolls ONE seed on the engine dice and builds 1-4 offers (by town size).  Every offer has a pitcher who KNOWS
how hard it is and says so (a candid pitch, a rumor, a caveat: player-safe text), a gp reward and an XP range that scale with DIFFICULTY (trivial / low / moderate / high / deadly), 1-4 investigation
clues, and an expiry.  Difficulty maps to a CR band (fractions of the effective party level, capped at 1.5x) and to the existing encounter budget (budget.party_budget, with the FB-137
difficulty_scaling level offset when the campaign has it); that mapping is DM-ONLY and never printed to the player.
States: offered -> accepted -> tracking (a clue found) -> completed | failed;  offered -> declined | expired;  accepted/tracking -> expired (deadline passed).
Accepting registers a PURSUIT (pursuit_xp.declare, kind 'bounty') so XP goes through the Pursuit channel with the usual grade (full / partial 60 / fail-forward 25), effort and anti-farm.
Resolution by ANY method pays: fight, talk them down, stealth, a trick, a trade or a buy-off.  Coin goes to the party purse (purse.add) unless `hold` names who carries it
(the optional the demo setting convention: found coin stays with the finder until the next long rest; this module never edits ship_storerooms.json).
"""
import json, math, os, random
import common
import xp_channels as XC
import pursuit_xp as PX

STATES = ("offered", "accepted", "tracking", "completed", "failed", "declined", "expired")
OPEN = ("offered", "accepted", "tracking")
OPTIONAL = ["bring the target in alive", "recover whatever was stolen", "settle it without bloodshed", "learn who has been paying them"]


class BountyError(Exception):
    pass


def tables(sid=None):
    t = XC._read(common.static_path("tables", "bounty_tables.json"))
    t = XC._merge(t, (t.get("campaigns") or {}).get(sid or "", {}))
    if sid:
        try:
            import scope
            t = XC._merge(t, XC._read(os.path.join(scope.scope_dir(sid), "bounty_tables.json")))
        except Exception:
            pass
    return t


def state(g):
    b = g.setdefault("bounty", {})
    b.setdefault("seq", 0)
    b.setdefault("offers", {})
    b.setdefault("boards", {})
    return b


def _scaling(sid):
    try:
        import scope
        sc = (scope.campaign_cfg(sid).get("encounter_defaults") or {}).get("difficulty_scaling") or {}
        return int(sc.get("level_offset", 0)) if sc.get("enabled") else 0
    except Exception:
        return 0


def tier_info(T, tier, level, size, offset=0):
    """DM-ONLY mapping of a difficulty tier to a CR band and the encounter budget."""
    import budget as BG
    td = T["tier_defs"][tier]
    leff = max(1, min(20, level + offset))
    lo = round(td["cr_frac"][0] * leff, 1)
    hi = round(min(td["cr_frac"][1] * leff, math.floor(leff * 1.5)), 1)
    band = td["budget_band"]
    budget_xp = int(BG.party_budget(leff, size, band) * td["budget_mult"])
    return {"tier": tier, "effective_level": leff, "cr_band": [lo, hi], "budget_xp": budget_xp, "budget_band": band}


def spoken(g, name=None):
    """Names spoken in play (a seeded location is offered only after it was). `bounty spoken "Wreckers' Shoal"` records one."""
    lst = state(g).setdefault("spoken", [])
    if name and name.lower() not in [x.lower() for x in lst]:
        lst.append(name)
    return lst


def _known(g, name):
    return name is None or name.lower() in [x.lower() for x in state(g).get("spoken", [])]


def _time_tag(days):
    return "day" if days <= 1 else ("days" if days <= 7 else "weeks")


def expire_check(g):
    b = state(g)
    day = XC.day_of(g)
    out = []
    for o in b["offers"].values():
        if o["state"] == "offered" and day > o["expires_day"]:
            o["state"] = "expired"; out.append(o["id"])
        elif o["state"] in ("accepted", "tracking") and o.get("due_day") is not None and day > o["due_day"]:
            o["state"] = "expired"; out.append(o["id"])
            pid = o.get("pursuit")
            px = XC.state(g)["pursuits"].get(pid) if pid else None
            if px and px["state"] == "open":
                px["state"] = "abandoned"; px["grade"] = "abandon"
    return out


def generate_board(g, roller, town, size_class="town", level=1, size=3, n=None, sid=None, force=False, c=None):
    """One logged roll seeds the whole board.  Re-asking for the same town inside refresh_days returns the same board (no re-rolling for better offers)."""
    c = c or XC.cfg()
    T = tables(sid)
    b = state(g)
    day = XC.day_of(g)
    expire_check(g)
    cur = b["boards"].get(town)
    if cur and not force and day - cur["day"] < T["refresh_days"]:
        return [b["offers"][i] for i in cur["ids"]], cur
    sc = T["town_sizes"].get(size_class)
    if not sc:
        raise BountyError(f"town size must be one of {list(T['town_sizes'])}")
    r0 = roller.roll("3d1000", who="bounty", context=f"bounty board seed for {town} (day {day})")          # ONE logged roll seeds the whole board; the seed is recorded
    f0 = [f["v"] for f in r0["detail"][0]["faces"]]
    seed = f0[0] * 10 ** 6 + f0[1] * 10 ** 3 + f0[2]
    rng = random.Random(seed)
    lo, hi = sc["offers"]
    n = max(1, min(4, n or rng.randint(lo, hi)))
    offset = _scaling(sid)
    tiers = []
    ws = sc["weights"]
    for _ in range(n):
        tiers.append(rng.choices(list(ws), weights=[ws[k] for k in ws])[0])
    if n >= 3 and len(set(tiers)) == 1:                       # a board always offers a choice: widen one slot to the adjacent tier
        order = T["tiers"]
        i = order.index(tiers[0])
        tiers[-1] = order[i + 1] if i + 1 < len(order) and ws.get(order[i + 1], 0) else order[max(0, i - 1)]
    ids, used = [], set()
    for tier in tiers:
        o = _make_offer(g, T, rng, tier, town, level, size, offset, day, seed, c, used)
        used.add(o["target"]["label"])
        ids.append(o["id"])
    b["boards"][town] = {"day": day, "ids": ids, "seed": seed, "size": size_class}
    return [b["offers"][i] for i in ids], b["boards"][town]


def _make_offer(g, T, rng, tier, town, level, size, offset, day, seed, c, used=()):
    import budget as BG
    b = state(g)
    b["seq"] += 1
    oid = f"B{b['seq']}"
    td = T["tier_defs"][tier]
    ti = tier_info(T, tier, level, size, offset)
    pit = dict(rng.choice(T["pitchers"]))
    pit["name"] = rng.choice(T["names"])
    locs = [x for x in T["locations"] if x["distance"] in td.get("dist", ["here", "near", "far", "remote"])] or T["locations"]
    locs = locs + [x for x in T.get("extra_locations", []) if tier in x.get("tiers", T["tiers"]) and _known(g, x.get("requires_spoken"))]
    loc = dict(rng.choice(locs))
    tp = list(T["targets"][tier]) + [t for t in T.get("extra_targets", {}).get(tier, []) if loc.get("tag") and loc["label"].endswith(t.get("only_at", "\0"))]
    if loc.get("tag"):                                  # a seeded location pairs with its own targets
        own = [t for t in tp if t.get("only_at")]
        tp = own or [t for t in tp if not t.get("only_at")]
    else:
        tp = [t for t in tp if not t.get("only_at")]
    pool = [t for t in tp if t["label"] not in used] or tp
    target = dict(rng.choice(pool))
    unit = BG.per_character(ti["effective_level"], "moderate")
    jitter = rng.choice([0.8, 0.9, 1.0, 1.1, 1.2])
    gp = unit * td["gp_mult"] * jitter
    gp = max(1, int(round(gp / 5.0) * 5)) if gp >= 20 else max(1, int(round(gp)))
    led = g.setdefault("xp", __import__("xp").new_ledger(level))
    rng_x = PX.visible_range(led, c, td["pursuit_tier"], "medium")
    cav = list(T["caveats"].get("any", [])) + list(T["caveats"].get(tier, []))
    cav_pick = rng.choice(cav) if cav and tier != "trivial" else None
    nclues = td["clues"]
    kinds = list(T["clues"])
    rng.shuffle(kinds)
    short = target["label"].split(" ", 1)[1] if target["label"].startswith(("a ", "an ", "the ")) else target["label"]
    clues = []
    for i, k in enumerate(kinds[:nclues]):
        clues.append({"id": f"{oid}c{i + 1}", "where": k["where"], "skill": k["skill"], "dc": td["dc"] + rng.choice([-1, 0, 0, 1]), "reveals": k["reveals"], "found": False,
                      "text": k["text"].replace("{location}", loc["label"]).replace("{target_short}", short)})
    days = rng.randint(*td["days"])
    return b["offers"].setdefault(oid, {
        "id": oid, "state": "offered", "town": town, "tier": tier, "seed": seed, "pitcher": pit, "target": target, "location": loc,
        "gp": gp, "xp_range": {"min": rng_x["min"], "max": rng_x["max"], "tier": td["pursuit_tier"]},
        "pitch": rng.choice(T["pitch"][tier]), "rumor": loc.get("rumor") or rng.choice(T["rumors"][tier]), "tag": loc.get("tag"), "caveat": cav_pick["text"] if cav_pick else None, "caveat_dm": cav_pick["dm"] if cav_pick else None,
        "optional": rng.choice(OPTIONAL) if tier in ("moderate", "high", "deadly") else None,
        "offered_day": day, "expires_day": day + rng.randint(*T["expiry_days"]), "deadline_days": days, "due_day": None,
        "clues": clues, "pursuit": None, "dm": ti, "log": []})


# ---------------------------------------------------------------- views
def player_view(o):
    """PLAYER-SAFE: no tier, CR, budget, DC, seed or hidden caveat note."""
    d = {"id": o["id"], "state": o["state"], "town": o["town"], "pitcher": f"{o['pitcher']['name']}, {o['pitcher']['role']}", "target": o["target"]["label"], "where": o["location"]["label"],
         "pitch": o["pitch"], "rumor": o["rumor"], "reward": f"{o['gp']} gp and about {o['xp_range']['min']} to {o['xp_range']['max']} XP", "needs_back_in": f"about {o['deadline_days']} days once taken"}
    if o.get("caveat"):
        d["caveat"] = o["caveat"]
    if o.get("optional"):
        d["optional"] = o["optional"]
    d["leads"] = [{"id": c["id"], "where": c["where"], "known": c["text"] if c["found"] else None} for c in o["clues"]] if o["state"] in ("accepted", "tracking", "completed") else []
    return d


def dm_view(o):
    return {"id": o["id"], "tier": o["tier"], "mapping": o["dm"], "seed": o["seed"], "caveat_dm": o.get("caveat_dm"), "clue_dcs": [{"id": c["id"], "skill": c["skill"], "dc": c["dc"], "reveals": c["reveals"], "found": c["found"]} for c in o["clues"]]}


def _get(g, oid):
    o = state(g)["offers"].get(oid)
    if not o:
        raise BountyError(f"no bounty {oid!r}")
    return o


# ---------------------------------------------------------------- transitions
def accept(g, oid, stake="medium", c=None):
    c = c or XC.cfg()
    expire_check(g)
    o = _get(g, oid)
    if o["state"] != "offered":
        raise BountyError(f"{oid} is {o['state']}, not offered")
    td = tables(c.get("_sid"))["tier_defs"][o["tier"]]
    p = PX.declare(g, f"Bounty: {o['target']['label']}", td["pursuit_tier"], stake, kind=f"bounty:{o['target']['kind']}:{o['tier']}", distance=o["location"]["distance"],
                   risk=td["risk"], time=_time_tag(o["deadline_days"]), optional=1 if o.get("optional") else 0, bounty=oid, source="bounty", c=c)
    o["state"], o["pursuit"], o["due_day"] = "accepted", p["id"], XC.day_of(g) + o["deadline_days"] + 1
    return o, p


def decline(g, oid):
    o = _get(g, oid)
    if o["state"] != "offered":
        raise BountyError(f"{oid} is {o['state']}, not offered")
    o["state"] = "declined"
    return o


def investigate(g, oid, roller, mod=0, clue=None, found=False):
    """Roll d20+mod (engine dice) against the hidden DC of the next clue; on success the clue becomes known.  found=True reveals it without a roll (the narrator ruled it)."""
    expire_check(g)
    o = _get(g, oid)
    if o["state"] not in ("accepted", "tracking"):
        raise BountyError(f"{oid} is {o['state']}; accept it first")
    pending = [c for c in o["clues"] if not c["found"]]
    if not pending:
        return o, None, {"ok": True, "note": "every lead is already known"}
    cl = next((c for c in pending if c["id"] == clue), pending[0]) if clue else pending[0]
    if found:
        ok, roll = True, None
    else:
        r = roller.roll(f"d20{mod:+d}" if mod else "d20", who="bounty", context=f"investigate {oid} {cl['id']} ({cl['skill']})")
        ok, roll = r["total"] >= cl["dc"], {"total": r["total"], "natural": r.get("natural"), "dm_only": True, "dc": cl["dc"]}
    if ok:
        cl["found"] = True
        o["state"] = "tracking"
    o["log"].append({"clue": cl["id"], "ok": ok})
    return o, cl, {"ok": ok, "roll": roll}


def _pay(g, gp_total, hold=None, why=""):
    import purse
    gp = int(gp_total)
    if hold:
        held = state(g).setdefault("held_coin", [])
        held.append({"who": hold, "gp": gp, "why": why, "day": XC.day_of(g)})
        return {"held_by": hold, "gp": gp, "note": "carried by the finder until the next long rest (the demo setting convention); move it to the storeroom then"}
    if gp > 0:
        purse.add(g, f"{gp}gp", why)
    return {"to_purse": gp}


def complete(g, oid, method="fight", grade="full", hold=None, note="", c=None):
    c = c or XC.cfg()
    o = _get(g, oid)
    if o["state"] not in ("accepted", "tracking"):
        raise BountyError(f"{oid} is {o['state']}; only an accepted bounty can be completed")
    if method not in c["resolution"]["methods"]:
        raise BountyError(f"method must be one of {list(c['resolution']['methods'])}")
    if grade not in ("full", "partial"):
        raise BountyError("completed grade is full or partial (use `bounty fail` for a fail-forward)")
    p, fact = PX.resolve(g, o["pursuit"], grade, method=method, note=note or f"bounty {oid}", c=c)
    gp = int(o["gp"] * c["grades"][grade])
    pay = _pay(g, gp, hold, f"Bounty {oid}: {o['target']['label']} ({method})")
    o["state"], o["completed_day"], o["method"], o["grade"] = "completed", XC.day_of(g), method, grade
    return o, fact, pay


def fail(g, oid, note="", c=None):
    c = c or XC.cfg()
    o = _get(g, oid)
    if o["state"] not in ("accepted", "tracking"):
        raise BountyError(f"{oid} is {o['state']}")
    p, fact = PX.resolve(g, o["pursuit"], "fail_forward", method="failed", note=note or f"bounty {oid} failed", c=c)
    o["state"] = "failed"
    return o, fact


def listing(g, states=None):
    expire_check(g)
    return [player_view(o) for o in state(g)["offers"].values() if not states or o["state"] in states]
