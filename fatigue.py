#!/usr/bin/env python3.11
"""fatigue.py (FB-64): FATIGUE AND COMFORT for 'the demo campaign' (scope demo_harbor ONLY for hooks; the pure functions work anywhere).

the DM's directive (2026-11-03, dm_loop 000w): every character has (1) a NATURAL ENVIRONMENT they are most comfortable in and (2) a natural CIRCADIAN RHYTHM.  Sailors can push
past their rhythm like police, first responders and soldiers, but the engine portrays the cost: a character who has gone many hours without rest gets FATIGUE.
RACE/SPECIES FIRST (data/tables/species_rhythm.json), then ROLE (comfort_defaults.json), then the CHARACTER (packs/<pack>/_dm_only/comfort_profiles.json), then DM `set` overrides.

MODEL (all numbers in data/tables/comfort_rules.json, tunable):
  LOAD P (hours-awake equivalent): +1/h awake (+0.75/h for watch-bill sailors), -2/h asleep x quality (elves: first 4 h of a rest double = Trance; warforged 6 h inert).
  EFFECTIVE LOAD L = P + circadian dip (blunted by watch adaptation) + discomfort - comfort + drag/relief from pushes + stimulants + away-too-long penalty.
  STAGE = highest threshold <= L: fresh | tired 12 | weary 20 | ragged 28 | near-collapse 36 (Exhaustion only at the severe end, advisory).
  A PUSH is a Constitution save with the engine dice (private log fatigue_dice.jsonl; dice are never biased).
  Sleep QUALITY multiplies recovery: place comfort (+-30 percent), out-of-window sleep (-20 percent, softened by adaptation), fragmenting watches (-15 percent), grog.
  Sleep DEBT = load still unrecovered after the last proper sleep (>= 3 h).
This module never advances the clock, never edits creature records and never touches the event log.  Read-only entry points (status, now, tell, strip) create no files.
State: <scope dir>/fatigue.json (DM-only).  Hooks: rest.py calls on_rest_record(); reactive.py calls beat_hook()/mood_nudge().  Everything player-facing is in the TELL functions.
"""
import os, sys, json, math, re, time, random, glob, argparse

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SCOPE_ID = "demo_harbor"
PACK_ID = "demo_harbor"
FILE = "fatigue.json"
DAY, HOUR = 86400, 3600
PACK_DIR = os.path.join(ENGINE_DIR, "packs", PACK_ID, "_dm_only")
ROLLER_FACTORY = None          # tests inject a fake roller
ANCHOR_OVERRIDE = None         # (t, P, note) for read-only what-if runs (CLI --anchor-at)
SLEEP_WHY = re.compile(r"\b(short rest|long rest|sleeps?|slept|sleeping|nap(?:s|ped)?|dozes?|trance|asleep|turns? in)\b", re.I)


class FatigueError(Exception):
    pass


# ---------------------------------------------------------------- files and tables
def _scope():
    import scope
    return scope


def _sid():
    """The ACTIVE campaign scope (sea scope id only as a last-resort default): FB-100."""
    try:
        return _scope().active() or SCOPE_ID
    except Exception:
        return SCOPE_ID


def _pack_dir():
    """packs/<the active campaign's pack>/_dm_only (cfg 'pack'), falling back to the primary pack."""
    try:
        pid = _scope().campaign_cfg().get("pack") or PACK_ID
    except Exception:
        pid = PACK_ID
    return os.path.join(ENGINE_DIR, "packs", pid, "_dm_only")


def gated(sid=None):
    try:
        return _scope().campaign_cfg(sid or _scope().active()).enabled("fatigue")
    except Exception:
        return False


def sdir(sid=None):
    return _scope().scope_dir(sid or _sid())


def path(sid=None):
    return os.path.join(sdir(sid), FILE)


def _static(name):
    import common
    return common.static_path("tables", name)


_C = {}


def _load_cached(p):
    if not os.path.exists(p):
        return {}
    mt = os.path.getmtime(p)
    if _C.get(p, (None,))[0] != mt:
        with open(p, encoding="utf8") as fh:
            _C[p] = (mt, json.load(fh))
    return _C[p][1]


def rules():
    return _load_cached(_static("comfort_rules.json"))


def envs():
    return _load_cached(_static("comfort_environments.json"))


def defaults():
    return _load_cached(_static("comfort_defaults.json"))


def tells_table():
    return _load_cached(_static("comfort_tells.json"))


def species_table():
    return _load_cached(_static("species_rhythm.json"))


def pack_profiles():
    return _load_cached(os.path.join(_pack_dir(), "comfort_profiles.json")).get("profiles", {})


def _read(p, default=None):
    try:
        with open(p, encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        return default


def new_state():
    return {"schema": 1, "scope": _sid(), "dm_only": True, "settings": {"strip_min_stage": None}, "anchor": None, "blocks": [], "chars": {}, "env_log": [], "log": []}


def load(sid=None, create=False):
    st = _read(path(sid))
    if st is None:
        st = new_state()
        if create:
            save(st, sid)
    for k, v in new_state().items():
        st.setdefault(k, v)
    return st


def save(st, sid=None):
    p = path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def _log(st, kind, text):
    st.setdefault("log", []).append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": text})
    del st["log"][:-200]


def roller(sid=None):
    if ROLLER_FACTORY:
        return ROLLER_FACTORY()
    import dice
    p = os.path.join(sdir(sid), "fatigue_dice.jsonl")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return dice.Roller(log=dice.AuditLog(p))


# ---------------------------------------------------------------- people and profiles
def people(sid=None):
    """-> {id: {id,name,race,gender,role,status,tier}} for everyone fatigue tracks (pc, playable companion, active crew)."""
    out = {}
    reg = _read(os.path.join(sdir(sid), "_dm_only", "canon_registry.json"), {}) or {}
    ents = reg.get("entries", {})
    ents = list(ents.values()) if isinstance(ents, dict) else list(ents)
    for e in ents:
        if e.get("kind", "person") != "person":
            continue
        stt = e.get("status", "")
        if stt in ("pc", "playable_companion", "crew") and e.get("state", "active") == "active":
            out[e["id"]] = {"id": e["id"], "name": e.get("name", e["id"]), "race": e.get("race", ""), "gender": e.get("gender", ""), "role": e.get("role", ""), "status": stt,
                            "tier": "pc" if stt == "pc" else ("playable_companion" if stt == "playable_companion" else "crew")}
    if not out:
        ros = _read(os.path.join(_pack_dir(), "crew_roster_canon.json"), {}) or {}
        for p in ros.get("people", []):
            if p.get("status") in ("active", "pc") and p.get("id"):
                out[p["id"]] = {"id": p["id"], "name": p.get("name", p["id"]), "race": p.get("race", ""), "gender": p.get("gender", ""), "role": p.get("primary_role", ""),
                                "status": "crew", "tier": "pc" if p.get("kind") == "pc" else "crew"}
    return out


def species_key(race):
    s = re.sub(r"[^a-z0-9]+", "_", str(race or "").lower()).strip("_")
    tbl = species_table()
    sp = tbl.get("species", {})
    al = {re.sub(r"[^a-z0-9]+", "_", k.lower()).strip("_"): v for k, v in tbl.get("aliases", {}).items()}
    if s in sp:
        return s
    if s in al:
        return al[s]
    for k, v in sp.items():
        if s in [re.sub(r"[^a-z0-9]+", "_", a.lower()).strip("_") for a in v.get("aliases", [])]:
            return k
    if s in ("", "unset", "unknown"):
        return "human"
    for k in sp:
        if s.endswith(k) or k in s.split("_"):
            return k
    return "human"


def _net(layer_likes, layer_dislikes, net):
    for a, w in (layer_likes or {}).items():
        net[a] = float(w)
    for a, w in (layer_dislikes or {}).items():
        net[a] = -float(w)


def profile(cid, who=None, sid=None):
    """Merged profile: species row -> role defaults -> pack character row -> (state overrides applied by callers). Never raises."""
    who = who or people(sid).get(cid) or {"id": cid, "name": cid, "race": "", "gender": "", "role": "", "tier": "crew"}
    pk = pack_profiles()
    pp = pk.get(cid) or (pk.get("deckhand") if cid.startswith("hand_") else None) or {}
    skey = species_key(pp.get("species") or who.get("race"))
    sp = species_table().get("species", {}).get(skey, {})
    role = (who.get("role") or "").lower()
    rrow = defaults().get("fallback", {})
    for r in defaults().get("roles", []):
        if any(m in role for m in r["match"]):
            rrow = r
            break
    net = {}
    _net(sp.get("likes"), sp.get("dislikes"), net)
    _net(rrow.get("likes"), rrow.get("dislikes"), net)
    _net(pp.get("likes"), pp.get("dislikes"), net)
    chrono = pp.get("chronotype") or sp.get("chronotype") or "neutral"
    ct = rules()["circadian"]["chronotypes"]
    if chrono not in ct:
        chrono = "neutral"
    tier = who.get("tier", "crew")
    td = defaults().get("tier_defaults", {}).get(tier, {}).get("sleep_env_at_sea")
    sleep_env = {"ship_at_sea": td} if td else {}
    sleep_env.update(pp.get("sleep_env") or {})
    sl = sp.get("sleep") or {"mode": "sleep", "long_rest_hours": 8, "boost_mult": 1.0}
    return {"id": cid, "name": who.get("name", cid), "gender": who.get("gender", ""), "role": role, "tier": tier, "species": skey, "species_label": sp.get("label", skey),
            "chronotype": chrono, "window": pp.get("window") or ct[chrono]["window"], "net": net, "sleep": sl, "sun": sp.get("sun"), "away": sp.get("away"), "renewal": sp.get("renewal"),
            "watch_adapt": float(pp.get("watch_adapt", rrow.get("watch_adapt", 0.3))), "voice": pp.get("voice") or rrow.get("voice", "plain"), "con_save": int(pp.get("con_save", rrow.get("con_save", 1))),
            "sleep_env": sleep_env, "dm_reason": pp.get("dm_reason", ""), "player_tell": pp.get("player_tell", ""), "pc": bool(pp.get("pc") or tier == "pc"),
            "sailor": tier in ("crew", "playable_companion", "pc") and float(pp.get("watch_adapt", rrow.get("watch_adapt", 0.3))) > 0.0}


def short(name):
    m = re.search(r"['\"]([^'\"]+)['\"]", str(name))
    if m:
        return m.group(1)
    w = str(name).split()
    if len(w) >= 2 and w[0] == "Deckhand" and w[1].isdigit():
        return f"Deckhand {w[1]}"
    return w[0] if w else str(name)


def _on_watch(cid, watch):
    return any(cid == w or cid.startswith(w + "_") for w in (watch or []))


def pron(prof):
    g = (prof.get("gender") or "").lower()
    return {"him": "her" if g.startswith("f") else "him" if g.startswith("m") else "them"}


# ---------------------------------------------------------------- environment comfort
def hour_of(t):
    return (t % DAY) / 3600.0


def _in_range(h, lo, hi):
    return lo <= h < hi if lo <= hi else (h >= lo or h < hi)


def env_atoms(env_id, t):
    e = envs()
    base = dict((e["environments"].get(env_id) or {}).get("atoms", {}))
    d = e.get("dynamic_atoms", {})
    h = hour_of(t)
    if base.get("open_air", 0) >= 0.4:
        if _in_range(h, *d.get("sun_hours", [6, 18])):
            base["sun_bright"] = max(base.get("sun_bright", 0), 1.0)
        if any(_in_range(h, a, b) for a, b in d.get("twilight_hours", [[4.5, 7], [17, 21]])):
            base["twilight"] = 1.0
        if _in_range(h, *d.get("moon_hours", [20, 5])):
            base["moonlight"] = 0.7
    return base


def comfort(prof, env_id, t):
    """-> (score -3..3, raw float, top contributors)."""
    atoms = env_atoms(env_id, t)
    parts = [(a, prof["net"].get(a, 0.0) * w) for a, w in atoms.items() if prof["net"].get(a, 0.0)]
    raw = sum(v for _, v in parts) * rules()["model"].get("comfort_scale", 1.0)
    top = sorted(parts, key=lambda x: -abs(x[1]))[:3]
    return max(-3, min(3, int(round(raw)))), raw, [(a, round(v, 2)) for a, v in top]


def awake_env_for(where):
    return (envs().get("rest_where", {}).get(where or "ship_at_sea") or {}).get("awake_env", "ship_deck_open")


def sleep_env_for(prof, where):
    return prof["sleep_env"].get(where) or (envs().get("rest_where", {}).get(where or "ship_at_sea") or {}).get("sleep_env", "ship_bunk")


# ---------------------------------------------------------------- circadian curve
def circ_penalty(t, prof):
    c = rules()["circadian"]
    ct = c["chronotypes"][prof["chronotype"]]

    def dist(a, b):
        d = abs((a - b + 12) % 24 - 12)
        return d
    h = hour_of(t)
    dip = c["dip_amp"] * math.exp(-(dist(h, ct["trough"]) ** 2) / (2 * c["dip_sigma_h"] ** 2))
    mid = c["post_midday_amp"] * math.exp(-(dist(h, ct["midday"]) ** 2) / (2 * c["post_midday_sigma_h"] ** 2))
    cut = 1.0
    if prof["sailor"]:
        cut = 1.0 - rules()["model"]["watch_bill"]["dip_cut_per_adapt"] * prof["watch_adapt"]
    return (dip + mid) * cut


# ---------------------------------------------------------------- blocks (sleep timeline)
def merge_blocks(blocks):
    gap = rules()["model"]["block_merge_gap_s"]
    out = []
    for b in sorted((dict(x) for x in blocks if x["e"] > x["s"]), key=lambda x: (x["s"], x["e"])):
        if out and b["s"] <= out[-1]["e"] + gap:
            o = out[-1]
            o["e"] = max(o["e"], b["e"])
            if b.get("kind") == "sleep":
                o["kind"] = "sleep"
            o["watch"] = sorted(set(o.get("watch") or []) | set(b.get("watch") or []))
            o["where"] = b.get("where") or o.get("where")
            o["who"] = o.get("who", "all") if o.get("who") == b.get("who") else "all"
        else:
            b.setdefault("watch", [])
            b.setdefault("who", "all")
            out.append(b)
    return out


_SCAN = {}


def game_dict(sid=None):
    cj = _read(os.path.join(sdir(sid), "campaign.json"), {}) or {}
    return (cj.get("campaign") or {}).get("game") or {}


def game_t(sid=None):
    return int(game_dict(sid).get("t", 0))


def scan_blocks(sid=None):
    """Read-only: sleep/rest blocks from the TIME facts in the scope's event log (+ rest.json for kind, place and the posted watch). Never writes."""
    ev = os.path.join(sdir(sid), "events")
    files = sorted(glob.glob(os.path.join(ev, "S*.jsonl")))
    key = tuple((f, os.path.getmtime(f)) for f in files)
    rj = _read(os.path.join(sdir(sid), "rest.json"), {}) or {}
    if _SCAN.get("key") == (key, json.dumps(rj.get("history", []), sort_keys=True)[:4000]):
        return [dict(b) for b in _SCAN["blocks"]]
    hist = {int(h["t"]): h for h in rj.get("history", []) if "t" in h}
    out = []
    for f in files:
        try:
            with open(f, encoding="utf8") as fh:
                for line in fh:
                    if '"TIME"' not in line:
                        continue
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    if r.get("k") != "TIME":
                        continue
                    d = r.get("d") or {}
                    why, el, te = str(d.get("why", "")), int(d.get("elapsed_s", 0)), int(d.get("t", 0))
                    if el < 1800 or "sleepless" in why.lower() or not SLEEP_WHY.search(why):
                        continue
                    h = None
                    for dt in range(0, 181):
                        h = hist.get(te + dt) or hist.get(te - dt)
                        if h:
                            break
                    kind = "sleep" if (h and h.get("kind") in ("long", "sleep")) or (not h and not re.search(r"short rest", why, re.I)) else "rest"
                    out.append({"s": te - el, "e": te, "kind": kind, "where": (h or {}).get("where") or rj.get("where", "ship_at_sea"), "src": "events", "who": "all", "watch": []})
        except Exception:
            continue
    if out and rj.get("watch"):
        last = max(out, key=lambda b: b["e"])
        if any(abs(last["e"] - int(h["t"])) <= 180 for h in rj.get("history", [])[-1:]):
            last["watch"] = list(rj["watch"])
    _SCAN["key"], _SCAN["blocks"] = (key, json.dumps(rj.get("history", []), sort_keys=True)[:4000]), out
    return [dict(b) for b in out]


def all_blocks(st, sid=None, scan=True):
    return merge_blocks(list(st.get("blocks", [])) + (scan_blocks(sid) if scan else []))


def default_anchor(sid=None, st=None):
    """(t, P, note): the saved anchor, else the opening scene (dawn, just risen, P=2)."""
    if ANCHOR_OVERRIDE:
        return ANCHOR_OVERRIDE
    if st and st.get("anchor"):
        a = st["anchor"]
        return int(a["t"]), float(a["p"]), a.get("note", "saved anchor")
    g = game_dict(sid)
    lab = ((g.get("opening") or {}).get("time")) or ""
    try:
        import clock
        di = clock.label_to_day_index(lab)
        m = re.search(r"(\d{1,2}):(\d\d)", lab)
        if di is not None and m:
            return di * DAY + int(m.group(1)) * HOUR + int(m.group(2)) * 60, 2.0, f"opening scene '{lab}' (assumed just risen, load 2)"
    except Exception:
        pass
    return 0, 2.0, "no opening time found (assumed rested at t=0)"


# ---------------------------------------------------------------- simulation
def _applies(b, prof):
    who = b.get("who", "all")
    if isinstance(who, list):
        return prof["id"] in who
    if prof["tier"] == "crew":
        return (b["e"] - b["s"]) >= rules()["model"]["min_all_hands_hours"] * HOUR
    return True


def _expand(b, prof):
    """Watchers sleep only part of an all-hands block."""
    w = [x for x in (b.get("watch") or []) if x]
    if w and _on_watch(prof["id"], w):
        dur = b["e"] - b["s"]
        return dict(b, e=b["s"] + int(dur * (1 - 1.0 / len(w))), watcher=True)
    return b


def sim(prof, blocks, anchor_t, anchor_p, now_t, stims=(), sid=None):
    """Walk the timeline. -> dict(P, awake_since, awake_h, debt, last_sleep_end, notes)."""
    M = rules()["model"]
    mode = prof["sleep"].get("mode", "sleep")
    if mode == "none":
        return {"P": 0.0, "awake_since": anchor_t, "awake_h": 0.0, "debt": 0.0, "last_sleep_end": None, "blocks_used": 0}
    arate = M["awake_rate"] * (M["watch_bill"]["awake_rate"] if prof["sailor"] else 1.0)
    P, cur, blocks_used = float(anchor_p), int(anchor_t), 0
    last_end, debt, awake_since = None, None, anchor_t
    boost_h = prof["sleep"].get("long_rest_hours", 8) if mode in ("trance", "inert") and prof["sleep"].get("boost_mult", 1) > 1 else 0
    for b0 in blocks:
        if b0["e"] <= cur or b0["s"] >= now_t or not _applies(b0, prof):
            continue
        b = _expand(b0, prof)
        s, e = max(b["s"], cur), min(b["e"], now_t)
        if e <= s:
            continue
        if s > cur:
            P += arate * (s - cur) / HOUR
        dur_h = (e - s) / HOUR
        env = sleep_env_for(prof, b.get("where"))
        mid = (s + e) / 2
        q = max(M["min_quality"], min(M["max_quality"], 1 + M["comfort_quality_step"] * comfort(prof, env, mid)[0]))
        ct_inside = _in_range(hour_of(mid), *prof["window"])
        al = 1.0 if ct_inside else min(1.0, M["align_penalty"] + M["align_adapt_gain"] * prof["watch_adapt"])
        frag = M["watch_bill"]["fragment_quality"] if (prof["sailor"] and (b0["e"] - b0["s"]) / HOUR < 5) else 1.0
        if b.get("watcher"):
            frag *= M["watch_bill"]["fragment_quality"]
        sq = 1.0
        for sx in stims:
            if sx["k"] == "grog" and 0 <= s - sx["t"] <= 3 * HOUR:
                sq = min(sq, rules()["stimulants"]["grog"]["sleep_q"])
        km = M["rest_kind_mult"] if b.get("kind") == "rest" else 1.0
        base = M["sleep_rate"] * q * al * frag * sq * km
        fast_h = min(dur_h, boost_h) if boost_h else 0
        rec = base * (fast_h * prof["sleep"]["boost_mult"] + (dur_h - fast_h))
        P = max(0.0, P - rec)
        cur, blocks_used = e, blocks_used + 1
        if dur_h >= M["debt_after_block_hours"]:
            debt, last_end = P, e
            awake_since = e
        elif dur_h >= 0.4 and last_end is None:
            awake_since = e
    if now_t > cur:
        P += arate * (now_t - cur) / HOUR
    if last_end is None:
        last_end = None
    return {"P": P, "awake_since": awake_since, "awake_h": (now_t - awake_since) / HOUR, "debt": debt if debt is not None else P, "last_sleep_end": last_end, "blocks_used": blocks_used}


def stage_index(L):
    idx = 0
    for i, s in enumerate(rules()["stages"]):
        if L >= s["min"]:
            idx = i
    return idx


def stage_id(i):
    return rules()["stages"][i]["id"]


def stage_label(sid_):
    for s in rules()["stages"]:
        if s["id"] == sid_:
            return s["label"]
    return sid_


def _stim_adj(stims, t):
    R = rules()["stimulants"]
    adj = 0.0
    for sx in stims:
        r = R.get(sx["k"])
        if not r:
            continue
        dt = (t - sx["t"]) / HOUR
        if 0 <= dt < r["hours"] or (r["hours"] == 0.5 and 0 <= dt < 0.5):
            adj -= r["relief"]
        elif r["hours"] <= dt < r["hours"] + r["crash_hours"]:
            adj += r["crash"]
    return adj


def _push_adj(pushes, t):
    pr = rules()["push"]
    adj = 0.0
    for p in pushes:
        dt = (t - p["t"]) / HOUR
        if p["k"] == "success" and 0 <= dt < pr["success_hours"]:
            adj -= pr["success_relief"]
        elif p["k"] in ("fail", "lapse") and 0 <= dt < pr["failure_hours"]:
            adj += pr["failure_drag"]
    return adj


def away_load(prof, env_log, t):
    a = prof.get("away")
    if not a or not env_log:
        return 0.0
    atom, kind = a["atom"], a["kind"]
    hours = 0.0
    log = sorted(env_log, key=lambda x: x["t"])
    for i, e in enumerate(log):
        end = log[i + 1]["t"] if i + 1 < len(log) else t
        if end <= t - 24 * HOUR or e["t"] >= t:
            continue
        s0, e0 = max(e["t"], t - 24 * HOUR), min(end, t)
        present = env_atoms(e["env"], (s0 + e0) / 2).get(atom, 0) >= 0.5
        if (kind == "excess" and present) or (kind == "absence" and not present):
            hours += (e0 - s0) / HOUR
    return max(0.0, (hours - a.get("hours", 0))) * a.get("load_per_hour", 0.0)



# ---------------------------------------------------------------- renewal (sea elves: days since immersion) and the general environment gradient
IMMERSE_WHY = re.compile(r"\b(swim|swims|swam|swimming|dash-swims?|dive|dives|dived|diving|submerge\w*|overboard|plunge\w*|wades?|waded)\b", re.I)
_ISCAN = {}


def scan_immersions(sid=None):
    """Read-only: {person id: [(end_t, minutes)]} from TIME facts whose reason says someone swims/dives. The FIRST person named in the reason is the swimmer."""
    ev = os.path.join(sdir(sid), "events")
    files = sorted(glob.glob(os.path.join(ev, "S*.jsonl")))
    key = tuple((f, os.path.getmtime(f)) for f in files)
    if _ISCAN.get("key") == key:
        return {k: list(v) for k, v in _ISCAN["v"].items()}
    pe = people(sid)
    toks = {}
    for cid, p in pe.items():
        for tk in {cid.lower(), short(p["name"]).lower(), p["name"].split()[0].lower()}:
            toks[tk] = cid
    raw = []
    for f in files:
        try:
            with open(f, encoding="utf8") as fh:
                for line in fh:
                    if '"TIME"' not in line:
                        continue
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    d = r.get("d") or {}
                    why = str(d.get("why", ""))
                    if r.get("k") != "TIME" or not IMMERSE_WHY.search(why):
                        continue
                    first, who = 10 ** 6, None
                    for tk, cid in toks.items():
                        m = re.search(r"\b" + re.escape(tk) + r"\b", why, re.I)
                        if m and m.start() < first:
                            first, who = m.start(), cid
                    if who:
                        raw.append((who, int(d.get("t", 0)), max(1, int(d.get("elapsed_s", 0)))))
        except Exception:
            continue
    out = {}
    for who, te, el in sorted(raw, key=lambda x: (x[0], x[1])):
        L = out.setdefault(who, [])
        if L and te - el - L[-1][0] <= 1800:                       # within 30 min of the last one: the same swim
            L[-1] = (te, L[-1][1] + el)
        else:
            L.append((te, el))
    out = {k: [(e, round(m / 60.0, 1)) for e, m in v] for k, v in out.items()}
    _ISCAN["key"], _ISCAN["v"] = key, out
    return {k: list(v) for k, v in out.items()}


def immersions_for(cid, st, sid=None, scan=True):
    cs = (st.get("chars") or {}).get(cid, {})
    L = [(int(x["t"]), float(x["m"])) for x in cs.get("immersions", [])]
    if scan:
        L += scan_immersions(sid).get(cid, [])
    return sorted(set(L))


def renewal_state(prof, sessions, a_t, now_t, env_id, drinks=()):
    rn = prof.get("renewal")
    if not rn:
        return None
    sea_air = env_id == "sea_swim" or env_atoms(env_id, now_t).get("sea_air", 0) >= 0.7
    fac = rn["air_factor_at_sea"] if sea_air else 1.0
    prev, dry, last_full = a_t, 0.0, None
    for end, mins in sessions:
        if end <= a_t or end > now_t:
            continue
        start = end - int(mins * 60)
        if start > prev:
            dry += (start - prev) / DAY * fac
        if mins >= rn["reset_minutes"]:
            dry, last_full = 0.0, end
        elif rn.get("partial_halves"):
            dry *= 0.5
        prev = max(prev, end)
    dry += max(0, now_t - prev) / DAY * fac
    ok_drink = any(0 <= now_t - d["t"] <= DAY and d.get("ok") for d in drinks)
    eff = dry * (0.75 if ok_drink else 1.0)
    stg = rn["stages"][0]
    for x in rn["stages"]:
        if eff >= x["min_days"]:
            stg = x
    gal = rules()["gradient"]["water_gallons_base"] * stg["water_x"]
    return {"dry_days": round(dry, 2), "eff_days": round(eff, 2), "stage": stg["id"], "label": stg["label"], "load": stg["load"], "checks": stg["checks"], "water_gal_per_day": gal,
            "last_full_immersion": last_full, "air_factor": fac, "drank_enough": ok_drink, "sessions": len(sessions), "tells": stg["tells"], "resets_fatigue": rn.get("immersion_resets_fatigue", False)}


def check_effects(comfort_score, renewal, away_load_v):
    """Combine the home-environment bonus and the staged penalties into a visible list for Str/Athletics/Stealth/Dex agility checks."""
    G = rules()["gradient"]
    out = []
    c = G["comfort_to_checks"].get(str(comfort_score), "")
    if c:
        out.append((c, "at home" if comfort_score > 0 else "ill at ease"))
    if renewal and renewal["checks"]:
        out.append((renewal["checks"], renewal["label"]))
    pen = ""
    for x in G["away_to_checks"]:
        if away_load_v >= x["min_load"]:
            pen = x["checks"]
    if pen:
        out.append((pen, "away from its natural ground too long"))
    return out


def assess(cid, st, t, sid=None, who=None, blocks=None, env_id=None, scan=True):
    """The one calculation: everything about one character at time t. Pure given the inputs (reads logs when blocks is None)."""
    who = who or people(sid).get(cid) or {"id": cid, "name": cid, "tier": "crew"}
    prof = profile(cid, who, sid)
    cs = (st.get("chars") or {}).get(cid, {})
    a_t, a_p, note = default_anchor(sid, st)
    if cs.get("anchor"):
        a_t, a_p, note = int(cs["anchor"]["t"]), float(cs["anchor"]["p"]), cs["anchor"].get("note", "DM set")
    bl = blocks if blocks is not None else all_blocks(st, sid, scan)
    stims = cs.get("stim", [])
    rj = _read(os.path.join(sdir(sid), "rest.json"), {})
    env = env_id or cs.get("env") or awake_env_for((rj or {}).get("where"))
    sessions = [x for x in immersions_for(cid, st, sid, scan) if x[0] <= t]
    rn = renewal_state(prof, sessions, a_t, t, env, cs.get("drinks", []))
    if rn and rn["resets_fatigue"] and rn["last_full_immersion"] and rn["last_full_immersion"] > a_t:
        a_t, a_p, note = rn["last_full_immersion"], 0.0, "renewed by a sea immersion"
    sm = sim(prof, [b for b in bl if b["e"] > a_t], a_t, a_p, t, stims, sid)
    cscore, craw, ctop = comfort(prof, env, t)
    M = rules()["model"]
    circ = 0.0 if prof["sleep"].get("mode") == "none" else circ_penalty(t, prof)
    c_adj = -cscore * M["comfort_load_step"]
    s_adj = _stim_adj(stims, t)
    p_adj = _push_adj(cs.get("push", []), t)
    aw = away_load(prof, st.get("env_log", []), t)
    r_load = rn["load"] if rn else 0.0
    L = sm["P"] + circ + c_adj + s_adj + p_adj + aw + r_load
    if prof["sleep"].get("mode") == "none":
        L = 0.0
    idx = stage_index(L)
    sg = stage_id(idx)
    X = rules()["exhaustion"]
    ex = 0 if L < X["first_at"] else min(X["cap"], 1 + int((L - X["first_at"]) // X["per_extra_hours"]))
    return {"id": cid, "name": prof["name"], "profile": prof, "t": t, "stage": sg, "stage_idx": idx, "label": stage_label(sg), "L": round(L, 1), "P": round(sm["P"], 1), "circ": round(circ, 1),
            "comfort": cscore, "comfort_raw": round(craw, 2), "comfort_top": ctop, "comfort_adj": round(c_adj, 1), "stim_adj": round(s_adj, 1), "push_adj": round(p_adj, 1), "away_adj": round(aw, 1),
            "env": env, "awake_h": round(sm["awake_h"], 1), "awake_since": sm["awake_since"], "debt": round(sm["debt"], 1), "last_sleep_end": sm["last_sleep_end"], "exhaustion": ex,
            "mechanics": rules()["mechanics"][sg], "renewal": rn, "checks": check_effects(cscore, rn, aw), "anchor_note": note, "blocks_used": sm["blocks_used"]}


def next_stage(a, st, sid=None, horizon_h=48, blocks=None):
    """Hours until the effective load crosses the next threshold if nothing changes (no sleep, same place). None if none within the horizon."""
    if a["stage_idx"] >= len(rules()["stages"]) - 1 or a["profile"]["sleep"].get("mode") == "none":
        return None
    thr = rules()["stages"][a["stage_idx"] + 1]["min"]
    prof = a["profile"]
    arate = rules()["model"]["awake_rate"] * (rules()["model"]["watch_bill"]["awake_rate"] if prof["sailor"] else 1.0)
    for step in range(1, horizon_h * 4 + 1):
        dt = step * 900
        L = a["L"] + arate * dt / HOUR + (circ_penalty(a["t"] + dt, prof) - a["circ"])
        if L >= thr:
            return round(dt / HOUR, 2)
    return None


def tracked(sid=None):
    return list(people(sid).keys())


def assess_all(st, t, sid=None):
    pe = people(sid)
    bl = all_blocks(st, sid)
    return [assess(c, st, t, sid, pe[c], bl) for c in pe]


# ---------------------------------------------------------------- tells and strip (player-safe)
def tell(a, rl=None):
    """-> {'tell','line','comfort_tell','stage'} PLAYER-SAFE (no numbers, no motives). Deterministic per (person, stage, hour)."""
    T = tells_table()
    prof = a["profile"]
    pr = pron(prof)
    voice = T["voices"].get(prof["voice"]) or T["voices"]["plain"]
    sg = a["stage"]
    seed = f"{a['id']}:{sg}:{int(a['t'] // HOUR)}"
    rnd = random.Random(seed)       # flavour only; never used for any mechanical outcome
    out = {"stage": sg, "tell": None, "line": None, "comfort_tell": None}
    block = voice.get(sg)
    if block:
        if block["tells"]:
            out["tell"] = rnd.choice(block["tells"]).format(n=short(prof["name"]), **pr)
        if block["lines"] and not prof["pc"]:
            out["line"] = rnd.choice(block["lines"])
    rn = a.get("renewal")
    out["renewal_tell"] = None
    if rn and rn["tells"]:
        out["renewal_tell"] = rnd.choice(rn["tells"]).format(n=short(prof["name"]), **pr)
    if abs(a["comfort"]) >= rules()["mood"]["comfort_nudge_at"]:
        key = "high" if a["comfort"] > 0 else "low"
        out["comfort_tell"] = rnd.choice(T["comfort"][key]).format(n=short(prof["name"]), **pr)
    return out


def strip_token(items, party_ids=None):
    """'fatigue: the hero weary, the hand weary' for the engine strip; '' when nobody is at or past the display stage. items = assess_all() result."""
    S = rules()["strip"]
    lo_c, lo_p = stage_index_by_id(S["min_stage"]), stage_index_by_id(S["pcs_min_stage"])
    parts, groups = [], {}
    for a in sorted(items, key=lambda x: -x["stage_idx"]):
        need = lo_p if a["profile"]["tier"] in ("pc", "playable_companion") else lo_c
        if a["stage_idx"] >= need and a["stage_idx"] > 0:
            nm = short(a["name"])
            if nm.startswith("Deckhand"):
                groups[a["label"]] = groups.get(a["label"], 0) + 1
            else:
                parts.append(f"{nm} {a['label']}")
    for lab, n in groups.items():
        parts.append(f"{n} deckhand{'s' if n > 1 else ''} {lab}")
    return (S["label"] + ": " + ", ".join(parts)) if parts else ""


def stage_index_by_id(sid_):
    for i, s in enumerate(rules()["stages"]):
        if s["id"] == sid_:
            return i
    return 0


def dm_line(a):
    pf = a["profile"]
    nxt = ""
    return (f"{a['name']}: {a['label']} (load {a['L']}: {a['P']} awake-equiv, dip {a['circ']:+}, comfort {a['comfort']:+d} at {a['env']}); awake {a['awake_h']}h since "
            f"{'sleep' if a['last_sleep_end'] else 'anchor'}; debt {a['debt']}h" + (f"; EXHAUSTION {a['exhaustion']} advised" if a['exhaustion'] else "")
            + (f"; {a['renewal']['label']} ({a['renewal']['eff_days']}d since immersion, water x{a['renewal']['water_gal_per_day']:g} gal/day)" if a.get("renewal") else "")
            + (f"; Str/Ath/Stealth/Dex: " + ", ".join(f"{c} ({w})" for c, w in a["checks"]) if a.get("checks") else "") + nxt)


def mood_nudge(a):
    """-1/0/+1 for a companion's mood (never a decision for the player)."""
    M = rules()["mood"]
    if a["stage_idx"] >= stage_index_by_id(M["fatigue_nudge_stage"]) or a["comfort"] <= -M["comfort_nudge_at"]:
        return -1
    if a["comfort"] >= M["comfort_nudge_at"] and a["stage_idx"] <= 1:
        return 1
    return 0


# ---------------------------------------------------------------- the push (Constitution save, engine dice)
def con_save_mod(cid, prof, sid=None):
    cr = _read(os.path.join(sdir(sid), "creatures", cid + ".json"))
    try:
        return int(cr["stats"]["abilities"]["con"]["save"]), "sheet"
    except Exception:
        return prof["con_save"], "profile default"


def push(cid, st, t, sid=None, rl=None, kind="push"):
    """Roll the Con save to push on / resist a lapse. Writes the roll to the private dice log and records the outcome in `st` (caller saves)."""
    a = assess(cid, st, t, sid)
    mech = a["mechanics"]
    dc = mech.get("lapse_dc" if kind == "lapse" else "push_dc")
    if not dc:
        return {"ok": True, "needed": False, "stage": a["stage"], "summary": f"{a['name']} is {a['label']}: no {kind} save needed"}
    mod, src = con_save_mod(cid, a["profile"], sid)
    bonus = int(round(a["profile"]["watch_adapt"] * rules()["push"]["adapt_save_bonus_per_point"])) if a["profile"]["sailor"] else 0
    rl = rl or roller(sid)
    r = rl.roll(f"1d20{mod + bonus:+d}", who=cid, context=f"fatigue {kind}: {a['name']} {a['label']} Con save DC {dc} (mod {mod:+d} {src}, adaptation {bonus:+d})")
    nat = r.get("natural")
    total = r["total"]
    ok = total >= dc and nat != 1
    res = "success" if ok else ("lapse" if nat == 1 else "fail")
    st.setdefault("chars", {}).setdefault(cid, {}).setdefault("push", []).append({"t": t, "k": res, "dc": dc, "total": total})
    del st["chars"][cid]["push"][:-20]
    out = {"ok": True, "needed": True, "result": res, "total": total, "natural": nat, "dc": dc, "stage": a["stage"], "name": a["name"]}
    out["summary"] = f"{a['name']} ({a['label']}) {kind} save: {total} vs DC {dc}: {res.upper()}" + ("; effective load -6 for an hour" if ok else "; +2 for an hour, a visible lapse" + ("; NAT 1 = micro-sleep at the worst moment" if nat == 1 else ""))
    if not ok:
        T = tells_table()
        out["tell"] = random.Random(f"{cid}:{t}").choice(T["lapse"]).format(n=short(a["name"]), **pron(a["profile"]))
    _log(st, "push", out["summary"])
    return out


# ---------------------------------------------------------------- state-changing helpers (all take/return st; caller saves)
def add_sleep_block(st, s, e, kind="sleep", where="ship_at_sea", who="all", watch=(), src="manual"):
    st["blocks"] = merge_blocks(st.get("blocks", []) + [{"s": int(s), "e": int(e), "kind": kind, "where": where, "who": who, "watch": list(watch), "src": src}])[-60:]


def set_state(st, cid, t, p=None, awake_hours=None, rested=False, env=None, note="DM set"):
    ids = [cid]
    for c in ids:
        cs = st.setdefault("chars", {}).setdefault(c, {})
        if rested:
            cs["anchor"] = {"t": int(t), "p": 0.0, "note": note + " (rested)"}
        if awake_hours is not None:
            cs["anchor"] = {"t": int(t), "p": float(awake_hours), "note": note + f" ({awake_hours}h awake)"}
        if p is not None:
            cs["anchor"] = {"t": int(t), "p": float(p), "note": note + f" (load {p})"}
        if env is not None:
            cs["env"] = env or None
            st.setdefault("env_log", []).append({"t": int(t), "env": env})
            del st["env_log"][:-200]
    _log(st, "set", f"{cid}: p={p} awake={awake_hours} rested={rested} env={env}")


def immerse(st, cid, t, minutes=30):
    st.setdefault("chars", {}).setdefault(cid, {}).setdefault("immersions", []).append({"t": int(t), "m": float(minutes)})
    del st["chars"][cid]["immersions"][:-20]
    _log(st, "immerse", f"{cid}: {minutes} min immersed")


def drink(st, cid, t, ok=True):
    st.setdefault("chars", {}).setdefault(cid, {}).setdefault("drinks", []).append({"t": int(t), "ok": bool(ok)})
    del st["chars"][cid]["drinks"][:-20]
    _log(st, "drink", f"{cid}: drank {'enough' if ok else 'a little'}")


def boost(st, cid, kind, t):
    if kind not in rules()["stimulants"]:
        raise FatigueError(f"unknown stimulant {kind!r}; use {', '.join(rules()['stimulants'])}")
    st.setdefault("chars", {}).setdefault(cid, {}).setdefault("stim", []).append({"k": kind, "t": int(t)})
    del st["chars"][cid]["stim"][:-12]
    _log(st, "stim", f"{cid}: {kind}")


# ---------------------------------------------------------------- HOOKS
def on_rest_record(record):
    """Called by rest._record_listeners after every rest / sleep draw. Records the sleep block. Inert outside the primary scope. Never raises."""
    try:
        if not gated():
            return
        hrs = float(record.get("hours") or 0)
        if hrs <= 0:
            return
        e = int(record["t"])
        kind = "sleep" if record.get("kind") in ("long", "sleep") else "rest"
        wch = []
        try:
            import rest as R
            wch = list(R.load().get("watch") or [])
        except Exception:
            pass
        st = load(create=True)
        add_sleep_block(st, e - int(hrs * HOUR), e, kind, record.get("where", "ship_at_sea"), "all", wch if kind == "sleep" else [], "rest-hook")
        _log(st, "rest", f"{kind} block {hrs}h ending t={e} at {record.get('where')}")
        save(st)
    except Exception:
        pass


def beat_hook(g_t, only=None, write=True, sid=None):
    """DM-only reactive hook (reactive.on_emit): who mentions tiredness this beat. -> list of {id,name,stage,tell,line,dm}. Rate-limited per person: once per stage rise, then every cooldown_hours."""
    try:
        sid = sid or _sid()
        st = load(sid)
        V = rules()["voice"]
        lo = stage_index_by_id(V["min_stage_for_line"])
        out = []
        for a in assess_all(st, g_t, sid):
            if only is not None and a["id"] not in only:
                continue
            if a["stage_idx"] < lo:
                st.setdefault("chars", {}).setdefault(a["id"], {}).pop("voiced", None) if a["id"] in st.get("chars", {}) else None
                continue
            vc = st.setdefault("chars", {}).setdefault(a["id"], {}).get("voiced") or {}
            rose = a["stage_idx"] > vc.get("idx", -1)
            if not rose and g_t - vc.get("t", 0) < V["cooldown_hours"] * HOUR:
                continue
            tl = tell(a)
            out.append({"id": a["id"], "name": a["name"], "stage": a["stage"], "tell": tl["tell"], "line": tl["line"], "mood_nudge": mood_nudge(a), "dm": dm_line(a)})
            st["chars"][a["id"]]["voiced"] = {"idx": a["stage_idx"], "t": int(g_t)}
        if write and out:
            save(st, sid)
        return out
    except Exception:
        return []


def nudges(g_t, sid=None):
    """{person id: -1/0/+1} mood nudges for the reactive hook. Read-only."""
    try:
        return {a["id"]: mood_nudge(a) for a in assess_all(load(sid or _sid()), g_t, sid or _sid())}
    except Exception:
        return {}


def on_advance(old_t, new_t, sid=None):
    """Read-only helper for the clock/campday agents: who crossed into a worse stage between two world times. -> [{id,name,from,to,pushes_needed}]"""
    st = load(sid)
    pe = people(sid)
    bl = all_blocks(st, sid)
    out = []
    for c in pe:
        a0, a1 = assess(c, st, old_t, sid, pe[c], bl), assess(c, st, new_t, sid, pe[c], bl)
        if a1["stage_idx"] > a0["stage_idx"]:
            out.append({"id": c, "name": a1["name"], "from": a0["stage"], "to": a1["stage"], "push_dc": a1["mechanics"].get("push_dc"), "tell": tell(a1)["tell"]})
    return out


# ---------------------------------------------------------------- CLI
def _fmt_clock(t):
    d = int(t // DAY)
    try:
        import clock
        c = clock.date_of(t)
        return f"{c['day']} {c['month']} {c['time']}" if not c["festival"] else f"{c['festival']} {c['time']}"
    except Exception:
        return f"day {d} {hour_of(t):05.2f}h"


def _names(args, st, sid):
    pe = people(sid)
    w = (args.who or "all").lower()
    if w == "all":
        return list(pe)
    out = []
    for x in w.split(","):
        x = x.strip()
        m = [k for k, v in pe.items() if k == x or v["name"].lower().startswith(x) or x in v["name"].lower().replace("'", "")]
        if not m:
            raise FatigueError(f"unknown person {x!r}; known: {', '.join(pe)}")
        out.append(m[0])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fatigue", description="FB-64 fatigue and comfort (DM-only except `tell` and `strip`)")
    ap.add_argument("--scope", default=_sid())
    ap.add_argument("--plus-hours", type=float, default=0.0, help="what-if: look this many hours ahead (read-only)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--anchor-at", help="what-if (read-only): assume everyone woke rested at this world time, e.g. '6 Eleint 05:00'")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("status", "now", "tell", "profile", "push", "lapse"):
        p = sub.add_parser(n); p.add_argument("who", nargs="?", default="all")
        if n == "profile":
            p.add_argument("--player", action="store_true")
    sub.add_parser("strip")
    p = sub.add_parser("set"); p.add_argument("who"); p.add_argument("--awake-hours", type=float); p.add_argument("--load", type=float); p.add_argument("--rested", action="store_true"); p.add_argument("--env")
    p = sub.add_parser("sleep"); p.add_argument("who", nargs="?", default="all"); p.add_argument("--hours", type=float, required=True); p.add_argument("--where", default="ship_at_sea"); p.add_argument("--kind", default="sleep")
    p = sub.add_parser("boost"); p.add_argument("who"); p.add_argument("kind")
    p = sub.add_parser("immerse"); p.add_argument("who"); p.add_argument("--minutes", type=float, default=30)
    p = sub.add_parser("drink"); p.add_argument("who"); p.add_argument("--little", action="store_true")
    sub.add_parser("check")
    a = ap.parse_args(argv)
    sid = a.scope
    global ANCHOR_OVERRIDE
    if a.anchor_at:
        import clock
        m = re.match(r"\s*(.+?)\s+(\d{1,2}):(\d\d)\s*$", a.anchor_at)
        di = clock.label_to_day_index(m.group(1) + ", year 1")
        ANCHOR_OVERRIDE = (di * DAY + int(m.group(2)) * HOUR + int(m.group(3)) * 60, 2.0, f"what-if: all woke rested at {a.anchor_at}")
    try:
        res = _run(a, sid)
    except FatigueError as e:
        print(f"fatigue: {e}")
        return 2
    if a.json:
        print(json.dumps(res, indent=1, default=str, ensure_ascii=False))
    else:
        print(res if isinstance(res, str) else json.dumps(res, indent=1, default=str, ensure_ascii=False))
    return 0


def _run(a, sid):
    st = load(sid)
    t0 = game_t(sid)
    t = t0 + int(a.plus_hours * HOUR)
    if a.cmd == "check":
        return check(sid)
    if a.cmd == "strip":
        return strip_token(assess_all(st, t, sid)) or "(nobody tired enough to show)"
    names = _names(a, st, sid) if hasattr(a, "who") and a.cmd != "strip" else []
    pe, bl = people(sid), all_blocks(st, sid)
    if a.cmd in ("status", "now"):
        rows = [assess(c, st, t, sid, pe[c], bl) for c in names]
        lines = [f"FATIGUE (DM-ONLY, read-only)  world {_fmt_clock(t)}  [t={t}]" + (f"  (what-if +{a.plus_hours}h)" if a.plus_hours else "")]
        for r in rows:
            nx = next_stage(r, st, sid)
            lines.append("  " + dm_line(r) + (f"; next stage in {nx}h if nothing changes" if nx else ""))
        if a.cmd == "now":
            lines.append(f"  assumptions: start {rows[0]['anchor_note'] if rows else '?'}; crew sleep from shared all-hands blocks (>=4 h) and a watch-bill allowance; set real values with `fatigue set`.")
        s = strip_token(rows)
        lines.append("  strip: " + (s or "(none shown)"))
        return "\n".join(lines)
    if a.cmd == "tell":
        outs = []
        for c in names:
            r = assess(c, st, t, sid, pe[c], bl)
            tl = tell(r)
            outs.append(f"{r['name']}: {tl['tell'] or '(no visible sign)'}" + (f"  \"{tl['line']}\"" if tl["line"] else "") + (f"  [{tl['comfort_tell']}]" if tl["comfort_tell"] else ""))
        return "\n".join(outs)
    if a.cmd == "profile":
        outs = []
        for c in names:
            pf = profile(c, pe.get(c), sid)
            if a.player:
                outs.append(f"{pf['name']}: {pf['player_tell'] or '(nothing notable)'}")
            else:
                outs.append(json.dumps({k: v for k, v in pf.items() if k not in ("sleep",)} | {"sleep_mode": pf["sleep"].get("mode")}, ensure_ascii=False, default=str))
        return "\n".join(outs)
    st = load(sid, create=True)
    if a.cmd == "set":
        for c in names:
            set_state(st, c, t0, p=a.load, awake_hours=a.awake_hours, rested=a.rested, env=a.env)
        save(st, sid)
        return f"set {', '.join(names)} at t={t0}"
    if a.cmd == "sleep":
        wh = names if a.who != "all" else "all"
        add_sleep_block(st, t0 - int(a.hours * HOUR), t0, a.kind, a.where, wh)
        save(st, sid)
        return f"logged {a.hours}h {a.kind} ending now for {a.who}"
    if a.cmd == "immerse":
        for c in names:
            immerse(st, c, t0, a.minutes)
        save(st, sid)
        return f"{', '.join(names)} immersed {a.minutes:g} min"
    if a.cmd == "drink":
        for c in names:
            drink(st, c, t0, not a.little)
        save(st, sid)
        return f"{', '.join(names)} drank {'a little' if a.little else 'the full ration'}"
    if a.cmd == "boost":
        for c in names:
            boost(st, c, a.kind, t0)
        save(st, sid)
        return f"{a.kind} for {', '.join(names)}"
    if a.cmd in ("push", "lapse"):
        outs = []
        for c in names:
            outs.append(push(c, st, t0, sid, kind="push" if a.cmd == "push" else "lapse"))
        save(st, sid)
        return outs
    raise FatigueError("unknown command")


def check(sid=None):
    """Structure checks: tables parse, every tracked person resolves to a species and voice, every pack profile references real ids."""
    problems = []
    R = rules()
    for k in ("model", "circadian", "stages", "mechanics", "push", "stimulants"):
        if k not in R:
            problems.append(f"comfort_rules missing {k}")
    for s in R.get("stages", []):
        if s["id"] not in R.get("mechanics", {}):
            problems.append(f"no mechanics for stage {s['id']}")
    atoms = set(envs().get("atoms", []))
    for eid, e in envs().get("environments", {}).items():
        for a_ in e["atoms"]:
            if a_ not in atoms:
                problems.append(f"environment {eid} uses unknown atom {a_}")
    for k, v in species_table().get("species", {}).items():
        for a_ in list(v.get("likes", {})) + list(v.get("dislikes", {})):
            if a_ not in atoms:
                problems.append(f"species {k} uses unknown atom {a_}")
        if v.get("chronotype") not in R["circadian"]["chronotypes"]:
            problems.append(f"species {k} unknown chronotype {v.get('chronotype')}")
    for cid, pf in pack_profiles().items():
        if pf.get("voice") not in tells_table().get("voices", {}):
            problems.append(f"profile {cid} unknown voice {pf.get('voice')}")
        for a_ in list(pf.get("likes", {})) + list(pf.get("dislikes", {})):
            if a_ not in atoms:
                problems.append(f"profile {cid} unknown atom {a_}")
        for w, e in (pf.get("sleep_env") or {}).items():
            if e not in envs()["environments"]:
                problems.append(f"profile {cid} unknown env {e}")
    for c in people(sid):
        pf = profile(c, None, sid)
        if pf["voice"] not in tells_table()["voices"]:
            problems.append(f"{c}: voice {pf['voice']}")
    return {"ok": not problems, "problems": problems, "people": len(people(sid)), "species": len(species_table().get("species", {}))}


if __name__ == "__main__":
    sys.exit(main())
