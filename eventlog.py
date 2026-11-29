#!/usr/bin/env python3.11
"""eventlog.py: the RUNNING LOG (BLUEPRINT_v2 section 3d): one append-only, hash-chained, compressible event log = source of truth.

Event line (compact keys): {"n": seq, "g": game_seconds, "k": KIND, "a": actor, "d": {...}, "h": hash8}  (+ "e": encounter, "dm": 1)
  h = sha256(prev_h + canonical_json(event without h))[:8]  -> tamper-evident chain across hot + warm files.
Dictionary encoding: strings used as actor ("a") and in the data keys DICT_KEYS (target t, move m, place p, creature c, encounter e, who w)
are stored once in a DICT event and referenced by integer afterwards (reader expands transparently).
State: every state-changing command also writes a STATE event holding a small JSON delta, so replay(log) rebuilds the exact state
without re-rolling a single die; SNAP events point at full snapshots so loading never replays from zero.
Tiers: HOT = current session jsonl; WARM = past sessions gz (rotate); COLD = snapshot + generated recap.
Everything is stdlib (json, gzip, hashlib).  The legacy audit_log.jsonl is untouched; its records are mirrored as events when attached.
"""
import gzip, hashlib, json, os, glob, copy, time
from datetime import datetime, timezone
import common, dice

KINDS = ["INPUT", "PARSE", "SITUATION", "OBSERVE", "ORIENT", "DECIDE", "ROLL", "CHECK", "ACT", "DMG", "HEAL", "COND", "MOVE", "MOOD", "TRIG",
         "CLOCK", "TIME", "WEATHER", "SCENE", "NPC", "DIRECTOR", "RULING", "FACT", "SNAP", "STATE", "DICT", "UNDO", "SESSION",
         "PLAN", "NARRATION", "TRANSCRIPT", "READ", "SAY", "SEARCH"]
DICT_KEYS = {"t", "m", "p", "c", "e", "w"}
SNAP_EVERY = 200

_STATE = {"hook_attached": False, "game_clock": None}


def events_dir():
    import scope
    d = os.path.join(os.path.dirname(scope.state_path()), "events")          # FB-33: follows the active campaign scope
    os.makedirs(d, exist_ok=True)
    return d


def _canon(o):
    return json.dumps(o, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _h(prev, ev):
    return hashlib.sha256((prev + _canon(ev)).encode("utf8")).hexdigest()[:8]


# ---------------------------------------------------------------- state deltas
def diff(a, b, path=()):
    """Delta ops turning a into b: ["s", path, value] set, ["x", path] delete, ["a", path, tail] list append."""
    ops = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in a:
            if k not in b:
                ops.append(["x", list(path) + [k]])
        for k, v in b.items():
            if k not in a:
                ops.append(["s", list(path) + [k], v])
            elif a[k] != v:
                ops += diff(a[k], v, path + (k,))
    elif isinstance(a, list) and isinstance(b, list) and len(b) > len(a) and b[:len(a)] == a:
        ops.append(["a", list(path), b[len(a):]])
    elif a != b:
        ops.append(["s", list(path), b])
    return ops


def apply_delta(state, ops):
    for op in ops:
        kind, path = op[0], op[1]
        if not path:
            state.clear()
            if kind == "s":
                state.update(copy.deepcopy(op[2]))
            continue
        cur = state
        for p in path[:-1]:
            cur = cur[p]
        last = path[-1]
        if kind == "s":
            cur[last] = copy.deepcopy(op[2])
        elif kind == "x":
            cur.pop(last, None)
        elif kind == "a":
            cur[last] = list(cur[last]) + copy.deepcopy(op[2])
    return state


def state_hash(state):
    return hashlib.sha256(_canon(state).encode("utf8")).hexdigest()[:12]


class EventLog:
    def __init__(self, root=None):
        self.root = root or events_dir()
        os.makedirs(os.path.join(self.root, "warm"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "snaps"), exist_ok=True)
        self.meta_path = os.path.join(self.root, "meta.json")
        self._dict = None
        self.encounter = None          # current encounter id (set by callers)
        self.dm_default = False

    # ------------------------------------------------------------ meta / files
    def meta(self):
        if os.path.exists(self.meta_path):
            return dice.read_json(self.meta_path)
        m = {"session": "S001", "n": 0, "prev": "GENESIS", "snap_n": 0, "started": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        common.atomic_write_json(self.meta_path, m)
        return m

    def _save_meta(self, m):
        common.atomic_write_json(self.meta_path, m)

    def hot_path(self, session=None):
        return os.path.join(self.root, f"{session or self.meta()['session']}.jsonl")

    def sessions(self):
        warm = sorted(os.path.basename(p)[:-9] for p in glob.glob(os.path.join(self.root, "warm", "*.jsonl.gz")))
        return warm + [self.meta()["session"]]

    # ------------------------------------------------------------ dictionary
    def _load_dict(self):
        if self._dict is None:
            fwd, rev = {}, {}
            for ev in self._raw_iter(self.meta()["session"]):
                if ev["k"] == "DICT":
                    fwd[ev["d"]["s"]] = ev["d"]["i"]; rev[ev["d"]["i"]] = ev["d"]["s"]
            self._dict = (fwd, rev)
        return self._dict

    def _enc(self, s):
        if not isinstance(s, str):
            return s
        fwd, rev = self._load_dict()
        if s in fwd:
            return fwd[s]
        i = len(fwd)
        fwd[s] = i; rev[i] = s
        self._write({"k": "DICT", "d": {"i": i, "s": s}}, raw=True)
        return i

    # ------------------------------------------------------------ writing
    def _write(self, ev, raw=False):
        m = self.meta()
        m["n"] += 1
        body = {"n": m["n"], "g": ev.get("g", self.game_seconds()), "k": ev["k"]}
        if ev["k"] != "DICT" and body["g"] > 0 and _STATE.get("day_anchor"):
            try:                                              # FB-62: every event carries its Campaign Day (world datetime is "g")
                body["cd"] = int(body["g"] // 86400) - int(_STATE["day_anchor"]()) + 1
            except Exception:
                pass
        if ev.get("a") is not None:
            body["a"] = ev["a"]
        if ev.get("d"):
            body["d"] = ev["d"]
        if ev.get("e") is not None:
            body["e"] = ev["e"]
        if ev.get("dm"):
            body["dm"] = 1
        body["h"] = _h(m["prev"], {k: v for k, v in body.items() if k != "h"})
        with open(self.hot_path(m["session"]), "a", encoding="utf8") as f:
            f.write(_canon(body) + "\n")
        m["prev"] = body["h"]
        self._save_meta(m)
        return body

    def set_encounter(self, name):
        """Persist the current encounter name in meta so every later event (from any CLI process) is tagged with it (v2.1 fix: per-encounter logs were empty)."""
        m = self.meta()
        if m.get("enc") != name:
            if name:
                m["enc"] = name
            else:
                m.pop("enc", None)
            self._save_meta(m)

    def game_seconds(self):
        fn = _STATE.get("game_clock")
        try:
            return int(fn()) if fn else 0
        except Exception:
            return 0

    def log(self, kind, actor=None, data=None, dm=False, encounter=None, g=None):
        if kind not in KINDS:
            raise ValueError(f"unknown event kind {kind}")
        d = {}
        for k, v in (data or {}).items():
            d[k] = self._enc(v) if k in DICT_KEYS else v
        ev = {"k": kind, "a": self._enc(actor) if actor else None, "d": d, "dm": 1 if (dm or self.dm_default) else 0}
        enc = encounter if encounter is not None else (self.encounter or self.meta().get("enc"))
        if enc:
            ev["e"] = self._enc(enc)
        if g is not None:
            ev["g"] = g
        body = self._write(ev)
        if body["n"] % SNAP_EVERY == 0 and False:
            pass
        return body

    # ------------------------------------------------------------ reading
    def _raw_iter(self, session):
        p = self.hot_path(session)
        if os.path.exists(p):
            with open(p, encoding="utf8") as f:
                for line in f:
                    if line.strip():
                        yield json.loads(line)
            return
        gz = os.path.join(self.root, "warm", f"{session}.jsonl.gz")
        if os.path.exists(gz):
            with gzip.open(gz, "rt", encoding="utf8") as f:
                for line in f:
                    if line.strip():
                        yield json.loads(line)

    def _decode(self, ev, rev):
        out = dict(ev)
        if "a" in out and isinstance(out["a"], int):
            out["a"] = rev.get(out["a"], out["a"])
        if "e" in out and isinstance(out["e"], int):
            out["e"] = rev.get(out["e"], out["e"])
        if "d" in out:
            out["d"] = {k: (rev.get(v, v) if k in DICT_KEYS and isinstance(v, int) else v) for k, v in out["d"].items()}
        return out

    def events(self, session=None, include_dict=False):
        sessions = [session] if session else self.sessions()
        for s in sessions:
            rev = {}
            for ev in self._raw_iter(s):
                if ev["k"] == "DICT":
                    rev[ev["d"]["i"]] = ev["d"]["s"]
                    if not include_dict:
                        continue
                yield self._decode(ev, rev)

    def query(self, actor=None, kind=None, encounter=None, since=None, until=None, text=None, narrator=False, last=None, session=None):
        kinds = {k.upper() for k in kind.split(",")} if isinstance(kind, str) else (set(kind) if kind else None)
        out = []
        for ev in self.events(session=session):
            if actor and ev.get("a") != actor and actor not in json.dumps(ev.get("d", {})):
                continue
            if kinds and ev["k"] not in kinds:
                continue
            if encounter and ev.get("e") != encounter:
                continue
            if since is not None and ev["n"] < since:
                continue
            if until is not None and ev["n"] > until:
                continue
            if narrator and ev.get("dm"):
                continue
            if text and text.lower() not in json.dumps(ev, ensure_ascii=False).lower():
                continue
            out.append(ev)
        return out[-last:] if last else out

    def tail(self, n=20, narrator=False):
        return self.query(last=n, narrator=narrator)

    # ------------------------------------------------------------ verify
    def verify(self):
        prev, n = "GENESIS", 0
        for s in self.sessions():
            for ev in self._raw_iter(s):
                h = ev.get("h")
                body = {k: v for k, v in ev.items() if k != "h"}
                if _h(prev, body) != h:
                    return False, f"hash mismatch at event {ev.get('n')} (session {s})"
                if ev["n"] != n + 1:
                    return False, f"sequence gap at event {ev.get('n')} (expected {n + 1})"
                prev, n = h, n + 1
        m = self.meta()
        if prev != m["prev"] or n != m["n"]:
            return False, "log head does not match meta (truncated or appended outside the engine)"
        return True, f"{n} events OK across {len(self.sessions())} session file(s)"

    # ------------------------------------------------------------ state: delta, snapshot, replay, undo
    def record_state(self, before, after, label="", actor=None):
        ops = diff(before, after)
        if not ops:
            return None
        m = self.meta()
        if not m.get("genesis"):
            ops = [["s", [], before]] + ops          # the first delta carries the genesis state, so replay never depends on 'now'
            m["genesis"] = True; self._save_meta(m)
        body = self.log("STATE", actor=actor, data={"cmd": label, "ops": ops})
        m = self.meta()
        if m["n"] - m.get("snap_n", 0) >= SNAP_EVERY:
            self.snapshot(after)
        return body

    def snapshot(self, state, label="auto"):
        m = self.meta()
        path = os.path.join(self.root, "snaps", f"{m['session']}-{m['n'] + 1:08d}.json")
        common.atomic_write_json(path, state)
        body = self.log("SNAP", data={"file": os.path.basename(path), "sh": state_hash(state), "label": label})
        m = self.meta(); m["snap_n"] = body["n"]; self._save_meta(m)
        return body

    def _snap_events(self):
        return [e for e in self.events() if e["k"] == "SNAP"]

    def replay(self, upto=None, from_snapshot=True):
        """Rebuild state by applying STATE deltas (never re-rolling).  upto = last event number to include."""
        import state as S
        st = S.new_state()
        start = 0
        if from_snapshot:
            for e in self._snap_events():
                if upto is None or e["n"] <= upto:
                    p = os.path.join(self.root, "snaps", e["d"]["file"])
                    if os.path.exists(p):
                        st, start = dice.read_json(p), e["n"]
        undone = set()
        evs = list(self.events())
        for e in evs:
            if e["k"] == "UNDO":
                undone.add(e["d"]["n"])
        for e in evs:
            if e["n"] <= start or (upto is not None and e["n"] > upto):
                continue
            if e["k"] == "STATE" and e["n"] not in undone:
                apply_delta(st, e["d"]["ops"])
        return st

    def last_state_event(self):
        undone = {e["d"]["n"] for e in self.events() if e["k"] == "UNDO"}
        cand = [e for e in self.events() if e["k"] == "STATE" and e["n"] not in undone]
        return cand[-1] if cand else None

    def undo(self):
        """Roll back the most recent STATE event (log keeps it; an UNDO event marks it). Returns the rebuilt state."""
        last = self.last_state_event()
        if not last:
            return None
        self.log("UNDO", data={"n": last["n"], "cmd": last["d"].get("cmd")})
        return self.replay(from_snapshot=False)

    # ------------------------------------------------------------ tiers
    def rotate(self, new_session=None):
        """HOT -> WARM: gzip the current session, start a new one.  Writes a recap next to it (COLD summary)."""
        m = self.meta()
        hot = self.hot_path()
        if not os.path.exists(hot):
            return None
        gz = os.path.join(self.root, "warm", f"{m['session']}.jsonl.gz")
        with open(hot, "rb") as f, gzip.open(gz, "wb", compresslevel=9) as g:
            g.write(f.read())
        recap = self.recap(m["session"])
        with open(os.path.join(self.root, "warm", f"{m['session']}.recap.md"), "w", encoding="utf8") as f:
            f.write(recap)
        os.remove(hot)
        num = int(m["session"][1:]) + 1
        m["session"] = new_session or f"S{num:03d}"
        self._save_meta(m)
        self._dict = None
        self.log("SESSION", data={"started": m["session"]})
        return gz

    def sizes(self, session=None):
        s = session or self.meta()["session"]
        p = self.hot_path(s)
        raw = os.path.getsize(p) if os.path.exists(p) else 0
        with open(p, "rb") as f:
            gz = len(gzip.compress(f.read(), 9)) if raw else 0
        return {"raw": raw, "gzip": gz, "ratio": (raw / gz) if gz else None}

    # ------------------------------------------------------------ derived views
    def recap(self, session=None, narrator=True):
        evs = [e for e in self.events(session=session)]
        kinds = {}
        for e in evs:
            kinds[e["k"]] = kinds.get(e["k"], 0) + 1
        _title = f"# Session recap {session or self.meta()['session']}"
        try:                                     # FB-170: name the campaign by its two-word codename
            import scope
            _cn = scope.codename()
            if _cn:
                _title += f" — {_cn}"
        except Exception:
            pass
        lines = [_title, "", f"{len(evs)} events: " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())), ""]
        for e in evs:
            if narrator and e.get("dm"):
                continue
            if e["k"] in ("FACT", "SCENE", "TIME", "WEATHER", "NPC", "DIRECTOR", "RULING", "CLOCK"):
                lines.append(f"- [{e['n']}] {e['k']} {e.get('a') or ''} {json.dumps(e.get('d', {}), ensure_ascii=False)[:200]}")
        return "\n".join(lines) + "\n"

    def actor_history(self, actor, narrator=False):
        return self.query(actor=actor, narrator=narrator)

    def encounter_ids(self):
        return sorted({e["e"] for e in self.events() if e.get("e")})

    def encounter_summary(self, enc_id, narrator=False, evs=None):
        evs = evs if evs is not None else self.query(encounter=enc_id, narrator=narrator)
        dmg, rolls, fled, mood_sh, facts = {}, 0, [], [], 0
        rounds = 0
        for e in evs:
            d = e.get("d", {})
            if e["k"] == "ROLL":
                rolls += 1
            if e["k"] == "DMG":
                dmg[d.get("t")] = dmg.get(d.get("t"), 0) + d.get("amt", 0)
            if e["k"] == "MOOD" and d.get("to"):
                mood_sh.append(f"{e.get('a')}: {d.get('from')} -> {d.get('to')} ({d.get('trigger')})")
            if e["k"] == "FACT":
                facts += 1
                if d.get("type") == "FLED":
                    fled.append(d.get("who"))
                rounds = max(rounds, d.get("round", 0) or 0)
        md = [f"# Encounter {enc_id}", "", f"- events: {len(evs)}  rolls: {rolls}  facts handed to narrator: {facts}", f"- damage taken: {dmg or 'none'}",
              f"- fled: {fled or 'none'}"]
        if mood_sh:
            md += ["- mood shifts:"] + [f"  - {x}" for x in mood_sh]
        md += ["", "## Timeline"]
        for e in evs:
            if e["k"] in ("ROLL", "DICT", "STATE", "SNAP"):
                continue
            md.append(f"- [{e['n']}] {e['k']} {e.get('a') or ''} {json.dumps(e.get('d', {}), ensure_ascii=False)[:160]}")
        return "\n".join(md) + "\n"

    def export_encounter(self, enc_id, session_label=None):
        sess = session_label or self.meta()["session"]
        import scope
        d = scope.logs_dir(sess)                         # FB-45
        os.makedirs(d, exist_ok=True)
        evs = self.query(encounter=enc_id)
        if not evs:     # legacy / untagged logs: the window since the previous encounter_end marker
            allev = list(self.events())
            cut = 0
            for i, e in enumerate(allev):
                if e["k"] == "SCENE" and (e.get("d") or {}).get("encounter_end") not in (None, enc_id) :
                    cut = i + 1
            end = max([i for i, e in enumerate(allev) if e["k"] == "SCENE" and (e.get("d") or {}).get("encounter_end") == enc_id] or [len(allev) - 1])
            evs = [e for e in allev[cut:end + 1] if e["k"] not in ("DICT",)]
        jp = os.path.join(d, f"{common.slug(enc_id)}.jsonl")
        with open(jp, "w", encoding="utf8") as f:
            for e in evs:
                f.write(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n")
        mp = os.path.join(d, f"{common.slug(enc_id)}.md")
        with open(mp, "w", encoding="utf8") as f:
            f.write(self.encounter_summary(enc_id, evs=evs))
        return jp, mp


# ---------------------------------------------------------------- audit-log mirroring (keeps dice.AuditLog compatible)
MIRROR = {"roll": "ROLL", "draw": "ROLL", "mood": "MOOD", "ai": "DECIDE", "override": "RULING", "undo": "UNDO"}


def attach(log=None):
    """Mirror every legacy audit record into the event log (rolls stay the single source; events reference audit seq as 'q')."""
    elog = log or EventLog()

    def hook(rec):
        k = MIRROR.get(rec.get("kind"))
        if not k or k == "UNDO":
            return
        d = {"q": rec["seq"]}
        for src, dst in (("expr", "x"), ("total", "r"), ("context", "c_"), ("picked", "pk"), ("event", "ev"), ("band", "b"), ("reasoning", "why"), ("changes", "chg")):
            if src in rec:
                d[dst] = rec[src]
        if rec.get("kind") == "roll":
            d["dice"] = rec.get("dice"); d["src"] = rec.get("source")
        d.pop("c_", None) if False else None
        elog.log(k, actor=rec.get("who"), data=d, dm=rec.get("kind") in ("ai", "mood"))
    dice.EVENT_HOOK = hook
    _STATE["hook_attached"] = True
    _STATE["log"] = elog                      # FB-76: modules that have no Session (rules.py combat clock) can log TIME events through current()
    return elog


def detach():
    dice.EVENT_HOOK = None
    _STATE["hook_attached"] = False
    _STATE["log"] = None


def current():
    """The EventLog attached by the running command (cli.main / Session), or None."""
    return _STATE.get("log")


def set_game_clock(fn):
    _STATE["game_clock"] = fn


def set_day_anchor(fn):
    """FB-62: fn() -> day_index of Campaign Day 1 (events then carry "cd")."""
    _STATE["day_anchor"] = fn
