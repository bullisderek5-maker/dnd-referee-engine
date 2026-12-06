#!/usr/bin/env python3.11
"""kit_index.py (DM Engine #8, the Curious Director; GENERAL, every campaign): THE PARTY ABILITY DATABASE.  Every character in the campaign's party
(PCs and companions) knows every other character's profile, sheet and kit through this index, so advice can name who does what with which ability.

Per member (party.json):
  profile   class, subclass, level, the the level-up lens rule lens blend, background, play style (public sheet/profile fields; for SEALED characters
            (director_mix.json `sealed_characters`) species, background and profile text are never read)
  kit       every move from movesets.moveset() (live sheets: attacks, features, spells, cantrips, gated moves marked locked) + sheet extras:
            proficient skills / expertise (with the bonus), wild shape FORMS (sheet wild_shape.forms), equipment ITEMS, feature moves
            listed on the sheet (moves / moves_l6).  Each entry carries tags (council_styles.json ability_tags) used by the war council.
  usage     how often each entry has been USED: mentions in the campaign event log (player transcripts, narration, ACT/CHECK records) +
            the in-game turns the weekly scrub attributed to this campaign (data/players/_cache/kit_mentions.json).  "never used" = 0.
Exclusions: lens `random` (a companion's DM-only rotating spells) is never offered; locked moves (e.g. a voice gate) are listed `available: False`.
Pure reader: no state, no dice.  CLI: python3.11 kit_index.py [--scope SID] [--who ID] [--underused N] [--json]"""
import json, os, re, sys

import curious_profile as CP

KIT_KINDS = ("attack", "spell", "cantrip", "feature", "skill", "form", "item")
_CACHE = {}


def styles():
    return CP.table("council_styles.json")


def sealed_ids(sid):
    sc = CP.table(CP.MIX_TABLE).get("sealed_characters") or {}
    root = CP.alias_of(sid) or sid
    return set(sc.get(sid) or []) | set(sc.get(root) or [])


def tags_for(text):
    t = (text or "").lower()
    out = []
    for tag, words in styles()["ability_tags"].items():
        if any(w in t for w in words):
            out.append(tag)
    return out


def _clean(name):
    n = re.sub(r"^(Cast|Attack x2:|Attack:)\s*", "", name or "").strip()
    return n


def match_keys(entry):
    """Words that count as a USE of this entry in free text."""
    n = _clean(entry["name"])
    base = re.split(r"[(:/]| - | \+\d", n)[0].strip()
    keys = {base.lower()} if len(base) > 3 else set()
    if entry["kind"] == "skill":
        keys.add(base.lower())
    if entry["kind"] == "form":
        keys.add(base.lower())
    return {k for k in keys if k and k not in ("attack", "cast", "move up")}


def _roster_cfg(sid, who):
    try:
        import levelup as LU
        r = LU.load_roster(CP.alias_of(sid) if not os.path.exists(CP.common.static_path("world", "campaigns", sid, "levelup_roster.json")) and CP.alias_of(sid) else sid)
        k, c = LU.resolve(r, who)
        return k, c or {}, LU
    except Exception:
        return who, {}, None


def _sheet(cfg, LU):
    try:
        return LU._read(LU._abs(cfg["sheet"])) if cfg.get("sheet") and LU else {}
    except Exception:
        return {}


def _root(sid):
    if os.path.exists(CP.common.static_path("world", "campaigns", sid, "movesets.json")):
        return sid
    return CP.alias_of(sid) or sid


def member_kit(sid, m, g=None):
    """-> (profile, [entries]) for one party member."""
    try:                                    # optional: live movesets (not bundled); without it the kit comes from the sheet
        import movesets as MS
    except ImportError:
        MS = None
    root = _root(sid)
    sealed = m["id"] in sealed_ids(sid) or m["sys_id"] in sealed_ids(sid)
    entries = []
    ms = None
    for who in (m["id"], m["sys_id"]):
        try:
            ms = MS.moveset(who, root, g=g or {}) if MS else None
        except Exception:
            ms = None
        if ms:
            break
    key, cfg, LU = _roster_cfg(root, m["id"])
    sheet = _sheet(cfg, LU)
    for mv in (ms or {}).get("moves") or []:
        if mv.get("lens") in (CP.load(sid).get("council") or {}).get("exclude_lenses", ["random"]):
            continue
        entries.append({"who": m["id"], "name": mv["move"], "kind": mv.get("kind") or "feature", "economy": mv.get("economy"), "lens": mv.get("lens"),
                        "available": not mv.get("locked"), "locked": mv.get("locked"), "source": "moveset"})
    have = {e["name"].lower() for e in entries}
    for mv in (sheet.get("moves") or []) + (sheet.get("moves_l6") or []):
        nm = mv.get("name") if isinstance(mv, dict) else str(mv)
        if nm and nm.lower() not in have:
            entries.append({"who": m["id"], "name": nm, "kind": "feature", "economy": (mv.get("econ") if isinstance(mv, dict) else None), "lens": "sheet",
                            "available": True, "source": "sheet moves"})
            have.add(nm.lower())
    skills = sheet.get("skills") or {}
    exp = {str(x).lower() for x in (sheet.get("expertise") or [])} if isinstance(sheet.get("expertise"), list) else set()
    for sk in sheet.get("skills_prof") or []:
        sk0 = str(sk).lower().replace(" ", "_")
        bonus = skills.get(sk0)
        label = sk0.replace("_", " ").title()
        entries.append({"who": m["id"], "name": f"{label}" + (f" +{bonus}" if isinstance(bonus, int) and bonus >= 0 else ""), "kind": "skill", "economy": "Out of combat",
                        "lens": "skill" + (" (expertise)" if sk0 in exp or label.lower() in exp else ""), "available": True, "source": "sheet skills"})
    ws = sheet.get("wild_shape") if isinstance(sheet.get("wild_shape"), dict) else {}
    for f in ws.get("forms") or []:
        nm = f.get("name") if isinstance(f, dict) else str(f)
        entries.append({"who": m["id"], "name": f"Wild Shape: {nm}", "kind": "form", "economy": "Bonus Action", "lens": "wild shape",
                        "available": True, "source": "sheet wild_shape.forms", "detail": (f.get("speeds") if isinstance(f, dict) else "")})
    for it in (sheet.get("equipment") or [])[:24]:
        if isinstance(it, str) and len(it) < 140:
            entries.append({"who": m["id"], "name": it.split(" (")[0], "kind": "item", "economy": "Free", "lens": "item", "available": True, "source": "sheet equipment"})
    for e in entries:
        e["tags"] = tags_for(e["name"] + " " + (e.get("lens") or "") + " " + (e.get("detail") or ""))
        if e["kind"] in ("attack",) and "strike" not in e["tags"]:
            e["tags"].append("strike")
        if e["kind"] == "form":
            e["tags"] = sorted(set(e["tags"]) | {"scout", "mobility"})
    blend = None
    try:
        blend = LU.blend_of(cfg) if (cfg and LU) else None
    except Exception:
        blend = None
    prof = {"id": m["id"], "name": m["name"], "kind": m["kind"], "owner": m.get("owner"), "control": m.get("control"), "scene": m.get("scene"),
            "class": cfg.get("class") or sheet.get("class"), "subclass": cfg.get("subclass") or sheet.get("subclass"),
            "level": sheet.get("current_level") or sheet.get("level"),
            "blend": ({"primary": blend.get("primary"), "secondary": blend.get("secondary"), "situational": blend.get("situational") or []} if blend else None),
            "lenses": sorted({e["lens"] for e in entries if e.get("lens") and e["lens"] not in ("item", "skill", "sheet", "basics", "spells", "features")}),
            "sealed": sealed}
    if not sealed:
        prof["background"] = sheet.get("background") if isinstance(sheet.get("background"), str) else None
        pp = _profile_doc(root, m)
        if pp.get("play_style"):
            prof["play_style"] = pp["play_style"]
    return prof, entries


def _profile_doc(root, m):
    """Public profile fields (play_style, temperament, backstory) for NON-sealed characters only.  `secret` / `agenda` are never read."""
    base = CP.common.static_path("..", "pcs", "campaign_sheets", root, "companions")
    for nm in (m["id"], m["sys_id"], (m["name"] or "").split()[0].lower(), (m["name"] or "").replace("'", "").split()[-1].lower()):
        p = os.path.join(base, f"{nm}_profile.json")
        if os.path.exists(p):
            try:
                d = json.load(open(p, encoding="utf8"))
                return {k: d.get(k) for k in ("play_style", "temperament", "backstory") if isinstance(d.get(k), str)}
            except Exception:
                return {}
    return {}


def build(sid=None, g=None, present_only=False):
    """-> {scope, members:{id: profile}, kit:[entries with uses]}.  present_only: members whose scene is the leader's scene (not at camp)."""
    sid = sid or CP.active_scope()
    mem = CP.party(sid)
    if present_only:
        lead = CP.leader(sid)
        lscene = next((m["scene"] for m in mem if m["id"] == lead), "main")
        mem = [m for m in mem if m.get("scene") in (lscene, "main") and m.get("control") != "camp"]
    members, kit = {}, []
    for m in mem:
        try:
            prof, entries = member_kit(sid, m, g)
        except Exception as e:
            prof, entries = {"id": m["id"], "name": m["name"], "kind": m["kind"], "error": repr(e)}, []
        members[m["id"]] = prof
        kit += entries
    uses = usage(sid, kit)
    for e in kit:
        e["uses"] = uses.get((e["who"], e["name"]), 0)
    return {"scope": sid, "members": members, "kit": kit}


def _texts(sid):
    """Free texts that record play in this campaign: player transcripts + narration + ACT/CHECK refs from the event log."""
    root = CP.common.static_path("world", "campaigns", _root(sid), "events")
    out = []
    if not os.path.isdir(root):
        return out
    try:
        import eventlog
        L = eventlog.EventLog(root)
        for ses in L.sessions():
            for ev in L.events(ses):
                d = ev.get("d") or {}
                k = ev.get("k")
                if k in ("TRANSCRIPT", "NARRATION") and d.get("txt"):
                    out.append((ev.get("a"), d["txt"]))
                elif k in ("ACT", "CHECK"):
                    out.append((ev.get("a"), " ".join(str(d.get(x, "")) for x in ("ft", "attack", "skill", "spell", "move")).replace("_", " ")))
    except Exception:
        pass
    return out


def usage(sid, kit, texts=None, mention_cache=None):
    """-> {(who, name): count}.  A use is a mention of the entry's key in a text that also names the character (or is the character's own
    record), plus the scrub's per-campaign mention counts."""
    texts = _texts(sid) if texts is None else texts
    if mention_cache is None:
        try:
            mention_cache = json.load(open(os.path.join(CP.players_dir(), "_cache", "kit_mentions.json"), encoding="utf8")).get(_root(sid)) or {}
        except Exception:
            mention_cache = {}
    names = {}
    for m in CP.party(sid):
        toks = {m["id"].split("_")[0], (m["sys_id"] or "").split("_")[0]} | {t.lower() for t in (m["name"] or "").replace("'", " ").split() if len(t) > 2}
        names[m["id"]] = {t.lower() for t in toks if t}
    out = {}
    low = [((a or "").lower(), t.lower()) for a, t in texts]
    for e in kit:
        keys = match_keys(e)
        if not keys:
            continue
        rx = re.compile(r"\b(?:" + "|".join(re.escape(k) for k in keys) + r")\b")
        who_toks = names.get(e["who"], set())
        n = 0
        for a, t in low:
            if not rx.search(t):
                continue
            if a and any(tok in a for tok in who_toks):
                n += 1
            elif any(re.search(rf"\b{re.escape(tok)}\b", t) for tok in who_toks):
                n += 1
        n += int(mention_cache.get(f"{e['who']}|{_clean(e['name']).lower()}", 0))
        out[(e["who"], e["name"])] = n
    return out


def underused(idx, n=8, who=None, kinds=None):
    """Least-used available entries (ties broken by name for determinism)."""
    ks = [e for e in idx["kit"] if e["available"] and (who is None or e["who"] == who) and (kinds is None or e["kind"] in kinds)
          and e["kind"] != "item"]
    ks.sort(key=lambda e: (e["uses"], e["who"], e["name"]))
    return ks[:n]


def has(idx, who, name):
    return any(e["who"] == who and e["name"] == name for e in idx["kit"])


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope")
    ap.add_argument("--who")
    ap.add_argument("--underused", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    idx = build(a.scope)
    if a.json:
        print(json.dumps(idx, indent=1, default=str))
    elif a.underused:
        for e in underused(idx, a.underused, a.who):
            print(f"{e['uses']:>3}  {idx['members'][e['who']]['name']}: {e['name']} [{e['kind']}, {e.get('lens')}] tags={','.join(e['tags'])}")
    else:
        for mid, p in idx["members"].items():
            ks = [e for e in idx["kit"] if e["who"] == mid]
            print(f"{p['name']} ({p.get('kind')}, {p.get('owner')}): {p.get('class')} {p.get('subclass') or ''} L{p.get('level')} "
                  f"blend={((p.get('blend') or {}).get('primary'))}; {len(ks)} kit entries, {sum(1 for e in ks if e['uses'] == 0)} never used")
