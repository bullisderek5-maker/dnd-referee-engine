#!/usr/bin/env python3.11
"""pxp_model.py (FB-139, Agent C): the MATH behind the retuned level thresholds (data/tables/pxp_campaigns.json xp_table).  READ-ONLY analysis; changes no save.

  python3.11 pxp_model.py --measure [LIVE_ENGINE_DIR]   re-measure both live campaigns (logs + save ledgers, read-only) into data/tables/pxp_measured.json
  python3.11 pxp_model.py --tables                      derive the per-campaign threshold tables from the measurements and print old vs new (markdown)
  python3.11 pxp_model.py --simulate [N]                Monte Carlo of sessions per level under the new system (default 400 runs per level)

METHOD.  Every Pursuit-XP channel except Resolution pays a SHARE OF THE LEVEL GAP, so those channels scale with whatever table is used.  Resolution pays ABSOLUTE XP (monster XP x 0.5 x method), so it is the
one channel whose size depends on the table.  The thresholds are therefore solved from the Resolution channel: it must supply 20 percent of a level.
    gap(L) = sessions_per_level(L) x resolution_xp_per_session(L) / 0.20
    resolution_xp_per_session(L) = r0 x B(L + offset) / B(L0 + offset)        r0 = MEASURED raw monster XP faced per session (combat) x 2 (a non-combat resolution for every fight; 72-93 percent of rolls are non-combat)
                                    x combat_factor 0.5;  B = moderate party encounter budget (budget.py) for the party size.
The result is rounded to 50, forced monotone, and checked against the live campaigns: a party must keep its CURRENT level (the new table must put today's pooled XP inside today's level).
"""
import json, os, random, re, sys, math
HERE = os.path.dirname(os.path.abspath(__file__))
MEASURED = os.path.join(HERE, "data", "tables", "pxp_measured.json")
SRD = [0, 300, 900, 2700, 6500, 14000, 23000, 34000, 48000, 64000, 85000, 100000, 120000, 140000, 165000, 195000, 225000, 265000, 305000, 355000]
BUDGET_MOD = {1: 75, 2: 150, 3: 225, 4: 375, 5: 750, 6: 1000, 7: 1300, 8: 1700, 9: 2000, 10: 2300, 11: 2900, 12: 3700, 13: 4200, 14: 4900, 15: 5400, 16: 6100, 17: 7200, 18: 8700, 19: 10700, 20: 13200}   # budget.py moderate, per character
SESSIONS = {1: 4, 2: 4, 3: 5, 4: 5, 5: 6, 6: 6, 7: 7, 8: 7, 9: 8, 10: 8, 11: 8, 12: 9, 13: 9, 14: 9, 15: 10, 16: 10, 17: 10, 18: 10, 19: 10}     # TARGET PACING ASSUMPTION: a level every 4-6 sessions early, 6-7 mid, 8-10 high
RAIL = (0.5, 1.6)
HORIZON = 6                                                               # levels above the campaign's current level that are modelled from its own rates; beyond that the SRD shape x the horizon's average ratio
CAMPAIGNS = {
    "demo_pass": {"size": 3, "offset": 2, "L0": 5, "note": "Gatekeep; FB-137 encounter difficulty +2 tiers is ON"},
    "demo_harbor": {"size": 3, "offset": 0, "L0": 2, "note": "the demo campaign"},
}
FB137_MIX = {"trivial": 10, "low": 36, "moderate": 30, "high": 18, "deadly": 6}


def measure(live):
    import collections
    out = {}
    for sid in CAMPAIGNS:
        txt = open(os.path.join(live, "logs", sid, "S001", "chat_log.md"), encoding="utf8").read()
        chk = re.findall(r"^- r?\d* ?(\w+) (\w+): total (\d+) -> (success|fail)", txt, re.M)
        sk = collections.Counter(c[1] for c in chk)
        att = len(re.findall(r"-> .*: (?:hit|miss)", txt))
        enc = len(re.findall(r"^encounter ended|^- encounter ended", txt, re.M))
        camp = json.load(open(os.path.join(live, "data", "world", "campaigns", sid, "campaign.json"), encoding="utf8"))["campaign"]["game"]
        led = camp["xp"]
        raw_combat = sum(e["awarded"] for e in led["events"] if e["source"] == "combat") * 2
        out[sid] = {"skill_rolls": len(chk), "success": sum(1 for c in chk if c[3] == "success"), "skills": dict(sk), "attacks": att, "encounters": enc, "xp_now": led["xp"], "level_start_xp": led["level_start_xp"],
                    "by_source": led["by_source"], "events": len(led["events"]), "session_no": camp["session_no"], "game_days_elapsed": round(camp["t"] / 86400 - camp["campaign_day_anchor"], 1),
                    "raw_combat_xp_estimate": raw_combat, "party": camp["party"], "party_level": camp["party_level"]}
    json.dump(out, open(MEASURED, "w"), indent=1)
    return out


def load():
    return json.load(open(MEASURED, encoding="utf8"))


def B(L, size, offset=0):
    return BUDGET_MOD[max(1, min(20, L + offset))] * size


def mix_mult(weights):
    """Average encounter size relative to a moderate one, from the difficulty mix (trivial .4 low-band, low, moderate, high, deadly 1.4 high-band; budget bands 50/75/100 style ratios)."""
    low_to_mod, high_to_mod = 0.67, 1.45
    m = {"trivial": 0.4 * low_to_mod, "low": low_to_mod, "moderate": 1.0, "high": high_to_mod, "deadly": 1.4 * high_to_mod}
    tot = sum(weights.values())
    return sum(m[k] * w for k, w in weights.items()) / tot


def derive(sid, m, kappa=1.0):
    c = CAMPAIGNS[sid]
    me = m[sid]
    sessions = max(1, me["session_no"])
    r_raw_combat = me["raw_combat_xp_estimate"] / sessions                  # raw monster XP faced per session
    r0 = r_raw_combat * 2                                                    # + one non-combat resolution per fight (assumption A1)
    res0 = r0 * 0.5                                                          # paid at combat_factor 0.5
    L0 = me["party_level"]
    gaps, raw_gaps = {}, {}
    for L in range(L0, min(19, L0 + HORIZON) + 1):
        scale = B(L, c["size"], c["offset"]) / B(c["L0"], c["size"], c["offset"])
        raw = kappa * res0 * scale * SESSIONS[L] / 0.20
        srd = SRD[L] - SRD[L - 1]
        gaps[L] = round(min(max(raw, RAIL[0] * srd), RAIL[1] * srd) / 50.0) * 50       # guard rail: a thin sample can never push a gap outside 0.5-1.6 x SRD
        raw_gaps[L] = round(raw / 50.0) * 50
    gaps[L0] = max(gaps[L0], int(math.ceil((me["xp_now"] - SRD[L0 - 1]) * 1.15 / 50.0) * 50))       # continuity: today's pooled XP must sit inside today's level with room left
    ratios = [gaps[L] / (SRD[L] - SRD[L - 1]) for L in gaps]
    avg = sum(ratios) / len(ratios)
    floors = list(SRD[:L0])                                                  # history is never rewritten: floors up to the current level stay SRD (forward-only retune)
    prev, run = 0, 0
    for L in range(L0, 20):
        run = max(run, SRD[L] - SRD[L - 1])
        if L in gaps:
            g = gaps[L]
        else:
            g = round(max(run * avg, prev) / 50.0) * 50
        prev = g
        floors.append(floors[-1] + int(g))
        gaps.setdefault(L, g)
    return {"r_raw_per_session": round(r_raw_combat, 1), "r0_resolution_raw_per_session": round(r0, 1), "res_xp_per_session_L0": round(res0, 1), "gaps": gaps, "raw_gaps": raw_gaps, "floors": floors, "avg_ratio": round(avg, 2)}


def fit_current(sid, d, m):
    """Continuity check: today's pooled XP must stay inside today's level under the new table."""
    me = m[sid]
    L0, xp = me["party_level"], me["xp_now"]
    f = d["floors"]
    assert f[L0 - 1] <= xp < f[L0], (sid, f[L0 - 1], xp, f[L0])
    return f, f"forward-only: floors up to L{L0} are the SRD values, so {xp} XP stays level {L0}; progress to the next level goes from {round(100 * (xp - SRD[L0 - 1]) / (SRD[L0] - SRD[L0 - 1]))} to {round(100 * (xp - f[L0 - 1]) / (f[L0] - f[L0 - 1]))} percent"


def day_cap(sid, m, c=None):
    """Per-campaign world-day cap on Pursuit-XP awards (fraction of the level gap): 1.5 x (sessions-per-level x game-days-per-session)^-1, rounded up to 0.05, at least 0.25."""
    me = m[sid]
    dps = max(0.15, me["game_days_elapsed"] / max(1, me["session_no"]))
    S = SESSIONS[me["party_level"]]
    return max(0.25, min(1.0, math.ceil(1.5 / (S * dps) / 0.05) * 0.05))


def tables(m, kappa=None):
    res = {}
    for sid in CAMPAIGNS:
        k = kappa if kappa is not None else CALIBRATED.get(sid, 1.0)
        d = derive(sid, m, k)
        f, adj = fit_current(sid, d, m)
        res[sid] = {"derived": d, "floors": f, "adjust": adj, "day_cap_pct": round(day_cap(sid, m), 2), "kappa": k}
    return res


CALIBRATED = {"demo_pass": 0.72, "demo_harbor": 0.36}      # output of `--calibrate` (re-run it after a fresh --measure)


def calibrate(m, runs=150):
    """One global factor kappa per campaign on the Resolution-derived gap, chosen so the simulated MEDIAN sessions per level over the campaign's horizon matches the target schedule SESSIONS (bisection, common seeds)."""
    out = {}
    for sid in CAMPAIGNS:
        lo, hi = 0.3, 1.3
        for _ in range(9):
            k = (lo + hi) / 2
            t = tables(m, k)[sid]["floors"]
            L0 = m[sid]["party_level"]
            rng = random.Random(11)
            err = 0.0
            for lv in range(L0, L0 + HORIZON + 1):
                ss = sorted(sim_level(sid, m, t, lv, rng)[0] for _ in range(runs))
                err += ss[len(ss) // 2] - SESSIONS[lv]
            err /= (HORIZON + 1)
            if err > 0:
                hi = k            # too slow -> smaller gaps
            else:
                lo = k
        out[sid] = round((lo + hi) / 2, 2)
    return out


def md(m, t):
    L = []
    for sid, c in CAMPAIGNS.items():
        me, r = m[sid], t[sid]
        L.append(f"### {sid} ({c['note']})\n")
        L.append(f"Measured: {me['session_no']} sessions, {me['game_days_elapsed']} game days elapsed, {me['skill_rolls']} logged skill checks ({me['success']} successes), {me['attacks']} attack rolls, {me['encounters']} encounters; XP now {me['xp_now']} (party level {me['party_level']}); earned by source {me['by_source']}.")
        d = r["derived"]
        L.append(f"Raw monster XP faced per session {d['r_raw_per_session']}; with one non-combat resolution per fight {d['r0_resolution_raw_per_session']}; Resolution XP per session at L{c['L0']} {d['res_xp_per_session_L0']}; day cap {r['day_cap_pct']}.\n")
        L.append("| Level | Sessions target | SRD floor | SRD gap | model gap (raw) | NEW floor | NEW gap | NEW / SRD |")
        L.append("|---|---|---|---|---|---|---|---|")
        for lv in range(1, 15):
            sg = SRD[lv] - SRD[lv - 1]
            ng = r["floors"][lv] - r["floors"][lv - 1]
            L.append(f"| {lv} | {SESSIONS[lv]} | {SRD[lv - 1]} | {sg} | {d['raw_gaps'].get(lv, '-')} | {r['floors'][lv - 1]} | {ng} | {ng / sg:.2f} |")
        if r["adjust"]:
            L.append(f"\nContinuity adjustment: {r['adjust']}.")
        L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------- the Monte Carlo
def poisson(rng, lam):
    k, p, e = 0, 1.0, math.exp(-lam)
    while True:
        p *= rng.random()
        if p <= e:
            return k
        k += 1


RATES = {   # EVENT RATES PER SESSION (ASSUMPTIONS, informed by the logs; see REPORT.md)
    "pursuit": {"demo_pass": 1.2, "demo_harbor": 1.2},       # declared pursuits resolved per session (mix below)
    "discovery": {"demo_pass": 1.5, "demo_harbor": 1.5},
    "crew": {"demo_pass": 1.0, "demo_harbor": 1.5},
    "bonds": {"demo_pass": 0.6, "demo_harbor": 0.8},
}
PURSUIT_TIERS = [("minor", 0.02, 0.45), ("standard", 0.05, 0.35), ("major", 0.10, 0.15), ("milestone", 0.15, 0.05)]
GRADES = [(1.0, 0.70), (0.6, 0.20), (0.25, 0.10)]
EVENT_PCT = {"discovery": [0.01, 0.01, 0.015, 0.03, 0.03], "crew": [0.01, 0.01, 0.015, 0.015, 0.015, 0.02, 0.01, 0.005, 0.01], "bonds": [0.01, 0.01, 0.03]}


def sim_level(sid, m, table, level, rng, cfg=None):
    """One run: sessions until the pooled XP crosses the level's gap.  Returns (sessions, channel earned dict)."""
    c = CAMPAIGNS[sid]
    me = m[sid]
    gap = table[level] - table[level - 1]
    shares = {"pursuit": .30, "practice": .20, "resolution": .20, "discovery": .15, "crew": .10, "bonds": .05}
    earned = {k: 0.0 for k in shares}
    dps = max(0.15, me["game_days_elapsed"] / max(1, me["session_no"]))
    day_cap = day_cap_for(sid, m)
    sess_n, xp = 0, 0.0
    sk_per_session = me["skill_rolls"] / max(1, me["session_no"])
    succ = me["success"] / max(1, me["skill_rolls"])
    res_xp = (me["raw_combat_xp_estimate"] / max(1, me["session_no"])) * 2 * 0.5 * B(level, c["size"], c["offset"]) / B(c["L0"], c["size"], c["offset"])
    day_paid = 0.0
    day_clock = 0.0
    nchar = 3
    marks_today = {}
    while xp < gap and sess_n < 200:
        sess_n += 1
        day_clock += dps
        new_day = day_clock >= 1.0
        if new_day:
            day_clock -= 1.0; day_paid = 0.0; marks_today = {}
        pay = lambda ch, amt: _pay(earned, shares, gap, ch, amt, day_cap, [day_paid])
        got = {}
        # resolution (absolute XP, lumpy: 0-3 resolutions of random size around the mean)
        n_res = poisson(rng, 1.2)
        for _ in range(n_res):
            got["resolution"] = got.get("resolution", 0) + res_xp / 1.2 * rng.uniform(0.3, 1.7)
        for _ in range(poisson(rng, RATES["pursuit"][sid])):
            r = rng.random(); acc = 0
            for name, pct, w in PURSUIT_TIERS:
                acc += w
                if r <= acc:
                    break
            g = rng.random(); a2 = 0
            for gm, gw in GRADES:
                a2 += gw
                if g <= a2:
                    break
            got["pursuit"] = got.get("pursuit", 0) + gap * pct * gm * rng.choice([1.0, 1.0, 1.1, 1.2, 1.35, 1.5]) * rng.choice([0.7, 1.0, 1.0, 1.5])
        for ch in ("discovery", "crew", "bonds"):
            for _ in range(poisson(rng, RATES[ch][sid])):
                got[ch] = got.get(ch, 0) + gap * rng.choice(EVENT_PCT[ch])
        # practice: successes this session, each 1 mark (2 on a hard check), per-skill daily cap 3 per character
        marks = 0
        for _ in range(int(round(sk_per_session))):
            if rng.random() < succ:
                who, skill = rng.randrange(nchar), rng.randrange(6)
                k = (who, skill)
                n = 1 + (1 if rng.random() < 0.3 else 0)
                room = max(0, 3 - marks_today.get(k, 0)) if dps < 1.0 or True else 3
                add = min(n, room)
                marks_today[k] = marks_today.get(k, 0) + add
                marks += add
        got["practice"] = marks * 0.0035 * gap
        for ch, amt in got.items():
            paid = _pay(earned, shares, gap, ch, amt, day_cap, None, st={"dp": day_paid})
            day_paid += paid
            earned[ch] += paid
            xp += paid
    return sess_n, earned


def day_cap_for(sid, m):
    return day_cap(sid, m)


def _pay(earned, shares, gap, ch, amt, day_cap, _unused, st=None):
    cap = shares[ch] * gap
    rem = max(0.0, cap - earned[ch])
    paid = amt if amt <= rem else rem + (amt - rem) * 0.25
    if st is not None:
        room = max(0.0, day_cap * gap - st["dp"])
        paid = min(paid, room)
    return paid


def me_L0(m, sid):
    return m[sid]["party_level"]


def simulate(m, t, runs=400, seed=7):
    rng = random.Random(seed)
    out = {}
    for sid in CAMPAIGNS:
        table = t[sid]["floors"]
        rows = []
        for lv in range(me_L0(m, sid), me_L0(m, sid) + HORIZON + 1):
            res = [sim_level(sid, m, table, lv, rng) for _ in range(runs)]
            ss = sorted(r[0] for r in res)
            tot = {k: sum(r[1][k] for r in res) / runs for k in res[0][1]}
            allx = sum(tot.values()) or 1
            rows.append({"level": lv, "target": SESSIONS[lv], "median": ss[len(ss) // 2], "p10": ss[len(ss) // 10], "p90": ss[9 * len(ss) // 10], "mix": {k: round(100 * v / allx) for k, v in tot.items()}})
        out[sid] = rows
    return out


def sim_md(sim):
    L = []
    for sid, rows in sim.items():
        L.append(f"### {sid}: projected sessions per level (new table)\n")
        L.append("| Level | Target | Median | P10 | P90 | Channel mix % (pursuit/practice/resolution/discovery/crew/bonds) |")
        L.append("|---|---|---|---|---|---|")
        for r in rows:
            mx = r["mix"]
            L.append(f"| {r['level']} | {r['target']} | {r['median']} | {r['p10']} | {r['p90']} | {mx['pursuit']}/{mx['practice']}/{mx['resolution']}/{mx['discovery']}/{mx['crew']}/{mx['bonds']} |")
        L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "--measure":
        m = measure(a[1] if len(a) > 1 else os.path.dirname(os.path.abspath(__file__)))
        print(json.dumps(m, indent=1)[:2000])
    elif a and a[0] == "--calibrate":
        print(json.dumps(calibrate(load())))
    else:
        m = load()
        t = tables(m)
        if a and a[0] == "--simulate":
            print(sim_md(simulate(m, t, int(a[1]) if len(a) > 1 else 400)))
        else:
            print(md(m, t))
            print(json.dumps({sid: {"xp_table": t[sid]["floors"][:20], "day_cap_pct": t[sid]["day_cap_pct"]} for sid in t}))
