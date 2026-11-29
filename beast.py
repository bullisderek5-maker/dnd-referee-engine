#!/usr/bin/env python3.11
"""beast.py (FB-128, GENERAL): wild beasts tamed Baldur's Gate style, in any campaign. State lives in the save (game['beasts']).
Trust builds across meals, checks and time, rather than one roll deciding everything.  Stages: wild < wary < fed < trusting < bonded.  The stat block stays the monster's own (`monster <species>`).
A bonded beast follows its handler, may be ridden if big enough, and is not a player-sheet companion: it acts on instinct unless the handler directs it.
`beast list` | `beast add <id> <species> <name-or-dash> --hp N --max N` | `beast trust <id> <+N|-N> [why]` | `beast bond <id> <handler> [--rideable]` | `beast hp <id> <N>` | `beast release <id> [why]`
| `beast away <id> [hours] [why]` (FB-146 BOND PULL: a bonded beast that leaves is drawn back; default 6-12 h rolled by the engine; DM-only schedule) | `beast back <id>` (early return).
| `beast promote-by <id> [hours]` (FB-159 BOND DEADLINE, the DM 2026-11-16: the beast becomes a full companion within 1 to 3 game days; default 24-72 h rolled by the engine; DM-only schedule) | `beast promote <id>` (promote now).
Budget: a bonded beast counts as a fourth or fifth ally when scaling fights; add its XP to the party budget (FB-108) and let `budget` decide."""
STAGES = ((0, "wild"), (2, "wary"), (4, "fed"), (6, "trusting"), (8, "bonded"))


def stage(trust):
    out = "wild"
    for n, w in STAGES:
        if trust >= n:
            out = w
    return out


def beasts(g):
    return g.setdefault("beasts", {})


def add(g, bid, species, name=None, hp=1, mx=None):
    b = {"id": bid, "species": species, "name": name or bid.title(), "hp": hp, "max": mx or hp, "trust": 0, "handler": None, "rideable": False, "log": [], "released": False}
    beasts(g)[bid] = b
    return b


def get(g, bid):
    b = beasts(g).get(bid)
    if not b:
        raise ValueError(f"no beast {bid!r}")
    return b


def trust(g, bid, delta, why=""):
    b = get(g, bid)
    b["trust"] = max(0, min(10, b["trust"] + int(delta)))
    b["log"].append({"t": g.get("t"), "delta": int(delta), "why": why})
    return b


def bond(g, bid, handler, rideable=False):
    b = get(g, bid)
    b["handler"], b["rideable"] = handler, bool(rideable)
    b["trust"] = max(b["trust"], 8)
    b["log"].append({"t": g.get("t"), "bonded": handler})
    guests = g.setdefault("supplies", {}).setdefault("guests", [])
    if bid not in guests:
        guests.append(bid)
    return b


def release(g, bid, why=""):
    b = get(g, bid)
    b["released"], b["handler"] = True, None
    b["log"].append({"t": g.get("t"), "released": why})
    guests = g.setdefault("supplies", {}).setdefault("guests", [])
    if bid in guests:
        guests.remove(bid)
    return b


PULL_HOURS = (6, 12)                                     # FB-146 / DESIGN_CURSED_RANGER.md section 6: "N = 6 to 12"


def away(g, bid, hours, why=""):
    """FB-146 BOND PULL: the beast leaves (sent away or runs off); a DM-only return is scheduled; nothing about it reaches players."""
    import clock
    b = get(g, bid)
    if b.get("released"):
        raise ValueError(f"{bid} was released; a released beast has no bond to pull it back")
    if not b.get("handler"):
        raise ValueError(f"{bid} is not bonded to anyone; there is no bond to pull it back")
    _cancel_return(g, bid)
    ev = clock.schedule(g, int(g["t"]) + int(hours) * 3600, f"{bid}_return", text=f"{b['name']} finds the party again (bond pull). Describe the arrival, never why.",
                        kind="bond_return", effect={"beast": bid}, flag=f"{bid}_returned", visibility="dm_only")
    b["away"] = {"since": g.get("t"), "returns_at": ev["at"], "hours": int(hours), "why": why}
    b["log"].append({"t": g.get("t"), "away": why, "hours": int(hours)})
    guests = g.setdefault("supplies", {}).setdefault("guests", [])
    if bid in guests:
        guests.remove(bid)                                   # not eating the party's rations while gone
    (g.setdefault("flags", {})).pop(f"{bid}_returned", None)
    return b


def _cancel_return(g, bid):
    for e in g.get("schedule", []):
        if e.get("id") == f"{bid}_return" and not e.get("fired"):
            e["fired"], e["cancelled"] = True, True


def come_back(g, bid, why="bond pull"):
    """Rejoin: called by the clock when the return fires, or by `beast back`."""
    b = get(g, bid)
    if not b.get("away"):
        return b
    _cancel_return(g, bid)
    b["away"] = None
    b["log"].append({"t": g.get("t"), "returned": why})
    guests = g.setdefault("supplies", {}).setdefault("guests", [])
    if bid not in guests and b.get("handler"):
        guests.append(bid)
    g.setdefault("flags", {})[f"{bid}_returned"] = True
    return b


PROMOTE_HOURS = (24, 72)                                 # FB-159 (the DM 2026-11-16): "a game deadline for a companion full companion between a day to 3 days"
VOICE_SEED = "A voice that is not a voice, close behind your eyes."


def deadline_promote(g, bid, hours, why=""):
    """FB-159: schedule the bond beat. When it fires the beast is promoted to a full companion (phase 2). DM-only; replaces any earlier bond-beat event for this beast."""
    import clock
    b = get(g, bid)
    if b.get("released"):
        raise ValueError(f"{bid} was released; there is no bond to deepen")
    if b.get("companion"):
        raise ValueError(f"{bid} is already a full companion")
    for e in g.get("schedule", []):                       # one deadline only; the older hand-set bond beat (e.g. bond_voice) is folded into this one
        if not e.get("fired") and (e.get("id") == f"{bid}_promote" or (e.get("flag") == f"{bid}_bond_open")):
            e["fired"], e["cancelled"], e["superseded_by"] = True, True, f"{bid}_promote"
    ev = clock.schedule(g, int(g["t"]) + int(hours) * 3600, f"{bid}_promote", text=VOICE_SEED + " Narrate only what the characters perceive; never that it was due.",
                        kind="bond_promote", effect={"beast": bid}, flag=f"{bid}_bond_open", visibility="dm_only")
    b["promote_at"] = ev["at"]
    b["log"].append({"t": g.get("t"), "promote_deadline_hours": int(hours), "why": why})
    return b


def promote(g, bid, why="bond beat"):
    """FB-159: phase 2. The beast is a full companion: own moods and voice, outside the 4 player slots unless the DM says otherwise."""
    b = get(g, bid)
    if b.get("companion"):
        return b
    for e in g.get("schedule", []):
        if e.get("id") == f"{bid}_promote" and not e.get("fired"):
            e["fired"], e["cancelled"] = True, True
    b["companion"], b["phase"], b["promote_at"] = True, 2, None
    b["log"].append({"t": g.get("t"), "promoted": why})
    g.setdefault("flags", {})[f"{bid}_bond_open"] = True
    g["flags"][f"{bid}_companion"] = True
    return b


def view(b):
    return dict({k: b[k] for k in ("id", "name", "species", "hp", "max", "handler", "rideable", "released")}, stage=stage(b["trust"]), away=bool(b.get("away")), companion=bool(b.get("companion")))


def run(g, a):
    rest = list(a.rest or ["list"])
    verb, r = rest[0], rest[1:]
    if verb == "add":
        b = add(g, r[0], r[1], r[2] if len(r) > 2 and r[2] != "-" else None, a.hp or 1, a.max)
    elif verb == "trust":
        b = trust(g, r[0], r[1], " ".join(r[2:]))
    elif verb == "bond":
        b = bond(g, r[0], r[1], a.rideable)
    elif verb == "hp":
        b = get(g, r[0])
        b["hp"] = max(0, min(b["max"], int(r[1])))
    elif verb == "release":
        b = release(g, r[0], " ".join(r[1:]))
    elif verb == "away":
        hrs = int(r[1]) if len(r) > 1 and r[1].isdigit() else None
        why = " ".join(r[2:] if hrs is not None else r[1:])
        if hrs is None:
            hrs = getattr(a, "_rolled_hours", None) or (PULL_HOURS[0] + PULL_HOURS[1]) // 2
        b = away(g, r[0], hrs, why)
    elif verb == "back":
        b = come_back(g, r[0], "early return (" + (" ".join(r[1:]) or "DM") + ")")
    elif verb == "promote-by":
        hrs = int(r[1]) if len(r) > 1 and r[1].isdigit() else None
        why = " ".join(r[2:] if hrs is not None else r[1:])
        if hrs is None:
            hrs = getattr(a, "_rolled_hours", None) or (PROMOTE_HOURS[0] + PROMOTE_HOURS[1]) // 2
        b = deadline_promote(g, r[0], hrs, why)
    elif verb == "promote":
        b = promote(g, r[0], "DM (" + (" ".join(r[1:]) or "now") + ")")
    elif verb != "list":
        raise ValueError("usage: beast list|add <id> <species> [name] --hp N --max N|trust <id> <N> [why]|bond <id> <handler> [--rideable]|hp <id> <N>|release <id> [why]|away <id> [hours] [why]|back <id>|promote-by <id> [hours] [why]|promote <id>")
    return [view(x) for x in beasts(g).values()]
