#!/usr/bin/env python3.11
"""rumors.py (Phase 3 #2, 2026-12-05, GENERAL, every campaign): the RUMOR ECONOMY.  Information is a market.

A RUMOR has a fixed TRUTH (0..1; it NEVER changes), an origin (a world event, a seed table row, or a planter), a reach per place {strength, version},
a price, and VERSIONS: every retelling can exaggerate, shift blame, drop or add detail, or name its source (a planted lie can come back to bite).
  birth     world events on the Phase 3 bus (an envelope opening, a breach, a sale, a death, a planar threshold, a finished project) become rumors
            through data/tables/rumor_rules.json from_events; campaign SEED rumors start in their places (a campaign can migrate its own rumor tables).
  spread    on world-time days, along the campaign's PLACE GRAPH (districts, ports, sea lanes; fast carriers such as ship crews spread faster):
            logged chances per edge; decay per day; a cap per place (the weakest falls out) and a cap on active rumors (noise control).
  trade     hear (what is going around here: the version told here, never the truth), buy (a price by how rare it is), verify (legwork: a check
            against a DC; the answer is the truth BAND: true / half-true / false).
  plant     a player plants a claim: how (whisper, tavern talk, paid criers, forged notice, drunk sailors) + a check sets its strength; the planter is
            recorded, so it always traces back (a botched plant, or a 'name the source' retelling, exposes them).
  belief    factions act on what is strong in their home places, TRUE OR NOT (director items); rumors that reach many places harden into COMMON
            KNOWLEDGE (published, so reputation and renown can follow).
State: game['phase3']['rumors'] = {seq, items{id: rumor}, seeded, last_day, known[]}.
CLI: rumor hear [place] | buy <id> [place] | verify <id> --total N | plant "<claim>" --where <place> --how <how> [--who id] [--total N] [--truth 0..1]
     | map | tick [days] | seed | believe [faction]   (map, tick, seed, believe are DM-only)"""
import phase3profile as P3

SYS = "rumors"
STATE_CHANGING_TICK = True


def T():
    return P3.table("rumor_rules")


def cfg(prof):
    return (prof.get(SYS) or {})


def st(g):
    s = P3.state(g, SYS)
    s.setdefault("items", {}); s.setdefault("seq", 0); s.setdefault("seeded", False); s.setdefault("known", [])
    return s


def places(prof):
    return cfg(prof).get("places") or {}


def neighbors(prof, place):
    """-> {neighbor: (weight, fast)} from the campaign graph (edges are two-way)."""
    out = {}
    for e in cfg(prof).get("edges") or []:
        a, b, w = e[0], e[1], float(e[2])
        fast = bool(e[3]) if len(e) > 3 else False
        if a == place:
            out[b] = (w, fast)
        elif b == place:
            out[a] = (w, fast)
    return out


def _fmt(text, **kw):
    out = str(text)
    for k, v in kw.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def new_rumor(g, claim, truth, place, strength, origin="event", planted_by=None, tags=None, t=None, prof=None, dormant=False):
    s = st(g)
    rid = P3.next_id(s, "RUM")
    r = {"id": rid, "claim": claim, "truth": max(0.0, min(1.0, float(truth))), "origin": origin, "planted_by": planted_by, "born_t": P3.now(g) if t is None else t,
         "versions": [{"n": 0, "text": claim, "kind": "origin", "place": place}], "reach": {place: {"strength": round(float(strength), 4), "version": 0}},
         "status": "dormant" if dormant else "active", "tags": dict(tags or {}), "traced": False, "carriers": list(((places(prof or {}).get(place) or {}).get("carriers") or []))}
    s["items"][rid] = r
    if not dormant:
        _cap_place(g, place, prof)
    return r


def _cap_place(g, place, prof=None):
    mx = T()["spread"]["max_per_place"]
    here = sorted([r for r in st(g)["items"].values() if r["status"] == "active" and place in r["reach"]], key=lambda r: r["reach"][place]["strength"])
    while len(here) > mx:
        r = here.pop(0)
        del r["reach"][place]
        if not r["reach"]:
            r["status"] = "faded"


def seed(g, prof=None):
    """Load the campaign's seed rumors once (authored rows + migrated seed tables).  Idempotent."""
    prof = prof or P3.load()
    s = st(g)
    if s["seeded"]:
        return []
    out = []
    for row in cfg(prof).get("seeds") or []:
        out.append(new_rumor(g, row["claim"], row.get("truth", 0.6), row["place"], row.get("strength", 0.5), "seed", tags=row.get("tags"), prof=prof)["id"])
    for tb in cfg(prof).get("seed_tables") or []:
        try:
            rows = P3.table(tb["table"]).get("rows") or {}
        except Exception:
            continue
        items = rows.items() if isinstance(rows, dict) else enumerate(rows)
        truths = tb.get("truth") or {}
        for k, text in items:
            r = new_rumor(g, text, truths.get(str(k), tb.get("default_truth", 0.6)), tb["place"], tb.get("strength", 0.4), f"seed_table:{tb['table']}#{k}", prof=prof, dormant=True)
            out.append(r["id"])
    s["seeded"] = True
    return out


# ------------------------------------------------------------------ spread / distort / decay
def _distort(roller, r, place, prof):
    dt = T()["distortion"]
    kind = P3.pick(roller, {k: v["weight"] for k, v in dt["kinds"].items()}, f"rumor {r['id']} distortion at {place}", who="rumors")
    spec = dt["kinds"][kind]
    base = r["versions"][r["reach"].get(place, {}).get("version", 0) if place in r["reach"] else 0]["text"]
    if spec.get("truncate"):
        words = base.split()
        base = " ".join(words[: max(4, int(len(words) * spec["truncate"]))])
    fill = {"scapegoat": P3.pick(roller, dt["scapegoats"], f"rumor {r['id']} scapegoat", who="rumors") if "{scapegoat}" in spec["suffix"] else "",
            "flourish": P3.pick(roller, dt["flourishes"], f"rumor {r['id']} flourish", who="rumors") if "{flourish}" in spec["suffix"] else "",
            "planter": r.get("planted_by") or "a stranger"}
    if kind == "name_source" and not r.get("planted_by"):
        kind, spec = "exaggerate", dt["kinds"]["exaggerate"]
    text = (spec["prefix"] + base.rstrip(". ") + _fmt(spec["suffix"], **fill)).strip()
    v = {"n": len(r["versions"]), "text": text, "kind": kind, "place": place}
    r["versions"].append(v)
    if spec.get("traces") and r.get("planted_by"):
        r["traced"] = True
    return v["n"]


def spread_day(g, roller, prof=None):
    """One world day of spread, distortion, decay and hardening.  -> facts (DM-only)."""
    prof = prof or P3.load()
    sp = T()["spread"]
    facts = []
    for r in list(st(g)["items"].values()):
        if r["status"] not in ("active",):
            continue
        new = {}
        for place, rc in list(r["reach"].items()):
            for nb, (w, fast) in neighbors(prof, place).items():
                if nb in r["reach"] or nb in new:
                    continue
                p = rc["strength"] * w * sp["rate"] * (sp["fast_carrier_mult"] if fast else 1.0)
                if P3.chance(roller, min(0.95, p), f"rumor {r['id']} spreads {place}->{nb}", who="rumors"):
                    ver = rc["version"]
                    if P3.chance(roller, T()["distortion"]["chance"], f"rumor {r['id']} retold at {nb}", who="rumors"):
                        ver = _distort(roller, r, place, prof)
                    new[nb] = {"strength": round(rc["strength"] * sp["retain"], 4), "version": ver}
        r["reach"].update(new)
        for nb in new:
            _cap_place(g, nb, prof)
        for place in list(r["reach"]):
            r["reach"][place]["strength"] = round(r["reach"][place]["strength"] * (1 - sp["decay_per_day"]), 4)
            if r["reach"][place]["strength"] < sp["min_strength"]:
                del r["reach"][place]
        if not r["reach"]:
            r["status"] = "faded"
            continue
        if len(r["reach"]) >= sp["harden_places"] and sum(x["strength"] for x in r["reach"].values()) >= sp["harden_strength"]:
            r["status"] = "common_knowledge"
            facts.append({"type": "RUMOR_HARDENED", "dm_only": True, "id": r["id"], "claim": r["claim"], "truth": r["truth"]})
            P3.publish(g, "rumor_hardened", {"id": r["id"], "tags": r.get("tags")}, prof=prof, mirror=True)
        if new:
            facts.append({"type": "RUMOR_SPREAD", "dm_only": True, "id": r["id"], "to": sorted(new)})
    active = sorted([r for r in st(g)["items"].values() if r["status"] == "active"], key=lambda r: sum(x["strength"] for x in r["reach"].values()))
    while len(active) > sp["max_active"]:
        active.pop(0)["status"] = "faded"
    return facts


def tick(g, roller, days=1, prof=None):
    out = []
    for _ in range(int(days)):
        out += spread_day(g, roller, prof)
    return out


def on_time(g, t0, t1, roller=None, prof=None):
    """auto_tick only (STATE_CHANGING_TICK): one spread day per in-world day boundary crossed."""
    if roller is None:
        return []
    days = int(t1 // P3.DAY) - int(t0 // P3.DAY)
    return tick(g, roller, max(0, min(days, 30)), prof) if days > 0 else []


# ------------------------------------------------------------------ trade
def here(g, place):
    return [r for r in st(g)["items"].values() if r["status"] in ("active", "common_knowledge") and place in r["reach"]]


def told(r, place):
    rc = r["reach"].get(place) or {"version": 0}
    return r["versions"][rc["version"]]["text"]


def hear(g, roller, place, n=None, prof=None):
    """-> what is going around here (the local VERSION; never the truth).  Logged weighted draws by strength."""
    hcfg = T()["hear"]
    n = hcfg["n"] if n is None else n
    pool = {r["id"]: r["reach"][place]["strength"] for r in here(g, place) if r["reach"][place]["strength"] >= hcfg["min_strength"]}
    dormant = [r for r in st(g)["items"].values() if r["status"] == "dormant" and place in r["reach"]]
    if len(pool) < n and dormant:                      # migrated seed-table rows wake one at a time (a logged pick), so a table never floods a place
        rid = P3.pick(roller, [r["id"] for r in dormant], f"seed rumor wakes at {place}", who="rumors")
        st(g)["items"][rid]["status"] = "active"
        _cap_place(g, place, prof)
        pool[rid] = st(g)["items"][rid]["reach"][place]["strength"]
    out = []
    for _ in range(min(n, len(pool))):
        rid = P3.pick(roller, pool, f"rumor heard at {place}", who="rumors")
        pool.pop(rid)
        r = st(g)["items"][rid]
        out.append({"id": rid, "text": told(r, place)})
        if rid not in st(g)["known"]:
            st(g)["known"].append(rid)
    return out


def price_of(r, place):
    p = T()["price"]
    s = (r["reach"].get(place) or {"strength": 0})["strength"]
    band = "secret"
    for lo, b in p["by_strength"]:
        if s >= lo:
            band = b
    return band, p[band]


def buy(g, rid, place, pay=False):
    r = st(g)["items"][rid]
    if place not in r["reach"]:
        raise ValueError(f"nobody at {place} is selling {rid}")
    band, cost = price_of(r, place)
    paid = None
    if pay:
        import purse
        paid = purse.spend(g, cost, f"rumor {rid}")
    if rid not in st(g)["known"]:
        st(g)["known"].append(rid)
    return {"id": rid, "text": told(r, place), "band": band, "price": cost, "paid": bool(paid), "source": ", ".join(r.get("carriers") or []) or "a local"}


def truth_band(truth):
    for lo, b in T()["verify"]["bands"]:
        if truth >= lo:
            return b
    return "false"


def verify(g, rid, total):
    r = st(g)["items"][rid]
    band = truth_band(r["truth"])
    dc = T()["verify"]["dc"]["true" if band == "true" else "half" if band == "half-true" else "false"]
    ok = int(total) >= dc
    return {"id": rid, "dc": dc, "total": int(total), "verified": ok, "band": band if ok else "unclear"}


def plant(g, roller, claim, where, how, who, total=None, mod=0, truth=0.0, prof=None, tags=None):
    """A planted claim.  The check sets its strength; a botch traces it back to the planter immediately."""
    prof = prof or P3.load()
    hw = T()["plant_how"][how]
    pc = T()["plant_check"]
    if total is None:
        total = int(roller.d20(mod, who=who, context=f"plant rumor ({hw['skill']})")["total"])
    total = int(total)
    strength = hw["strength"] * (1 + pc["per_point_over"] * max(0, total - pc["dc"])) if total >= pc["dc"] else hw["strength"] * pc["fail_mult"]
    r = new_rumor(g, claim, truth, where, min(0.95, strength), "planted", planted_by=who, tags=tags, prof=prof)
    if total <= pc["dc"] - pc["botch_by"] and pc["botch_traces"]:
        r["traced"] = True
    P3.publish(g, "rumor_planted", {"id": r["id"], "who": who, "place": where}, prof=prof)
    return {"id": r["id"], "strength": r["reach"][where]["strength"], "total": total, "skill": hw["skill"], "cost": hw.get("cost"), "traced": r["traced"]}


# ------------------------------------------------------------------ belief
def beliefs(g, prof, faction=None):
    """Factions act on what is STRONG in their home places, true or not.  -> advisory items (DM-only)."""
    th = T()["belief"]["act_threshold"]
    out = []
    for fid, f in (cfg(prof).get("factions") or {}).items():
        if faction and fid != faction:
            continue
        for r in st(g)["items"].values():
            if r["status"] not in ("active", "common_knowledge"):
                continue
            s = max([r["reach"][p]["strength"] for p in f.get("home", []) if p in r["reach"]] or [0])
            if s >= th or (r["status"] == "common_knowledge" and s > 0):
                act = (r.get("tags") or {}).get("acts", {}).get(fid) or f.get("default_act", "acts on it")
                out.append({"faction": fid, "rumor": r["id"], "believes": told(r, next(p for p in f["home"] if p in r["reach"])), "truth": r["truth"], "acts": act})
    return out


def director_items(g):
    prof = P3.load()
    s = P3.peek_state(g, SYS)
    if not s.get("items"):
        return []
    items = [{"id": r["id"], "claim": r["claim"][:80], "truth": r["truth"], "places": len(r["reach"]), "traced": r.get("traced"), "planted_by": r.get("planted_by")}
             for r in s["items"].values() if r.get("status") == "active" and (r.get("planted_by") or r.get("traced"))]
    try:
        items += [{"belief": b} for b in beliefs(g, prof)[:5]]
    except Exception:
        pass
    return items


# ------------------------------------------------------------------ bus: events are born as rumors
def _on_event(g, ev, ctx):
    prof = ctx.get("prof") or P3.load()
    spec = T()["from_events"].get(ev["k"])
    if not spec:
        return []
    d = ev["d"]
    place = d.get("place") or g.get("place") or cfg(prof).get("default_place")
    if not place:
        return []
    claim = _fmt(spec["claim"], who=d.get("who") or d.get("npc") or "someone", item=d.get("item", "something"), what=d.get("what", "something"),
                 place=place, sign=d.get("sign", "a wrongness in the air"), owner=d.get("owner", "someone"), goal=d.get("goal", "a project"))
    r = new_rumor(g, claim, spec["truth"], place, spec["strength"], f"event:{ev['k']}", prof=prof, tags=d.get("tags"))
    return [{"type": "RUMOR_BORN", "dm_only": True, "id": r["id"], "claim": claim, "place": place}]


SUBSCRIBES = {k: _on_event for k in ("envelope_opened", "contract_breached", "item_sold", "creature_killed", "npc_killed", "planar_threshold", "project_completed")}


# ------------------------------------------------------------------ CLI
USAGE = ('rumor hear [place] | buy <id> [place] [--pay] | verify <id> --total N | plant "<claim>" --where <place> --how whisper|tavern_talk|paid_criers|forged_notice|drunk_sailors '
         "[--who id] [--total N] [--truth 0..1] | map | tick [days] | seed | believe [faction]")


def _body(g, a, prof, roller, dm):
    import cli_phase3 as C
    act, rest = (a.rest or ["hear"])[0], (a.rest or [])[1:]
    seed(g, prof)
    place = (rest[0] if act in ("hear",) and rest else a.where) or g.get("place") or cfg(prof).get("default_place")
    if act == "hear":
        h = hear(g, roller, place, prof=prof)
        return {"summary": f"{len(h)} rumor(s) going around {place}", "rumors": h, "place": place}
    if act == "buy":
        b = buy(g, rest[0], rest[1] if len(rest) > 1 else place, pay=a.pay)
        return {"summary": f"bought for {b['price']}: {b['text']}", "rumor": b}
    if act == "verify":
        return {"summary": "verification", "result": verify(g, rest[0], a.total)}
    if act == "plant":
        r = plant(g, roller, " ".join(rest), a.where or place, a.how or "whisper", a.who or (P3.party(prof)[0] or ["party"])[0], a.total, 0, a.truth or 0.0, prof)
        return {"summary": f"planted at {a.where or place} (strength {r['strength']})", "result": r, "facts": [{"type": "RUMOR_PLANTED_DM", "dm_only": True, **r}]}
    C.need_dm(dm, f"rumor {act}")
    if act == "map":
        return {"summary": f"{len(st(g)['items'])} rumor(s)", "rumors": st(g)["items"], "graph": {"places": places(prof), "edges": cfg(prof).get("edges")}}
    if act == "tick":
        f = tick(g, roller, int(rest[0]) if rest else 1, prof)
        return {"summary": f"{len(f)} spread event(s)", "facts": f}
    if act == "seed":
        return {"summary": "seeded", "seeded": st(g)["seeded"]}
    if act == "believe":
        return {"summary": "faction beliefs", "beliefs": beliefs(g, prof, rest[0] if rest else None)}
    raise ValueError("usage: " + USAGE)


def cmd(ctx, a):
    import cli_phase3 as C
    return C.run(ctx, "rumor", _body)


def register(add):
    import cli_phase3 as C
    s = add("rumor", cmd, help="Phase 3 #2 rumor economy (hear, buy, verify, plant; spread and distortion on world time): " + USAGE)
    s.add_argument("rest", nargs="*"); C.scope_arg(s)
    for f in ("--where", "--how", "--who"):
        s.add_argument(f)
    s.add_argument("--total", type=int); s.add_argument("--truth", type=float); s.add_argument("--pay", action="store_true")
