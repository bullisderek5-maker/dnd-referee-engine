#!/usr/bin/env python3.11
"""player_lens_scrub.py (DM Engine #8, the Curious Director, W1; GENERAL): THE WEEKLY OUT-OF-GAME SCRUB.

Reads the table's own Claude Code terminal logs (a folder of *.jsonl session logs that YOU point it at with $DND_CHAT_LOGS_DIR or --logs; a
guest player may share the same computer and hop in and out, so both voices can be in there), keeps the HUMAN turns with D&D context, attributes each sentence segment to a player
(speaker_attrib: explicit cue > character owner > continuity > style; "unknown" below threshold, never guessed), extracts lens features per
player (lens_signals: pillar and topic mix, what-if vs how-strong questions, excitement and boredom markers, characters directed, abilities
discussed) and folds them into the GLOBAL player lens profiles:

  data/players/<player>.json        weekly buckets (recent weeks weigh more: half-life `HALF_LIFE_WEEKS`) + the derived lens + EVIDENCE POINTERS
                                    (file + line + segment, never long quotes).  DM-only.
  data/players/_cache/kit_mentions.json   per campaign, how often each kit entry was talked about in play turns (kit_index usage)
  data/players/scrub_state.json     per log file: lines already read (incremental), last run
  <report dir>/YYYY-MM-DD - Report - Player Lens Scrub (Weekly).md   the weekly report ($DND_LENS_REPORT_DIR, default reports/; `curious lens`)

Weekly (Sunday).  Schedule it daily with any scheduler you like (cron, launchd); this script does nothing
unless it is Sunday or the last real run is >= 7 days old (catch-up), or --force.  Read-only on the logs; writes only the files above.
CLI: python3.11 player_lens_scrub.py [--force] [--rebuild] [--dry-run] [--no-report] [--logs DIR] [--players DIR]"""
import datetime as dt
import glob, json, math, os, re, sys

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import curious_profile as CP
import lens_signals as LS
import speaker_attrib as SA

LOGS_DIR = os.environ.get("DND_CHAT_LOGS_DIR", "")              # the folder of Claude Code *.jsonl logs to read; unset = nothing is read
REPORT_DIR = os.environ.get("DND_LENS_REPORT_DIR") or os.path.join(ENGINE_DIR, "reports")
HEARTBEAT = os.environ.get("DND_LENS_HEARTBEAT", "")             # optional: a file to touch after each real run (for a scheduler/health check)
HALF_LIFE_WEEKS = 4.0
EVIDENCE_PER_FEATURE = 6
SKIP_PREFIX = ("<", "Another Claude session", "[Request interrupted", "Caveat:", "[Image")
DND_WORDS = re.compile(r"\b(d&d|dnd|dungeon|campaign|companion|wild ?shape|spell|cantrip|attack|initiative|d20|nat 20|barbarian|monk|warlock|bard|"
                       r"druid|paladin|cleric|ranger|rogue|wizard|tavern|quest|npc|combat|perception|insight|stealth|persuasion|intimidat\w*|"
                       r"long rest|short rest|level up|subclass|tides|owl ?bear)\b", re.I)
_ATTR = {}


# ------------------------------------------------------------------ reading the logs
def iter_human_turns(path, start_line=0, start_byte=0):
    """Human-typed (or dictated) turns from one Claude Code JSONL: [{f, l, ts, text}].  Tool results, system/meta/sidechain records, task
    notifications and peer messages are skipped.  start_byte (live tail) gives l=None (line numbers unknown mid-file)."""
    out = []
    fn = os.path.basename(path)
    with open(path, "rb") as fh:
        if start_byte:
            fh.seek(start_byte)
            fh.readline()
        for i, raw in enumerate(fh, 1):
            ln = None if start_byte else i
            if not start_byte and i <= start_line:
                continue
            if b'"user"' not in raw:
                continue
            try:
                o = json.loads(raw)
            except Exception:
                continue
            if o.get("type") != "user" or o.get("isSidechain") or o.get("isMeta"):
                continue
            org = o.get("origin") or {}
            if org and org.get("kind") != "human":
                continue
            c = (o.get("message") or {}).get("content")
            if isinstance(c, list):
                if any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c):
                    continue
                c = " ".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
            if not isinstance(c, str):
                continue
            s = c.strip()
            if not s or s.startswith(SKIP_PREFIX) or "This session is being continued" in s[:200]:
                continue
            out.append({"f": fn, "l": ln, "ts": o.get("timestamp"), "text": s})
    return out


def attributor():
    if "a" not in _ATTR:
        _ATTR["a"] = SA.Attributor()
    return _ATTR["a"]


def is_dnd(text):
    if DND_WORDS.search(text or ""):
        return True
    a = attributor()
    return bool(a.mentions(text or "")) or a.campaign_of(text or "")[0] is not None


def week_of(ts):
    try:
        d = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except Exception:
        d = dt.datetime.now()
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


# ------------------------------------------------------------------ features
COMMON_WORDS = {"light", "command", "message", "friends", "aid", "bless", "guidance", "fly", "shield", "sleep", "silence", "mending", "rage",
                "dash", "performance", "investigation", "deception", "persuasion", "acrobatics", "athletics", "history", "religion", "medicine",
                "survival", "intimidation", "perception", "insight", "stealth", "nature", "arcana", "spear", "dagger", "mace", "rapier"}


def _kit_keys():
    """{scope: [(compiled regex, 'who|name', owner-name regex, needs_owner)]} for every live campaign's kit (abilities discussed).  A key
    shared by several characters, or a common word / skill name, only counts when its owner is named in the same segment."""
    if "kit" in _ATTR:
        return _ATTR["kit"]
    import kit_index as KI
    out = {}
    for sid in SA.live_scopes():
        try:
            idx = KI.build(sid)
        except Exception:
            continue
        owners = {}
        for mid, pr in idx["members"].items():
            toks = {mid.split("_")[0]} | {t.lower() for t in (pr.get("name") or "").replace("'", " ").split() if len(t) > 2}
            owners[mid] = re.compile(r"\b(?:" + "|".join(re.escape(t) for t in sorted(toks)) + r")\b", re.I)
        seen = {}
        for e in idx["kit"]:
            for k in KI.match_keys(e):
                seen.setdefault(k, set()).add(e["who"])
        rows = []
        for e in idx["kit"]:
            if e["kind"] == "item":
                continue
            ks = [k for k in KI.match_keys(e) if len(k) > 3]
            if not ks:
                continue
            needs = e["kind"] == "skill" or any(k in COMMON_WORDS or len(seen.get(k, ())) > 1 for k in ks)
            rows.append((re.compile(r"\b(?:" + "|".join(re.escape(k) for k in ks) + r")\b", re.I), f"{e['who']}|{KI._clean(e['name']).lower()}",
                         owners.get(e["who"]), needs))
        out[sid] = rows
    _ATTR["kit"] = out
    return out


def features(text, names=()):
    c = LS.classify(text, names)
    return {"wc": c["wc"], "pillar": c["pillar"], "topics": c["topics"], "question": c["question"], "excite": 1 if c["excite"] else 0,
            "bored": 1 if c["bored"] else 0, "skip_rest": 1 if c["skip_rest"] else 0, "directs": len(c["directs"])}


def _bucket():
    return {"turns": 0, "segments": 0, "words": 0, "pillars": {}, "topics": {}, "questions": {}, "excite": 0, "bored": 0, "skip_rest": 0,
            "directs": 0, "by_campaign": {}, "excite_topics": {}, "abilities": {}}


def _bump(d, k, n=1):
    d[k] = d.get(k, 0) + n


def fold(bucket, f, campaign=None, abilities=()):
    bucket["segments"] += 1
    bucket["words"] += f["wc"]
    if f["pillar"]:
        _bump(bucket["pillars"], f["pillar"])
    for k, v in f["topics"].items():
        _bump(bucket["topics"], k, v)
    if f["question"]:
        _bump(bucket["questions"], f["question"])
    bucket["excite"] += f["excite"]
    bucket["bored"] += f["bored"]
    bucket["skip_rest"] += f["skip_rest"]
    bucket["directs"] += f["directs"]
    if f["excite"]:
        for k in f["topics"]:
            _bump(bucket["excite_topics"], k)
    if campaign:
        bc = bucket["by_campaign"].setdefault(campaign, {"segments": 0, "pillars": {}, "directs": 0})
        bc["segments"] += 1
        if f["pillar"]:
            _bump(bc["pillars"], f["pillar"])
        bc["directs"] += f["directs"]
    for a in abilities:
        _bump(bucket["abilities"], a)


def derive_lens(profile, now_week=None):
    """Decayed sum over weekly buckets -> the lens: pillar shares, topic shares, question style, what excites, boredom rate, comfort zone,
    least-touched pillar (the stretch doorway)."""
    weeks = profile.get("weeks") or {}
    if not weeks:
        return {}
    keys = sorted(weeks)
    now_week = now_week or keys[-1]

    def age(k):
        try:
            y1, w1 = map(int, k.split("-W"))
            y2, w2 = map(int, now_week.split("-W"))
            return max(0, (y2 - y1) * 52 + (w2 - w1))
        except Exception:
            return 0
    tot = _bucket()
    wsum = 0.0
    for k in keys:
        w = 0.5 ** (age(k) / HALF_LIFE_WEEKS)
        b = weeks[k]
        wsum += w * b.get("segments", 0)
        for fld in ("segments", "words", "excite", "bored", "skip_rest", "directs", "turns"):
            tot[fld] += w * b.get(fld, 0)
        for fld in ("pillars", "topics", "questions", "excite_topics", "abilities"):
            for kk, v in (b.get(fld) or {}).items():
                _bump(tot[fld], kk, w * v)
    seg = tot["segments"] or 1
    gp = {p: tot["pillars"].get(p, 0) for p in LS.GAME_PILLARS}
    gpt = sum(gp.values()) or 1
    ttot = sum(tot["topics"].values()) or 1
    topics = {k: round(v / ttot, 3) for k, v in sorted(tot["topics"].items(), key=lambda x: -x[1])}
    pillar_share = {p: round(gp[p] / gpt, 3) for p in LS.GAME_PILLARS}
    q = tot["questions"]
    return {"segments_weighted": round(seg, 1), "pillar_share": pillar_share, "meta_share": round(tot["pillars"].get("meta", 0) / seg, 3),
            "topic_share": dict(list(topics.items())[:10]), "what_if_vs_how_strong": [round(q.get("what_if", 0), 1), round(q.get("how_strong", 0), 1)],
            "excite_rate": round(tot["excite"] / seg, 3), "bored_rate": round(tot["bored"] / seg, 3), "direct_rate": round(tot["directs"] / seg, 3),
            "excites": [k for k, _ in sorted(tot["excite_topics"].items(), key=lambda x: -x[1])[:5]],
            "comfort_zone": list(dict.fromkeys([k for k, _ in sorted(pillar_share.items(), key=lambda x: -x[1])[:1]] + [k for k in list(topics)[:3]]))[:3],
            "least_touched_pillar": min(pillar_share, key=pillar_share.get),
            "abilities_discussed": [k for k, _ in sorted(tot["abilities"].items(), key=lambda x: -x[1])[:10]],
            "words_per_segment": round(tot["words"] / seg, 1)}


# ------------------------------------------------------------------ the run
def _read(p, default):
    try:
        return json.load(open(p, encoding="utf8"))
    except Exception:
        return default


def _write(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(obj, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def due(state, now=None, force=False):
    now = now or dt.datetime.now()
    if force:
        return True, "forced"
    last = state.get("last_run")
    if now.weekday() == 6:
        if not last or last[:10] != now.date().isoformat():
            return True, "Sunday"
        return False, "already ran today"
    if not last:
        return True, "first run"
    try:
        if (now - dt.datetime.fromisoformat(last)).days >= 7:
            return True, "catch-up (>= 7 days)"
    except Exception:
        return True, "unreadable last run"
    return False, "not Sunday"


def run(force=False, rebuild=False, dry_run=False, report=True, logs_dir=None, players_dir=None, now=None, files=None):
    pdir = CP.players_dir(players_dir)
    sp = os.path.join(pdir, "scrub_state.json")
    state = {} if rebuild else _read(sp, {})
    ok, why = due(state, now, force)
    if not ok:
        return {"ran": False, "why": why}
    A = attributor()
    profiles = {p: ({} if rebuild else _read(os.path.join(pdir, f"{p}.json"), {})) for p in SA.PLAYERS}
    for p, prof in profiles.items():
        prof.setdefault("schema", 1)
        prof.setdefault("player", p)
        prof.setdefault("dm_only", True)
        prof.setdefault("weeks", {})
        prof.setdefault("evidence", {})
    kc_path = os.path.join(pdir, "_cache", "kit_mentions.json")
    kit_cache = {} if rebuild else _read(kc_path, {})
    names = sorted({m["name"].split()[0] for s in SA.live_scopes() for m in CP.party(s)})
    stats = {"files": 0, "turns": 0, "dnd": 0, "segments": {p: 0 for p in SA.PLAYERS + ("unknown",)}, "labels": {}}
    fstate = state.setdefault("files", {})
    kits = _kit_keys()
    for path in files or (sorted(glob.glob(os.path.join(logs_dir or LOGS_DIR, "*.jsonl"))) if (logs_dir or LOGS_DIR) else []):
        fn = os.path.basename(path)
        done = int((fstate.get(fn) or {}).get("lines", 0))
        rows = iter_human_turns(path, start_line=done)
        nlines = done
        with open(path, "rb") as fh:
            nlines = sum(1 for _ in fh)
        stats["files"] += 1
        camp, camp_ts = None, None
        for r in rows:
            stats["turns"] += 1
            if not is_dnd(r["text"]):
                continue
            stats["dnd"] += 1
            sc, _ = A.campaign_of(r["text"])
            t = SA._ts(r["ts"]) if hasattr(SA, "_ts") else None
            if sc:
                camp, camp_ts = sc, r["ts"]
            else:
                sc = camp
            res = A.attribute(r["text"], f=fn, l=r["l"])
            stats["labels"][res["label"]] = stats["labels"].get(res["label"], 0) + 1
            wk = week_of(r["ts"])
            segs = A.segments(r["text"])
            touched = set()
            solo = res["label"] in SA.PLAYERS and all(x["who"] != o for x in res["segments"] for o in SA.PLAYERS if o != res["label"])
            for sg in res["segments"] or [{"i": 0, "who": res["label"], "conf": res["conf"]}]:
                who = sg["who"]
                if who not in SA.PLAYERS and solo:
                    who = res["label"]                                         # a one-player turn: its unanchored lines are that player's too
                stats["segments"][who if who in SA.PLAYERS else "unknown"] = stats["segments"].get(who if who in SA.PLAYERS else "unknown", 0) + 1
                if who not in SA.PLAYERS:
                    continue
                stext = segs[sg["i"]] if sg["i"] < len(segs) else r["text"]
                f = features(stext, names)
                abil = []
                for rx, key, orx, needs in (kits.get(sc) or []):
                    if rx.search(stext) and (not needs or (orx is not None and orx.search(stext))):
                        abil.append(key)
                        kc = kit_cache.setdefault(sc, {})
                        kc[key] = kc.get(key, 0) + 1
                b = profiles[who]["weeks"].setdefault(wk, _bucket())
                fold(b, f, sc, abil)
                touched.add(who)
                ev = profiles[who]["evidence"]
                for feat in ([f["pillar"]] if f["pillar"] else []) + (["excite"] if f["excite"] else []) + (["bored"] if f["bored"] else []) + \
                        (["what_if"] if f["question"] == "what_if" else []) + (["directs"] if f["directs"] else []):
                    lst = ev.setdefault(feat, [])
                    lst.append({"f": fn, "l": r["l"], "seg": sg["i"], "conf": sg["conf"], "c": sc})
                    del lst[:-EVIDENCE_PER_FEATURE]
            for who in touched:
                profiles[who]["weeks"][wk]["turns"] += 1
        fstate[fn] = {"lines": nlines, "size": os.path.getsize(path), "at": dt.datetime.now().isoformat(timespec="seconds")}
    for p, prof in profiles.items():
        prof["lens"] = derive_lens(prof)
        prof["updated"] = dt.datetime.now().isoformat(timespec="seconds")
        prof["note"] = ("Lens owner = whose play choices a segment expresses (a guest's choices often arrive relayed in the host's dictation). "
                        "Evidence = pointers (jsonl file + line + segment), never quotes.")
    state["last_run"] = (now or dt.datetime.now()).isoformat(timespec="seconds")
    state["last_stats"] = stats
    out = {"ran": True, "why": why, "stats": stats, "lens": {p: profiles[p]["lens"] for p in profiles}}
    if dry_run:
        return out
    for p, prof in profiles.items():
        _write(os.path.join(pdir, f"{p}.json"), prof)
    _write(kc_path, kit_cache)
    _write(sp, state)
    if report and not players_dir:
        out["report"] = write_report(out, now)
    if not players_dir and HEARTBEAT:
        try:
            with open(HEARTBEAT, "w") as fh:
                fh.write(state["last_run"] + " " + json.dumps(stats["labels"]) + "\n")
        except Exception:
            pass
    return out


def write_report(out, now=None):
    now = now or dt.datetime.now()
    p = os.path.join(REPORT_DIR, f"{now.date().isoformat()} - Report - Player Lens Scrub (Weekly).md")
    st = out["stats"]
    lines = [f"# Player Lens Scrub (weekly) - {now.date().isoformat()}", "",
             "*DM-only. Curious Director #8, W1. Source: the table's own Claude Code terminal logs (game data). Evidence is stored as pointers in "
             "`engine/data/players/<player>.json`, not quotes.*", "",
             f"- Log files read: {st['files']}; new human turns: {st['turns']}; with D&D context: {st['dnd']}",
             f"- Turn labels: " + ", ".join(f"{k} {v}" for k, v in sorted(st["labels"].items())),
             f"- Segments attributed: " + ", ".join(f"{k} {v}" for k, v in st['segments'].items()), ""]
    for pl, ln in out["lens"].items():
        if not ln:
            continue
        lines += [f"## {pl.title()}", "",
                  f"- Pillar mix (combat / social / exploration): {ln['pillar_share'].get('combat', 0):.0%} / {ln['pillar_share'].get('social', 0):.0%} / {ln['pillar_share'].get('exploration', 0):.0%}",
                  f"- Top topics: " + ", ".join(f"{k} {v:.0%}" for k, v in list(ln["topic_share"].items())[:5]),
                  f"- What-if vs how-strong questions (weighted): {ln['what_if_vs_how_strong'][0]} vs {ln['what_if_vs_how_strong'][1]}",
                  f"- Excitement rate {ln['excite_rate']:.1%}; boredom-marker rate {ln['bored_rate']:.1%}; directs other characters in {ln['direct_rate']:.0%} of segments",
                  f"- What lights them up: {', '.join(ln['excites']) or 'n/a'}",
                  f"- Comfort zone: {', '.join(ln['comfort_zone'])}; least-touched pillar (stretch doorway): {ln['least_touched_pillar']}",
                  f"- Abilities talked about most: {', '.join(ln['abilities_discussed'][:6]) or 'n/a'}", ""]
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf8") as fh:
        fh.write("\n".join(lines) + "\n")
    return p


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-report", action="store_true")
    ap.add_argument("--logs")
    ap.add_argument("--players")
    a = ap.parse_args()
    res = run(force=a.force or a.rebuild, rebuild=a.rebuild, dry_run=a.dry_run, report=not a.no_report, logs_dir=a.logs, players_dir=a.players)
    print(json.dumps({k: v for k, v in res.items() if k != "lens"}, indent=1, default=str))
