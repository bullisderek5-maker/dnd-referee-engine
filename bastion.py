#!/usr/bin/env python3.11
"""bastion.py (DMG-2024 build, area 10 bastions part, GENERAL, every campaign): BASTIONS AND BASTION TURNS, the between-adventure engine.
OPTIONAL: switch `bastions` (OFF by default; table setting dmg_bastions on|off or the campaign profile turns it on).

A bastion is a place a character (level 5+) holds: basic rooms + SPECIAL FACILITIES (how many by level), defenders, a treasury.
Every TURN (7 days of game time) each special facility takes one ORDER (craft / harvest / recruit / research / trade / empower) or the
bastion is told to MAINTAIN; a turn without full maintain draws one EVENT (logged weighted draw).  Outputs are recorded for the DM to hand
out (herbs, defenders, gold, leads); gold lands in the purse.  All numbers are engine original (data/tables/dmg/bastions.json).
Per campaign: dmg_profile.json bastions {candidates {id: {name, holder, place, facilities [...], note}}, notes}.  A candidate becomes live
with `bastion found <candidate>` (only when the switch is on).
State: game.dmg.bastions {<id>: {..., turns: [...], defenders, treasury_gp}}.
CLI: cli.py bastion status | candidates | found <candidate> [--level N] | add <id> <facility> | turn <id> [facility=order ...] | facilities"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "332-353", "section": "Chapter 8: Bastions"},
    {"pages": "333", "section": "Bastion Turns"},
    {"pages": "335", "section": "Special Facilities"},
    {"pages": "336-349", "section": "Orders"},
    {"pages": "350-351", "section": "Bastion Events"},
    {"pages": "352", "section": "Fall of a Bastion"},
]
import dmgprofile as DP


def T():
    return DP.table("bastions")


def gate(prof=None):
    if not DP.enabled("bastions", prof=prof):
        raise ValueError("bastions are an optional rule and are OFF for this campaign (table-settings set dmg_bastions on, or the profile switch)")


def slots(level):
    n = 0
    for lv, k in sorted(((int(a), b) for a, b in T()["facilities_by_level"].items())):
        if level >= lv:
            n = k
    return n


def found(g, cand_id, level, prof=None, force=False):
    if not force:
        gate(prof)
    if level < T()["min_level"]:
        raise ValueError(f"a bastion needs a level {T()['min_level']}+ holder")
    c = (((prof or DP.load()).get("bastions") or {}).get("candidates") or {}).get(cand_id)
    if not c:
        raise KeyError(f"bastion candidates: {', '.join((((prof or DP.load()).get('bastions') or {}).get('candidates') or {}))}")
    st = DP.state(g, "bastions")
    b = st.setdefault(cand_id, {"name": c["name"], "holder": c.get("holder"), "place": c.get("place"), "level": level, "basic": list(T()["basic"]),
                                 "special": [], "defenders": 0, "treasury_gp": 0, "turns": []})
    for f in c.get("facilities", [])[: slots(level)]:
        if f not in b["special"]:
            add_facility(g, cand_id, f, force=True)
    return b


def add_facility(g, bid, fac, force=False):
    b = DP.state(g, "bastions").get(bid)
    if not b:
        raise KeyError(f"no bastion {bid}")
    spec = T()["special"].get(fac)
    if not spec:
        raise KeyError(f"facilities: {', '.join(T()['special'])}")
    if b["level"] < spec["min_level"]:
        raise ValueError(f"{fac} needs level {spec['min_level']}")
    if len(b["special"]) >= slots(b["level"]) and not force:
        raise ValueError(f"{b['name']} has all {slots(b['level'])} special facilities for level {b['level']}")
    if fac not in b["special"]:
        b["special"].append(fac)
    return b


def turn(roller, g, bid, orders=None, prof=None, force=False):
    if not force:
        gate(prof)
    b = DP.state(g, "bastions").get(bid)
    if not b:
        raise KeyError(f"no bastion {bid}")
    orders = dict(orders or {})
    res = {"turn": len(b["turns"]) + 1, "orders": {}, "outputs": [], "event": None}
    all_maintain = True
    for fac in b["special"]:
        o = orders.get(fac) or T()["special"][fac]["orders"][0]
        res["orders"][fac] = o
        if o == "maintain":
            continue
        all_maintain = False
        if o not in T()["special"][fac]["orders"]:
            res["outputs"].append({"facility": fac, "order": o, "result": "this facility cannot take that order: idle"})
            continue
        text = T()["special"][fac][o]
        out = {"facility": fac, "order": o, "result": text}
        if fac == "barracks" and o == "recruit":
            n = roller.roll("1d4", who=bid, context="bastion recruits")["total"]; b["defenders"] += n; out["defenders_joined"] = n
        if fac == "dock" and o == "trade":
            r = roller.roll("1d6", who=bid, context="bastion cargo run")["total"]
            gp = -25 if r == 1 else r * 25
            b["treasury_gp"] += gp; out["gp"] = gp
        if fac == "garden" and o == "harvest":
            out["herbs"] = roller.roll("1d4", who=bid, context="bastion harvest")["total"]
        res["outputs"].append(out)
    if not all_maintain or not b["special"]:
        ev = DP.pick(roller, {k: v for k, v in T()["events"].items() if not k.startswith("_")}, "bastion event", bid)
        res["event"] = {"id": ev, "text": T()["event_text"][ev]}
        if ev == "attack":
            dice6 = roller.roll("6d6", who=bid, context="bastion attack")
            ones = sum(1 for d in dice6["detail"][0]["faces"] if d["v"] == 1)
            lost = ones // 2 if "armoury" in b["special"] else ones
            b["defenders"] = max(0, b["defenders"] - lost); res["event"]["defenders_lost"] = lost
        if ev == "friendly_visitors":
            gp = roller.roll("1d6", who=bid, context="visitors pay")["total"] * 10; b["treasury_gp"] += gp; res["event"]["gp"] = gp
    b["turns"].append({**res, "t": g.get("t")})
    return res


def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "bastion", res)
    act, rest = (a.rest or ["status"])[0], (a.rest or [])[1:]
    prof = DP.load()
    try:
        if act == "facilities":
            return out({"ok": True, "summary": "bastion facilities", "facts": [], "special": T()["special"], "slots": T()["facilities_by_level"]})
        if act == "candidates":
            return out({"ok": True, "summary": f"bastions {'ON' if DP.enabled('bastions', prof=prof) else 'OFF (optional rule)'}", "facts": [],
                        "candidates": (prof.get("bastions") or {}).get("candidates")})
        st, g0 = s.peek()
        if act == "status":
            return out({"ok": True, "summary": f"{len(DP.peek_state(g0, 'bastions'))} bastion(s); switch {'ON' if DP.enabled('bastions', prof=prof) else 'OFF'}", "facts": [], "bastions": DP.peek_state(g0, "bastions")})
        with s.mutate("bastion") as st2:
            g = s.game(st2)
            if act == "found":
                r = found(g, rest[0], a.level or (prof.get("party") or {}).get("level") or 1, prof)
            elif act == "add":
                gate(prof); r = add_facility(g, rest[0], rest[1])
            elif act == "turn":
                r = turn(ctx.roller, g, rest[0], dict(x.split("=", 1) for x in rest[1:] if "=" in x), prof)
            else:
                raise ValueError("usage: bastion status|candidates|facilities|found <candidate>|add <id> <facility>|turn <id> [facility=order ...]")
        return out({"ok": True, "summary": f"bastion {act}", "facts": [{"type": "BASTION_" + act.upper(), "dm_only": True}], "result": r})
    except (KeyError, ValueError, IndexError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})


def register(add):
    s = add("bastion", cmd, help="DMG-2024 area 10 (OPTIONAL, off by default): bastions and bastion turns: status | candidates | facilities | found <candidate> | add <id> <facility> | turn <id> [facility=order]")
    s.add_argument("rest", nargs="*"); s.add_argument("--level", type=int)
