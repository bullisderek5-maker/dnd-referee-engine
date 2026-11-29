#!/usr/bin/env python3.11
"""lore.py: LORE LOCK (the DM, 2026-11-04). Deities, patrons and other named powers have ONE lore file; the narrator speaks of them ONLY from it.

WHY: names and facts about gods and patrons drift over a long campaign.  a companion's deity is the The sea patron (canon id sea_patron) and the hero's patron is the
Kraken-Sovereign (kraken_sovereign): both LOCKED.  Anything not in the lore file is not canon.  New facts are added to the lore file FIRST and stay
PROVISIONAL until the DM confirms them.

FILES (per campaign scope, under <data>/world/campaigns/<scope>/lore/):
  <id>.md       the lore file (human readable; the narrator reads this)
  index.json    canon id -> {file, name, kind, locked, facts: [{id, text, status: confirmed|provisional, added, by}]}
Derived (never hand-edited): the facts list is rebuilt from the .md on `seed`; `add` appends to BOTH the .md (section 'Provisional additions') and the index.

CLI (also `cli.py lore ...`):
  lore list                                   every entry, locked flag, counts of confirmed/provisional facts
  lore show <id>                              the lore file text + fact statuses
  lore add <id> --fact "..." [--provisional]  append a fact (default: provisional until the DM confirms; --confirm marks confirmed, needs --by owner)
  lore confirm <id> <fact#> --by owner        promote a provisional fact
  lore check "<narration text>"               ADVISORY (DM-only): deity/patron/ship names in the text with no lore/canon entry, or only an approximate match to a locked name
  lore seed                                   (re)build index.json from the existing lore/*.md files (keeps statuses already recorded)
Narrator rule: before narrating a god, patron or ship by name run `lore show <id>`; after drafting, run `lore check "<text>"` and fix every flag.
"""
import json, os, re, time

SCOPE_DEFAULT = "demo_harbor"
FACT_HEADS = ("facts", "fixed facts")
PROV_HEAD = "## Provisional additions (not canon until the DM confirms)"
NAME_RX = r"((?:[Tt]he\s+)?[A-Z][\w'’-]+(?:\s+(?:of\s+)?(?:the\s+)?[A-Z][\w'’-]+){0,3})"
DEITY_CUES = re.compile(r"(?:\b(?:god|goddess|deity|patron|saint|divinity)\s+(?:of\s+[\w ]{2,25}?,?\s+)?(?:named\s+|called\s+)?|\b(?:prays?|prayed|praying)\s+to\s+|\bworship(?:s|ped|ping)?\s+|\bin the name of\s+|\bblessed by\s+|\bswears? by\s+|\bpatron,?\s+)" + NAME_RX)
SHIP_CUES = re.compile(r"\b(?:ship|sloop|cog|brig|brigantine|cutter|galleon|boat|schooner|ketch|vessel)\s+(?:named\s+|called\s+)?(the\s+[A-Z][\w'’-]+(?:[ -][A-Z][\w'’-]+){0,3})")
COMMON = {"I", "He", "She", "It", "They", "We", "You", "The", "A", "An", "His", "Her", "Their", "Our", "My", "Your", "This", "That", "God", "Gods", "Goddess"}


def _canon():
    import canon
    return canon


def _scope(sid=None):
    return sid or _canon().default_scope()


def lore_dir(sid=None):
    return os.path.join(_canon().sdir(_scope(sid)), "lore")


def index_path(sid=None):
    return os.path.join(lore_dir(sid), "index.json")


def _now():
    return time.strftime("%Y-%m-%d %H:%M")


def _bak(path):
    b = f"{path}.bak-{time.strftime('%Y%m%d')}-lore"
    if os.path.exists(path) and not os.path.exists(b):
        import shutil
        shutil.copy2(path, b)


def load(sid=None):
    try:
        with open(index_path(sid), encoding="utf8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"schema": 1, "scope": _scope(sid), "entries": {}}


def save(d, sid=None):
    p = index_path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    _bak(p)
    d["updated"] = _now()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as f:
        json.dump(d, f, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def parse_facts(md):
    """Bullet lines in every section except 'Open slots'.  'Provisional additions' bullets are provisional unless the line says '(confirmed by the DM'."""
    out, sect = [], "confirmed"
    for ln in md.splitlines():
        if ln.startswith("## "):
            h = ln[3:].strip().lower()
            sect = "provisional" if h.startswith("provisional additions") else (None if h.startswith("open slots") else "confirmed")
            continue
        if sect and ln.lstrip().startswith("- "):
            tx = ln.lstrip()[2:].strip()
            out.append({"text": tx, "status": "confirmed" if (sect == "confirmed" or "(confirmed by owner" in tx.lower()) else "provisional"})
    return out


def _title(md, fallback):
    m = re.match(r"#\s+(.+?)(?:\s*\(|,|$)", md.strip().splitlines()[0]) if md.strip() else None
    return m.group(1).strip() if m else fallback


def seed(sid=None):
    """Build/refresh index.json from lore/*.md.  Existing fact statuses are kept; locked flags come from the canon registry when present, else from 'LOCKED' in the title."""
    sid = _scope(sid)
    d = load(sid)
    d["scope"] = sid
    ld = lore_dir(sid)
    reg = None
    try:
        reg = _canon().load(sid) if _canon().has_registry(sid) else None
    except Exception:
        reg = None
    n = 0
    for fn in sorted(os.listdir(ld)) if os.path.isdir(ld) else []:
        if not fn.endswith(".md") or ".bak" in fn:
            continue
        eid = fn[:-3]
        md = open(os.path.join(ld, fn), encoding="utf8").read()
        old = d["entries"].get(eid, {})
        olds = {f["text"]: f for f in old.get("facts", [])}
        facts = []
        for i, f in enumerate(parse_facts(md), 1):
            prev = olds.get(f["text"])
            facts.append({"id": i, "text": f["text"], "status": "confirmed" if (f["status"] == "confirmed" or (prev and prev["status"] == "confirmed")) else "provisional", "added": (prev or {}).get("added", _now()), "by": (prev or {}).get("by", "seed")})
        ent = reg["entries"].get(eid) if reg else None
        first = md.strip().splitlines()[0] if md.strip() else ""
        d["entries"][eid] = {"file": f"lore/{fn}", "name": (ent["name"] if ent else _title(md, eid)), "kind": (ent["kind"] if ent else old.get("kind", "")),
                             "locked": bool(ent and ent.get("locked")) or ("LOCKED" in first.upper()), "facts": facts}
        n += 1
    save(d, sid)
    return d, n


def _ensure(sid):
    d = load(sid)
    if not d["entries"]:
        d, _ = seed(sid)
    return d


def _entry(d, who):
    k = re.sub(r"[^a-z0-9]+", "_", str(who).lower()).strip("_")
    if k in d["entries"]:
        return k, d["entries"][k]
    for kk, e in d["entries"].items():
        if re.sub(r"[^a-z0-9]+", "_", e["name"].lower()).strip("_") in (k, k.replace("the_", "", 1)):
            return kk, e
    raise KeyError(f"no lore entry {who!r}; known: {', '.join(d['entries']) or '(none)'}")


def _create_entry(d, eid, sid):
    """`lore add` for an id with no index entry: allowed when the canon id exists.  Registers an existing lore/<id>.md, else starts a new file."""
    CN = _canon()
    reg = CN.load(sid) if CN.has_registry(sid) else None
    ent = reg["entries"].get(eid) if reg else None
    if not ent:
        raise KeyError(f"no lore entry {eid!r} and no canon id of that name; run `canon add` first")
    fn = f"{eid}.md"
    path = os.path.join(lore_dir(sid), fn)
    os.makedirs(lore_dir(sid), exist_ok=True)
    if os.path.exists(path):
        seed(sid)
        d.clear(); d.update(load(sid))
        if eid in d["entries"]:
            return eid, d["entries"][eid]
    else:
        with open(path, "w", encoding="utf8") as f:
            f.write(f"# {ent['name']} (lore file; created {time.strftime('%Y-%m-%d')}, nothing confirmed yet)\nCanon id: {eid}. Rule: speak of this ONLY from the facts below; new facts go here first and stay provisional until the DM confirms.\n")
    d["entries"][eid] = {"file": f"lore/{fn}", "name": ent["name"], "kind": ent["kind"], "locked": bool(ent.get("locked")), "facts": []}
    return eid, d["entries"][eid]


def add_fact(eid, text, sid=None, provisional=True, by="dm"):
    sid = _scope(sid)
    d = _ensure(sid)
    try:
        k, e = _entry(d, eid)
    except KeyError:
        k, e = _create_entry(d, eid, sid)
    text = " ".join(str(text).split())
    if not text:
        raise ValueError("a fact needs text")
    if any(re.sub(r"\s*\((?:provisional|confirmed)[^)]*\)$", "", f["text"]).lower() == text.lower() for f in e["facts"]):
        raise ValueError("that fact is already in the lore file")
    if not provisional and str(by).lower() != "owner":
        raise ValueError("only the DM (--by owner) can add a CONFIRMED fact; use --provisional")
    p = os.path.join(lore_dir(sid), os.path.basename(e["file"]))
    _bak(p)
    md = open(p, encoding="utf8").read()
    if not provisional:
        raise ValueError("confirmed adds go through `lore confirm` after a provisional add")
    if PROV_HEAD not in md:
        md = md.rstrip("\n") + "\n\n" + PROV_HEAD + "\n"
    else:
        md = md.rstrip("\n") + "\n"
    md += f"- {text} (provisional, {time.strftime('%Y-%m-%d')}, by {by})\n"
    with open(p, "w", encoding="utf8") as f:
        f.write(md)
    e["facts"].append({"id": len(e["facts"]) + 1, "text": f"{text} (provisional, {time.strftime('%Y-%m-%d')}, by {by})", "status": "provisional", "added": _now(), "by": by})
    save(d, sid)
    return k, e["facts"][-1]


def confirm_fact(eid, n, sid=None, by=""):
    sid = _scope(sid)
    if str(by).lower() != "owner":
        raise ValueError("only the DM can confirm a lore fact (--by owner)")
    d = _ensure(sid)
    k, e = _entry(d, eid)
    f = next((x for x in e["facts"] if x["id"] == int(n)), None)
    if not f:
        raise ValueError(f"{k} has no fact #{n}")
    f["status"] = "confirmed"
    p = os.path.join(lore_dir(sid), os.path.basename(e["file"]))
    _bak(p)
    md = open(p, encoding="utf8").read()
    md = md.replace("- " + f["text"], "- " + re.sub(r"\s*\(provisional,[^)]*\)$", "", f["text"]) + f" (confirmed by the DM {time.strftime('%Y-%m-%d')})", 1)
    open(p, "w", encoding="utf8").write(md)
    f["text"] = re.sub(r"\s*\(provisional,[^)]*\)$", "", f["text"]) + f" (confirmed by the DM {time.strftime('%Y-%m-%d')})"
    save(d, sid)
    return k, f


def _loose(a, b):
    n = lambda s: re.sub(r"[^a-z0-9]", "", re.sub(r"^the\s+", "", s.lower()))
    return n(a) == n(b)


def _lore_text(d, eid, sid):
    """Lower-cased text of the entry's lore file ('' if none): a canon alias written in the lore file is a sanctioned epithet, not a mishearing."""
    e = d["entries"].get(eid)
    try:
        return open(os.path.join(lore_dir(sid), os.path.basename(e["file"])), encoding="utf8").read().lower() if e else ""
    except OSError:
        return ""


def check(text, sid=None):
    """Advisory flags for narration.  -> {"flags": [{kind, text, severity, msg}], "clear": [...]}.  Never blocks; DM-only."""
    sid = _scope(sid)
    CN = _canon()
    d = _ensure(sid)
    flags, ok, seen = [], [], set()
    reg = CN.load(sid) if CN.has_registry(sid) else None
    spans = []
    if reg:
        r = CN.resolve(reg, text, min_conf=0.5)
        for m in r["matches"]:
            e = reg["entries"][m["id"]]
            relevant = e["kind"] in ("deity", "ship", "boat") or m["id"] in d["entries"]
            if not relevant:
                continue
            spans.append(m["text"].lower())
            canon_name = e["name"]
            has_lore = m["id"] in d["entries"]
            locked = bool(e.get("locked"))
            lore_txt = _lore_text(d, m["id"], sid)
            exact = _loose(m["text"], canon_name) or any(_loose(m["text"], a["text"]) and not a.get("retired") and (a["type"] != "heard" or a["text"].lower() in lore_txt) for a in e.get("aliases", []))
            body = re.sub(r"^[Tt]he\s+", "", m["text"])
            if not exact and (not any(c.isupper() for c in body) or body.lower() in canon_name.lower().split()):
                continue                                    # lowercase run of ordinary words, or a bare fragment of the name (e.g. 'Deep'): noise
            if not exact:
                flags.append({"kind": "approximate", "text": m["text"], "id": m["id"], "severity": "high" if locked else "medium",
                              "msg": f"{m['text']!r} only approximately matches {'LOCKED ' if locked else ''}{canon_name!r} ({m['id']}, conf {m['confidence']}); use the exact name {canon_name!r}"})
            elif e["kind"] == "deity" and not has_lore:
                flags.append({"kind": "no_lore", "text": m["text"], "id": m["id"], "severity": "medium", "msg": f"{canon_name!r} is a deity in canon but has no lore file; write lore/{m['id']}.md before narrating them"})
            else:
                ok.append({"text": m["text"], "id": m["id"], "name": canon_name, "lore": has_lore})
            seen.add(m["id"])
    for rx, what in ((DEITY_CUES, "deity/patron"), (SHIP_CUES, "ship")):
        for m in rx.finditer(text):
            nm = m.group(1).strip().rstrip(".,;:")
            if not nm or nm in COMMON or nm.split()[0] in COMMON and len(nm.split()) == 1:
                continue
            low = nm.lower()
            if any(low in s or s in low for s in spans):
                continue
            hit = None
            if reg:
                for e in reg["entries"].values():
                    if _loose(nm, e["name"]) or any(_loose(nm, a["text"]) for a in e.get("aliases", [])):
                        hit = e; break
            if hit and (hit["id"] in d["entries"] or what == "ship"):
                continue
            if hit:
                flags.append({"kind": "no_lore", "text": nm, "id": hit["id"], "severity": "medium", "msg": f"{nm!r} is in canon ({hit['id']}) but has no lore file"})
            else:
                flags.append({"kind": "unknown", "text": nm, "id": None, "severity": "medium",
                              "msg": f"{what} name {nm!r} has no lore/canon entry: do not invent; add it with `canon add` and `lore add` (provisional) first, or drop the name"})
            spans.append(low)
    return {"flags": flags, "clear": ok, "checked_entries": sorted(d["entries"])}


def dispatch(action, target=None, value=None, sid=None, **o):
    sid = _scope(sid)
    value = list(value or [])
    res = lambda ok, s, **kw: dict({"ok": ok, "summary": s}, **kw)
    try:
        if action == "seed":
            d, n = seed(sid)
            return res(True, f"lore index rebuilt: {n} entr{'y' if n == 1 else 'ies'} ({', '.join(d['entries'])})", entries=list(d["entries"]))
        d = _ensure(sid)
        if action == "list":
            rows = []
            for k, e in d["entries"].items():
                c = sum(1 for f in e["facts"] if f["status"] == "confirmed"); p = len(e["facts"]) - c
                rows.append(f"{k}: {e['name']} [{e.get('kind') or '?'}]{' LOCKED' if e.get('locked') else ''}  {c} confirmed / {p} provisional  ({e['file']})")
            return res(True, "\n".join(rows) or "no lore entries (run `lore seed`)", entries=list(d["entries"]))
        if action == "show":
            k, e = _entry(d, target or "")
            md = open(os.path.join(lore_dir(sid), os.path.basename(e["file"])), encoding="utf8").read()
            return res(True, md, id=k, entry=e)
        if action == "add":
            fact = o.get("fact") or " ".join(value)
            k, f = add_fact(target or "", fact, sid, provisional=not o.get("confirm"), by=o.get("by") or "dm")
            return res(True, f"{k}: fact #{f['id']} added as PROVISIONAL (not canon until the DM confirms): {f['text']}", fact=f)
        if action == "confirm":
            k, f = confirm_fact(target or "", value[0] if value else 0, sid, o.get("by") or "")
            return res(True, f"{k}: fact #{f['id']} CONFIRMED", fact=f)
        if action == "check":
            text = " ".join([target or ""] + value).strip()
            if not text:
                return res(False, "usage: lore check \"<narration text>\"")
            r = check(text, sid)
            lines = [f"[{x['severity']}] {x['msg']}" for x in r["flags"]]
            return res(not r["flags"], ("lore check: " + (f"{len(lines)} flag(s) (advisory, DM-only)\n" + "\n".join(lines) if lines else "no deity/patron/ship name problems found")), **r)
        return res(False, f"unknown lore action {action}")
    except KeyError as ex:
        return res(False, f"ERROR: {ex.args[0] if ex.args else ex}")
    except (ValueError, OSError) as ex:
        return res(False, f"ERROR: {ex}")


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="lore", description=__doc__.split("\n\n")[0])
    p.add_argument("action", choices=["list", "show", "add", "confirm", "check", "seed"])
    p.add_argument("target", nargs="?"); p.add_argument("value", nargs="*")
    p.add_argument("--scope"); p.add_argument("--fact"); p.add_argument("--provisional", action="store_true"); p.add_argument("--confirm", action="store_true"); p.add_argument("--by"); p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    r = dispatch(a.action, a.target, a.value, sid=a.scope, fact=a.fact, confirm=a.confirm, by=a.by)
    print(json.dumps(r, ensure_ascii=False, indent=1, default=str) if a.json else r["summary"])
    return 0 if r["ok"] else 2


if __name__ == "__main__":
    import sys
    sys.exit(main())
