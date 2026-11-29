#!/usr/bin/env python3.11
"""canon.py: FB-61 CANON REGISTRY, the locked directory of names and systems for a campaign (DM-only full copy + player-safe export).

WHY (the DM, 2026-11-03, dm_loop 000t): names drift (crew names, ship names, races, roles; NPCs promoted to companions).  One registry says what each
proper name IS: id, canonical name, kind, race, gender/pronouns, role, status, aliases, provisional flag, locked flag, who/when/why history.
Voice dictation mangles fantasy names, so every entry also carries transcription variants and a fuzzy matcher (`resolve`).  A low-confidence
match is always flagged for confirmation and NEVER applied silently.

FILES (per campaign scope, under <data>/world/campaigns/<scope>/):
  _dm_only/canon_registry.json     full registry (DM only)
  _dm_only/canon_changelog.jsonl   append-only change log (every add/rename/alias/set/lock/unlock)
  chat_logs/PLAYER_CANON.md        player-safe export (player_known entries only; no DM names, secrets or notes)
  Backups: <file>.bak-YYYYMMDD-canon (first write of the day).

CLI (also `cli.py canon ...`):
  canon list [--kind K] [--status S] [--all]       canon show <id|name>        canon variants <id>
  canon add <id> "<Name>" --kind K [--race --gender --pronouns --role --status --provisional --player-known --by --reason]
  canon rename <id> "<New Name>" --by owner --reason "..."   (a LOCKED entry needs --by owner AND --reason)
  canon alias <id> "<text>" [--type heard|nickname|short|title|old_name|pronunciation] [--remove]
  canon set <id> <field> <value...>                (identity fields of a locked entry need --by owner --reason)
  canon lock <id> | unlock <id> --by owner --reason "..."
  canon check            engine files agree with the registry? (warn only, never blocks; runs on activate and close-out)
  canon audit [--write]  proper names in the campaign files that the registry does not know
  canon export           write PLAYER_CANON.md
  canon resolve "<text>" best match + confidence for names in dictated text (low confidence => needs_confirmation)
"""
import json, os, re, time, unicodedata

SCOPE_DEFAULT = None          # Phase 1 (FB-92): the silent fallback to the primary scope is gone; no active scope = error (see default_scope)
ENGINE = os.path.dirname(os.path.abspath(__file__))
REG_NAME, LOG_NAME, PLAYER_NAME = "canon_registry.json", "canon_changelog.jsonl", "PLAYER_CANON.md"
IDENTITY_FIELDS = ("name", "race", "gender", "pronouns", "role", "kind", "class")
EDITABLE = IDENTITY_FIELDS + ("status", "state", "provisional", "player_known", "race_told", "player_name", "dm_name", "pronunciation", "notes", "dm_notes",
                              "first_seen", "source", "owner", "affiliation", "player_note", "never")
KINDS = ("person", "creature", "deity", "ship", "boat", "faction", "place", "item", "title", "story")   # 20261104-lore: "deity" added (existing entries stay valid)
STATUSES = ("pc", "playable_companion", "companion_candidate", "crew", "npc", "offcampaign", "ship", "place", "faction", "item", "title", "story", "creature")
ALIAS_TYPES = ("nickname", "short", "title", "old_name", "heard", "pronunciation", "dm")
PRONOUNS = {"male": "he/him", "female": "she/her", "nonbinary": "they/them"}


class CanonError(Exception):
    pass


# ----------------------------------------------------------------------------------------------------------------- paths and IO
def _scope():
    import scope
    return scope


def default_scope():
    try:
        a = _scope().active()
    except Exception:
        a = None
    if not a:
        raise CanonError("canon needs an active campaign scope and none is active: run `activate <campaign>` (or `campaign open <id>`), or pass --scope")
    return a


def sdir(sid=None):
    return _scope().scope_dir(sid or default_scope())


def reg_path(sid=None):
    return os.path.join(sdir(sid), "_dm_only", REG_NAME)


def log_path(sid=None):
    return os.path.join(sdir(sid), "_dm_only", LOG_NAME)


def player_path(sid=None):
    return os.path.join(sdir(sid), "chat_logs", PLAYER_NAME)


def has_registry(sid=None):
    try:
        return os.path.exists(reg_path(sid))
    except Exception:
        return False


def _bak(path):
    if os.path.exists(path):
        b = f"{path}.bak-{time.strftime('%Y%m%d')}-canon"
        if not os.path.exists(b):
            with open(path, "rb") as f, open(b, "wb") as g:
                g.write(f.read())


def load(sid=None):
    try:
        with open(reg_path(sid), encoding="utf8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise CanonError(f"cannot read {reg_path(sid)}: {e}")


def save(d, sid=None):
    p = reg_path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    _bak(p)
    d["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(p + ".tmp", "w", encoding="utf8") as f:
        json.dump(d, f, indent=1, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _log(sid, rec):
    p = log_path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def record(d, e, sid, by, reason, op, field=None, old=None, new=None, public=True):
    """Every change: entry history (who/when/why) + the append-only changelog."""
    rec = {"at": _now(), "by": by or "dm", "op": op, "id": e["id"], "field": field, "old": old, "new": new, "reason": reason or ""}
    e.setdefault("history", []).append({"at": rec["at"], "by": rec["by"], "op": op, "field": field, "old": old, "new": new, "why": reason or "", "public": bool(public)})
    _log(sid, rec)
    return rec


# ----------------------------------------------------------------------------------------------------------------- text helpers
def fold(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return s.replace("’", "'")


def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", fold(s).lower())).strip()


def words(s):
    return [re.sub(r"'s$", "", w).strip("'") for w in re.findall(r"[a-z0-9']+", fold(s).lower()) if w.strip("'")]


TITLES = {"dame", "old", "captain", "capt", "cap", "mister", "mr", "mrs", "madam", "lady", "lord", "commodore", "admiral", "mother", "brother", "sister", "master", "the",
          "of", "and", "a", "an", "knot", "mistress"}
STOP = set("""the and for with that this from have has had was were are not but you your his her him she they them who what when where how why all any can will would could should
about into over under then than there here just very also its out off one two three yes yeah okay ok now get got going gonna want let see look tell say said ask asked go come
take give make put set our ours mine well like some more most much many few own same such only even ever never after before again once because while until since though
too yet still hey please thanks thank sir lad lass boy girl man men woman women captain mate crew deck ship boat sea""".split())
EDGE_OK = {"ship", "boat", "sea", "mate", "crew", "deck", "sail", "girl", "boy", "man", "captain", "lad", "lass"}
COMMON_WORDS = {"sail", "sale", "wren", "gull", "gulls", "rock", "oath", "verdict", "margin", "honest", "quiet", "port", "wake", "resolve", "thorn", "tide", "reef", "rook",
                "crane", "hob", "win", "wen", "fen", "wyn", "will", "bell", "nell", "mate", "dame", "tam", "hand", "heron", "petrel", "haven", "teeth", "spit", "quay"}


REAL_NAMES = {"lauren", "wayne", "karen", "eric", "hester", "brandon", "finn", "ed", "bell", "gunter", "adriel", "idril", "belle", "win", "wen", "dagney", "grizzly", "gizmo"}
_DICT = None


_PROPER = None


def is_real_name(w):
    """Common first names (system propernames list + REAL_NAMES): a dictated 'Lauren' or 'Wayne' may be a real name, not our character."""
    global _PROPER
    if _PROPER is None:
        try:
            with open("/usr/share/dict/propernames", encoding="utf8", errors="ignore") as f:
                _PROPER = {x.strip().lower() for x in f if x.strip()}
        except OSError:
            _PROPER = set()
    return w in REAL_NAMES or w in _PROPER


def is_english(w):
    """True for an ordinary lowercase English word (system word list when present); used so 'says' or 'hands' never fuzz-match a name."""
    global _DICT
    if _DICT is None:
        _DICT = set()
        for pth in ("/usr/share/dict/words", "/usr/share/dict/web2"):
            try:
                with open(pth, encoding="utf8", errors="ignore") as f:
                    _DICT = {x.strip() for x in f if x.strip() and x.strip().islower()}
                break
            except OSError:
                continue
    if w in _DICT:
        return True
    stems = [w[:-1] if w.endswith("s") else None, w[:-2] if w.endswith(("es", "ed")) else None, w[:-1] if w.endswith("ed") else None,
             w[:-3] if w.endswith("ing") else None, (w[:-3] + "e") if w.endswith("ing") else None]
    return any(s and len(s) >= 3 and s in _DICT for s in stems)


def pkey(w):
    """Coarse phonetic key: sound-alike spellings collapse (e.g. a name said 'sail' collapses whether written Sail, Sale or Sayle).  Uppercase = a long-vowel class."""
    w = re.sub(r"[^a-z]", "", fold(w).lower())
    if not w:
        return ""
    w = re.sub(r"^kn", "n", w); w = re.sub(r"^wr", "r", w); w = re.sub(r"^wh", "w", w); w = re.sub(r"^ps", "s", w)
    w = w.replace("ph", "f").replace("tch", "X").replace("sch", "sk").replace("ck", "k").replace("gh", "")
    w = w.replace("sh", "X").replace("ch", "X").replace("th", "T").replace("x", "ks").replace("q", "k").replace("z", "s")
    w = re.sub(r"c(?=[eiy])", "s", w).replace("c", "k")
    w = re.sub(r"(.)\1+", r"\1", w)
    w = re.sub(r"eigh|ai|ay|ae|ei|ey", "A", w)
    w = re.sub(r"a([^aeiouyAEIOU])e$", r"A\1", w)
    w = re.sub(r"ee|ea|ie", "E", w)
    w = re.sub(r"([^aeiouAEIOU])y$", r"\1E", w)
    w = re.sub(r"oo|ou|ew|ue|ui", "U", w)
    w = re.sub(r"oa|ow|oe|au|aw", "O", w)
    w = w.replace("y", "i")
    w = re.sub(r"([^aeiouAEIOU]{1})e$", r"\1", w) if len(w) > 3 else w
    return w


def skel(k):
    return re.sub(r"[AEIOUaeiou]", "", k)


def lev(a, b):
    if a == b:
        return 0
    if not a or not b:
        return max(len(a), len(b))
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


_SUBS = [("ae", "ai"), ("ae", "ay"), ("ai", "ae"), ("ai", "ay"), ("ay", "ai"), ("ei", "ai"), ("ee", "ea"), ("ea", "ee"), ("ie", "y"), ("y", "ie"), ("y", "i"), ("i", "y"), ("ie", "ee"),
         ("ou", "oo"), ("oo", "u"), ("ow", "o"), ("au", "aw"), ("c", "k"), ("k", "c"), ("ck", "k"), ("ph", "f"), ("f", "ph"), ("z", "s"), ("s", "z"), ("zz", "ss"), ("zz", "z"), ("ll", "l"),
         ("l", "ll"), ("rr", "r"), ("r", "rr"), ("nn", "n"), ("n", "nn"), ("ss", "s"), ("tt", "t"), ("ch", "k"), ("ch", "c"), ("ck", "ch"), ("wh", "w"), ("w", "wh"), ("ih", "i"), ("a", "e"), ("e", "a"), ("i", "e"), ("o", "a")]


def variants(name, cap=80):
    """Plausible transcription variants of a name (voice dictation): single sound-alike substitutions per word, 'S-A-I-L' spell-outs, plural/possessive."""
    out = set()
    ws = [w for w in words(name) if w not in TITLES and len(w) >= 3] or [w for w in words(name) if len(w) >= 3]
    for wd in ws:
        out.add(wd)
        for a, b in _SUBS:
            for m in re.finditer(re.escape(a), wd):
                v = wd[:m.start()] + b + wd[m.end():]
                if len(v) >= 3:
                    out.add(v)
        if wd.endswith("e"):
            out.add(wd[:-1])
        else:
            out.add(wd + "e")
        if len(wd) <= 7:
            out.add("-".join(wd.upper()))
    return sorted(out, key=lambda x: (len(x), x))[:cap]


# ----------------------------------------------------------------------------------------------------------------- registry operations
def find(d, who, loose=True, fuzzy=False):
    """Entry by id, canonical name, then (loose) a unique non-dictation alias or unique name fragment.  Dictated variants (type heard) and fuzzy sound-alikes are
    only used when fuzzy=True (read-only commands): a change is never applied to an entry reached through a mangled name."""
    w = norm(who)
    ents = d["entries"]
    if who in ents:
        return ents[who]
    for e in ents.values():
        if norm(e["name"]) == w or (e.get("dm_name") and norm(e["dm_name"]) == w) or (e.get("player_name") and norm(e["player_name"]) == w):
            return e
    if loose:
        hits = [e for e in ents.values() if any(norm(a["text"]) == w and a["type"] not in ("heard", "pronunciation") for a in e.get("aliases", []))]
        if len(hits) == 1:
            return hits[0]
    if fuzzy:
        hits = [e for e in ents.values() if w and re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", norm(e["name"]))]
        if len(hits) == 1:
            return hits[0]
        r = resolve(d, who)
        if r["matches"]:
            return ents[r["matches"][0]["id"]]
    raise CanonError(f"no unique canon entry for {who!r} (use the id or exact name; `canon resolve` finds sound-alikes)")


def new_entry(eid, name, kind="person", **kw):
    if kw.get("gender") in PRONOUNS and kw.get("pronouns", "unset") == "unset":
        kw["pronouns"] = PRONOUNS[kw["gender"]]
    e = {"id": eid, "name": name, "kind": kind, "race": kw.get("race", "unset"), "gender": kw.get("gender", "unset"), "pronouns": kw.get("pronouns", "unset"),
         "role": kw.get("role", ""), "class": kw.get("class", ""), "status": kw.get("status", "npc"), "state": kw.get("state", "active"), "owner": kw.get("owner", ""),
         "affiliation": kw.get("affiliation", ""), "aliases": kw.get("aliases", []), "pronunciation": kw.get("pronunciation", ""), "provisional": bool(kw.get("provisional", False)),
         "locked": bool(kw.get("locked", False)), "player_known": bool(kw.get("player_known", False)), "race_told": bool(kw.get("race_told", False)),
         "player_name": kw.get("player_name", ""), "dm_name": kw.get("dm_name", ""), "first_seen": kw.get("first_seen", ""), "source": kw.get("source", ""),
         "refs": kw.get("refs", {}), "never": kw.get("never", []), "player_note": kw.get("player_note", ""), "dm_notes": kw.get("dm_notes", ""), "history": kw.get("history", [])}
    return e


def add_alias(e, text, typ="heard", retired=None, dm=False):
    if typ not in ALIAS_TYPES:
        raise CanonError(f"alias type must be one of {ALIAS_TYPES}")
    for a in e["aliases"]:
        if norm(a["text"]) == norm(text):
            return False
    a = {"text": text, "type": typ}
    if retired is None:
        retired = typ == "old_name"
    if retired:
        a["retired"] = True
    if dm:
        a["dm"] = True
    e["aliases"].append(a)
    return True


def _need_owner(e, by, reason, what):
    if e.get("locked") and not (str(by or "").lower() == "owner" and (reason or "").strip()):
        raise CanonError(f"{e['id']} is LOCKED: changing its {what} needs an explicit  --by owner --reason \"...\"  (the DM's say only)")


def add(d, sid, eid, name, kind="person", by="dm", reason="", **kw):
    if eid in d["entries"]:
        raise CanonError(f"id {eid!r} already exists; use rename / set / alias")
    if kind not in KINDS:
        raise CanonError(f"kind must be one of {KINDS}")
    g = kw.get("gender", "unset")
    if g in PRONOUNS and kw.get("pronouns", "unset") == "unset":
        kw["pronouns"] = PRONOUNS[g]
    for e in d["entries"].values():
        if norm(e["name"]) == norm(name):
            raise CanonError(f"name {name!r} already belongs to {e['id']}; two entities may not share a canonical name (add the new one with a distinguishing name)")
    e = new_entry(eid, name, kind, **kw)
    d["entries"][eid] = e
    record(d, e, sid, by, reason or "added", "add", "name", None, name)
    return e


def rename(d, sid, who, new, by="dm", reason=""):
    e = find(d, who)
    _need_owner(e, by, reason, "name")
    if norm(new) == norm(e["name"]):
        raise CanonError("new name equals the current name")
    for o in d["entries"].values():
        if o["id"] != e["id"] and norm(o["name"]) == norm(new):
            raise CanonError(f"{new!r} is already the canonical name of {o['id']}")
    old = e["name"]
    add_alias(e, old, "old_name")
    e["aliases"] = [a for a in e["aliases"] if norm(a["text"]) != norm(new)]
    e["name"] = new
    record(d, e, sid, by, reason, "rename", "name", old, new)
    return e, old


def set_field(d, sid, who, field, value, by="dm", reason=""):
    e = find(d, who)
    if field not in EDITABLE:
        raise CanonError(f"field must be one of {EDITABLE}")
    old = e.get(field)
    if field in IDENTITY_FIELDS and old not in (None, "", "unset"):
        _need_owner(e, by, reason, field)
    if field in ("provisional", "player_known", "race_told"):
        value = str(value).lower() in ("1", "true", "yes", "on")
    if field == "gender":
        if value not in PRONOUNS and value != "unset":
            raise CanonError("gender must be male, female, nonbinary or unset")
        e["pronouns"] = PRONOUNS.get(value, "unset")
    if field == "never":
        value = [x.strip() for x in str(value).split("|") if x.strip()]
    e[field] = value
    record(d, e, sid, by, reason, "set", field, old, value)
    return e, old


def lock(d, sid, who, by="dm", reason=""):
    e = find(d, who)
    if e.get("locked"):
        raise CanonError(f"{e['id']} is already locked")
    e["locked"] = True
    record(d, e, sid, by, reason or "locked", "lock")
    return e


def unlock(d, sid, who, by="", reason=""):
    e = find(d, who)
    if not e.get("locked"):
        raise CanonError(f"{e['id']} is not locked")
    if not (str(by).lower() == "owner" and (reason or "").strip()):
        raise CanonError("unlock needs an explicit  --by owner --reason \"...\"")
    e["locked"] = False
    record(d, e, sid, by, reason, "unlock")
    return e


def line(e):
    flags = ("" if not e.get("locked") else " LOCKED") + ("" if not e.get("provisional") else " provisional") + ("" if e.get("player_known") else " dm-only")
    bits = [e["kind"], e["status"]]
    if e["kind"] in ("person", "creature"):
        bits += [e["race"], e["pronouns"]]
    if e.get("role"):
        bits.append(e["role"])
    return f"{e['name']} ({e['id']}): " + ", ".join(b for b in bits if b) + (f" [{flags.strip()}]" if flags else "")


# ----------------------------------------------------------------------------------------------------------------- fuzzy resolve
def _candidates(e):
    """[(norm text, weight, source label, alias type, retired)] for one entry."""
    cs, seen = [], set()

    def put(txt, w, src, typ="", retired=False):
        n = norm(txt)
        if n and n not in seen and len(n) >= 2:
            seen.add(n)
            cs.append((n, w, src, typ, retired))
    names = [e["name"]] + [x for x in (e.get("dm_name"), e.get("player_name")) if x]
    person = e["kind"] in ("person", "creature")
    for nm in names:
        base = re.sub(r"\(.*?\)", "", nm).strip()
        nick = re.findall(r"'([^']+)'", base) + re.findall(r"\"([^\"]+)\"", base)
        bare = re.sub(r"'[^']+'", " ", base)
        put(bare, 1.0, "name"); put(base, 1.0, "name")
        core = [w for w in words(bare) if w not in TITLES]
        if core:
            put(" ".join(core), 1.0, "name")
        for n in nick:
            put(n, 0.97, "nickname", "nickname")
        if person:
            for w in core:
                if len(w) >= 3:
                    put(w, 0.93 if w == core[0] else 0.88, "name part")
        else:
            put(re.sub(r"^the ", "", bare.lower()), 1.0, "name")
    for a in e.get("aliases", []):
        w = {"short": 0.97, "nickname": 0.97, "title": 0.9, "heard": 0.93, "old_name": 0.9, "pronunciation": 0.93, "dm": 0.9}.get(a["type"], 0.9)
        put(re.sub(r"^the ", "", a["text"].lower()), w, "alias", a["type"], bool(a.get("retired")))
    pr = e.get("pronunciation")
    if pr:
        for p in re.findall(r"[A-Za-z' -]+", pr):
            put(p, 0.9, "pronunciation", "pronunciation")
    return cs


def _sim(q, c):
    """similarity 0..1 of two normalized strings (spaces ignored for multi-word)."""
    a, b = q.replace(" ", "").replace("'", ""), c.replace(" ", "").replace("'", "")
    if a == b:
        return 1.0, "exact"
    ka, kb = pkey(a), pkey(b)
    if ka and ka == kb:
        return 0.88, "same sound"
    best = (0.0, "")
    if min(len(ka), len(kb)) >= 3:
        L = max(len(ka), len(kb)); s1 = 1 - lev(ka, kb) / L
        if s1 >= 0.7 and ka[0] == kb[0]:
            best = (0.5 + 0.4 * s1, "close sound")
        sa, sb = skel(ka), skel(kb)
        if len(sa) >= 2 and sa == sb and ka[0] == kb[0] and abs(len(ka) - len(kb)) <= 2 and best[0] < 0.6:
            best = (0.6, "consonant skeleton")
    if len(a) >= 4:
        s2 = 1 - lev(a, b) / max(len(a), len(b))
        if s2 >= 0.8 and 0.45 + 0.45 * s2 > best[0]:
            best = (0.45 + 0.45 * s2, "spelling slip")
    return best


def _index(d):
    ix = []
    for e in d["entries"].values():
        for (n, w, src, typ, ret) in _candidates(e):
            ix.append((e["id"], n, w, src, typ, ret))
        if e["kind"] in ("person", "creature"):
            vs = [norm(v) for v in variants(e["name"])]
        else:
            ws, vs = [w for w in re.sub(r"^the ", "", norm(e["name"])).split()], []
            for i, w in enumerate(ws):
                if w in TITLES or len(w) < 3:
                    continue
                for v in variants(w)[:30]:
                    vs.append(" ".join(ws[:i] + [norm(v)] + ws[i + 1:]))
        for v in vs:
            ix.append((e["id"], v, 0.8, "variant", "variant", False))
    return ix


def resolve(d, text, min_conf=0.55, only_ids=None):
    """Find entries named in (dictated) text.  -> {"text", "matches": [{span, text, id, name, kind, confidence, method, needs_confirmation, reasons, alternatives}], "needs_confirmation": [...]}"""
    ix = _index(d)
    toks = [(m.group(0), m.start()) for m in re.finditer(r"[A-Za-z0-9'’-]+", text)]
    toks = [(re.sub(r"(?:'|’)s$", "", t).strip("'’-"), p) for t, p in toks]
    toks = [(t, p) for t, p in toks if t]
    cands = []
    for i in range(len(toks)):
        for n in (1, 2, 3, 4):
            if i + n > len(toks):
                break
            win = [t for t, _ in toks[i:i + n]]
            nw = norm(" ".join(win))
            if n > 1 and nw.startswith("the "):
                nw = nw[4:]                                # 'the partner ship' matches the alias 'partner ship'
            if n == 1 and (nw in STOP or len(nw) < 3 or nw.isdigit()):
                continue
            if n > 1 and all(w.lower() in STOP or w.lower() in TITLES for w in win):
                continue
            if n > 1 and (win[0].lower() in STOP - EDGE_OK or win[-1].lower() in STOP - EDGE_OK) and not (win[0].lower() == "the" or win[-1].lower() in ("of",)):
                continue                                  # 'helm and' is not a name; 'the Oathkeeper' may be
            per = {}
            for (eid, c, w, src, typ, ret) in ix:
                if only_ids and eid not in only_ids:
                    continue
                if abs(len(c.replace(" ", "")) - len(nw.replace(" ", ""))) > 4:
                    continue
                s, how = _sim(nw, c)
                if s <= 0:
                    continue
                if how != "exact" and n == 1 and (is_english(nw) or len(nw) < 4):
                    continue
                conf = w if how == "exact" else min(s * w, 0.88)
                if typ == "variant" and how == "exact":
                    conf = 0.8
                if conf >= min_conf and conf > per.get(eid, (0,))[0]:
                    per[eid] = (conf, how, src, typ, ret, c)
            if per:
                rank = sorted(per.items(), key=lambda kv: -kv[1][0])
                eid, (cf, how, src, typ, ret, c) = rank[0]
                e = d["entries"][eid]
                alts = [{"id": k, "name": d["entries"][k]["name"], "confidence": round(v[0], 2)} for k, v in rank[1:4] if v[0] >= min_conf and v[0] >= cf - 0.12]
                reasons = []
                span_txt = text[toks[i][1]: toks[i + n - 1][1] + len(toks[i + n - 1][0])]
                common = (nw in COMMON_WORDS and (how != "exact" or src not in ("name", "name part", "nickname"))) or (typ == "heard" and (is_real_name(nw) or (n == 1 and is_english(nw))))
                if common:
                    cf = min(cf, 0.7); reasons.append(f"'{span_txt}' is also an ordinary word or name")
                if ret:
                    reasons.append(f"retired name; the canonical name is {e['name']}")
                if alts:
                    reasons.append("ambiguous: also close to " + ", ".join(a["name"] for a in alts))
                if cf < 0.9:
                    reasons.append(f"low confidence ({how})")
                needs = bool(cf < 0.9 or alts or ret or common)
                cands.append((cf + 0.02 * n, i, i + n, {"span": [toks[i][1], toks[i + n - 1][1] + len(toks[i + n - 1][0])], "text": span_txt, "id": eid, "name": e["name"], "kind": e["kind"],
                                                        "confidence": round(cf, 2), "method": f"{how} ({src}{': ' + typ if typ else ''})", "needs_confirmation": needs, "reasons": reasons, "alternatives": alts}))
    cands.sort(key=lambda x: (-x[0], x[1]))
    used, out = set(), []
    for _, i, j, m in cands:
        if any(k in used for k in range(i, j)):
            continue
        used.update(range(i, j))
        out.append(m)
    out.sort(key=lambda m: m["span"][0])
    return {"text": text, "matches": out, "needs_confirmation": [m for m in out if m["needs_confirmation"]]}


def resolve_text(text, sid=None, **kw):
    """Convenience: load the registry for the scope and resolve; [] if there is no registry."""
    try:
        if not has_registry(sid):
            return {"text": text, "matches": [], "needs_confirmation": []}
        return resolve(load(sid), text, **kw)
    except Exception as ex:
        return {"text": text, "matches": [], "needs_confirmation": [], "error": str(ex)}


# ----------------------------------------------------------------------------------------------------------------- check (registry vs engine files)
def _rj(path):
    try:
        with open(path, encoding="utf8") as f:
            return json.load(f)
    except Exception:
        return None


def _by_ref(d, kind, ref):
    for e in d["entries"].values():
        if (e.get("refs") or {}).get(kind) == ref:
            return e
    return d["entries"].get(ref) if kind != "x" else None


def _name_ok(e, name):
    if name and re.search(r"[a-z]_[A-Za-z]", str(name)):
        return False                                    # an id leaked into a display name (crew_hand)
    """Does `name` (as an engine file spells it) agree with the entry?  Canonical name, a nickname or a 'short' alias, or the same name minus nickname/titles."""
    n = norm(re.sub(r"\(provisional\)|\(.*?name tbd\)", "", name or "", flags=re.I))
    if not n:
        return True
    ok = {norm(e["name"])} | {norm(e.get("dm_name", "")), norm(e.get("player_name", ""))}
    ok |= {norm(a["text"]) for a in e.get("aliases", []) if a["type"] in ("short", "nickname", "title", "dm", "pronunciation")}
    core = lambda s: " ".join(w for w in words(re.sub(r"'[^']+'", " ", s)) if w not in TITLES)
    ok |= {core(x) for x in list(ok) if x}
    ok |= {core(e["name"])}
    return n in ok or core(n) in ok


def check(sid=None, d=None):
    """Compare engine files with the registry.  -> list of findings {sev: warn|info, file, id, field, registry, found, msg}.  Never raises, never changes anything."""
    sid = sid or default_scope()
    out = []

    def f(sev, file, eid, field, reg, found, msg):
        out.append({"sev": sev, "file": file, "id": eid, "field": field, "registry": reg, "found": found, "msg": msg})
    try:
        d = d or load(sid)
    except CanonError as ex:
        return [{"sev": "warn", "file": REG_NAME, "id": None, "field": None, "registry": None, "found": None, "msg": str(ex)}]
    ents = d["entries"]
    base = sdir(sid)
    # self-consistency of the registry
    names = {}
    for e in ents.values():
        names.setdefault(norm(e["name"]), []).append(e["id"])
        if e.get("gender") in PRONOUNS and e.get("pronouns") != PRONOUNS[e["gender"]]:
            f("warn", REG_NAME, e["id"], "pronouns", PRONOUNS[e["gender"]], e.get("pronouns"), "pronouns do not match gender")
    for n, ids in names.items():
        if len(ids) > 1:
            f("warn", REG_NAME, ",".join(ids), "name", n, ids, "two entries share one canonical name")
    ack = {tuple(sorted(x)) for x in d.get("acknowledged_collisions", [])}
    for e in ents.values():
        for a in e.get("aliases", []):
            for o in ents.values():
                if o["id"] != e["id"] and norm(a["text"]) == norm(o["name"]) and tuple(sorted((e["id"], o["id"]))) not in ack:
                    f("warn", REG_NAME, e["id"], "alias", a["text"], o["id"], f"alias '{a['text']}' of {e['id']} is the canonical name of {o['id']} (acknowledge it in acknowledged_collisions if intended)")

    def ident(file, e, rec, mapping):
        for field, key in mapping:
            rv, fv = e.get(field), rec.get(key)
            if fv in (None, "", "unset") or rv in (None, "", "unset"):
                continue
            if field == "role":
                core = norm(re.sub(r"\(.*?\)", "", str(rv)))
                if norm(str(rv)) in norm(str(fv)) or norm(str(fv)) in norm(str(rv)) or (core and core in norm(str(fv))):
                    continue
            if norm(str(rv)) != norm(str(fv)):
                f("warn", file, e["id"], field, rv, fv, f"{e['name']}: {field} is {rv!r} in canon but {fv!r} in {file}")
    # crew roster canon (pack, DM-only)
    p = _rj(os.path.join(ENGINE, "packs", sid, "_dm_only", "crew_roster_canon.json"))
    for m in (p or {}).get("people", []):
        e = _by_ref(d, "roster", m["id"]) or ents.get(m["id"])
        if not e:
            f("warn", "crew_roster_canon.json", m["id"], "id", None, m["name"], f"roster person {m['name']!r} ({m['id']}) is not in the canon registry")
            continue
        if not _name_ok(e, m["name"]) or norm(m["name"]) != norm(e["name"]):
            f("warn", "crew_roster_canon.json", e["id"], "name", e["name"], m["name"], f"roster name {m['name']!r} differs from canon {e['name']!r}")
        ident("crew_roster_canon.json", e, m, [("gender", "gender"), ("pronouns", "pronouns"), ("race", "race"), ("role", "primary_role")])
        if e.get("race_told") and not m.get("race_told") and m.get("race") not in (None, "unset"):
            f("info", "crew_roster_canon.json", e["id"], "race_told", True, False, f"{e['name']}: canon says the table was told the race ({e['race']}) but the roster has race_told false (the player roster hides it)")
    # player-safe roster
    p = _rj(os.path.join(base, "crew_roster_player.json"))
    for m in (p or {}).get("people", []):
        e = _by_ref(d, "roster", m["id"]) or ents.get(m["id"])
        if e:
            if not _name_ok(e, m["name"]) or norm(m["name"]) != norm(e["name"]):
                f("warn", "crew_roster_player.json", e["id"], "name", e["name"], m["name"], f"player roster name {m['name']!r} differs from canon {e['name']!r}")
            ident("crew_roster_player.json", e, m, [("pronouns", "pronouns"), ("race", "race"), ("role", "primary_role")])
    # pay, motives
    for fn, kind in (("crewpay.json", "pay"), ("crew_motives.json", "motives")):
        p = _rj(os.path.join(base, fn))
        mem = (p or {}).get("members")
        for m in (mem.values() if isinstance(mem, dict) else mem or []):
            e = _by_ref(d, kind, m.get("id")) or _by_ref(d, "roster", m.get("id")) or ents.get(m.get("id"))
            if not e:
                f("warn", fn, m.get("id"), "id", None, m.get("name"), f"{fn}: {m.get('name')!r} ({m.get('id')}) is not in the canon registry")
                continue
            if not _name_ok(e, m.get("name")):
                f("warn", fn, e["id"], "name", e["name"], m.get("name"), f"{fn}: name {m.get('name')!r} differs from canon {e['name']!r}")
            if kind == "motives":
                ident(fn, e, m, [("gender", "gender"), ("pronouns", "pronouns"), ("race", "race"), ("role", "role")])
            elif (e.get("refs") or {}).get("pay") is None and e["id"] != m.get("id"):
                f("info", fn, e["id"], "id", e["id"], m.get("id"), f"{fn} uses engine id {m.get('id')!r} for canon id {e['id']!r} (add refs.pay to silence)")
    # party
    p = _rj(os.path.join(base, "party.json"))
    kmap = {"pc": ("pc",), "playable_companion": ("companion",), "crew": ("companion", "npc", "crew"), "npc": ("companion", "npc")}
    for mid, m in ((p or {}).get("members") or {}).items():
        e = _by_ref(d, "party", mid) or _by_ref(d, "creature", mid) or ents.get(mid)
        if not e:
            f("warn", "party.json", mid, "id", None, m.get("name"), f"party member {m.get('name')!r} ({mid}) is not in the canon registry")
            continue
        if not _name_ok(e, m.get("name")):
            f("warn", "party.json", e["id"], "name", e["name"], m.get("name"), f"party.json name {m.get('name')!r} differs from canon {e['name']!r}")
        k = m.get("kind")
        if k and e["status"] in kmap and k not in kmap[e["status"]]:
            f("warn", "party.json", e["id"], "kind", e["status"], k, f"{e['name']}: party kind {k!r} does not fit canon status {e['status']!r}")
        elif k == "companion" and e["status"] == "crew":
            f("info", "party.json", e["id"], "kind", e["status"], k, f"{e['name']} is canon crew (hired NPC) but the party record says 'companion' (a tag-along, not a playable companion)")
    # creatures + campaign sheets
    cdir = os.path.join(base, "creatures")
    if os.path.isdir(cdir):
        for fn in sorted(os.listdir(cdir)):
            if not fn.endswith(".json") or ".bak" in fn:
                continue
            c = _rj(os.path.join(cdir, fn)) or {}
            e = _by_ref(d, "creature", c.get("id")) or ents.get(c.get("id"))
            if not e:
                f("warn", f"creatures/{fn}", c.get("id"), "id", None, c.get("name"), f"creature record {c.get('name')!r} is not in the canon registry")
                continue
            if not _name_ok(e, c.get("name")):
                f("warn", f"creatures/{fn}", e["id"], "name", e["name"], c.get("name"), f"creature name {c.get('name')!r} differs from canon {e['name']!r}")
            if e["status"] in ("pc", "playable_companion") and c.get("role") not in ("pc", None):
                f("warn", f"creatures/{fn}", e["id"], "role", "pc", c.get("role"), f"{e['name']}: creature role {c.get('role')!r} but canon status {e['status']!r}")
            if e["status"] not in ("pc", "playable_companion") and c.get("role") == "pc":
                f("warn", f"creatures/{fn}", e["id"], "status", e["status"], "pc", f"{e['name']}: creature record is a pc but canon status is {e['status']!r}")
    sdirp = os.path.join(ENGINE, "pcs", "campaign_sheets", sid)
    if os.path.isdir(sdirp):
        for fn in sorted(os.listdir(sdirp)):
            if not fn.endswith(".json") or ".bak" in fn:
                continue
            c = _rj(os.path.join(sdirp, fn)) or {}
            e = next((x for x in ents.values() if _name_ok(x, c.get("name"))), None)
            if not e:
                f("warn", f"pcs/campaign_sheets/{fn}", None, "name", None, c.get("name"), f"PC sheet {c.get('name')!r} is not in the canon registry")
                continue
            sp = norm(c.get("species", ""))
            if e.get("race") not in ("", "unset") and sp and norm(e["race"]).split()[0] not in sp:
                f("warn", f"pcs/campaign_sheets/{fn}", e["id"], "race", e["race"], c.get("species"), f"{e['name']}: sheet species {c.get('species')!r} does not match canon race {e['race']!r}")
            if e.get("class") and c.get("class") and norm(c["class"]).split()[0] not in norm(e["class"]):
                f("warn", f"pcs/campaign_sheets/{fn}", e["id"], "class", e["class"], c.get("class"), f"{e['name']}: sheet class {c.get('class')!r} vs canon class {e['class']!r}")
    # companions, affinity, offscreen
    p = _rj(os.path.join(base, "companions.json")) or {}
    for cid, c in (p.get("pool") or {}).items():
        e = _by_ref(d, "companions", cid) or ents.get(cid)
        if not e:
            f("warn", "companions.json", cid, "id", None, c.get("name"), f"companion pool entry {c.get('name')!r} is not in the canon registry")
        elif not _name_ok(e, c.get("name")):
            f("warn", "companions.json", e["id"], "name", e["name"], c.get("name"), f"companion pool name {c.get('name')!r} differs from canon {e['name']!r}")
    for cid, c in ((_rj(os.path.join(base, "affinity.json")) or {}).get("companions") or {}).items():
        e = _by_ref(d, "affinity", cid) or _by_ref(d, "roster", cid) or ents.get(cid)
        if e and not _name_ok(e, c.get("name")):
            f("warn", "affinity.json", e["id"], "name", e["name"], c.get("name"), f"affinity name {c.get('name')!r} differs from canon {e['name']!r}")
    # forward-facing text: retired names used as live names
    ctx_ok = re.compile(r"formerly|renamed|old name|was called|aka|a\.k\.a|now called|\bold\b|alias|retired|→|->|used to be|previously|changed", re.I)
    for rel in ("captains_log.md", os.path.join("chat_logs", "PLAYER_GLOSSARY.md"), os.path.join("chat_logs", PLAYER_NAME)):
        pth = os.path.join(base, rel)
        if not os.path.exists(pth):
            continue
        lines = open(pth, encoding="utf8", errors="ignore").read().splitlines()
        for e in ents.values():
            for a in e.get("aliases", []):
                if not a.get("retired") or len(a["text"]) < 4:
                    continue
                if any(norm(o["name"]) == norm(a["text"]) for o in ents.values() if o["id"] != e["id"]):
                    continue
                for i, ln in enumerate(lines, 1):
                    if re.search(rf"\b{re.escape(a['text'])}\b", ln) and not ctx_ok.search(ln) and not ln.lstrip().startswith("|"):
                        f("warn", rel, e["id"], "retired name", e["name"], a["text"], f"{rel}:{i} uses retired name '{a['text']}' (now {e['name']})")
    out += destination_lint(sid)                                   # B9 FB-140: route names not in PLAYER_CANON / not player-known (info; opt-in)
    return out


def destination_lint(sid=None):
    """B9 (FB-140): route names (pack sailing legs) that are not player-known.  [] when destinations are off or there is no pack route.  Never raises."""
    try:
        import destinations as DS, scope, common
        if not DS.enabled():
            return []
        sid = sid or default_scope()
        pack = (scope.registry().get(sid) or {}).get("pack") or sid
        pj = _rj(os.path.join(common.ENGINE_DIR, "packs", pack, "pack.json"))
        pcp = player_path(sid)
        txt = open(pcp, encoding="utf8", errors="ignore").read() if os.path.exists(pcp) else ""
        return DS.route_lint(DS.load(sid), DS.pack_route_names(pj), txt)
    except Exception:
        return []


def warn_lines(sid=None, limit=12):
    """Hook helper for activate/close-out: short warning strings, [] if nothing to say or no registry.  Never raises."""
    try:
        if not has_registry(sid):
            return []
        w = [x for x in check(sid) if x["sev"] == "warn"]
        return ([f"{x['file']}: {x['msg']}" for x in w[:limit]] + ([f"... and {len(w) - limit} more (run `canon check`)"] if len(w) > limit else []))
    except Exception:
        return []


# ----------------------------------------------------------------------------------------------------------------- audit (unregistered proper names)
RULES_WORDS = set("""DC XP HP AC Bonus Action Reaction Wild Shape Hit Dice Healing Word Eldritch Blast Advantage Rest Long Short Persuasion Insight Perception Athletics Investigation Survival Medicine
Religion Arcana Sailing Carpentry Intimidation Performance Stealth History Nature Acrobatics Deception Thieves Tools Temporary Circle Spells Spell Bardic Inspiration Cure Wounds Dispel Magic
Water Breathing Fog Cloud Ray Frost Mage Armor Hand Misty Step Faerie Fire Hold Person Fey Ancestry Pact Darkvision Swim Speed Action Surge Second Wind Level Class Armor Weapon Check Save
Saving Throw Success Failure Critical Fail Pass Engine Dice Roll Natural Turn Round Initiative Condition Prone Grappled Frightened Charmed Stunned Poisoned Exhaustion Cover Reach Range
Melee Ranged Attack Damage Radiant Necrotic Psychic Thunder Lightning Cold Fire Acid Poison Slashing Piercing Bludgeoning Light Heavy Crossbow Longbow Shortbow Dagger Mace Axe Shield
Potion Scroll Ring Wand Rod Staff Giant Crab Octopus Seahorse Shark Whale Eagle Hawk Turtle Sahuagin Merfolk Skirmisher Warrior Priest Acolyte Scout Bandit Noble Spy Veteran Commoner Thug
Pirate Cultist Fanatic Ghoul Harpy Hag Merrow Lawful Chaotic Neutral Good Evil Act Acts Section Session Chapter Part Book DM ONLY NPC PC the DM the co-DM Monday Tuesday Wednesday Thursday Friday
Saturday Sunday January February March April May June July August September October November December Marpenoth Eleint Year""".split())


def audit(sid=None, min_count=2, top=80):
    """Proper-name candidates found in the campaign files (chat, chronicle, bibles, pack DM files, engine JSON) that the registry does not know yet."""
    sid = sid or default_scope()
    d = load(sid)
    known = set()
    for e in d["entries"].values():
        known.add(norm(e["name"])); known.update(norm(a["text"]) for a in e.get("aliases", []))
        for c in _candidates(e):
            known.add(c[0])
        for v in variants(e["name"]):
            known.add(norm(v))
    roots = [sdir(sid), os.path.join(ENGINE, "packs", sid)]
    files = []
    for root in roots:
        for dp, dn, fn in os.walk(root):
            dn[:] = [x for x in dn if x not in ("backups", "snaps", "warm")]
            for x in fn:
                if ".bak" in x or not x.endswith((".md", ".txt", ".json")) or x in (REG_NAME, "pack.json.bak") or "canon_registry" in x or x.startswith("CANON_AUDIT"):
                    continue
                files.append(os.path.join(dp, x))
    multi = re.compile(r"(?<![A-Za-z'])([A-Z][a-z]+(?:'[a-z]+)?(?:[ -](?:of |the |de )?[A-Z][a-z]+(?:'[a-z]+)?){1,3})")
    single = re.compile(r"(?<=[a-z,;] )([A-Z][a-z]{3,}(?:'[a-z]+)?)(?![A-Za-z])")
    cnt, where = {}, {}
    for fp in files:
        try:
            t = open(fp, encoding="utf8", errors="ignore").read()
        except OSError:
            continue
        for pat in (multi, single):
            for m in pat.finditer(t):
                nm = re.sub(r"(?:'s|\u2019s)$", "", m.group(1).strip())
                ws = re.split(r"[ -]", nm)
                caps = [w for w in ws if w[:1].isupper()]
                if any(w in RULES_WORDS for w in caps) and not any(w in ("Gull", "Rock", "Reef") for w in caps):
                    continue
                if ws[0].lower() in STOP or ws[0] in ("The", "A", "An", "In", "On", "At", "If", "So", "No", "Do", "It", "He", "She", "We", "You", "They", "Then", "But", "And", "Or", "When", "What", "Where", "Not", "Your", "My", "His", "Her", "Our", "Its", "This", "That", "These", "Those"):
                    continue
                if len(ws) == 1 and (is_english(nm.lower()) or nm.lower() in STOP):
                    continue
                n = norm(nm)
                if n in known or all(norm(w) in known for w in ws if w.lower() not in ("of", "the", "de")):
                    continue
                if re.sub(r"^(the|a) ", "", n) in known:
                    continue
                cnt[nm] = cnt.get(nm, 0) + 1
                where.setdefault(nm, set()).add(os.path.basename(fp))
    rows = sorted(((c, n) for n, c in cnt.items() if c >= min_count), reverse=True)[:top]
    return [{"name": n, "count": c, "files": sorted(where[n])[:4]} for c, n in rows]


def provisional_ship_audit(d):
    """20261104-lore: ships/boats the player already knows that are still provisional (working labels), or locked but still flagged provisional (flag can be cleared)."""
    rows = []
    for e in d["entries"].values():
        if e["kind"] in ("ship", "boat") and e.get("player_known") and e.get("provisional"):
            rows.append({"id": e["id"], "name": e["name"], "locked": bool(e.get("locked")),
                         "note": "locked but still flagged provisional: confirm and clear the flag (`canon set <id> provisional false`)" if e.get("locked") else "working label the player has heard: lock it or keep calling it by its description"})
    return rows


# ----------------------------------------------------------------------------------------------------------------- player-safe export
STATUS_WORDS = {"pc": "player character", "playable_companion": "playable companion", "crew": "crew", "npc": "NPC", "offcampaign": "not in this campaign", "ship": "ship",
                "place": "place", "faction": "group", "item": "item", "title": "title", "story": "story name", "creature": "creature", "companion_candidate": "NPC"}
KIND_ORDER = (("person", "People"), ("creature", "Creatures"), ("deity", "Deities and powers"), ("ship", "Ships"), ("boat", "Boats"), ("faction", "Crews, fleets and groups"), ("place", "Places"), ("item", "Items"),
              ("title", "Titles and nicknames"), ("story", "Story names"))


def player_view(d):
    """Player-safe projection. Only player_known entries; never dm_name, dm_notes, refs, dm-flagged aliases, non-public history, or fields the table has not been told (race unless race_told)."""
    out = []
    for e in d["entries"].values():
        if not e.get("player_known"):
            continue
        p = {"id": e["id"], "name": e.get("player_name") or e["name"], "kind": e["kind"], "status": STATUS_WORDS.get(e["status"], e["status"]), "role": e.get("role", ""),
             "pronouns": e.get("pronouns", "unset") if e["kind"] in ("person", "creature") else "", "provisional": bool(e.get("provisional")), "locked": bool(e.get("locked")),
             "state": e.get("state", "active"), "pronunciation": e.get("pronunciation", ""), "note": e.get("player_note", "")}
        p["race"] = e["race"] if (e.get("race_told") and e["race"] != "unset") else ""
        al = []
        for a in e.get("aliases", []):
            if a.get("dm") or a["type"] == "dm":
                continue
            al.append({"text": a["text"], "type": a["type"], "retired": bool(a.get("retired"))})
        p["aliases"] = al
        p["history"] = [{"at": h["at"][:10], "by": h["by"], "what": f"{h['op']} {h.get('field') or ''}".strip(), "old": h.get("old"), "new": h.get("new"), "why": h.get("public_why") or h.get("why", "")}
                        for h in e.get("history", []) if h.get("public") and (h["op"] in ("rename", "unlock") or (h["op"] == "set" and h.get("field") in IDENTITY_FIELDS + ("pronunciation",)))]
        out.append(p)
    return out


def export_md(d):
    pv = player_view(d)
    sea = d.get("scope") in (None, "demo_harbor")          # 20261104: other campaigns get their own header and none of the sea text
    L = [("# Player Canon" if sea else f"# {d.get('title') or d.get('scope')}: Player Canon"), "",
         "Player-safe directory of names. If a name is not here, you have not met it. Locked names do not change without the DM's say; (provisional) names are placeholders until he settles them.",
         "Regenerated by `canon export`; do not edit by hand. Last built: " + _now(), "",
         ]
    for kind, title in KIND_ORDER:
        rows = [p for p in pv if p["kind"] == kind]
        if not rows:
            continue
        L += [f"## {title}", "", "| Name | Id | Status | Race | Pronouns | Role | Also called | Dictation may write | Flags |", "|---|---|---|---|---|---|---|---|---|"]
        for p in rows:
            also = "; ".join(a["text"] + (" (old name)" if a["retired"] else "") for a in p["aliases"] if a["type"] not in ("pronunciation", "heard"))
            heard = "; ".join(a["text"] for a in p["aliases"] if a["type"] == "heard")
            flags = ", ".join(x for x in (("provisional" if p["provisional"] else ""), ("locked" if p["locked"] else ""), ("" if p["state"] == "active" else p["state"])) if x)
            L.append(f"| {p['name']} | {p['id']} | {p['status']} | {p['race'] or '-'} | {p['pronouns'] if p['pronouns'] not in ('', 'unset') else '-'} | {p['role'] or '-'} | {also or '-'} | {heard or '-'} | {flags or '-'} |")
        L.append("")
    notes = [p for p in pv if p["note"] or p["pronunciation"]]
    if notes:
        L += ["## Notes", ""]
        for p in notes:
            if p["pronunciation"]:
                L.append(f"- {p['name']}: pronounced \"{p['pronunciation']}\".")
            if p["note"]:
                L.append(f"- {p['name']}: {p['note']}")
        L.append("")
    hist = [(p, h) for p in pv for h in p["history"]]
    if hist:
        L += ["## Change history", "", "| Date | Who | Name | Change | Why |", "|---|---|---|---|---|"]
        for p, h in sorted(hist, key=lambda x: x[1]["at"]):
            ch = f"{h['what']}: {h['old']} -> {h['new']}" if h.get("old") not in (None, "") else f"{h['what']}: {h['new']}"
            L.append(f"| {h['at']} | {h['by']} | {p['name']} | {ch} | {h['why'] or '-'} |")
        L.append("")
    return "\n".join(L).rstrip() + "\n"


def leaks(d, text):
    """DM-only names/aliases that appear in a would-be player-visible text (a name that is ALSO a player-known name or alias is allowed)."""
    pub = set()
    for e in d["entries"].values():
        if e.get("player_known"):
            pub.add(norm(e.get("player_name") or e["name"]))
            pub.update(norm(a["text"]) for a in e.get("aliases", []) if not a.get("dm"))
    bad = []
    for e in d["entries"].values():
        if e.get("player_known"):
            continue
        for s in {e["name"], e.get("dm_name", "")} | {a["text"] for a in e.get("aliases", [])}:
            n = norm(s)
            if len(n) >= 4 and n not in pub and re.search(rf"(?<![a-z]){re.escape(n)}(?![a-z])", norm(text)):
                bad.append((e["id"], s))
    for e in d["entries"].values():
        if e.get("player_known"):
            for s in (e.get("dm_name"), *[a["text"] for a in e.get("aliases", []) if a.get("dm")]):
                if s and len(norm(s)) >= 4 and re.search(rf"(?<![a-z]){re.escape(norm(s))}(?![a-z])", norm(text)):
                    bad.append((e["id"], s))
    return bad


def export(sid=None, d=None):
    d = d or load(sid)
    md = export_md(d)
    bad = leaks(d, md)
    if bad:
        raise CanonError("PLAYER_CANON.md NOT written: DM-only names would leak: " + ", ".join(f"{s!r} ({i})" for i, s in bad[:8]))
    p = player_path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    _bak(p)
    with open(p, "w", encoding="utf8") as f:
        f.write(md)
    return p


# ----------------------------------------------------------------------------------------------------------------- CLI dispatch (shared by cli.py and __main__)
def dispatch(action, target=None, value=None, sid=None, **o):
    """-> dict {ok, summary, ...}.  o: by, reason, kind, status, race, gender, pronouns, role, type, remove, provisional, player_known, all, write, min_count."""
    sid = sid or default_scope()
    value = value or []
    by, reason = o.get("by") or "dm", o.get("reason") or ""

    def res(ok, summary, **kw):
        return dict({"ok": ok, "summary": summary}, **kw)
    try:
        if action == "check":
            fs = check(sid)
            w = [x for x in fs if x["sev"] == "warn"]
            return res(not w, "canon consistent" if not fs else f"{len(w)} drift warning(s), {len(fs) - len(w)} note(s)" + ("" if not w else ": " + "; ".join(x["msg"] for x in w[:6])), findings=fs)
        if action == "audit":
            rows = audit(sid, min_count=int(o.get("min_count") or 2))
            txt = "\n".join(f"- {r['name']} x{r['count']} ({', '.join(r['files'])})" for r in rows)
            ps = provisional_ship_audit(load(sid))
            txt += "\n\nProvisional ship names the player already knows (" + str(len(ps)) + "):\n" + ("\n".join(f"- {r['name']} ({r['id']}): {r['note']}" for r in ps) or "- none")
            if o.get("write"):
                p = os.path.join(sdir(sid), "_dm_only", f"CANON_AUDIT_AUTO_{time.strftime('%Y%m%d')}.md")
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "w", encoding="utf8").write(f"# Unregistered proper-name candidates ({_now()})\n\n" + txt + "\n")
            return res(True, f"{len(rows)} unregistered proper-name candidate(s)\n{txt}", candidates=rows, provisional_ships=ps)
        if action == "resolve":
            text = " ".join([target or ""] + list(value)).strip()
            if not text:
                return res(False, "usage: canon resolve \"<dictated text>\"")
            r = resolve(load(sid), text)
            lines = [f"{m['text']!r} -> {m['name']} ({m['id']}) {m['confidence']}" + (" NEEDS CONFIRMATION: " + "; ".join(m["reasons"]) if m["needs_confirmation"] else " ok") for m in r["matches"]]
            return res(True, "\n".join(lines) or "no registry names found in that text", matches=r["matches"], needs_confirmation=[m["text"] for m in r["needs_confirmation"]])
        d = load(sid)
        if action == "list":
            rows = [e for e in d["entries"].values() if (not o.get("kind") or e["kind"] == o["kind"]) and (not o.get("status") or e["status"] == o["status"])]
            return res(True, "\n".join(line(e) for e in rows), entries=[e["id"] for e in rows])
        if action == "export":
            return res(True, f"player-safe canon written to {export(sid, d)}")
        if not target:
            return res(False, f"canon {action} needs a target (id or name)")
        if action == "show":
            e = find(d, target, fuzzy=True)
            via = "" if norm(target) in (norm(e["name"]), e["id"]) else f"  (matched from {target!r}; run `canon resolve` to judge how sure that match is)"
            return res(True, line(e) + via, entry=e, sample_variants=variants(e["name"])[:24])
        if action == "variants":
            e = find(d, target, fuzzy=True)
            return res(True, ", ".join(variants(e["name"])), variants=variants(e["name"]), heard=[a["text"] for a in e["aliases"] if a["type"] == "heard"])
        if action == "add":
            if not value:
                return res(False, "usage: canon add <id> \"<Name>\" --kind K")
            kw = {k: o[k] for k in ("race", "gender", "pronouns", "role", "status") if o.get(k)}
            kw.update(provisional=bool(o.get("provisional")), player_known=bool(o.get("player_known")))
            e = add(d, sid, target, " ".join(value), o.get("kind") or "person", by=by, reason=reason, **kw)
        elif action == "rename":
            if not value:
                return res(False, "usage: canon rename <id> \"<New Name>\" --by owner --reason \"...\"")
            e, old = rename(d, sid, target, " ".join(value), by, reason)
        elif action == "alias":
            e = find(d, target)
            text = " ".join(value)
            if not text:
                return res(False, "usage: canon alias <id> \"<text>\" [--type heard] [--remove]")
            if o.get("remove"):
                before = len(e["aliases"]); e["aliases"] = [a for a in e["aliases"] if norm(a["text"]) != norm(text)]
                if len(e["aliases"]) == before:
                    return res(False, f"{e['id']} has no alias {text!r}")
                record(d, e, sid, by, reason, "alias-remove", "alias", text, None, public=False)
            else:
                if not add_alias(e, text, o.get("type") or "heard"):
                    return res(False, f"{e['id']} already has alias {text!r}")
                record(d, e, sid, by, reason, "alias", "alias", None, text, public=False)
        elif action == "set":
            if len(value) < 2:
                return res(False, "usage: canon set <id> <field> <value...>")
            e, _ = set_field(d, sid, target, value[0], " ".join(value[1:]), by, reason)
        elif action == "lock":
            e = lock(d, sid, target, by, reason)
        elif action == "unlock":
            e = unlock(d, sid, target, by, reason)
        else:
            return res(False, f"unknown canon action {action}")
        save(d, sid)
        try:
            export(sid, d)
        except (OSError, CanonError) as ex:
            return res(True, f"{action}: " + line(e) + f" (WARNING: player export skipped: {ex})", entry=e)
        drift = [x["msg"] for x in check(sid, d) if x["sev"] == "warn" and x.get("id") in (e["id"],)]
        return res(True, f"{action}: " + line(e), entry=e, engine_follow_up=(drift or None))
    except CanonError as ex:
        return res(False, f"ERROR: {ex}")


def main(argv=None):
    import argparse, sys
    p = argparse.ArgumentParser(prog="canon", description=__doc__.split("\n\n")[0])
    p.add_argument("action", choices=["list", "show", "variants", "add", "rename", "alias", "set", "lock", "unlock", "check", "audit", "export", "resolve"])
    p.add_argument("target", nargs="?"); p.add_argument("value", nargs="*")
    p.add_argument("--scope"); p.add_argument("--by"); p.add_argument("--reason"); p.add_argument("--kind"); p.add_argument("--status"); p.add_argument("--race"); p.add_argument("--gender")
    p.add_argument("--pronouns"); p.add_argument("--role"); p.add_argument("--type"); p.add_argument("--remove", action="store_true"); p.add_argument("--provisional", action="store_true")
    p.add_argument("--player-known", dest="player_known", action="store_true"); p.add_argument("--write", action="store_true"); p.add_argument("--min-count", dest="min_count", type=int, default=2)
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    r = dispatch(a.action, a.target, a.value, sid=a.scope, **{k: v for k, v in vars(a).items() if k not in ("action", "target", "value", "scope", "json")})
    print(json.dumps(r, ensure_ascii=False, indent=1, default=str) if a.json else r["summary"])
    return 0 if r["ok"] else 2


if __name__ == "__main__":
    import sys
    sys.exit(main())
