#!/usr/bin/env python3.11
"""cli_party.py (FB-57): CLI for party control, the boarding party, POV, split/rejoin and knowledge.  Registered from cli.build_parser().
control <id> player|engine|camp | party list|add|remove|camp|tag|untag|set|leader|sync|stats|init | combat-roster | pov <id>|status|scene | split <ids> <location> | rejoin | know add|list|share
Scope demo_harbor only.  DM-only bookkeeping printed for the front agent; the PLAYER-SAFE card is `party stats`."""
import json, sys

import party as PT, pov as PV


def _now(ctx):
    try:
        import cli_v2
        st, g = cli_v2.sess_of(ctx).peek()
        return st, int(g.get("t", 0))
    except Exception:
        return {}, None


def _res(ok, summary, facts=None, **kw):
    print(json.dumps({"ok": ok, "command": kw.pop("command", "party"), "summary": summary, "facts": facts or [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
    return 0 if ok else 2


def refresh(ctx):
    """Re-render the PLAYER board (POV caption + stats card) and push to Drive when auto/drive-sync is on and an encounter with a map exists. Never raises."""
    try:
        import settings, drivesync, boardrender
        ds = drivesync.enabled()
        if settings.load().get("board", "off") != "auto" and not ds:
            return None
        st = ctx.store.load()
        if not st.get("encounter"):
            return None
        sess = ((st.get("campaign") or {}).get("game") or {}).get("session") or "S001"
        r = boardrender.write_board(state=st, session=sess)
        out = {"player_png": r["player_png"], "tokens": r["n_player_tokens"]}
        if ds:
            out["drive_sync"] = "pushing in background" if drivesync.push_background() else "not started"
        return out
    except (Exception, SystemExit):
        return None


def _guard(cmd):
    if not PT.gated():
        import scope
        return _res(False, f"{cmd} is only available in the campaign scope {PT.SCOPE_ID!r} (active scope: {scope.active()!r})", command=cmd)
    return None


def cmd_control(ctx, a):
    g = _guard("control")
    if g is not None:
        return g
    st = PT.load()
    try:
        if a.mode is None:
            return _res(True, "control: " + ", ".join(f"{m['name']}={m['control']}" for m in st["members"].values()), [{"type": "PARTY", "roster": PT.list_view(st)}], command="control")
        r = PT.set_control(st, a.id, a.mode, swap=a.swap, force=a.force, combat=a.combat)
        PT.save(st)
        return _res(True, f"{r['name']}: control {r['was']} -> {r['control']} ({r['slot']}; in combat {r['combat_handler']})", [{"type": "CONTROL_SET", **r}, {"type": "COMBAT_ROSTER", "line": PT.roster_line(st)}], command="control", board=refresh(ctx))
    except PT.PartyError as e:
        return _res(False, f"ERROR: {e}", command="control")


def cmd_party(ctx, a):
    g = _guard("party")
    if g is not None:
        return g
    st = PT.load()
    act, cid = a.action, a.target
    enc = None
    try:
        enc = (ctx.store.load().get("encounter") or None)
    except Exception:
        pass
    try:
        if act in ("list", "init"):
            return _res(True, PT.roster_line(st, enc), [{"type": "PARTY", "roster": PT.list_view(st)}])
        if act == "stats":
            return _res(True, PV.caption(st), [{"type": "PARTY_CARD", "card": PV.player_card(st, enc), "player_safe": True}])
        if act == "set":
            key, val = cid, a.value
            if key not in PT.DEFAULT_SETTINGS:
                return _res(False, f"settings: {', '.join(PT.DEFAULT_SETTINGS)}")
            cur = st["settings"][key]
            st["settings"][key] = (str(val).lower() in ("on", "true", "1", "yes")) if isinstance(cur, bool) else int(val)
            if key == "cap" and st["settings"][key] > 4:
                st["settings"][key] = 4
            PT._log(st, "setting", f"{key} = {st['settings'][key]}"); PT.save(st)
            return _res(True, f"{key} = {st['settings'][key]}", [{"type": "PARTY", "roster": PT.list_view(st)}])
        if not cid:
            return _res(False, f"usage: party {act} <id>")
        if act == "add":
            r = PT.add_member(st, cid, name=a.name, owner=a.owner or "the DM", control=a.mode or "engine", swap=a.swap, follow=a.follow)
            msg = f"{r['member']['name']}: {r['placed']}"
        elif act == "tag":
            r = PT.tag_member(st, cid, name=a.name, kind=a.kind or "companion", owner=a.owner or "the DM"); msg = f"{r['member']['name']} tags along (engine-controlled)"
        elif act == "untag":
            r = PT.untag_member(st, cid); msg = f"{cid} stays at the ship"
        elif act == "camp":
            r = PT.camp_member(st, cid, area=a.area, force=a.force); msg = f"{r['name']} waits at the ship (camp), engine-controlled"
        elif act == "remove":
            r = PT.remove_member(st, cid, force=a.force); msg = f"{cid} removed from the roster"
        elif act == "leader":
            m = PT.member(st, cid)
            st["leader"] = m["id"]; PT._log(st, "leader", f"leader = {m['id']}"); r = {"leader": m["id"]}; msg = f"leader: {m['name']}"
        elif act == "sync":
            with ctx.store.mutate() as pst:
                changed = PT.sync_game_party(st, pst)
            r = {"added_to_game_party": changed}; msg = f"campaign.game.party synced ({len(changed)} added)"
        else:
            return _res(False, f"unknown party action {act}")
        PT.save(st)
        return _res(True, msg, [{"type": "PARTY_CHANGE", **r}, {"type": "COMBAT_ROSTER", "line": PT.roster_line(st, enc)}], board=refresh(ctx))
    except PT.PartyError as e:
        return _res(False, f"ERROR: {e}")


def cmd_combat_roster(ctx, a):
    g = _guard("combat-roster")
    if g is not None:
        return g
    st = PT.load()
    pst, _ = _now(ctx)
    enc = pst.get("encounter") if pst else None
    order = []
    if enc and enc.get("order"):
        rows = [{"id": i, "name": enc["combatants"][i]["name"], "initiative": enc["combatants"][i].get("initiative")} for i in enc["order"]]
        order = PT.annotate_order(st, rows, enc)
    cur = None
    if enc and enc.get("order") and enc.get("active"):
        cur = enc["order"][enc.get("turn_index", 0) % len(enc["order"])]
    return _res(True, PT.roster_line(st, enc), [{"type": "COMBAT_ROSTER", "line": PT.roster_line(st, enc), "party_hp": PT.hp_line(st, enc), "order": order, "current": cur, "roster": PT.list_view(st)}], command="combat-roster")


def cmd_pov(ctx, a):
    g = _guard("pov")
    if g is not None:
        return g
    st = PT.load()
    _, t = _now(ctx)
    try:
        who = (a.who or "status").lower()
        if who == "status":
            return _res(True, PV.caption(st), [PV.status(st, dm=a.dm)], command="pov")
        if who == "scene":
            r = PV.scene_set(st, a.scene, location=a.location, perceives=a.perceives, label=a.label); PT.save(st)
            return _res(True, f"scene {r['id']}: {r['location']}", [{"type": "SCENE", **r}], command="pov", board=refresh(ctx))
        if who == "card":
            return _res(True, PV.caption(st), [{"type": "PARTY_CARD", "card": PV.player_card(st), "player_safe": True}], command="pov")
        r = PV.switch(st, who, t); PT.save(st)
        return _res(True, f"POV: {r['name']} ({r['control']}); scene {r['scene']['label']}; with {', '.join(x['name'] for x in r['with']) or 'nobody'}", [r], command="pov", board=refresh(ctx))
    except PT.PartyError as e:
        return _res(False, f"ERROR: {e}", command="pov")


def cmd_split(ctx, a):
    g = _guard("split")
    if g is not None:
        return g
    st = PT.load()
    _, t = _now(ctx)
    try:
        r = PV.split(st, [x for x in a.ids.split(",") if x.strip()], a.location, label=a.label, perceives=a.perceives, t=t); PT.save(st)
        return _res(True, f"split: {', '.join(x['name'] for x in r['scene']['members'])} at {a.location}; POV stays with {PV._name(st, st['pov']['active'])}", [{"type": "SPLIT", **r}, {"type": "COMBAT_ROSTER", "line": PT.roster_line(st)}], command="split", board=refresh(ctx))
    except PT.PartyError as e:
        return _res(False, f"ERROR: {e}", command="split")


def cmd_rejoin(ctx, a):
    g = _guard("rejoin")
    if g is not None:
        return g
    st = PT.load()
    try:
        r = PV.rejoin(st, [x for x in a.ids.split(",") if x.strip()] if a.ids else None, to=a.to); PT.save(st)
        return _res(True, f"rejoined: {', '.join(PV._name(st, i) for i in r['moved']) or 'nobody to move'}", [{"type": "REJOIN", **r}], command="rejoin", board=refresh(ctx))
    except PT.PartyError as e:
        return _res(False, f"ERROR: {e}", command="rejoin")


def cmd_know(ctx, a):
    g = _guard("know")
    if g is not None:
        return g
    st = PT.load()
    try:
        if a.action == "add":
            r = PV.know_add(st, a.target or "shared", a.text or ""); PT.save(st)
            return _res(True, f"{r['to']} now knows: {r['entry']['text'][:80]}", [{"type": "KNOWLEDGE", **r}], command="know")
        if a.action == "share":
            r = PV.know_share(st, a.target, a.value); PT.save(st)
            return _res(True, "shared with the party", [{"type": "KNOWLEDGE", **r}], command="know")
        return _res(True, "knowledge", [{"type": "KNOWLEDGE", **PV.know_list(st, a.target)}], command="know")
    except PT.PartyError as e:
        return _res(False, f"ERROR: {e}", command="know")


def register(sp, add, helpers):
    s = add("control", cmd_control, help="FB-57: per-character control switch player|engine|camp (every party member and companion)")
    s.add_argument("id", nargs="?"); s.add_argument("mode", nargs="?", choices=["player", "engine", "camp"]); s.add_argument("--swap"); s.add_argument("--force", action="store_true")
    s.add_argument("--combat", choices=["auto", "owner", "default"], help="who picks his combat action: auto = the engine, owner = prompt the front agent")
    s = add("party", cmd_party, help="FB-57: the BOARDING PARTY (max 4 slots, leader the hero), tag-alongs and the ship-camp roster")
    s.add_argument("action", choices=["list", "init", "add", "remove", "camp", "tag", "untag", "set", "leader", "sync", "stats"]); s.add_argument("target", nargs="?"); s.add_argument("value", nargs="?")
    s.add_argument("--mode", choices=["player", "engine"]); s.add_argument("--swap"); s.add_argument("--follow", action="store_true"); s.add_argument("--name"); s.add_argument("--owner"); s.add_argument("--kind", choices=["companion", "npc", "crew"])
    s.add_argument("--area"); s.add_argument("--force", action="store_true")
    add("combat-roster", cmd_combat_roster, help="FB-57: who is player / engine / camp, initiative order with handlers")
    s = add("pov", cmd_pov, help="FB-57: switch point of view (`pov <id>`), `pov status`, `pov scene`, `pov card`")
    s.add_argument("who", nargs="?"); s.add_argument("--scene"); s.add_argument("--location"); s.add_argument("--perceives"); s.add_argument("--label")
    s = add("split", cmd_split, help="FB-57: split a group off to a location (parallel scenes, one clock)"); s.add_argument("ids", help="comma list"); s.add_argument("location"); s.add_argument("--label"); s.add_argument("--perceives")
    s = add("rejoin", cmd_rejoin, help="FB-57: bring split groups back to the POV scene"); s.add_argument("ids", nargs="?"); s.add_argument("--to")
    s = add("know", cmd_know, help="FB-57: per-character and shared knowledge"); s.add_argument("action", choices=["add", "list", "share"]); s.add_argument("target", nargs="?"); s.add_argument("value", nargs="?"); s.add_argument("--text")
