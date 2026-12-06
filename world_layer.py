#!/usr/bin/env python3.11
"""world_layer.py (DMG-2024 build, area 10 world part, GENERAL, every campaign): SETTLEMENTS, GODS AND DIVINE INTERVENTION, PLANES AND PLANAR TRAVEL.

  * settlement(roller, size)   size (thorp .. metropolis) with a population roll, a government, two defining traits, shops, which magic-item rarities
                               can be bought there (SRD: common in towns, up to rare in cities) and the crafting-materials chance.  The campaign's
                               AUTHORED settlements (dmg_profile world.settlements) are returned as-is; the generator is for new places.
  * pray(roller, g, who, deity, devotion, stakes)   divine intervention for anyone in need: chance % = devotion (0-10) + stakes bonus, at most once
                               per 7 days per supplicant (logged); an answer is drawn from the deity's style.  Deities are NAMED per campaign but
                               narrated only from lore files (FB-87 lore lock).
  * plane(id) / portal(roller) planes with traits (which also switch on exploration environment rules), travel methods, portal keys.
Per campaign: dmg_profile.json world {settlements {id: {...}}, pantheon {id: {name, domains, lore_id, faction}}, planes_in_play [...], portals {...}}.
CLI: cli.py world settlement [id|--size S] | pantheon | pray <who> <deity> [--devotion N --stakes dire|world] | plane [id] | portal"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "74-75", "section": "Gods and Other Powers"},
    {"pages": "93-95", "section": "Settlements"},
    {"pages": "173-175", "section": "The Planes"},
    {"pages": "176-177", "section": "Planar Travel"},
    {"pages": "178-179", "section": "Planar Adventuring"},
]
import common, dmgprofile as DP


def T():
    return DP.table("world")


def settlement(roller, size=None, prof=None):
    s = T()["settlements"]
    size = size or DP.pick(roller, {"hamlet": 3, "village": 4, "town": 3, "city": 1}, "settlement size", "world")
    if size not in s["sizes"]:
        raise KeyError(f"sizes: {', '.join(s['sizes'])}")
    sz = s["sizes"][size]
    lo, hi = sz["pop"]
    pop = lo + int((hi - lo) * roller.roll("1d100", who="world", context="settlement population")["total"] / 100)
    gov = DP.pick(roller, s["governments"], "settlement government", "world")
    traits = []
    while len(traits) < 2:
        t = DP.pick(roller, s["traits"], "settlement trait", "world")
        if t not in traits:
            traits.append(t)
    return {"size": size, "population": pop, "government": gov, "traits": traits, "shops": sz["shops"], "magic_for_sale": sz["magic"],
            "materials_chance": s["materials_chance"].get(size, s["materials_chance"]["other"])}


def settlements(prof=None):
    return ((prof or DP.load()).get("world") or {}).get("settlements") or {}


def pantheon(prof=None):
    return ((prof or DP.load()).get("world") or {}).get("pantheon") or {}


def pray(roller, g, who, deity, devotion=0, stakes="personal", prof=None, t=None):
    d = T()["divine"]
    gods = pantheon(prof)
    if deity not in gods:
        raise KeyError(f"deities in this campaign: {', '.join(gods) or 'none authored'}")
    st = DP.state(g, "world")
    last = st.setdefault("prayers", {}).get(who)
    now = g.get("t", 0) if t is None else t
    if last and last.get("answered") and now - last["t"] < d["cooldown_days"] * 86400:
        return {"who": who, "deity": deity, "answered": False, "why": f"answered within the last {d['cooldown_days']} days: the gods are not a well"}
    pct = max(0, min(100, int(devotion) + d["stakes_bonus"].get(stakes, 0)))
    r = roller.roll("1d100", who=who, context=f"divine intervention: {deity} ({pct}%)")
    ok = r["total"] <= pct
    out = {"who": who, "deity": deity, "chance": pct, "roll": r["total"], "answered": ok, "lore_id": gods[deity].get("lore_id"),
           "narrate": "only from the deity's lore file (lore show <id>)"}
    if ok:
        out["answer"] = DP.pick(roller, gods[deity].get("answers") or d["answers"], f"how {deity} answers", "world")
    st["prayers"][who] = {"t": now, "deity": deity, "answered": ok}
    return out


def plane(pid=None, prof=None):
    P = T()["planes"]["list"]
    if pid is None:
        return {"planes": P, "in_play": ((prof or DP.load()).get("world") or {}).get("planes_in_play") or []}
    p = P.get(pid)
    if not p:
        raise KeyError(f"planes: {', '.join(P)}")
    env = []
    for tr in p.get("traits", []):
        for k in ("extreme heat", "strong wind", "deep water"):
            if k in tr:
                env.append(k.replace(" ", "_"))
    return {"id": pid, **p, "environment_rules": env, "travel": T()["planes"]["travel"]}


def portal(roller, prof=None):
    own = ((prof or DP.load()).get("world") or {}).get("portals") or {}
    key = DP.pick(roller, T()["planes"]["portal_keys"], "portal key", "world")
    return {"key": key, "known_portals": own}


def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "world", res)
    act, rest = (a.rest or ["pantheon"])[0], (a.rest or [])[1:]
    prof = DP.load()
    try:
        if act == "settlement":
            if rest:
                r = settlements(prof).get(rest[0])
                if r is None:
                    raise KeyError(f"authored settlements: {', '.join(settlements(prof)) or 'none'}")
            else:
                r = settlement(ctx.roller, a.size, prof)
            return out({"ok": True, "summary": f"{r.get('name', r.get('size'))}", "facts": [], "settlement": r})
        if act == "pantheon":
            return out({"ok": True, "summary": f"{len(pantheon(prof))} deities (narrate only from lore files)", "facts": [], "pantheon": pantheon(prof)})
        if act == "plane":
            return out({"ok": True, "summary": "planes", "facts": [], "plane": plane(rest[0] if rest else None, prof)})
        if act == "portal":
            return out({"ok": True, "summary": "portal key", "facts": [], **portal(ctx.roller, prof)})
        if act == "pray":
            with s.mutate("world") as st2:
                r = pray(ctx.roller, s.game(st2), rest[0], rest[1], a.devotion or 0, a.stakes or "personal", prof)
            return out({"ok": True, "summary": f"{rest[1]} {'answers' if r['answered'] else 'is silent'}", "facts": [{"type": "DIVINE_INTERVENTION", "dm_only": True, **r}], **r})
    except (KeyError, ValueError, IndexError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})
    return out({"ok": False, "summary": "usage: world settlement [id] [--size] | pantheon | pray <who> <deity> [--devotion --stakes] | plane [id] | portal", "facts": []})


def register(add):
    s = add("world", cmd, help="DMG-2024 area 10: settlements, pantheon, divine intervention (pray), planes, portals")
    s.add_argument("rest", nargs="*"); s.add_argument("--size"); s.add_argument("--devotion", type=int); s.add_argument("--stakes", choices=["personal", "dire", "world"])
