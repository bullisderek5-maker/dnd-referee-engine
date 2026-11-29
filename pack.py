#!/usr/bin/env python3.11
"""pack.py: the one-shot pack format and its runtime (objectives, clocks, alert model, stealth, parley, wandering table, encounters).

A pack = engine/packs/<name>/ with
    pack.json          DM-ONLY. Everything: map key, encounters + tactics ids, scaling tables, loot, secrets/clues, odds tables.
    player_brief.md    The only file the narrator may read aloud from (hook, known facts, no secrets).
Narrator rule: never print pack.json contents, tactics tables or the map key to the players. `pack-show` prints the brief by default.

Everything probabilistic here (alert chance, stealth DCs, parley modifiers, wandering weights) is plain JSON and tunable.
"""
import json, os, math, glob, importlib.util

import dice, grid, monsters, state as S, rules as R

HERE = os.path.dirname(os.path.abspath(__file__))
PACKS = os.path.join(HERE, "packs")


def budget_table():
    spec = importlib.util.spec_from_file_location("encounter_builder", os.path.join(os.path.dirname(HERE), "tools", "encounter_builder.py"))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod.BUDGET


def level_factor(pack, level):
    """XP-budget ratio between the requested party level and the level the pack was written for (Moderate column)."""
    if not level or level == pack.get("level", pack.get("party", {}).get("level", 3)):
        return 1.0
    b = budget_table()
    return b[level][1] / b[pack.get("level", 3)][1]


def pack_dir(name):
    return os.path.join(PACKS, name)


def list_packs():
    return sorted(os.path.basename(os.path.dirname(p)) for p in glob.glob(os.path.join(PACKS, "*", "pack.json")))


def load(name):
    p = os.path.join(pack_dir(name), "pack.json")
    if not os.path.exists(p):
        raise R.RulesError(f"pack {name!r} not found (have: {', '.join(list_packs()) or 'none'})")
    return dice.read_json(p)


def brief(name):
    p = os.path.join(pack_dir(name), "player_brief.md")
    return open(p, encoding="utf8").read() if os.path.exists(p) else "(no player brief written)"


# ------------------------------------------------------------------ validation
def validate(pack, profiles=None):
    """Return a list of problems. Checks: three-clue rule, cells on grid, monsters+profiles exist, scaling covers sizes 2-5."""
    import ai
    probs = []
    profiles = profiles or ai.load_profiles()[0]
    customs = pack.get("custom_monsters", {})
    register_customs(pack)
    for sec in pack.get("secrets", []):
        clues = sec.get("clues", [])
        if len(clues) < 3:
            probs.append(f"secret {sec['id']}: three-clue rule violated ({len(clues)} clues)")
        places = {c.get("where") for c in clues}
        if len(places) < 3:
            probs.append(f"secret {sec['id']}: clues must be in 3+ different places")
        for c in clues:
            if c.get("where") not in pack["map"]["areas"]:
                probs.append(f"secret {sec['id']}: clue area {c.get('where')!r} not in map areas")
    for aid, a in pack["map"]["areas"].items():
        try:
            grid.parse(a["cell"])
        except ValueError as e:
            probs.append(f"area {aid}: {e}")
    sizes = [str(n) for n in range(2, 6)]
    for eid, e in pack["encounters"].items():
        for u in e["units"]:
            mname = u["monster"]
            try:
                monsters.get(mname)
            except KeyError:
                if mname not in customs:
                    probs.append(f"encounter {eid}: monster {mname!r} unknown")
            if u.get("profile") and u["profile"] not in profiles:
                probs.append(f"encounter {eid}: profile {u['profile']!r} missing")
            for sz in sizes:
                if sz not in u["count"]:
                    probs.append(f"encounter {eid}/{mname}: count table missing party size {sz}")
                else:
                    n = u["count"][sz]
                    if n and len(u.get("pos", [])) < n:
                        probs.append(f"encounter {eid}/{mname}: only {len(u.get('pos', []))} positions for {n} units at size {sz}")
            for cell in u.get("pos", []):
                try: grid.parse(cell)
                except ValueError as e: probs.append(f"encounter {eid}: {e}")
    for cell in pack["map"].get("terrain", {}):
        try: grid.parse(cell)
        except ValueError as e: probs.append(f"terrain: {e}")
    for k in ("objectives", "win", "lose", "alert", "wandering", "clocks", "parley", "stealth", "loot"):
        if k not in pack:
            probs.append(f"pack missing section {k!r}")
    return probs


def register_customs(pack):
    """Derived (homebrew-scaled) monsters from base stat blocks. Persisted to data/custom_monsters.json so every CLI call sees them."""
    out = {}
    for name, spec in pack.get("custom_monsters", {}).items():
        base = json.loads(json.dumps(monsters.get(spec["base"])))
        base["name"] = name
        base["source"] = f"pack-custom (derived from {spec['base']})"
        for k, v in spec.get("set", {}).items():
            base[k] = v
        if "hp" in spec.get("set", {}):
            base["hit_dice"] = {"n": 1, "sides": 1, "mod": base["hp"] - 1}
        if "attack_bonus" in spec:
            for a in base["actions"]:
                if a["kind"] == "attack":
                    a["bonus"] = spec["attack_bonus"]
        if "damage_dice" in spec:
            for a in base["actions"]:
                if a["kind"] == "attack":
                    a["damage"] = [{"avg": spec.get("damage_avg"), "dice": spec["damage_dice"], "type": a["damage"][0]["type"], "cond": None, "alt": False}]
        out[name] = base
    monsters.set_custom(out)
    return out


# ------------------------------------------------------------------ pack state (inside campaign state)
def pstate(st):
    p = st["campaign"].get("pack")
    if not p:
        raise R.RulesError("no pack loaded: `pack-load <name>`")
    return p


def activate(st, name, pack=None):
    pack = pack or load(name)
    register_customs(pack)
    st["campaign"]["pack"] = {"id": name, "flags": {}, "alert": pack["alert"].get("start", 0), "alert_fired": [],
                              "clocks": {c["id"]: 0 for c in pack["clocks"]}, "spawned": [], "visited": [], "alarmed": False,
                              "revealed_clues": [], "party_size": None}
    return pack


def apply_map(enc, pack):
    enc["terrain"] = dict(pack["map"].get("terrain", {}))
    enc["lighting"] = pack["map"].get("lighting", "bright")
    enc["exits"] = [e["cell"] for e in pack["map"].get("egress", {}).values()]
    enc["diagonal"] = "simple"
    # v2: optional sidecar packs/<id>/mood.json = {"mood_context": {...}, "units": {"Monster Name": {"role": "boss", "fixed": "FANATIC", "lean": 4}}}
    side = os.path.join(pack_dir(pack["id"]), "mood.json") if pack.get("id") else None
    if side and os.path.exists(side):
        sc = json.load(open(side, encoding="utf8"))
        enc["mood_context"] = sc.get("mood_context", {})
        enc["mood_units"] = sc.get("units", {})


# ------------------------------------------------------------------ spawning
def spawn(rules, pack, st, enc_id, party_size=None, extra_hidden=None, side="enemy"):
    e = pack["encounters"][enc_id]
    n_party = party_size or len([c for c in rules.enc["combatants"].values() if c["side"] == "party"]) or 2
    n_party = max(2, min(5, n_party))
    made = []
    for u in e["units"]:
        cnt = u["count"][str(n_party)]
        lv = pstate(st).get("level")
        if lv and cnt:
            f = level_factor(pack, lv)
            cnt = min(len(u.get("pos", [])) or cnt, max(1, round(cnt * f)))
        for i in range(cnt):
            pos = u["pos"][i] if i < len(u.get("pos", [])) else None
            c = S.make_monster(rules.enc, u["monster"], pos=pos, side=side, profile=u.get("profile"), group=u.get("group"))
            c["is_leader"] = bool(u.get("leader"))
            ms = {**(rules.enc.get("mood_units") or {}).get(u["monster"], {}), **(u.get("mood") or {})}
            if ms.get("fixed"): c["mood_spec"] = {"fixed": ms["fixed"]}
            if ms.get("lean") is not None: c["mood_lean"] = ms["lean"]
            if ms.get("role"): c["creature_role"] = ms["role"]
            c["pack_encounter"] = enc_id
            if u.get("hidden") or (rules.profile_lookup and (rules.profile_lookup(c) or {}).get("start_hidden") and u.get("hidden", True)):
                c["hidden_form"] = bool(u.get("hidden", True)) and bool((rules.profile_lookup(c) or {}).get("ambush"))
            if u.get("unaware") or e.get("unaware"):
                c["unaware"] = True
            rules.enc["combatants"][c["id"]] = c
            made.append(c["id"])
    pstate(st)["spawned"].append(enc_id)
    return made


def scaled_xp(pack, enc_id, party_size):
    tot = 0
    for u in pack["encounters"][enc_id]["units"]:
        try:
            m = monsters.get(u["monster"])
        except KeyError:
            m = pack.get("custom_monsters", {}).get(u["monster"]) and monsters.get(u["monster"])
        tot += m["xp"] * u["count"][str(party_size)]
    return tot


# ------------------------------------------------------------------ odds
def p_success_d20(dc, bonus, adv=None):
    """P(d20 + bonus >= dc) with natural 1/20 NOT special (ability checks)."""
    need = dc - bonus
    p = max(0.0, min(1.0, (21 - need) / 20))
    if adv == "adv": return 1 - (1 - p) ** 2
    if adv == "dis": return p * p
    return p


def group_p(ps, need_at_least):
    """P(at least `need_at_least` of independent events succeed)."""
    n = len(ps)
    dist = [1.0] + [0.0] * n
    for p in ps:
        for k in range(n, 0, -1):
            dist[k] = dist[k] * (1 - p) + dist[k - 1] * p
        dist[0] *= (1 - p)
    return sum(dist[need_at_least:])


# ------------------------------------------------------------------ alert / noise
def noise(rules, roller, pack, st, level, area=None, alertness_mod=0.0):
    """One noisy action. P(camp notices) = level.p x area.audibility (+mod), capped 0..0.99. A notice raises the alert by level.raise."""
    a = pack["alert"]
    ps = pstate(st)
    lv = a["noise_levels"][level]
    aud = a.get("area_audibility", {}).get(str(area), 1.0) if area is not None else 1.0
    p = max(0.0, min(0.99, lv["p"] * aud + alertness_mod))
    pick, x, tot = roller.draw({"noticed": p, "unnoticed": 1 - p}, who="alert", context=f"noise {level} area {area} p={p:.2f}")
    facts = [{"type": "noise", "level": level, "area": area, "p_notice": round(p, 3), "noticed": pick == "noticed"}]
    cue = None
    if pick == "noticed":
        ps["alert"] = min(a["max"], ps["alert"] + lv.get("raise", 1))
        for th, eff in sorted(a["thresholds"].items(), key=lambda kv: int(kv[0])):
            if ps["alert"] >= int(th) and th not in ps["alert_fired"]:
                ps["alert_fired"].append(th)
                facts.append({"type": "ALERT_THRESHOLD", "threshold": int(th), "effect": eff.get("effect"), "spawn_encounter": eff.get("encounter"),
                              "dm_note": eff.get("dm_note"), "player_cue": eff.get("player_cue")})
                cue = eff.get("player_cue")
        facts.append({"type": "alert_level", "alert": ps["alert"], "max": a["max"]})
    return {"ok": True, "facts": facts, "summary": cue or "(noise logged: nothing you can perceive)",
            "dm": {"noise": level, "area": area, "p_notice": round(p, 3), "noticed": pick == "noticed", "alert": ps["alert"], "max": a["max"]}}


def stealth(rules, roller, pack, st, area, pcs, d20s=None, bonus=None, adv=None):
    """Group Stealth (2024 group check: succeed if at least half the party succeeds). DC = highest passive Perception of watchers
    in that area (+ area modifier). d20s: {pc_id: face} for physical rolls. bonus: {pc_id: extra} for Stealth proficiency etc."""
    cfg = pack["stealth"]
    watchers = cfg["watchers"].get(str(area), [])
    dc = cfg.get("base_dc", 10)
    for w in watchers:
        try:
            m = monsters.get(w)
            dc = max(dc, m["passive_perception"] or 10)
        except KeyError:
            pass
    dc += cfg.get("area_dc_mod", {}).get(str(area), 0) + cfg.get("alert_dc_per_level", 0) * pstate(st)["alert"]
    results, ok_n = [], 0
    for pid in pcs:
        c = rules.c(pid)
        extra = (bonus or {}).get(c["id"], 0)
        res = rules.check(c, "dex", dc=dc, skill_bonus=extra, adv=adv == "adv", dis=adv == "dis", d20=[d20s[c["id"]]] if d20s and c["id"] in d20s else None, reason="Stealth")
        f0 = dict(res["facts"][0]); f0["dc_dm_only"] = f0.pop("dc"); f0["success_dm_only"] = f0.pop("success")
        results.append(f0); ok_n += 1 if res["success"] else 0
    need = math.ceil(len(pcs) / 2)
    success = ok_n >= need
    ps = pstate(st)
    facts = results + [{"type": "group_stealth", "area": area, "dc_dm_only": dc, "succeeded": ok_n, "needed": need, "group_success": success}]
    if not success:
        facts.append({"type": "spotted", "area": area, "dm_note": cfg.get("fail_effect", "watchers raise the alarm"), "alert_raise": cfg.get("fail_alert", 2)})
        ps["alert"] = min(pack["alert"]["max"], ps["alert"] + cfg.get("fail_alert", 2))
    return {"ok": True, "facts": facts, "success": success, "summary": "group stealth: " + ("the group slips by unseen" if success else "SPOTTED: they have seen you"),
            "dm": {"passed": ok_n, "needed": need, "dc": dc, "alert": ps["alert"]}}


def stealth_odds(pack, area, bonuses):
    cfg = pack["stealth"]
    dc = cfg.get("base_dc", 10)
    for w in cfg["watchers"].get(str(area), []):
        try: dc = max(dc, monsters.get(w)["passive_perception"] or 10)
        except KeyError: pass
    dc += cfg.get("area_dc_mod", {}).get(str(area), 0)
    ps = [p_success_d20(dc, b) for b in bonuses]
    return {"dc": dc, "per_pc": [round(p, 3) for p in ps], "group_success": round(group_p(ps, math.ceil(len(ps) / 2)), 3)}


# ------------------------------------------------------------------ parley
def parley_dc(pack, faction, mods):
    cfg = pack["parley"]["factions"][faction]
    dc = cfg["dc"]
    applied = []
    for m in mods:
        if m not in cfg.get("mods", {}) and m not in pack["parley"].get("mods", {}):
            raise R.RulesError(f"unknown parley modifier {m!r}; known: {sorted({**pack['parley'].get('mods', {}), **cfg.get('mods', {})})}")
        v = {**pack["parley"].get("mods", {}), **cfg.get("mods", {})}[m]
        dc += v; applied.append((m, v))
    return dc, applied, cfg


def parley(rules, roller, pack, faction, speaker, mods=(), skill="persuasion", bonus=0, d20=None, adv=False, dis=False):
    dc, applied, cfg = parley_dc(pack, faction, mods)
    c = rules.c(speaker)
    res = rules.check(c, "cha", dc=dc, skill_bonus=bonus, d20=d20, adv=adv, dis=dis, reason=f"parley/{skill} with {faction}")
    margin = (res["total"] or 0) - dc
    tiers = cfg.get("outcomes", pack["parley"].get("outcomes", {}))
    tier = "success_big" if margin >= 5 else "success" if margin >= 0 else "fail_big" if margin <= -5 else "fail"
    out = tiers.get(tier, tier)
    facts = res["facts"] + [{"type": "parley", "faction": faction, "dc_dm_only": dc, "mods": applied, "margin": margin, "tier": tier, "outcome": out}]
    return {"ok": True, "facts": facts, "tier": tier, "summary": f"parley with {faction}: {out}", "dm": {"dc": dc, "mods": applied, "margin": margin, "tier": tier}}


# ------------------------------------------------------------------ wandering
def wander(roller, pack, st):
    w = pack["wandering"]
    table = {e["id"]: e["weight"] for e in w["table"]}
    pick, x, tot = roller.draw(table, who="wander", context="wandering table")
    ent = next(e for e in w["table"] if e["id"] == pick)
    # only roll a check against the interval chance when asked by caller via `check_chance`
    return {"ok": True, "facts": [{"type": "wander", "entry": ent["id"], "encounter": ent.get("encounter"), "dm_note": ent.get("dm_note"),
                                   "player_cue": ent.get("player_cue")}], "summary": ent.get("player_cue", pick), "dm": {"entry": ent["id"], "encounter": ent.get("encounter")}}


def wander_check(roller, pack, st):
    w = pack["wandering"]
    ps = pstate(st)
    p = min(0.95, w["base_chance"] + w["per_alert"] * ps["alert"])
    pick, x, tot = roller.draw({"event": p, "none": 1 - p}, who="wander", context=f"wander check p={p:.2f}")
    if pick == "none":
        return {"ok": True, "facts": [{"type": "wander_check", "p": round(p, 3), "event": False}], "summary": "nothing stirs", "dm": {"p": round(p, 3)}}
    r = wander(roller, pack, st)
    r["facts"].insert(0, {"type": "wander_check", "p": round(p, 3), "event": True})
    return r


# ------------------------------------------------------------------ clocks & flags & objectives
def clock(pack, st, cid, delta=1):
    ps = pstate(st)
    spec = next(c for c in pack["clocks"] if c["id"] == cid)
    ps["clocks"][cid] = max(0, min(spec["segments"], ps["clocks"][cid] + delta))
    full = ps["clocks"][cid] >= spec["segments"]
    facts = [{"type": "clock", "id": cid, "name": spec["name"], "filled": ps["clocks"][cid], "segments": spec["segments"]}]
    if full:
        facts.append({"type": "CLOCK_FULL", "id": cid, "effect_dm_only": spec.get("on_full"), "player_cue": spec.get("player_cue")})
        if spec.get("sets_flag"):
            ps["flags"][spec["sets_flag"]] = True
    return {"ok": True, "facts": facts, "summary": (spec.get("player_cue") or "time runs out") if full else "time passes",
            "dm": {"clock": spec["name"], "filled": ps["clocks"][cid], "segments": spec["segments"]}}


def set_flag(st, flag, value=True):
    pstate(st)["flags"][flag] = value
    return {"ok": True, "facts": [{"type": "flag", "flag": flag, "value": value}], "summary": f"flag {flag} = {value}"}


def _eval(cond, flags):
    if isinstance(cond, str):
        return bool(flags.get(cond))
    if "all_of" in cond: return all(_eval(c, flags) for c in cond["all_of"])
    if "any_of" in cond: return any(_eval(c, flags) for c in cond["any_of"])
    if "not" in cond: return not _eval(cond["not"], flags)
    return False


def status(pack, st, rules=None):
    ps = pstate(st)
    flags = dict(ps["flags"])
    if rules and rules.s.get("encounter"):
        cb = rules.enc["combatants"].values()
        pcs = [c for c in cb if c["side"] == "party"]
        if pcs and all(c["dead"] for c in pcs):
            flags["party_dead"] = True
        if pcs and all(c["hp"] == 0 or c["dead"] for c in pcs):
            flags["party_down"] = True
    won, lost = _eval(pack["win"], flags), _eval(pack["lose"], flags)
    return {"ok": True, "facts": [{"type": "pack_status", "won": won and not lost, "lost": lost, "flags": flags, "alert": ps["alert"],
                                   "clocks": ps["clocks"], "objectives": [{"id": o["id"], "text": o["text"], "done": _eval(o["flag"], flags)} for o in pack["objectives"]]}],
            "summary": ("VICTORY" if won and not lost else "DEFEAT" if lost else "in progress"), "dm": {"alert": ps["alert"], "clocks": ps["clocks"], "flags": flags}}
