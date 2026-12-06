#!/usr/bin/env python3.11
"""adjudicate.py (DMG-2024 build, area 7, GENERAL, every campaign): the ADJUDICATION BRAIN.  How a DM decides, not just how a die resolves.

  * should_roll(...)       ROLL ONLY IF the outcome is uncertain AND failure matters.  Otherwise: certain success, impossible, take-your-time
                           (no pressure + retry possible -> it works after ~10x the time), trivial failure, or a PASSIVE score.
  * dc(...)                the DC comes from the difficulty ladder (resolve.dc_for): a tier or an official fixed DC, never a raw number.
  * consequence(margin)    the CONSEQUENCE MENU: triumph / clean / success at a cost / failure with progress / failure / failure with a
                           complication, plus the campaign's own complications (dmg_profile adjudication.complications).
  * improvised_damage      severity (setback / dangerous / deadly) x level band -> dice and a save DC (SRD trap scaling).
  * answer / recall        IMPROVISED ANSWERS STAY CANON: every made-up fact (what is behind the door, the innkeeper's brother's name, the
                           price of a room) is recorded by question key; asking again returns the same answer; a different answer is refused
                           unless superseded (history kept, like a table's rulings ledger).  Proper names are cross-checked against the
                           campaign's canon registry (canon.py) when one exists.
  * ruling(...)            a rules call made at the table goes to the rulestack TABLE RULING layer (rulestack.rule).
Per campaign: dmg_profile.json adjudication {complications [...], answer_style, notes}.
CLI: cli.py adjudicate should-roll --uncertain --matters [--pressure --retry --impossible --passive] | dc <tier> | consequence <margin> |
     damage <severity> [--level N] [--roll] | answer <key> "<text>" [--supersede] | recall <key> | answers | ruling <kind:id> k=v --why"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
DMG_REF = [
    {"pages": "27-31", "section": "Resolving Outcomes"},
    {"pages": "29", "section": "Difficulty Class"},
    {"pages": "30", "section": "Consequences"},
    {"pages": "30", "section": "Improvising Damage"},
    {"pages": "31", "section": "Improvising Answers"},
]
import common, dmgprofile as DP


def T():
    return DP.table("adjudication")


def should_roll(uncertain=True, matters=True, pressure=True, retry=False, impossible=False, passive=False):
    s = T()["should_roll"]
    if impossible:
        return {"decision": "impossible", "roll": False, "say": s["impossible"]}
    if passive:
        return {"decision": "passive", "roll": False, "say": s["passive"]}
    if not uncertain:
        return {"decision": "certain_success", "roll": False, "say": s["certain_success"]}
    if not matters:
        if retry:
            return {"decision": "take_your_time", "roll": False, "say": s["take_your_time"], "time_factor": 10}
        return {"decision": "failure_trivial", "roll": False, "say": s["failure_trivial"]}
    if retry and not pressure:
        return {"decision": "take_your_time", "roll": False, "say": s["take_your_time"], "time_factor": 10}
    return {"decision": "roll", "roll": True, "say": s["roll"]}


def dc(tier=None, official=None):
    import resolve
    v, label = resolve.dc_for(tier=tier, official=official)
    return {"dc": v, "tier": label}


def consequence(margin, prof=None):
    prof = prof or DP.load()
    band = next(b for b in T()["consequences"]["bands"] if margin >= b["min"])
    local = (prof.get("adjudication") or {}).get("complications") or []
    out = {"margin": margin, "band": band["id"], "result": band["result"], "menu": list(band["menu"])}
    if band["id"] in ("complication", "at_a_cost", "close"):
        out["complications"] = local + T()["consequences"]["complications_generic"]
    return out


def _lv_index(level):
    level = int(level or 1)
    return 0 if level <= 4 else 1 if level <= 10 else 2 if level <= 16 else 3


def improvised_damage(severity, level, roller=None):
    tab = T()["improvised_damage"]
    if severity not in ("setback", "dangerous", "deadly"):
        raise ValueError("severity: setback | dangerous | deadly")
    i = _lv_index(level)
    expr = tab[severity][i]
    out = {"severity": severity, "level_band": tab["levels"][i], "dice": expr, "save_dc": T()["improvised_save_dc"][severity][i]}
    if roller is not None:
        out["rolled"] = roller.roll(expr, who="adjudicate", context=f"improvised damage ({severity}, levels {tab['levels'][i]})")["total"]
    return out


# ------------------------------------------------------------------ improvised answers stay canon
def _key(q):
    return common.slug(q)


def answers(g):
    return DP.peek_state(g, "adjudication").get("answers", {})


def recall(g, question):
    return answers(g).get(_key(question))


def _canon_check(text, sid=None):
    """Proper names in an improvised answer that the campaign's canon registry does not know (flagged, not refused)."""
    try:
        import canon
        if not canon.has_registry(sid):
            return []
        d = canon.load(sid)
        unknown = []
        for w in canon.words(text):
            if canon.is_real_name(w) and not canon.find(d, w, loose=True):
                unknown.append(w)
        return unknown
    except Exception:
        return []


def answer(g, question, text, by="DM", supersede=False, t=None, sid=None):
    st = DP.state(g, "adjudication")
    led = st.setdefault("answers", {})
    k = _key(question)
    prev = led.get(k)
    same = prev and prev["answer"].strip().lower() == str(text).strip().lower()
    if same:
        return prev                                                     # already canon: nothing changes
    if prev and not supersede:
        raise ValueError(f"already answered {question!r}: {prev['answer']!r} (t={prev.get('t')}). Keep it, or pass --supersede to pivot forward (history kept)")
    if prev and supersede:
        st.setdefault("history", []).append({"key": k, **prev, "superseded_t": t if t is not None else g.get("t")})
    led[k] = {"question": question, "answer": text, "by": by, "t": t if t is not None else g.get("t"), "new_names": _canon_check(text, sid)}
    return led[k]


def ruling(g, key, reading, why="", by="DM"):
    import rulestack
    return rulestack.rule(g, key, reading=reading, why=why, by=by)


# ------------------------------------------------------------------ CLI
def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "adjudicate", res)
    act, rest = (a.rest or ["should-roll"])[0], (a.rest or [])[1:]
    try:
        if act == "should-roll":
            r = should_roll(uncertain=not a.certain, matters=not a.trivial, pressure=not a.no_pressure, retry=a.retry, impossible=a.impossible, passive=a.passive)
            return out({"ok": True, "summary": r["say"], "facts": [{"type": "ADJUDICATE", "dm_only": True, **r}], **r})
        if act == "dc":
            r = dc(tier=rest[0] if rest else None, official=a.official)
            return out({"ok": True, "summary": f"DC {r['dc']} ({r['tier']})", "facts": [], **r})
        if act == "consequence":
            r = consequence(int(rest[0]))
            return out({"ok": True, "summary": f"{r['band']}: {r['menu'][0]}", "facts": [{"type": "CONSEQUENCE_MENU", "dm_only": True, **r}], **r})
        if act == "damage":
            prof = DP.load()
            lvl = a.level or (prof.get("party") or {}).get("level") or 1
            r = improvised_damage(rest[0], lvl, ctx.roller if a.roll else None)
            return out({"ok": True, "summary": f"{r['severity']} at levels {r['level_band']}: {r['dice']} (save DC {r['save_dc']})" + (f" -> {r['rolled']}" if "rolled" in r else ""), "facts": [], **r})
        st, g = s.peek()
        if act == "recall":
            r = recall(g, " ".join(rest))
            return out({"ok": True, "summary": r["answer"] if r else "not answered yet: improvise, then record it with `adjudicate answer`", "facts": [], "answer": r})
        if act == "answers":
            return out({"ok": True, "summary": f"{len(answers(g))} recorded answers", "facts": [], "answers": answers(g)})
        if act in ("answer", "ruling"):
            with s.mutate("adjudicate") as st2:
                g2 = s.game(st2)
                if act == "answer":
                    r = answer(g2, rest[0], " ".join(rest[1:]), by=a.by or "DM", supersede=a.supersede)
                else:
                    r = ruling(g2, rest[0], dict(x.split("=", 1) for x in rest[1:] if "=" in x), why=a.why or "", by=a.by or "DM")
                s.log("FACT", data={"type": "IMPROVISED_ANSWER" if act == "answer" else "TABLE_RULING", **r})
            return out({"ok": True, "summary": f"recorded ({act})", "facts": [{"type": "IMPROVISED_ANSWER" if act == "answer" else "TABLE_RULING", "dm_only": True, **r}], "record": r})
    except (KeyError, ValueError, IndexError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})
    return out({"ok": False, "summary": "usage: adjudicate should-roll|dc|consequence|damage|answer|recall|answers|ruling", "facts": []})


def register(add):
    s = add("adjudicate", cmd, help="DMG-2024 area 7 (DM-only): should-roll [--certain --trivial --no-pressure --retry --impossible --passive] | dc <tier> | consequence <margin> | damage <setback|dangerous|deadly> [--level --roll] | answer <key> <text> [--supersede] | recall <key> | answers | ruling <kind:id> k=v --why")
    s.add_argument("rest", nargs="*")
    for f in ("certain", "trivial", "no-pressure", "retry", "impossible", "passive", "roll", "supersede"):
        s.add_argument("--" + f, dest=f.replace("-", "_"), action="store_true")
    s.add_argument("--official"); s.add_argument("--level", type=int); s.add_argument("--by"); s.add_argument("--why")
