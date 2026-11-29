#!/usr/bin/env python3.11
"""ally.py: FB-24 `npc-join`.  A captive / surrendered / befriended NPC combatant becomes an ACTIVE ALLY on the party side.
Clears surrendered / captive / restrained, sets side, keeps initiative + stats, optional position (`--pos`) and weapon (`--weapon handaxe`: an attack + an equipment record),
and marks the combatant `ally` = {controller, ...}.  His turns are then decided by `npc-act <id> --combat` (npc_act.combat_turn), not the enemy AI."""
import grid, moves, state as S, social, rules as R

CLEARED = ("captive", "restrained")


def _mod(c, k):
    a = c["abilities"][k]
    return a.get("mod", (a["score"] - 10) // 2)


def weapon_attack(c, wid):
    w = moves.weapon(wid)
    ranged_only = w.get("ammunition")
    ab = "dex" if ranged_only else ("dex" if w.get("finesse") and _mod(c, "dex") > _mod(c, "str") else "str")
    m = _mod(c, ab)
    bonus = m + c.get("pb", 2)
    dice = w["damage"] + (f"{m:+d}" if m else "")
    if ranged_only:
        kind, rng = "ranged", f"{w['range'][0]}/{w['range'][1]}"
    elif w.get("thrown") and w.get("range"):
        kind, rng = "melee_or_ranged", f"{w['range'][0]}/{w['range'][1]}"
    else:
        kind, rng = "melee", "5"
    atk = S.parse_attack_spec(f"{w['name']}|{bonus:+d}|{dice} {w['damage_type']}|{kind}|{rng}")
    if kind == "melee_or_ranged":
        atk["reach"] = 5
    atk.update(weapon=True, light=bool(w.get("light")), two_handed=bool(w.get("two_handed")), mastery=w.get("mastery"), weapon_id=w["id"], section="Actions")
    return atk


def parse_controller(s):
    s = (s or "narrator").strip()
    if s == "narrator" or (s.startswith("player:") and len(s) > 7):
        return s
    raise ValueError("controller must be 'narrator' or 'player:<name>'")


def join(sess, ref, side="party", controller="narrator", pos=None, weapon=None):
    try:
        controller = parse_controller(controller)
    except ValueError as e:
        return {"ok": False, "summary": str(e), "facts": [{"type": "BAD_CONTROLLER"}]}
    if side != "party":
        return {"ok": False, "summary": "npc-join only supports --side party", "facts": [{"type": "BAD_SIDE", "side": side}]}
    with sess.mutate("npc-join") as st:
        g = sess.game(st)
        if not st.get("encounter"):
            return {"ok": False, "summary": "no encounter: nothing to join", "facts": [{"type": "NO_ENCOUNTER"}]}
        rules = sess.rules(st)
        try:
            c = rules.c(ref)
        except R.RulesError as e:
            return {"ok": False, "summary": str(e), "facts": [{"type": "NOT_FOUND", "target": ref}]}
        enc = rules.enc
        if c.get("kind") == "pc" or c.get("creature_role") == "pc":
            return {"ok": False, "summary": f"{c['name']} is a player character", "facts": [{"type": "NOT_AN_NPC", "target": c["id"]}]}
        if c["dead"]:
            return {"ok": False, "summary": f"{c['name']} is dead", "facts": [{"type": "TARGET_DEAD", "target": c["id"]}]}
        if pos:
            try:
                grid.parse(pos)
            except Exception:
                return {"ok": False, "summary": f"{pos!r} is not a board cell", "facts": [{"type": "BAD_CELL", "pos": pos}]}
            pos = pos.upper()
            occ = rules.occupied(exclude=c["id"]).get(pos)
            if occ:
                return {"ok": False, "summary": f"{pos} is occupied by {occ}", "facts": [{"type": "OCCUPIED", "dest": pos, "by": occ}]}
        # the NPC record (created once from a bare combatant)
        if not c.get("npc_id") and not c.get("creature_id"):
            social.make_from_combatant(sess, st, g, enc, c)
        rid = c.get("npc_id") or c.get("creature_id")
        rec = sess.creatures.get(rid).d
        before = {"side": c["side"], "surrendered": bool(c.get("surrendered")), "conditions": sorted(c["conditions"])}
        cleared = []
        for cn in CLEARED:
            if cn in c["conditions"]:
                rules.remove_condition(c, cn); cleared.append(cn)
        if c.get("surrendered"):
            cleared.append("surrendered")
        c["surrendered"] = False
        rec["conditions"] = [x for x in rec.get("conditions", []) if (x.get("name") if isinstance(x, dict) else x) not in CLEARED]
        rec["status"] = "ally"
        c["side"] = "party"
        c["name"] = rec.get("name") or c["name"]
        c["ally"] = {"controller": controller, "joined_round": enc["round"], "from": before["side"]}
        c.pop("hidden_form", None)
        facts = []
        mismatch = None
        rloc = rec.get("location")
        if pos:
            c["pos"] = pos
        elif c.get("pos") is None and rloc:
            try:
                grid.parse(rloc); c["pos"] = rloc
            except Exception:
                pass
        elif rloc and rloc != c.get("pos"):
            try:
                grid.parse(rloc); mismatch = rloc
            except Exception:
                pass
        if mismatch:
            facts.append({"type": "POSITION_MISMATCH", "who": c["id"], "board_pos": c.get("pos"), "record_location": mismatch, "note": "the record says a different cell: re-run with `npc-join --pos <cell>` if the story put him there"})
        if c.get("pos"):
            rec["location"] = c["pos"]
        eq = None
        if weapon:
            try:
                atk = weapon_attack(c, weapon)
            except moves.MoveError as e:
                return {"ok": False, "summary": str(e), "facts": [{"type": "UNKNOWN_WEAPON", "weapon": weapon}]}
            c["attacks"] = [a for a in c["attacks"] if a.get("weapon_id") != atk["weapon_id"]] + [atk]
            c.setdefault("held", [])
            if not any(h["name"] == atk["name"] for h in c["held"]):
                c["held"].append({"name": atk["name"], "two_handed": atk["two_handed"]})
            rec["attacks"] = [a for a in rec.get("attacks", []) if a.get("weapon_id") != atk["weapon_id"]] + [atk]
            eq = {"item": atk["name"], "slot": "main_hand", "attack": atk["name"], "bonus": atk["bonus"], "damage": atk["damage"][0]["dice"] + " " + atk["damage"][0]["type"]}
            rec.setdefault("equipped", [])
            rec["equipped"] = [e for e in rec["equipped"] if e.get("item") != atk["name"]] + [eq]
            gear = [x for x in rec.get("equipment", []) if str(x).lower() != atk["name"].lower()]
            rec["equipment"] = [atk["name"].lower()] + gear
        # initiative: keep the slot; a mid-fight newcomer rolls once
        if enc.get("initiative_done") and c["id"] not in enc["order"]:
            res = rules.r.d20(c["initiative_bonus"], who=c["id"], context="initiative (joins fight)")
            c["initiative"] = res["total"]; c["init_tiebreak"] = c["abilities"]["dex"]["score"] * 100
            cur = rules.current()
            enc["order"].append(c["id"])
            enc["order"].sort(key=lambda i: (-enc["combatants"][i]["initiative"], -enc["combatants"][i].get("init_tiebreak", 0)))
            if cur:
                enc["turn_index"] = enc["order"].index(cur["id"])
        enc.setdefault("board", {}).setdefault("allies", [])
        if c["id"] not in enc["board"]["allies"]:
            enc["board"]["allies"].append(c["id"])
        sess.creatures.save(rec)
        rules.log_event("npc-join", who=c["id"], controller=controller)
        sess.log("NPC", actor=rec["id"], data={"event": "npc-join", "combatant": c["id"], "controller": controller, "pos": c.get("pos"), "cleared": cleared})
        facts.insert(0, {"type": "NPC_JOINED", "id": c["id"], "npc_id": rid, "name": c["name"], "side": "party", "controller": controller, "pos": c.get("pos"), "initiative": c.get("initiative"),
                         "cleared": cleared, "hp": f"{c['hp']}/{c['max_hp']}", "equipped": eq, "round": enc["round"]})
    return {"ok": True, "summary": f"{c['name']} joins the party side ({controller})" + (f" at {c['pos']}" if c.get("pos") else "") + (f", armed with {eq['item']}" if eq else ""), "facts": facts}


def record_order(sess, ref, words, actor):
    """`say` to a joined ally in a fight: store the order; combat_turn grades obedience from trust / fear."""
    with sess.mutate("ally-order") as st:
        enc = st.get("encounter") or {}
        c = None
        for x in enc.get("combatants", {}).values():
            if x.get("ally") and ref in (x["id"], x.get("npc_id"), x["name"].lower()):
                c = x
        if not c:
            return None
        c["ally"]["order"] = {"words": words, "by": actor, "round": enc.get("round")}
        return {"type": "ALLY_ORDER", "id": c["id"], "name": c["name"], "by": actor, "order": words, "controller": c["ally"]["controller"], "note": "graded for obedience at his turn: `npc-act <id> --combat`"}
