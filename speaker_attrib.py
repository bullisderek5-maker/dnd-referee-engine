#!/usr/bin/env python3.11
"""speaker_attrib.py (the Curious Director; GENERAL, every campaign): WHOSE CHOICE IS THIS?  Splits a terminal turn between two
players with a confidence score: the HOST (whose computer and terminal it is) and a GUEST who plays at the same keyboard and hops in and
out.  Many of the guest's choices arrive RELAYED in the host's dictation ("<the guest's fighter> punches the guy on the high ground"), so
the label is the LENS OWNER (whose play choice or preference a segment expresses), not who held the keyboard.  Player ids, names, cues and
character aliases come from data/players/roster.json (see data/players/README.md); without a roster nothing is attributed.

Order of evidence, per sentence segment (data/players/roster.json):
  1. explicit cue     the roster's `cues_self` patterns ("<name>:", "this is <name>", "<name>'s turn", "<name> wants ...")   conf 0.95
  2. character owner  the segment's subject is a character whose party.json `owner` is that player (the guest's PC = guest; the host's
                      PC and every companion = host); a companion being DIRECTED ("<companion>, go scout") is the owner's choice conf 0.70-0.88
  3. continuity       a pronoun-led segment right after an attributed one ("He moves on to the next guy")                       conf x0.85
  4. style            the host's fingerprint (a long dictated monologue, engine/build directives) by rule; a learned word-style model
                      for both players that fires ONLY once each player has >= `style_min_examples` labeled examples (explicit cues +
                      corrections), and only past `style_min_logodds`                                                           conf 0.60-0.80
  else "unknown".  Never guessed: below `segment_min_conf` a segment stays unknown; a turn below `turn_min_conf` is unknown.
Corrections: data/players/attribution_corrections.json (a pointer {f, l, seg?, who} overrides; `phrases` adds nicknames).
Pure reader: no state, no dice.  CLI: python3.11 speaker_attrib.py "text" [--scope SID]"""
import json, math, os, re, sys

import curious_profile as CP

PLAYERS = ("host", "guest")
PRONOUN_LEAD = re.compile(r"^\s*(he|she|they|his|her|their|him|then|and then|so he|so she|after that|also)\b", re.I)
ACTION_AFTER = re.compile(r"^(?:'s|’s|\s+is|\s+will|\s+wants|\s+would|\s+gonna|\s+going|\s+rolls|\s+attacks|\s+uses|\s+casts|\s+moves|\s+does|"
                          r"\s+goes|\s+turns|\s+looks|\s+takes|\s+says|\s+asks|\s+tries|\s+can|\s+should|\s+needs|\s+gets|\s+just|\s+immediately|,)", re.I)
FIRST_PERSON = re.compile(r"^\s*(?:i|i'm|i'll|i've|my|me|we|we're|let's|let me)\b", re.I)
HOST_DIRECTIVE = re.compile(r"\b(log this|flag this|make sure|i want you to|the engine|engine note|background agent|build note|game engine|"
                             r"double check|go ahead and|pause (?:this|all)|prep (?:for|and)|load (?:in|last)|close out)\b", re.I)
STYLE_WORDS = ("okay", "all right", "alright", "like", "gonna", "fucking", "basically", "i think", "so", "um", "uh", "yeah", "right", "just",
               "kind of", "i mean", "dude", "bro", "bruh", "lol", "dang", "wait", "hey")


DEFAULT_ROSTER = {"schema": 1, "players": {"host": {"name": "Host", "cues_self": []}, "guest": {"name": "Guest", "cues_self": []}},
                  "aliases": {}, "campaign_words": {},
                  "thresholds": {"segment_min_conf": 0.7, "turn_min_conf": 0.6, "style_min_logodds": 2.5, "mixed_min_share": 0.2}}


def roster(path=None):
    """data/players/roster.json (see data/players/README.md); a missing file = the neutral default (no cues, nothing attributed by name)."""
    for p in (path, os.path.join(CP.players_dir(), "roster.json"), CP.common.static_path("players", "roster.json")):
        if p and os.path.exists(p):
            return json.load(open(p, encoding="utf8"))
    return json.loads(json.dumps(DEFAULT_ROSTER))


def corrections(path=None):
    p = path or os.path.join(CP.players_dir(), "attribution_corrections.json")
    try:
        return json.load(open(p, encoding="utf8"))
    except (FileNotFoundError, ValueError):
        return {"corrections": [], "phrases": {}}


def live_scopes():
    """Campaigns with their own party file (the ownership sources)."""
    out = []
    for sid in CP.registry():
        if os.path.exists(CP.common.static_path("world", "campaigns", sid, "party.json")):
            out.append(sid)
    return out


class Attributor:
    """Build once per run (compiles the name and cue patterns); attribute(text) per turn."""

    def __init__(self, scopes=None, roster_obj=None, corrections_obj=None):
        self.ro = roster_obj or roster()
        self.co = corrections_obj or corrections()
        self.th = dict({"segment_min_conf": 0.7, "turn_min_conf": 0.6, "style_min_logodds": 2.5, "mixed_min_share": 0.25,
                        "style_min_examples": 15}, **(self.ro.get("thresholds") or {}))
        self.cues = {p: [re.compile(c, re.I) for c in (self.ro["players"].get(p) or {}).get("cues_self", [])] for p in PLAYERS}
        self.names = []                                             # (regex, char_id, owner, scope)
        self.char_owner = {}
        self.char_meta = {}                                         # cid -> {owner, control, kind, leader_owner}
        seen = set()
        for sid in scopes or live_scopes():
            mem = CP.party(sid)
            lead = CP.leader(sid)
            lead_owner = next((m["owner"] for m in mem if m["id"] == lead), None)
            ids = {}
            for m in mem:
                if not m.get("owner"):
                    continue
                self.char_owner[m["id"]] = m["owner"]
                self.char_meta[m["id"]] = {"owner": m["owner"], "control": m.get("control"), "kind": m.get("kind"), "leader_owner": lead_owner}
                for tok in {m["id"].split("_")[0], (m["sys_id"] or "").split("_")[0]} | set((m["name"] or "").replace("'", " ").split()):
                    tok = (tok or "").strip("'\"").lower()
                    if len(tok) > 2 and tok not in ("the", "of"):
                        ids[tok] = m["id"]
            for a, tgt in ((self.ro.get("aliases") or {}).get(sid) or {}).items():
                if isinstance(tgt, dict):
                    if tgt["to"] in self.char_owner:
                        key = (a, tgt["to"], True)
                        if key not in seen:
                            seen.add(key)
                            self.names.append((re.compile(rf"\b{re.escape(a)}\b"), tgt["to"], self.char_owner[tgt["to"]], sid))
                    continue
                if tgt in self.char_owner:
                    ids[a.lower()] = tgt
            for tok, cid in ids.items():
                key = (tok, cid, False)
                if key in seen:
                    continue
                seen.add(key)
                self.names.append((re.compile(rf"\b{re.escape(tok)}(?:'s|’s)?\b", re.I), cid, self.char_owner[cid], sid))
        for ph, who in (self.co.get("phrases") or {}).items():
            self.names.append((re.compile(rf"\b{re.escape(ph)}\b", re.I), "phrase:" + ph, who, None))
        self.pointer = {(c.get("f"), int(c.get("l", 0)), c.get("seg")): c.get("who") for c in self.co.get("corrections") or []}
        self.style = None

    # ---------------------------------------------------------------- segments
    @staticmethod
    def segments(text):
        parts = re.split(r"(?<=[.!?])\s+|\n+", (text or "").strip())
        return [p.strip() for p in parts if p and p.strip()]

    def _cue(self, seg):
        found = []
        for p in PLAYERS:
            for rx in self.cues[p]:
                m = rx.search(seg)
                if m:
                    found.append((m.start(), p))
                    break
        if not found:
            return None
        found.sort()
        if len({p for _, p in found}) > 1:
            return {"who": found[0][1], "conf": 0.75, "why": "cue (both named; first wins)"}
        return {"who": found[0][1], "conf": 0.95, "why": "explicit cue"}

    def mentions(self, seg):
        out = []
        for rx, cid, owner, sid in self.names:
            for m in rx.finditer(seg):
                out.append((m.start(), m.end(), cid, owner))
        out.sort()
        return out

    def _owner(self, seg):
        ms = self.mentions(seg)
        if not ms:
            return None
        ev = [self._mention_owner(seg, m) for m in ms]
        owners = {o for o, _, _ in ev if o}
        first = ev[0]
        lead_words = len(seg[: ms[0][0]].split())
        acting = bool(ACTION_AFTER.match(seg[ms[0][1]:]))
        if len(owners) == 1:
            o = next(iter(owners))
            best = max((x for x in ev if x[0] == o), key=lambda x: x[1])
            conf = best[1] if (lead_words <= 8 or acting) else best[1] - 0.14
            return {"who": o, "conf": round(conf, 3), "why": best[2]}
        if first[0] and lead_words <= 5 and acting:
            return {"who": first[0], "conf": round(first[1] - 0.16, 3), "why": first[2] + " (several characters named)"}
        return {"who": None, "conf": 0.0, "why": "characters of both players named"}

    DIRECT = re.compile(r"^(?:,|\s+(?:i want you|you|go|take|stay|hold|keep|open|scout|watch|use|cast|follow|bring|search|help)\b)", re.I)
    OBJECT_BEFORE = re.compile(r"\b(?:to|with|at|on|for|about|from|towards?|over|behind|beside|near|of|shadow|follow|find|ask)\s+$", re.I)
    DIRECT_BEFORE = re.compile(r"\b(?:have|let|tell|order|orders|bring|send|get|ask)\s+$", re.I)

    def _mention_owner(self, seg, m):
        """-> (player|None, conf, why) for one character mention.  A PC run by the engine but owned by a player who is not the campaign's
        leader is weak evidence: when the leader's player is the one at the table he directs that PC too.  Directing an engine-run character
        ('<companion>, take the tavern', 'have <companion> hover over him') is the leader player's choice.  An engine-run COMPANION owned by the
        host (party.json) is never guest evidence, and orders to it are the host's."""
        start, end, cid, owner = m
        meta = self.char_meta.get(cid) or {}
        directed = bool(self.DIRECT.match(seg[end:])) or bool(self.DIRECT_BEFORE.search(seg[:start]))
        if directed and meta.get("control") == "player":
            return owner, 0.6, f"{cid} is addressed or directed by someone (weak)"
        if self.OBJECT_BEFORE.search(seg[:start]) and not directed:
            return owner, 0.6, f"{cid} is the object, not the actor (weak)"
        if meta.get("control") not in (None, "player") and meta.get("leader_owner"):
            if directed:
                return meta["leader_owner"], 0.8, f"{cid} directed (engine-run; the leader's player directs)"
            if meta["owner"] != meta["leader_owner"]:
                return meta["owner"], 0.62, f"owner of {cid} (engine-run PC: weak)"
        return owner, 0.88, f"owner of {cid}"

    # ---------------------------------------------------------------- style
    @staticmethod
    def style_features(text):
        t = " " + (text or "").lower() + " "
        wc = len(t.split())
        f = {f"len:{'s' if wc < 12 else 'm' if wc < 40 else 'l' if wc < 120 else 'xl'}": 1}
        for w in STYLE_WORDS:
            if re.search(rf"\b{re.escape(w)}\b", t):
                f["w:" + w] = 1
        if "?" in t:
            f["q"] = 1
        if re.search(r"\bi\b", t):
            f["first_person"] = 1
        return f

    def train_style(self, labeled):
        """labeled: [(text, who)] from explicit cues and corrections only.  Naive Bayes with Laplace smoothing; inactive until every player
        has style_min_examples examples."""
        cnt = {p: {} for p in PLAYERS}
        n = {p: 0 for p in PLAYERS}
        for text, who in labeled:
            if who not in PLAYERS:
                continue
            n[who] += 1
            for k in self.style_features(text):
                cnt[who][k] = cnt[who].get(k, 0) + 1
        self.style = {"cnt": cnt, "n": n, "active": all(n[p] >= self.th["style_min_examples"] for p in PLAYERS)}
        return self.style

    def _style(self, text):
        wc = len(text.split())
        if wc >= 80 or (HOST_DIRECTIVE.search(text) and wc >= 25):
            return {"who": "host", "conf": 0.74 if wc >= 80 else 0.7, "why": "style: the host's long dictation / engine directive"}
        st = self.style
        if not st or not st["active"]:
            return None
        feats = self.style_features(text)
        lo = 0.0
        for k in feats:
            pd = (st["cnt"]["host"].get(k, 0) + 1) / (st["n"]["host"] + 2)
            pm = (st["cnt"]["guest"].get(k, 0) + 1) / (st["n"]["guest"] + 2)
            lo += math.log(pd / pm)
        if abs(lo) < self.th["style_min_logodds"]:
            return None
        who = "host" if lo > 0 else "guest"
        return {"who": who, "conf": round(min(0.8, 0.5 + abs(lo) / 20), 3), "why": f"style model (log-odds {lo:+.1f})"}

    # ---------------------------------------------------------------- one turn
    def attribute(self, text, f=None, l=None):
        """-> {label: host|guest|mixed|unknown, conf, shares{host,guest,unknown}, segments:[{i, who, conf, why, wc}]}"""
        if (f, l, None) in self.pointer and f is not None:
            who = self.pointer[(f, int(l), None)]
            return {"label": who, "conf": 1.0, "shares": {who: 1.0} if who in PLAYERS else {"unknown": 1.0}, "segments": [], "why": "correction"}
        segs = self.segments(text)
        out, prev = [], None
        for i, s in enumerate(segs):
            r = None
            if f is not None and (f, int(l), i) in self.pointer:
                r = {"who": self.pointer[(f, int(l), i)], "conf": 1.0, "why": "correction"}
            r = r or self._cue(s) or self._owner(s)
            if (not r or not r.get("who")) and prev and prev["who"] in PLAYERS:
                # the floor: the last attributed character (or cue) holds it until someone else is named; first-person / pronoun-led
                # lines decay slowly, anything else faster, so a long unanchored stretch falls back to unknown
                lead = PRONOUN_LEAD.match(s) or FIRST_PERSON.match(s)
                r = {"who": prev["who"], "conf": round(min(0.85, prev["conf"] * (0.95 if lead else 0.9)), 3), "why": "continuity"}
            if not r or not r.get("who"):
                r = self._style(s) or r or {"who": None, "conf": 0.0, "why": "no evidence"}
            if not r.get("who") or r["conf"] < self.th["segment_min_conf"] - 1e-9:
                r = {"who": "unknown", "conf": r.get("conf", 0.0), "why": r.get("why", "") + " (below threshold)" if r.get("who") else r.get("why")}
            seg = {"i": i, "who": r["who"], "conf": r["conf"], "why": r["why"], "wc": len(s.split())}
            out.append(seg)
            prev = seg if seg["who"] in PLAYERS else prev
        tot = sum(s["wc"] for s in out) or 1
        shares = {p: round(sum(s["wc"] for s in out if s["who"] == p) / tot, 3) for p in PLAYERS}
        shares["unknown"] = round(1 - shares["host"] - shares["guest"], 3)
        if shares["unknown"] > 0.6 and len(text.split()) >= 80:                    # whole-turn style (long monologue) when segments are silent
            ts = self._style(text)
            if ts and ts["who"] == "host" and shares["guest"] == 0:
                return {"label": "host", "conf": ts["conf"], "shares": shares, "segments": out, "why": ts["why"]}
        known = shares["host"] + shares["guest"]
        if known < 0.35:
            return {"label": "unknown", "conf": round(known, 3), "shares": shares, "segments": out, "why": "too little evidence"}
        rel = {p: shares[p] / known for p in PLAYERS}
        if min(rel.values()) >= self.th["mixed_min_share"]:
            conf = round(sum(s["conf"] * s["wc"] for s in out if s["who"] in PLAYERS) / max(1, sum(s["wc"] for s in out if s["who"] in PLAYERS)), 3)
            return {"label": "mixed", "conf": conf, "shares": shares, "segments": out, "why": "both players' choices"}
        who = max(PLAYERS, key=lambda p: rel[p])
        mine = [s for s in out if s["who"] == who]
        conf = round(sum(s["conf"] * s["wc"] for s in mine) / max(1, sum(s["wc"] for s in mine)) * min(1.0, 0.55 + known), 3)
        if conf < self.th["turn_min_conf"]:
            return {"label": "unknown", "conf": conf, "shares": shares, "segments": out, "why": "below turn threshold"}
        return {"label": who, "conf": conf, "shares": shares, "segments": out, "why": mine[0]["why"] if mine else ""}

    # ---------------------------------------------------------------- campaign detection (for the study and the scrub)
    def campaign_of(self, text):
        """-> (scope, score) by character names and world words; (None, 0) when nothing points anywhere."""
        sc = {}
        for rx, cid, owner, sid in self.names:
            if sid and rx.search(text):
                sc[sid] = sc.get(sid, 0) + 2
        for sid, ws in (self.ro.get("campaign_words") or {}).items():
            for w in ws:
                if re.search(rf"\b{re.escape(w)}\b", text, re.I):
                    sc[sid] = sc.get(sid, 0) + 1
        if not sc:
            return None, 0
        best = max(sc, key=sc.get)
        if list(sc.values()).count(sc[best]) > 1:
            return None, sc[best]
        return best, sc[best]


def accuracy(attr, sample):
    """sample: [{text, label, f?, l?}] hand-labeled -> {n, decided, correct, accuracy_on_decided, unknown_rate, wrong:[...]}"""
    dec = cor = 0
    wrong = []
    for s in sample:
        r = attr.attribute(s["text"])
        if r["label"] == "unknown":
            continue
        dec += 1
        if r["label"] == s["label"]:
            cor += 1
        else:
            wrong.append({"id": s.get("id"), "said": r["label"], "truth": s["label"], "why": r.get("why")})
    n = len(sample)
    return {"n": n, "decided": dec, "correct": cor, "accuracy_on_decided": round(cor / dec, 3) if dec else None,
            "coverage": round(dec / n, 3) if n else None, "wrong": wrong}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("text")
    ap.add_argument("--scope", action="append")
    a = ap.parse_args()
    print(json.dumps(Attributor(a.scope).attribute(a.text), indent=1))
