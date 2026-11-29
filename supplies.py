"""supplies.py (FB-73): SHIP SUPPLIES that follow the real headcount, plus ration income (fishing, foraging, buying) with an audit log.
Before: rations dropped by a stale `party_size` (3) every midnight though 14 people eat aboard, and nothing could ADD rations.
Unit is PERSON-DAYS. `ship_days` = rations / headcount. Headcount = active crew-pay members + the hero + companions + guests (supplies['guests']).
Pure helpers + a CLI verb.  usage: supplies status | add <person_days> <why> | add-days <ship_days> <why> | use <person_days> <why> | guest add|remove <name>"""
import os, sys, json
HERE = os.path.dirname(os.path.abspath(__file__))
BASE_CREW = ("the hero",)


NOT_EATING = {"abandoned", "caged", "captured", "absent", "dead", "left", "dismissed", "departed", "gone", "away"}   # A2 (FB-113/121): states that take a person off the ration roll


def _key(x):
    return "".join(ch for ch in str(x).lower() if ch.isalnum())


def _scope_json(name):
    try:
        import scope
        with open(os.path.join(scope.scope_dir(scope.active()), name), encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        return None


def roster(game):
    """A2: who eats, from the LIVE roster of a non-primary campaign: game party + party.json members + joined companions + supplies guests,
    minus anyone abandoned, caged, absent or dead (member `status`/`present`, companions.json state, supplies['not_eating'], creature record status).
    -> {"eaters": [name...], "excluded": [{"name":..,"why":..}]}. Pure read; the scope files are never written here."""
    sp = game.get("supplies", {})
    cand, why = {}, {}                          # key -> display name ; key -> reason for exclusion
    def add(name, ids=()):
        k = _key(name)
        for i in ids:
            if _key(i) in cand:
                k = _key(i); break
        cand.setdefault(k, name)
        return k
    ids_to_key = {}
    for pid in game.get("party") or []:
        ids_to_key[_key(pid)] = add(pid)
    pt = _scope_json("party.json") or {}
    for mid, m in (pt.get("members") or {}).items():
        k = add(m.get("name") or mid, ids=(mid, m.get("sys_id") or mid)); ids_to_key[_key(mid)] = k; ids_to_key[_key(m.get("sys_id") or mid)] = k
        ids_to_key[_key(m.get("name") or mid)] = k
        st_ = str(m.get("status") or "").lower()
        if st_ in NOT_EATING: why[k] = st_
        if m.get("present") is False: why[k] = "absent"
    for g_ in sp.get("guests", []):
        k = ids_to_key.get(_key(g_)) or next((kk for kk in cand if kk.startswith(_key(g_)) or _key(g_).startswith(kk)), None) or add(g_)
        ids_to_key[_key(g_)] = k
    cs = ((_scope_json("companions.json") or {}).get("state") or {})
    for cid, v in cs.items():                    # a pool companion who joined the group eats; pool/introduced/engaged people do not
        k = ids_to_key.get(_key(cid))
        if k is None:
            continue
        if str((v or {}).get("status", "")).lower() in NOT_EATING:
            why[k] = str(v.get("status")).lower()
    for n in sp.get("not_eating", []):
        k = ids_to_key.get(_key(n)) or _key(n)
        if k in cand: why[k] = "marked not eating"
    eaters = [cand[k] for k in cand if k not in why]
    return {"eaters": eaters, "excluded": [{"name": cand[k], "why": w} for k, w in why.items()]}


def _crew_headcount(game):
    """(headcount, real) where real is True only when the crew-pay roster of the live sea scope was read; other campaigns keep the old party_size rule."""
    n = len(BASE_CREW) + len(game.get("supplies", {}).get("guests", []))
    try:                                 # FB-113: crew pay is the primary campaign's roster; other campaigns count their own party and guests
        import scope
        if scope.active() and scope.active() != "demo_harbor":
            return max(1, len(roster(game)["eaters"])), False      # A2: live roster, not just party + guests
    except Exception:
        pass
    try:
        import crewpay
        st = crewpay.load(create=False)
        if st and st.get("members"):
            return max(1, n + sum(1 for m in st["members"] if m.get("status") == "active")), True
    except Exception:
        pass
    return max(1, game.get("supplies", {}).get("party_size", 2)), False


def _non_sea():
    try:
        import scope
        return bool(scope.active() and scope.active() != "demo_harbor")
    except Exception:
        return False


def headcount(game):
    return _crew_headcount(game)[0]


def sync(game):
    """Make party_size the real headcount. One-time migration: the story told the DM '6 days', so rations 6 (old unit: days of food) becomes 6 x headcount person-days."""
    sp = game.setdefault("supplies", {"rations": 10, "torches": 10, "party_size": 2, "eating": True})
    hc, real = _crew_headcount(game)
    if not real:
        try:
            import scope
            if scope.active() and scope.active() != "demo_harbor":
                sp["party_size"] = hc                  # A2: other campaigns eat by the live roster (no unit migration: their rations are already person-days)
                return hc
        except Exception:
            pass
        return sp.get("party_size", hc)               # no sea crew roster: legacy behaviour, nothing changes
    if sp.get("unit") != "person_days":
        sp["rations"] = int(sp.get("rations", 0)) * hc
        sp["unit"] = "person_days"
        sp.setdefault("log", []).append({"kind": "migrate", "note": f"rations converted to person-days at headcount {hc}"})
    sp["party_size"] = hc
    return hc


def not_eating(game, action, name):
    """A2: mark a person as off the ration roll (caged, abandoned, absent) or back on it. `supplies exclude add|remove NAME`."""
    sp = game.setdefault("supplies", {})
    lst = sp.setdefault("not_eating", [])
    if action == "add" and name not in lst:
        lst.append(name)
    elif action == "remove" and name in lst:
        lst.remove(name)
    sync(game)
    return status(game)


def ship_days(game):
    sp = game["supplies"]
    return round(sp["rations"] / max(1, sp.get("party_size", 1)), 1)


def status(game):
    hc = sync(game)
    sp = game["supplies"]
    return {"rations_person_days": sp["rations"], "headcount": hc, "ship_days": ship_days(game), "guests": sp.get("guests", []), "torches": sp.get("torches"), "eating": sp.get("eating", True), "eaters": roster(game)["eaters"] if _non_sea() else None, "excluded": roster(game)["excluded"] if _non_sea() else None}


def add(game, person_days, why, kind="income"):
    sync(game)
    sp = game["supplies"]
    sp["rations"] = max(0, sp["rations"] + int(person_days))
    sp.setdefault("log", []).append({"kind": kind, "person_days": int(person_days), "why": why})
    return status(game)


def use(game, person_days, why):
    return add(game, -abs(int(person_days)), why, kind="spend")


def guest(game, action, name):
    sync(game)
    gs = game["supplies"].setdefault("guests", [])
    if action == "add" and name not in gs:
        gs.append(name)
    elif action == "remove" and name in gs:
        gs.remove(name)
    sync(game)
    return status(game)
