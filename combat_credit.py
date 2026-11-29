#!/usr/bin/env python3.11
"""combat_credit.py (B6, FB-107): scene rebuilds credit what each character ACTUALLY did, derived from the combat log.

the DM (FB-107): the cold-open recap gave the flying monk the credit when the barbarian did most of the work.  The brief now carries a short, player-safe
"who did what" block computed from the engine event log (ACT events: `attack`, `damage_applied`, `DEAD`), never from memory.

OPT-IN, OFF BY DEFAULT: campaign_cfg `resume_credit: {"enabled": true}`.  Pure reader: no state writes, no dice.
Player-safe by construction: counts of swings, hits, damage dealt, foes put down, damage taken, and each character's share of the damage the party
dealt.  It never prints an AC, a DC, an HP total, a hidden identity or a roll."""
import re

FIGHT_GAP_S = 900            # game seconds of no combat events that separates two fights


def enabled(cfg=None):
    try:
        if cfg is None:
            import scope
            cfg = scope.campaign_cfg()
        v = cfg.get("resume_credit")
        return bool(isinstance(v, dict) and v.get("enabled"))
    except Exception:
        return False


def collect(events):
    """Reduce raw (decoded) events to compact combat records, in log order.
    Sources (all from the engine event log): ACT `attack`, ACT `damage_applied`, DMG (damage applied by the `damage` command: `a` = the acting
    character, `t` = target), ACT `healed`, ACT `DEAD`.  A kill is credited to whoever landed the blow that dropped the target."""
    recs, deads = [], []
    for ev in events:
        if ev.get("dm"):
            continue
        d, k, g, n = ev.get("d") or {}, ev.get("k"), ev.get("g", 0), ev.get("n", 0)
        ft = d.get("ft")
        if k == "ACT" and ft == "attack" and d.get("attacker"):
            recs.append({"n": n, "g": g, "k": "swing", "who": d["attacker"], "target": d.get("target"), "hit": bool(d.get("hit")), "crit": bool(d.get("crit"))})
        elif k == "ACT" and ft == "damage_applied" and d.get("target"):
            recs.append({"n": n, "g": g, "k": "damage", "who": d.get("source"), "target": d["target"], "amt": int(d.get("total") or 0), "dead": bool(d.get("dead")), "via": "act"})
        elif k == "DMG" and d.get("t") and d.get("amt") is not None:
            recs.append({"n": n, "g": g, "k": "damage", "who": ev.get("a"), "target": d["t"], "amt": int(d["amt"]), "dead": False, "via": "dmg"})
        elif k == "ACT" and ft == "healed" and d.get("source"):
            recs.append({"n": n, "g": g, "k": "heal", "who": d["source"], "target": d.get("target"), "amt": int(d.get("amount") or 0)})
        elif k == "ACT" and ft == "DEAD" and d.get("target"):
            deads.append({"n": n, "g": g, "target": d["target"]})
    dmg = [r for r in recs if r["k"] == "damage"]
    for dd in deads:
        near = [r for r in dmg if r["target"] == dd["target"] and abs(r["n"] - dd["n"]) <= 8]
        final = next((r for r in near if r["dead"] and r["n"] >= dd["n"]), None) or next((r for r in reversed(near) if r["n"] <= dd["n"]), None)
        if final:
            recs.append({"n": dd["n"], "g": dd["g"], "k": "down", "who": final["who"], "target": dd["target"]})
    recs.sort(key=lambda r: r["n"])
    return recs


def split_fights(recs, gap_s=FIGHT_GAP_S):
    fights, cur, last = [], [], None
    for r in recs:
        if last is not None and r["g"] - last > gap_s and cur:
            fights.append(cur); cur = []
        cur.append(r); last = r["g"]
    if cur:
        fights.append(cur)
    return fights


def _kind(cid):
    return re.sub(r"_\d+$", "", str(cid)).replace("_", " ")


def tally(recs, party):
    """-> {party_id: {swings, hits, crits, dealt, healed, put_down: [kinds], taken}} plus `_total` (damage dealt by the party)."""
    party = set(party or [])
    out = {p: {"swings": 0, "hits": 0, "crits": 0, "dealt": 0, "healed": 0, "put_down": [], "taken": 0} for p in party}
    total = 0
    for r in recs:
        w = r.get("who")
        if r["k"] == "swing" and w in out:
            out[w]["swings"] += 1; out[w]["hits"] += r["hit"]; out[w]["crits"] += r["crit"]
        elif r["k"] == "damage":
            if w in out and r["target"] not in party:
                out[w]["dealt"] += r["amt"]; total += r["amt"]
            if r["target"] in out:
                out[r["target"]]["taken"] += r["amt"]
        elif r["k"] == "down" and w in out and r["target"] not in party:
            out[w]["put_down"].append(_kind(r["target"]))
        elif r["k"] == "heal" and w in out:
            out[w]["healed"] += r["amt"]
    out["_total"] = total
    return out


def lines(t, names=None):
    names = names or {}
    total = t.get("_total") or 0
    rows, silent = [], []
    for cid, v in t.items():
        if cid == "_total":
            continue
        nm = names.get(cid) or cid.replace("_", " ").title()
        if not (v["swings"] or v["dealt"] or v["healed"] or v["put_down"]):
            silent.append(nm); continue
        bits = []
        if v["swings"]:
            bits.append(f"{v['swings']} attack{'s' if v['swings'] != 1 else ''}, {v['hits']} landed")
        if v["dealt"]:
            share = f", about {round(100 * v['dealt'] / total)}% of the damage the party dealt" if total else ""
            bits.append(f"{v['dealt']} damage dealt{share}")
        if v["put_down"]:
            bits.append("put down " + ", ".join(v["put_down"]))
        if v["healed"]:
            bits.append(f"healed {v['healed']}")
        if v["taken"]:
            bits.append(f"took {v['taken']} damage")
        rows.append((v["dealt"], f"- {nm}: " + "; ".join(bits)))
    out = [r for _, r in sorted(rows, key=lambda x: -x[0])]
    if silent and rows:
        out.append("- no engine-logged combat actions for " + ", ".join(sorted(silent)) + " (their actions may have been narrated or resolved outside the engine: check the chat log before crediting anyone else)")
    return out


def section(events=None, party=None, names=None, cfg=None):
    """Lines for the resume brief ([] when not opted in or no combat in the log)."""
    if not enabled(cfg):
        return []
    try:
        if events is None:
            import eventlog
            events = list(eventlog.EventLog().events())
        if party is None:
            import state as S
            g = (S.Store().load().get("campaign") or {}).get("game") or {}
            party = list(g.get("party") or [])
        recs = collect(events)
        fights = split_fights(recs)
        if not fights:
            return []
        L = ["- WHO DID WHAT, from the combat log (credit each character for what they actually did; no memory, no guessing):",
             "  last fight:"] + ["    " + x for x in lines(tally(fights[-1], party), names)]
        if len(fights) > 1:
            L += [f"  this session ({len(fights)} fights):"] + ["    " + x for x in lines(tally(recs, party), names)]
        return L
    except Exception:
        return []
