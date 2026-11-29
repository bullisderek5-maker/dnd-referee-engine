#!/usr/bin/env python3.11
"""rest_hooks.py (A5): the pieces a rest should trigger in OTHER modules, called from rest.run_rest. Everything is OPT-IN per campaign (campaign_cfg.json flags, default OFF):
  rest_hooks      true -> ecology rest multipliers feed the draw; companion rest_carry advice and an affinity rest offer ride along as dm_only facts; a creature's `temp_kit` is
                  restored at the rest its `restore_at` names. (Fatigue already learns every sleep block through rest._record_listeners; nothing to add.)
  loot_storerooms true -> at a LONG rest, per-person inventory items move to the scope's ship_storerooms.json ledger (coin items become a coin line; items marked evidence/papers
                  stay with their holder). the DM's convention, 2026-11-10: found loot stays on the finder until the next long rest.
Every hook fails soft: a broken module never breaks a rest. Nothing here is player-visible; facts are dm_only."""
import os, re, json

CP = {"cp": 1, "sp": 10, "ep": 50, "gp": 100, "pp": 1000}
KEEP_WORDS = re.compile(r"\b(evidence|papers?|court|\[keep\]|\(keep\))\b", re.I)
COIN_ONLY = re.compile(r"^\s*(?:\d+\s*(?:cp|sp|ep|gp|pp)\s*(?:,|and|\+)?\s*)+$", re.I)
COIN_PART = re.compile(r"(\d+)\s*(cp|sp|ep|gp|pp)", re.I)


def flag(name):
    try:
        import scope
        return bool(scope.campaign_cfg(scope.active()).get(name))
    except Exception:
        return False


def _dm(kind, **kw):
    return {"type": "REST_HOOK_DM", "dm_only": True, "hook": kind, **kw}


# ---------------------------------------------------------------- before the draw
def before(sess, rst, g, cx, kind):
    """Ecology multipliers go into the in-memory rest state (saved by run_rest). -> list of dm_only facts."""
    if not flag("rest_hooks"):
        return []
    facts = []
    try:
        import ecology
        w = ((g.get("weather") or {}).get("today") or {}).get("state") or "clear"
        try:
            m = ecology.rest_mults_for(g["t"], rst["where"], w)
        except Exception:
            m = ecology.rest_mults_for(g["t"], rst["where"])
        if m:
            rst.setdefault("external", {})["ecology"] = {k: float(v) for k, v in m.items()}
        else:
            rst.setdefault("external", {}).pop("ecology", None)
        facts.append(_dm("ecology", mults=m or {}))
    except Exception as e:
        facts.append(_dm("ecology", skipped=f"{type(e).__name__}"))
    try:                                                     # FB-156: tracked saves only: which creatures belong here tonight (DM-only advice for a raid / visitor roll)
        import environment
        h = environment.hint(g, n=8)
        if h:
            facts.append(_dm("encounter_pool", **h))
    except Exception:
        pass
    return facts


# ---------------------------------------------------------------- inside the game mutation (after the rest benefits)
def restore_temp_kits(sess, kind, where, label):
    """Creature records whose temp_kit is active and whose restore_at names this rest: AC returns to normal_ac, the kit is marked restored."""
    out = []
    try:
        store = sess.creatures
        for cr in store.all():
            d = cr.d if hasattr(cr, "d") else cr
            tk = d.get("temp_kit")
            if not isinstance(tk, dict) or not tk.get("active"):
                continue
            ra = str(tk.get("restore_at") or "").lower()
            want = "long" if "long rest" in ra else "short" if "short rest" in ra else None
            if want is None or (want == "long" and kind != "long"):
                continue
            if "ship" in ra and not str(where or "").startswith("ship"):
                continue                                     # "next long rest aboard the ship": not yet
            if tk.get("normal_ac") is not None and d.get("stats"):
                d["stats"]["ac"] = tk["normal_ac"]
            tk["active"] = False; tk["restored_at"] = label
            store.save(cr)
            out.append(_dm("temp_kit_restored", id=d["id"], ac=tk.get("normal_ac")))
    except Exception as e:
        out.append(_dm("temp_kit", skipped=type(e).__name__))
    return out


def _storeroom_path():
    import scope
    return os.path.join(scope.scope_dir(scope.active()), "ship_storerooms.json")


def stow_loot(g, label):
    """Long rest + loot_storerooms: move g['inventory'] items into the storerooms ledger. -> dm_only facts. Idempotent (moved items leave the inventory)."""
    if not flag("loot_storerooms"):
        return []
    inv = g.get("inventory") or {}
    moves, keep = [], 0
    for who, lst in inv.items():
        for it in list(lst):
            if KEEP_WORDS.search(str(it)):
                keep += 1
                continue
            moves.append((who, it))
    if not moves:
        return [_dm("storerooms", moved=0, kept_with_holders=keep)] if keep else []
    try:
        import common
        p = _storeroom_path()
        led = json.load(open(p, encoding="utf8")) if os.path.exists(p) else {"storerooms": {"stowed": []}}
        stowed = led.setdefault("storerooms", {}).setdefault("stowed", [])
        for who, it in moves:
            if COIN_ONLY.match(str(it)):
                tot = {}
                for n, d in COIN_PART.findall(str(it)):
                    tot[d.lower()] = tot.get(d.lower(), 0) + int(n)
                val = " ".join(f"{tot[k]} {k}" for k in ("pp", "gp", "ep", "sp", "cp") if tot.get(k))
                stowed.append({"item": f"Coin: {val}", "source": f"carried by {who}, stowed at the long rest", "value": val, "for_sale": False, "found_by": who})
            else:
                stowed.append({"item": str(it), "source": f"carried by {who}, stowed at the long rest", "value": "unappraised", "for_sale": True, "found_by": who})
        led["transferred_at"] = label
        common.atomic_write_json(p, led)
        for who, it in moves:
            inv[who].remove(it)
        return [_dm("storerooms", moved=len(moves), kept_with_holders=keep, ledger="ship_storerooms.json")]
    except Exception as e:
        return [_dm("storerooms", skipped=type(e).__name__, note="inventory left untouched")]


def in_mutation(sess, g, real_kind, where, label):
    facts = []
    if flag("rest_hooks"):
        facts += restore_temp_kits(sess, real_kind, where, label)
    if real_kind == "long":
        facts += stow_loot(g, label)
    return facts


# ---------------------------------------------------------------- after the rest (advice only)
def after(sess, g, rst, kind, benefit):
    """Companion rest_carry advice and an affinity rest offer: both dm_only, both advisory (the narrator runs the scene, then the bond command)."""
    if not flag("rest_hooks") or benefit not in ("full", "short"):
        return []
    facts, now = [], int(g.get("t", 0))
    try:
        import companion as C
        if C.gated():
            rc = C.rest_carry(C.load(), now)
            if rc:
                facts.append(_dm("companion_rest_carry", **rc))
    except Exception:
        pass
    try:
        import affinity as A
        if A.gated():
            st = A.load()
            r = A.rest_offer(st, A.roller(), now, rest_kind=kind, watch=list(rst.get("watch") or []))
            A.save(st)
            facts.append(_dm("affinity_rest", offer=r.get("offer"), why=r.get("why")))
    except Exception:
        pass
    return facts
