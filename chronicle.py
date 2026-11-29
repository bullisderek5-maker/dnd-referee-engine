#!/usr/bin/env python3.11
"""chronicle.py (FB-44): the living BOOK.  Turns the player-visible event log of a campaign scope into readable prose chapters.
  chronicle build [--scope S] [--since N|Nd] [--perspective pc|third] [--pov NAME] [--out PATH] [--publish] [--player-label]
  chronicle status [--scope S]
  chronicle note --text "..." [--tag reaction|romance|violence|banter|decision]   a player-visible beat the log did not capture (stored in chronicle/notes.jsonl, never in the event log)
  chronicle check --file PATH                                                    redaction check of any text
Output: data/world/campaigns/<scope>/chronicle/chronicle.md + .txt  (publish mode: chronicle.publish.md + .txt).
SOURCES (player-visible only): the player's logged intents (TRANSCRIPT, by=player), the narrator's published prose (NARRATION, kept VERBATIM), scene markers,
natural 20 / natural 1 beats, the calendar (day, season, moon), time gaps (connective bridges), and chronicle notes.  NEVER read: dm-flagged events, dm_only facts,
engine strips, _dm_only packs, crew_motives / offscreen files (their secret phrases are only used as a LEAK GUARD: a beat containing one is dropped).  No invented facts.
CONTENT DIALS (table-settings): dial_violence off|standard|vivid, dial_romance off|standard|sensual, dial_language off|standard|vivid.  HARD FLOOR: explicit sex acts are
ALWAYS faded to black at every setting (there is no explicit tier; romance tops out at 'sensual').  Publish mode clamps every dial to at most 'standard'.
Nothing here touches game state, dice or time."""
import json, os, re, datetime
import common, clock, scope, settings, eventlog

DIALS = {"violence": ("off", "standard", "vivid"), "romance": ("off", "standard", "sensual"), "language": ("off", "standard", "vivid")}
RANK = {"off": 0, "standard": 1, "vivid": 2, "sensual": 2}
WEEK = {"Mon": "Monday", "Tue": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday", "Fri": "Friday", "Sat": "Saturday", "Sun": "Sunday"}
FADE = "The scene fades to black."
FADE_ROM = "[The romance is left offstage.]"
FADE_VIO = "[The violence is left unseen.]"
MARKERS = (FADE, FADE_ROM, FADE_VIO)

EXPLICIT = re.compile(r"\b(sex|sexual(?:ly)?|intercourse|orgasm\w*|climax(?:es|ed)?|thrust(?:s|ing)?|penis|vagina\w*|genital\w*|cock|erection|erect|ejaculat\w*|cum|penetrat\w*|make love|made love|making love|blowjob|nipples?)\b", re.I)
SENSUAL = re.compile(r"\b(naked|nude|nudity|undress\w*|disrobe\w*|bare skin|bare[- ]chested|caress\w*|moan\w*|bed|bedchamber|sheets|unlac\w+|unbutton\w*|straddl\w+|grind\w*|writh\w+)\b", re.I)
ROM_ANY = re.compile(r"\b(kiss\w*|flirt\w*|lover|lovers|romanc\w*|embrac\w+|passion\w*|desire\w*|lips|seduc\w+|intimate|intimacy)\b", re.I)
GORE = re.compile(r"\b(viscera|entrails|intestin\w+|disembowel\w*|dismember\w*|decapitat\w+|behead\w*|severed|brains?|splatter\w*|gore|gory|eviscerat\w+|flayed|maggots?|bone[s]? (?:shatter\w*|splinter\w*|snap\w*)|spurt\w*|arterial|blood spray\w*|guts? spill\w*|mangled|pulped)\b", re.I)
VIOL_ANY = re.compile(r"\b(kill\w*|slay\w*|slain|stab\w*|slash\w*|blood\w*|bleed\w*|corpses?|cleave\w*|cleft|skewer\w*|impal\w+|murder\w*|dead bod\w+|gutted)\b", re.I)
STRONG = re.compile(r"\b(fuck\w*|cunts?|motherfuck\w*)\b", re.I)
MILD = re.compile(r"\b(shit\w*|damn\w*|goddamn\w*|hell|asses?|bitch\w*|bastards?|piss\w*|crap|arse)\b", re.I)

# Real-world names to redact from narration so they never bleed into the chronicle.
# Configure your own via env DND_REDACT_NAMES (comma-separated); the role placeholders are always included.
_REDACT_NAMES = [n.strip() for n in os.environ.get("DND_REDACT_NAMES", "").split(",") if n.strip()]
REAL_NAMES = re.compile(r"\b(" + "|".join([re.escape(n) for n in _REDACT_NAMES] + ["the DM", "the co-DM"]) + r")\b")
FAMILY_TERMS = re.compile(r"\b(kids?|children|child|daughters?|my son|his son|wife|toddler|babies|baby|husband)\b", re.I)
META_MARKERS = re.compile(r"(dm_only|_dm_only|crew_motives|offscreen\.json|offscreen_|needs_review|agent_executable|SOP-\d+)", re.I)


# ------------------------------------------------------------------ dials
def dials_from_settings():
    s = settings.load()
    return {k: s.get("dial_" + k, "standard") for k in DIALS}


def publish_dials(d):
    """Publish mode: every dial at most 'standard' (a lower dial stays lower)."""
    return {k: (v if RANK.get(v, 1) <= 1 else "standard") for k, v in d.items()}


def split_sentences(text):
    return [x for x in re.split(r"(?<=[.!?])\s+", text.strip()) if x]


def apply_dials(text, dials):
    """Paragraph-wise wrapper around the sentence filter (keeps paragraph breaks)."""
    return "\n\n".join(x for x in (_apply_dials(q, dials) for q in re.split(r"\n\s*\n", text)) if x)


def _apply_dials(text, dials):
    """Sentence-level content filter.  Order: explicit (always faded) > romance > violence; then language masking inside surviving sentences."""
    rom, vio, lang = dials.get("romance", "standard"), dials.get("violence", "standard"), dials.get("language", "standard")
    out = []

    def put(s):
        if s in MARKERS and out and out[-1] == s:
            return
        out.append(s)
    for s in split_sentences(text):
        if EXPLICIT.search(s):
            put(FADE)
        elif rom == "off" and (SENSUAL.search(s) or ROM_ANY.search(s)):
            put(FADE_ROM)
        elif rom == "standard" and SENSUAL.search(s):
            put(FADE)
        elif vio == "off" and (GORE.search(s) or VIOL_ANY.search(s)):
            put(FADE_VIO)
        elif vio == "standard" and GORE.search(s):
            put(FADE_VIO)
        else:
            put(s)
    res = " ".join(out)
    if lang == "off":
        res = STRONG.sub("[...]", MILD.sub("[...]", res))
    elif lang == "standard":
        res = STRONG.sub(lambda m: m.group(0)[0] + "*" * (len(m.group(0)) - 1), res)
    return res


# ------------------------------------------------------------------ perspective
_IRREG = {"is": "are", "has": "have", "does": "do", "goes": "go", "was": "were", "doesn't": "don't", "isn't": "aren't", "hasn't": "haven't"}


def _deinflect(v):
    lo = v.lower()
    if lo in _IRREG:
        r = _IRREG[lo]
    elif lo.endswith("ies") and len(lo) > 4:
        r = lo[:-3] + "y"
    elif lo.endswith(("sses", "shes", "ches", "xes", "zes", "oes")):
        r = lo[:-2]
    elif lo.endswith("s") and not lo.endswith(("ss", "us", "is")):
        r = lo[:-1]
    else:
        r = lo
    return r.capitalize() if v[:1].isupper() else r


_CHAIN = re.compile(r"((?:\band|\bthen|,|;)\s+)([a-z]{3,}s)\b(?=\s+(?:the|a|an|your|his|her|its|their|to|over|into|toward|towards|below|on|up|out|back|it|them|aboard|down|off|from|with|for|at|in|through|across|why|how|what|that|alone|together|quietly|silently|stealthily|carefully|ahead|forward|closer|inside|again|next|slowly|quickly)\b)")


def second_person(text, pov="the hero"):
    """Close second person for sentences about the point-of-view character: 'the hero scans the quay.' -> 'You scan the quay.'"""
    name = re.escape(pov)
    out = []
    for s in split_sentences(text):
        if not re.search(r"\b" + name + r"\b", s):
            out.append(s); continue
        s = re.sub(r"\b" + name + r"(?: )?'s\b", "your", s)
        s = re.sub(r"\b" + name + r"(?: )?,", "you,", s)
        s = re.sub(r"\b" + name + r"(?: )?\s+([A-Za-z']+)", lambda m: "you " + _deinflect(m.group(1)), s, count=1)
        s = re.sub(r"\b" + name + r"(?: )?\b", "you", s)
        s = re.sub(r"\b(he|He)\s+([a-z']+)", lambda m: ("You " if m.group(1) == "He" else "you ") + _deinflect(m.group(2)), s)
        s = _CHAIN.sub(lambda m: m.group(1) + _deinflect(m.group(2)), s)
        s = re.sub(r"\bhimself\b", "yourself", s); s = re.sub(r"\bhis\b", "your", s); s = re.sub(r"\bhim\b", "you", s)
        out.append(s[:1].upper() + s[1:])
    return " ".join(out)


# ------------------------------------------------------------------ leak guard / redaction
def dm_secret_phrases(sid):
    """Strings from DM-only files used ONLY to refuse a beat that contains one (never read into output)."""
    sd = scope.scope_dir(sid)
    out = []

    def walk(o, keys, on=False):
        if isinstance(o, dict):
            for k, v in o.items():
                walk(v, keys, on or k in keys)
        elif isinstance(o, list):
            for v in o:
                walk(v, keys, on)
        elif isinstance(o, str) and on and len(o) >= 30:
            out.append(o.lower())
    for fn, keys in (("crew_motives.json", {"true_motive", "breaking_point", "plot_hooks", "tells", "raises", "lowers"}), ("offscreen.json", {"what_happened"})):
        try:
            walk(json.load(open(os.path.join(sd, fn), encoding="utf8")), keys)
        except Exception:
            pass
    return out


def redaction_check(text, dm_phrases=()):
    """List of violations in a text meant for publication (empty = clean)."""
    v = []
    for m in REAL_NAMES.finditer(text):
        v.append(f"real name: {m.group(0)}")
    for m in FAMILY_TERMS.finditer(text):
        v.append(f"family/child term: {m.group(0)}")
    for m in META_MARKERS.finditer(text):
        v.append(f"engine/DM marker: {m.group(0)}")
    low = text.lower()
    for p in dm_phrases:
        if p in low:
            v.append("DM-only phrase leaked: " + p[:40])
    for k, rx in (("explicit", EXPLICIT), ("gore", GORE), ("strong language", STRONG)):
        if rx.search(text):
            v.append(f"content above publish dial: {k}: {rx.search(text).group(0)}")
    return v


def publish_scrub(text, player_label=False):
    t = re.sub(r"\s*\([^)]*" + REAL_NAMES.pattern + r"[^)]*\)", "", text)
    out = []
    for s in split_sentences(t):
        if FAMILY_TERMS.search(s) or (_REDACT_NAMES and REAL_NAMES.search(s)):
            continue
        if REAL_NAMES.search(s):
            if not player_label:
                continue
            s = REAL_NAMES.sub("the player", s)
        out.append(s)
    return " ".join(out)


# ------------------------------------------------------------------ sources
def chron_dir(sid):
    d = os.path.join(scope.scope_dir(sid), "chronicle")
    os.makedirs(d, exist_ok=True)
    return d


def _notes(sid):
    p = os.path.join(chron_dir(sid), "notes.jsonl")
    out = []
    if os.path.exists(p):
        for l in open(p, encoding="utf8"):
            try:
                out.append(json.loads(l))
            except Exception:
                pass
    return out


def add_note(sid, text, tag="note"):
    sd = scope.scope_dir(sid)
    after_n = 0
    try:
        after_n = json.load(open(os.path.join(sd, "events", "meta.json"), encoding="utf8")).get("n", 0)
    except Exception:
        pass
    rec = {"after_n": after_n, "tag": tag, "text": text.strip(), "at": datetime.datetime.now().isoformat(timespec="seconds"), "seq": len(_notes(sid))}
    with open(os.path.join(chron_dir(sid), "notes.jsonl"), "a", encoding="utf8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def _open_events(sid):
    root = os.path.join(scope.scope_dir(sid), "events")
    if not os.path.exists(os.path.join(root, "meta.json")):
        return None
    return eventlog.EventLog(root=root)


def collect_beats(events, notes):
    """-> sorted list of beats {key, n, g, kind, text, place?}.  Player-visible sources only."""
    beats, g, place, seq = [], 0, None, 0
    if events is not None:
        for ev in events.events():
            d = ev.get("d") or {}
            if ev.get("dm") or (isinstance(d, dict) and d.get("dm_only")):
                continue
            eg = ev.get("g")
            if isinstance(eg, (int, float)) and eg > g:
                g = int(eg)
            k, n = ev["k"], ev["n"]
            if k == "TRANSCRIPT" and d.get("txt") and d.get("by") == "player":
                t = re.sub(r"\s*\([^)]*\)", "", d["txt"]).strip()
                if t:
                    beats.append({"key": (n, 0, 0), "n": n, "g": g, "kind": "choice", "text": t, "place": place})
            elif k == "NARRATION" and d.get("txt") and not re.match(r"\s*(RETRACTION|OOC|TABLE TALK)\b", d["txt"]):
                beats.append({"key": (n, 0, 0), "n": n, "g": g, "kind": "prose", "text": d["txt"].strip(), "place": place})
            elif k == "SCENE" and d.get("place") and not d.get("encounter_end"):
                place = str(d["place"]).replace("_", " ")
                beats.append({"key": (n, 0, 0), "n": n, "g": g, "kind": "scene", "text": "", "place": place})
            elif k == "ROLL" and re.match(r"^([A-Z]{3}) (check|save)\b", str(d.get("c_") or "")) and d.get("dice"):
                ab = {"STR": "Strength", "DEX": "Dexterity", "CON": "Constitution", "INT": "Intelligence", "WIS": "Wisdom", "CHA": "Charisma"}.get(d["c_"][:3], d["c_"][:3])
                die = d["dice"][0]
                x = str(d.get("x") or "")
                nat = (min(die) if "kl" in x else max(die)) if len(die) > 1 else die[0]
                what = "save" if " save" in d["c_"][:8] else "check"
                if nat == 20:
                    beats.append({"key": (n, 0, 0), "n": n, "g": g, "kind": "roll", "text": f"Fortune answered: a natural twenty on the {ab} {what}.", "place": place})
                elif nat == 1:
                    beats.append({"key": (n, 0, 0), "n": n, "g": g, "kind": "roll", "text": f"Fortune turned: a natural one on the {ab} {what}.", "place": place})
    for i, nt in enumerate(notes):
        beats.append({"key": (nt.get("after_n", 0), 1, i), "n": nt.get("after_n", 0), "g": None, "kind": "note", "text": nt["text"], "tag": nt.get("tag"), "place": None})
    beats.sort(key=lambda b: b["key"])
    cur = 0
    for b in beats:                                   # notes (g None) inherit the running game time
        if b["g"] is None:
            b["g"] = cur
        cur = max(cur, b["g"])
    return beats



# ------------------------------------------------------------------ chat-log primary source
ENGINE_STRIP = re.compile(r"(?m)^`ENGINE ·[^\n]*`\s*$")
_STAMP = re.compile(r"ENGINE · (\d{1,2} [A-Z][a-z]+)(?:, year \d+)?(?:, (\d{1,2}:\d{2}))?")
_BLOCK = re.compile(r"(?m)^### (NARRATOR|OWNER)  \(([^)]*)\)\n")


META_PARA = re.compile(r"(\bengine\b|dm[- _]only|\bwired\b|pregame|activation|no-dice|dice mode|table[- ]settings|crew-motives|crew-pay|\bFB-\d+|SOP-\d+|\.py\b|\bcli\b|backup|background (?:agent|build)|\bautopilot\b|\bchronicle\b|\bhit points?\b|\bHP\b|\bDC \d|\bstat block|\bcommand\b|\bscript\b|\bnarrator\b)", re.I)


def chat_files(sid):
    d = os.path.join(scope.scope_dir(sid), "chat_logs")
    if not os.path.isdir(d):
        return []
    return sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith("_player_visible.md"))


def parse_chat(text):
    """Player-visible chat thread -> beats.  NARRATOR blocks holding an `ENGINE ·` strip are in-game narration (strip removed, prose kept verbatim);
    other NARRATOR blocks are out-of-game talk and are dropped.  A OWNER block is kept as a choice only when the next narrator block is in-game narration."""
    parts = _BLOCK.split(text)
    blocks = [(parts[i], parts[i + 1], parts[i + 2]) for i in range(1, len(parts) - 2, 3)]
    out, date, stamp = [], None, None
    for i, (who, ts, body) in enumerate(blocks):
        body = body.strip()
        if who == "NARRATOR":
            m = _STAMP.search(body)
            if not ENGINE_STRIP.search(body) and not m:
                continue
            if m:
                date, stamp = m.group(1), (m.group(2) or stamp)
            prose = ENGINE_STRIP.sub("", body)
            prose = re.sub(r"(?m)^\s*---\s*$", "", prose)
            prose = "\n\n".join(q for q in re.split(r"\n\s*\n", prose) if not META_PARA.search(q))   # table-talk paragraphs inside an in-game block
            prose = re.sub(r"\n{3,}", "\n\n", prose).strip()
            if prose:
                out.append({"kind": "prose", "text": prose, "date": date, "stamp": stamp, "ts": ts})
        else:
            if "artifact-content" in body or "Summary:" in body or len(body) > 1200 or META_PARA.search(body) or re.search(r"\b(build note|compaction)\b", body, re.I):
                continue
            nxt = next((b for b in blocks[i + 1:] if b[0] == "NARRATOR"), None)
            if nxt and (ENGINE_STRIP.search(nxt[2]) or _STAMP.search(nxt[2])):
                out.append({"kind": "choice", "text": body, "date": date, "stamp": stamp, "ts": ts})
    for n, b in enumerate(out):
        b["n"] = n
    return out


def collect_chat_beats(sid):
    beats = []
    for f in chat_files(sid):
        beats += parse_chat(open(f, encoding="utf8").read())
    return beats


def _gap_bridge(gap):
    if gap < 15 * 60:
        return ""
    if gap < 2 * 3600:
        return "A little while later."
    if gap < 8 * 3600:
        return "Some hours later."
    return "Later that day."


# ------------------------------------------------------------------ build
def build(sid=None, since=None, perspective="pc", pov="the hero", out=None, publish=False, player_label=False, events=None, dials=None, write=True, use_chat=True):
    sid = sid or scope.active()
    if not sid:
        raise ValueError("no active scope; pass --scope")
    if perspective not in ("pc", "third"):
        raise ValueError("perspective must be pc or third")
    ev = events if events is not None else _open_events(sid)
    chat = bool(use_chat and events is None and chat_files(sid))
    beats = collect_beats(ev, _notes(sid)) if not chat else []
    since_n = since_day = None
    if since is not None:
        s = str(since)
        if s.endswith("d") and s[:-1].isdigit():
            since_day = int(s[:-1])
        elif s.isdigit():
            since_n = int(s)
        else:
            raise ValueError("--since takes an event number (123) or a game day index (247d)")
    d = dict(dials or dials_from_settings())
    if publish:
        d = publish_dials(d)
    phrases = dm_secret_phrases(sid)
    dropped = 0
    chapters, cur_ch, last_g, last_place, scene_open = [], None, None, None, False
    if chat:                                   # the saved player-visible chat thread is the PRIMARY prose source (FB-44b)
        cb = collect_chat_beats(sid)
        first = next((b["date"] for b in cb if b["date"]), None)
        for b in cb:
            b["date"] = b["date"] or first
        for i, nt in enumerate(_notes(sid)):
            cb.append({"kind": "note", "text": nt["text"], "date": cb[-1]["date"] if cb else None, "stamp": None, "n": 10 ** 6 + i})
        stamp_prev = None
        for b in cb:
            if since_n is not None and b["n"] <= since_n:
                continue
            text = b["text"]
            low = text.lower()
            if any(p in low for p in phrases):
                dropped += 1; continue
            if publish:
                text = publish_scrub(text, player_label)
            text = apply_dials(text, d)
            if b["kind"] == "choice":
                text = "*" + text.replace("\n", " ").strip() + "*" if text else text
            if not text:
                continue
            if cur_ch is None or cur_ch["label"] != b["date"]:
                cur_ch = {"label": b["date"] or "Opening", "date": None, "scenes": []}
                chapters.append(cur_ch); stamp_prev = "\0"
            if b["stamp"] != stamp_prev and b["stamp"]:
                cur_ch["scenes"].append({"head": b["stamp"], "beats": []}); stamp_prev = b["stamp"]
            elif not cur_ch["scenes"]:
                cur_ch["scenes"].append({"head": "Opening", "beats": []})
            cur_ch["scenes"][-1]["beats"].append({"kind": b["kind"], "text": text, "n": b["n"]})
    for b in ([] if chat else beats):
        if since_n is not None and b["n"] <= since_n:
            continue
        di = int(b["g"] // clock.DAY)
        if since_day is not None and di < since_day:
            continue
        if b["kind"] == "scene":
            last_place = b["place"]; scene_open = False
            continue
        low = b["text"].lower()
        if any(p in low for p in phrases):
            dropped += 1; continue
        text = b["text"]
        if publish:
            text = publish_scrub(text, player_label)
        text = apply_dials(text, d)
        if b["kind"] == "choice" and perspective == "pc":
            text = second_person(text, pov)
        if not text:
            continue
        if cur_ch is None or cur_ch["day"] != di:
            dt = clock.date_of(b["g"])
            cur_ch = {"day": di, "date": dt, "scenes": []}
            chapters.append(cur_ch); scene_open = False; last_g = None
        bridge = _gap_bridge(b["g"] - last_g) if last_g is not None else ""
        if not scene_open or bridge in ("Some hours later.", "Later that day."):
            dt = clock.date_of(b["g"])
            cur_ch["scenes"].append({"head": dt["part"].capitalize() + ", " + dt["time"] + (" - " + last_place if last_place else ""), "beats": []})
            scene_open = True
        sc = cur_ch["scenes"][-1]
        if sc["beats"] and sc["beats"][-1]["text"] == text:
            continue
        if bridge and last_g is not None:
            sc["beats"].append({"kind": "bridge", "text": bridge, "n": b["n"]})
        sc["beats"].append({"kind": b["kind"], "text": text, "n": b["n"]})
        last_g = b["g"]
    title = (scope.registry().get(sid) or {}).get("title") or sid
    md, txt = render(title, chapters, perspective, d, publish)
    res = {"source": "chat_log" if chat else "event_log", "scope": sid, "chapters": len(chapters), "beats": sum(len(s["beats"]) for c in chapters for s in c["scenes"]), "dropped_dm_only": dropped,
           "perspective": perspective, "dials": d, "publish": publish}
    if publish:
        viol = redaction_check(txt, phrases)
        res["redaction_violations"] = viol
        if viol:
            res["ok"] = False
            return res
    if write:
        base = out or os.path.join(chron_dir(sid), "chronicle" + (".publish" if publish else "") + (f".since-{since}" if since is not None else "") + ".md")
        base = os.path.splitext(base)[0]
        os.makedirs(os.path.dirname(base) or ".", exist_ok=True)
        open(base + ".md", "w", encoding="utf8").write(md)
        open(base + ".txt", "w", encoding="utf8").write(txt)
        res["files"] = [base + ".md", base + ".txt"]
        if since is None and not out:
            common.atomic_write_json(os.path.join(chron_dir(sid), "state.json"), dict(res, built_at=datetime.datetime.now().isoformat(timespec="seconds"),
                                    last_n=beats[-1]["n"] if beats else 0))
    res["ok"] = True
    return res


def render(title, chapters, perspective, dials, publish):
    md = [f"# {title}", "", f"*A chronicle, told {'in the second person' if perspective == 'pc' else 'in the third person'}.*" +
          ("" if publish else f"  *(dials: violence {dials['violence']}, romance {dials['romance']}, language {dials['language']})*"), ""]
    tx = [title.upper(), ""]
    for i, c in enumerate(chapters, 1):
        dt = c["date"]
        if dt is None:
            h = f"Chapter {i}: {c['label']}"
            md += [f"## {h}", ""]; tx += [h, ""]
        else:
            h = f"Chapter {i}: {dt['label'].split(', year')[0]}"
            intro = f"It is {WEEK.get(dt['weekday'], dt['weekday'])}, in the {dt['season']} of year {dt['year']}, and the moon is {dt['moon']}."
            md += [f"## {h}", "", f"*{intro}*", ""]
            tx += [h, intro, ""]
        for s in c["scenes"]:
            if not s["beats"]:
                continue
            md += [f"### {s['head']}", ""]
            tx += [s["head"], ""]
            for b in s["beats"]:
                if b["kind"] == "bridge":
                    md += [f"*{b['text']}*", ""]; tx += [b["text"], ""]
                else:
                    md += [b["text"] + ("" if publish else f" <!-- beat n={b['n']} {b['kind']} -->"), ""]
                    tx += [b["text"], ""]
    return "\n".join(md).rstrip() + "\n", "\n".join(tx).rstrip() + "\n"


def status(sid=None):
    sid = sid or scope.active()
    if not sid:
        raise ValueError("no active scope; pass --scope")
    p = os.path.join(scope.scope_dir(sid), "chronicle", "state.json")
    st = json.load(open(p, encoding="utf8")) if os.path.exists(p) else None
    ev = _open_events(sid)
    last = 0
    try:
        last = json.load(open(os.path.join(scope.scope_dir(sid), "events", "meta.json"), encoding="utf8")).get("n", 0)
    except Exception:
        pass
    return {"scope": sid, "built": st, "event_log_last_n": last, "stale": bool(st is None or st.get("last_n", 0) < last) if ev is not None else False,
            "notes": len(_notes(sid)), "dials": dials_from_settings()}


def auto_on_close(sess):
    """Close-out hook (activate.run_deactivate): regenerate the PRIVATE chronicle.  Never raises, never touches game state."""
    try:
        sid = scope.active()
        if not sid or settings.get("chronicle_auto") != "on":
            return None
        return build(sid, perspective=settings.get("chronicle_perspective"), events=sess.events)
    except Exception:
        return None
