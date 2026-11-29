#!/usr/bin/env python3.11
"""hostile.py: FB-51 COMBAT TRIGGER.  Harm attempted outside an encounter (lethal OR non-lethal) must not be narrated as a string of out-of-combat beats.

RULES (table setting `combat_trigger`, default ON; window `combat_trigger_window_s`, default 60 s of game time):
  1. Every hostile act made outside initiative (attack, damaging/condition spell, save-effect with damage or a condition, a hostile move: grapple, shove, trip,
     capsize, ram, board, subdual / knock-out) is recorded in a HOSTILE-INTENT MARKER (sidecar file next to the campaign store; never inside campaign.json).
  2. COMBAT TRIGGERS when either
       a) the act is PERCEIVED: --seen on the command, or (auto) the target is a different-side creature that is conscious, awake and not flagged unaware
          and the act was not declared --unseen.  Lethal and non-lethal alike.  A sniper's unseen kill or a sleeping target is NOT perceived;
       b) a SECOND hostile act that shares a participant (actor or target) with a marked act lands within the window of game time (back and forth).
  3. On trigger the engine emits a loud NEEDS_DM_RULING (topic COMBAT TRIGGERED) + an engine_strip bullet, reuses (or creates) the encounter, seats the party
     (game party + encounter party) and every creature the hostile acts reference, and TELLS the front agent to add the remaining combatants and run
     `initiative`.  It rolls NO dice (initiative is the next command, under the table's dice mode).  The beat already resolved is never re-rolled.
  4. Conservative: no trigger for checks, heals/buffs, same-side targets (party sparring / friendly fire), --no-hostile (training, sparring, demo), or when
     combat is already running.  `hostile declare` records an explicit act the engine cannot see (a boarding, a push overboard).
"""
import json, os, re

DEFAULT_WINDOW = 60
HOSTILE_MOVE_WORDS = re.compile(r"grapple|shove|trip|capsize|ram\b|board|subdual|knock|sunder|garrote|strangle|stab|shoot|smite|strike", re.I)
NONLETHAL_WORDS = re.compile(r"non-?lethal|subdu|knock[- ]?(out|down)|stun|sap|pummel|wrestle|restrain|grapple|shove|trip|capsize", re.I)
HELPLESS = {"unconscious", "asleep", "paralyzed", "incapacitated", "stunned", "petrified", "dead"}
KINDS = ("attack", "spell", "grapple", "shove", "capsize", "board", "subdual", "other")


def enabled():
    import settings
    return str(settings.get("combat_trigger")).lower() == "on"


def window_s():
    import settings
    try:
        return int(settings.get("combat_trigger_window_s"))
    except Exception:
        return DEFAULT_WINDOW


def marker_path(store):
    return os.path.join(os.path.dirname(store.path), "hostile_intent.json")


def load(store):
    try:
        with open(marker_path(store), encoding="utf8") as fh:
            d = json.load(fh)
        d.setdefault("acts", [])
        return d
    except Exception:
        return {"acts": []}


def save(store, m):
    import common
    common.atomic_write_json(marker_path(store), m)


# ---------------------------------------------------------------- pure helpers
def _cb(st):
    return ((st or {}).get("encounter") or {}).get("combatants") or {}


def _g(st):
    return ((st or {}).get("campaign") or {}).get("game") or {}


def now_t(st):
    t = _g(st).get("t")
    return None if t is None else int(t)


def in_combat(st):
    enc = (st or {}).get("encounter") or {}
    return bool(enc.get("active") and enc.get("order"))


def _side(st, cid):
    c = _cb(st).get(cid)
    return c.get("side") if c else None


def perceivable(st, actor, target, seen=False, unseen=False):
    """Could an enemy perceive this act?  Explicit flags win; otherwise the target must be an awake, aware, different-side creature."""
    if unseen:
        return False
    if seen:
        return True
    c = _cb(st).get(target)
    if not c or c.get("dead") or c.get("hp", 1) <= 0:
        return False
    if set(c.get("conditions") or []) & HELPLESS or c.get("unaware") or c.get("hidden_form"):
        return False
    a_side, t_side = _side(st, actor), c.get("side")
    return a_side is None or t_side is None or a_side != t_side


def _same_side(st, actor, target):
    a, t = _side(st, actor), _side(st, target)
    return a is not None and a == t


def acts_from_command(st, command, args, raw_facts):
    """Detect hostile acts of one finished command -> [{actor,target,kind,lethal,seen,unseen,src}].  Never raises."""
    out = []
    if getattr(args, "no_hostile", False):
        return out
    seen, unseen = bool(getattr(args, "seen", False)), bool(getattr(args, "unseen", False))
    nonlethal_flag = bool(getattr(args, "nonlethal", False) or getattr(args, "stun", False))

    def add(actor, target, kind, lethal=True, src=None):
        if not actor or not target or actor == target:
            return
        if command != "hostile" and _same_side(st, actor, target):
            return                                            # sparring / friendly fire is not hostile intent (declare it explicitly if it is)
        out.append({"actor": actor, "target": target, "kind": kind, "lethal": bool(lethal and not nonlethal_flag), "seen": seen, "unseen": unseen, "src": src or command})

    if command == "resolve-attack":
        add(getattr(args, "attacker", None), getattr(args, "target", None), "attack")
    elif command == "cast":
        caster, spell = getattr(args, "caster", None), str(getattr(args, "spell", "") or "")
        c = _cb(st).get(caster) or {}
        sp = next((v for k, v in (c.get("spells") or {}).items() if k.lower() == spell.lower()), None)
        if sp and sp.get("type") in ("attack", "save", "auto") and (sp.get("damage") or sp.get("conditions_on_fail") or sp.get("darts")):
            for t in [x for x in (getattr(args, "targets", None) or "").split(",") if x]:
                add(caster, t, "spell", lethal=bool(sp.get("damage") or sp.get("darts")), src=f"cast {spell}")
    elif command == "save-effect":
        if getattr(args, "damage", None) or getattr(args, "condition", None):
            src = str(getattr(args, "source", "") or "")
            actor = src.split(":")[0] if ":" in src else None
            for t in [x for x in (getattr(args, "targets", None) or "").split(",") if x]:
                if actor:
                    add(actor, t, "spell", lethal=bool(getattr(args, "damage", None)), src="save-effect")
    elif command == "use-move":
        actor, target, mv = getattr(args, "actor", None), getattr(args, "target", None), str(getattr(args, "move", "") or "")
        hit = any(isinstance(f, dict) and f.get("type") == "attack" for f in raw_facts or [])
        if target and (hit or HOSTILE_MOVE_WORDS.search(mv) or getattr(args, "harm", False) or getattr(args, "stun", False)):
            add(actor, target, "attack" if hit else "grapple", lethal=not NONLETHAL_WORDS.search(mv))
    elif command in ("security", "check"):                                # FB-135: a security outcome of ATTACK, or a failed talk that ends in an attack, is a seen hostile act by the witness
        for f in raw_facts or []:
            if isinstance(f, dict) and f.get("type") in ("security_dm_only", "security_response_dm_only") and f.get("combat_trigger") and f.get("witness") and f.get("pc"):
                n0 = len(out)
                add(f["witness"], f["pc"], "attack", lethal=True, src="security")
                if len(out) > n0:
                    out[-1]["seen"] = True
    elif command == "npc-act":                                            # FB-135: an NPC that decides to ATTACK a named target opens combat on its own
        tgt = getattr(args, "target", None)
        for f in raw_facts or []:
            if tgt and isinstance(f, dict) and f.get("type") == "NPC_DECISION" and f.get("decision") == "attack":
                add(f["target"], tgt, "attack", lethal=True, src="npc-act")
    elif command == "hostile":
        kind = getattr(args, "kind", "other")
        add(getattr(args, "actor", None), getattr(args, "target", None), kind, lethal=getattr(args, "lethal", False) or (kind in ("attack", "spell") and not nonlethal_flag), src="declared")
    for a in out:
        a["perceived"] = perceivable(st, a["actor"], a["target"], a["seen"], a["unseen"])
    return out


def evaluate(marker, acts, t, window):
    """Fold new acts into the marker; return (verdict, reason).  verdict: None | 'noted' | 'trigger'."""
    verdict, reason = None, ""
    fresh = [a for a in marker["acts"] if t is None or a.get("t") is None or t - a["t"] <= window]
    marker["acts"] = fresh
    for a in acts:
        prior = [p for p in marker["acts"] if {p["actor"], p["target"]} & {a["actor"], a["target"]}]
        a["t"] = t
        if a["perceived"]:
            verdict, reason = "trigger", ("perceived " + ("LETHAL " if a["lethal"] else "non-lethal ") + a["kind"] + f" ({a['actor']} -> {a['target']})")
        elif prior:
            p = prior[-1]
            back = {p["actor"]} & {a["target"]} or {p["target"]} & {a["actor"]}
            verdict, reason = "trigger", f"second hostile act within {window}s ({'back-and-forth' if back else 'same participants'}): {p['actor']} -> {p['target']}, then {a['actor']} -> {a['target']}"
        elif verdict != "trigger":
            verdict = "noted"
        marker["acts"].append(a)
        if verdict == "trigger":
            break
    return verdict, reason


# ---------------------------------------------------------------- encounter creation (no dice)
def start_combat(ctx, marker, reason):
    """Reuse or create the encounter and seat the known participants.  Returns the notice dict.  NEVER rolls initiative."""
    import state as S, creatures as CR
    notice = {}
    with ctx.store.mutate() as st:
        g = _g(st)
        enc = st.get("encounter")
        if enc and enc.get("active"):
            return None
        a0 = marker["acts"][-1]
        if not enc or enc.get("status") == "ended":
            keep = {k: v for k, v in (enc or {}).get("combatants", {}).items() if v.get("side") == "party"}
            enc = st["encounter"] = S.new_encounter(f"Triggered: {a0['actor']} vs {a0['target']}")
            enc["footprints"] = True
            enc["combatants"].update(keep)
            created = True
        else:
            created = False
        store = CR.CreatureStore()
        seated, missing = [], []
        wanted = list(g.get("party") or [])
        for a in marker["acts"]:
            wanted += [a["actor"], a["target"]]
        for cid in dict.fromkeys(wanted):
            if cid in enc["combatants"]:
                continue
            try:
                if not store.exists(cid):
                    missing.append(cid); continue
                cr = store.get(cid)
                if cr.d["stats"] is None:
                    import npc as NP
                    cr, _ = NP.hydrate(store, cid)
                c = cr.to_combatant(enc)
                c["id"] = cid
                enc["combatants"][cid] = c
                seated.append(cid)
            except Exception:
                missing.append(cid)
        if g.get("t") is not None:
            enc["trigger"] = {"reason": reason, "at_t": g.get("t"), "acts": [dict(x) for x in marker["acts"]]}
        else:
            enc["trigger"] = {"reason": reason, "acts": [dict(x) for x in marker["acts"]]}
        party = [k for k, v in enc["combatants"].items() if v.get("side") == "party"]
        others = [k for k, v in enc["combatants"].items() if v.get("side") != "party"]
        notice = {"encounter": enc["name"], "created": created, "party": party, "others": others, "seated_now": seated, "unseated": missing, "reason": reason}
    return notice


def notice_text(n):
    s = (f"COMBAT TRIGGERED: {n['reason']}. Encounter '{n['encounter']}' {'created' if n['created'] else 'reused'}; party {', '.join(n['party']) or 'none'}"
         f"{'; foes/others ' + ', '.join(n['others']) if n['others'] else ''}.")
    if n["unseated"]:
        s += f" NOT SEATED (unknown creature, add by hand): {', '.join(n['unseated'])}."
    s += " NEXT: `add-combatant` for every other creature that can act (crew, bystanders, foes), then `initiative` (no dice were rolled by this trigger), then play rounds; stop narrating this as out-of-combat beats."
    return s


# ---------------------------------------------------------------- hook (cli.emit)
def on_emit(ctx, command, raw_facts, out):
    """Attach `combat_trigger` / strip bullets to the command output.  Inert when disabled, in combat, or the command is not hostile.  Never raises."""
    try:
        if command not in ("resolve-attack", "cast", "save-effect", "use-move", "hostile", "security", "check", "npc-act") or not enabled() or not out.get("ok", True):
            return
        st = ctx.store.load()                      # the saved state: includes this command's charged time
        acts = acts_from_command(st, command, ctx.args, raw_facts)
        if not acts:
            return
        enc = st.get("encounter") or {}
        if enc.get("standoff"):                                         # FB-51 addendum: a held standoff breaks on any further hostile act
            with ctx.store.mutate() as st2:
                e2 = st2["encounter"]
                e2["standoff"] = False
                for c in e2["combatants"].values():
                    c.pop("stand_down", None)
            txt = "COMBAT RESUMES: " + f"{acts[-1]['actor']} -> {acts[-1]['target']} broke the standoff. Stood-down enemies fight again; continue in initiative."
            out.setdefault("needs_ruling", []).append({"type": "NEEDS_DM_RULING", "topic": "COMBAT TRIGGERED", "detail": txt, "blocking": True})
            out.setdefault("engine_strip", []).insert(0, txt)
            out["combat_trigger"] = {"state": "resumed", "notice": txt}
            return
        if in_combat(st):
            return
        if enc.get("trigger") and enc.get("status") != "ended":
            bullet = "COMBAT PENDING: a hostile act was just made; combat was already triggered earlier. Add combatants and run `initiative`."
            out.setdefault("engine_strip", []).append(bullet)
            out["combat_trigger"] = {"state": "pending_initiative", "notice": bullet}
            return
        marker = load(ctx.store)
        verdict, reason = evaluate(marker, acts, now_t(st), window_s())
        if verdict == "trigger":
            n = start_combat(ctx, marker, reason)
            marker["acts"] = []
            save(ctx.store, marker)
            if n:
                txt = notice_text(n)
                out.setdefault("needs_ruling", []).append({"type": "NEEDS_DM_RULING", "topic": "COMBAT TRIGGERED", "detail": txt, "blocking": True})
                out.setdefault("engine_strip", []).insert(0, "COMBAT TRIGGERED: " + reason)
                out["combat_trigger"] = {"state": "triggered", **n, "notice": txt}
        elif verdict == "noted":
            save(ctx.store, marker)
            a = acts[-1]
            bullet = (f"hostile intent noted ({a['kind']}: {a['actor']} -> {a['target']}, {'lethal' if a['lethal'] else 'non-lethal'}, unperceived); "
                      f"a second act within {window_s()}s or one an enemy can see triggers combat")
            out.setdefault("engine_strip", []).append(bullet)
            out["combat_trigger"] = {"state": "noted", "notice": bullet, "acts": len(marker["acts"])}
    except Exception as e:
        out["combat_trigger_error"] = f"{type(e).__name__}: {e}"[:160]


def on_emit_morale(ctx, command, raw_facts, out):
    """FB-51 addendum: surface DE-ESCALATION ATTEMPT facts and proactively note enemies at a morale break point (once per reason). Never raises."""
    try:
        for f in raw_facts or []:
            if isinstance(f, dict) and f.get("type") == "DE_ESCALATION" and f.get("strip"):
                out.setdefault("engine_strip", []).append(f["strip"])
        if command not in ("enemy-turn", "end-turn", "resolve-attack", "cast", "use-move", "save-effect", "apply-damage", "heal", "deescalate") or not enabled():
            return
        st = ctx.store.load()
        enc = st.get("encounter") or {}
        if not (enc.get("active") and enc.get("order")):
            return
        marker = load(ctx.store)
        mn = marker.setdefault("morale_noted", {})
        if mn.get("_enc") != enc.get("name"):
            mn.clear(); mn["_enc"] = enc.get("name")
        import deescalate
        noted = {k: v for k, v in mn.items() if k != "_enc"}
        hits = deescalate.morale_breaks(st, noted)
        if not hits:
            return
        mn.update(noted)
        save(ctx.store, marker)
        notes = [f"{nm} is at a morale break point ({why}); a parley, surrender demand or bluff would land well now" for _, nm, why in hits]
        out.setdefault("engine_strip", []).extend("MORALE BREAK: " + n for n in notes)
        out["morale_break"] = [{"id": i, "why": w} for i, _, w in hits]
    except Exception as e:
        out["morale_break_error"] = f"{type(e).__name__}: {e}"[:160]


def status(store):
    m = load(store)
    return {"enabled": enabled(), "window_s": window_s(), "acts": m["acts"]}
