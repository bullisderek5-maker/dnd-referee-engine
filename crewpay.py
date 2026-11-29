#!/usr/bin/env python3.11
"""crewpay.py (FB-40): CREW PAY for the campaign 'the demo campaign' ONLY (scope demo_harbor).  Scope-gated: every entry point is inert in any other scope.

Two classes:  hired (paid wages, tracked)  |  inseparable (the DM's best friends: no pay tracking, they just stay).
State: <scope dir>/crewpay.json (like drivesync.json): roster, ship_chest {gp,sp}, admiral_purse (held apart, never spendable), levers, log.
Time: clock.advance() calls on_time() once per advance (any advance-time / rest / travel / combat charge).  Each MIDNIGHT crossed is one completed day.
  days_due(day) = max(0, day-1-paid_through)      arrears = days_due*wage - credit
Escalation (days unpaid): <=3 grace/content | 4-5 grumbling | 6-7 demanding | 8+ ultimatum (crew_confrontation) | from day 10, once already at ultimatum
at the start of the day, a DAILY desertion roll (the engine's logged weighted draw; never biased).
  p_desert = 0.10 + 0.03*(days_due-8) + 0.04*(5-loyalty) - levers(persuasion/intimidation) - 0.05 if shareholder   clamped 0.02..0.90
Difficulty is only these design levers; the roll itself is fair.  Loyalty 0-10: grievance steps -1, paying up +1, bonus +1/+2, persuasion win +1, intimidation -1.
"""
import os, sys, json, time, re

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
FILE = "crewpay.json"
GRACE = 3
STAGES = ["content", "grumbling", "demanding", "ultimatum", "deserting"]
DESERT_FROM = 10
START_DAY = 247                       # 5 Eleint, year 1 (all paid through that day)
LEVER_DAYS = {"persuasion": 3, "intimidation": 2}


class CrewPayError(Exception):
    pass


def _scope():
    import scope
    return scope


def gated(sid=None):
    sid = sid or _scope().active()
    return _scope().campaign_cfg(sid).enabled("crewpay")


def path(sid=None):
    return os.path.join(_scope().scope_dir(sid or SCOPE_ID), FILE)


def exists(sid=None):
    return os.path.exists(path(sid))


def day_of(t):
    return int(t // 86400)


def date_label(day):
    import clock
    return clock.date_of(day * 86400)["label"].split(",")[0] + ", year %d" % clock.date_of(day * 86400)["year"]


def _member(mid, name, cls, wage=0, paid_through=START_DAY, loyalty=6, note=""):
    return {"id": mid, "name": name, "class": cls, "wage": wage, "paid_through": paid_through, "credit": 0, "loyalty": loyalty, "grievance": "content",
            "status": "active", "shareholder": False, "last_event": note or "start of campaign"}


def _standing_order():
    return {"id": "treasury-wage-cut", "owner": "", "status": "inactive", "armed_day": None, "last_income_day": None, "wait_days": 7, "cut_pct": 15, "persuasion_mod": 3,
            "action": "renegotiate HIRED wages down (never the inseparable)", "condition": "7 days elapsed since activation AND no income event since activation",
            "text": "Standing order: a trusted officer watches the treasury; a week with no new gold, loot, sellable cargo or merchant sale and they negotiate the hired crew's wages down."}


def new_state():
    ms = [_member(f"hand_{i}", f"Deckhand {i}", "hired", 3) for i in range(1, 7)]        # generic sample crew; the DM renames/adds their own
    return {"schema": 1, "scope": SCOPE_ID, "processed_through": START_DAY, "ship_chest": {"gp": 126, "sp": 2}, "admiral_purse": {"gp": 40, "spendable": False},
            "members": ms, "standing_orders": [_standing_order()], "log": [], "note": "Names are provisional. 1 gp = 10 sp."}


def load(sid=None, create=True):
    p = path(sid)
    try:
        with open(p, encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        if not create:
            return None
        st = new_state()
        _log(st, "init", "crew-pay roster created (everyone paid through 5 Eleint year 1; the last hand through 12 Eleint; chest 126 gp 2 sp)")
        save(st, sid)
        return st


def save(st, sid=None):
    p = path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def _log(st, kind, text, day=None):
    st.setdefault("log", []).append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "day": day, "kind": kind, "text": text})


# ---------------------------------------------------------------- money
def chest_sp(st):
    c = st["ship_chest"]
    return c["gp"] * 10 + c["sp"]


def set_chest_sp(st, total):
    if total < 0:
        raise CrewPayError("ship chest cannot go below zero")
    st["ship_chest"] = {"gp": total // 10, "sp": total % 10}


def chest_label(st):
    c = st["ship_chest"]
    return f"{c['gp']} gp {c['sp']} sp"


# ---------------------------------------------------------------- per-member maths
def days_due(m, day):
    if m["class"] != "hired" or m["status"] != "active":
        return 0
    return max(0, day - 1 - m["paid_through"])


def arrears(m, day):
    d = days_due(m, day)
    return max(0, d * m["wage"] - m.get("credit", 0)) if d else 0


def stage_for(d):
    if d <= GRACE:
        return "content"
    if d <= 5:
        return "grumbling"
    if d <= 7:
        return "demanding"
    return "ultimatum"


def lever_mod(m, day):
    tot = 0.0
    for lv in m.get("levers", []):
        if lv["until_day"] >= day:
            tot += lv["amount"]
    return tot


def p_desert(m, day):
    d = days_due(m, day)
    p = 0.10 + 0.03 * (d - 8) + 0.04 * (5 - m["loyalty"]) - lever_mod(m, day) - (0.05 if m.get("shareholder") else 0)
    return round(min(0.90, max(0.02, p)), 4)


def dcs(m, day):
    d = days_due(m, day)
    pers = max(10, min(20, 10 + max(0, d - 8) + (5 - m["loyalty"])))
    return {"persuasion": pers, "intimidation": min(22, pers + 2)}


def _loy(m, delta):
    m["loyalty"] = max(0, min(10, m["loyalty"] + delta))


# ---------------------------------------------------------------- time hook
def on_time(t0, t1, roller, sid=None):
    """Called from clock.advance.  Returns facts.  Inert outside the demo_harbor scope. Never raises into the clock."""
    try:
        if not gated(sid):
            return []
        d1 = day_of(t1)
        st = load(SCOPE_ID)
        if d1 <= st["processed_through"]:
            return []
        facts = []
        for b in range(st["processed_through"] + 1, min(d1, st["processed_through"] + 61) + 1):
            facts += _midnight(st, b, roller)
        st["processed_through"] = d1
        save(st)
        return facts
    except Exception as e:                                           # a pay bug must never break time passing
        return [{"type": "crew_pay_error", "dm_only": True, "error": str(e)[:200]}]


def _midnight(st, b, roller):
    """Evaluate the crew at the start of day index b (day b-1 just finished)."""
    out, moved = [], {}
    for m in st["members"]:
        if m["class"] != "hired" or m["status"] != "active":
            continue
        d = days_due(m, b)
        was = m["grievance"]
        if was == "ultimatum" and d >= DESERT_FROM:                  # the ultimatum had a full day to be answered
            p = p_desert(m, b)
            pick = roller.draw({"desert": p, "stay": 1 - p}, who="crewpay", context=f"desertion roll {m['id']} p={p}")[0]
            out.append({"type": "crew_desertion_roll", "who": m["id"], "p": p, "result": pick, "dm_only": True})
            if pick == "desert":
                m["status"] = "deserted"; m["grievance"] = "deserting"; m["last_event"] = f"deserted on {date_label(b)} owed {arrears(m, b)} sp"
                m["unpaid_debt_sp"] = arrears(m, b)
                _log(st, "desert", f"{m['name']} deserted owed {m['unpaid_debt_sp']} sp (p={p})", b)
                out.append({"type": "crew_deserts", "who": m["id"], "name": m["name"], "owed_sp": m["unpaid_debt_sp"], "dm_only_fields": ["owed_sp"],
                            "note": f"{m['name']} is gone in the night: unpaid wages, 'pay's not enough, I'm out'. The narrator voices it; the debt is on the books."})
                continue
        new = stage_for(d)
        if STAGES.index(new) > STAGES.index(was):
            m["grievance"] = new; _loy(m, -1); m["last_event"] = f"{new} on {date_label(b)} ({d} days unpaid)"
            _log(st, "grievance", f"{m['name']} -> {new} ({d} days unpaid, owed {arrears(m, b)} sp, loyalty {m['loyalty']})", b)
            moved.setdefault(new, []).append(m)
    out += _orders(st, b, roller)
    for stage, ms in moved.items():
        ids = [x["id"] for x in ms]
        names = [x["name"] for x in ms]
        base = {"type": f"crew_{stage}", "who": ids, "names": names, "days_unpaid_dm_only": max(days_due(x, b) for x in ms), "dm_only_fields": ["days_unpaid_dm_only", "dc_persuasion", "dc_intimidation", "owed_sp"],
                "owed_sp": sum(arrears(x, b) for x in ms)}
        if stage == "grumbling":
            base["note"] = "Mutters below decks about wages; spare coin is on everyone's mind. Mood down."
        elif stage == "demanding":
            base["note"] = "They ask the captain plainly for their pay. Sharper tone; the cost of ignoring it is rising."
        elif stage == "ultimatum":
            worst = max(ms, key=lambda x: days_due(x, b)); dd = dcs(worst, b)
            base.update({"type": "crew_confrontation", "dc_persuasion": dd["persuasion"], "dc_intimidation": dd["intimidation"],
                         "needs_ruling": "CREW CONFRONTATION: pay or walk. Run as a social scene (Persuasion/Intimidation vs the DCs, record with `crew-pay lever`), or let them be paid in full, or play it as an encounter. Desertion rolls start next day.",
                         "note": "Spokesperson steps up: pay us what we are owed or we leave."})
        out.append(base)
    return out


# ---------------------------------------------------------------- standing orders / income
def get_order(st, oid):
    st.setdefault("standing_orders", [_standing_order()])
    for o in st["standing_orders"]:
        if o["id"] == oid:
            return o
    raise CrewPayError(f"no standing order {oid!r}")


def order_cmd(st, oid, verb, day):
    o = get_order(st, oid)
    if verb == "activate":
        o.update({"status": "armed", "armed_day": day, "last_income_day": None})
        _log(st, "order", f"order {oid} ACTIVATED (the DM spoke with {o['owner']}); {o['wait_days']}-day clock starts day {day}", day)
    elif verb == "deactivate":
        o["status"] = "inactive"; _log(st, "order", f"order {oid} deactivated", day)
    elif verb != "status":
        raise CrewPayError("order verb must be activate|deactivate|status")
    return o


def income(st, amount_sp, what, day, clock=True):
    """Any gold / loot / sellable cargo / merchant sale paid into the ship chest.  Resets an armed order's quiet-week clock."""
    if amount_sp <= 0:
        raise CrewPayError("income must be positive")
    set_chest_sp(st, chest_sp(st) + amount_sp)
    for o in st.get("standing_orders", []) if clock else []:
        if o["status"] == "armed":
            o["last_income_day"] = day
    _log(st, "income" if clock else "correction", f"+{amount_sp} sp ({what or 'income'}); chest {chest_label(st)}", day)
    return chest_label(st)


def expense(st, amount_sp, what, day):
    """Non-wage spending (gifts, provisions, bribes): debits the chest, refuses if short.  Does NOT touch the wage-cut clock."""
    if amount_sp <= 0:
        raise CrewPayError("expense must be positive")
    if amount_sp > chest_sp(st):
        raise CrewPayError(f"ship chest holds {chest_label(st)}; expense {amount_sp} sp refused")
    set_chest_sp(st, chest_sp(st) - amount_sp)
    _log(st, "expense", f"-{amount_sp} sp ({what or 'expense'}); chest {chest_label(st)}", day)
    return chest_label(st)


def _orders(st, b, roller):
    out = []
    for o in st.get("standing_orders", []):
        if o["status"] != "armed" or o["id"] != "treasury-wage-cut":
            continue
        start = max(o["armed_day"], o.get("last_income_day") or 0)         # an income event restarts the quiet week
        if b - start < o["wait_days"]:
            continue
        o["status"] = "done"; o["fired_day"] = b
        out.append(_wage_cut(st, o, b, roller))
    return out


def _wage_cut(st, o, b, roller):
    res = []
    for m in st["members"]:
        if m["class"] != "hired" or m["status"] != "active":
            continue
        dc = 8 + m["loyalty"]                                       # a steadier crew is harder to talk round
        r = roller.d20(o["persuasion_mod"], who="officer", context=f"wage-cut persuasion vs {m['id']} DC {dc}") if hasattr(roller, "d20") else None
        total = r["total"] if isinstance(r, dict) else int(r)
        margin = total - dc
        old = m["wage"]
        if margin >= 0:
            new = max(1, round(old * (100 - o["cut_pct"]) / 100))
            d = days_due(m, b)
            m["credit"] = m.get("credit", 0) - d * (old - new)       # back wages already earned stay owed at the old rate
            m["wage"] = new; out_ = "accepts"; m["last_event"] = f"accepted wage cut {old}->{new} sp/day ({date_label(b)})"; pass
        elif margin >= -5:
            out_ = "grumbles"; _loy(m, -1)
            if STAGES.index(m["grievance"]) < 1:
                m["grievance"] = "grumbling"
            m["last_event"] = f"grumbled at the wage cut, no cut agreed ({date_label(b)})"
        else:
            out_ = "refuses"; _loy(m, -2)
            if STAGES.index(m["grievance"]) < 2:
                m["grievance"] = "demanding"
            m["last_event"] = f"refused the wage cut; grievance {m['grievance']} ({date_label(b)})"
        res.append({"id": m["id"], "name": m["name"], "dc": dc, "total": total, "outcome": out_, "wage_now": m["wage"]})
        _log(st, "wage_cut", f"{m['name']} {out_} (d20{o['persuasion_mod']:+d}={total} vs DC {dc}); wage {old}->{m['wage']}", b)
    return {"type": "crew_wage_negotiation", "owner": "", "results": res, "dm_only_fields": ["results"],
            "note": "A quiet week with no coin coming in: a trusted officer sits the paid hands down and asks to trim wages. The narrator voices each reaction (accept / grumble / refuse) per results.",
            "needs_ruling": "a companion's wage negotiation resolved by the engine dice; narrate reactions. Refusals raised the grievance ladder."}


# ---------------------------------------------------------------- commands (pure functions on state)
def find(st, mid):
    for m in st["members"]:
        if m["id"] == mid or m["name"].lower() == mid.lower():
            return m
    raise CrewPayError(f"no crew member {mid!r}")


def pay_one(st, m, day, amount_sp=None, days=0, bonus=0):
    """Pay a hired member.  default = clear arrears to date; days = extra advance days; amount_sp = exact partial. Returns sp paid (wages+bonus)."""
    if m["class"] != "hired":
        raise CrewPayError(f"{m['name']} is inseparable: no pay tracked")
    if m["status"] != "active":
        raise CrewPayError(f"{m['name']} is not on the crew")
    if amount_sp is None:
        need = arrears(m, day) + days * m["wage"]
    else:
        need = amount_sp
    return need


def apply_pay(st, mids, day, amount=None, days=0, bonus=0):
    ms = [m for m in st["members"] if m["class"] == "hired" and m["status"] == "active"] if mids == "all" else [find(st, mids)]
    plan = []
    for m in ms:
        if mids != "all" or amount is None:
            need = pay_one(st, m, day, amount, days, bonus)
        else:
            need = amount
        if need > 0 or bonus > 0:
            plan.append((m, need))
    total = sum(n + bonus for _, n in plan)
    if total <= 0:
        return {"paid_sp": 0, "lines": [], "chest": chest_label(st), "note": "nothing owed"}
    if total > chest_sp(st):
        raise CrewPayError(f"ship chest holds {chest_label(st)} ({chest_sp(st)} sp); this payment needs {total} sp. Nothing paid.")
    set_chest_sp(st, chest_sp(st) - total)
    lines = []
    for m, need in plan:
        before = days_due(m, day)
        t = m.get("credit", 0) + need
        if t < 0:
            m["credit"] = t
        else:
            m["paid_through"] += t // m["wage"]; m["credit"] = t % m["wage"]
        after = days_due(m, day)
        if arrears(m, day) == 0:
            if m["grievance"] != "content" or before:
                _loy(m, 1)
            m["grievance"] = "content"
        else:
            cur = STAGES.index(m["grievance"]); tgt = STAGES.index(stage_for(after))
            m["grievance"] = STAGES[max(tgt, cur - 1)] if tgt < cur else m["grievance"]
        if bonus:
            _loy(m, 2 if bonus >= m["wage"] * 5 else 1)
        m["last_event"] = f"paid {need} sp" + (f" + {bonus} sp bonus" if bonus else "") + f" ({date_label(day)}); paid through day {m['paid_through']}"
        lines.append({"id": m["id"], "name": m["name"], "wages_sp": need, "bonus_sp": bonus, "owed_now_sp": arrears(m, day), "loyalty": m["loyalty"], "grievance": m["grievance"]})
        _log(st, "pay", f"{m['name']}: {need} sp wages" + (f" + {bonus} bonus" if bonus else "") + f"; owed now {arrears(m, day)}", day)
    return {"paid_sp": total, "lines": lines, "chest": chest_label(st)}


def hire(st, name, wage, day, advance=0, cls="hired"):
    if cls not in ("hired", "inseparable"):
        raise CrewPayError("class must be hired or inseparable")
    mid = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or f"crew_{len(st['members']) + 1}"
    if any(m["id"] == mid for m in st["members"]):
        raise CrewPayError(f"id {mid!r} already exists")
    cost = advance * wage
    if cost > chest_sp(st):
        raise CrewPayError(f"advance of {cost} sp exceeds the chest ({chest_label(st)})")
    m = _member(mid, name, cls, wage if cls == "hired" else 0, paid_through=day - 1 + advance, loyalty=6 if cls == "hired" else 10, note=f"hired {date_label(day)}")
    # paid_through is the last fully-paid day: hiring today with 0 advance means today is unpaid-in-progress, i.e. paid through yesterday
    set_chest_sp(st, chest_sp(st) - cost)
    st["members"].append(m)
    _log(st, "hire", f"hired {name} ({cls}, {wage} sp/day, advance {advance} days = {cost} sp)", day)
    return m


def set_class(st, mid, cls, day, wage=None):
    m = find(st, mid)
    if cls not in ("hired", "inseparable"):
        raise CrewPayError("class must be hired or inseparable")
    if cls == "inseparable":
        m.update({"class": "inseparable", "wage": 0, "credit": 0, "grievance": "content", "loyalty": 10})
    else:
        m.update({"class": "hired", "wage": wage or m.get("wage") or 3, "paid_through": day - 1, "credit": 0, "grievance": "content", "loyalty": min(m["loyalty"], 8)})
    m["last_event"] = f"class set to {cls} on {date_label(day)}"
    _log(st, "class", f"{m['name']} -> {cls}" + (f" at {m['wage']} sp/day" if cls == "hired" else ""), day)
    return m


def dismiss(st, mid, day, settle=True):
    m = find(st, mid)
    owed = arrears(m, day)
    if settle and owed:
        if owed > chest_sp(st):
            raise CrewPayError(f"owed {owed} sp but the chest holds {chest_label(st)}; use --no-settle to log it as debt")
        set_chest_sp(st, chest_sp(st) - owed)
        owed_after = 0
    else:
        owed_after = owed
    m["status"] = "dismissed"; m["unpaid_debt_sp"] = owed_after; m["last_event"] = f"dismissed {date_label(day)}, settled {owed - owed_after} sp, debt {owed_after} sp"
    _log(st, "dismiss", m["last_event"], day)
    return m


def lever(st, mid, kind, day, margin=0, success=True):
    """Record the result of a captain's social check against the crew (the DM rolls it with `check`)."""
    ms = [m for m in st["members"] if m["class"] == "hired" and m["status"] == "active"] if mid == "all" else [find(st, mid)]
    for m in ms:
        if kind not in LEVER_DAYS:
            raise CrewPayError("kind must be persuasion or intimidation")
        if not success:
            m["last_event"] = f"captain's {kind} failed ({date_label(day)})"
            if kind == "intimidation":
                _loy(m, -1)
            _log(st, "lever", f"{m['name']}: {kind} FAILED", day)
            continue
        amt = (0.10 + 0.01 * min(margin, 10)) if kind == "persuasion" else (0.15 + 0.01 * min(margin, 15))
        m.setdefault("levers", []).append({"kind": kind, "until_day": day + LEVER_DAYS[kind], "amount": round(amt, 3)})
        _loy(m, 1 if kind == "persuasion" else -1)
        m["last_event"] = f"captain's {kind} won (margin {margin}); desertion chance -{amt:.0%} until day {day + LEVER_DAYS[kind]}"
        _log(st, "lever", f"{m['name']}: {kind} success margin {margin}", day)
    return ms


def shares(st, profit_sp, pct, day):
    hired = [m for m in st["members"] if m["class"] == "hired" and m["status"] == "active"]
    if not hired:
        raise CrewPayError("no hired crew to share with")
    pool = profit_sp * pct // 100
    each = pool // len(hired)
    if each <= 0:
        raise CrewPayError("share too small")
    if each * len(hired) > chest_sp(st):
        raise CrewPayError(f"chest holds {chest_label(st)}; shares need {each * len(hired)} sp")
    set_chest_sp(st, chest_sp(st) - each * len(hired))
    for m in hired:
        m["shareholder"] = True; _loy(m, 1); m["last_event"] = f"profit share {each} sp ({date_label(day)})"
    _log(st, "shares", f"{pct}% of {profit_sp} sp profit: {each} sp to each of {len(hired)} hired crew", day)
    return {"each_sp": each, "count": len(hired), "total_sp": each * len(hired), "chest": chest_label(st)}


def rename(st, mid, name):
    m = find(st, mid)
    old = m["name"]; m["name"] = name
    _log(st, "rename", f"{old} -> {name}")
    return m


def table(st, day):
    rows = []
    for m in st["members"]:
        if m["status"] != "active":
            rows.append(f"{m['id']:<10} {m['name'][:26]:<26} {m['status'].upper()}" + (f"  (debt {m.get('unpaid_debt_sp', 0)} sp)" if m.get("unpaid_debt_sp") else ""))
            continue
        if m["class"] == "inseparable":
            rows.append(f"{m['id']:<10} {m['name'][:26]:<26} inseparable  stays (no pay tracked)")
        else:
            rows.append(f"{m['id']:<10} {m['name'][:26]:<26} hired  {m['wage']:>2} sp/d  owed {arrears(m, day):>3} sp  unpaid {days_due(m, day):>2}d  {m['grievance']:<9} loyalty {m['loyalty']}"
                        + ("  shareholder" if m.get("shareholder") else ""))
    rows.append(f"ship chest {chest_label(st)} | admiral's purse {st['admiral_purse']['gp']} gp (held apart, not spendable) | daily wage bill {sum(m['wage'] for m in st['members'] if m['class']=='hired' and m['status']=='active')} sp")
    for o in st.get("standing_orders", []):
        rows.append(f"order {o['id']} ({o['owner']}): {o['status']}" + (f", armed day {o['armed_day']}, last income {o['last_income_day']}" if o["status"] == "armed" else ""))
    return "\n".join(rows)
