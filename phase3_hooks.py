#!/usr/bin/env python3.11
"""phase3_hooks.py (Phase 3 build, 2026-12-05, GENERAL): the ONE seam each shared file calls, so the Phase 3 systems plug into play with the
smallest additive hooks (each a single guarded call in the host file):

  cli.emit           -> on_emit(ctx, command, raw_facts, out)   DM-only `phase3` packet: owed fortune, envelopes due, contract breaches,
                                                                 the planar status line, adaptation signs (never changes a fact or a roll)
  clock.advance_time -> on_time(game, t0, t1, roller)           envelope due notices (always); rumor spread, offscreen projects, the food web,
                                                                 adaptation decay ONLY when the campaign's phase3 `auto_tick` is on (default off)
  cli_v2 director-status -> director_items(g)                   the steering read: every system's advisory items
  bestiary_director  -> foodweb.multipliers(...)                 (inside foodweb; the bestiary hook is one guarded call)

Every system obeys its switch (phase3profile.mode: on | light | off; table setting p3_<system>).  A table setting `phase3_seams=off` silences
all of these hooks at once.  None of them ever raises into the host."""
import importlib

import phase3profile as P3


def _seams_on():
    try:
        import settings
        return str(settings.load().get("phase3_seams", "on")).lower() != "off"
    except Exception:
        return True


def _mod(name):
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def _game_of(ctx):
    try:
        return ((ctx.st.get("campaign") or {}).get("game")) or None
    except Exception:
        return None


def director_items(g, prof=None):
    """-> {system: items} for every enabled Phase 3 system that has something to say (DM-only advisory)."""
    if not g:
        return {}
    prof = prof or P3.load()
    out = {}
    for sysid, m in P3.MODULES.items():
        if not P3.enabled(sysid, prof=prof):
            continue
        mod = _mod(m)
        fn = getattr(mod, "director_items", None) if mod else None
        if not fn:
            continue
        try:
            items = fn(g) if fn.__code__.co_argcount < 2 else fn(g, None)
        except Exception as e:
            items = [{"error": repr(e)[:160]}]
        if items:
            out[sysid] = items
    return out


EMIT_COMMANDS = ("cast", "stealth", "deescalate", "scene", "rest", "advance-time", "time", "travel", "director-status", "go", "check", "say", "encounter-end", "explore", "wander")


def on_emit(ctx, command, raw_facts, out):
    """Adds a DM-only `phase3_dm_only` packet on scene-level commands (only with --dm).  Read-mostly: the fortune ledger catches up from the dice log."""
    if not _seams_on() or command not in EMIT_COMMANDS:
        return
    g = _game_of(ctx)
    if not g:
        return
    try:
        prof = P3.load()
    except Exception:
        return
    pkt = {}
    fo = _mod("fortune")
    if fo and P3.enabled("fortune", prof=prof):
        try:
            owed = fo.peek_owed(g, prof)
            if owed:
                pkt["fortune_owed"] = owed
        except Exception:
            pass
    ad = _mod("adapt")
    if ad and P3.enabled("adapt", prof=prof):                       # adaptive opposition: what this action teaches anyone who saw it (the DM records it with `adapt witness`)
        try:
            tg = ad.tags_for(command, ctx.args)
            if tg:
                pkt["adapt_suggest"] = {"tags": tg, "record_with": f"adapt witness <faction> {','.join(tg)} --survivors N --dm"}
        except Exception:
            pass
    if command == "cast":                                           # planar bleed: the advisory spell modifiers for THIS spell (announce in fiction)
        pl = _mod("planar")
        if pl and P3.enabled("planar", prof=prof):
            try:
                mods = pl.spell_mods(g, getattr(ctx.args, "spell", ""), prof)
                if mods:
                    pkt["planar_spell"] = mods
            except Exception:
                pass
        if pkt and getattr(ctx.args, "dm", False):
            out["phase3_dm_only"] = pkt
        return
    items = director_items(g, prof)
    for k in ("envelopes", "contracts", "planar"):
        if items.get(k):
            pkt[k] = items[k]
    if pkt and getattr(ctx.args, "dm", False):
        out["phase3_dm_only"] = pkt


def on_time(game, t0, t1, roller=None):
    """Time passing.  -> facts (all DM-only)."""
    if not _seams_on() or not game or t1 <= t0:
        return []
    try:
        prof = P3.load()
    except Exception:
        return []
    facts = []
    auto = bool((prof.get("phase3") or {}).get("auto_tick", False))
    for sysid, m in P3.MODULES.items():
        if not P3.enabled(sysid, prof=prof):
            continue
        mod = _mod(m)
        fn = getattr(mod, "on_time", None) if mod else None
        if not fn:
            continue
        if getattr(mod, "STATE_CHANGING_TICK", False) and not auto:
            continue
        try:
            facts += fn(game, t0, t1, roller, prof) or []
        except Exception as e:
            facts.append({"type": "PHASE3_ERROR", "dm_only": True, "system": sysid, "error": repr(e)[:160]})
    return facts


def family_multipliers(g, sid=None, domain=None):
    """{bestiary family: multiplier} from the planar bleed and the food web (product).  {} when neither has state = the director's weights unchanged."""
    if not g or not _seams_on():
        return {}
    try:
        prof = P3.load(sid)
    except Exception:
        return {}
    out = {}
    for sysid, fn_name in (("planar", "family_multipliers"), ("foodweb", "family_multipliers")):
        if not P3.enabled(sysid, prof=prof):
            continue
        mod = _mod(sysid)
        fn = getattr(mod, fn_name, None) if mod else None
        if not fn:
            continue
        try:
            got = fn(g, prof) if sysid == "planar" else fn(g, prof, domain)
        except Exception:
            got = {}
        for k, v in (got or {}).items():
            out[k] = round(out.get(k, 1.0) * float(v), 4)
    return out
