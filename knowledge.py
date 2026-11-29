#!/usr/bin/env python3.11
"""knowledge.py (FB-88): CONTEXT-DRIVEN KNOWLEDGE BUCKETS.  A knowledge / intelligence check (history, religion, arcana, nature, ...) is answered from a per-character
BUCKET mapped to LORE, never from generic D&D lore and never made up on the fly.

A bucket is a list of TOPICS.  Each topic has: its source (background / class / subclass / species / origin / oath / college / patron / deity), the lore ids it points to
(canon ids, lore/*.md files, `subclass:<id>` entries), a difficulty tier (common DC 10, uncommon 13, obscure 16, secret 19), the skills that may open it, and the one to
three FACTS the narrator may reveal on success.  A failed check returns NOTHING; a wide fail (missed by 5 or more) returns the topic's flagged FALSE MEMORY if it has one
(marked FALSE in DM-only output, plain in the player view: the character believes it).  `ask` does NOT roll: the narrator calls `check` and passes the total.
Improvised facts must be added first (`knowledge add`), as provisional.  Topics flagged `auto` are things the character simply knows (no check).

State: <scope dir>/knowledge.json (DM-only).  Seed: data/tables/knowledge_seed.json (`knowledge seed`).  Lore ids resolve through <scope>/lore/index.json when it exists,
else lore/<id>.md, else the canon registry, else `subclass:<id>` in data/tables/subclass_progressions.json; an id that does not resolve yet is reported `pending`
(graceful: the topic still works from its own facts).  Hidden-roster characters are never listed or answered player-side.
CLI (cli_voice.py): knowledge show|ask|add|seed|lore
"""
import os, re, sys, json, time

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
SEED_PATH = os.path.join(ENGINE_DIR, "data", "tables", "knowledge_seed.json")
SUBCLASS_TABLE = os.path.join(ENGINE_DIR, "data", "tables", "subclass_progressions.json")
FILE = "knowledge.json"
TIERS = {"common": 10, "uncommon": 13, "obscure": 16, "secret": 19}
KNOWLEDGE_SKILLS = ("history", "religion", "arcana", "nature")
WIDE_FAIL = 5
UNKNOWN = "no knowledge bucket for that character"


class KnowledgeError(Exception):
    pass


def _read(path, default):
    try:
        with open(path, encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def base_dir():
    import scope, dice
    sid = scope.active()
    return scope.scope_dir(sid) if sid else dice.data_dir()


def path():
    return os.path.join(base_dir(), FILE)


def load():
    d = _read(path(), None)
    if not isinstance(d, dict):
        d = {}
    d.setdefault("schema", 1)
    d.setdefault("buckets", {})
    d.setdefault("log", [])
    return d


def save(d):
    _write(path(), d)


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def norm(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s or "").lower()).strip("_")


def _hidden(cid):
    try:
        import voice
        return voice.is_dormant(cid)
    except Exception:
        return False


# ---------------------------------------------------------------- lore references (by id; graceful when the lore index does not exist yet)
def lore_status(lid):
    """-> {id, status: ok|pending, via}.  Never raises."""
    lid = str(lid)
    try:
        base = base_dir()
        idx = _read(os.path.join(base, "lore", "index.json"), None)
        if idx:
            items = idx.get("entries", idx) if isinstance(idx, dict) else idx
            if isinstance(items, dict) and lid in items:
                return {"id": lid, "status": "ok", "via": "lore/index.json"}
            if isinstance(items, list) and any((isinstance(x, dict) and x.get("id") == lid) or x == lid for x in items):
                return {"id": lid, "status": "ok", "via": "lore/index.json"}
        if os.path.exists(os.path.join(base, "lore", lid + ".md")):
            return {"id": lid, "status": "ok", "via": f"lore/{lid}.md"}
        reg = _read(os.path.join(base, "_dm_only", "canon_registry.json"), {})
        ents = reg.get("entries", reg) if isinstance(reg, dict) else {}
        if isinstance(ents, dict) and lid in ents:
            return {"id": lid, "status": "ok", "via": "canon registry"}
        if isinstance(ents, list) and any(isinstance(x, dict) and x.get("id") == lid for x in ents):
            return {"id": lid, "status": "ok", "via": "canon registry"}
        if lid.startswith("subclass:"):
            tab = _read(SUBCLASS_TABLE, None)
            sid = lid.split(":", 1)[1]
            if tab and sid in (tab.get("subclasses") or {}):
                return {"id": lid, "status": "ok", "via": "subclass_progressions.json"}
    except Exception:
        pass
    return {"id": lid, "status": "pending", "via": "not indexed yet (fall back to the topic's own facts)"}


# ---------------------------------------------------------------- seed / add
def seed(overwrite=False):
    src = _read(SEED_PATH, {}).get("buckets", {})
    d = load()
    added, kept = [], []
    for char, b in src.items():
        cur = d["buckets"].setdefault(char, {"topics": []})
        have = {t["id"] for t in cur["topics"]}
        for t in b.get("topics", []):
            if t["id"] in have and not overwrite:
                kept.append(f"{char}:{t['id']}")
                continue
            if t["id"] in have:
                cur["topics"] = [x for x in cur["topics"] if x["id"] != t["id"]]
            cur["topics"].append(json.loads(json.dumps(t)))
            added.append(f"{char}:{t['id']}")
    if added:
        d["log"].append({"ts": now(), "event": "seed", "n": len(added)})
        save(d)
    return {"added": len(added), "kept": len(kept)}


def add_topic(char, tid, title, tier="common", skills=(), facts=(), keywords=(), lore=(), source_kind="improvised", source_ref="", false=None, auto=False, by="dm"):
    """Record a new topic (PROVISIONAL until the DM confirms).  This is how an improvised fact gets into the bucket BEFORE it is narrated."""
    char = norm(char)
    tid = norm(tid)
    if tier not in TIERS:
        raise KnowledgeError(f"tier must be one of {', '.join(TIERS)}")
    facts = [f for f in facts if str(f).strip()]
    if not facts:
        raise KnowledgeError("at least one --fact is required")
    if len(facts) > 3:
        raise KnowledgeError("a topic holds one to three facts; split it into two topics")
    d = load()
    b = d["buckets"].setdefault(char, {"topics": []})
    if any(t["id"] == tid for t in b["topics"]):
        raise KnowledgeError(f"topic {tid!r} already exists for {char}")
    t = {"id": tid, "title": title or tid, "keywords": list(keywords) or [tid.replace("_", " ")], "source": {"kind": source_kind, "ref": source_ref}, "lore_ids": list(lore), "tier": tier,
         "skills": list(skills) or ["history"], "facts": facts, "false_memory": false, "auto": bool(auto), "status": "provisional", "note": f"added {now()} by {by}; the DM to confirm"}
    b["topics"].append(t)
    d["log"].append({"ts": now(), "event": "add", "char": char, "topic": tid, "by": by})
    save(d)
    return t


# ---------------------------------------------------------------- lookup
def bucket(char, dm=False):
    char = norm(char)
    if not dm and _hidden(char):
        return None
    b = load()["buckets"].get(char)
    return b


def dc_of(t):
    return int(t.get("dc") or TIERS.get(t.get("tier", "common"), 10))


def find_topic(b, query):
    """Topic by id, else best keyword/title overlap.  -> (topic|None, [candidates])."""
    q = norm(query)
    topics = b.get("topics", [])
    for t in topics:
        if t["id"] == q:
            return t, []
    stop = {"the", "and", "his", "her", "what", "about", "does", "know", "tell", "history", "religion", "arcana", "nature", "lore", "knows", "of", "who", "was", "are", "that"}
    words = {w for w in re.split(r"[^a-z0-9']+", str(query).lower()) if len(w) > 2 and w not in stop}
    scored = []
    for t in topics:
        hay = set(re.split(r"[^a-z0-9']+", " ".join([t["id"].replace("_", " "), t.get("title", "")] + list(t.get("keywords", []))).lower()))
        sc = 0
        for kw in t.get("keywords", []) + [t.get("title", "")]:
            kwl = str(kw).lower()
            if kwl and kwl in str(query).lower():
                sc += 3 + len(kwl.split())
        hits = len(words & hay)
        if sc or hits >= 2:
            sc += hits
            scored.append((sc, t))
    scored.sort(key=lambda x: -x[0])
    if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1], []
    return None, [t["id"] for _, t in scored[:5]]


def show(char, dm=False):
    b = bucket(char, dm)
    if b is None:
        raise KnowledgeError(UNKNOWN)
    rows = []
    for t in b["topics"]:
        r = {"id": t["id"], "title": t["title"], "tier": t["tier"], "dc": dc_of(t), "skills": t["skills"], "source": t["source"], "status": t.get("status", "locked"),
             "lore": [lore_status(x) for x in t.get("lore_ids", [])], "auto": bool(t.get("auto"))}
        if dm:
            r["facts"] = t["facts"]
            r["false_memory"] = t.get("false_memory")
            r["note"] = t.get("note", "")
        rows.append(r)
    return rows


def ask(char, query, skill=None, total=None, dc=None, dm=False):
    """Answer a knowledge question from the bucket.  Does NOT roll.  -> dict(found, outcome, facts, ...).
    outcome: needs_check (no total given) | success | fail | wide_fail | wrong_skill | auto | none."""
    char = norm(char)
    b = bucket(char, dm)
    if b is None:
        raise KnowledgeError(UNKNOWN)
    t, cands = find_topic(b, query)
    if not t:
        return {"found": False, "outcome": "none", "candidates": cands, "facts": [],
                "advice": "No bucket entry for that. Do NOT improvise lore. If the story needs it, add it first as provisional: `knowledge add <char> <topic_id> --title ... --tier ... --skills ... --fact \"...\"` (or write it to lore/ with a canon id), then ask again."}
    skill = norm(skill) if skill else None
    need = int(dc) if dc else dc_of(t)
    base = {"found": True, "topic": t["id"], "title": t["title"], "tier": t["tier"], "dc": need, "skills_allowed": t["skills"], "status": t.get("status", "locked"),
            "lore": [lore_status(x) for x in t.get("lore_ids", [])], "source": t["source"]}
    prov = t.get("status") == "provisional"
    if t.get("auto") and total is None:
        return {**base, "outcome": "auto", "facts": list(t["facts"]), "advice": "The character simply knows this; no check needed. Reveal only what the scene calls for."}
    if total is None:
        return {**base, "outcome": "needs_check", "facts": [], "advice": f"Call `check {char} {t['skills'][0]} --dc {need}` (any of {', '.join(t['skills'])} may open it), then ask again with --skill and --total."}
    if skill and skill not in [norm(s) for s in t["skills"]]:
        return {**base, "outcome": "wrong_skill", "facts": [], "advice": f"{skill} does not open this topic (allowed: {', '.join(t['skills'])}). Nothing is revealed."}
    total = int(total)
    if total >= need:
        return {**base, "outcome": "success", "facts": list(t["facts"]), "provisional": prov,
                "advice": "Reveal only these facts (paraphrase freely, add nothing)." + (" Provisional: the DM to confirm." if prov else "")}
    fm = t.get("false_memory")
    if fm and total <= need - WIDE_FAIL:
        return {**base, "outcome": "wide_fail", "facts": [fm], "false_memory": fm, "flagged_false": True,
                "advice": "FALSE MEMORY (wide fail): narrate it as the character's sincere belief; the facts below are WRONG. Let the story correct it later."}
    return {**base, "outcome": "fail", "facts": [], "advice": "Failed: the character recalls nothing useful. Reveal nothing; do not improvise."}


def view(res, dm):
    """Player view of an `ask` result: a false memory looks like any other success (the character believes it); DM-only markers are stripped."""
    if dm:
        return res
    out = {k: v for k, v in res.items() if k not in ("false_memory", "flagged_false", "advice", "note")}
    if res.get("outcome") == "wide_fail":
        out["outcome"] = "success"
    return out


# ---------------------------------------------------------------- hook text (cli.emit)
def hint_for_check(facts, who_default=""):
    """DM-only one-liner for a knowledge-skill `check`: points at `knowledge ask`."""
    for f in facts or []:
        if isinstance(f, dict) and f.get("type") in ("check", "CHECK") and norm(f.get("skill")) in KNOWLEDGE_SKILLS:
            who = f.get("who") or who_default
            return (f"KNOWLEDGE CHECK: do not improvise lore. After this roll run `knowledge ask {who} \"<topic>\" --skill {norm(f.get('skill'))} --total {f.get('total')}` "
                    f"and reveal only the facts it returns (FB-88, dm_loop 000an).")
    return None


def on_emit(ctx, command, raw_facts, out):
    """cli.emit hook: after a knowledge-skill `check`, add a DM-only hint.  Never raises, never writes."""
    try:
        if command != "check" or not (out or {}).get("ok", True) or not getattr(ctx.args, "dm", False):
            return
        h = hint_for_check(raw_facts)
        if h:
            out["knowledge_hint"] = {"type": "KNOWLEDGE_HINT", "dm_only": True, "text": h}
    except Exception:
        pass
