#!/usr/bin/env python3.11
"""planar.py (Phase 3 #9, 2026-12-05, GENERAL, every campaign): PLANAR BLEED.  Proximity to a plane is a pressure you feel.

Each campaign holds ONE pressure meter (0..10) for the plane bleeding into it (profile planar.plane: e.g. an infernal plane for a city campaign, Water for a sea campaign).
Story events move it (`shift`: a ritual, a rift, a cleansed shrine, a destroyed artifact; bus events listed in the profile move it too).
THRESHOLDS (data/tables/planar_bleed.json, + campaign flavor) switch effects on when the meter reaches them and OFF when it falls back:
  signs      what the characters notice (announced in fiction)
  weather    multipliers on the weather chain's next drawn days (clock.py passes weather_bias(game) to weather.roll_day; none = unchanged)
  spells     tagged modifiers (fire surges, holy light strains, water answers ...), ADVISORY: listed in one DM-visible place and announced
  creatures  bestiary family multipliers (phase3_hooks.family_multipliers -> bestiary_director.domain_tiers)
  mood/npc   NPC mood lean and behaviour notes
Nothing is ever written onto a character: every effect is computed from the meter, so every effect is reversible.
The director treats the meter as a campaign clock (director_items); crossing a threshold publishes `planar_threshold` (rumors pick it up).

State: game['phase3']['planar'] = {meter, history[]}.
CLI: planar status | shift <+/-n> --why "<reason>" | spell <name> | effects   (DM-only)"""
import phase3profile as P3

SYS = "planar"


def T():
    return P3.table("planar_bleed")


def cfg(prof):
    return prof.get(SYS) or {}


def plane(prof):
    pid = cfg(prof).get("plane")
    return pid, (T()["planes"].get(pid) if pid else None)


def meter(g, prof):
    s = P3.peek_state(g, SYS)
    return float(s["meter"]) if "meter" in s else float(cfg(prof).get("start", 0))


def thresholds(prof):
    pid, pl = plane(prof)
    if not pl:
        return []
    extra = cfg(prof).get("flavor") or {}
    out = []
    for th in pl["thresholds"]:
        t = dict(th)
        if extra.get(th["id"]):
            t["signs"] = list(extra[th["id"]]) + list(th.get("signs") or [])
        out.append(t)
    return out


def active(g, prof, m=None):
    m = meter(g, prof) if m is None else m
    return [th for th in thresholds(prof) if m >= th["at"]]


def shift(g, n, why, prof=None, t=None):
    """Move the meter by n (clamped).  -> {from, to, on[], off[]}.  Crossing thresholds publishes planar_threshold."""
    prof = prof or P3.load()
    lo, hi = T()["meter"]["min"], T()["meter"]["max"]
    s = P3.state(g, SYS)
    before = meter(g, prof)
    after = max(lo, min(hi, before + float(n)))
    s["meter"] = after
    s.setdefault("history", []).append({"t": P3.now(g) if t is None else t, "from": before, "to": after, "why": why})
    on = [th["id"] for th in thresholds(prof) if before < th["at"] <= after]
    off = [th["id"] for th in thresholds(prof) if after < th["at"] <= before]
    for tid in on:
        th = next(x for x in thresholds(prof) if x["id"] == tid)
        P3.publish(g, "planar_threshold", {"id": tid, "sign": (th.get("signs") or [""])[0], "place": g.get("place")}, prof=prof)
    return {"from": before, "to": after, "on": on, "off": off, "why": why}


def effects(g, prof, m=None):
    """The ONE DM-visible list of everything the bleed is doing right now."""
    acts = active(g, prof, m)
    out = {"meter": meter(g, prof) if m is None else m, "plane": plane(prof)[0], "signs": [], "weather": weather_bias(g, prof, m), "spells": {}, "creatures": family_multipliers(g, prof, m),
           "mood_lean": mood_lean(g, prof, m), "npc": []}
    for th in acts:
        out["signs"] += th.get("signs") or []
        for tag, sp in (th.get("spells") or {}).items():
            out["spells"].setdefault(tag, []).append({"from": th["id"], **sp})
        if th.get("npc"):
            out["npc"].append(th["npc"])
        if (th.get("mood") or {}).get("note"):
            out["npc"].append(th["mood"]["note"])
    return out


def weather_bias(g, prof=None, m=None):
    """{weather state: multiplier} for the next drawn days (product over active thresholds); {} = no bias."""
    prof = prof or P3.load()
    out = {}
    for th in active(g, prof, m):
        for k, v in (th.get("weather") or {}).items():
            out[k] = round(out.get(k, 1.0) * float(v), 4)
    return out


def family_multipliers(g, prof=None, m=None):
    prof = prof or P3.load()
    out = {}
    for th in active(g, prof, m):
        for k, v in (th.get("creatures") or {}).items():
            out[k] = round(out.get(k, 1.0) * float(v), 4)
    return out


def mood_lean(g, prof=None, m=None):
    prof = prof or P3.load()
    return max([int((th.get("mood") or {}).get("lean", 0)) for th in active(g, prof, m)] or [0])


def spell_tags(spell):
    s = str(spell or "").lower().replace("_", " ")
    out = []
    for tag, spec in T()["spell_tags"].items():
        if any(w in s for w in spec["words"]):
            out.append(tag)
    return out


def spell_mods(g, spell, prof=None, m=None):
    """-> the advisory modifiers that apply to this spell right now ([] when the meter is low or the spell is untouched)."""
    prof = prof or P3.load()
    tags = spell_tags(spell)
    out = []
    for th in active(g, prof, m):
        for tag in tags:
            sp = (th.get("spells") or {}).get(tag)
            if sp:
                out.append({"tag": tag, "from": th["id"], **sp})
    return out


def director_items(g):
    prof = P3.load()
    if not plane(prof)[1]:
        return []
    m = meter(g, prof)
    nxt = next((th for th in thresholds(prof) if th["at"] > m), None)
    return [{"plane": plane(prof)[0], "meter": m, "active": [th["id"] for th in active(g, prof)], "next": (nxt or {}).get("id"), "next_at": (nxt or {}).get("at")}]


def _on_event(g, ev, ctx):
    prof = ctx.get("prof") or P3.load()
    mv = (cfg(prof).get("event_shifts") or {}).get(ev["k"])
    if mv is None:
        return []
    r = shift(g, mv, f"event {ev['k']}", prof)
    return [{"type": "PLANAR_SHIFT", "dm_only": True, **r}]


def _subs():
    kinds = set()
    for sid in tuple(P3.registry()) if hasattr(P3, "registry") else ("demo",):
        try:
            kinds |= set((P3.load(sid).get(SYS) or {}).get("event_shifts") or {})
        except Exception:
            pass
    return {k: _on_event for k in kinds | {"rift_opened", "rift_sealed", "shrine_cleansed", "ritual_completed", "artifact_destroyed"}}


SUBSCRIBES = _subs()


# ------------------------------------------------------------------ CLI
USAGE = 'planar status | effects | shift <+/-n> --why "<reason>" | spell <name>   (DM-only)'


def _body(g, a, prof, roller, dm):
    import cli_phase3 as C
    C.need_dm(dm, "planar")
    act, rest = (a.rest or ["status"])[0], (a.rest or [])[1:]
    if act in ("status", "effects"):
        e = effects(g, prof)
        return {"summary": f"{e['plane']} pressure {e['meter']:g}/10; active: {', '.join(th['id'] for th in active(g, prof)) or 'none'}", "effects": e}
    if act == "shift":
        r = shift(g, float(rest[0]), a.why or "unspecified", prof)
        return {"summary": f"planar pressure {r['from']:g} -> {r['to']:g}" + (f"; ON {r['on']}" if r["on"] else "") + (f"; OFF {r['off']}" if r["off"] else ""), "result": r,
                "facts": [{"type": "PLANAR_SIGN", "line": s} for tid in r["on"] for s in (next(x for x in thresholds(prof) if x["id"] == tid).get("signs") or [])[:1]]}
    if act == "spell":
        mods = spell_mods(g, " ".join(rest), prof)
        return {"summary": f"{' '.join(rest)}: {len(mods)} planar modifier(s)", "mods": mods}
    raise ValueError("usage: " + USAGE)


def cmd(ctx, a):
    import cli_phase3 as C
    return C.run(ctx, "planar", _body)


def register(add):
    import cli_phase3 as C
    s = add("planar", cmd, help="Phase 3 #9 planar bleed (pressure meter, thresholds, weather/spell/creature/mood effects): " + USAGE)
    s.add_argument("rest", nargs="*"); s.add_argument("--why"); C.scope_arg(s)
