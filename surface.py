#!/usr/bin/env python3.11
"""surface.py (FB-135): the SURFACING LAYER. Things that live in the back end must come into the text feed; the player never has to remember to ask.

Every command output passes through cli.emit(); this module adds an `on_emit` hook there. After a BEAT (a time-advancing or story command, never during combat) it collects OPEN LOOPS from the
subsystems that own deadlines and attaches the ones that are NEW, ESCALATED or due a daily reminder:
    out["surfaced"]      DM-only packet: id, kind, severity, what is happening, a way to deliver it in the fiction, the consequence if ignored
    engine_strip         one PLAYER-SAFE line ("OPEN LOOP: ...") so the player sees it in the feed
Sources: quests (offered hooks closing or lapsed), allies (unpaid promises), crew pay (arrears), security (jailed, wanted), plus anything registered with `surface add` (a deadline you set by hand).
Severity: info < closing < lapsed < overdue.  Dedupe state is a SIDECAR (<scope>/surface_state.json): an item re-surfaces when its severity rises, then once per world day while it stays lapsed or
overdue, until `surface ack <id>` or it is resolved.  Nothing here changes game state, rolls dice, advances time or resolves a quest. The engine suggests; the player decides.
On request: `surface due` (open loops now), `surface ledger` (the whole company in one view: purse, inventory, crew pay, quests, relationships, promises, security, supplies), `surface ack <id>`, `surface add`.
"""
import json, os

import common

DAY = 86400
SEV = {"info": 0, "closing": 1, "lapsed": 2, "overdue": 3}
BEATS = {"advance-time", "travel", "rest", "say", "turn", "check", "search", "read", "resume-brief", "time", "go", "plan-next", "wander", "camp"}
FRESH_COMMANDS = {"advance-time", "travel", "rest", "resume-brief", "camp", "go"}


def _scope_dir():
    import scope
    return scope.scope_dir(scope.active())


def state_path(sd=None):
    return os.path.join(sd or _scope_dir(), "surface_state.json")


def load_state(sd=None):
    try:
        with open(state_path(sd), encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        return {"seen": {}, "manual": {}, "last_eval_t": 0}


def save_state(st, sd=None):
    common.atomic_write_json(state_path(sd), st)


# ------------------------------------------------------------------ collectors (each returns a list of items; each fails soft)
def _quests(st, g):
    import quests
    opts = {k: None for k in ("note", "player_note", "choice", "by", "talking", "at", "scene", "met", "found", "main_node")}
    opts.update(asked=False, force=False)
    r = quests.run(["due"], True, g, st, opts)
    out = []
    for it in r.get("lapsing") or []:
        lapsed = it.get("status") == "lapsed"
        left = it.get("hours_left")
        out.append({"id": f"quest:{it['id']}", "kind": "quest", "severity": "lapsed" if lapsed else "closing", "title": it.get("title"),
                    "player_line": f"{it.get('title')}: " + ("the window has closed" if lapsed else f"time is short (about {int(left or 0)}h left)"),
                    "dm": it.get("hint") or "an offered hook is closing", "node": it["id"],
                    "deliver": "a messenger, a rumor, or the person themselves brings word that time is short / that it came to nothing",
                    "consequence": "the hook goes cold: mark it missed (`quests mark ID missed`) or extend it in the fiction; the person or place moves on"})
    return out


def _promises(st, g):
    import allies
    out = []
    for p in allies.due():
        out.append({"id": f"promise:{p['ally']}:{p['id']}", "kind": "promise", "severity": "info", "title": p["name"],
                    "player_line": f"A promise is still unpaid to {p['name']}", "dm": f"{p['name']} was promised: {p['promise']} (bond {p['bond']})",
                    "deliver": "they remind the party, or their manner cools", "consequence": p["if_unpaid"]})
    return out


def _crewpay(st, g):
    import crewpay
    if not crewpay.gated():
        return []
    s = crewpay.load(create=False) if "create" in crewpay.load.__code__.co_varnames else crewpay.load()
    day = crewpay.day_of(g["t"])
    out = []
    for m in (s.get("members") or {}).values() if isinstance(s.get("members"), dict) else s.get("members") or []:
        a = crewpay.arrears(m, day)
        if a > 0:
            d = crewpay.days_due(m, day)
            sev = "overdue" if d >= 7 else "lapsed" if d >= 3 else "closing"
            out.append({"id": f"pay:{m.get('id') or m.get('name')}", "kind": "crew_pay", "severity": sev, "title": m.get("name"),
                        "player_line": f"{m.get('name')} is owed pay ({d} days)", "dm": f"{m.get('name')}: {d} days due, {a} sp owed, stage {crewpay.stage_for(d)}",
                        "deliver": "grumbling at the rail, a hand asks the mate, a delegation at the cabin door", "consequence": "loyalty falls; desertion odds rise"})
    return out


def _security(st, g):
    import security
    s = security.load_state()
    out = []
    for pc, rec in (s.get("jailed") or {}).items():
        if rec.get("status") == "jailed":
            out.append({"id": f"jail:{pc}", "kind": "jail", "severity": "info", "title": pc, "player_line": f"{pc} is in custody at {rec['jail']}",
                        "dm": f"{pc} jailed ({rec['act']}, magnitude {rec['magnitude']}), sentence about {rec['sentence_days']} days; chest {rec['chest']}", "deliver": "the cell, the jailer, a visitor",
                        "consequence": "release by serving, a fine, escape or rescue (`security release`)"})
        elif rec.get("status") == "fugitive":
            out.append({"id": f"fugitive:{pc}", "kind": "wanted", "severity": "lapsed", "title": pc, "player_line": f"{pc} is wanted",
                        "dm": f"{pc} escaped {rec['jail']}; the equipment chest {rec['chest']} is still there", "deliver": "posters, a guard's long look, a bounty rumor", "consequence": "re-arrest or a fight if seen"})
    return out


def _appointments(st, g, sd=None):
    """APPOINTMENTS: a person waits at a place from `at_t` for `wait_s`, then leaves. Before: an info line; while waiting: closing (hours left); after: LAPSED, and the opportunity is gone
    (the item closes itself, an optional quest node is marked missed, and the `on_miss` text is what the world did). Real time passing is what ends it, not the narrator remembering."""
    out = []
    S = load_state(sd)
    for aid, a in (S.get("appts") or {}).items():
        if a.get("done"):
            continue
        t = g["t"]
        end = a["at_t"] + a["wait_s"]
        if t < a["at_t"]:
            if a["at_t"] - t <= a.get("remind_s", 6 * 3600):
                out.append({"id": f"appt:{aid}", "kind": "appointment", "severity": "info", "priority": a.get("priority", 3), "title": a["title"],
                            "player_line": f"{a['title']}: in about {max(1, int((a['at_t'] - t) / 3600))}h" + (f" at {a['where']}" if a.get("where") else ""),
                            "dm": a.get("detail", ""), "deliver": "a bell, the tide, a note, someone mentions the hour", "consequence": a.get("on_miss", "they will not wait forever"), "due_t": a["at_t"]})
        elif t <= end:
            left = (end - t) / 3600.0
            out.append({"id": f"appt:{aid}", "kind": "appointment", "severity": "closing", "priority": a.get("priority", 3), "title": a["title"],
                        "player_line": f"{a['title']}: they are waiting" + (f" at {a['where']}" if a.get("where") else "") + f" (about {max(0.1, round(left, 1))}h more)",
                        "dm": a.get("detail", ""), "deliver": "see them still there, checking the sun, growing impatient", "consequence": a.get("on_miss", "they leave"), "due_t": end})
        else:
            out.append({"id": f"appt:{aid}", "kind": "appointment", "severity": "lapsed", "expired": True, "priority": a.get("priority", 3), "title": a["title"],
                        "player_line": f"{a['title']}: they did not wait", "dm": a.get("detail", ""), "deliver": "an empty pier, a shrug from a dockhand, word that they sailed",
                        "consequence": a.get("on_miss", "the chance is gone"), "due_t": end, "node": a.get("node")})
    return out


def _journeys(st, g, sd=None):
    """JOURNEYS: a baseline trip (sail five days). Each new world day on the way surfaces one line (day k of N); the ETA surfaces when reached. Encounters ride on top: use `wander` / `encounter-plan`."""
    out = []
    S = load_state(sd)
    for jid, j in (S.get("journeys") or {}).items():
        if j.get("done"):
            continue
        t = g["t"]
        day = int((t - j["start_t"]) // DAY) + 1
        total = max(1, int(round((j["eta_t"] - j["start_t"]) / DAY)))
        if t >= j["eta_t"]:
            out.append({"id": f"journey:{jid}:eta", "kind": "journey", "severity": "closing", "priority": j.get("priority", 5), "title": j["label"], "player_line": f"{j['label']}: the expected landfall is here",
                        "dm": f"baseline {total} days reached", "deliver": "land on the horizon, birds, a change in the water", "consequence": "arrive, or find the way delayed"})
        else:
            out.append({"id": f"journey:{jid}:d{day}", "kind": "journey", "severity": "info", "priority": j.get("priority", 5), "title": j["label"],
                        "player_line": f"{j['label']}: day {day} of about {total}", "dm": f"{(j['eta_t'] - t) / DAY:.1f} days to go; this is a window for a natural encounter (`encounter-plan`, `wander`) or a quiet watch",
                        "deliver": "weather, a sail on the horizon, a crew moment, a rest event", "consequence": "none: the baseline simply runs"})
    return out


def _manual(st, g, sd=None):
    out = []
    S = load_state(sd)
    for mid, m in (S.get("manual") or {}).items():
        if m.get("done"):
            continue
        late = g["t"] - m["due_t"]
        sev = "closing" if -m.get("warn_s", DAY) <= late < 0 else "lapsed" if 0 <= late < 3 * DAY else "overdue" if late >= 3 * DAY else None
        if sev:
            out.append({"id": f"manual:{mid}", "kind": "manual", "severity": sev, "title": m["title"], "player_line": f"{m['title']}: " + ("due soon" if sev == "closing" else "overdue"),
                        "dm": m.get("detail", ""), "deliver": m.get("deliver", "someone reminds the party"), "consequence": m.get("consequence", "")})
    return out


COLLECTORS = (_quests, _promises, _crewpay, _security)


def collect(st, g, sd=None):
    items, errs = [], []
    for fn in COLLECTORS:
        try:
            items += fn(st, g)
        except Exception as e:
            errs.append(f"{fn.__name__}: {type(e).__name__}: {e}"[:140])
    for fn in (_manual, _appointments, _journeys):
        try:
            items += fn(st, g, sd)
        except Exception as e:
            errs.append(f"{fn.__name__}: {e}"[:140])
    for it in items:
        it.setdefault("priority", 5)
    return items, errs


def select_new(items, S, t, cap=3):
    """Pure. Which items surface now, in PRECEDENCE order: severity (overdue > lapsed > closing > info), then priority (1 first), then the earliest deadline; at most `cap` per beat, the rest wait.
    An item surfaces when it is new, its severity rose, or it is lapsed/overdue and a world day has passed since it was mentioned. Acked items stay quiet. Items that vanished are forgotten."""
    seen = S.setdefault("seen", {})
    cand = []
    live = {i["id"] for i in items}
    for it in items:
        e = seen.get(it["id"])
        sv = SEV[it["severity"]]
        if e and e.get("acked") and sv <= e.get("level", 0):
            continue
        if not e or sv > e.get("level", -1) or (sv >= SEV["lapsed"] and t - e.get("last_t", 0) >= DAY and not it.get("expired")):
            cand.append(it)
    cand.sort(key=lambda i: (-SEV[i["severity"]], i.get("priority", 5), i.get("due_t", 1 << 60)))
    out = cand[:cap]
    for it in out:
        e = seen.get(it["id"])
        seen[it["id"]] = {"level": SEV[it["severity"]], "first_t": (e or {}).get("first_t", t), "last_t": t, "acked": bool(it.get("expired"))}
    for k in list(seen):
        if k not in live and not k.startswith("appt:"):
            seen.pop(k)
    return out


def on_emit(ctx, command, raw_facts, out):
    """Attach OPEN LOOPS to a beat's output. Never raises into a command."""
    try:
        if command not in BEATS or not out.get("ok", True):
            return
        stt = ctx.st if hasattr(ctx, "st") else {}
        g = ((stt.get("campaign") or {}).get("game")) or {}
        if "t" not in g:
            return
        enc = stt.get("encounter") or {}
        if enc.get("status") == "active" or enc.get("order") and enc.get("status") != "ended":
            return                                                # no new loops during a fight
        S = load_state()
        if command not in FRESH_COMMANDS and g["t"] - S.get("last_eval_t", 0) < 300:
            return                                                # at most one evaluation per five world-minutes on ordinary beats
        items, errs = collect(stt, g)
        new = select_new(items, S, g["t"])
        S["last_eval_t"] = g["t"]
        save_state(S)
        for it in new:
            if it.get("expired") and it["id"].startswith("appt:"):          # the opportunity is gone: close it for good; optionally mark its quest node missed
                S2 = load_state(); a = (S2.get("appts") or {}).get(it["id"][5:])
                if a:
                    a["done"] = True; a["missed"] = True; save_state(S2)
                    if it.get("node"):
                        try:
                            import quests
                            quests.run(["mark", it["node"], "missed"], True, g, stt, {k: None for k in ("note", "player_note", "choice", "by", "talking", "at", "scene", "met", "found", "main_node")} | {"asked": False, "force": True})
                        except Exception:
                            pass
        if new:
            out["surfaced"] = [{k: v for k, v in i.items() if k != "player_line"} | {"player_line": i["player_line"]} for i in new]
            out["surfaced_note"] = "DM-ONLY packet: weave each into the fiction (the `deliver` idea), then `surface ack ID` when the player has acted or been told. Player-safe lines are already in the strip."
            out.setdefault("engine_strip", []).append("OPEN LOOP: " + "; ".join(i["player_line"] for i in new))
        if errs:
            out["surface_errors"] = errs
    except Exception as e:
        out["surface_error"] = f"{type(e).__name__}: {e}"[:160]


# ------------------------------------------------------------------ on-request views
def ack(item_id, g_t, sd=None):
    S = load_state(sd)
    e = S.setdefault("seen", {}).setdefault(item_id, {"level": 0, "first_t": g_t, "last_t": g_t})
    e["acked"] = True
    save_state(S, sd)
    return e


def add_manual(mid, title, due_t, detail="", warn_s=DAY, deliver="", consequence="", sd=None):
    S = load_state(sd)
    S.setdefault("manual", {})[mid] = {"title": title, "due_t": due_t, "detail": detail, "warn_s": warn_s, "deliver": deliver, "consequence": consequence}
    save_state(S, sd)
    return S["manual"][mid]


def ledger(st, g):
    """The whole company in one DM-only view. Each section fails soft and says so."""
    L, errs = {}, []

    def sec(name, fn):
        try:
            L[name] = fn()
        except Exception as e:
            errs.append(f"{name}: {type(e).__name__}: {e}"[:140])
    import purse
    sec("purse", lambda: {"coin": purse.label(purse.purse(g)), "inventory": {k: list(v) for k, v in purse.items(g).items() if v}})

    def crew():
        import crewpay
        if not crewpay.gated():
            return "n/a"
        s = crewpay.load(); day = crewpay.day_of(g["t"])
        ms = s["members"].values() if isinstance(s["members"], dict) else s["members"]
        return {"chest": crewpay.chest_label(s), "owed": [{"name": m["name"], "days": crewpay.days_due(m, day), "owed_sp": crewpay.arrears(m, day), "wage": m["wage"]} for m in ms if crewpay.days_due(m, day)]}
    sec("crew_pay", crew)
    sec("quests", lambda: (lambda r: {"summary": r.get("summary"), "closing_or_lapsed": r.get("lapsing")})(__import__("quests").run(["due"], True, g, st, {**{k: None for k in ("note", "player_note", "choice", "by", "talking", "at", "scene", "met", "found", "main_node")}, "asked": False, "force": False})))

    def rel():
        import affinity
        s = affinity.load(create=False)
        return {cid: {"warmth": affinity.warmth_word(c), "mood": affinity.mood_word(affinity.mood_value(c))} for cid, c in s["companions"].items() if c.get("tracking")}
    sec("relationships", rel)
    sec("promises", lambda: __import__("allies").due())

    def sc():
        import security
        s = security.load_state()
        return {"standing": s.get("standing"), "jailed": {k: v["status"] for k, v in (s.get("jailed") or {}).items()}}
    sec("security", sc)
    sec("supplies", lambda: {k: v for k, v in (g.get("supplies") or {}).items() if k in ("rations", "party_size", "eating", "water")})
    L["open_loops"], e2 = collect(st, g)
    return {"ledger": L, "errors": errs + e2}


def add_appointment(aid, title, at_t, wait_hours, where="", detail="", on_miss="", node=None, priority=3, remind_hours=6, sd=None):
    S = load_state(sd)
    S.setdefault("appts", {})[aid] = {"title": title, "at_t": at_t, "wait_s": int(wait_hours * 3600), "where": where, "detail": detail, "on_miss": on_miss, "node": node,
                                      "priority": priority, "remind_s": int(remind_hours * 3600)}
    save_state(S, sd)
    return S["appts"][aid]


def kept_appointment(aid, sd=None):
    S = load_state(sd)
    a = (S.get("appts") or {}).get(aid)
    if not a:
        raise KeyError(f"no appointment {aid!r}")
    a["done"] = True; a["kept"] = True
    save_state(S, sd)
    return a


def start_journey(jid, label, start_t, days, priority=5, sd=None):
    S = load_state(sd)
    S.setdefault("journeys", {})[jid] = {"label": label, "start_t": start_t, "eta_t": start_t + int(days * DAY), "priority": priority}
    save_state(S, sd)
    return S["journeys"][jid]


def end_journey(jid, sd=None):
    S = load_state(sd)
    j = (S.get("journeys") or {}).get(jid)
    if not j:
        raise KeyError(f"no journey {jid!r}")
    j["done"] = True
    save_state(S, sd)
    return j
