#!/usr/bin/env python3.11
"""resumegap.py: FB-60 REAL-TIME AWAY GAP -> SCENE REBUILD.
Every engine CLI invocation records a real wall-clock ISO datetime (with timezone) in  logs/<scope>/terminal_activity.jsonl  (append-only, never fails a command).
When a command (activate or any other active command) arrives and the last activity is >= `resume_rebuild_hours` (table setting, default 2) of REAL time ago,
a flag is raised (logs/<scope>/_dm_only/resume_flag.json); output then carries SCENE REBUILD REQUIRED and `resume-brief` prints the DM-only rebuild brief.
`resume-brief ack` clears the flag once the narrator has delivered the long-form rebuild.  The test is wall-clock, never game time."""
import glob, json, os, re, sys, time
from datetime import datetime, timezone

DEFAULT_HOURS = 2.0
PASSIVE = {"resume-brief", "table-settings", "campaign-scope", "canon", "voice", "knowledge", "quests"}     # read/config commands: logged, but they neither count as game activity nor raise the flag
ACTIVITY = "terminal_activity.jsonl"
FLAG = "resume_flag.json"


def _now():
    return datetime.now(timezone.utc).astimezone()


def _parse(ts):
    try:
        d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return d if d.tzinfo else d.astimezone()
    except Exception:
        return None


def root():
    """logs/<scope> for a registered scope, else logs/ (legacy). None when unsafe (test mode without a temp home)."""
    import scope, dice
    base = os.environ.get("DND_ENGINE_HOME") or scope.ENGINE_DIR
    if dice.test_mode() and not os.environ.get("DND_ENGINE_HOME"):
        return None
    sid = scope.active()
    return os.path.join(base, "logs", sid) if sid else os.path.join(base, "logs")


def scope_id():
    import scope
    return scope.active() or "legacy"


def threshold_hours():
    try:
        import settings
        return float(settings.load().get("resume_rebuild_hours", DEFAULT_HOURS))
    except Exception:
        return DEFAULT_HOURS


def fmt_gap(sec):
    m = int(sec // 60)
    return f"{m // 60}h {m % 60:02d}m"


def read_log(r):
    out = []
    try:
        with open(os.path.join(r, ACTIVITY), encoding="utf8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        pass
    return out


def fallback_last(r):
    """Evidence from existing logs when no activity log exists: file mtimes of transcript / chat log / recap / RESUME_STATE and the newest chat-thread timestamp."""
    best = None
    try:
        cands = glob.glob(os.path.join(r, "*", "transcript.md")) + glob.glob(os.path.join(r, "*", "chat_log.md")) + glob.glob(os.path.join(r, "*", "recap.md")) + [os.path.join(r, "_dm_only", "RESUME_STATE.md")]
        for p in cands:
            if os.path.exists(p):
                d = datetime.fromtimestamp(os.path.getmtime(p)).astimezone()
                best = d if best is None or d > best else best
        for p in glob.glob(os.path.join(_campaign_dir() or "", "chat_logs", "chat_thread_*_player_visible.md")):
            for m in re.finditer(r"^### .*?\((\d{4}-\d\d-\d\dT[^)]*)\)", open(p, encoding="utf8").read(), re.M):
                d = _parse(m.group(1))
                if d and (best is None or d > best):
                    best = d
    except Exception:
        pass
    return best, "fallback:logs"


def last_activity(r):
    """(datetime|None, source) of the last non-passive activity."""
    recs = [x for x in read_log(r) if not x.get("passive")]
    for x in reversed(recs):
        d = _parse(x.get("ts"))
        if d:
            return d, "terminal_activity.jsonl"
    return fallback_last(r)


def flag_path(r):
    return os.path.join(r, "_dm_only", FLAG)


def read_flag(r):
    try:
        return json.load(open(flag_path(r), encoding="utf8"))
    except Exception:
        return None


def on_command(args, argv=None):
    """Called once per CLI invocation (before the command runs). Returns the pending flag dict or None. NEVER raises."""
    try:
        cmd = getattr(args, "cmd", None) or "?"
        r = root_for(args)
        if not r:
            return None
        now = _now()
        passive = cmd in PASSIVE or (cmd == "campaign" and getattr(args, "action", None) != "open")      # Phase 3: only `campaign open` counts as game activity
        flag = read_flag(r)
        if not passive:
            last, src = last_activity(r)
            hrs = threshold_hours()
            if last is not None and hrs > 0 and not (flag and flag.get("pending")):
                gap = (now - last).total_seconds()
                if gap >= hrs * 3600:
                    flag = {"pending": True, "detected_at": now.isoformat(timespec="seconds"), "last_activity": last.isoformat(timespec="seconds"), "evidence": src,
                            "away_seconds": int(gap), "away": fmt_gap(gap), "threshold_hours": hrs, "trigger_command": cmd, "scope": scope_id()}
                    os.makedirs(os.path.dirname(flag_path(r)), exist_ok=True)
                    with open(flag_path(r), "w", encoding="utf8") as f:
                        json.dump(flag, f, indent=1)
        try:
            _log(r, cmd, passive, now, argv)
        except Exception:
            pass
        return flag if (flag and flag.get("pending")) else None
    except Exception:
        return None


def root_for(args):
    """Scope of the command: `activate <campaign>` addresses that campaign's scope even before the pointer switches."""
    import scope, dice
    base = os.environ.get("DND_ENGINE_HOME") or scope.ENGINE_DIR
    if dice.test_mode() and not os.environ.get("DND_ENGINE_HOME"):
        return None
    sid = scope.active()
    if getattr(args, "cmd", None) in ("activate", "campaign") and getattr(args, "campaign", None) and (getattr(args, "cmd", None) == "activate" or getattr(args, "action", None) == "open"):
        sid = scope.scope_for(str(args.campaign).split("/")[0]) or sid         # Phase 3: `campaign open X` addresses X's scope before the pointer flips
    return os.path.join(base, "logs", sid) if sid else os.path.join(base, "logs")


def _log(r, cmd, passive, now, argv):
    try:
        os.makedirs(r, exist_ok=True)
        rec = {"ts": now.isoformat(timespec="seconds"), "command": cmd, "scope": os.path.basename(r) if os.path.basename(r) != "logs" else "legacy",
               "session": os.environ.get("CLAUDE_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or None, "argv": " ".join(str(x) for x in (argv if argv is not None else sys.argv[1:]))[:200]}
        if passive:
            rec["passive"] = True
        with open(os.path.join(r, ACTIVITY), "a", encoding="utf8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def banner(flag):
    return f"SCENE REBUILD REQUIRED (away {flag['away']} real time) - run `resume-brief`, give ONE long-form rebuild (200-350 words), then `resume-brief ack`"


def ack():
    r = root_for(type("A", (), {"cmd": "resume-brief"})())
    f = read_flag(r) if r else None
    if not f or not f.get("pending"):
        return False
    f["pending"] = False
    f["acked_at"] = _now().isoformat(timespec="seconds")
    with open(flag_path(r), "w", encoding="utf8") as fh:
        json.dump(f, fh, indent=1)
    return True


# ------------------------------------------------------------------ the brief
def _campaign_dir():
    try:
        import scope
        sid = scope.active()
        return scope.scope_dir(sid) if sid else None
    except Exception:
        return None


def _tail(p, n_chars):
    try:
        t = open(p, encoding="utf8").read()
        return t[-n_chars:] if len(t) > n_chars else t
    except Exception:
        return ""


def _chat_entries(n):
    cd = _campaign_dir()
    if not cd:
        return []
    files = sorted(glob.glob(os.path.join(cd, "chat_logs", "chat_thread_*_player_visible.md")))
    if not files:
        return []
    try:
        parts = re.split(r"(?m)^(?=### )", open(files[-1], encoding="utf8").read())
    except Exception:
        return []
    ent = [p.strip() for p in parts if p.startswith("### ")]
    return [(e if len(e) <= 1400 else e[:1400] + " ...") for e in ent[-n:]]


def _world(ctx_store=None):
    """clock / party HP / scene / encounter (player-visible facts only)."""
    out = {}
    try:
        import state as S, clock
        st = (ctx_store or S.Store()).load()
        g = (st.get("campaign") or {}).get("game") or {}
        if g.get("t") is not None:
            out["clock"] = clock.date_of(g["t"])["label"]
        enc = st.get("encounter")
        out["encounter"] = (f"ACTIVE encounter '{enc.get('name') or enc.get('id') or 'unnamed'}'" if enc and enc.get("active") is not False else "no active encounter")
        out["mode"] = g.get("mode")
        try:
            import party as P
            if P.gated():
                ps = P.load(create=False)
                if ps:
                    out["party_hp"] = P.hp_line(ps, enc)
        except Exception:
            pass
        sc = g.get("scene") or (g.get("director") or {}).get("scene")
        if isinstance(sc, (str, int)):
            out["scene"] = str(sc)
        elif isinstance(sc, dict):
            out["scene"] = str(sc.get("name") or sc.get("title") or sc.get("id") or "")
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def brief(n_chat=6, ctx_store=None):
    r = root_for(type("A", (), {"cmd": "resume-brief"})())
    flag = read_flag(r) if r else None
    last, src = (last_activity(r) if r else (None, ""))
    now = _now()
    gap = (now - last).total_seconds() if last else None
    L = ["RESUME BRIEF (DM ONLY - do not paste this block to the player)", ""]
    if flag and flag.get("pending"):
        L.append(banner(flag))
    elif gap is not None and gap >= threshold_hours() * 3600:
        L.append(f"SCENE REBUILD REQUIRED (away {fmt_gap(gap)} real time) [flag already acked or not yet raised]")
    else:
        L.append("No rebuild flagged" + (f" (last activity {fmt_gap(gap)} ago real time)" if gap is not None else " (no activity evidence)") + ". Normal short beats apply.")
    L += [f"Real-time basis: last activity {last.isoformat(timespec='seconds') if last else 'unknown'} ({src}); threshold {threshold_hours():g}h WALL-CLOCK (not game time).", "",
          "NARRATOR INSTRUCTIONS",
          "- Deliver ONE long-form scene rebuild, ~200-350 words: where we are, who is present, what just happened, the open threads, the tone. Then return to the usual 80-110 word short beats.",
          "- PLAYER-SAFE: the rebuild is read by the player. Use only the PLAYER-SAFE facts below. Never put DM-only secrets, hidden identities, sealed plans or A/B-test candidates in it.",
          "- Re-orient, do not re-narrate: no new events, no new rolls. End on the open question or the last prompt to the player.",
          "- After delivering it run: `resume-brief ack`.", ""]
    w = _world(ctx_store)
    L.append("PLAYER-SAFE FACTS")
    for k in ("clock", "scene", "encounter", "party_hp"):
        if w.get(k):
            L.append(f"- {k}: {w[k]}")
    try:                                                       # B6 (FB-107): who actually did what, from the combat log (opt-in; [] unless campaign_cfg resume_credit.enabled)
        import combat_credit
        L += combat_credit.section()
    except Exception:
        pass
    ents = _chat_entries(n_chat)
    L.append(f"- last {len(ents)} player-visible chat entries (oldest first):")
    for e in ents:
        L.append("  | " + e.replace("\n", "\n  | "))
    if not ents:
        L.append("  (none found)")
    L += ["", "DM-ONLY CONTEXT (for your orientation; the tone and threads may be hinted, secrets NOT stated)"]
    sd = root_for(type("A", (), {"cmd": "resume-brief"})())
    rs = _tail(os.path.join(sd, "_dm_only", "RESUME_STATE.md"), 3500) if sd else ""
    L.append("- RESUME_STATE.md tail:\n  | " + (rs.strip().replace("\n", "\n  | ") if rs else "(none)"))
    recaps = sorted(glob.glob(os.path.join(sd, "*", "recap.md")), key=os.path.getmtime) if sd else []
    L.append("- last recap" + (f" ({os.path.relpath(recaps[-1], sd)})" if recaps else "") + ":\n  | " + (_tail(recaps[-1], 1200).strip().replace("\n", "\n  | ") if recaps else "(none)"))
    return "\n".join(L), flag
