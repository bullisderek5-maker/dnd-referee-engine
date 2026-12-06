#!/usr/bin/env python3.11
"""influence.py (DMG-2024 build, area 9 social half, GENERAL, every campaign): the INFLUENCE action vs attitudes, RENOWN, NPC combat stat blocks.
Works beside social.py (`say` grades the player's words; this module is the 2024 Influence frame around it) and npc.py (T0/T1 NPCs).

  * urge(...)          the SRD 5.2.1 Influence action: WILLING (aligns with what it wants: no check, it complies its own way), UNWILLING
                       (repugnant / against its nature: no check, it refuses), HESITANT: a check by approach (deceive = Deception, intimidate =
                       Intimidation, amuse = Performance, persuade = Persuasion, coax a beast = Animal Handling) vs DC max(15, its Int score);
                       Friendly = Advantage, Hostile = Disadvantage.  A failure locks that same urging for 24 hours (tracked).  ENGINE: a success by
                       5+ warms the attitude a step, a failure by 5+ cools it, and successful intimidation cools it even as it works.
  * renown             points per faction from deeds (minor 1 .. legendary 8, betrayal -6), ranks and perks from the campaign's factions,
                       marks of prestige awarded and kept (game.dmg.social).
  * statblock(role)    an NPC's fighting stats: the SRD 2024 humanoid stat block that fits its role and the wanted CR (monsters.get).
Per campaign: dmg_profile.json social {factions {id: {name, ranks [[pts, title, perk]], marks []}}, notes}.
CLI: cli.py influence urge <npc> <approach> --want willing|unwilling|hesitant [--int N --attitude A --mod N --d20 N --request key] |
     renown [faction] | deed <faction> <minor|notable|major|legendary|betrayal|embarrassment> [--why] | mark <who> <faction> <text> | statblock <role> [--cr X]"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "32", "section": "Running Social Interaction"},
    {"pages": "32", "section": "Attitude"},
    {"pages": "80-81", "section": "Marks of Prestige"},
    {"pages": "84-89", "section": "Nonplayer Characters"},
    {"pages": "92", "section": "Renown"},
]
import common, dmgprofile as DP


def T():
    return DP.table("social")


def attitude3(a):
    return T()["influence"]["attitude_map"].get(str(a or "neutral").lower(), "indifferent")


def urge(roller, g, actor, npc, approach, want="hesitant", int_score=10, attitude="neutral", mod=0, d20=None, request="default", t=None):
    inf = T()["influence"]
    if approach not in inf["approaches"]:
        raise KeyError(f"approaches: {', '.join(inf['approaches'])}")
    att = attitude3(attitude)
    base = {"actor": actor, "npc": npc, "approach": approach, "want": want, "attitude": att}
    if want == "willing":
        return {**base, "result": "complies", "check": False, "note": "it does it, in the way it prefers"}
    if want == "unwilling":
        return {**base, "result": "refuses", "check": False, "note": "repugnant or against its nature: no roll will move it"}
    st = DP.state(g, "social")
    locks = st.setdefault("influence_locks", {})
    key = f"{npc}|{approach}|{common.slug(request)}"
    now = g.get("t", 0) if t is None else t
    if key in locks and now < locks[key]:
        return {**base, "result": "locked", "check": False, "until_t": locks[key], "note": f"the same urging failed; wait {inf['retry_hours']} hours or change the approach"}
    ap = inf["approaches"][approach]
    dc = max(inf["dc_floor"], int(int_score or 10))
    adv = inf["attitude_adv"].get(att)
    r = roller.roll(f"d20{int(mod):+d}" if mod else "d20", who=actor, context=f"Influence ({ap['skill']}) on {npc}, DC {dc}", adv=adv)
    total = (int(d20) + int(mod)) if d20 is not None else r["total"]
    ok = total >= dc
    out = {**base, "check": True, "skill": ap["skill"], "dc": dc, "total": total, "adv": adv, "result": "complies" if ok else "refuses", "margin": total - dc}
    order = inf["order"]
    i = order.index(att)
    sh = inf["shift"]
    new = att
    if ok and approach == "intimidate" and sh["intimidate_cools_on_success"]:
        new = order[max(0, i - 1)]
    elif ok and out["margin"] >= sh["warm_margin"]:
        new = order[min(len(order) - 1, i + 1)]
    elif not ok and out["margin"] <= sh["cool_margin"]:
        new = order[max(0, i - 1)]
    out["attitude_after"] = new
    if not ok:
        locks[key] = now + inf["retry_hours"] * 3600
    st.setdefault("influence_log", []).append({k: out.get(k) for k in ("actor", "npc", "approach", "result", "total", "dc", "attitude", "attitude_after")} | {"t": now})
    return out


# ------------------------------------------------------------------ renown
def factions(prof=None):
    return ((prof or DP.load()).get("social") or {}).get("factions") or {}


def renown(g, faction=None, prof=None):
    pts = DP.peek_state(g, "social").get("renown", {})
    out = {}
    for fid, f in factions(prof).items():
        if faction and fid != faction:
            continue
        p = pts.get(fid, 0)
        ranks = f.get("ranks") or [[lo, name, None] for lo, name in T()["renown"]["default_ranks"]]
        cur = [r for r in ranks if p >= r[0]]
        rank = cur[-1] if cur else ranks[0]
        nxt = next((r for r in ranks if r[0] > p), None)
        out[fid] = {"name": f.get("name", fid), "points": p, "rank": rank[1], "perk": rank[2] if len(rank) > 2 else None, "next": {"at": nxt[0], "rank": nxt[1]} if nxt else None}
    return out


def deed(g, faction, size, why="", prof=None):
    if faction not in factions(prof):
        raise KeyError(f"factions in this campaign: {', '.join(factions(prof))}")
    d = T()["renown"]["deeds"]
    if size not in d:
        raise KeyError(f"deed sizes: {', '.join(d)}")
    st = DP.state(g, "social")
    before = renown(g, faction, prof)[faction]
    rn = st.setdefault("renown", {})
    rn[faction] = max(0, rn.get(faction, 0) + d[size])      # DMG 2024 p.92 (Losing Renown): a Renown Score never drops below 0 (dmgwire fix)
    st.setdefault("renown_log", []).append({"faction": faction, "size": size, "points": d[size], "why": why, "t": g.get("t")})
    after = renown(g, faction, prof)[faction]
    return {**after, "rank_changed": after["rank"] != before["rank"], "was": before["rank"]}


def mark(g, who, faction, text):
    m = DP.state(g, "social").setdefault("marks", [])
    m.append({"who": who, "faction": faction, "mark": text, "t": g.get("t")})
    return m[-1]


# ------------------------------------------------------------------ stat blocks
def _cr(v):
    s = str(v)
    if "/" in s:
        a, b = s.split("/"); return float(a) / float(b)
    try:
        return float(s)
    except ValueError:
        return 0.0


def statblock(role, cr=None):
    import monsters
    m = T()["statblocks"]
    key = next((k for k in m if not k.startswith("_") and k in common.slug(role)), None)
    if not key:
        raise KeyError(f"roles: {', '.join(k for k in m if not k.startswith('_'))}")
    cands = []
    for n in m[key]:
        try:
            rec = monsters.get(n)
            cands.append((n, _cr(rec.get("cr")), rec))
        except KeyError:
            continue
    if not cands:
        raise KeyError(f"no stat block found for {role}")
    want = _cr(cr) if cr is not None else None
    pick = min(cands, key=lambda c: abs(c[1] - want)) if want is not None else cands[0]
    rec = pick[2]
    return {"role": role, "statblock": pick[0], "cr": rec.get("cr"), "ac": rec.get("ac"), "hp": rec.get("hp"), "source": rec.get("source"),
            "candidates": [c[0] for c in cands], "use": f"add-combatant --monster \"{pick[0]}\" --name <npc name>"}


# ------------------------------------------------------------------ CLI
def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "influence", res)
    act, rest = (a.rest or ["renown"])[0], (a.rest or [])[1:]
    prof = DP.load()
    try:
        if act == "statblock":
            r = statblock(rest[0], a.cr)
            return out({"ok": True, "summary": f"{rest[0]} -> {r['statblock']} (CR {r['cr']})", "facts": [], **r})
        if act == "renown":
            st, g = s.peek()
            r = renown(g, rest[0] if rest else None, prof)
            return out({"ok": True, "summary": "; ".join(f"{v['name']}: {v['rank']} ({v['points']})" for v in r.values()) or "no factions authored", "facts": [], "renown": r})
        with s.mutate("influence") as st2:
            g = s.game(st2)
            if act == "urge":
                npc = rest[0]
                att, ints = a.attitude, a.int_score
                try:
                    rec = s.creatures.get(npc).to_dict()
                    att = att or rec.get("attitude")
                    ab = (rec.get("stats") or {}).get("abilities") or {}
                    ints = ints or ((ab.get("int") or {}).get("score") if isinstance(ab.get("int"), dict) else None)
                except Exception:
                    pass
                r = urge(ctx.roller, g, a.actor or "pov", npc, rest[1], a.want or "hesitant", ints or 10, att or "neutral", a.mod or 0, a.d20, a.request or "default")
                facts = [{"type": "INFLUENCE", **r}]
                summ = f"{npc} {r['result']}" + (f" ({r['total']} vs DC {r['dc']})" if r.get("check") else "")
            elif act == "deed":
                r = deed(g, rest[0], rest[1], a.why or "", prof); facts = [{"type": "RENOWN", **r}]
                summ = f"{r['name']}: {r['rank']} ({r['points']})" + (f" (was {r['was']})" if r["rank_changed"] else "")
            elif act == "mark":
                r = mark(g, rest[0], rest[1], " ".join(rest[2:])); facts = [{"type": "MARK_OF_PRESTIGE", **r}]; summ = "mark of prestige recorded"
            else:
                raise ValueError("usage: influence urge|renown|deed|mark|statblock")
        return out({"ok": True, "summary": summ, "facts": facts, "result": r})
    except (KeyError, ValueError, IndexError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})


def register(add):
    s = add("influence", cmd, help="DMG-2024 area 9: the Influence action (urge <npc> <deceive|intimidate|amuse|persuade|coax> --want willing|unwilling|hesitant), renown [faction], deed <faction> <size>, mark <who> <faction> <text>, statblock <role> [--cr]")
    s.add_argument("rest", nargs="*"); s.add_argument("--want", choices=["willing", "unwilling", "hesitant"]); s.add_argument("--int", dest="int_score", type=int)
    s.add_argument("--attitude"); s.add_argument("--mod", type=int); s.add_argument("--d20", type=int); s.add_argument("--request"); s.add_argument("--actor")
    s.add_argument("--why"); s.add_argument("--cr")
