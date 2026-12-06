#!/usr/bin/env python3.11
"""provenance.py (Phase 3 #5, 2026-12-05, GENERAL, every campaign): ITEMS WITH PROVENANCE.  An item's past is a live thread.

  1 ATTACH   treasure.award (DMG build, area 2) hands every awarded magic item to `on_award`: a candidate is queued (no dice there).  The chain
             is generated the first time the DM sweeps or the item is looked at: a logged NOTABLE roll by rarity (uncommon 15% .. legendary 100%,
             so not every item becomes a quest), then 1-5 links (by rarity) of past owners drawn from the CAMPAIGN's eras (oldest first), owner
             pools and local origins.  Each link can carry a claimant, a secret, a curse vector or a reward (logged chances).
  2 HEAT     possession, visible use, showing it off and above all SELLING raise heat (decays per day).  Each heat event rolls whether a claimant
             WAKES (vigilance x heat); a sale publishes `item_sold` (the rumor economy makes it a trail: the fence remembers, the buyer talks).
  3 RESEARCH lore checks, sages (coin), identify (first layer only) and the item itself (when attuned) reveal the chain one layer at a time,
             newest owner first.  Player-safe history shows only what was revealed.
  4 HOOKS    a woken claimant is a quest hook (director item); a link `owed_to` a campaign contract power ties the item to the contract engine.
State: game['phase3']['provenance'] = {items{key: provenance}, pending[]}.  The item's identity is its treasure label (as in the inventory).
CLI: item history <item> | research <item> --how lore|sage|identify|item_itself [--total N] | sell <item> [--where place] | use <item> | heat | sweep (DM)"""
import phase3profile as P3

SYS = "provenance"


def T():
    return P3.table("provenance_patterns")


def cfg(prof):
    return prof.get(SYS) or {}


def st(g):
    s = P3.state(g, SYS)
    s.setdefault("items", {}); s.setdefault("pending", [])
    return s


def key(name):
    import common
    return common.slug(str(name).split(" [")[0])


def norm_rarity(r):
    r = str(r or "common").lower().replace("_", " ")
    return r if r in T()["rarity_order"] else "rare" if "varies" in r else "common"


def on_award(g, items):
    """Queue awarded magic items as provenance candidates.  items: [{item, rarity}].  No dice here."""
    s = st(g)
    out = []
    for it in items:
        k = key(it["item"])
        if k in s["items"] or any(p["key"] == k for p in s["pending"]):
            continue
        s["pending"].append({"key": k, "item": it["item"], "rarity": norm_rarity(it.get("rarity")), "t": P3.now(g)})
        out.append(k)
    return out


def _pick(roller, weights, ctx):
    return P3.pick(roller, weights, ctx, who="provenance")


def generate(g, roller, item, rarity, prof=None, force_notable=False):
    """Roll NOTABLE, then build the chain.  -> the provenance record (notable False = a plain item, remembered so it is never rolled again)."""
    prof = prof or P3.load()
    tb = T()
    c = cfg(prof)
    rarity = norm_rarity(rarity)
    k = key(item)
    s = st(g)
    if k in s["items"]:
        return s["items"][k]
    notable = force_notable or P3.chance(roller, tb["notable_chance"].get(rarity, 0), f"provenance notable? {item} ({rarity})", who="provenance")
    rec = {"key": k, "item": item, "rarity": rarity, "notable": notable, "links": [], "heat": 0.0, "heat_t": P3.now(g), "revealed_depth": 0, "claimants_awake": [], "log": []}
    if notable and rarity in tb["links_by_rarity"]:
        lo, hi = tb["links_by_rarity"][rarity]
        n = lo if lo == hi else P3.roll_total(roller, f"1d{hi - lo + 1}+{lo - 1}", f"provenance links for {item}", who="provenance")
        eras = list(c.get("eras") or ["long ago", "a generation ago", "recently"])
        start = max(0, len(eras) - n)
        for i in range(n):
            era = eras[min(len(eras) - 1, start + i)]
            okind = _pick(roller, {**tb["owner_kinds"], **(c.get("owner_kind_weights") or {})}, f"provenance owner kind {item} #{i + 1}")
            pool = (c.get("owners") or {}).get(okind) or [f"a {okind.replace('_', ' ')}"]
            owner = _pick(roller, pool, f"provenance owner {item} #{i + 1}")
            how = _pick(roller, tb["how_lost"], f"provenance how lost {item} #{i + 1}")
            link = {"n": i + 1, "era": era, "owner_kind": okind, "owner": owner, "how_lost": how}
            if c.get("origins") and i == 0:
                link["origin"] = _pick(roller, c["origins"], f"provenance origin {item}")
            if P3.chance(roller, tb["claimant_chance"], f"provenance claimant? {item} #{i + 1}", who="provenance"):
                ck = _pick(roller, {k2: v["weight"] for k2, v in tb["claimant_kinds"].items()}, f"provenance claimant kind {item} #{i + 1}")
                who = _pick(roller, (c.get("claimants") or {}).get(ck) or [f"the {ck} of {owner}"], f"provenance claimant {item} #{i + 1}")
                link["claimant"] = {"kind": ck, "who": who, "vigilance": tb["claimant_kinds"][ck]["vigilance"], "wants": tb["claimant_kinds"][ck]["wants"]}
                if ck == "power" and c.get("owed_to_powers"):
                    link["owed_to"] = _pick(roller, c["owed_to_powers"], f"provenance owed-to power {item}")
            if P3.chance(roller, tb["secret_chance"], f"provenance secret? {item} #{i + 1}", who="provenance"):
                link["secret"] = _pick(roller, tb["secrets"], f"provenance secret {item} #{i + 1}")
            if P3.chance(roller, tb["curse_chance"], f"provenance curse vector? {item} #{i + 1}", who="provenance"):
                link["curse_vector"] = _pick(roller, tb["curse_vectors"], f"provenance curse vector {item} #{i + 1}")
            if P3.chance(roller, tb["reward_chance"], f"provenance reward? {item} #{i + 1}", who="provenance"):
                link["reward"] = _pick(roller, tb["rewards"], f"provenance reward {item} #{i + 1}")
            rec["links"].append(link)
    s["items"][k] = rec
    s["pending"] = [p for p in s["pending"] if p["key"] != k]
    return rec


def sweep(g, roller, prof=None):
    """Generate every queued candidate (DM sweep or the time hook).  -> notable records created."""
    out = []
    for p in list(st(g)["pending"]):
        r = generate(g, roller, p["item"], p["rarity"], prof)
        if r["notable"]:
            out.append(r["key"])
    return out


def _decayed_heat(rec, t):
    d = T()["heat"]["decay_per_day"] * max(0, t - rec.get("heat_t", t)) / P3.DAY
    return max(0.0, rec["heat"] - d)


def heat_event(g, roller, item, kind, place=None, prof=None):
    """Possession / visible use / showing off / selling raise heat; each event rolls whether any claimant wakes (vigilance x heat)."""
    prof = prof or P3.load()
    rec = st(g)["items"].get(key(item))
    if not rec or not rec["notable"]:
        if kind == "sell":
            P3.publish(g, "item_sold", {"item": item, "place": place}, prof=prof)
        return {"item": item, "notable": False}
    t = P3.now(g)
    h = T()["heat"]
    rec["heat"] = round(min(h["max"], _decayed_heat(rec, t) + h[{"sell": "sell", "use": "use_visible", "show": "show_off", "possess": "possess"}[kind]]), 4)
    rec["heat_t"] = t
    woke = []
    for ln in rec["links"]:
        cl = ln.get("claimant")
        if not cl or cl["who"] in rec["claimants_awake"]:
            continue
        if P3.chance(roller, cl["vigilance"] * rec["heat"], f"provenance claimant wakes? {cl['who']} ({item}, {kind})", who="provenance"):
            rec["claimants_awake"].append(cl["who"]); woke.append(cl)
    rec["log"].append({"t": t, "kind": kind, "place": place, "heat": rec["heat"], "woke": [c["who"] for c in woke]})
    if kind == "sell":
        P3.publish(g, "item_sold", {"item": item.split(" [")[0], "place": place}, prof=prof)
    for cl in woke:
        P3.publish(g, "claimant_woken", {"item": item, "who": cl["who"], "kind": cl["kind"], "place": place}, prof=prof)
    return {"item": item, "notable": True, "heat": rec["heat"], "woke": woke}


def research(g, item, how, total=None, roller=None, attuned=False, prof=None):
    """Reveal the chain one layer at a time (newest owner first).  -> {revealed_depth, newly: [links]}"""
    rec = st(g)["items"].get(key(item))
    if not rec:
        raise ValueError(f"{item}: no provenance recorded (sweep first, or it is a plain item)")
    if not rec["notable"] or not rec["links"]:
        return {"item": item, "revealed_depth": 0, "newly": [], "note": "nothing remarkable in its past"}
    rs = T()["research"]
    spec = rs["how"][how]
    if spec.get("needs") == "attuned" and not attuned:
        raise ValueError("the item only speaks of its past to someone attuned to it")
    depth = rec["revealed_depth"]
    if depth >= len(rec["links"]):
        return {"item": item, "revealed_depth": depth, "newly": [], "note": "the whole history is known"}
    if spec.get("max_depth") is not None and depth >= spec["max_depth"]:
        return {"item": item, "revealed_depth": depth, "newly": [], "note": f"{how} reveals no more than {spec['max_depth']} layer(s)"}
    gain = spec["depth_gain"]
    if not spec.get("auto"):
        dc = rs["base_dc"] + rs["dc_per_depth"] * depth
        if total is None:
            if roller is None:
                raise ValueError("research needs --total or the engine roller")
            total = int(roller.d20(0, context=f"provenance research {item}")["total"])
        if int(total) < dc:
            return {"item": item, "revealed_depth": depth, "newly": [], "dc": dc, "total": int(total), "note": "the trail goes cold for now"}
    new_depth = min(len(rec["links"]), depth + gain)
    if spec.get("max_depth") is not None:
        new_depth = min(new_depth, spec["max_depth"])
    rec["revealed_depth"] = new_depth
    newest_first = list(reversed(rec["links"]))
    return {"item": item, "revealed_depth": new_depth, "newly": [_safe_link(x) for x in newest_first[depth:new_depth]], "cost": spec.get("cost")}


def _safe_link(ln):
    out = {"era": ln["era"], "owner": ln["owner"], "how_lost": ln["how_lost"].replace("_", " ")}
    for k in ("claimant", "reward", "origin"):
        if ln.get(k):
            out[k] = ln[k]["who"] if k == "claimant" else ln[k]
    return out


def history(g, item, dm=False):
    rec = st(g)["items"].get(key(item))
    if not rec:
        return {"item": item, "known": "nothing yet"}
    if dm:
        return rec
    newest_first = list(reversed(rec["links"]))
    return {"item": item, "notable": rec["notable"] if rec["revealed_depth"] else None, "revealed": [_safe_link(x) for x in newest_first[: rec["revealed_depth"]]],
            "more": rec["revealed_depth"] < len(rec["links"])}


def on_time(g, t0, t1, roller=None, prof=None):
    """Queued candidates get their chain when time passes (logged dice)."""
    if roller is None or not P3.peek_state(g, SYS).get("pending"):
        return []
    return [{"type": "PROVENANCE_NOTABLE", "dm_only": True, "item": k} for k in sweep(g, roller, prof)]


def director_items(g):
    out = []
    for rec in (P3.peek_state(g, SYS).get("items") or {}).values():
        if rec.get("notable") and (rec.get("claimants_awake") or rec.get("heat", 0) >= 0.3):
            out.append({"item": rec["item"], "heat": rec["heat"], "claimants_awake": rec["claimants_awake"]})
    pend = len(P3.peek_state(g, SYS).get("pending") or [])
    if pend:
        out.append({"pending_candidates": pend, "advice": "item sweep --dm"})
    return out


# ------------------------------------------------------------------ CLI
USAGE = "item history <item> | research <item> --how lore|sage|identify|item_itself [--total N] [--attuned] | sell <item> [--where place] | use <item> | show <item> | heat | sweep"


def _body(g, a, prof, roller, dm):
    import cli_phase3 as C
    act, rest = (a.rest or ["heat"])[0], (a.rest or [])[1:]
    name = " ".join(rest)
    if act == "history":
        if dm and key(name) not in st(g)["items"]:
            sweep(g, roller, prof)
        return {"summary": f"history of {name}", "history": history(g, name, dm)}
    if act == "research":
        r = research(g, name, a.how or "lore", a.total, roller, a.attuned, prof)
        return {"summary": f"{name}: {len(r['newly'])} layer(s) of its past revealed", "result": r}
    if act in ("sell", "use", "show"):
        r = heat_event(g, roller, name, act, a.where, prof)
        facts = [{"type": "CLAIMANT_WOKEN", "dm_only": True, **cl} for cl in r.get("woke", [])]
        return {"summary": f"{name}: {act}", "result": {k: v for k, v in r.items() if k != "woke"} if not dm else r, "facts": facts}
    C.need_dm(dm, f"item {act}")
    if act == "heat":
        return {"summary": "item heat", "items": director_items(g)}
    if act == "sweep":
        r = sweep(g, roller, prof)
        return {"summary": f"{len(r)} notable item(s) got a history", "notable": r}
    raise ValueError("usage: " + USAGE)


def cmd(ctx, a):
    import cli_phase3 as C
    return C.run(ctx, "item", _body)


def register(add):
    import cli_phase3 as C
    s = add("item", cmd, help="Phase 3 #5 items with provenance (history, research, heat, claimants, sale trails): " + USAGE)
    s.add_argument("rest", nargs="*"); C.scope_arg(s)
    s.add_argument("--how"); s.add_argument("--where"); s.add_argument("--total", type=int); s.add_argument("--attuned", action="store_true")
