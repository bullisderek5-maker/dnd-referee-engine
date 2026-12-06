#!/usr/bin/env python3.11
"""cli.py: the ONE entry point the narrator uses. Every command prints JSON: {ok, command, summary, facts, needs_ruling, ...}.

Narrator-safe by default: enemy HP/AC, tactics tables, AI reasoning, pack secrets and DM notes are REMOVED unless --dm is passed
(only the DM/the co-DM-as-DM-observer or a debugging session should use --dm; players never see it). All randomness is in dice.py.

    python3.11 engine/cli.py <command> [args]        (run `cli.py --help` for the list)
"""
import argparse, json, os, sys, re, glob

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dice, grid, monsters, state as S, rules as R, ai as AI, pack as P, packgen, mood as MD
import display, beats, settings, timecost, eventlog
import features as F
import boardfeat as BF

SCHEMA_VERSION = 1


# ------------------------------------------------------------------ plumbing
class Ctx:
    def __init__(self, args):
        self.args = args
        self.store = S.Store()
        seed = args.seed if args.seed is not None else (int(os.environ["DND_ENGINE_SEED"]) if os.environ.get("DND_ENGINE_SEED") else None)
        self.roller = dice.Roller(seed=seed)

    def setup(self, st):
        self.st = st
        self.rules = R.Rules(st, self.roller)
        self.ai = AI.AI(self.rules, self.roller)
        try:
            import npc
            self.rules.fallback = npc.make_fallback(self.rules)           # BUG-10: promoted NPCs stay addressable by id out of combat
        except Exception:
            pass
        return self


def csv_ints(s):
    return [int(x) for x in s.split(",")] if s else None


def parse_kv(s, cast=int):
    out = {}
    for part in (s or "").split(","):
        if part.strip():
            k, v = part.split("=")
            out[k.strip()] = cast(v)
    return out


DM_KEYS = ("dm_note", "dc_dm_only", "success_dm_only", "effect_dm_only", "spawn_encounter", "dm_only", "ai_reasoning", "forecast_dm_only", "dm_only_fields")
# per fact type: the only fields the narrator may see for these (everything else is DM-only)
PUBLIC_FIELDS = {"noise": ["type"], "ALERT_THRESHOLD": ["type", "player_cue"], "alert_level": [], "spotted": ["type"], "wander": ["type", "player_cue"],
                 "wander_check": [], "PLAN_AHEAD": [], "group_stealth": ["type", "area", "group_success"], "parley": ["type", "faction", "tier", "outcome"],
                 "CLOCK_FULL": ["type", "player_cue"], "clock": [], "pack_status": ["type", "won", "lost", "objectives"], "spawned": [],
                 "mood_set": [], "mood_shift": []}


def redact_fact(f, enc, dm):
    if dm:
        return f
    if f.get("type") in PUBLIC_FIELDS:
        keep = PUBLIC_FIELDS[f["type"]]
        if not keep:
            return None
        f = {k: v for k, v in f.items() if k in keep}
    f = {k: v for k, v in f.items() if k not in DM_KEYS and not str(k).endswith("_dm_only")}
    cb = (enc or {}).get("combatants", {})
    t = cb.get(f.get("target") or "")
    if f.get("type") == "damage_applied" and t and t["side"] != "party":
        for k in ("hp_before", "hp_after", "temp_hp", "temp_absorbed"):
            f.pop(k, None)
        f["status"] = "dead" if t["dead"] else "down" if t["hp"] == 0 else "bloodied" if t["hp"] <= t["max_hp"] // 2 else "wounded"
    if f.get("type") == "attack" and t and t["side"] != "party":
        f.pop("target_ac", None)
    if f.get("type") == "initiative" and cb.get(f.get("who", ""), {}).get("hidden_form"):
        return None
    return f


def rulings(facts):
    return [f for f in facts if f.get("type") == "NEEDS_DM_RULING"]


STRIP_COMMANDS = {"turn", "read", "say", "search", "resolve-attack", "use-move", "cast", "enemy-turn", "end-turn", "move", "encounter-end", "save", "check", "rest", "advance-time",
                  "save-effect", "death-save", "heal", "initiative", "travel", "plan-next", "xp-award", "stabilize", "npc-act", "npc-join", "narrate-tag"}


HINT_COMMANDS = {"resolve-attack", "enemy-turn", "use-move", "cast", "save-effect"}


BOARD_AUTO_SKIP = {"board", "battle-board", "aoe", "roster", "status", "feature-show", "feature-cover", "feature-light", "feature-templates", "table-settings", "chronicle", "pack-show", "xp-status", "dice-mode", "sheet-mode", "sheet-hint", "rest-events", "xp-ledger"}


def _board_auto(ctx, command, out):
    """FB-33: when the table setting `board` is auto (or --board auto) re-render player_view / dm_view after a command that changed the state (event sequence moved).
    Never breaks a command; only the PLAYER paths are reported (the DM view stays in board/_dm_only)."""
    try:
        mode = getattr(ctx.args, "board", None) or settings.load().get("board", "off")
        import drivesync                                   # FB-39: per-campaign Google Drive board sync (player view only), default OFF
        dsync = drivesync.enabled()
        if command in BOARD_AUTO_SKIP and not (dsync and command in ("board", "battle-board")):
            return
        if mode != "auto" and not dsync:
            return
        st = ctx.store.load()
        enc = st.get("encounter")
        if not enc:
            return
        import boardrender
        g = (st.get("campaign") or {}).get("game") or {}
        sess_id = g.get("session") or "S001"
        mark = os.path.join(boardrender.board_dir(sess_id), ".auto_seq")
        seq = str(st.get("seq", 0))
        if os.path.exists(mark) and open(mark).read() == seq and command not in ("board", "battle-board"):
            return
        res = boardrender.write_board(state=st, session=sess_id)
        os.makedirs(os.path.dirname(mark), exist_ok=True)
        open(mark, "w").write(seq)
        out["board_auto"] = {"player_png": res["player_png"], "player_pdf": res["player_pdf"], "tokens": res["n_player_tokens"]}
        if dsync:
            out["board_auto"]["drive_sync"] = "pushing in background" if drivesync.push_background() else "not started"
    except (Exception, SystemExit) as e:          # boardrender.resolve_map exits when no map is loaded: the board is optional, never fatal
        if "no map found" in str(e):                # FB-39: no map set for this scene = nothing to draw; stay silent
            return
        out["board_auto_error"] = f"{type(e).__name__}: {e}"[:160]


def emit(ctx, command, res, extra=None, ok=None):
    enc = ctx.st.get("encounter") if hasattr(ctx, "st") else None
    raw_facts = list(res.get("facts", []))
    facts = [x for x in (redact_fact(f, enc, ctx.args.dm) for f in raw_facts) if x is not None]
    try:                                    # v2.1: a stored plan is cancelled when the world acts (enemy turn, new combat, scene change)
        itr = beats.interrupt_from_cli(ctx.store, command, raw_facts)
        if itr:
            facts.append(itr); raw_facts.append(itr)
    except Exception:
        pass
    out = {"ok": res.get("ok", True) if ok is None else ok, "command": command, "summary": res.get("summary", ""),
           "facts": facts, "needs_ruling": rulings(facts)}
    if extra:
        out.update(extra)
    try:                                    # FB-62: Campaign Day on every output; DAY_ROLL facts are announced
        import campday
        campday.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # FB-122: Mission Gravity counts beats and proposes pressure (DM-only; inert unless the campaign enables it)
        import gravity
        gravity.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # FB-135: OPEN LOOPS (a quest window closing, crew owed pay, a promise unpaid, a jailed PC) are pulled into the feed on world-clock time
        import surface
        surface.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # FB-47: tagged actions accrue to the rest-XP ledger (demo_harbor only; inert elsewhere, never raises)
        import xpledger
        xpledger.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # FB-139: Pursuit XP (opt-in; inert unless pursuit_xp.enabled): practice marks, quest/encounter/rest/crew triggers, the 'Today you earned' line
        import pursuit_xp
        pursuit_xp.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # FB-50: reactive companions observe checks and offer 0-2 DM-only interjection lines (demo_harbor only; inert unless reactive.json exists)
        import reactive
        reactive.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # FB-56: affinity voice-due PEEK (read-only; inert unless affinity.json exists in demo_harbor); runs after reactive so it can skip who reactive voiced
        import affinity
        affinity.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # FB-163: party banter PEEK (DM-only `banter` key; no dice; inert unless reactive is on in the scope); runs after reactive so a voiced line resets its clock
        import banter
        banter.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # FB-82: witnessed-skill resonance after a `check` (no-op unless demo_harbor AND affinity.json exists)
        import resonance
        resonance.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # FB-88: a knowledge-skill check gets a DM-only hint to use `knowledge ask` (never improvise lore); read-only, never raises
        import knowledge as _KN
        _KN.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # Phase 3 (2026-12-05): DM-only `phase3_dm_only` packet (owed fortune, envelopes due, contract watch, planar status); table setting phase3_seams=off silences it
        import phase3_hooks
        phase3_hooks.on_emit(ctx, command, raw_facts, out)
    except Exception:
        pass
    try:                                    # FB-60: away >= threshold in REAL time -> prominent rebuild line (clears with `resume-brief ack`)
        _rf = getattr(ctx, "resume_flag", None)
        if _rf and command not in ("resume-brief", "table-settings"):
            import resumegap
            out["scene_rebuild_required"] = resumegap.banner(_rf)
            if command == "activate":
                out["resume_brief_dm_only"] = resumegap.brief()[0]
            out["summary"] = "*** " + resumegap.banner(_rf) + " ***  " + str(out.get("summary", ""))
    except Exception:
        pass
    if ctx.args.dm and res.get("dm"):
        out["dm"] = res["dm"]
    level = settings.display_level(getattr(ctx.args, "display", None))
    if command in STRIP_COMMANDS and level != "off":
        try:
            cbs = (ctx.st.get("encounter") or {}).get("combatants", {}) if hasattr(ctx, "st") else {}
            bullets = display.strip(command, raw_facts, level, cbs, res.get("summary", "") if command not in ("enemy-turn",) else "")
            try:                                                           # FB-27: the dice mode rides on the lite strip
                import dicemode
                lab = dicemode.label((ctx.st.get("campaign") or {}).get("game") or {}) if hasattr(ctx, "st") else None
                if bullets and lab:
                    bullets = list(bullets) + [f"[dice: {lab}]"]
            except Exception:
                pass
            try:                                                           # FB-75: no-sheet mode: the one-line tracker for the active player character (inert when everyone is in sheet mode)
                import sheetmode
                _sg = (ctx.st.get("campaign") or {}).get("game") or {} if hasattr(ctx, "st") else {}
                _sl = sheetmode.label(_sg)
                if _sl and bullets:
                    out["sheet_mode"] = _sl
                    _tr = sheetmode.strip_tracker(ctx.st)
                    if _tr:
                        bullets = list(bullets) + ["sheet: " + _tr]
            except Exception:
                pass
            try:                                                           # FB-57: combat-roster line (who is player / engine / camp); inert outside demo_harbor
                import party as _PT
                if command in ("enemy-turn", "end-turn", "initiative") and _PT.gated():
                    _pst = _PT.load(create=False)
                    if _pst:
                        bullets = list(bullets or []) + [_PT.roster_line(_pst, ctx.st.get("encounter") if hasattr(ctx, "st") else None)]
            except Exception:
                pass
            try:                                                           # FB-58: party_hp line (current/max HP of the boarding party, leader first); inert outside demo_harbor
                import party as _PH, statusline as _SL0
                if _PH.gated() and not _SL0.members():
                    _hst = _PH.load(create=False)
                    if _hst:
                        _hl = _PH.hp_line(_hst, ctx.st.get("encounter") if hasattr(ctx, "st") else None)
                        out["party_hp"] = _hl
                        bullets = list(bullets or []) + ["party_hp: " + _hl]
            except Exception:
                pass
            try:                                                           # FB-131: same line for campaigns without the party module (cfg status_board)
                if "party_hp" not in out:
                    import statusline as _SL
                    _hl = _SL.hp_line(ctx.st if hasattr(ctx, "st") else None)
                    if _hl:
                        out["party_hp"] = _hl
                        bullets = list(bullets or []) + ["party_hp: " + _hl]
            except Exception:
                pass
            try:                                                           # FB-82: bond stamp (table setting bond_strip, default off; only MET main companions)
                import resonance as _RS
                _bl = _RS.strip_line()
                if _bl:
                    out["bond_strip"] = _bl
                    bullets = list(bullets or []) + [_bl]
            except Exception:
                pass
            if bullets and not getattr(ctx.args, "dm", False):          # FB-152: the player-facing strip never hints at a pending scheduled event or introduction
                try:
                    _g = ((ctx.st or {}).get("campaign") or {}).get("game") or {} if hasattr(ctx, "st") else {}
                    _ids = [str(e.get("id")).lower() for e in (_g.get("schedule") or []) if not e.get("fired") and e.get("id")]
                    _bad = ("next due", "scheduled", "companion introduction", "introduction at", "intro at")
                    bullets = [b for b in bullets if not (isinstance(b, str) and (any(w in b.lower() for w in _bad) or any(i in b.lower() for i in _ids)))]
                except Exception:
                    pass
            if bullets:
                out["engine_strip"] = bullets
                try:
                    ctx.store.events().log("TRANSCRIPT", data={"strip": bullets, "src": command, "by": "engine"})
                except Exception:
                    pass
        except Exception as e:                 # the strip must never break a command
            out["engine_strip_error"] = str(e)
    try:                                    # FB-51: hostile acts outside initiative set a marker / trigger combat (table setting combat_trigger, default on)
        import hostile
        hostile.on_emit(ctx, command, raw_facts, out)
        hostile.on_emit_morale(ctx, command, raw_facts, out)
    except Exception:
        pass
    if command in HINT_COMMANDS and enc and enc.get("active"):
        try:                                                               # FB-22: what the characters would notice, for the narrator to weave in
            import looks
            hh = looks.narration_hints(enc, raw_facts, dm=ctx.args.dm)
            if hh:
                out["facts"].append({"type": "NARRATION_HINTS", "hints": hh, "rule": "weave into the attack narration; never list in chat"})
        except Exception as e:
            out["narration_hints_error"] = str(e)
    out = display.strip_menus(out, getattr(ctx.args, "show_moves", False))
    _board_auto(ctx, command, out)
    if ctx.args.pretty:
        print(out["summary"])
        for f in out["needs_ruling"]:
            print("  !! NEEDS_DM_RULING:", f["topic"], "-", f["detail"])
        for b in out.get("engine_strip", []):
            print("  -", b)
    else:
        print(json.dumps(out, ensure_ascii=False, indent=None if ctx.args.compact else 1, default=str))
    return 0 if out["ok"] else 1


def view_combatant(c, dm=False, rules=None):
    base = {"id": c["id"], "name": c["name"], "pos": c["pos"], "conditions": sorted(c["conditions"]), "dead": c["dead"]}
    if c["side"] == "party" or dm:
        if c.get("wild_shape_active"):
            base["wild_shape"] = c["wild_shape_active"].get("form")
        base.update(hp=c["hp"], max_hp=c["max_hp"], temp_hp=c["temp_hp"], ac=c["ac"], side=c["side"], class_=c.get("class"),
                    death_saves=c["death_saves"] if c["hp"] == 0 else None, stable=c["stable"] if c["hp"] == 0 else None,
                    slots=c.get("slots"), resources=c.get("uses") or None, concentrating=c.get("concentrating"), initiative=c.get("initiative"))
        if dm:
            base.update(kind=c["kind"], monster_key=c.get("monster_key"), profile=c.get("profile"), hidden_form=c.get("hidden_form"),
                        fled=c["fled"], surrendered=c.get("surrendered"), is_leader=c.get("is_leader"), unaware=c.get("unaware"))
    else:
        base["state"] = "dead" if c["dead"] else "down" if c["hp"] == 0 else "bloodied" if c["hp"] <= c["max_hp"] // 2 else ("wounded" if c["hp"] < c["max_hp"] else "unhurt")
        base["fled"] = c["fled"]
        if c.get("surrendered"): base["surrendered"] = True
    return base


def _timed_for_status(st, dm):
    """FB-76: timed effects (Mage Armor, Speak with Animals, a Wild Shape form ...) with time left on the world clock; check these before telling a player their AC or abilities."""
    try:
        import statusfx
        return statusfx.timed_view(st, dm), statusfx.timed_lines(st, dm)
    except Exception:
        return [], []


def status_view(ctx, dm):
    enc = ctx.st.get("encounter")
    tv, tl = _timed_for_status(ctx.st, dm)
    if not enc:
        return {"summary": "no active encounter" + ("\nActive effects: " + "; ".join(tl) if tl else ""), "facts": [], "party": [v for v in ctx.st.get("party", {})], "timed_effects": tv}
    cur = ctx.rules.current()
    cb = enc["combatants"].values()
    party = [view_combatant(c, dm) for c in cb if c["side"] == "party"]
    foes = [view_combatant(c, dm) for c in cb if c["side"] != "party" and (dm or (not c.get("hidden_form") and not c["fled"]))]
    order = [{"id": i, "name": enc["combatants"][i]["name"], "initiative": enc["combatants"][i]["initiative"]} for i in enc["order"]
             if dm or not enc["combatants"][i].get("hidden_form")]
    try:                                                                       # FB-57: initiative order shows who commands each party turn
        import party as _PT
        if _PT.gated() and _PT.exists():
            _PT.annotate_order(order, _PT.load(create=False), enc)
    except Exception:
        pass
    return {"summary": (f"{enc['name']}: round {enc['round']}, {cur['name'] if cur else '-'} to act" if enc["active"] else f"{enc['name']}: not started") + ("\nActive effects: " + "; ".join(tl) if tl else ""),
            "facts": [], "round": enc["round"], "current": cur["id"] if cur else None, "order": order, "party": party, "enemies": foes,
            "status": ctx.rules.encounter_status() if enc["order"] else None, "timed_effects": tv}


# ------------------------------------------------------------------ commands
def cmd_init(ctx, a):
    with ctx.store.mutate() as st:
        st.clear(); st.update(S.new_state(a.name))
        ctx.setup(st)
    return emit(ctx, "init", {"summary": f"new campaign state '{a.name}' (previous state is in backups/, `undo-last` restores it)"})


def cmd_hostile(ctx, a):
    """FB-51: declare a hostile act the engine cannot see by itself (a boarding, a shove overboard), inspect or clear the hostile-intent marker."""
    import hostile
    if a.action == "status":
        return emit(ctx, "hostile", {"summary": "hostile-intent marker", "facts": []}, {"hostile": hostile.status(ctx.store)})
    if a.action == "clear":
        hostile.save(ctx.store, {"acts": []})
        return emit(ctx, "hostile", {"summary": "hostile-intent marker cleared", "facts": []}, {"hostile": hostile.status(ctx.store)})
    if not (a.actor and a.target):
        raise R.RulesError("hostile declare needs <actor> <target>")
    ctx.setup(ctx.store.load())
    sub = _record_subdual_intent(ctx, a)
    if not hostile.enabled():
        return emit(ctx, "hostile", {"summary": "combat_trigger is OFF (table setting); nothing recorded" + (f"; {sub['note']}" if sub else ""), "facts": [sub] if sub else []})
    return emit(ctx, "hostile", {"summary": f"hostile act declared: {a.actor} -> {a.target} ({a.kind})" + (f"; {sub['note']}" if sub else ""), "facts": [sub] if sub else []})


def _record_subdual_intent(ctx, a):
    """FB-164: `hostile declare <actor> <target> --kind subdual` or `--nonlethal` stores the actor's SUBDUAL INTENT in the current encounter: their melee attacks
    knock out instead of killing (2024 PHB) until the encounter ends or they declare `--lethal`.  -> fact or None (no encounter)."""
    want = (a.kind == "subdual" or getattr(a, "nonlethal", False)) and not getattr(a, "lethal", False)
    if not (want or getattr(a, "lethal", False)):
        return None
    with ctx.store.mutate() as st:
        enc = st.get("encounter")
        if not enc or enc.get("status") == "ended":
            return {"type": "SUBDUAL_INTENT_NOT_STORED", "who": a.actor, "note": "no open encounter: create it first, then declare (or pass --nonlethal on each attack)"}
        cid = a.actor
        try:
            cid = R.Rules(st, ctx.roller).c(a.actor)["id"]
        except Exception:
            pass
        sub = enc.setdefault("subdual", {})
        if want:
            sub[cid] = True
        else:
            sub.pop(cid, None)
    return {"type": "SUBDUAL_INTENT", "who": cid, "on": bool(want),
            "note": (f"{cid}: melee attacks this encounter knock out instead of killing (--lethal on an attack overrides)" if want else f"{cid}: subdual intent cleared, attacks are lethal")}


def _norm_name(x):
    return re.sub(r"[^a-z0-9]+", " ", str(x or "").lower()).strip()


def _offstage_ids(st):
    """FB-164 (all campaigns): ids / names of companions who are NOT physically present: party-module members at camp (any scope that enables `party`)
    and tamed beasts that are away.  Soft: never raises."""
    out = set()
    try:
        import party as PT
        if PT.gated():
            pst = PT.load(create=False)
            if pst:
                for i in PT.camp_ids(pst):
                    m = pst["members"][i]
                    out |= {i, m.get("sys_id") or i, _norm_name(m.get("name"))}
    except Exception:
        pass
    try:
        for bid, b in (((st.get("campaign") or {}).get("game") or {}).get("beasts") or {}).items():
            if b.get("away") or b.get("released"):
                out |= {bid, _norm_name(b.get("name"))}
    except Exception:
        pass
    out.discard("")
    return out


def _keep_party_filter(st, combatants, only=None, exclude=None):
    """FB-164: which party-side combatants `new-encounter --keep-party` carries over.  Never: dead, fled (left the last fight), flagged absent,
    at camp / away (party module, beasts).  --only id,... keeps just those; --exclude id,... drops those.  -> (kept, dropped [{id, why}])."""
    off = _offstage_ids(st)
    only_ = {x.strip().lower() for x in (only or "").split(",") if x.strip()}
    excl_ = {x.strip().lower() for x in (exclude or "").split(",") if x.strip()}

    def match(k, v, keys):
        return bool(keys & {k.lower(), _norm_name(v.get("name")), str(v.get("creature_id") or "").lower(), _norm_name(v.get("name")).split(" ")[0]})
    kept, dropped = {}, []
    for k, v in combatants.items():
        if v.get("side") != "party":
            continue
        # FB-171: a party-side `fled` flag is a transient combat-retreat from the LAST fight, not a reason
        # to drop a companion from the NEW scene. The party regroups between
        # encounters; only `absent` (explicitly left) or `at camp / away` keeps them out. add-combatant
        # already clears a stale fled flag on re-add (see _duplicate_of); keep-party now does the same.
        why = ("dead" if v.get("dead") else "flagged absent" if v.get("absent")
               else "at camp / away" if (k in off or _norm_name(v.get("name")) in off or str(v.get("creature_id") or "") in off) else None)
        if not why and only_ and not match(k, v, only_):
            why = "not in --only"
        if not why and excl_ and match(k, v, excl_):
            why = "--exclude"
        if why:
            dropped.append({"id": k, "name": v.get("name"), "why": why})
        else:
            if v.get("fled"):
                v["fled"] = False       # FB-171: clear the stale retreat flag so the kept member is present on the board
            kept[k] = v
    return kept, dropped


def cmd_new_encounter(ctx, a):
    with ctx.store.mutate() as st:
        ctx.setup(st)
        dropped = []
        if a.keep_party:
            keep_party, dropped = _keep_party_filter(st, (st.get("encounter") or {}).get("combatants", {}), getattr(a, "only", None), getattr(a, "exclude", None))
        else:
            keep_party = {}
        st["encounter"] = S.new_encounter(a.name, a.diagonal, a.lighting)
        if getattr(a, "footprints", False):
            st["encounter"]["footprints"] = True
        st["encounter"]["combatants"].update(keep_party)
        loaded_map = None
        if st["campaign"].get("pack") and getattr(a, "pack_map", False):                 # FB-76: the board starts EMPTY; a pack map (and its walls) loads only when asked for
            P.apply_map(st["encounter"], P.load(st["campaign"]["pack"]["id"]))
            loaded_map = st["campaign"]["pack"]["id"]
            if a.lighting != "bright":
                st["encounter"]["lighting"] = a.lighting
    return emit(ctx, "new-encounter", {"facts": [{"type": "KEEP_PARTY_DROPPED", "dropped": dropped, "note": "not carried into this fight; add-combatant them if they are really here"}] if dropped else [],
                                       "summary": f"encounter '{a.name}' created ({len(keep_party)} party members kept" + (f": {', '.join(v['name'] for v in keep_party.values())}; left out: " + ", ".join(f"{d['name']} ({d['why']})" for d in dropped) if dropped else "") + "); board: " + (f"pack map '{loaded_map}' loaded" if loaded_map else "empty (no terrain; add walls with board-set / `new-encounter --pack-map` to load the campaign pack's map)")})


def _duplicate_of(enc, c):
    """FB-164: an existing (not dead) combatant that is the same character as the new record c: same creature record, same PC file, or same name."""
    nm = _norm_name(c.get("name"))
    for k, v in enc["combatants"].items():
        if v is c or v.get("dead"):
            continue
        if (c.get("creature_id") and v.get("creature_id") == c["creature_id"]) or (c.get("source_file") and v.get("source_file") == c.get("source_file")) \
                or (nm and _norm_name(v.get("name")) == nm) or (c.get("creature_id") and k == c["creature_id"]):
            return v
    return None


def cmd_add_combatant(ctx, a):
    with ctx.store.mutate() as st:
        ctx.setup(st)
        enc = ctx.rules.enc
        made = []
        facts = []
        dup_facts = []

        def _put(c, named=True):
            """Insert c unless the same character is already here (FB-164).  A same-character combatant that fled / is absent REJOINS instead."""
            dup = _duplicate_of(enc, c) if (named and not getattr(a, "allow_duplicate", False)) else None
            if dup is None:
                enc["combatants"][c["id"]] = c
                made.append(c["id"])
                return
            if dup.get("fled") or dup.get("absent"):
                dup["fled"] = False; dup.pop("absent", None)
                dup_facts.append({"type": "REJOINED", "who": dup["id"], "name": dup["name"], "note": "already on the roster (fled / absent): back in this fight, no duplicate made"})
                if enc.get("initiative_done") and dup["id"] not in enc["order"]:
                    made.append(dup["id"])
                return
            dup_facts.append({"type": "DUPLICATE_COMBATANT", "existing": dup["id"], "name": dup["name"],
                              "note": f"{dup['name']} is already in this encounter as '{dup['id']}': not added (use --allow-duplicate for a real twin)"})
        if a.creature:
            import creatures as CR
            cr = CR.CreatureStore().get(a.creature)
            if cr.d["stats"] is None:
                import npc as NP
                cr, _ = NP.hydrate(CR.CreatureStore(), a.creature)
            c = cr.to_combatant(enc, pos=a.pos, side=a.side if a.side != "enemy" or cr.role != "pc" else None)
            if a.mood_fixed:
                c["mood_spec"] = {"fixed": a.mood_fixed.upper()}
            _put(c)
        elif a.pc_test or a.pc_file:
            path = a.pc_file or os.path.join(HERE, "pcs", f"test_{a.pc_test}.json")
            d = S.load_pc_file(path)
            c = S.make_pc_from_json(enc, d, pos=a.pos, level=a.level)
            _put(c)
        elif a.monster:
            for i in range(a.count):
                c = S.make_monster(enc, a.monster, name=a.name if a.count == 1 else None, pos=a.pos if a.count == 1 else None, side=a.side,
                                   hp_mode=a.hp_mode, roller=ctx.roller, profile=a.profile)
                prof = ctx.ai.profile(c)
                if a.hidden or (prof.get("start_hidden") and not a.visible):
                    c["hidden_form"] = bool(prof.get("ambush"))
                if a.leader: c["is_leader"] = True
                _put(c, named=bool(a.name and a.count == 1))          # auto-numbered monsters (Bandit 1, 2 ...) are never duplicates
        elif a.manual:
            if not (a.name and a.ac and a.hp):
                raise R.RulesError("manual PC needs --name --ac --hp (and ideally --class --level --abilities --attack)")
            c = S.make_pc(enc, a.name, player=a.player, cls=a.cls, level=a.level or 3, ac=a.ac, hp=a.hp, abilities=parse_kv(a.abilities),
                          saves_prof=[x for x in (a.saves or "").split(",") if x], attacks=[S.parse_attack_spec(x) for x in a.attack or []], pos=a.pos,
                          side=a.side)
            _put(c)
        elif a.import_pdf:
            return emit(ctx, "add-combatant", {"summary": "draft parsed from sheet (NOT added): confirm with the player, then add with --manual", "facts": [],
                                               "draft": S.import_pc_from_pdf(a.import_pdf)})
        else:
            raise R.RulesError("choose one of --monster / --pc-test / --pc-file / --manual / --import-pdf")
        for cid in made:
            enc["combatants"][cid]["entered_round"] = enc["round"]
            try:
                import looks; looks.ensure(enc["combatants"][cid])          # FB-22: look drawn once at spawn
            except Exception:
                pass
        ctx.rules.log_event("add", ids=made)
        # mid-fight arrivals roll initiative immediately
        if enc["initiative_done"] and not a.no_initiative:
            for cid in made:
                c = enc["combatants"][cid]
                res = ctx.roller.d20(c["initiative_bonus"], who=cid, context="initiative (joins fight)")
                c["initiative"] = res["total"]; c["init_tiebreak"] = c["abilities"]["dex"]["score"] * 100
                cur = ctx.rules.current()
                enc["order"].append(cid)
                enc["order"].sort(key=lambda i: (-enc["combatants"][i]["initiative"], -enc["combatants"][i].get("init_tiebreak", 0)))
                if cur: enc["turn_index"] = enc["order"].index(cur["id"])
                facts.append({"type": "initiative", "who": cid, "total": c["initiative"]})
        _new = [i for i in made if not any(f.get("who") == i for f in dup_facts)]
        res = {"summary": (f"added {', '.join(_new)}" if _new else "nothing added") + "".join(" | " + (f"{f['name']} rejoins the fight" if f["type"] == "REJOINED" else f"{f['name']} is already here as {f['existing']}") for f in dup_facts),
               "facts": dup_facts + facts}
    return emit(ctx, "add-combatant", res, {"added": [i for i in made if not ctx.st["encounter"]["combatants"][i].get("hidden_form")] if not a.dm else made})


OUT_OF_COMBAT_SECONDS = {"cast": 6, "resolve-attack": 6, "save": 6, "save-effect": 6, "heal": 6, "death-save": 6, "stabilize": 6, "condition": 0, "apply-damage": 0, "temp-hp": 0, "place": 0, "check": None, "move": None}
FACT_LOGGED = {"resolve-attack", "cast", "save", "check", "save-effect", "death-save", "stabilize", "move", "apply-damage", "heal", "temp-hp", "condition", "end-turn", "enemy-turn", "initiative"}


def _session_for_time(ctx):
    import game
    return game.Session(attach=False, seed=ctx.args.seed, report=False)


def charge_beat_time(ctx, st, a, res):
    """v2.1 item M: no beat is free.  Fights are charged by ROUNDS (end-turn / enemy-turn / encounter-end); anything else done outside initiative costs time from data/time_costs.json."""
    try:
        if not timecost.active(st):
            pf = timecost.paused_fact(st)                                      # FB-151: never skip silently
            if pf and (a.cmd in OUT_OF_COMBAT_SECONDS or a.cmd in ("end-turn", "enemy-turn")):
                res.setdefault("facts", []); res["facts"] = list(res["facts"]) + [pf]
            return
        sess = _session_for_time(ctx)
        g = timecost.game_of(st)
        tfs = []
        enc = st.get("encounter") or {}
        if a.cmd in ("end-turn", "enemy-turn"):
            if enc.get("initiative_done"):
                tfs = sess.charge_rounds(st, g, max(0, enc.get("round", 1) - 1))
        elif not timecost.in_combat(st) and a.cmd in OUT_OF_COMBAT_SECONDS:
            secs = OUT_OF_COMBAT_SECONDS[a.cmd]
            if a.cmd == "move":
                cost = sum(f.get("cost_ft", 0) for f in res.get("facts", []) if f.get("type") == "moved")
                c_ = ctx.rules.c(a.id)
                secs = timecost.move_s(cost, ctx.rules.speed_of(c_)) if cost else 0
            elif a.cmd == "check":
                secs = timecost.table()["skills_s"]["default"]
            if secs:
                tfs = sess.charge(st, g, secs, f"{a.cmd} (out of combat)")
        if tfs:
            res["facts"] = list(res.get("facts", [])) + [tfs[0]] + [f for f in tfs[1:] if f["type"] in ("WANDER", "CLOCK_FULL", "WEATHER", "SCHEDULED_EVENT", "SUPPLY", "TOWN_EVENT", "weather_shift")]
    except Exception as e:                       # the clock must never break a command
        res.setdefault("facts", []).append({"type": "TIME_ERROR", "error": str(e), "dm_only": True})


def with_rules(fn):
    """Decorator: mutate=True commands run inside the store's snapshot+write."""
    def wrapper(ctx, a):
        with ctx.store.mutate() as st:
            ctx.setup(st)
            res = fn(ctx, a)
            charge_beat_time(ctx, st, a, res)
        if a.cmd in FACT_LOGGED:
            try:
                import game
                ctx.store.events().log("FACT", data={"cmd": a.cmd, "facts": game.redact_for_narrator([f for f in res.get("facts", []) if isinstance(f, dict) and not f.get("dm_only")])})
            except Exception:
                pass
        return emit(ctx, a.cmd, res)
    return wrapper


def read_only(fn):
    def wrapper(ctx, a):
        ctx.setup(ctx.store.load())
        res = fn(ctx, a)
        return emit(ctx, a.cmd, res, {k: v for k, v in res.items() if k not in ("ok", "summary", "facts", "dm")})
    return wrapper


@read_only
def cmd_roll(ctx, a):
    r = ctx.roller.roll(a.expr, who=a.who, context=a.context, crit=a.crit, adv="adv" if a.adv else "dis" if a.dis else None)
    return {"summary": f"{a.expr}: {r['total']}" + (f" (natural {r['natural']})" if r.get("natural") else ""), "facts": [], "roll": {k: r[k] for k in ("expr", "total", "natural", "d20_all", "log_seq") if k in r}}


@read_only
def cmd_player_roll(ctx, a):
    if a.expr.lower().replace(" ", "") in ("d%", "1d%", "d100", "1d100") and a.ones is not None:
        r = ctx.roller.percentile_pair(int(a.values), int(a.ones), who=a.who, context=a.context or "percentile")
        return {"summary": f"{a.who} rolled d% ({a.values} + {a.ones}): {r['total']} (player-reported)", "facts": [], "roll": {"expr": "d%", "total": r["total"], "source": "player", "log_seq": r.get("log_seq")}}
    vals = [int(x) for x in a.values.split(",")]
    r = ctx.roller.player_roll(a.expr, vals[0] if len(vals) == 1 and a.total else vals, who=a.who, context=a.context, crit=a.crit, adv="adv" if a.adv else "dis" if a.dis else None)
    if r.get("player_dice_ignored"):
        return {"summary": f"no-dice mode: {a.who}'s supplied dice were ignored; the engine rolled {a.expr}: {r['total']} (logged source=engine)", "facts": [{"type": "DICE_MODE_NOTE", "who": a.who, "mode": "engine"}],
                "roll": {k: r.get(k) for k in ("expr", "total", "natural", "source", "log_seq")}}
    return {"summary": f"{a.who} rolled {a.expr}: {r['total']} (player-reported, logged source={r['source']})", "facts": [],
            "roll": {k: r.get(k) for k in ("expr", "total", "natural", "source", "log_seq")}}


@read_only
def cmd_roll_request(ctx, a):
    import roll_request
    import dicemode
    g = (ctx.st.get("campaign") or {}).get("game") or {}                       # FB-27: no-dice mode prints no roll requests
    by_id = g.get("dice_mode_by_id") or {}
    if getattr(a, "actor", None):
        mode = dicemode.mode_in_game(g, a.actor, a.actor) or "player"
        return roll_request.build(a.item, sets=a.set, note=a.note, mode=mode)
    vals = set(by_id.values())
    if vals == {"engine"}:
        return roll_request.build(a.item, sets=a.set, note=a.note, mode="engine")
    if len(vals) > 1:
        return roll_request.build(a.item, sets=a.set, note=a.note, mode="mixed", dice_players=[k for k, v in by_id.items() if v == "player"], engine_chars=[k for k, v in by_id.items() if v == "engine"])
    return roll_request.build(a.item, sets=a.set, note=a.note)


@with_rules
def cmd_initiative(ctx, a):
    pr = parse_kv(a.player_rolls)
    res = ctx.rules.roll_initiative(group_enemies=a.group_enemies, player_rolls=pr)
    if not getattr(a, "no_mood", False):
        res["facts"] += MD.roll_encounter(ctx.rules, ctx.roller)          # opening MOOD for every enemy (logged rolls; DM-only facts)
    try:                                                                       # FB-135: rate the fight against the party's own budget before round 1
        import security as _SEC
        _en = [c_ for c_ in ctx.rules.enc["combatants"].values() if c_["side"] != "party" and c_.get("hp", {}).get("current", 1) != 0]
        _pa = [c_ for c_ in ctx.rules.enc["combatants"].values() if c_["side"] == "party"]
        _xp = 0
        for c_ in _en:
            try:
                _xp += int(((c_.get("stats") or {}).get("xp")) or (monsters.get(c_.get("monster_key") or c_["name"])["xp"]))
            except Exception:
                _xp += 25
        if _en and _pa:
            _lv = max(1, int(round(sum(int(c_.get("level") or 1) for c_ in _pa) / len(_pa))))
            _r = _SEC.rating(_xp, _lv, len(_pa))
            res["facts"] = list(res["facts"]) + [{"type": "encounter_rating_dm_only", "rating": _r, "enemy_xp": _xp, "enemies": len(_en), "party": len(_pa), "level": _lv}]
            res["summary"] = (res.get("summary", "") + f" | ENCOUNTER RATING (DM-only): {_r.upper()} ({_xp} XP vs level {_lv} x {len(_pa)})" + (" | dial it: fewer foes, minions, a parley or an escape" if _r == "deadly" else "")).strip(" |")
    except Exception:
        pass
    try:                                                                       # FB-143: encounter setup distance check (warning only)
        import combatflow as _CF
        _sd = _CF.setup_distance(ctx.rules)
        if _sd:
            res["facts"] = list(res["facts"]) + [_sd]; res["summary"] = (res.get("summary", "") + " | " + _sd["warning"]).strip(" |")
    except Exception:
        pass
    try:                                                                       # FB-57: first actor + who handles it
        import party as _PT
        _pst = _PT.combat_state()
        if _pst is not None:
            f = _PT.turn_control_fact(_pst, ctx.rules)
            if f:
                res["facts"] = list(res["facts"]) + [f]
    except Exception:
        pass
    return res


@with_rules
def cmd_place(ctx, a):
    c = ctx.rules.c(a.id)
    res = ctx.rules.place(c, a.pos)
    __import__("npc").sync_location(c)
    return res


@with_rules
def cmd_resolve_attack(ctx, a):
    enc_ = ctx.rules.enc
    if BF.feats(enc_):                                           # FB-33 hook 5: the target may be an object on the board (door, barrel, chandelier rope...)
        try:
            ctx.rules.c(a.target)
            is_creature = True
        except Exception:
            is_creature = False
        if not is_creature:
            att = ctx.rules.c(a.attacker)
            try:
                f_ = BF.find(enc_, a.target, near=att.get("pos"))
            except BF.FeatError:
                f_ = None
            if f_ is not None:
                bctx = BF.Ctx(enc_, ctx.roller, ctx.rules, dm=ctx.args.dm)
                try:
                    r_ = BF.attack_feature(bctx, att, f_, attack=a.attack, d20=csv_ints(a.d20), dmg=csv_ints(a.dmg), adv=a.adv, dis=a.dis)
                except BF.NeedsRoll as e:
                    return {"ok": True, "needs_roll": e.items, "facts": [], "summary": "A player roll is needed first; nothing has changed. Re-run resolve-attack with --d20 (and --dmg on a hit)."}
                BF.sync_terrain(enc_)
                return {"ok": bool(r_.get("ok", True)), "summary": " ".join(bctx.lines) or json.dumps(r_), "facts": bctx.facts + [{"type": "board_attack_result", **{k: v for k, v in r_.items() if k != "ok"}}]}
    return ctx.rules.resolve_attack(a.attacker, a.target, attack=a.attack, mode=a.mode, adv=a.adv, dis=a.dis, cover=a.cover, d20=csv_ints(a.d20),
                                    dmg_rolls=csv_ints(a.dmg), extra_damage=a.extra_damage, attack_bonus_extra=a.attack_bonus, ac_bonus=a.ac_bonus,
                                    ignore_range=a.ignore_range, apply=not a.no_apply, opportunity=a.opportunity, force_crit=a.force_crit, reason=a.reason,
                                    stun=bool(a.stun or "stun" in (a.option or "")), harm=bool(a.harm or "harm" in (a.option or "")), nonlethal=a.nonlethal,
                                    harm_dmg=csv_ints(a.harm_dmg), d20_reroll=int(a.d20_reroll) if a.d20_reroll else None, push=bool(a.push),
                                    lethal=bool(getattr(a, "lethal", False)))


@with_rules
def cmd_deflect_throw(ctx, a):
    return F.deflect_throw(ctx.rules, ctx.rules.c(a.monk), target=a.target, d20=csv_ints(a.d20), dmg=csv_ints(a.dmg))


@with_rules
def cmd_cast(ctx, a):
    res = ctx.rules.cast(a.caster, a.spell, targets=a.targets.split(",") if a.targets else [], slot=a.slot, d20=csv_ints(a.d20))
    _spellprep_count_cast(ctx, a, res)
    return res


def _spellprep_count_cast(ctx, a, res):
    """FB-162: count a shifter companion's casts for spell mastery automatically (DM-only; inert outside a random-wizard scope)."""
    try:
        import spellprep
        cfg = spellprep.load_cfg()
        if not cfg or str(a.caster).lower() != spellprep.caster_id(cfg) or not res.get("ok", True):
            return
        g = timecost.game_of(ctx.st); nm = spellprep.canonical(a.spell)
        try:
            import wildcast                                                   # FB-165: a LOST wild cast earns no mastery
            if not wildcast.credit_for_cast(g, nm):
                res.setdefault("facts", []).append({"type": "SPELLPREP_USE", "dm_only": True, "spell": nm, "counted": False, "why": "wild cast (lost the tug-of-war): no mastery credit"})
                return
        except ImportError:
            pass
        u = spellprep.use(g, nm)
        res.setdefault("facts", []).append({"type": "SPELLPREP_USE", "dm_only": True, **u})
    except Exception as e:
        res.setdefault("facts", []).append({"type": "SPELLPREP_ERROR", "dm_only": True, "error": str(e)})


@with_rules
def cmd_save(ctx, a):
    return ctx.rules.save(ctx.rules.c(a.target), a.ability, a.dc, adv=a.adv, dis=a.dis, d20=csv_ints(a.d20))


def _check_quirk(ctx, a, res, skill):
    """FB-18.1: a SUCCESS may carry a tiny quirk (two cheap logged draws).  Never changes the result."""
    import quirk
    try:
        f0 = next((f for f in res.get("facts", []) if f.get("type") == "check"), None)
        if not f0 or not skill or f0.get("success") is None:
            return res
        t = ctx.rules.c(a.target)
        strong = (t.get("abilities", {}).get("str", {}).get("mod", 0) >= quirk.tbl()["strong_mod"]) and skill in ("athletics", "intimidation")
        qf = quirk.maybe(ctx.roller, t["id"], skill, f0["success"], natural=f0.get("natural"), total=f0.get("total"), dc=f0.get("dc"), strong=strong, reckless=getattr(a, "reckless", False), careful=getattr(a, "careful", False),
                         disabled=getattr(a, "no_quirk", False))
        if qf:
            res["facts"] = list(res["facts"]) + [qf] + quirk.apply(qf, game=timecost.game_of(ctx.st), rules=ctx.rules, actor=t["id"], st=ctx.st)
            res["summary"] += " [" + qf["prov_dm_only"]["short"] + "]"
    except Exception as e:
        res.setdefault("facts", []).append({"type": "QUIRK_ERROR", "error": str(e), "dm_only": True})
    return res


def _persuasion_trait_dis(ctx, t, skill, a):
    """a companion trait (the DM 2026-11-02): a PC whose sheet carries `persuasion_disadvantage_vs` (e.g. "female") rolls Persuasion at Disadvantage against
    targets of that gender. Target = --vs <creature id> (gender read from its stored appearance) or --vs-gender <word> from the narrator. Persuasion only."""
    want = None
    try:
        import pc_records as P
        fn = P.PCS_JSON.get(t["id"]); import json as _j, os as _o
        if fn:
            want = _j.load(open(_o.path.join(HERE, "pcs", fn), encoding="utf8")).get("persuasion_disadvantage_vs")
    except Exception:
        want = None
    if not want or skill != "persuasion":
        return ()
    g = (getattr(a, "vs_gender", None) or "").lower()
    if not g and getattr(a, "vs", None):
        try:
            import creatures as CR
            ap = (CR.CreatureStore().get(a.vs).d.get("appearance") or {})
            g = str(ap.get("gender") or "").lower()
        except Exception:
            g = ""
    fem = {"female", "woman", "f", "girl", "feminine"}
    return ("trait: flamboyance vs " + want + " target (sheet persuasion_disadvantage_vs; the DM 2026-11-02)",) if want.lower() in fem and g in fem else ()


@with_rules
def cmd_check(ctx, a):
    import creatures
    try:
        import check_subject; check_subject.attach(ctx, a.target)       # A3: creatures/beasts/companions outside the encounter can be checked
    except Exception:
        pass
    t = ctx.rules.c(a.target)
    skill = (a.skill or "").lower().replace(" ", "_") or None
    ability = a.ability.lower().replace(" ", "_")
    if ability in creatures.SKILL_ABILITY:                 # `check sample_c perception --d20 14`: the 2nd word may be the skill itself
        skill = skill or ability
    if skill:
        if skill not in creatures.SKILL_ABILITY:
            return {"ok": False, "facts": [], "summary": f"unknown skill {skill!r}"}
        if ability in creatures.SKILL_ABILITY or ability == "skill":
            ability = creatures.SKILL_ABILITY[skill]
        xd = _persuasion_trait_dis(ctx, t, skill, a)
        import opposition as OP                                            # FB-135: checks aimed at a creature roll against ITS profile
        vs_any = getattr(a, "vs", None) or getattr(a, "vs_monster", None)
        if skill in OP.guarded_skills():
            if not vs_any:
                if a.dc is not None and skill in OP.refused_skills() and not getattr(a, "obstacle", None):
                    return {"ok": False, "facts": [], "summary": f"REFUSED: a typed DC ({a.dc}) on {skill}. Aim it at a creature (--vs <id[,id]> or --vs-monster <name>) so the engine rolls against its profile, "
                            "or pass --obstacle \"what it is\" if no creature is involved (a lock, a cliff)."}
            else:
                g = timecost.game_of(ctx.st)
                try:
                    comp = OP.compute(ctx, t["id"], skill, getattr(a, "vs", None), getattr(a, "vs_monster", None), getattr(a, "ask", None), getattr(a, "searching", False),
                                      getattr(a, "dc_mod", 0), getattr(a, "beast", None), g,
                                      extra={"dist": getattr(a, "dist", None), "light": getattr(a, "light", None), "cover": getattr(a, "cover", None), "still": getattr(a, "still", False)})
                except (KeyError, ValueError) as e:
                    return {"ok": False, "facts": [], "summary": f"REFUSED: {e}"}
                if comp["blocked"]:
                    return {"ok": False, "facts": [], "summary": "BLOCKED: " + comp["blocked"]}
                if comp.get("auto"):                                          # FB-135: nobody's bubble reaches the hider: stealth is automatic, no roll
                    if isinstance(g, dict):
                        g.setdefault("stealth", {})[t["id"]] = {"status": "hidden", "t": g.get("t"), "noticed_by": []}
                    return {"ok": True, "success": True, "facts": [{"type": "check", "who": t["id"], "skill": skill, "success": True, "auto_dm_only": True, "notes_dm_only": comp["notes"]}],
                            "summary": f"{t['name']} {skill}: AUTOMATIC (no observer in range) | " + "; ".join(comp["notes"])}
                tid = (a.vs or a.vs_monster).split(",")[0].strip()
                until = OP.lock_active(g, t["id"], tid, comp["rung"][1] if comp.get("rung") else None)
                if until:
                    return {"ok": False, "facts": [], "summary": f"LOCKED: {tid} will not entertain '{comp['rung'][1]}' again until the clock passes t={until} (a recent failure); try a smaller ask or wait"}
                res = ctx.rules.check(t, ability, dc=comp["dc"], skill_bonus=a.bonus, adv=a.adv, dis=a.dis, d20=csv_ints(a.d20), reason=a.reason or skill, skill=skill, use_sheet_skill=True,
                                      extra_adv=tuple(comp["adv"]), extra_dis=tuple(xd) + tuple(comp["dis"]))
                f0 = res["facts"][0]
                contest = comp.get("contest")
                if contest:                                                  # contested: ties leave things as they were
                    f0["success"] = res["success"] = res["total"] > comp["dc"]
                f0["opposition_dm_only"] = comp["opposition"]; f0["tier_dm_only"] = comp["label"]; f0["notes_dm_only"] = comp["notes"]
                if res["success"] is False:
                    eff = OP.apply_fail(g, t["id"], tid, comp, ctx)
                    if eff:
                        f0["fail_effect_dm_only"] = eff
                        res["summary"] += f" | failure effect: {eff}"
                if comp.get("per_observer") and isinstance(g, dict):          # FB-135: who actually saw the hider (each observer vs the same total)
                    seen = [o for o, pv in comp["per_observer"].items() if pv is not None and res["total"] < pv] if not getattr(a, "searching", False) else ([] if res["success"] else comp["observers"])
                    g.setdefault("stealth", {})[t["id"]] = {"status": "hidden" if res["success"] else "noticed", "t": g.get("t"), "noticed_by": seen}
                    f0["noticed_by_dm_only"] = seen
                    if seen:
                        res["summary"] += f" | NOTICED BY: {', '.join(seen)}"
                        try:                                                  # FB-135: stealth and crime are ONE system: a notice in a known zone is assessed by the security ladder
                            import security as SEC
                            D_, prof_, st_ = SEC.default(), SEC.campaign(), SEC.load_state()
                            zref = getattr(a, "zone", None) or (st_.get("current") or {}).get(t["id"])
                            if zref and prof_["zones"]:
                                order = {"authority": 0, "owner": 1, "hostile": 2, "commoner": 3}
                                ws = sorted((SEC.witness_profile(o) for o in seen), key=lambda w: order.get(w["role"], 9))
                                w0 = ws[0]
                                act = getattr(a, "act", None) or ("pickpocket" if skill == "sleight_of_hand" else "trespass")
                                sr = SEC.assess(ctx, D_, prof_, t["id"], zref, act, w0["id"], role=w0["role"], attitude=w0["attitude"], rx=w0.get("rx"), value_gp=getattr(a, "value_gp", None) or 0.0,
                                                night=getattr(a, "night", False), armed=getattr(a, "armed", False), sub=getattr(a, "sub", None))
                                res["facts"].append({"type": "security_dm_only", **sr})
                                res["summary"] += f" | SECURITY ({sr['zone']}, tier {sr['tier']}): {w0['id']} -> {sr['outcome'].upper()}" + (" | options: " + ", ".join(o["id"] for o in sr.get("options", [])) if sr.get("options") else "") + (" | COMBAT" if sr.get("combat_trigger") else "")
                        except Exception as e_:
                            res["summary"] += f" | security assess skipped: {type(e_).__name__}: {e_}"
                res["summary"] += " | " + "; ".join(comp["notes"])
                return _check_quirk(ctx, a, res, skill)
        res = ctx.rules.check(t, ability, dc=a.dc, skill_bonus=a.bonus, adv=a.adv, dis=a.dis, d20=csv_ints(a.d20), reason=a.reason or skill, skill=skill, use_sheet_skill=True, extra_dis=xd)
        return _check_quirk(ctx, a, res, skill)
    return ctx.rules.check(t, ability, dc=a.dc, skill_bonus=a.bonus, adv=a.adv, dis=a.dis, d20=csv_ints(a.d20), reason=a.reason)


@with_rules
def cmd_sweep(ctx, a):
    """FB-135: AMBIENT PASSIVE SWEEP. Hidden things (watchers, traps, clues, concealed creatures, forged papers) carry a stored hide DC in the scope's _dm_only/hidden.json.
    `sweep add "what" --dc N [--where PLACE] [--kind K] [--vs-hider ID]`  `sweep run [--where PLACE] [--pcs a,b]`  (each PC's PASSIVE Perception, or Investigation for clues, vs the DC)  `sweep list`  `sweep clear ID`."""
    import scope, common as _cm, opposition as OP
    path = os.path.join(scope.scope_dir(scope.active()), "_dm_only", "hidden.json")
    try:
        items = json.load(open(path, encoding="utf8"))
    except Exception:
        items = []
    def save():
        os.makedirs(os.path.dirname(path), exist_ok=True); _cm.atomic_write_json(path, items)
    if a.action == "add":
        if not a.what:
            return {"ok": False, "facts": [], "summary": "sweep add needs a description"}
        dc, note = a.dc, None
        if a.vs_hider:
            p = OP.profile(a.vs_hider); tot, nat = OP._roll(ctx, p, "stealth", "hiding"); dc, note = tot, f"{p['name']} rolled Stealth {tot}"
        if dc is None:
            return {"ok": False, "facts": [], "summary": "give --dc N or --vs-hider <creature id> (the hider's Stealth roll becomes the DC)"}
        it = {"id": f"h{len(items)+1}", "what": a.what, "dc": int(dc), "where": a.where or "", "kind": a.kind, "note": note}
        items.append(it); save()
        return {"ok": True, "facts": [{"type": "sweep_add_dm_only", **it}], "summary": f"hidden: {it['id']} {it['what']} (DC {it['dc']}) at {it['where'] or 'anywhere'}"}
    if a.action == "list":
        return {"ok": True, "facts": [], "summary": "; ".join(f"{i['id']} {i['what']} DC{i['dc']} @{i['where'] or '*'} [{i['kind']}]" for i in items) or "nothing hidden"}
    if a.action == "clear":
        items[:] = [i for i in items if i["id"] != a.what]; save()
        return {"ok": True, "facts": [], "summary": f"cleared {a.what}"}
    pcs = [x.strip() for x in a.pcs.split(",")] if a.pcs else [c["id"] for c in ctx.rules.enc["combatants"].values() if c["side"] == "party"]
    if not pcs:
        return {"ok": False, "facts": [], "summary": "no party in the encounter; pass --pcs a,b,c"}
    found, missed = [], []
    for it in items:
        if a.where and it["where"] and it["where"].lower() != a.where.lower():
            continue
        sk = "investigation" if it["kind"] == "clue" else "perception"
        best = None
        for pid in pcs:
            c = ctx.rules.c(pid); tot = 10 + ctx.rules.sheet_skill(c, sk)
            if best is None or tot > best[0]:
                best = (tot, c["name"])
        (found if best[0] >= it["dc"] else missed).append({"id": it["id"], "what": it["what"], "kind": it["kind"], "passive": best[0], "by": best[1], "dc": it["dc"]})
    for f in found:
        for it in items:
            if it["id"] == f["id"]:
                it["noticed"] = True
    save()
    facts = [{"type": "sweep_dm_only", "noticed": found, "unnoticed": missed}]
    return {"ok": True, "facts": facts, "summary": ("NOTICED by baseline: " + "; ".join(f"{f['what']} (by {f['by']}, passive {f['passive']} vs {f['dc']})" for f in found) if found else "nothing noticed by baseline") +
            (f" | {len(missed)} still hidden" if missed else "")}


@with_rules
def cmd_security(ctx, a):
    """FB-135: security tiers + crime ladder. `security show [--zone Z]` | `enter PC --zone Z --how invited|hailed|sneaking|walked_in|forced [--night --armed]` |
    `assess PC --zone Z --act ACT --witness ID [--role authority|owner|commoner|hostile] [--value GP --sub ROOM --night --armed --alert]` | `respond PC --option O` | `standing [PC]` | `clear PC`."""
    import security as SEC, creatures as CR
    D = SEC.default(); prof = SEC.campaign()
    if a.action == "show":
        if a.zone:
            zid, z = SEC.find_zone(prof, a.zone)
            return {"ok": True, "facts": [{"type": "security_zone_dm_only", "id": zid, **z}], "summary": f"{zid}: {z['name']} tier {z['tier']} ({D['tiers'][str(z['tier'])]['name']}), authority {z.get('authority')}, jail {z.get('jail')}. {z.get('note', '')}"}
        return {"ok": True, "facts": [], "summary": "; ".join(f"{k}: T{v['tier']} {v['name']}" for k, v in prof["zones"].items()) or "no security profile for this campaign"}
    if a.action == "standing":
        st = SEC.load_state()
        return {"ok": True, "facts": [{"type": "security_state_dm_only", **st}], "summary": json.dumps(st["standing"].get(a.pc, st["standing"]))}
    if a.action == "roster":
        try:
            zid, z = SEC.find_zone(prof, a.zone) if a.zone else (a.pc or "zone", {})
            kind = a.kind or z.get("roster")
            if not kind:
                return {"ok": False, "facts": [], "summary": "give --kind (" + ", ".join(k for k in D["rosters"] if not k.startswith("_")) + ") or give the zone a `roster` kind"}
            r = SEC.roster(D, kind, zid, night=a.night)
            return {"ok": True, "facts": [{"type": "roster_dm_only", **r}], "summary": f"{zid} ({kind}): {r['total']} aboard, {r['awake_on_watch']} awake on watch, {r['asleep_or_below']} asleep or below, {r['armed']} armed; {r['types']}; {r['note']}"}
        except (KeyError, ValueError) as e:
            return {"ok": False, "facts": [], "summary": f"REFUSED: {e}"}
    if not a.pc:
        return {"ok": False, "facts": [], "summary": "name the character"}
    if a.action in ("jail", "release", "recover"):
        g_ = timecost.game_of(ctx.st)
        try:
            if a.action == "jail":
                zid, z = SEC.find_zone(prof, a.zone)
                jr = SEC.jail_pc(g_, D, prof, a.pc, zid, int(a.value or 3), a.act or "trespass", z.get("jail"), stolen=[a.item] if a.item else None)
                return {"ok": True, "facts": [{"type": "jail_dm_only", **jr}], "summary": f"{a.pc} jailed at {jr['jail']}: kept worn {jr['kept_worn']}; chest {jr['chest']}; evidence {jr['evidence']}; sentence ~{jr['sentence_days']} day(s)"}
            if a.action == "release":
                r = SEC.release(g_, D, a.pc, a.how_out or "served")
                return {"ok": True, "facts": [{"type": "jail_release_dm_only", **r}], "summary": f"{a.pc}: {r['note']}" + (f" | advance-time {r['advance_time_days']} days" if r.get("advance_time_days") else "")}
            r = SEC.recover(g_, a.pc)
            return {"ok": True, "facts": [{"type": "jail_recover_dm_only", **r}], "summary": f"{a.pc}: recovered {r['recovered']}"}
        except (KeyError, ValueError) as e:
            return {"ok": False, "facts": [], "summary": f"REFUSED: {e}"}
    if a.action == "clear":
        st = SEC.load_state(); st["standing"].pop(a.pc, None); st["last"].pop(a.pc, None)
        for w in st["catches"].values(): w.pop(a.pc, None)
        SEC.save_state(st); return {"ok": True, "facts": [], "summary": f"{a.pc}: standing and catches cleared"}
    try:
        if a.action == "enter":
            zid, z = SEC.find_zone(prof, a.zone)
            status, note = SEC.enter(D, prof, z, a.how, night=a.night, armed=a.armed)
            st = SEC.load_state(); st["standing"].setdefault(a.pc, {})[zid] = status; st.setdefault("current", {})[a.pc] = zid; SEC.save_state(st)
            return {"ok": True, "facts": [{"type": "security_enter_dm_only", "pc": a.pc, "zone": zid, "status": status}], "summary": f"{a.pc} at {z['name']}: {status.upper()} | {note}"}
        wrec = None; role = a.role; att = a.attitude; rx = None
        if a.witness:
            try:
                d = CR.CreatureStore().get(a.witness).to_dict(); wrec = d["id"]; rx = SEC.reaction_of(d)
                att = att or (d.get("agenda") or {}).get("attitude_to_party")
                role = role or ("authority" if (d.get("template") in ("guard", "knight", "veteran", "captain", "soldier", "scout")) else "commoner")
            except Exception:
                wrec = a.witness
        if a.action == "assess":
            if not a.zone or not a.act:
                return {"ok": False, "facts": [], "summary": "assess needs --zone and --act (" + ", ".join(D["offences"]) + ")"}
            if a.act not in D["offences"]:
                return {"ok": False, "facts": [], "summary": f"unknown act {a.act!r}; known: " + ", ".join(D["offences"])}
            r = SEC.assess(ctx, D, prof, a.pc, a.zone, a.act, wrec, role=role, attitude=att, value_gp=a.value or 0.0, night=a.night, armed=a.armed, alert=a.alert, sub=a.sub, rx=rx, item=getattr(a, "item", None))
            opts = ", ".join(o["id"] for o in r.get("options", []))
            summ = f"{a.pc} {a.act} at {r.get('zone_name', r['zone'])}: tier {r['tier']}, magnitude {r.get('m', r.get('magnitude'))}, presence {r['status']} -> {r['outcome'].upper()}"
            if r["outcome"] in ("question", "report"): summ += f" | options: {opts} | fine {r['fine']}"
            if r.get("combat_trigger"): summ += " | COMBAT: run `hostile declare` then `initiative`"
            return {"ok": True, "facts": [{"type": "security_dm_only", **r}], "summary": summ + " | " + "; ".join(r.get("notes", []))}
        if a.action == "respond":
            if not a.option:
                return {"ok": False, "facts": [], "summary": "respond needs --option rectify|pay|lie|persuade|intimidate|surrender|fight"}
            r = SEC.respond(ctx, D, prof, a.pc, a.option, wrec, game=timecost.game_of(ctx.st))
            return {"ok": True, "facts": [{"type": "security_response_dm_only", **{k: v for k, v in r.items() if k != "check"}}], "summary": r["summary"]}
    except (KeyError, ValueError) as e:
        return {"ok": False, "facts": [], "summary": f"REFUSED: {e}"}
    return {"ok": False, "facts": [], "summary": "unknown action"}


@with_rules
def cmd_crowd(ctx, a):
    """FB-135: how a crowd reacts. `crowd react --zone Z|--kind K (--monster NAME | --thing violence_seen) [--bond STAGE --token --calm --persuaded --size N]`."""
    import crowd as CW, security as SEC
    kind = a.kind
    try:
        if a.zone:
            zid, z = SEC.find_zone(SEC.campaign(), a.zone)
            kind = kind or z.get("crowd") or {0: "town", 1: "town", 2: "town", 3: "town", 4: "city", 5: "hostile"}.get(z["tier"], "town")
            if "hamlet" in zid or "hamlet" in z["name"].lower(): kind = a.kind or "hamlet"
            if "port" in zid: kind = a.kind or "port"
            if "street" in zid or "city" in zid: kind = a.kind or "city"
            if "sanctuary" in zid or "temple" in zid: kind = a.kind or "sanctuary"
        r = CW.react(ctx.roller, kind or "town", thing=a.thing, monster=a.monster, stage=a.bond, token=a.token, handler_calm=a.calm, persuasion=a.persuaded, size=a.size)
    except (KeyError, ValueError) as e:
        return {"ok": False, "facts": [], "summary": f"REFUSED: {e}"}
    return {"ok": True, "facts": [{"type": "crowd_dm_only", **r}], "summary": f"{r['thing']} in a {r['zone_kind']}: {r['reaction'].upper()} | {r['says']} | " + "; ".join(r["consequences"]) + (f" | calm the crowd DC {r['calm_dc_dm_only']}" if r["level"] >= 2 else "")}


@with_rules
def cmd_encounter_plan(ctx, a):
    """FB-135: draw an encounter difficulty band for this region (mostly low/moderate, high rare, deadly rarer, always telegraphed with an escape option), or rate an actual enemy list."""
    import security as SEC, budget as BG
    D = SEC.default()
    if a.xp is not None:
        r = SEC.rating(a.xp, a.level, a.size)
        return {"ok": True, "facts": [{"type": "encounter_rating_dm_only", "rating": r, "xp": a.xp, "level": a.level, "size": a.size,
                "low": BG.party_budget(a.level, a.size, "low"), "moderate": BG.party_budget(a.level, a.size, "moderate"), "high": BG.party_budget(a.level, a.size, "high")}], "summary": f"{a.xp} XP vs a level {a.level} party of {a.size}: {r.upper()}"}
    sc = {}
    if not getattr(a, "no_scale", False):                      # FB-137: opt-in per-campaign difficulty scaling (cfg encounter_defaults.difficulty_scaling)
        try:
            import scope as _sc
            _p = os.path.join(_sc.scope_dir(_sc.active()), "campaign_cfg.json")
            sc = json.load(open(_p, encoding="utf8")).get("encounter_defaults", {}).get("difficulty_scaling", {}) or {}
        except Exception:
            sc = {}
    on = bool(sc.get("enabled"))
    eff_level = min(20, a.level + int(sc.get("level_offset", 0))) if on else a.level
    d = SEC.draw_difficulty(D, ctx.roller, region=a.region, provoked=a.provoked, weights=sc.get("mix_weights") if on else None)
    if on:
        d["scaling"] = {"FB-137": True, "party_level": a.level, "budget_level": eff_level, "mix": sc.get("mix_weights")}
    import boss_scaling as _BS                                  # B2: opt-in boss/elite scaling block (cfg encounter_defaults.boss_scaling); None when off
    _bsb = None if getattr(a, "no_scale", False) else _BS.plan_block(_BS.from_scope(), eff_level, d["band"])
    if _bsb:
        d["boss_scaling"] = _bsb
    a.level = eff_level
    bud = {"trivial": None, "low": "low", "moderate": "moderate", "high": "high", "deadly": "high"}[d["band"]]
    xp = BG.party_budget(a.level, a.size, bud) if bud else int(BG.party_budget(a.level, a.size, "low") * 0.4)
    if d["band"] == "deadly":
        xp = int(xp * 1.4)
    return {"ok": True, "facts": [{"type": "encounter_plan_dm_only", **d, "xp_budget": xp}], "summary": f"{d['band'].upper()} encounter (about {xp} XP for level {a.level} x {a.size})" + (" | telegraph it: signs, tracks, warnings" if d["telegraphed"] else "") + (" | give an escape or parley option" if d["escape_option"] else "")}


@with_rules
def cmd_surface(ctx, a):
    """FB-135: the surfacing layer on request. `surface due` (open loops now) | `surface ledger` (the whole company in one view) | `surface ack ID` | `surface add ID "title" --in-days N [--detail ..]`."""
    import surface as SF
    g = timecost.game_of(ctx.st) or {}
    if "t" not in g:
        return {"ok": False, "facts": [], "summary": "no running game clock"}
    if a.action == "due":
        items, errs = SF.collect(ctx.st, g)
        return {"ok": True, "facts": [{"type": "surface_dm_only", "items": items, "errors": errs}], "summary": (f"{len(items)} open loop(s): " + "; ".join(f"[{i['severity']}] {i['player_line']}" for i in items)) if items else "no open loops"}
    if a.action == "ledger":
        L = SF.ledger(ctx.st, g)
        led = L["ledger"]
        bits = []
        if isinstance(led.get("purse"), dict):
            bits.append("purse " + led["purse"]["coin"])
        if isinstance(led.get("crew_pay"), dict):
            bits.append("crew chest " + led["crew_pay"]["chest"] + (f", {len(led['crew_pay']['owed'])} owed" if led["crew_pay"]["owed"] else ""))
        bits.append(f"{len(led.get('open_loops') or [])} open loop(s)")
        if isinstance(led.get("relationships"), dict):
            bits.append("relationships " + ", ".join(f"{k} {v['warmth']}" for k, v in led["relationships"].items()))
        return {"ok": True, "facts": [{"type": "ledger_dm_only", **L}], "summary": "LEDGER: " + "; ".join(bits)}
    if a.action == "ack":
        if not a.id:
            return {"ok": False, "facts": [], "summary": "surface ack needs an ID (see `surface due`)"}
        SF.ack(a.id, g["t"]); return {"ok": True, "facts": [], "summary": f"{a.id}: acknowledged; it will not resurface at this severity"}
    if a.action == "appt":
        if not (a.id and a.title and a.in_hours is not None):
            return {"ok": False, "facts": [], "summary": 'surface appt ID "title" --in-hours H [--wait-hours W --where PLACE --node QUESTNODE --on-miss "what the world does" --priority 1-8]'}
        SF.add_appointment(a.id, a.title, g["t"] + int(a.in_hours * 3600), a.wait_hours, where=a.where or "", detail=a.detail or "", on_miss=a.on_miss or "", node=a.node, priority=a.priority)
        return {"ok": True, "facts": [], "summary": f"appointment set: {a.title} in {a.in_hours}h; they wait {a.wait_hours}h, then leave (the opportunity expires on the world clock)"}
    if a.action == "kept":
        SF.kept_appointment(a.id); return {"ok": True, "facts": [], "summary": f"{a.id}: kept"}
    if a.action == "journey":
        if not (a.id and a.title and a.days):
            return {"ok": False, "facts": [], "summary": 'surface journey ID "label" --days N'}
        SF.start_journey(a.id, a.title, g["t"], a.days, priority=a.priority)
        return {"ok": True, "facts": [], "summary": f"journey started: {a.title}, about {a.days} day(s); one line per world day, an ETA line at landfall; encounters ride on top"}
    if a.action == "arrived":
        SF.end_journey(a.id); return {"ok": True, "facts": [], "summary": f"{a.id}: journey ended"}
    if a.action == "add":
        if not (a.id and a.title and a.in_days is not None):
            return {"ok": False, "facts": [], "summary": 'surface add ID "title" --in-days N'}
        m = SF.add_manual(a.id, a.title, g["t"] + int(a.in_days * 86400), detail=a.detail or "", consequence=a.consequence or "")
        return {"ok": True, "facts": [], "summary": f"deadline set: {a.title} in {a.in_days} day(s)"}
    return {"ok": False, "facts": [], "summary": "unknown action"}


@with_rules
def cmd_deescalate(ctx, a):
    """FB-51 addendum: talk the fight down (surrender demand / parley / bluff / intimidate / persuade / truce); DC from mood, HP, who is winning and the offer."""
    import deescalate
    return deescalate.attempt(ctx, a)


@with_rules
def cmd_save_effect(ctx, a):
    return ctx.rules.save_effect(a.targets.split(","), a.ability, a.dc, damage=a.damage, half_on_success=not a.no_half, damage_type=a.type,
                                 conditions_on_fail=a.condition, source=a.source)


@with_rules
def cmd_death_save(ctx, a):
    return ctx.rules.death_save(ctx.rules.c(a.id), d20=csv_ints(a.d20))


@with_rules
def cmd_stabilize(ctx, a):
    return ctx.rules.stabilize(ctx.rules.c(a.id))


@with_rules
def cmd_move(ctx, a):
    c = ctx.rules.c(a.id)
    try:                                                                       # FB-143 (opt-in combat_flow): warn before a player-side move provokes opportunity attacks
        import combatflow as _CF
        if _CF.flag() and c["side"] == "party" and not a.disengage and not getattr(a, "accept_oa", False):
            _prov = _CF.move_preview(ctx.rules, c, a.pos, dash=a.dash)
            if _prov:
                return {"ok": False, "blocked": True, "facts": [{"type": "MOVE_PROVOKES", "who": c["id"], "enemies": _prov, "options": ["--disengage (uses the action)", "--accept-oa (take the risk)", "stay"]}],
                        "summary": f"{c['name']} would leave the reach of " + ", ".join(p["name"] for p in _prov) + ": they get opportunity attacks. Not moved. Disengage, accept the risk (--accept-oa), or stay."}
    except Exception:
        pass
    res = ctx.rules.move(c, a.pos, dash=a.dash, disengage=a.disengage)
    __import__("npc").sync_location(c)
    return res


@with_rules
def cmd_apply_damage(ctx, a):
    t = ctx.rules.c(a.id)
    if a.expr and not a.amount.isdigit():
        amt = ctx.roller.roll(a.amount, who="dm", context=f"damage to {t['id']}")["total"]
    else:
        amt = int(a.amount)
    r = ctx.rules.apply_damage(t, {a.type: amt}, crit=a.crit, **({"nonlethal": True} if a.nonlethal else {}))
    return {"ok": True, "facts": r["facts"], "summary": f"{t['name']} takes {r['applied']} damage ({ctx.rules._hp_str(t)})"}


@with_rules
def cmd_heal(ctx, a):
    t = ctx.rules.c(a.id)
    amt = int(a.amount) if a.amount.isdigit() else ctx.roller.roll(a.amount, who=t["id"], context="healing")["total"]
    return ctx.rules.heal(t, amt)


@with_rules
def cmd_temp_hp(ctx, a):
    return ctx.rules.add_temp_hp(ctx.rules.c(a.id), a.amount)


@with_rules
def cmd_condition(ctx, a):
    c = ctx.rules.c(a.id)
    if a.action == "add":
        f = ctx.rules.add_condition(c, a.name, source=a.source, rounds=a.rounds, ends=a.ends)
    else:
        f = ctx.rules.remove_condition(c, a.name)
    return {"ok": True, "facts": f, "summary": f"{c['name']}: {a.action} {a.name}"}


@with_rules
def cmd_end_turn(ctx, a):
    ext = [x.strip() for x in a.extend.split(",")] if a.extend else None
    res = ctx.rules.end_turn_checked(extend=ext, let_lapse=a.let_lapse)
    try:                                                                       # FB-57: who is up next and who handles the turn
        import party as _PT
        _pst = _PT.combat_state()
        if _pst is not None and res.get("ok", True) and ctx.rules.enc.get("order"):
            f = _PT.turn_control_fact(_pst, ctx.rules)
            if f:
                res["facts"] = list(res.get("facts", [])) + [f]
                if f.get("handler") == "player":
                    res["summary"] = (res.get("summary", "") + f" | PLAYER TURN: ask {f['controller']} what {ctx.rules.current()['name']} does").strip(" |")
    except Exception:
        pass
    return res


def cmd_rescue(ctx, a):
    import rescue as _RS
    print(json.dumps({"ok": True, "command": "rescue", "summary": "DM-only rescue status", "facts": [], "needs_ruling": [], "dm_only": _RS.status()}, default=str))


@with_rules
def cmd_enemy_turn(ctx, a):
    enc = ctx.rules.enc
    ctx.rules.oa_prompt = True                   # v2.1: the enemy phase PAUSES when a PC may take an opportunity attack
    results = []
    pre_facts = []
    pend = enc.get("pending_oa")
    if pend:
        _pst = None
        try:
            import party as _PT
            _pst = _PT.combat_state()
        except Exception:
            pass
        _ask, _auto = (_PT.oa_split(_pst, pend["threats"]) if _pst is not None else (list(pend["threats"]), []))      # FB-57: autopilot members strike by themselves
        if _ask and not (a.take_oa or a.skip_oa):
            return {"ok": False, "facts": [{"type": "OPPORTUNITY_ATTACK_OFFER", "mover": pend["mover"], "who_may_strike": _ask, "auto_strikers": _auto, "paused": "answer with --take-oa [ids] or --skip-oa (each player-commanded character decides; autopilot members strike on their own)"}],
                    "summary": "an opportunity-attack offer is waiting for the player"}
        take = None
        if a.take_oa:
            take = list(_ask) if a.take_oa == "all" else [x.strip() for x in a.take_oa.split(",") if x.strip() in _ask]
        take = list(take or []) + list(_auto) or None
        pre_facts = ctx.ai.finish_oa(take)
        if not (a.one or (not getattr(a, "all", False) and __import__("combatflow").flag())):
            nxt = ctx.rules.end_turn()
            pre_facts += nxt["facts"]
    if a.id:
        results.append(ctx.ai.take_turn(a.id))
    elif a.one or (not getattr(a, "all", False) and __import__("combatflow").flag()):          # FB-143: with combat_flow on, one actor per call unless --all
        cur = ctx.rules.current()
        if not cur or cur["side"] != "enemy":
            return {"ok": False, "facts": pre_facts, "summary": f"it is not an enemy's turn (current: {cur['name'] if cur else '-'})"}
        results.append(ctx.ai.take_turn(cur["id"]))
    else:
        results = AI.run_enemy_turns(ctx.ai, until_pc=True)
        try:                                                                   # FB-57: autopilot party members act; stop on the first player-commanded party turn (PLAYER_TURN)
            import party as _PT
            _more, _pf, _stop = _PT.run_party_phase(ctx, results)
            results = list(results) + _more
            pre_facts = list(pre_facts) + _pf
        except Exception as _e:
            pre_facts = list(pre_facts) + [{"type": "party_phase_error", "error": str(_e)[:160]}]
    try:                                                                   # one-time rescue (rescue.py, DM-only): arrival/departure decided by fixed rules
        import rescue as _RS
        _rf, _rdm = _RS.after_enemy_phase(ctx.rules)
        if _rf:
            results = list(results) + [{"who": "stranger", "facts": _rf, "summary": "\n".join(x["perceivable"] for x in _rf if x.get("perceivable")), "reasoning": [json.dumps(_rdm, default=str)], "tables": {}}]
            if any(x["type"] == "ALLY_ARRIVES" for x in _rf):
                pre_facts = [x for x in pre_facts if x.get("type") != "PLAYER_TURN"]
    except Exception as _e:
        pre_facts = list(pre_facts) + [{"type": "engine_hook_error", "error": str(_e)[:160]}]
    facts, lines, dm = list(pre_facts), [], []
    for r in results:
        facts += r["facts"] + r.get("advance", [])
        lines.append(r.get("summary", ""))
        ctx.roller.log.append({"kind": "ai", "who": r["who"], "reasoning": r["reasoning"], "tables": r["tables"], "dm_only": True})
        dm.append({"who": r["who"], "reasoning": r["reasoning"], "tables": r["tables"]})
    cur = ctx.rules.current()
    if not enc.get("pending_oa"):
        lines.append(f"Next up: {cur['name']}" + (" (enemy)" if cur and cur["side"] == "enemy" else "") if cur else "")
    try:
        import combatflow as _CF
        _seq = _CF.sequence(results)                                           # FB-143: one entry per attack (a multiattack is shown one result at a time)
    except Exception:
        _seq = []
    return {"ok": True, "facts": facts, "summary": "\n".join(l for l in lines if l), "dm": dm, "turns": len(results), "sequence": _seq}


@read_only
def cmd_status(ctx, a):
    g = (ctx.st.get("campaign") or {}).get("game") or {}
    if getattr(a, "board", False) or g.get("mode") == "DM":
        import cli_v2
        return cli_v2.board_for_status(ctx, a)
    return status_view(ctx, a.dm)


@read_only
def cmd_map(ctx, a):
    enc = ctx.st.get("encounter")
    pos = {}
    for c in (enc["combatants"].values() if enc else []):
        if c["pos"] and not c["dead"] and not c["fled"] and (a.dm or not c.get("hidden_form")):
            ch = (c["name"].split()[0][0] + (c["name"].split()[-1] if c["name"].split()[-1].isdigit() else "")) if c["side"] != "party" else c["name"][0]
            pos[c["pos"]] = (ch.lower() if c["side"] != "party" else ch.upper())[:2]
    region = tuple(int(x) for x in a.region.split(",")) if a.region else None
    txt = grid.render(pos, (enc or {}).get("terrain") if (a.dm or a.terrain) else None, region=region)
    return {"summary": txt, "facts": []}


@read_only
def cmd_roster(ctx, a):
    import roster as RO
    enc = ctx.st.get("encounter")
    if not enc:
        return {"summary": "no active encounter", "facts": []}
    m = RO.model(enc, dm=a.dm)
    return {"summary": "\n".join(RO.render(m)), "facts": [], "roster": m}


@read_only
def cmd_board(ctx, a):
    import board as B
    enc = ctx.st.get("encounter")
    if not enc:
        return {"summary": "no active encounter", "facts": []}
    level = "full" if settings.display_level(getattr(a, "display", None)) == "full" else "lite"
    model = B.snapshot(enc, ctx.rules, dm=a.dm)
    hl, extra = {}, {}
    if a.oa:
        who, cell = a.oa
        extra["opportunity_attacks"] = B.oa_flags(ctx.rules, who, cell)
    if a.check:
        extra["range_check"] = B.range_check(enc, ctx.rules, a.check[0], a.check[1])
    txt = BF.render_text(enc, ctx.rules, level, dm=a.dm) if BF.feats(enc) and not hl else B.render_text(model, level, hl)          # FB-33 hook 7: feature symbols + legend
    return {"summary": txt, "facts": [], "model": {k: v for k, v in model.items() if k not in ("occ", "terrain")}, **extra}


@read_only
def cmd_aoe(ctx, a):
    import board as B
    enc = ctx.st.get("encounter")
    if not enc:
        raise R.RulesError("no active encounter")
    res = B.aoe(enc, ctx.rules, a.shape, a.origin, a.size, toward=a.toward, width_ft=a.width)
    model = B.snapshot(enc, ctx.rules, dm=True)
    txt = B.render_text(model, "lite", {c: "[" for c in res["cells"]}) if a.draw else ""
    names = ", ".join(c["name"] for c in res["creatures"]) or "nobody"
    return {"summary": f"{a.shape} {a.size} ft from {res['origin']}: {len(res['cells'])} cells; inside: {names}" + ("\n" + txt if txt else ""), "facts": [{"type": "AOE", "shape": a.shape, "cells": res["cells"], "creatures": [c["id"] for c in res["creatures"]]}], "aoe": res}


def cmd_drive_sync(ctx, a):
    """FB-39: status | on | off | push. Pushes ONLY the player-safe board PDF/PNG to the campaign's private Drive folder (in place)."""
    import drivesync, scope as _sc
    sid = a.scope or _sc.active()
    if a.action == "push":
        r = drivesync.push_guarded(sid, force=True)
        print(json.dumps({"ok": r.get("ok", False), "command": "drive-sync", "summary": f"drive push: {r}", "facts": [], "needs_ruling": []}, ensure_ascii=False, default=str))
        return 0 if r.get("ok") else 1
    if a.action in ("on", "off"):
        if not drivesync.scope_allowed(sid):
            print(json.dumps({"ok": False, "command": "drive-sync", "summary": f"scope {sid!r} is not eligible", "facts": [], "needs_ruling": []})); return 2
        cfg = drivesync.load_cfg(sid); cfg["enabled"] = a.action == "on"; drivesync.save_cfg(sid, cfg)
    print(json.dumps({"ok": True, "command": "drive-sync", "summary": json.dumps(drivesync.status(sid)), "facts": [], "needs_ruling": []}, ensure_ascii=False, default=str))
    return 0


def cmd_canon(ctx, a):
    """FB-61: the CANON REGISTRY (locked names/kinds/races/pronouns/roles/aliases per campaign) + transcription resolver.  list | show | variants | add | rename | alias | set | lock | unlock | check | audit | export | resolve."""
    import canon as CN
    kw = {k: getattr(a, k, None) for k in ("by", "reason", "kind", "status", "race", "gender", "pronouns", "role", "type", "remove", "provisional", "player_known", "write", "min_count")}
    r = CN.dispatch(a.action, a.target, a.value, sid=getattr(a, "scope", None), **kw)
    print(json.dumps(dict(r, command="canon", facts=[], needs_ruling=[]), ensure_ascii=False, default=str))
    return 0 if r.get("ok") else 2


def cmd_crew_roster(ctx, a):
    """FB-54: crew identity canon (one gender, race and primary job per person). list | show | lock | reveal | export | check."""
    import crewroster as CR
    def res(ok, summary, **kw):
        print(json.dumps({"ok": ok, "command": "crew-roster", "summary": summary, "facts": [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
        return 0 if ok else 2
    try:
        d = CR.load()
        act = a.action
        if act == "list":
            return res(True, "\n".join(CR.line(m) for m in d["people"]), people=[CR.line(m) for m in d["people"]])
        if act == "check":
            probs = CR.check(d)
            return res(not probs, "roster consistent" if not probs else "; ".join(probs))
        if act == "export":
            return res(True, f"player-safe roster written to {CR.export(d)}")
        if not a.target:
            return res(False, f"crew-roster {act} needs a crew id")
        if act == "show":
            m = CR.find(d, a.target)
            return res(True, CR.line(m), member=m)
        if act == "lock":
            if not a.value or len(a.value) < 2:
                return res(False, "usage: crew-roster lock <id> <field> <value>")
            m = CR.lock(d, a.target, a.value[0], " ".join(a.value[1:])); CR.save(d); CR.export(d)
            return res(True, f"locked {m['id']}: {CR.line(m)}", member=m)
        if act == "reveal":
            if not a.value:
                return res(False, "usage: crew-roster reveal <id> <skill words>")
            m, s = CR.reveal(d, a.target, a.value); CR.save(d); CR.export(d)
            return res(True, f"{m['name']}: revealed '{s['skill']}'")
        return res(False, f"unknown crew-roster action {act}")
    except CR.RosterError as e:
        return res(False, f"ERROR: {e}")


def cmd_crew_pay(ctx, a):
    """FB-40: crew pay for 'the demo campaign' (scope demo_harbor ONLY). status | pay | hire | class | dismiss | shares | lever | name."""
    import crewpay as CP, scope as _sc, clock as _clk
    def res(ok, summary, facts=None, **kw):
        print(json.dumps({"ok": ok, "command": "crew-pay", "summary": summary, "facts": facts or [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
        return 0 if ok else 2
    if not CP.gated():
        return res(False, f"crew-pay is only available in the campaign scope {CP.SCOPE_ID!r} (active scope: {_sc.active()!r})")
    st = CP.load()
    sess = None
    try:
        import cli_v2
        sess = cli_v2.sess_of(ctx)
        day = CP.day_of(sess.peek()[1]["t"])
    except Exception as e:
        return res(False, f"cannot read game time: {e}")
    act = a.action
    try:
        if act == "status":
            return res(True, CP.table(st, day), roster=[dict(m, owed_sp=CP.arrears(m, day), days_unpaid=CP.days_due(m, day)) for m in st["members"]], chest=CP.chest_label(st))
        if act == "pay":
            r = CP.apply_pay(st, a.target, day, amount=a.amount, days=a.days, bonus=a.bonus)
            summ = f"paid {r['paid_sp']} sp; chest now {r['chest']}"
        elif act == "hire":
            m = CP.hire(st, a.target, int(a.value if a.value is not None else (a.wage or 3)), day, advance=a.advance, cls=a.cls); r = {"member": m}; summ = f"hired {m['name']} as {m['id']} ({m['class']}, {m['wage']} sp/day); chest {CP.chest_label(st)}"
        elif act == "class":
            m = CP.set_class(st, a.target, a.value, day, wage=a.wage); r = {"member": m}; summ = f"{m['name']} is now {m['class']}"
        elif act == "dismiss":
            m = CP.dismiss(st, a.target, day, settle=not a.no_settle); r = {"member": m}; summ = f"{m['name']} dismissed ({m['last_event']})"
        elif act == "shares":
            r = CP.shares(st, a.amount, a.pct, day); summ = f"shares: {r['each_sp']} sp x {r['count']}; chest {r['chest']}"
        elif act == "lever":
            ms = CP.lever(st, a.target, a.value, day, margin=a.margin, success=not a.failed); r = {"members": [m["id"] for m in ms]}; summ = f"{a.value} recorded for {', '.join(m['name'] for m in ms)}"
        elif act == "income":
            lab = CP.income(st, a.amount if a.amount is not None else int(a.value or 0), a.what, day, clock=not a.no_clock); r = {"chest": lab}; summ = f"income logged; chest {lab}"
        elif act == "expense":
            lab = CP.expense(st, a.amount if a.amount is not None else int(a.value or 0), a.what, day); r = {"chest": lab}; summ = f"expense logged; chest {lab}"
        elif act == "order":
            o = CP.order_cmd(st, a.value or a.target, a.target if a.value else "status", day) if a.value else CP.order_cmd(st, "treasury-wage-cut", a.target, day)
            r = {"order": o}; summ = f"order {o['id']}: {o['status']}" + (f" (clock started day {o['armed_day']})" if o["status"] == "armed" else "")
        elif act == "name":
            m = CP.rename(st, a.target, a.value); r = {"member": m}; summ = f"{m['id']} is now named {m['name']}"
        else:
            return res(False, f"unknown crew-pay action {act}")
    except CP.CrewPayError as e:
        return res(False, f"ERROR: {e}")
    CP.save(st)
    try:
        sess.log("CREWPAY", data={"action": act, "summary": summ})
    except Exception:
        pass
    return res(True, summ, detail=r, roster=CP.table(st, day))


def cmd_crew_motives(ctx, a):
    """FB-41: crew motives and loyalties (scope demo_harbor ONLY). who (player-safe) | show | event | autopilot | roster | codm."""
    import crewmotive as CM, scope as _sc
    def res(ok, summary, facts=None, **kw):
        print(json.dumps({"ok": ok, "command": "crew-motives", "summary": summary, "facts": facts or [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
        return 0 if ok else 2
    if not CM.gated():
        return res(False, f"crew-motives is only available in the campaign scope {CM.SCOPE_ID!r} (active scope: {_sc.active()!r})")
    st = CM.load()
    act = a.action
    try:
        if act == "who":
            return res(True, "crew roster (player-safe)", roster=CM.player_roster(st))
        if act == "roster":
            return res(True, "crew loyalty roster (DM-only detail in facts)", [{"type": "crew_motives_roster", "dm_only": True, "roster": CM.dm_roster(st)}])
        if act == "show":
            if not a.target:
                return res(False, "usage: crew-motives show <id>")
            return res(True, f"crew-motives show {a.target} (DM-only detail in facts)", [dict(CM.dm_view(st, a.target), type="crew_motive", dm_only=True)])
        if act == "event":
            if not a.target or not a.kind:
                return res(False, "usage: crew-motives event <id> <kind> [--delta N] [--note TEXT]")
            day = None
            try:
                import cli_v2
                day = int(cli_v2.sess_of(ctx).peek()[1]["t"] // 86400)
            except Exception:
                pass
            r = CM.apply_event(st, a.target, a.kind, delta=a.delta, note=a.note or "", day=day)
            CM.save(st)
            return res(True, f"crew-motives event {a.target} {a.kind} recorded (DM-only detail in facts)", [dict(r, type="crew_motive_event", dm_only=True)])
        if act == "autopilot":
            if a.codm:
                CM.set_codm(st, a.codm == "present"); CM.save(st)
            return res(True, f"autopilot brief for {a.target or 'a companion'} (DM-only detail in facts)", [dict(CM.autopilot_brief(st, a.target or "", a.situation), type="autopilot_brief", dm_only=True)])
        if act == "codm":
            if a.target not in ("present", "absent"):
                return res(False, "usage: crew-motives codm present|absent")
            CM.set_codm(st, a.target == "present"); CM.save(st)
            return res(True, f"the owner marked {a.target}; the companion autopilot {'OFF' if a.target == 'present' else 'ON'}")
    except CM.CrewMotiveError as e:
        return res(False, f"ERROR: {e}")
    return res(False, f"unknown crew-motives action {act}")


def cmd_camp(ctx, a):
    """FB-46: the ship as camp (demo_harbor ONLY). status [--dm-view] | assign <who> <area|none> [--task] | event <kind> | threat [--dm-view] | dive | rung N | build X | flag F [on|off]."""
    import ship_camp as SC, scope as _sc
    def res(ok, summary, facts=None, **kw):
        print(json.dumps({"ok": ok, "command": "camp", "summary": summary, "facts": facts or [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
        return 0 if ok else 2
    if not SC.gated():
        return res(False, f"camp is only available in the campaign scope {SC.SCOPE_ID!r} (active scope: {_sc.active()!r})")
    st = SC.load()
    day, clocks = None, {}
    try:
        import cli_v2
        g = cli_v2.sess_of(ctx).peek()[1]
        day, clocks = int(g["t"] // 86400), g.get("clocks") or {}
    except Exception:
        pass
    act = a.action
    try:
        if act == "status":
            rep = SC.threat_report(st, clocks)
            pv = SC.player_view(st)
            facts = [{"type": "ship_camp_dm", "dm_only": True, **SC.dm_view(st, clocks)}] if a.dm_view else []
            return res(True, "ship camp (player-safe view; DM detail in facts)" if a.dm_view else "ship camp (player-safe view)", facts, player_view=pv, player_text=SC.player_text(pv, SC.player_threat(st, rep)))
        if act == "threat":
            rep = SC.threat_report(st, clocks)
            facts = [{"type": "ship_threat_dm", "dm_only": True, **rep}] if a.dm_view else []
            return res(True, "ship threat (omens only; DM detail in facts)" if a.dm_view else "ship threat (omens only)", facts, player_threat=SC.player_threat(st, rep))
        if act == "assign":
            if not a.target or not a.value:
                return res(False, "usage: camp assign <who> <area|none> [--task TEXT] [--force]")
            r = SC.assign(st, a.target, a.value, task=a.task, force=a.force); SC.save(st)
            return res(True, f"{a.target} -> {a.value}", assignment=r)
        if act == "event":
            if not a.target:
                return res(False, "usage: camp event <kind> [--area A] [--who ID] [--motive KIND|none] [--apply] [--note TEXT]")
            r = SC.record_event(st, a.target, area=a.area, who=a.who, motive=a.motive, note=a.note or "", apply=a.apply, day=day); SC.save(st)
            return res(True, f"camp event {a.target}: {r['player_line']}", [dict(r, type="camp_event", dm_only=True)], player_line=r["player_line"])
        if act == "dive":
            r = SC.dive_plan(st, a.depth, a.minutes)
            return res(True, f"dive plan: {a.depth} ft for {a.minutes} min (band {r['band']})", [dict(r, type="dive_plan", dm_only=True)])
        if act == "rung":
            r = SC.set_rung(st, a.target); SC.save(st)
            return res(True, f"ship rung {r['rung']}", rung=r)
        if act == "build":
            r = SC.build(st, a.target); SC.save(st)
            return res(True, f"{a.target} built", built=r)
        if act == "flag":
            r = SC.set_flag(st, a.target, (a.value or "on") != "off"); SC.save(st)
            return res(True, f"flag {a.target} set (DM-only)", [dict(r, type="camp_flag", dm_only=True)])
    except SC.CampError as e:
        return res(False, f"ERROR: {e}")
    return res(False, f"unknown camp action {act}")


def cmd_companion(ctx, a):
    """FB-48: Baldur's-Gate-style companions (demo_harbor ONLY; DM-only except the bold cue line and the player roster). pool | draw | schedule | cue [id] | bond <id> [event KIND|perk|mood] | promote <id> | status [--dm-view] | level | watch."""
    import companion as CP, scope as _sc
    def res(ok, summary, facts=None, **kw):
        print(json.dumps({"ok": ok, "command": "companion", "summary": summary, "facts": facts or [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
        return 0 if ok else 2
    if not CP.gated():
        return res(False, f"companion is only available in the campaign scope {CP.SCOPE_ID!r} (active scope: {_sc.active()!r})")
    if a.action == "pivot":                  # FB-50: `companion pivot <id> on|off` is the same switch as `reactive pivot`
        return cmd_reactive(ctx, a)
    now = a.t
    if now is None:
        try:
            import cli_v2
            now = int(cli_v2.sess_of(ctx).peek()[1]["t"])
        except Exception:
            now = CP.underway_t()
    st = CP.load()
    act, cid = a.action, (a.target or "").lower() or None
    dm = lambda typ, **kw: [dict(kw, type=typ, dm_only=True)]
    try:
        if act == "clock":                  # FB-168: introduction clock (anchor, staggered opening wave, later slots, Ask-Tell-Make); DM-only (FB-152)
            import introclock as IC
            sub = (cid or "status")
            if sub == "plan":
                if a.underway is None:
                    return res(False, "usage: companion clock plan --underway <anchor t> [--text <anchor label>]")
                ic = IC.plan(st, CP.roller(), a.underway, a.text or "", now_t=now); CP.save(st)
                return res(True, f"introduction clock planned: {len(ic['slots'])} slots (DM-only; never announce, FB-152)", dm("introclock_plan", status=IC.status(st, now)))
            if sub == "fire":
                r = IC.fire_now(st, CP.roller(), now); CP.save(st)
                return res(True, "next introduction brought forward to this scene (DM-only)" if r else "nothing to bring forward (an introduction is already running, or none is left)", dm("introclock_fire", activated=r))
            rep = IC.status(st, now)
            return res(True, f"introduction clock: {rep.get('health')} (DM-only)", dm("introclock_status", status=rep))
        if act == "pool":
            rows = CP.pool_view(st, dm=a.dm_view)
            return res(True, f"companion pool: {len(rows)} concepts (DM-only detail in facts)", dm("companion_pool", pool=rows))
        if act == "draw":
            rl = CP.roller()
            rec = CP.draw(st, rl, force=a.force_id, redraw=a.redraw); CP.save(st)
            return res(True, "A/B draw logged (DM-only; the result is not shown here)", dm("companion_draw", draw=rec))
        if act == "schedule":
            rl = CP.roller()
            sc = CP.schedule(st, rl, underway=a.underway, hour=a.hour); CP.save(st)
            return res(True, "introduction scheduled (DM-only: time in the dm payload; never announce it, FB-152)", dm("companion_schedule", schedule=sc, candidate=st["ab_test"]["draw"]["id"]))
        if act == "due":
            CP.tick(st, now)
            try:                                # FB-168: the introduction clock activates the next slot when its pocket opens (one ladder at a time)
                import introclock as IC
                if IC.tick(st, CP.roller(), now):
                    CP.save(st)
            except Exception as _e:
                print(json.dumps({"warning": f"introclock tick skipped: {_e}"}), file=sys.stderr)
            ls = CP.ladder_state(st, now)
            rc = CP.rest_carry(st, now)
            perm = CP.permanent_view(st, now)           # FB-55: permanent companions need no introduction; shown so `due` always accounts for them
            if not ls:
                nd = CP.next_due(st)
                return res(True, "no introduction is active" + (" (one is pending; time in the dm payload, never announce it, FB-152)" if nd else " (none scheduled, or already engaged)"), dm("companion_due", active=None, next_due=nd, verdict=CP.verdict(st, now), permanent=perm))
            return res(True, f"introduction ACTIVE at rung {ls['rung']} ({ls['name']}); `companion cue` returns its scene seed (DM-only)", dm("companion_due", active=ls, rest_carry=rc, verdict=CP.verdict(st, now), permanent=perm))
        if act == "cue":
            CP.tick(st, now)
            if not cid:
                cid = CP.due(st, now)
                if not cid:
                    nd = CP.next_due(st)
                    CP.save(st)
                    return res(True, "no companion introduction is due" + (" (one is pending; time in the dm payload, never announce it, FB-152)" if nd else ""), dm("companion_next", next_due=nd))
            rl = CP.roller()
            r = CP.cue(st, rl, cid, now, insight_mod=a.insight, rung=a.rung); CP.save(st)
            msg = (f"cue voiced ({r['strength']}); issue the BOLD line verbatim, stage rung {r['rung']} ({r['rung_name']}) from the seed (DM-only facts)" if r["cue_line"] else
                   f"rung {r['rung']} ({r['rung_name']}) delivered; the bold line was already voiced, do not repeat it; stage the seed (DM-only facts)")
            return res(True, msg, dm("companion_cue", id=cid, scene_seed=r["scene_seed"], place=r["place"], watch_for=r["watch_for"], perk_preview=r["perk_preview"], roll=r["roll"], strength=r["strength"], rung=r["rung"], rung_name=r["rung_name"]),
                       cue_line=r["cue_line"], neutral_line=r["neutral_line"])
        if act == "bond":
            if not cid:
                return res(False, "usage: companion bond <id> [event <kind> | perk [--use] | mood | list] [--note T] [--delta N]")
            sub, kind = (a.value or "show"), a.kind
            if sub == "event":
                if not kind:
                    return res(False, "usage: companion bond <id> event <kind>; kinds: " + ", ".join(st["bond_events"]))
                r = CP.bond_event(st, cid, kind, now, note=a.note, delta=a.delta); CP.save(st)
                return res(True, f"{cid}: {kind} logged (DM-only detail in facts)", dm("companion_bond", **r))
            if sub == "perk":
                r = CP.perk(st, cid, now, use=a.use); CP.save(st)
                return res(True, f"{cid} perk " + ("USED" if r.get("used") else "available" if r["available"] else "not available") + " (DM-only)", dm("companion_perk", **r))
            c, s = CP._c(st, cid)
            return res(True, f"{cid} bond (DM-only)", dm("companion_bond_state", id=cid, bond=s["bond"], bond_word=CP.bond_word(s["bond"]), mood=CP.mood_word(s["mood"]), status=s["status"], flags=s["flags"], blockers=CP.promote_blockers(st, cid), events=s["events"][-10:], agenda=c["agenda"], join_condition=c["join_condition"]))
        if act == "promote":
            if not cid:
                return res(False, "usage: companion promote <id> [--pc-level N] [--force]")
            r = CP.promote(st, cid, a.pc_level or CP.pc_level_now(), force=a.force); CP.save(st)
            return res(True, f"{cid} promoted to a full companion at level {r['level']}; sheet written", dm("companion_promote", **r), player_roster=CP.player_roster(st))
        if act == "level":
            lv = a.pc_level or CP.pc_level_now()
            r = CP.relevel(st, lv)
            lk = CP.relevel_linked(st, lv)            # FB-55: a companion and a companion ALWAYS track the hero's level
            CP.save(st)
            chk = CP.level_link_check(st=st)
            return res(chk["ok"] and not lk["blocked"], f"companions re-leveled to track the hero ({len(r)} pool companion(s)); level link: " + ("OK, the hero/a companion/a companion all level %s" % lv if chk["ok"] and not lk["blocked"] else "BROKEN, see facts"),
                       dm("companion_level", changes=r, linked=lk, link_check=chk))
        if act == "level-check":
            chk = CP.level_link_check(st=st)
            return res(chk["ok"], "level link OK: the hero, a companion and a companion are the same level" if chk["ok"] else f"LEVEL LINK BROKEN: {chk['diverged'] or chk['missing']}", dm("companion_level_check", **chk))
        if act == "watch":
            if not a.text:
                return res(False, "usage: companion watch --text \"the player's words\"")
            CP.tick(st, now)
            r = CP.mention(st, a.text, now); CP.save(st)
            try:                                  # FB-61: dictation-tolerant name resolver; REPORT ONLY, never applied silently
                import canon as CN
                cr = CN.resolve_text(a.text)
                cm = [{k: m[k] for k in ("text", "id", "name", "confidence", "needs_confirmation", "reasons")} for m in cr["matches"]]
            except Exception:
                cm = []
            conf = [m for m in cm if m["needs_confirmation"]]
            return res(True, f"watch: {len(r)} mention(s) logged as engagement (DM-only)" + (f"; {len(conf)} dictated name(s) need confirmation (see canon_resolve)" if conf else ""),
                       dm("companion_watch", events=r) + (dm("canon_resolve", matches=cm, note="low-confidence matches are NOT applied; confirm with the player before treating them as a character") if cm else []))
        if act == "status":
            CP.tick(st, now); CP.save(st)
            v = CP.status_view(st, now, dm=a.dm_view)
            return res(True, "companions (player-safe roster)" if not a.dm_view else "companions (DM detail in facts)", dm("companion_dm", **{k: x for k, x in v.items() if k not in ("roster", "permanent_roster")}) if a.dm_view else [], roster=v["roster"], permanent_roster=v["permanent_roster"])
    except CP.CompanionError as e:
        return res(False, f"ERROR: {e}")
    return res(False, f"unknown companion action {act}")


def cmd_chronicle(ctx, a):
    """FB-44: the living book. build | status | note | check. Player-visible sources only; dials from table-settings; --publish applies the privacy rules."""
    import chronicle as CH
    def res(ok, summary, facts=None, **kw):
        print(json.dumps({"ok": ok, "command": "chronicle", "summary": summary, "facts": facts or [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
        return 0 if ok else 2
    try:
        act = a.action
        if act == "build":
            r = CH.build(a.scope, since=a.since, perspective=a.perspective or settings.get("chronicle_perspective"), pov=a.pov, out=a.out, publish=a.publish, player_label=a.player_label, use_chat=not a.no_chat)
            if not r["ok"]:
                return res(False, "publish refused: redaction check failed (nothing written)", violations=r.get("redaction_violations"))
            return res(True, f"chronicle built: {r['chapters']} chapters, {r['beats']} beats ({r['perspective']}{', publish-safe' if r['publish'] else ''})", build=r)
        if act == "status":
            return res(True, "chronicle status", status=CH.status(a.scope))
        if act == "note":
            if not a.text:
                return res(False, "usage: chronicle note --text '...' [--tag reaction|romance|violence|banter|decision]")
            return res(True, "chronicle note stored (not in the event log)", note=CH.add_note(a.scope or __import__("scope").active(), a.text, a.tag or "note"))
        if act == "check":
            if not a.file:
                return res(False, "usage: chronicle check --file PATH")
            v = CH.redaction_check(open(a.file, encoding="utf8").read())
            return res(not v, "clean" if not v else f"{len(v)} violation(s)", violations=v)
    except (ValueError, OSError) as e:
        return res(False, f"ERROR: {e}")
    return res(False, f"unknown chronicle action {a.action}")


def cmd_reactive(ctx, a):
    """FB-50: reactive companions (demo_harbor ONLY, everything DM-only). status | interject | approval <id> [event KIND | set N | show] | history <id> | pivot <id> on|off|check | impression <id> | profile <id> [set AXIS N | mood N | talk N] | tick | sync | init."""
    import reactive as RX, scope as _sc
    def res(ok, summary, facts=None, **kw):
        print(json.dumps({"ok": ok, "command": "reactive", "summary": summary, "facts": facts or [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
        return 0 if ok else 2
    if not RX.gated():
        return res(False, f"reactive is only available in the campaign scope {RX.SCOPE_ID!r} (active scope: {_sc.active()!r})")
    g, combat, day = {}, False, 0
    try:
        import cli_v2
        pst, g = cli_v2.sess_of(ctx).peek()
        combat = bool((ctx.st.get("encounter") or {}).get("active")) if hasattr(ctx, "st") else bool((pst.get("encounter") or {}).get("active"))
        day = int(g.get("t", 0) // 86400)
    except Exception:
        pass
    if getattr(a, "t", None) is not None:
        day = int(a.t // 86400)
    act, cid = a.action, (a.target or "").lower() or None
    dm = lambda typ, **kw: [dict(kw, type=typ, dm_only=True)]
    try:
        if act == "init":
            existed = RX.exists()
            st = RX.load()
            out = {"created": not existed}
            if getattr(a, "patch_crewmotives", False):
                out["crewmotives"] = RX.apply_crewmotive_patch()
            return res(True, "reactive companions " + ("already seeded" if existed else "seeded") + " (DM-only)", dm("reactive_init", **out, companions=list(st["companions"])))
        st = RX.load()
        rl = RX.roller()
        if act == "sync":
            added = RX.sync_companions(st); RX.save(st)
            return res(True, f"reactive sync: {len(added)} promoted companion(s) added", dm("reactive_sync", added=added))
        if act == "status":
            return res(True, "reactive companions (DM-only detail in facts)", dm("reactive_status", companions=RX.status_view(st, dm=a.dm_view), combat=combat, rule="combat is never autopilot"))
        if act == "tick":
            r = RX.tick(st, rl, day); RX.save(st)
            return res(True, "reactive daily tick", dm("reactive_tick", **r))
        if act == "interject":
            ahead = list(RX.parse_tags(getattr(a, "ahead", None) or "").keys()) + RX.plot_projection(g)
            pk = RX.beat(st, rl, tags=getattr(a, "tags", None) or "", text=getattr(a, "text", None) or "", ahead=ahead, combat=bool(getattr(a, "combat", False)) or combat, day=day, cap=getattr(a, "max", None), only=cid)
            RX.save(st)
            return res(True, f"{len(pk['lines'])} interjection line(s) offered (DM-only packet; the narrator may voice them, bounded)", [pk])
        if act in ("approval", "history", "impression", "pivot", "profile"):
            if not cid:
                return res(False, f"usage: reactive {act} <companion id>")
            c = RX.comp(st, cid)
        if act == "approval":
            sub = a.value or "show"
            if sub == "event":
                if not a.kind:
                    return res(False, "usage: reactive approval <id> event <kind> [--actor X] [--note T]; kinds: " + ", ".join(sorted(RX.lib()["events"])))
                r = RX.apply_event(st, rl, cid, a.kind, actor=getattr(a, "actor", None) or RX.default_actor(), day=day, note=getattr(a, "note", "") or "", delta=getattr(a, "delta", None))
                RX.save(st)
                return res(True, f"{cid}: {a.kind} {r['delta']:+d} (now {r['approval_word']}; DM-only)", dm("reactive_approval", **r))
            if sub == "set":
                if getattr(a, "delta", None) is None:
                    return res(False, "usage: reactive approval <id> set --delta N  (sets approval toward the player to N)")
                c["approval"] = max(-100, min(100, int(a.delta))); RX._log(st, "owner_set", f"{cid}: approval set to {c['approval']} by owner", id=cid); RX.save(st)
                return res(True, f"{cid} approval set (owner)", dm("reactive_approval_set", id=cid, approval_word=RX.approval_word(c["approval"])))
            return res(True, f"{cid} approval {RX.approval_word(c['approval'])} (DM-only)", dm("reactive_approval_show", id=cid, approval=c["approval"], approval_word=RX.approval_word(c["approval"]), toward=c["toward"], mood=RX.mood_of(st, cid), tune=RX.tune(st, cid)))
        if act == "history":
            return res(True, f"{cid} memory (last {a.n})", dm("reactive_history", id=cid, entries=RX.history(st, cid, a.n), impression=RX.impression(st, cid)))
        if act == "impression":
            return res(True, f"{cid} impression of the DM (DM-only)", dm("reactive_impression", **RX.impression(st, cid)))
        if act == "pivot":
            sub = (a.value or "").lower()
            if sub == "check":
                return res(True, "pivot check (advisory)", dm("reactive_pivot_check", **RX.check_in_character(st, cid, RX.parse_tags(getattr(a, "tags", None) or ""))))
            if sub not in ("on", "off"):
                return res(True, f"{cid} controller: {RX.controller(st, cid, combat)}", dm("reactive_pivot_state", id=cid, pivot=c["pivot"], controller=RX.controller(st, cid, combat), rule=RX.pivot_rules(c["pivot"])))
            r = RX.pivot(st, cid, sub == "on"); RX.save(st)
            return res(True, f"{cid} pivot {sub.upper()}: " + ("the DM commands this companion" if sub == "on" else "autopilot resumes outside combat"), dm("reactive_pivot", **r))
        if act == "profile":
            sub = (a.value or "show").lower()
            if sub in ("set", "mood", "talk"):
                n = a.delta
                if n is None:
                    return res(False, "usage: reactive profile <id> set --axis AXIS --delta N | mood --delta N | talk --delta N")
                r = RX.profile_set(st, cid, axis=getattr(a, "axis", None) if sub == "set" else None, weight=n, mood_base=n if sub == "mood" else None, talkativeness=n if sub == "talk" else None, note=getattr(a, "note", "") or "")
                RX.save(st)
                return res(True, f"{cid} profile shifted by owner", dm("reactive_profile_set", **r))
            return res(True, f"{cid} profile (DM-only)", dm("reactive_profile", id=cid, profile=c["profile"]))
    except RX.ReactiveError as e:
        return res(False, str(e))
    return res(False, f"unknown reactive action {act}")


def _affinity_resonance(AF, st, a, act, cid, now, res, dm, csv):
    """FB-82/83 sub-actions (DM-only): share <a> <b> | pairings | vector [id] [axis value [--owner]] | second-partner <id> <other> | species <id> [species attitude [--intensity N] [--note why]] |
    witness <skill> --dc N --success yes|no --mod M --present a,b [--nat N] | bond-strip on|off."""
    import resonance as RS
    rs = RS.load()
    day = int(now // 86400)
    try:
        if act == "bond-strip":
            import settings
            _v = (a.target or a.value or "").lower()
            if _v not in ("on", "off"):
                return res(True, f"bond-strip is {settings.get('bond_strip')} (use `affinity bond-strip on|off`)", [])
            settings.set_value("bond_strip", _v)
            return res(True, f"bond strip {_v}", [])
        if act == "share":
            if not cid or not a.value:
                return res(False, "usage: affinity share <a> <b>")
            r = RS.share(st, rs, cid, a.value.lower())
            return res(True, f"{r['a']} / {r['b']}: {r['share_a']:.0f}-{r['share_b']:.0f} ({r['band']}) (DM-only)", dm("affinity_share", **r))
        if act == "roster":
            r = RS.premap(st, rs); RS.save(rs)
            rows = {k: {"name": v["name"], "active": RS.is_active(rs, k), "species": v["species_tags"], "in_affinity": k in st["companions"]} for k, v in RS.roster_map(st).items()}
            return res(True, f"roster pre-mapped: {r['roster']} companions, {len(r['dormant'])} dormant (DM-only; nothing here is player-visible)", dm("affinity_roster", premap=r, roster=rows))
        if act == "pairings":
            ids = csv(a.target) if a.target else None
            return res(True, "pairings (DM-only)", dm("affinity_pairings", pairs=RS.pairings(st, rs, ids), director=RS.director_items(st, rs)))
        if act == "vector":
            if cid and a.value and a.kind is not None:
                RS.set_vector(rs, cid, a.value, a.kind, owner=bool(getattr(a, "owner", False)))
                RS.save(rs)
            elif RS.ensure_vectors(st, rs):
                RS.save(rs)
            return res(True, "personality vectors (DM-only)", dm("affinity_vectors", **RS.vectors_view(st, rs, [cid] if cid else None)))
        if act == "second-partner":
            if not cid or not a.value:
                return res(False, "usage: affinity second-partner <who learns> <other partner>")
            r = RS.second_partner_event(st, rs, cid, a.value.lower(), now)
            AF.save(st); RS.save(rs)
            return res(True, f"{cid} learns of {a.value}: " + (f"grievance {r.get('grievance', 0)}" if r.get("applied") else r.get("why", "")) + " (DM-only)", dm("affinity_second_partner", **r))
        if act == "species":
            if cid and a.value and a.kind:
                rec = RS.set_species_attitude(rs, cid, a.value, a.kind, getattr(a, "delta", None) or 1.0, getattr(a, "note", "") or "")
                RS.save(rs)
                return res(True, f"{cid}: {a.value} {a.kind}", dm("affinity_species", id=cid, species=a.value, **rec))
            return res(True, "species attitudes (DM-only)", dm("affinity_species_all", species=rs.get("species", {})))
        if act == "witness":
            if not cid or getattr(a, "dc", None) is None:
                return res(False, "usage: affinity witness <skill> --dc N --success yes|no --mod ACTOR_SKILL_MOD --present companion,a companion [--nat N]  (camp companions react only this way, after `companion watch --text`)")
            ev = RS.manual_witness(st, rs, cid, a.dc, str(getattr(a, "success", "no")).lower() in ("yes", "y", "true", "1", "pass"), int(getattr(a, "mod", 0) or 0), csv(a.present), day, natural=getattr(a, "nat", None))
            AF.save(st); RS.save(rs)
            return res(True, f"{len(ev)} witness reaction(s) (DM-only)", dm("affinity_witness", events=ev))
    except (ValueError, KeyError) as e:
        return res(False, str(e))
    return res(False, f"unknown affinity action {act}")


def cmd_affinity(ctx, a):
    """FB-56: affinity, voice and romance (demo_harbor ONLY; DM-only except `status`/`player`, which show vague warmth WORDS only). init | status [--dm-view] | show <id> | tags | decide --tags .. --text .. |
    due [--scene-tags ..] | ack <id> heeded|explained|dismissed | advance <id> <flirt|kiss|intimacy|commit> | respond <id> accept|decline|defer | consent <id> | bond <id> <kind> | rest | flag <id> <flag> on|off |
    nudge <id> <measure> --delta N | enable|disable <id> | sync | relationship <id> end | player | tick."""
    import affinity as AF, scope as _sc
    def res(ok, summary, facts=None, **kw):
        print(json.dumps({"ok": ok, "command": "affinity", "summary": summary, "facts": facts or [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
        return 0 if ok else 2
    if not AF.gated():
        return res(False, f"affinity is only available in the campaign scope {AF.SCOPE_ID!r} (active scope: {_sc.active()!r})")
    now, combat = getattr(a, "t", None), False
    try:
        import cli_v2
        pst, g = cli_v2.sess_of(ctx).peek()
        if now is None:
            now = int(g["t"])
        combat = bool((ctx.st.get("encounter") or {}).get("active")) if hasattr(ctx, "st") else bool((pst.get("encounter") or {}).get("active"))
    except Exception:
        pass
    if now is None:
        try:
            import companion as CP
            now = CP.underway_t()
        except Exception:
            now = 0
    if getattr(a, "combat", False):
        combat = True
    act, cid = a.action, (a.target or "").lower() or None
    csv = lambda s: [x.strip().lower() for x in (s or "").split(",") if x.strip()]
    dm = lambda typ, **kw: [dict(kw, type=typ, dm_only=True)]
    try:
        st = AF.load()
        rl = None
        def R():
            nonlocal rl
            rl = rl or AF.roller()
            return rl
        if act == "init":
            added = AF.merge_seed(st)
            AF.save(st)
            return res(True, f"affinity ready ({len(st['companions'])} companions; {len(added)} added this call; DM-only)", dm("affinity_init", companions=list(st["companions"]), added=added))
        if act == "tags":
            L = AF.lib()
            return res(True, f"{len(L['tags'])} decision tags, {len(L['axes'])} value axes (DM-only)", dm("affinity_tags", tags={k: {x: y for x, y in v.items() if not x.startswith('_') and y} for k, v in L["tags"].items()}, axes=L["axes"]))
        if act in ("status", "player"):
            if getattr(a, "dm_view", False) and act == "status":
                AF.tick(st, now)
                return res(True, "affinity (DM detail in facts)", dm("affinity_status", companions=AF.dm_view(st, t=now), turn=st["turn"], dial_romance=AF.dial_romance()), player=AF.player_view(st))
            return res(True, "company: " + ("; ".join(f"{r['name'].split()[0]} {r['warmth']}" for r in AF.player_view(st)) or "(nobody yet)"), [], player=AF.player_view(st))
        if act == "show":
            if not cid:
                return res(False, "usage: affinity show <id>")
            AF.comp(st, cid)
            v = AF.dm_view(st, cid, now)[0]
            c = st["companions"][cid]
            return res(True, f"{cid} affinity (DM-only)", dm("affinity_show", view=v, love=c.get("love", {}), values=c["values"], recent=c["reactions"][-8:], queue=c["queue"], concerns=c["concerns"]))
        if act == "decide":
            d = AF.decide(st, R(), tags=getattr(a, "tags", None) or "", text=getattr(a, "text", None) or "", t=now, present=csv(a.present) if getattr(a, "present", None) else None,
                          involving=csv(getattr(a, "involving", None)), kind=getattr(a, "decision_kind", None) or "decision", weight=float(a.weight if getattr(a, "weight", None) is not None else 1.0),
                          note=getattr(a, "note", "") or "", chronicle=not getattr(a, "no_chronicle", False))
            AF.save(st)
            try:                                                           # FB-82: the PC's personality vector drifts (slow moving average) from his choices
                import resonance as _RS
                _rs = _RS.load(); _RS.pc_drift(_rs, d); _RS.save(_rs)
            except Exception:
                pass
            sm = "; ".join(f"{r['id']} {r['kind']}" + (f" x{r['intensity']}" if r["intensity"] else "") for r in d["reactions"])
            return res(True, f"decision {d['id']} logged: {sm or 'nobody present'} (DM-only)", dm("affinity_decision", **d))
        if act == "due":
            pk = AF.due(st, None if a.peek else R(), now, scene_tags=getattr(a, "scene_tags", None), text=getattr(a, "text", None) or "", situation=csv(getattr(a, "situation", None)),
                        skip=csv(getattr(a, "skip", None)), peek=bool(a.peek), combat=combat)
            if not a.peek:
                AF.save(st)
            return res(True, f"{len(pk['items'])} voice item(s) due" + (" (peek: nothing committed)" if a.peek else "") + " (DM-only)", dm("affinity_due", **pk))
        if act == "ack":
            how = (a.value or "").lower()
            if not cid or not how:
                return res(False, "usage: affinity ack <id> heeded|explained|dismissed [--note TOPIC]")
            r = AF.acknowledge(st, cid, how, topic=getattr(a, "note", None) or None, t=now)
            AF.save(st)
            return res(True, f"{cid}: concern {how}", dm("affinity_ack", **r))
        if act == "advance":
            lv = (a.value or "").lower()
            if not cid or not lv:
                return res(False, "usage: affinity advance <id> flirt|kiss|intimacy|commit [--situation private,romantic_setting,...]")
            r = AF.advance(st, R(), cid, lv, now, situation=csv(getattr(a, "situation", None)), note=getattr(a, "note", "") or "")
            AF.save(st)
            return res(r["outcome"] not in ("blocked",), f"{cid} {lv}: {r['outcome']}" + (f" ({r['reason']})" if r.get("reason") else "") + " (DM-only)", dm("affinity_advance", **r))
        if act == "respond":
            how = (a.value or "").lower()
            if not cid or not how:
                return res(False, "usage: affinity respond <id> accept|decline|defer")
            r = AF.respond(st, R(), cid, how, now, situation=csv(getattr(a, "situation", None)))
            AF.save(st)
            return res(r["outcome"] != "blocked", f"{cid}: {r['outcome']} (DM-only)", dm("affinity_respond", **r))
        if act == "consent":
            if not cid:
                return res(False, "usage: affinity consent <id> [--situation ...]")
            r = AF.consent_check(AF.comp(st, cid), csv(getattr(a, "situation", None)))
            return res(r["ok"], f"consent gate for {cid}: " + ("clear" if r["ok"] else "BLOCKED " + ", ".join(r["blockers"])), dm("affinity_consent", id=cid, **r))
        if act == "bond":
            if not cid or not a.value:
                return res(False, "usage: affinity bond <id> <kind>; kinds: " + ", ".join(AF.lib()["bonding"]))
            r = AF.bond(st, cid, a.value.lower(), now, note=getattr(a, "note", "") or "")
            AF.save(st)
            return res(True, f"{cid}: bonding '{a.value}' logged", dm("affinity_bond", **r))
        if act == "rest":
            r = AF.rest_offer(st, R(), now, rest_kind=(a.value or "long"), watch=csv(getattr(a, "watch", None)), situation=csv(getattr(a, "situation", None)))
            AF.save(st)
            return res(True, "rest talk: " + (f"{r['offer']['id']} seeks a {r['offer']['scene']} scene" if r["offer"] else r.get("why", "none")) + " (DM-only)", dm("affinity_rest", **r))
        if act == "flag":
            if not cid or not a.value:
                return res(False, "usage: affinity flag <id> <flag> [on|off]; blocking flags: " + ", ".join(AF.lib()["consent_blockers"]))
            r = AF.set_flag(st, cid, a.value.lower(), (a.kind or "on").lower() not in ("off", "0", "false", "no"))
            AF.save(st)
            return res(True, f"{cid}: {a.value} {'ON' if r['on'] else 'off'}" + (" (blocks romance)" if r["blocks_romance"] and r["on"] else ""), dm("affinity_flag", **r))
        if act == "nudge":
            if not cid or not a.value or (a.delta is None and getattr(a, "to", None) is None):
                return res(False, "usage: affinity nudge <id> <measure> --delta N | --to N [--note ..]")
            r = AF.nudge(st, cid, a.value.lower(), delta=a.delta, to=getattr(a, "to", None), note=getattr(a, "note", "") or "")
            AF.save(st)
            return res(True, f"{cid}: {r['measure']} owner-set (DM-only)", dm("affinity_nudge", **r))
        if act in ("enable", "disable"):
            if not cid:
                return res(False, f"usage: affinity {act} <id>")
            import resonance as _RS                                        # FB-84: dormant roster; a NEW companion is switched on only after the join conference (FB-72)
            _rs = _RS.load()
            if act == "enable":
                _bl = _RS.activation_blockers(_rs, cid, st, bool(getattr(a, "conference_held", False)), _RS.companion_status(cid))
                if _bl and not getattr(a, "force", False):
                    return res(False, f"cannot enable {cid}: " + "; ".join(_bl), dm("affinity_enable_blocked", id=cid, blockers=_bl))
            r = AF.enable(st, cid, act == "enable")
            _RS.premap(st, _rs); _RS.set_active(_rs, cid, act == "enable", bool(getattr(a, "conference_held", False)))
            AF.save(st); _RS.save(_rs)
            return res(True, f"{cid} {act}d", dm("affinity_enable", **r))
        if act == "sync":
            r = AF.sync(st)
            AF.save(st)
            return res(True, f"sync: tracking {r['tracking']} enabled {r['enabled']}", dm("affinity_sync", **r))
        if act == "relationship":
            r = AF.relationship(st, cid, (a.value or "").lower(), now)
            AF.save(st)
            return res(True, f"{cid}: relationship {a.value}", dm("affinity_relationship", **r))
        if act == "tick":
            r = AF.tick(st, now)
            AF.save(st)
            return res(True, "affinity tick", dm("affinity_tick", **r))
        if act in ("share", "vector", "second-partner", "species", "witness", "bond-strip", "pairings", "roster"):
            return _affinity_resonance(AF, st, a, act, cid, now, res, dm, csv)
        if act == "export":
            p = AF.export_player(st)
            return res(True, f"player-safe file written: {p}", [])
    except AF.AffinityError as e:
        return res(False, str(e))
    return res(False, f"unknown affinity action {act}")


def cmd_offscreen(ctx, a):
    """FB-42: autopilot PC pursues its OWNER'S agenda; engine rolls reactions/complications (scope demo_harbor ONLY; DM-only except 'reveal'). status | tick | reveal | profile | silent | agenda | review."""
    import offscreen as OS, scope as _sc
    def res(ok, summary, facts=None, **kw):
        print(json.dumps({"ok": ok, "command": "offscreen", "summary": summary, "facts": facts or [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
        return 0 if ok else 2
    if not OS.gated():
        return res(False, f"offscreen is only available in the campaign scope {OS.SCOPE_ID!r} (active scope: {_sc.active()!r})")
    st = OS.load()
    act, pid = a.action, ""
    try:
        if act == "status":
            pend = OS.pending(st)
            return res(True, f"offscreen: {len(pend)} pending, {sum(1 for e in st['events'] if e['status'] == 'revealed')} revealed, {sum(1 for e in pend if e['needs_review'])} need the co-DM (DM-only detail in facts)",
                       [{"type": "offscreen_status", "dm_only": True, "owner_absent": OS.owner_absent(), "silent": {k: bool(v.get("silent")) for k, v in st["profiles"].items()},
                         "next_due": {k: OS.when_label(v) for k, v in st["next_due"].items()}, "pending": pend}])
        if act == "tick":
            import cli_v2
            sess = cli_v2.sess_of(ctx)
            t = int(sess.peek()[1]["t"])
            ev = OS.tick(st, a.target or pid, sess.roller, t, kind=a.kind)
            OS.save(st)
            return res(True, f"offscreen tick: {ev['id']} created ({ev['kind']}, {ev['tier']}); DM-only detail in facts", [dict(ev, type="offscreen_event", dm_only=True)])
        if act == "reveal":
            out = OS.reveal(st, a.target or "latest", a.value or pid)
            OS.save(st)
            dm = [dict(type="offscreen_reveal_dm", dm_only=True, id=e["id"], what_happened=e["what_happened"], needs_review=e["needs_review"]) for e in st["events"] if e["id"] in [o["id"] for o in out]]
            return res(True, f"revealed {len(out)} event(s); narrator voices them in 000c voice", [{"type": "offscreen_reveal", "events": out}] + dm)
        if act == "profile":
            pid = a.target or pid
            if a.set:
                OS.set_profile(st, pid, a.set); OS.save(st)
            return res(True, f"profile {pid} (DM-only detail in facts)", [{"type": "offscreen_profile", "dm_only": True, "id": pid, "profile": OS.profile(st, pid)}])
        if act == "agenda":
            r = OS.agenda_cmd(st, a.target or pid, a.value or "list", text=a.text or "", themes=a.themes); OS.save(st)
            return res(True, f"agenda {a.target or pid}: {a.value or 'list'} (DM-only detail in facts)", [dict(r, type="offscreen_agenda", dm_only=True)])
        if act == "review":
            return res(True, "offscreen review for the owner (DM-only detail in facts)", [{"type": "offscreen_review", "dm_only": True, "events": OS.review(st, a.target or pid)}])
        if act == "silent":
            if a.value not in ("on", "off"):
                return res(False, "usage: offscreen silent <id> on|off")
            OS.profile(st, a.target or pid)["silent"] = a.value == "on"; OS._log(st, "silent", f"{a.target or pid} silent {a.value}"); OS.save(st)
            return res(True, f"{a.target or pid} silent {a.value}: " + ("no on-screen presence unless the narrator brings him in" if a.value == "on" else "may act and speak on-screen (autopilot brief applies)"))
    except OS.OffscreenError as e:
        return res(False, f"ERROR: {e}")
    return res(False, f"unknown offscreen action {act}")


@with_rules
def cmd_board_set(ctx, a):
    enc = ctx.rules.enc
    ex = enc.setdefault("board", {})
    cells = [x.strip().upper() for x in a.cells.split(",") if x.strip()]
    for c in cells:
        grid.parse(c)
    if a.kind == "hazard":
        ex.setdefault("hazards", {}).update({c: a.name or "hazard" for c in cells})
    elif a.kind == "obscured":
        ex["obscured"] = sorted(set(ex.get("obscured", [])) | set(cells))
    elif a.kind == "object":
        ex.setdefault("objects", {}).update({c: {"sym": (a.sym or "*")[:1], "name": a.name or "object"} for c in cells})
    elif a.kind == "choke":
        ex["chokepoints"] = sorted(set(ex.get("chokepoints", [])) | set(cells))
    elif a.kind == "boss":
        ex["boss"] = a.cells
    elif a.kind == "clear":
        ex.clear()
    return {"summary": f"board {a.kind}: {a.cells}", "facts": []}


@read_only
def cmd_log(ctx, a):
    log = dice.AuditLog()
    if a.verify:
        ok, msg = log.verify()
        ok2, msg2 = ctx.store.events().verify()
        return {"ok": ok and ok2, "summary": f"audit log: {msg}; running log: {msg2}", "facts": []}
    if a.encounter or a.events:
        ev = ctx.store.events()
        rows = ev.query(encounter=a.encounter, kind=a.kind, narrator=not a.dm, last=a.last)
        return {"summary": f"{len(rows)} running-log events", "facts": [], "records": rows}
    recs = log.read(last=a.last, kind=a.kind)
    if not a.dm:
        recs = [r for r in recs if r.get("kind") not in ("ai", "mood")]
    return {"summary": f"{len(recs)} log records", "facts": [], "records": recs}


def cmd_undo(ctx, a):
    ok, msg = ctx.store.undo()
    ctx.setup(ctx.store.load())
    ctx.roller.log.append({"kind": "undo", "who": "dm", "msg": msg})
    return emit(ctx, "undo-last", {"ok": ok, "summary": msg + " (dice audit log is append-only: earlier rolls stay on record)"})


@with_rules
def cmd_override(ctx, a):
    """Human override: the DM/DM decides an outcome the engine cannot (or should not). Always logged with the reason."""
    c = ctx.rules.c(a.id)
    changes = []
    for kv in a.set or []:
        k, v = kv.split("=")
        if k in ("hp", "temp_hp", "ac", "max_hp"):
            c[k] = int(v); changes.append(f"{k}={v}")
        elif k == "pos":
            c["pos"] = v; changes.append(f"pos={v}")
        elif k in ("fled", "dead", "surrendered", "hidden_form", "stable"):
            c[k] = v.lower() in ("1", "true", "yes"); changes.append(f"{k}={v}")
        else:
            raise R.RulesError(f"override can set hp, temp_hp, max_hp, ac, pos, fled, dead, surrendered, hidden_form, stable (not {k})")
    for cn in a.add_condition or []:
        ctx.rules.add_condition(c, cn, source="override", ends="manual"); changes.append(f"+{cn}")
    for cn in a.remove_condition or []:
        ctx.rules.remove_condition(c, cn); changes.append(f"-{cn}")
    __import__("npc").sync_location(c)
    ctx.roller.log.append({"kind": "override", "who": "dm", "target": c["id"], "changes": changes, "reason": a.reason, "ruling_topic": a.topic})
    return {"ok": True, "facts": [{"type": "override", "target": c["id"], "changes": changes, "reason": a.reason}], "summary": f"DM override on {c['name']}: {', '.join(changes)} ({a.reason})"}


@read_only
def cmd_monster(ctx, a):
    m = monsters.get(a.name)
    return {"summary": f"{m['name']} AC {m['ac']} HP {m['hp']} CR {m['cr']}", "facts": [], "monster": m}


@read_only
def cmd_tactics(ctx, a):
    profs, by = AI.load_profiles()
    if a.action == "list":
        return {"summary": ", ".join(sorted(profs)), "facts": []}
    p = profs[a.id]
    if a.action == "show":
        return {"summary": f"profile {a.id} (DM-ONLY; do not read to players)", "facts": [], "profile": {k: v for k, v in p.items() if k != "_path"}}
    if a.action == "set":
        path = p["_path"]
        import shutil, datetime
        shutil.copy2(path, path + ".bak-" + datetime.date.today().strftime("%Y%m%d"))
        d = dice.read_json(path)
        cur = d
        keys = a.path.split(".")
        for k in keys[:-1]:
            cur = cur.setdefault(k, {})
        cur[keys[-1]] = json.loads(a.value)
        dice.write_json(path, d)
        ctx.roller.log.append({"kind": "override", "who": "dm", "target": f"tactics:{a.id}", "changes": [f"{a.path}={a.value}"], "reason": a.reason or "tactics edit"})
        return {"summary": f"{a.id}: {a.path} = {a.value} (backup written)", "facts": []}


# ---- pack commands
def pack_of(ctx):
    return P.load(P.pstate(ctx.st)["id"])


@read_only
def cmd_pack_list(ctx, a):
    return {"summary": ", ".join(P.list_packs()) or "no packs", "facts": []}


@read_only
def cmd_pack_from_seed(ctx, a):
    """Build engine/packs/<name>/ from a SEALED landing seed. Prints only that it worked (never the seed)."""
    seed = packgen.load_seed(a.seed)
    pk = packgen.build(seed, roller=ctx.roller, name=a.name)
    probs = P.validate(pk)
    d = packgen.write(pk)
    return {"ok": not probs, "facts": [], "summary": f"pack '{pk['id']}' built from sealed seed #{seed['roll_id']} at level {pk['level']} ({len(pk['encounters'])} encounters); contents are DM-only"
            + (f"; PROBLEMS: {probs}" if probs else "; validated OK"), "pack_name": pk["id"]}


@with_rules
def cmd_pack_load(ctx, a):
    pk = P.activate(ctx.st, a.name)
    if a.level:
        P.pstate(ctx.st)["level"] = a.level
    probs = P.validate(pk)
    if ctx.st.get("encounter"):
        P.apply_map(ctx.st["encounter"], pk)
    return {"ok": not probs, "facts": [], "summary": f"pack '{a.name}' loaded" + (f"; PROBLEMS: {probs}" if probs else "; validated OK") + "; use `pack-show` for the player brief", "dm": probs}


@read_only
def cmd_pack_show(ctx, a):
    name = a.name or (ctx.st["campaign"].get("pack") or {}).get("id")
    if not name:
        raise R.RulesError("name a pack or load one")
    if a.dm:
        pk = P.load(name)
        return {"summary": "DM VIEW (secrets): do not relay", "facts": [], "pack": pk}
    return {"summary": P.brief(name), "facts": []}


@read_only
def cmd_pack_validate(ctx, a):
    probs = P.validate(P.load(a.name))
    return {"ok": not probs, "summary": "pack valid" if not probs else f"{len(probs)} problem(s)", "facts": [], "problems": probs}


def spawn_into(ctx, pk, enc_id, party_size=None):
    """Spawn a pack encounter; if the fight is running, new creatures roll initiative and join the order."""
    made = P.spawn(ctx.rules, pk, ctx.st, enc_id, party_size=party_size)
    enc = ctx.rules.enc
    try:
        import looks
        for cid in made:
            looks.ensure(enc["combatants"][cid])                            # FB-22
    except Exception:
        pass
    if enc["initiative_done"]:
        cur = ctx.rules.current()
        for cid in made:
            c = enc["combatants"][cid]
            c["initiative"] = ctx.roller.d20(c["initiative_bonus"], who=cid, context="initiative (spawned)")["total"]
            c["init_tiebreak"] = c["abilities"]["dex"]["score"] * 100
            enc["order"].append(cid)
        enc["order"].sort(key=lambda i: (-enc["combatants"][i]["initiative"], -enc["combatants"][i].get("init_tiebreak", 0)))
        if cur: enc["turn_index"] = enc["order"].index(cur["id"])
    return made


def visible_summary(rules, ids):
    from collections import Counter
    names = Counter(rules.c(i)["name"].rsplit(" ", 1)[0] if rules.c(i)["name"].split()[-1].isdigit() else rules.c(i)["name"] for i in ids if not rules.c(i).get("hidden_form"))
    return ", ".join(f"{n} x{k}" if k > 1 else n for n, k in names.items())


@with_rules
def cmd_pack_spawn(ctx, a):
    pk = pack_of(ctx)
    made = spawn_into(ctx, pk, a.encounter, a.party_size)
    vis = visible_summary(ctx.rules, made)
    return {"ok": True, "facts": [{"type": "spawned", "dm_only": True}], "summary": f"in play: {vis or 'nothing visible'}", "dm": made}


@with_rules
def cmd_enter_area(ctx, a):
    """The party arrives in an area: show its public description and bring that area's (not yet spawned) encounters into play."""
    pk = pack_of(ctx)
    ps = P.pstate(ctx.st)
    area = pk["map"]["areas"][a.area]
    made = []
    for eid, e in pk["encounters"].items():
        if e["area"] == a.area and e.get("spawn_on", "area") == "area" and not e.get("optional") and eid not in ps["spawned"]:
            made += spawn_into(ctx, pk, eid)
    if a.area not in ps["visited"]:
        ps["visited"].append(a.area)
    vis = visible_summary(ctx.rules, made)
    facts = [{"type": "area_entered", "area": a.area, "name": area["name"], "description": area.get("public", ""), "creatures_in_view": vis}]
    return {"ok": True, "facts": facts, "summary": f"{area['name']}: {area.get('public', '')}" + (f" In view: {vis}." if vis else ""), "dm": {"spawned": made, "note": area.get("note")}}


@with_rules
def cmd_pack_enter(ctx, a):
    pk = pack_of(ctx)
    cells = list(pk["map"]["party_entries"][a.entry])
    pcs = [c for c in ctx.rules.enc["combatants"].values() if c["side"] == "party"]
    moved = []
    for i, c in enumerate(pcs):
        if i < len(cells):
            c["pos"] = cells[i]
        else:  # overflow: nearest open neighbour of the last cell
            base = grid.parse(cells[-1])
            for r in range(1, 4):
                found = None
                for dc in range(-r, r + 1):
                    for dr in range(-r, r + 1):
                        cc, rr = base[0] + dc, base[1] + dr
                        lab = grid.label(cc, rr) if grid.in_bounds(cc, rr) else None
                        if lab and lab not in [x["pos"] for x in pcs] and pk["map"]["terrain"].get(lab, {}).get("type") != "wall":
                            found = lab; break
                    if found: break
                if found: c["pos"] = found; break
        moved.append((c["id"], c["pos"]))
    P.pstate(ctx.st)["entry"] = a.entry
    return {"ok": True, "facts": [{"type": "party_enters", "entry": a.entry, "positions": moved}], "summary": f"party enters at {pk['map']['egress'][a.entry]['name']}: " + ", ".join(f"{i}@{p}" for i, p in moved)}


@with_rules
def cmd_noise(ctx, a):
    pk = pack_of(ctx)
    res = P.noise(ctx.rules, ctx.roller, pk, ctx.st, a.level, area=a.area, alertness_mod=a.mod)
    spawned = []
    if not a.no_spawn and ctx.st.get("encounter"):
        for f in res["facts"]:
            if f.get("type") == "ALERT_THRESHOLD" and f.get("spawn_encounter"):
                size = len([c for c in ctx.rules.enc["combatants"].values() if c["side"] == "party"]) or None
                spawned += spawn_into(ctx, pk, f["spawn_encounter"], size)
        if spawned:
            res["dm"]["spawned"] = spawned
    return res


@with_rules
def cmd_stealth(ctx, a):
    pk = pack_of(ctx)
    pcs = a.pcs.split(",") if a.pcs else [c["id"] for c in ctx.rules.enc["combatants"].values() if c["side"] == "party"]
    return P.stealth(ctx.rules, ctx.roller, pk, ctx.st, a.area, pcs, d20s=parse_kv(a.d20s), bonus=parse_kv(a.bonus), adv="adv" if a.adv else "dis" if a.dis else None)


@read_only
def cmd_odds(ctx, a):
    pk = P.load(a.pack)
    if a.kind == "stealth":
        r = P.stealth_odds(pk, a.area, [int(x) for x in a.bonuses.split(",")])
    else:
        dc, applied, cfg = P.parley_dc(pk, a.faction, a.mods.split(",") if a.mods else [])
        r = {"dc": dc, "p_success": round(P.p_success_d20(dc, a.bonus), 3), "mods": applied}
    return {"summary": json.dumps(r), "facts": [], "odds": r}


@with_rules
def cmd_parley(ctx, a):
    pk = pack_of(ctx)
    return P.parley(ctx.rules, ctx.roller, pk, a.faction, a.speaker, mods=a.mods.split(",") if a.mods else [], bonus=a.bonus, d20=csv_ints(a.d20))


@with_rules
def cmd_wander(ctx, a):
    pk = pack_of(ctx)
    res = P.wander(ctx.roller, pk, ctx.st) if a.force else P.wander_check(ctx.roller, pk, ctx.st)
    eid = (res.get("dm") or {}).get("encounter")
    if eid and ctx.st.get("encounter") and not a.no_spawn:
        res["dm"]["spawned"] = spawn_into(ctx, pk, eid)
    try:
        import allies as _al
        _g = (ctx.st.get("campaign") or {}).get("game") or {}
        _rec = _al.recurrence(_g.get("place") or _g.get("location") or "")
        if _rec and isinstance(res.get("dm"), dict):
            res["dm"]["ally_recurrence"] = _rec
    except Exception:
        pass
    return res


@with_rules
def cmd_clock(ctx, a):
    return P.clock(pack_of(ctx), ctx.st, a.id, a.delta)


@with_rules
def cmd_flag(ctx, a):
    return P.set_flag(ctx.st, a.name, a.value.lower() not in ("0", "false", "no"))


@read_only
def cmd_pack_status(ctx, a):
    return P.status(pack_of(ctx), ctx.st, ctx.rules)


@read_only
def cmd_pack_balance(ctx, a):
    import sim, shutil, datetime
    pk = P.load(a.name)
    log = []
    if a.harden:
        log += sim.autoharden(pk, n=a.n, seed=a.sim_seed, level=a.level)
    log += sim.autobalance(pk, n=a.n, seed=a.sim_seed, default_target=a.target, level=a.level)
    path = os.path.join(P.pack_dir(a.name), "pack.json")
    if a.apply and log:
        shutil.copy2(path, path + ".bak-" + datetime.date.today().strftime("%Y%m%d"))
        dice.write_json(path, pk)
        ctx.roller.log.append({"kind": "override", "who": "dm", "target": f"pack:{a.name}", "changes": [f"{c['encounter']}@{c['size']}: {c.get('reduced') or c.get('increased')}->{c['to']}" for c in log], "reason": "autobalance"})
    return {"summary": f"{len(log)} count reductions proposed" + (" and APPLIED (backup written)" if a.apply and log else " (use --apply to write)"), "facts": [], "changes": log if a.dm else len(log)}


@read_only
def cmd_simulate(ctx, a):
    import sim
    sizes = [int(x) for x in a.sizes.split(",")]
    res = sim.run(pack=a.pack, encounters=a.encounter.split(",") if a.encounter else None, sizes=sizes, n=a.n, seed=a.sim_seed, write=a.write,
                  tactics_override=None, noise_alert=a.alert)
    return {"summary": res["table"], "facts": [], "results": res["results"], "report_path": res.get("path")}


def build_parser():
    p = argparse.ArgumentParser(description="D&D referee engine CLI (narrator interface)")
    p.add_argument("--dm", action="store_true", help="include DM-only fields (enemy HP/AC, reasoning, secrets). Players never see this.")
    p.add_argument("--pretty", action="store_true", help="print the short human summary only")
    p.add_argument("--board", choices=["auto", "off"], default=None, help="FB-33: auto = re-render the map board (player + DM views) after a state-changing command; default = the table setting `board` (off)")
    p.add_argument("--compact", action="store_true", help="single-line JSON")
    p.add_argument("--seed", type=int, default=None, help="TEST ONLY: reproducible RNG (logged as rng=seeded)")
    p.add_argument("--display", choices=["full", "lite", "off"], default=None, help="ENGINE strip level (default: the table setting, lite)")
    p.add_argument("--show-moves", action="store_true", help="show option/hint/next-step fields (hidden by default: players have their sheets). Use only when the player asks 'what are my moves?'")
    sp = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, **kw):
        s = sp.add_parser(name, **kw); s.set_defaults(fn=fn); return s
    s = add("init", cmd_init); s.add_argument("--name", default="Campaign")
    s = add("hostile", cmd_hostile, help="FB-51: declare a hostile act / show / clear the hostile-intent marker (combat auto-trigger)"); s.add_argument("action", choices=["declare", "status", "clear"]); s.add_argument("actor", nargs="?"); s.add_argument("target", nargs="?")
    s.add_argument("--kind", choices=["attack", "spell", "grapple", "shove", "capsize", "board", "subdual", "other"], default="other"); s.add_argument("--lethal", action="store_true"); s.add_argument("--nonlethal", action="store_true"); s.add_argument("--seen", action="store_true"); s.add_argument("--unseen", action="store_true")
    s = add("deescalate", cmd_deescalate, help="FB-51: try to end the fight by talking (mood-based DC)"); s.add_argument("speaker"); s.add_argument("approach", choices=["surrender_demand", "parley", "bluff", "intimidate", "persuade", "truce"])
    s.add_argument("--targets"); s.add_argument("--offer", help="comma tags: quarter,safe_passage,pay,loot,pardon,ransom,leave or free text"); s.add_argument("--d20")
    s = add("new-encounter", cmd_new_encounter); s.add_argument("--footprints", action="store_true", help="Large+ creatures occupy 2x2+ squares"); s.add_argument("name"); s.add_argument("--diagonal", default="simple", choices=["simple", "5-10-5"])
    s.add_argument("--lighting", default="bright", choices=["bright", "sunlight", "dim", "dark"]); s.add_argument("--keep-party", action="store_true", help="carry over the party side of the last encounter (never the dead, fled, absent, at camp or away)")
    s.add_argument("--only", help="FB-164: with --keep-party, keep ONLY these (comma ids or names): who is physically present"); s.add_argument("--exclude", help="FB-164: with --keep-party, leave these out (comma ids or names)")
    s.add_argument("--pack-map", action="store_true", help="FB-76: load the active campaign pack's map into the new encounter (default: an EMPTY board, no stale walls)")
    s = add("add-combatant", cmd_add_combatant)
    s.add_argument("--monster"); s.add_argument("--count", type=int, default=1); s.add_argument("--name"); s.add_argument("--pos"); s.add_argument("--side", default="enemy")
    s.add_argument("--profile"); s.add_argument("--hp-mode", default="average", choices=["average", "roll", "max"]); s.add_argument("--hidden", action="store_true")
    s.add_argument("--visible", action="store_true"); s.add_argument("--leader", action="store_true")
    s.add_argument("--allow-duplicate", action="store_true", help="FB-164: add even if the same character (record / PC file / name) is already in the encounter")
    s.add_argument("--pc-test", choices=["fighter", "wizard", "cleric", "ranger"]); s.add_argument("--pc-file")
    s.add_argument("--creature", help="a creature record id (PC, NPC, boss) from the creature DB"); s.add_argument("--mood-fixed", choices=["panic", "coward", "wary", "steady", "aggressive", "fanatic", "PANIC", "COWARD", "WARY", "STEADY", "AGGRESSIVE", "FANATIC"])
    s.add_argument("--manual", action="store_true"); s.add_argument("--player"); s.add_argument("--class", dest="cls", default="Fighter"); s.add_argument("--level", type=int, default=None, help="--pc-file: apply that level_table row (default: the sheet exactly as written); --manual: defaults to 3")
    s.add_argument("--ac", type=int); s.add_argument("--hp", type=int); s.add_argument("--abilities", help="str=16,dex=12,...")
    s.add_argument("--saves", help="proficient saves e.g. str,con"); s.add_argument("--attack", action="append", help="'Name|+5|1d8+3 slashing|melee|5'")
    s.add_argument("--import-pdf", help="READ-ONLY draft from a character sheet PDF"); s.add_argument("--no-initiative", action="store_true")
    s = add("place", cmd_place); s.add_argument("id"); s.add_argument("pos")
    s = add("roll", cmd_roll); s.add_argument("expr"); s.add_argument("--who", default="narrator"); s.add_argument("--context", default="")
    s.add_argument("--adv", action="store_true"); s.add_argument("--dis", action="store_true"); s.add_argument("--crit", action="store_true")
    s = add("player-roll", cmd_player_roll); s.add_argument("expr"); s.add_argument("values", help="die faces comma list, or with --total the final total; for d% give the TENS die (00,10..90) here")
    s.add_argument("ones", nargs="?", default=None, help="d% only: the ones die (0-9; physical 0 = 0; 00 + 0 = 100)")
    s.add_argument("--who", default="player"); s.add_argument("--context", default=""); s.add_argument("--total", action="store_true")
    s.add_argument("--adv", action="store_true"); s.add_argument("--dis", action="store_true"); s.add_argument("--crit", action="store_true")
    s = add("initiative", cmd_initiative); s.add_argument("--no-mood", action="store_true"); s.add_argument("--group-enemies", action="store_true"); s.add_argument("--player-rolls", help="id=d20face,id=d20face")
    s = add("resolve-attack", cmd_resolve_attack); s.add_argument("attacker"); s.add_argument("target"); s.add_argument("--attack"); s.add_argument("--mode", choices=["melee", "ranged"]); s.add_argument("--no-hostile", action="store_true", help="FB-51: training/sparring/demo: never a combat trigger"); s.add_argument("--seen", action="store_true", help="FB-51: an enemy perceives this act"); s.add_argument("--unseen", action="store_true", help="FB-51: nobody can perceive it")
    s.add_argument("--adv", action="store_true"); s.add_argument("--dis", action="store_true"); s.add_argument("--cover", choices=["half", "three_quarters", "total"])
    s.add_argument("--d20", help="physical d20 face(s), comma"); s.add_argument("--dmg", help="physical damage die faces, comma")
    s.add_argument("--extra-damage", action="append", help="'2d6 radiant' (smite, sneak attack, rage...)"); s.add_argument("--attack-bonus", action="append", help="'1d4' (Bless)")
    s.add_argument("--ac-bonus", type=int, default=0); s.add_argument("--ignore-range", action="store_true"); s.add_argument("--no-apply", action="store_true")
    s.add_argument("--opportunity", action="store_true"); s.add_argument("--force-crit", action="store_true"); s.add_argument("--reason", default="")
    s.add_argument("--stun", action="store_true", help="Stunning Strike on a hit (1 Focus; CON save DC 8+WIS+PB; stunned to the start of the monk's next turn)")
    s.add_argument("--harm", action="store_true", help="Hand of Harm on a hit (1 Focus, once per turn)"); s.add_argument("--option", help="'stun' / 'harm' / 'stun,harm'")
    s.add_argument("--nonlethal", action="store_true", help="2024 knock-out: a MELEE attack that drops the target leaves it at 0 HP, Unconscious and Stable (never dead); also the default when the attacker declared subdual intent (`hostile declare ... --kind subdual`)")
    s.add_argument("--lethal", action="store_true", help="FB-164: override a declared subdual intent for this attack")
    s.add_argument("--harm-dmg", dest="harm_dmg", help="Hand of Harm die face(s), player-rolled"); s.add_argument("--push", action="store_true", help="Tavern Brawler push (5 ft) / Push mastery on the hit")
    s.add_argument("--d20-reroll", dest="d20_reroll", help="house rule pc_d20_nat1_reroll (off by default): the player's NEW d20 after a natural 1")
    s = add("deflect-throw", cmd_deflect_throw); s.add_argument("monk"); s.add_argument("--target"); s.add_argument("--d20", help="the target's physical save d20"); s.add_argument("--dmg", help="physical damage dice (2 martial dice)")
    s = add("cast", cmd_cast); s.add_argument("caster"); s.add_argument("spell"); s.add_argument("--targets"); s.add_argument("--slot", type=int); s.add_argument("--d20"); s.add_argument("--no-hostile", action="store_true", help="FB-51: training/sparring/demo: never a combat trigger"); s.add_argument("--seen", action="store_true", help="FB-51: an enemy perceives this act"); s.add_argument("--unseen", action="store_true", help="FB-51: nobody can perceive it"); s.add_argument("--nonlethal", action="store_true", help="FB-51: subdual / knock-out intent")
    s = add("save", cmd_save); s.add_argument("target"); s.add_argument("ability"); s.add_argument("dc", type=int); s.add_argument("--adv", action="store_true")
    s.add_argument("--dis", action="store_true"); s.add_argument("--d20")
    s = add("roll-request", cmd_roll_request, help="FB-16: ask the players for rolls as a NUMBERED list, one per line, in resolution order")
    s.add_argument("--item", action="append", default=[], help="one roll request, in the order the checks resolve (repeat the flag)")
    s.add_argument("--actor", help="FB-27: the character being asked; in no-dice mode (engine) NO request is printed")
    s.add_argument("--set", action="append", default=[], help="a genuine set rolled together, 'a | b' (attack roll | damage; advantage pair): shown as ONE numbered line")
    s.add_argument("--note", help="say when the order matters, e.g. 'Perception first, then Religion'")
    s = add("check", cmd_check); s.add_argument("target"); s.add_argument("ability"); s.add_argument("--dc", type=int); s.add_argument("--bonus", type=int, default=0)
    s.add_argument("--no-quirk", dest="no_quirk", action="store_true", help="FB-18: skip the success-with-a-quirk draw"); s.add_argument("--careful", action="store_true"); s.add_argument("--reckless", action="store_true")
    s.add_argument("--adv", action="store_true"); s.add_argument("--dis", action="store_true"); s.add_argument("--d20"); s.add_argument("--reason", default="")
    s.add_argument("--vs", help="creature id the check is aimed at (Persuasion trait lookup)"); s.add_argument("--vs-gender", dest="vs_gender", help="narrator-supplied gender of the target when it has no record")
    s.add_argument("--skill", help="apply the PC sheet's skill modifier (proficiency included) instead of the bare ability mod: players give a raw d20")
    s.add_argument("--vs-monster", dest="vs_monster", help="FB-135: wild creature from the monster list (e.g. Owlbear) as the opposition"); s.add_argument("--ask", help="FB-135: ask-size rung (beast: calm..bond; social: chat..commit)")
    s.add_argument("--searching", action="store_true", help="FB-135: observers actively search (they roll Perception instead of passive)"); s.add_argument("--dc-mod", dest="dc_mod", type=int, default=0, help="FB-135: situational DC modifier")
    s.add_argument("--beast", help="FB-135: beast id in the save (trust stage gates the ask; a failure costs trust)"); s.add_argument("--zone", help="FB-135: security zone for a stealth notice (default: the PC's current zone from `security enter`)"); s.add_argument("--act", help="FB-135: override the offence a stealth notice counts as (trespass, pickpocket, steal, lockpick...)"); s.add_argument("--value-gp", dest="value_gp", type=float); s.add_argument("--sub"); s.add_argument("--night", action="store_true"); s.add_argument("--armed", action="store_true")
    s.add_argument("--dist", help="FB-135: observer distances in ft, id=ft,id=ft (outside an observer's perception bubble they cannot notice)"); s.add_argument("--light", choices=["bright", "dim", "dark", "fog"], help="FB-135: scales perception bubbles")
    s.add_argument("--cover", choices=["none", "half", "three_quarters", "full"], help="FB-135: hider's cover"); s.add_argument("--still", action="store_true", help="FB-135: hider holds still (cover only helps a hider who is not moving)"); s.add_argument("--obstacle", help="FB-135: a typed --dc is allowed only for a non-creature obstacle; say what it is")
    s = add("security", cmd_security, help="FB-135: security tiers per campaign + BG3-style crime ladder (annoyed, question, report, attack)"); s.add_argument("action", choices=["show", "enter", "assess", "respond", "standing", "clear", "jail", "release", "recover", "roster"]); s.add_argument("pc", nargs="?")
    s.add_argument("--zone"); s.add_argument("--how", default="walked_in", choices=["invited", "hailed", "sneaking", "walked_in", "forced"]); s.add_argument("--act"); s.add_argument("--sub"); s.add_argument("--value", type=float)
    s.add_argument("--witness"); s.add_argument("--role", choices=["authority", "owner", "commoner", "hostile"]); s.add_argument("--attitude", choices=["hostile", "unfriendly", "neutral", "friendly", "helpful"])
    s.add_argument("--night", action="store_true"); s.add_argument("--armed", action="store_true"); s.add_argument("--alert", action="store_true"); s.add_argument("--option")
    s.add_argument("--item", help="stolen item name (goes to the evidence chest on arrest)"); s.add_argument("--how-out", dest="how_out", choices=["served", "fine", "escape", "rescued"]); s.add_argument("--kind", help="roster kind: ship_small, ship_merchant, ship_war, ship_raider, house, estate, checkpoint, tavern, temple, camp, library")
    s = add("crowd", cmd_crowd, help="FB-135: how a crowd reacts to a dangerous creature, drawn weapon, spell or violence"); s.add_argument("action", choices=["react"]); s.add_argument("--zone"); s.add_argument("--kind", choices=["city", "town", "hamlet", "frontier", "port", "sanctuary", "ship", "hostile", "camp"])
    s.add_argument("--monster"); s.add_argument("--thing"); s.add_argument("--bond", default="wild", choices=["wild", "wary", "fed", "trusting", "bonded"]); s.add_argument("--token", action="store_true", help="a visible collar, leash or banner"); s.add_argument("--calm", action="store_true", help="the handler's calming check passed")
    s.add_argument("--persuaded", action="store_true"); s.add_argument("--size", type=int, default=10)
    s = add("encounter-plan", cmd_encounter_plan, help="FB-135: draw a difficulty band (mostly easy, rare hard, telegraphed) or rate an enemy XP total"); s.add_argument("--level", type=int, required=True); s.add_argument("--size", type=int, required=True)
    s.add_argument("--region", default="normal", choices=["safe", "normal", "dangerous", "deadly"]); s.add_argument("--provoked", action="store_true"); s.add_argument("--xp", type=int); s.add_argument("--no-scale", dest="no_scale", action="store_true")
    s = add("surface", cmd_surface, help="FB-135: open loops on request: due | ledger | ack ID | add ID title --in-days N"); s.add_argument("action", choices=["due", "ledger", "ack", "add", "appt", "kept", "journey", "arrived"]); s.add_argument("id", nargs="?"); s.add_argument("title", nargs="?")
    s.add_argument("--in-hours", dest="in_hours", type=float); s.add_argument("--wait-hours", dest="wait_hours", type=float, default=2.0); s.add_argument("--where"); s.add_argument("--node"); s.add_argument("--on-miss", dest="on_miss"); s.add_argument("--priority", type=int, default=3); s.add_argument("--days", type=float)
    s.add_argument("--in-days", dest="in_days", type=float); s.add_argument("--detail"); s.add_argument("--consequence")
    s = add("sweep", cmd_sweep, help="FB-135: ambient passive sweep: hidden things vs each PC's passive Perception/Investigation"); s.add_argument("action", choices=["add", "list", "run", "clear"]); s.add_argument("what", nargs="?")
    s.add_argument("--dc", type=int); s.add_argument("--where"); s.add_argument("--kind", default="watcher", choices=["watcher", "trap", "clue", "creature", "item"]); s.add_argument("--vs-hider", dest="vs_hider"); s.add_argument("--pcs")
    s = add("save-effect", cmd_save_effect); s.add_argument("--targets", required=True); s.add_argument("--ability", required=True); s.add_argument("--dc", type=int, required=True); s.add_argument("--no-hostile", action="store_true", help="FB-51: training/sparring/demo: never a combat trigger"); s.add_argument("--seen", action="store_true", help="FB-51: an enemy perceives this act"); s.add_argument("--unseen", action="store_true", help="FB-51: nobody can perceive it"); s.add_argument("--nonlethal", action="store_true", help="FB-51: subdual / knock-out intent")
    s.add_argument("--damage"); s.add_argument("--type", default="force"); s.add_argument("--no-half", action="store_true"); s.add_argument("--condition", action="append")
    s.add_argument("--source", default="effect")
    s = add("death-save", cmd_death_save); s.add_argument("id"); s.add_argument("--d20")
    s = add("stabilize", cmd_stabilize); s.add_argument("id")
    s = add("roster", cmd_roster)
    s = add("move", cmd_move); s.add_argument("id"); s.add_argument("pos"); s.add_argument("--accept-oa", dest="accept_oa", action="store_true", help="combat_flow: go ahead although the move provokes opportunity attacks"); s.add_argument("--dash", action="store_true"); s.add_argument("--disengage", action="store_true")
    s = add("apply-damage", cmd_apply_damage); s.add_argument("id"); s.add_argument("amount", help="number, or dice with --expr"); s.add_argument("--type", default="force")
    s.add_argument("--crit", action="store_true"); s.add_argument("--expr", action="store_true"); s.add_argument("--nonlethal", action="store_true", help="knock-out: damage that drops the target leaves it at 0 HP, Unconscious and Stable (never dead)")
    s = add("heal", cmd_heal); s.add_argument("id"); s.add_argument("amount", help="number or dice expr like 1d10+3")
    s = add("temp-hp", cmd_temp_hp); s.add_argument("id"); s.add_argument("amount", type=int)
    s = add("condition", cmd_condition); s.add_argument("id"); s.add_argument("action", choices=["add", "remove"]); s.add_argument("name"); s.add_argument("--rounds", type=int)
    s.add_argument("--source"); s.add_argument("--ends", default="end_of_turn", choices=["start_of_turn", "end_of_turn", "manual"])
    s = add("end-turn", cmd_end_turn); s.add_argument("--extend", help="keep an expiring effect alive: rage | <effect>"); s.add_argument("--let-lapse", "--confirm", dest="let_lapse", action="store_true", help="accept that the expiring effects end / confirm the turn end with movement, bonus action or reaction unused")
    s = add("rescue", cmd_rescue, help="DM-ONLY: the one-time rescue (status). Never run with players watching."); s.add_argument("action", choices=["status"])
    s = add("enemy-turn", cmd_enemy_turn); s.add_argument("--id"); s.add_argument("--one", action="store_true", help="only the current combatant; do not advance"); s.add_argument("--all", action="store_true", help="run the whole enemy stretch even when combat_flow makes one actor the default")
    s.add_argument("--take-oa", nargs="?", const="all", help="answer a pending OPPORTUNITY_ATTACK_OFFER: these PCs strike (default: all offered)"); s.add_argument("--skip-oa", action="store_true", help="answer a pending offer: no opportunity attack")
    s = add("status", cmd_status); s.add_argument("--board", action="store_true", help="show the activation board")
    s = add("battle-board", cmd_board); s.add_argument("--oa", nargs=2, metavar=("MOVER", "CELL"), help="opportunity-attack preview")
    s.add_argument("--check", nargs=2, metavar=("FROM", "TO"), help="range / reach / cover / line-of-effect check")
    s = add("drive-sync", cmd_drive_sync); s.add_argument("action", choices=["status", "on", "off", "push"]); s.add_argument("--scope", help="campaign scope id (default: the active scope)")
    s = add("canon", cmd_canon, help="FB-61: canon registry of names (locked; aliases + transcription variants; `resolve` fuzzy-matches dictated names)"); s.add_argument("action", choices=["list", "show", "variants", "add", "rename", "alias", "set", "lock", "unlock", "check", "audit", "export", "resolve"]); s.add_argument("target", nargs="?"); s.add_argument("value", nargs="*")
    s.add_argument("--scope"); s.add_argument("--by"); s.add_argument("--reason"); s.add_argument("--kind"); s.add_argument("--status"); s.add_argument("--race"); s.add_argument("--gender"); s.add_argument("--pronouns"); s.add_argument("--role"); s.add_argument("--type"); s.add_argument("--remove", action="store_true"); s.add_argument("--provisional", action="store_true"); s.add_argument("--player-known", dest="player_known", action="store_true"); s.add_argument("--write", action="store_true"); s.add_argument("--min-count", dest="min_count", type=int, default=2)
    s = add("crew-roster", cmd_crew_roster, help="FB-54: crew identity canon (pronouns, race, ONE primary job); read before narrating a crew member"); s.add_argument("action", choices=["list", "show", "lock", "reveal", "export", "check"]); s.add_argument("target", nargs="?"); s.add_argument("value", nargs="*", help="lock: <field> <value>; reveal: skill words")
    s = add("crew-pay", cmd_crew_pay, help="FB-40: crew wages for the demo_harbor campaign only"); s.add_argument("action", choices=["status", "pay", "hire", "class", "dismiss", "shares", "lever", "name", "income", "expense", "order"])
    s.add_argument("target", nargs="?", default="all", help="crew id (or 'all' for pay/lever); for hire: the new member's name")
    s.add_argument("value", nargs="?", help="class: hired|inseparable; lever: persuasion|intimidation; name: the new name")
    s.add_argument("--amount", type=int, help="pay: exact sp (partial ok); shares: the profit in sp"); s.add_argument("--days", type=int, default=0, help="pay: also prepay N days"); s.add_argument("--bonus", type=int, default=0, help="pay: bonus sp each")
    s.add_argument("--wage", type=int, default=None, help="hire/class: sp per day"); s.add_argument("--advance", type=int, default=0, help="hire: days paid up front"); s.add_argument("--class", dest="cls", default="hired")
    s.add_argument("--pct", type=int, default=10, help="shares: percent of profit"); s.add_argument("--margin", type=int, default=0, help="lever: how far the check beat the DC"); s.add_argument("--failed", action="store_true"); s.add_argument("--no-clock", action="store_true", help="income: a correction/refund that does NOT restart the a companion quiet-week clock"); s.add_argument("--what", default="", help="income: what it was (loot, cargo sale...)"); s.add_argument("--no-settle", action="store_true")
    s = add("crew-motives", cmd_crew_motives, help="FB-41: why each crew member is aboard + loyalties (demo_harbor only; DM-only except 'who')"); s.add_argument("action", choices=["who", "roster", "show", "event", "autopilot", "codm"])
    s.add_argument("target", nargs="?", help="crew id (codm: present|absent)"); s.add_argument("kind", nargs="?", help="event kind (see event_kinds in crew_motives.json)")
    s.add_argument("--delta", type=int, default=None); s.add_argument("--note", default=""); s.add_argument("--situation", help="autopilot: danger|combat|social|exploration|downtime|position|resources"); s.add_argument("--codm", choices=["present", "absent"])
    s = add("offscreen", cmd_offscreen, help="FB-42: offscreen agency for the absent player's PC (demo_harbor only; DM-only except 'reveal')"); s.add_argument("action", choices=["status", "tick", "reveal", "profile", "silent", "agenda", "review"])
    s.add_argument("target", nargs="?", help="profile id (a companion) or, for reveal, an event id | latest | all"); s.add_argument("value", nargs="?", help="silent: on|off; agenda: set|add|list|clear|prompt"); s.add_argument("--text", help="agenda set/add: the owner's words"); s.add_argument("--themes", help="agenda: tavern_social,romance,gossip,performance (guessed from the text if omitted)"); s.add_argument("--kind", help="tick: force an event kind (logged as DM-forced)"); s.add_argument("--set", action="append", help="profile: key=value (dotted keys ok)")
    s = add("camp", cmd_camp, help="FB-46: the ship as camp - stations, camp events, threat omens, dive plans (demo_harbor only; DM detail only with --dm-view)"); s.add_argument("action", choices=["status", "assign", "event", "threat", "dive", "rung", "build", "flag"])
    s.add_argument("target", nargs="?", help="assign: who; event: kind; rung: 1-4; build: area|interface; flag: name"); s.add_argument("value", nargs="?", help="assign: area id | none; flag: on|off")
    s.add_argument("--dm-view", action="store_true", help="add the DM-only detail (as dm_only facts)"); s.add_argument("--task"); s.add_argument("--force", action="store_true"); s.add_argument("--area"); s.add_argument("--who"); s.add_argument("--motive", help="event: crew-motives event kind to link, or 'none'")
    s.add_argument("--apply", action="store_true", help="event: actually apply the linked crew-motives event to --who"); s.add_argument("--note", default=""); s.add_argument("--depth", type=int, default=60); s.add_argument("--minutes", type=int, default=10)
    s = add("reactive", cmd_reactive, help="FB-50: reactive companions - approval, mood, memory, interjections, pivot (demo_harbor only; DM-only)"); s.add_argument("action", choices=["status", "interject", "approval", "history", "pivot", "impression", "profile", "tick", "sync", "init"])
    s.add_argument("target", nargs="?", help="companion id"); s.add_argument("value", nargs="?", help="approval: event|set|show; pivot: on|off|check; profile: set|mood|talk|show"); s.add_argument("kind", nargs="?", help="approval event: kind")
    s.add_argument("--tags", default=None, help="interject: scene tags, e.g. cruel:3,music"); s.add_argument("--text", default=None, help="interject: scene text (tags are found by keyword)"); s.add_argument("--ahead", default=None, help="interject: tags the plot projection says are coming")
    s.add_argument("--combat", action="store_true"); s.add_argument("--max", type=int, default=None, help="interject: line cap (never above 2)"); s.add_argument("--actor", default=None); s.add_argument("--note", default="")
    s.add_argument("--n", type=int, default=20); s.add_argument("--dm-view", action="store_true"); s.add_argument("--t", type=int, default=None); s.add_argument("--delta", type=int, default=None); s.add_argument("--axis", default=None); s.add_argument("--patch-crewmotives", action="store_true")
    try:                                                                       # FB-163: `banter due|status|config` (args live in banter.register)
        import banter as _banter
        _banter.register(add)
    except Exception:
        pass
    s = add("affinity", cmd_affinity, help="FB-56: companion affinity, voice and romance - weighted measures, decision approval, voice-due, advances (demo_harbor only; DM-only, player view = warmth words)"); s.add_argument("action", choices=["init", "status", "player", "show", "tags", "decide", "due", "ack", "advance", "respond", "consent", "bond", "rest", "flag", "nudge", "enable", "disable", "sync", "relationship", "tick", "export", "share", "vector", "second-partner", "species", "witness", "bond-strip", "pairings", "roster"])
    s.add_argument("target", nargs="?", help="companion id"); s.add_argument("value", nargs="?", help="advance: level; respond: accept|decline|defer; ack: heeded|explained|dismissed; bond: kind; flag: name; nudge: measure; rest: short|long"); s.add_argument("kind", nargs="?", help="flag: on|off")
    s.add_argument("--tags", default=None, help="decide: a,b:2 (library tags or axis:signed weight)"); s.add_argument("--text", default=None, help="decide/due: words (keywords add tags)"); s.add_argument("--present", default=None, help="decide: ids who witnessed (default: all tracked)"); s.add_argument("--involving", default=None, help="decide: ids a personal tag is about")
    s.add_argument("--decision-kind", dest="decision_kind", default=None, help="decision|order|tactic|autopilot|spending"); s.add_argument("--weight", type=float, default=None); s.add_argument("--no-chronicle", dest="no_chronicle", action="store_true"); s.add_argument("--scene-tags", dest="scene_tags", default=None, help="due: tags of the scene (perspective suggestions)")
    s.add_argument("--situation", default=None, help="comma flags: private,semi_private,public,romantic_setting,tense,tipsy,... or consent blockers: unconscious,charmed,coerced,drunk_heavy,asleep"); s.add_argument("--skip", default=None, help="due: ids reactive.py already voiced this beat"); s.add_argument("--peek", action="store_true", help="due: read-only")
    s.add_argument("--watch", default=None, help="rest: who is on watch"); s.add_argument("--combat", action="store_true"); s.add_argument("--note", default=""); s.add_argument("--dm-view", action="store_true"); s.add_argument("--t", type=int, default=None, help="game time in seconds (default: the live session clock, read-only)"); s.add_argument("--delta", type=float, default=None); s.add_argument("--to", type=float, default=None)
    s.add_argument("--conference-held", dest="conference_held", action="store_true", help="enable: the FB-72 join conference was held and the DM decided"); s.add_argument("--force", action="store_true"); s.add_argument("--owner", action="store_true", help="vector: write the OWNER override (beats derived values)"); s.add_argument("--dc", type=int, default=None); s.add_argument("--success", default=None); s.add_argument("--mod", type=int, default=None); s.add_argument("--nat", type=int, default=None)
    s = add("companion", cmd_companion, help="FB-48: Baldur's-Gate-style companions - soft introductions (bold cue), bond, uptake, promotion (demo_harbor only; DM-only except the cue line)"); s.add_argument("action", choices=["pool", "draw", "schedule", "cue", "due", "bond", "promote", "status", "level", "level-check", "watch", "pivot", "clock"])
    s.add_argument("target", nargs="?", help="companion id"); s.add_argument("value", nargs="?", help="bond: event|perk|show"); s.add_argument("kind", nargs="?", help="bond event: kind")
    s.add_argument("--dm-view", action="store_true"); s.add_argument("--t", type=int, default=None, help="game time in seconds (default: the live session clock)"); s.add_argument("--force", action="store_true"); s.add_argument("--force-id", dest="force_id", default=None, help="draw: force a candidate (logged as forced)"); s.add_argument("--redraw", action="store_true")
    s.add_argument("--underway", type=int, default=None, help="schedule: the underway time in seconds"); s.add_argument("--hour", type=float, default=None, help="schedule: force the offset in hours after underway"); s.add_argument("--insight", type=int, default=0, help="cue: the hero's Insight modifier"); s.add_argument("--rung", type=int, default=None, help="cue: deliver this ladder rung (0-4) instead of the active one"); s.add_argument("--pc-level", dest="pc_level", type=int, default=None)
    s.add_argument("--use", action="store_true"); s.add_argument("--note", default=""); s.add_argument("--delta", type=int, default=None); s.add_argument("--text", default=None)
    s = add("chronicle", cmd_chronicle, help="FB-44: the living book - build prose chapters from the player-visible log (dials: table-settings dial_violence/dial_romance/dial_language)"); s.add_argument("action", choices=["build", "status", "note", "check"])
    s.add_argument("--scope"); s.add_argument("--since"); s.add_argument("--perspective", choices=["pc", "third"]); s.add_argument("--pov", default="the hero"); s.add_argument("--out"); s.add_argument("--publish", action="store_true", help="privacy rules: no real names/children, dials clamped to standard, redaction check must pass"); s.add_argument("--player-label", action="store_true", help="publish: show the DM/the co-DM as 'the player' instead of dropping the sentence")
    s.add_argument("--text"); s.add_argument("--tag"); s.add_argument("--file"); s.add_argument("--no-chat", action="store_true", help="build from the event log only, ignoring chat_logs/")
    s = add("aoe", cmd_aoe); s.add_argument("shape", choices=["cone", "line", "sphere", "cube"]); s.add_argument("origin", help="cell or combatant id"); s.add_argument("size", type=int, help="feet")
    s.add_argument("--toward", help="cell or combatant id giving the direction"); s.add_argument("--width", type=int, default=5); s.add_argument("--draw", action="store_true")
    s = add("board-set", cmd_board_set); s.add_argument("kind", choices=["hazard", "obscured", "object", "choke", "boss", "clear"]); s.add_argument("cells", help="cell list a1,b2 (boss: combatant id)"); s.add_argument("--name"); s.add_argument("--sym")
    s = add("map", cmd_map); s.add_argument("--region", help="c0,r0,c1,r1 zero-based"); s.add_argument("--terrain", action="store_true")
    s = add("log", cmd_log); s.add_argument("--last", type=int, default=20); s.add_argument("--kind"); s.add_argument("--verify", action="store_true")
    s.add_argument("--encounter", help="query the running event log for one encounter"); s.add_argument("--events", action="store_true", help="query the running event log instead of the audit log")
    s = add("undo-last", cmd_undo)
    s = add("override", cmd_override); s.add_argument("id"); s.add_argument("--set", action="append", help="hp=5 / pos=C4 / fled=true"); s.add_argument("--add-condition", action="append")
    s.add_argument("--remove-condition", action="append"); s.add_argument("--reason", required=True); s.add_argument("--topic", default="")
    s = add("monster", cmd_monster); s.add_argument("name")
    s = add("tactics", cmd_tactics); s.add_argument("action", choices=["list", "show", "set"]); s.add_argument("id", nargs="?"); s.add_argument("path", nargs="?"); s.add_argument("value", nargs="?")
    s.add_argument("--reason")
    add("pack-list", cmd_pack_list)
    s = add("pack-load", cmd_pack_load); s.add_argument("name"); s.add_argument("--level", type=int, help="rescale encounter counts to this party level (XP-budget ratio)")
    s = add("pack-from-seed", cmd_pack_from_seed); s.add_argument("seed", help="roll id (landing/_dm_only/landed_<id>.json) or a path"); s.add_argument("--name")
    s = add("pack-show", cmd_pack_show); s.add_argument("name", nargs="?")
    s = add("pack-validate", cmd_pack_validate); s.add_argument("name")
    s = add("pack-spawn", cmd_pack_spawn); s.add_argument("encounter"); s.add_argument("--party-size", type=int)
    s = add("pack-enter", cmd_pack_enter); s.add_argument("entry")
    s = add("enter-area", cmd_enter_area); s.add_argument("area", help="pack area number, e.g. 5")
    s = add("noise", cmd_noise); s.add_argument("level", choices=["quiet", "normal", "loud", "very_loud"]); s.add_argument("--no-spawn", action="store_true"); s.add_argument("--area"); s.add_argument("--mod", type=float, default=0.0)
    s = add("stealth", cmd_stealth); s.add_argument("area"); s.add_argument("--pcs"); s.add_argument("--d20s", help="id=face,..."); s.add_argument("--bonus", help="id=extra,...")
    s.add_argument("--adv", action="store_true"); s.add_argument("--dis", action="store_true")
    s = add("odds", cmd_odds); s.add_argument("kind", choices=["stealth", "parley"]); s.add_argument("--pack", default="demo_camp"); s.add_argument("--area"); s.add_argument("--bonuses", default="3,3")
    s.add_argument("--faction"); s.add_argument("--mods", default=""); s.add_argument("--bonus", type=int, default=0)
    s = add("parley", cmd_parley); s.add_argument("faction"); s.add_argument("speaker"); s.add_argument("--mods"); s.add_argument("--bonus", type=int, default=0); s.add_argument("--d20")
    s = add("wander", cmd_wander); s.add_argument("--force", action="store_true", help="skip the chance check; pick an entry"); s.add_argument("--no-spawn", action="store_true")
    s = add("clock", cmd_clock); s.add_argument("id"); s.add_argument("--delta", type=int, default=1)
    s = add("flag", cmd_flag); s.add_argument("name"); s.add_argument("value", nargs="?", default="true")
    add("pack-status", cmd_pack_status)
    s = add("pack-balance", cmd_pack_balance); s.add_argument("name"); s.add_argument("-n", type=int, default=16); s.add_argument("--target", type=float, default=0.85)
    s.add_argument("--sim-seed", type=int, default=1); s.add_argument("--level", type=int); s.add_argument("--apply", action="store_true")
    s.add_argument("--harden", action="store_true", help="also ADD mass units to encounters that are too easy (HP-left band 50-80%)")
    s = add("simulate", cmd_simulate); s.add_argument("--pack", default="demo_camp"); s.add_argument("--encounter", help="comma list; default = all non-optional"); s.add_argument("--sizes", default="2,3,4,5")
    s.add_argument("-n", type=int, default=200); s.add_argument("--sim-seed", type=int, default=1); s.add_argument("--write", action="store_true"); s.add_argument("--alert", action="store_true")
    import cli_v2
    cli_v2.register(sp, add, {"emit": emit})
    import cli_party                                  # FB-57: control / party / combat-roster / pov / split / rejoin / know
    cli_party.register(sp, add, {"emit": emit})
    import cli_voice                                  # FB-88: locked character voices + knowledge buckets
    cli_voice.register(sp, add, {"emit": emit})
    import environment                                # FB-156: environment tracker + tier-weighted encounter pool (DM-only)
    environment.register(sp, add, {"emit": emit})
    import cli_dmg                                    # DMG-2024 build (2026-12-05): rules stack, treasure, equipment, encounter running, adjudication, adventure, campaign, exploration, social/languages, world/dangers/bastions
    cli_dmg.register(sp, add, {"emit": emit})
    try:                                              # Creature Arc Director (2026-12-05): `bestiary domain|arc|pressure|roll|signs|mask ...` (DM-only)
        import bestiary_director as _bestiary
        _bestiary.register(sp, add, {"emit": emit})
    except Exception:
        pass
    try:                                              # Phase 3 (2026-12-05): envelopes, fortune, contract, rumor, planar, adapt, item, offscreen-table/news, ecology, phase3-status
        import cli_phase3
        cli_phase3.register(sp, add, {"emit": emit})
    except Exception:
        pass
    try:                                              # Curious Director #8 (2026-12-05): `council <companion>` (war council), `curious ...`, `director-report` (DM-only)
        import cli_curious
        cli_curious.register(sp, add, {"emit": emit})
    except Exception:
        pass
    return p


def _delegate_board_feature(argv):
    """FB-33 hook 1: `cli.py feature-use ...` etc. run boardfeat's own runner (same store, same dice, same JSON). Global flags --dm / --seed N are passed through."""
    argv = list(sys.argv[1:] if argv is None else argv)
    for i, tok in enumerate(argv):
        if tok in BF.COMMANDS:
            keep = []
            j = 0
            while j < i:
                if argv[j] == "--dm":
                    keep.append("--dm")
                elif argv[j] == "--seed" and j + 1 < i:
                    keep += ["--seed", argv[j + 1]]; j += 1
                j += 1
            return keep + argv[i:]
        if not tok.startswith("-") and tok not in ("player", "full", "lite", "off", "auto"):
            try:
                int(tok)
            except ValueError:
                return None                              # first real token is some other command
    return None


def main(argv=None):
    bf_argv = _delegate_board_feature(argv)
    if bf_argv is not None:
        return BF.main(bf_argv)
    p = build_parser()
    a = p.parse_args(argv)
    try:                                                                       # FB-57: actor token `pov` = the active POV character
        import party as _PT
        _PT.resolve_pov_tokens(a)
    except Exception:
        pass
    ctx = Ctx(a)
    S.Store.label = a.cmd
    try:                                                                       # FB-60: real wall-clock activity log + away-gap detector (never raises)
        import resumegap
        ctx.resume_flag = resumegap.on_command(a, argv)
    except Exception:
        ctx.resume_flag = None
    try:
        eventlog.attach(ctx.store.events())          # v2.1: every roll of every command is mirrored into the running event log
        return a.fn(ctx, a)
    except (R.RulesError, dice.DiceError, KeyError, ValueError) as e:
        if not hasattr(ctx, "st"):
            ctx.st = {}
        print(json.dumps({"ok": False, "command": a.cmd, "error": str(e), "summary": f"ERROR: {e}", "facts": [], "needs_ruling": []}, ensure_ascii=False))
        return 2
    finally:
        eventlog.detach()


if __name__ == "__main__":
    sys.exit(main())
