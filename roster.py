#!/usr/bin/env python3.11
"""roster.py: FB-25 chat ROSTER tracker.  Three groups: PARTY (PCs may show HP), ALLIES (joined / promoted NPCs, state word only), OPPONENTS (state word only, NEVER an HP number).
Opponent words: unhurt, hurt, bloodied, maimed, down, fled, captive, DEAD.  Names carry the narration look: 'Cultist 2 (heavyset, rotted teeth)'.
`model(enc)` is data; `render(model)` is the text.  display.strip appends it at each round start and after a kill / flee / surrender / join."""
import looks

WORDS = ("unhurt", "hurt", "bloodied", "maimed", "down", "fled", "captive", "DEAD")


def state_word(c):
    if c.get("dead"):
        return "DEAD"
    if c.get("fled"):
        return "fled"
    if c.get("surrendered") and c.get("side") != "party":
        return "captive"
    if c.get("hp", 1) <= 0:
        return "down"
    f = c["hp"] / max(1, c.get("max_hp", 1))
    return "unhurt" if f >= 1 else "hurt" if f > 0.5 else "bloodied" if f > 0.25 else "maimed"


def label(c):
    try:
        lk = c.get("look") or looks.draw(c)
        tag = ", ".join(x for x in [lk.get("silhouette")] + list(lk.get("traits") or [])[:1] if x)
    except Exception:
        tag = ""
    return c["name"] + (f" ({tag})" if tag else "")


def group_of(c):
    if c["side"] != "party":
        return "opponents"
    return "party" if c.get("kind") == "pc" or c.get("creature_role") == "pc" else "allies"


def model(enc, dm=False):
    g = {"party": [], "allies": [], "opponents": []}
    for c in (enc or {}).get("combatants", {}).values():
        if c.get("hidden_form") and not dm:
            continue
        grp = group_of(c)
        e = {"id": c["id"], "name": c["name"], "label": label(c) if grp != "party" else c["name"], "state": state_word(c)}
        if grp == "party":
            e["hp"], e["max_hp"] = c["hp"], c["max_hp"]
        g[grp].append(e)
    cnt = {k: {"standing": sum(1 for e in v if e["state"] not in ("DEAD", "fled", "captive", "down")), "dead": sum(1 for e in v if e["state"] == "DEAD"),
               "fled": sum(1 for e in v if e["state"] == "fled"), "captive": sum(1 for e in v if e["state"] == "captive"), "down": sum(1 for e in v if e["state"] == "down")} for k, v in g.items()}
    return {**g, "counts": cnt, "round": (enc or {}).get("round")}


def render(m):
    def one(e, hp):
        return f"{e['label']} {e['hp']}/{e['max_hp']}" + ("" if e["state"] in ("unhurt",) else f" ({e['state']})") if hp else f"{e['label']}: {e['state']}"
    out = ["PARTY: " + (" | ".join(one(e, True) for e in m["party"]) or "-")]
    if m["allies"]:
        out.append("ALLIES: " + " | ".join(one(e, False) for e in m["allies"]))
    out.append("OPPONENTS: " + (" | ".join(one(e, False) for e in m["opponents"]) or "-"))
    o = m["counts"]["opponents"]
    out.append(f"Opponents: {o['standing']} standing, {o['dead']} dead, {o['fled']} fled" + (f", {o['captive']} captive" if o["captive"] else "") + (f", {o['down']} down" if o["down"] else ""))
    c = m["counts"]
    out.append(f"Dead: party {c['party']['dead']}, allies {c['allies']['dead']}, opponents {c['opponents']['dead']}")
    return out
