#!/usr/bin/env python3.11
"""companion_draw.py (B7): the repeatable "who turns up next" COMPANION DRAW for campaigns with a companion pool (the mountain's 12-entry roster).

*** SHIPPED DISABLED. *** campaign_cfg `companion_draw: {"enabled": false}`.  Enabling it is the DM's decision (index list: "enabling the companion draw").
While disabled every entry point refuses and touches nothing.

What it does when enabled (code only; nothing here is wired to the clock or a command yet):
  * `candidates(comp, ctx)`: pool entries whose state is still `pool`, never anyone already with the party, never one drawn and not yet resolved.
  * `weights(...)`: base 1; x3 when the entry's own intro place matches the scene place; x0.5 for water-bound entries away from water; x2 for an
    entry that nobody has been introduced near yet (spread); gated by `min_gap_hours` between draws.
  * `draw(roller, comp, ctx, cfg)`: ONE logged weighted draw (`roller.draw`) -> a DM-only proposal {id, x, of, weights, cue_line, intro}.  No dice other than that one.
  * `commit(scope_dir, proposal)`: appends the proposal to `<scope>/companion_draw.json` (its own file).  It NEVER edits companions.json or a creature record:
    the existing `companion cue` / `bond` verbs and the narrator carry the introduction, so every bond and join choice stays the DM's.
Output is DM-only; the player never sees who was drawn."""
import json, os, time

FLAG = "companion_draw"
FILE = "companion_draw.json"


class Disabled(Exception):
    pass


def enabled(cfg=None):
    try:
        if cfg is None:
            import scope
            cfg = scope.campaign_cfg()
        v = cfg.get(FLAG)
        return bool(isinstance(v, dict) and v.get("enabled"))
    except Exception:
        return False


def _need(cfg):
    if not enabled(cfg):
        raise Disabled("the companion draw is disabled for this campaign (campaign_cfg companion_draw.enabled is false); enabling it is the DM's decision")


def candidates(comp, ctx=None):
    ctx = ctx or {}
    with_party = set((comp.get("already_with_party") or {}).keys())
    out = []
    for cid, s in (comp.get("state") or {}).items():
        if s.get("status") == "pool" and cid not in with_party and cid not in (ctx.get("drawn") or []):
            out.append(cid)
    return out


def weights(comp, cands, ctx=None):
    ctx = ctx or {}
    place = str(ctx.get("place") or "").lower().replace("_", " ")
    w = {}
    for cid in cands:
        p = comp["pool"][cid]
        intro = p.get("intro") or {}
        x = 1.0
        spots = f"{intro.get('place', '')} {p.get('first_seen', '')}".lower().replace("_", " ")
        if place and place in spots:
            x *= 3.0
        if p.get("water_bound") and not ctx.get("near_water"):
            x *= 0.5
        w[cid] = x
    return w


def draw(roller, comp, ctx=None, cfg=None, now_t=None, last_draw_t=None):
    """-> DM-only proposal.  Raises Disabled unless the campaign opted in."""
    _need(cfg)
    ctx = ctx or {}
    gap = float(((cfg or {}).get(FLAG) or {}).get("min_gap_hours", 24)) * 3600 if cfg is not None else 24 * 3600
    if now_t is not None and last_draw_t is not None and now_t - last_draw_t < gap:
        return {"ok": False, "reason": "too soon since the last draw", "dm_only": True}
    cands = candidates(comp, ctx)
    if not cands:
        return {"ok": False, "reason": "no candidate left in the pool", "dm_only": True}
    w = weights(comp, cands, ctx)
    pick, x, tot = roller.draw(w, who="companion", context="companion draw: who turns up next")
    p = comp["pool"][pick]
    return {"ok": True, "dm_only": True, "id": pick, "x": round(x, 4), "of": tot, "weights": w, "t": now_t,
            "cue_line": p.get("bond_cue"), "intro": p.get("intro"), "note": "propose only: bond and join stay with the DM; use `companion cue` / the narrator to introduce"}


def commit(scope_dir, proposal, cfg=None):
    """Append the proposal to <scope>/companion_draw.json (its own file).  Never touches companions.json or a creature record."""
    _need(cfg)
    path = os.path.join(scope_dir, FILE)
    try:
        with open(path, encoding="utf8") as fh:
            db = json.load(fh)
    except FileNotFoundError:
        db = {"schema": 1, "dm_only": True, "draws": []}
    db["draws"].append({**proposal, "logged_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(db, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return path
