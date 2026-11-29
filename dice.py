#!/usr/bin/env python3.11
"""dice.py: dice-expression parser, CSPRNG roller, append-only hash-chained audit log.

The narrator (Claude) never produces a random number. Every random outcome comes from here.

Expression grammar (case-insensitive, spaces ignored):
    expr   := term (('+'|'-') term)*
    term   := INT | NdM mods*  |  dM mods*
    mods   := kh[N] | kl[N]   keep highest / lowest N (default 1)
              dh[N] | dl[N]   drop highest / lowest N (default 1)
              r[N]            reroll dice showing <= N, repeatedly (r1 = "reroll 1s")
              ro[N]           reroll dice showing <= N, ONCE
              m[N]            minimum die face N (2024 Great Weapon Fighting is "treat 1-2 as 3": m3)
              !               explode on max (capped at 20 extra dice)
    Keywords: trailing 'adv'/'dis' on a bare d20 term: "d20+5 adv" == "2d20kh1+5".
Crit doubling is a roll() flag: it doubles the NUMBER OF DICE of every term, never the flat bonuses.

Examples: "1d20+5", "2d6+3", "4d6dl1", "2d20kh1+7", "d20+5 adv", "3d8r1", "2d6m3+4".
"""
import json, os, re, secrets, random, time, hashlib, threading
from datetime import datetime, timezone

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
EVENT_HOOK = None   # set by eventlog.attach(): mirrors audit records into the running event log
MAX_DICE = 200
MAX_SIDES = 1000


LIVE_DATA_DIR = os.path.join(ENGINE_DIR, "data")
_THROWAWAY = []


def engine_home():
    """A8: the base for logs and indexes that older modules computed as `DND_ENGINE_HOME or engine/`. In test mode with no home it is the SAME throwaway dir as data_dir(), never the live engine tree."""
    d = os.environ.get("DND_ENGINE_HOME")
    if d:
        return d
    if test_mode():
        return data_dir()
    return ENGINE_DIR


def test_mode():
    """FB-49: True when this process is a test run / proof run / self-test (env DND_ENGINE_TEST, DND_PROOF_MODE, DND_IN_SELFTEST, or launched by unittest / pytest)."""
    if any(os.environ.get(k) for k in ("DND_ENGINE_TEST", "DND_PROOF_MODE", "DND_IN_SELFTEST")):
        return True
    import sys as _s
    a = " ".join(_s.argv[:2])
    if "unittest" in a or "pytest" in a or "pytest" in _s.modules:
        return True
    return os.path.basename(_s.argv[0] if _s.argv else "").startswith("test_")      # A8: `python3 tests/test_x.py` run directly


def data_dir():
    """RUNTIME data root.  FB-49 GUARD: a test/proof process with no DND_ENGINE_HOME gets a THROWAWAY temp dir, never the live data/ (that is how a bare
    `unittest` run advanced the live campaign clock 38 days and deserted the crew).  Explicitly pointing a test at the live dir is refused."""
    d = os.environ.get("DND_ENGINE_HOME")
    if test_mode():
        if not d:
            if not _THROWAWAY:
                import tempfile
                _THROWAWAY.append(tempfile.mkdtemp(prefix="dnd_guard_"))
            d = _THROWAWAY[0]
        elif os.path.realpath(d) == os.path.realpath(LIVE_DATA_DIR):
            raise RuntimeError("FB-49 guard: test/proof mode refuses to use the LIVE data dir " + LIVE_DATA_DIR)
    d = d or LIVE_DATA_DIR
    os.makedirs(d, exist_ok=True)
    return d


def read_json(path):
    with open(path, encoding="utf8") as fh:
        return json.load(fh)


def write_json(path, obj):
    with open(path, "w", encoding="utf8") as fh:
        json.dump(obj, fh, indent=1, ensure_ascii=False)


class DiceError(ValueError):
    pass


_TERM_RE = re.compile(r"([+-]?)(\d*)(?:d(\d+)((?:kh\d*|kl\d*|dh\d*|dl\d*|ro\d+|r\d+|m\d+|!)*))?", re.I)
_MOD_RE = re.compile(r"(kh|kl|dh|dl|ro|r|m|!)(\d*)", re.I)


def parse(expr):
    """Parse an expression into a list of terms. Returns (terms, adv) where adv in {None,'adv','dis'}."""
    s = expr.lower().replace(" ", "").replace("d%", "d100")      # percentile alias: d% / 1d% == 1d100
    adv = None
    for kw, val in (("adv", "adv"), ("dis", "dis")):
        if s.endswith(kw):
            adv, s = val, s[: -len(kw)]
            break
    if not s:
        raise DiceError(f"empty expression: {expr!r}")
    terms, pos = [], 0
    if s[0] not in "+-":
        s = "+" + s
    while pos < len(s):
        m = _TERM_RE.match(s, pos)
        if not m or m.end() == pos:
            raise DiceError(f"cannot parse {expr!r} at {s[pos:]!r}")
        sign = -1 if m.group(1) == "-" else 1
        num, sides, mods = m.group(2), m.group(3), m.group(4) or ""
        if sides is None:
            if not num:
                raise DiceError(f"cannot parse {expr!r} at {s[pos:]!r}")
            terms.append({"kind": "const", "sign": sign, "value": int(num)})
        else:
            n = int(num) if num else 1
            sd = int(sides)
            if n < 1 or n > MAX_DICE or sd < 1 or sd > MAX_SIDES:
                raise DiceError(f"dice out of range in {expr!r}")
            t = {"kind": "dice", "sign": sign, "n": n, "sides": sd, "keep": None, "drop": None,
                 "reroll": None, "reroll_once": None, "min": None, "explode": False}
            for mm in _MOD_RE.finditer(mods):
                k, v = mm.group(1), mm.group(2)
                if k in ("kh", "kl"):
                    t["keep"] = (k, int(v or 1))
                elif k in ("dh", "dl"):
                    t["drop"] = (k, int(v or 1))
                elif k == "r":
                    t["reroll"] = int(v or 1)
                elif k == "ro":
                    t["reroll_once"] = int(v or 1)
                elif k == "m":
                    t["min"] = int(v or 1)
                elif k == "!":
                    t["explode"] = True
            terms.append(t)
        pos = m.end()
    if adv:
        d20 = [t for t in terms if t["kind"] == "dice" and t["sides"] == 20 and t["n"] == 1 and t["sign"] == 1]
        if not d20:
            raise DiceError("adv/dis needs a single d20 term")
        d20[0]["n"], d20[0]["keep"] = 2, ("kh" if adv == "adv" else "kl", 1)
    return terms, adv


def expr_str(terms):
    out = []
    for t in terms:
        sg = "-" if t["sign"] < 0 else "+"
        if t["kind"] == "const":
            out.append(f"{sg}{t['value']}")
        else:
            s = f"{t['n']}d{t['sides']}"
            if t["keep"]: s += f"{t['keep'][0]}{t['keep'][1]}"
            if t["drop"]: s += f"{t['drop'][0]}{t['drop'][1]}"
            if t["reroll"] is not None: s += f"r{t['reroll']}"
            if t["reroll_once"] is not None: s += f"ro{t['reroll_once']}"
            if t["min"] is not None: s += f"m{t['min']}"
            if t["explode"]: s += "!"
            out.append(sg + s)
    r = "".join(out)
    return r[1:] if r.startswith("+") else r


def bounds(terms, crit=False):
    """(min, max) possible totals; used to validate player-typed rolls."""
    lo = hi = 0
    for t in terms:
        if t["kind"] == "const":
            v = t["sign"] * t["value"]; lo += v; hi += v; continue
        n = t["n"] * (2 if crit else 1)
        kept = n
        if t["keep"]: kept = min(n, t["keep"][1])
        if t["drop"]: kept = max(0, n - t["drop"][1])
        mn = t["min"] or 1
        a, b = kept * mn, kept * t["sides"]
        if t["sign"] < 0: a, b = -b, -a
        lo += a; hi += b
    return lo, hi


class AuditLog:
    """Append-only JSONL, hash-chained so tampering/gaps are detectable (`verify()`)."""

    def __init__(self, path=None):
        self.path = path
        self._lock = threading.Lock()

    def _path(self):
        return self.path or os.path.join(data_dir(), "audit_log.jsonl")

    def _last_hash(self):
        p = self._path()
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            return "GENESIS", 0
        with open(p, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 8192))
            lines = f.read().decode("utf8", "ignore").strip().split("\n")
        last = json.loads(lines[-1])
        return last["hash"], last["seq"]

    def append(self, entry):
        with self._lock:
            prev, seq = self._last_hash()
            rec = {"seq": seq + 1, "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **entry, "prev": prev}
            rec["hash"] = hashlib.sha256(json.dumps(rec, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
            with open(self._path(), "a", encoding="utf8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            hook = globals().get("EVENT_HOOK")
            if hook:
                try:
                    hook(rec)
                except Exception:
                    pass
            return rec

    def read(self, last=None, kind=None):
        p = self._path()
        if not os.path.exists(p):
            return []
        with open(p, encoding="utf8") as fh:
            recs = [json.loads(l) for l in fh if l.strip()]
        if kind:
            recs = [r for r in recs if r.get("kind") == kind]
        return recs[-last:] if last else recs

    def verify(self):
        prev, n = "GENESIS", 0
        for r in self.read():
            h = r.pop("hash")
            if r["prev"] != prev:
                return False, f"chain break at seq {r['seq']}"
            if hashlib.sha256(json.dumps(r, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16] != h:
                return False, f"hash mismatch at seq {r['seq']}"
            prev, n = h, n + 1
        return True, f"{n} records OK"


class Roller:
    """All randomness flows through one Roller. seed=None -> OS CSPRNG (secrets). seed=int -> reproducible
    (tests/replays only; every log entry records rng='seeded')."""

    def __init__(self, seed=None, log=None, log_enabled=True):
        self.seed = seed
        self._rng = random.Random(seed) if seed is not None else secrets.SystemRandom()
        self.log = log if log is not None else AuditLog()
        self.log_enabled = log_enabled
        self.rng_kind = "seeded" if seed is not None else "os-csprng"
        self.mode_of = None      # FB-27: callable(who) -> 'player' | 'engine' | None, set by rules.Rules; 'engine' = NO-DICE MODE for that character

    def _engine_pc(self, who):
        try:
            return bool(self.mode_of) and self.mode_of(who) == "engine"
        except Exception:
            return False

    # -- primitives ---------------------------------------------------
    def die(self, sides):
        return self._rng.randint(1, sides)

    def uniform(self):
        """float in [0,1) for weighted draws; always logged by caller via draw()."""
        return self._rng.random()

    def _roll_term(self, t, crit):
        n = t["n"] * (2 if crit else 1)
        sides = t["sides"]
        faces = []
        extra = 0
        for _ in range(n):
            v = self.die(sides)
            hist = [v]
            if t["reroll"] is not None and t["reroll"] < sides:
                while v <= t["reroll"]:
                    v = self.die(sides); hist.append(v)
            elif t["reroll_once"] is not None and v <= t["reroll_once"] and t["reroll_once"] < sides:
                v = self.die(sides); hist.append(v)
            if t["min"] is not None and v < t["min"]:
                v = t["min"]
            faces.append({"v": v, "hist": hist if len(hist) > 1 else None})
            while t["explode"] and v == sides and extra < 20 and sides > 1:
                v = self.die(sides); extra += 1
                faces.append({"v": v, "hist": None, "exploded": True})
        vals = [f["v"] for f in faces]
        keep_idx = list(range(len(vals)))
        order = sorted(keep_idx, key=lambda i: vals[i])
        if t["keep"]:
            k = min(len(vals), t["keep"][1])
            keep = set(order[-k:] if t["keep"][0] == "kh" else order[:k])
            keep_idx = [i for i in keep_idx if i in keep]
        if t["drop"]:
            d = min(len(vals), t["drop"][1])
            drop = set(order[-d:] if t["drop"][0] == "dh" else order[:d])
            keep_idx = [i for i in keep_idx if i not in drop]
        for i, f in enumerate(faces):
            f["kept"] = i in keep_idx
        subtotal = sum(vals[i] for i in keep_idx)
        return faces, subtotal

    def roll(self, expr, who="?", context="", crit=False, adv=None, log=True, extra=None):
        """Roll an expression. adv/dis may be passed as a flag (applies to the first single d20)."""
        if self._engine_pc(who):                                # FB-27: NO-DICE MODE tag on every engine roll made for this PC
            extra = {**(extra or {}), "roll_source": "engine", "dice_mode": "engine"}
        terms, kw = parse(expr)
        a = adv or kw
        if adv and not kw:
            d20 = [t for t in terms if t["kind"] == "dice" and t["sides"] == 20 and t["n"] == 1 and t["sign"] == 1]
            if d20:
                d20[0]["n"], d20[0]["keep"] = 2, ("kh" if adv == "adv" else "kl", 1)
        total, detail = 0, []
        for t in terms:
            if t["kind"] == "const":
                total += t["sign"] * t["value"]
                detail.append({"const": t["sign"] * t["value"]})
            else:
                faces, sub = self._roll_term(t, crit and t["sides"] != 20)
                total += t["sign"] * sub
                detail.append({"dice": f"{t['n']}d{t['sides']}", "sign": t["sign"], "faces": faces, "subtotal": sub})
        res = {"expr": expr_str(terms), "total": total, "detail": detail, "source": "engine", "crit": bool(crit),
               "adv": a, "rng": self.rng_kind}
        first = next((d for d in detail if "dice" in d and d["dice"].endswith("d20")), None)
        if first:
            kept = [f["v"] for f in first["faces"] if f["kept"]]
            res["natural"] = kept[0] if len(kept) == 1 else None
            res["d20_all"] = [f["v"] for f in first["faces"]]
        if log and self.log_enabled:
            rec = self.log.append({"kind": "roll", "who": who, "context": context, "expr": res["expr"], "source": "engine",
                                   "rng": self.rng_kind, "adv": a, "crit": bool(crit),
                                   "dice": [[f["v"] for f in d["faces"]] for d in detail if "dice" in d],
                                   "kept": [[f["v"] for f in d["faces"] if f["kept"]] for d in detail if "dice" in d],
                                   "total": total, **(extra or {})})
            res["log_seq"] = rec["seq"]
        return res

    def d20(self, mod=0, adv=None, who="?", context="", log=True):
        e = f"d20{mod:+d}" if mod else "d20"
        return self.roll(e, who=who, context=context, adv=adv, log=log)

    def player_roll(self, expr, values, who="?", context="", crit=False, adv=None, force_player=False):
        """The player rolled physical dice. `values` = the faces they report (flat list, in term order),
        or a single int meaning the final TOTAL (then source=player-total, no per-die detail).
        Validated against the expression's bounds. Logged with source=player.
        FB-27: when `who` is in NO-DICE MODE (mode 'engine') the supplied faces are IGNORED and the CSPRNG rolls the same expression
        (same adv/crit/reroll/min mods), logged source=engine with roll_source/dice_mode tags and player_dice_ignored=True."""
        if self._engine_pc(who) and not force_player:                 # FB-151: force_player = the player really rolled this die; honour it
            res = self.roll(expr, who=who, context=context, crit=crit, adv=adv, extra={"player_dice_ignored": True})
            res["roll_source"], res["player_dice_ignored"] = "engine", True
            return res
        terms, kw = parse(expr)
        a = adv or kw
        if adv and not kw:
            d20 = [t for t in terms if t["kind"] == "dice" and t["sides"] == 20 and t["n"] == 1 and t["sign"] == 1]
            if d20:
                d20[0]["n"], d20[0]["keep"] = 2, ("kh" if adv == "adv" else "kl", 1)
        vals = [values] if isinstance(values, int) else list(values)
        if isinstance(values, int):
            lo, hi = bounds(terms, crit)
            if not lo <= values <= hi:
                raise DiceError(f"total {values} impossible for {expr_str(terms)} (range {lo}..{hi})")
            res = {"expr": expr_str(terms), "total": values, "source": "player-total", "detail": None, "adv": a, "crit": crit}
            dice = None
        else:
            total, i, detail = 0, 0, []
            for t in terms:
                if t["kind"] == "const":
                    total += t["sign"] * t["value"]; detail.append({"const": t["sign"] * t["value"]}); continue
                n = t["n"] * (2 if crit and t["sides"] != 20 else 1)
                chunk = vals[i:i + n]
                if t["sides"] == 10:
                    chunk = [10 if v == 0 else v for v in chunk]       # a physical d10 shows "0" for 10
                if len(chunk) != n:
                    raise DiceError(f"{expr_str(terms)} needs {n} die value(s) for {t['n']}d{t['sides']}; got {len(chunk)}")
                if any(not 1 <= v <= t["sides"] for v in chunk):
                    raise DiceError(f"die value out of range 1..{t['sides']}: {chunk}")
                if t["min"]:
                    chunk = [max(v, t["min"]) for v in chunk]
                order = sorted(range(n), key=lambda k: chunk[k])
                keep = set(range(n))
                if t["keep"]:
                    k = min(n, t["keep"][1]); keep = set(order[-k:] if t["keep"][0] == "kh" else order[:k])
                if t["drop"]:
                    d = min(n, t["drop"][1]); keep -= set(order[-d:] if t["drop"][0] == "dh" else order[:d])
                sub = sum(chunk[k] for k in keep)
                total += t["sign"] * sub
                detail.append({"dice": f"{t['n']}d{t['sides']}", "sign": t["sign"], "subtotal": sub,
                               "faces": [{"v": chunk[k], "kept": k in keep} for k in range(n)]})
                i += n
            if i != len(vals):
                raise DiceError(f"{len(vals) - i} extra die value(s) supplied")
            res = {"expr": expr_str(terms), "total": total, "source": "player", "detail": detail, "adv": a, "crit": crit}
            first = next((d for d in detail if "dice" in d and d["dice"].endswith("d20")), None)
            if first:
                kept = [f["v"] for f in first["faces"] if f["kept"]]
                res["natural"] = kept[0] if len(kept) == 1 else None
                res["d20_all"] = [f["v"] for f in first["faces"]]
            dice = [[f["v"] for f in d["faces"]] for d in detail if "dice" in d]
        if self.log_enabled:
            rec = self.log.append({"kind": "roll", "who": who, "context": context, "expr": res["expr"], "source": res["source"],
                                   "rng": "physical", "adv": a, "crit": crit, "dice": dice, "total": res["total"]})
            res["log_seq"] = rec["seq"]
        return res

    def percentile_pair(self, tens, ones, who="?", context=""):
        """Two physical dice: a d00 (faces 00,10,...,90) and a d10 (faces 0-9, a physical "0" means 0). 00 + 0 = 100. Logged source=player."""
        if self._engine_pc(who):
            res = self.roll("1d100", who=who, context=context or "percentile", extra={"player_dice_ignored": True})
            res["expr"], res["roll_source"], res["player_dice_ignored"] = "d%", "engine", True
            return res
        tens, ones = int(tens), int(ones)
        if tens not in range(0, 100, 10):
            raise DiceError(f"tens die must show 00,10,...,90; got {tens}")
        if ones not in range(0, 10):
            raise DiceError(f"ones die must show 0-9; got {ones}")
        total = tens + ones or 100
        res = {"expr": "d%", "total": total, "source": "player", "detail": [{"dice": "1d100", "sign": 1, "subtotal": total, "faces": [{"v": total, "kept": True}]}], "adv": None, "crit": False,
               "natural": None, "pair": [tens, ones]}
        if self.log_enabled:
            rec = self.log.append({"kind": "roll", "who": who, "context": context, "expr": "d%", "source": "player", "rng": "physical", "adv": None, "crit": False,
                                   "dice": [[tens, ones]], "total": total})
            res["log_seq"] = rec["seq"]
        return res

    def draw(self, weights, who="?", context=""):
        """Weighted draw from {label: weight}. Logged with the full table so the choice is auditable.
        Uses one uniform number; returns (label, roll_value, total_weight)."""
        items = [(k, float(w)) for k, w in weights.items() if w > 0]
        if not items:
            raise DiceError("weighted draw with no positive weights")
        tot = sum(w for _, w in items)
        x = self.uniform() * tot
        acc, pick = 0.0, items[-1][0]
        for k, w in items:
            acc += w
            if x < acc:
                pick = k; break
        if self.log_enabled:
            self.log.append({"kind": "draw", "who": who, "context": context, "table": {k: w for k, w in items},
                             "x": round(x, 4), "of": tot, "picked": pick, "source": "engine", "rng": self.rng_kind})
        return pick, x, tot


def average(expr):
    terms, _ = parse(expr)
    return sum(t["sign"] * (t["value"] if t["kind"] == "const" else t["n"] * (t["sides"] + 1) / 2) for t in terms)


if __name__ == "__main__":
    import sys
    r = Roller()
    print(json.dumps(r.roll(" ".join(sys.argv[1:]) or "d20", who="cli"), indent=1))
