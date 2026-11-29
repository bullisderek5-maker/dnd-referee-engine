#!/usr/bin/env python3.11
"""companion_values.py (FB-174): COMPANION VALUES & TACTICAL DISPOSITION.

Each companion in data/tables/companion_values.json carries a VALUES matrix (a stance, +2..-2, toward each kind
of D&D act) and a persuasion LEVER (pitches that land) / LEVER_CUTS (pitches that backfire).  Two reusable hooks:

  stance(cid, act)                 -> the companion's stance score on an act (+2 champions .. -2 refuses; 0 if unknown)
  lever_delta(cid, pitch_text)     -> (+1, reason) if the pitch matches the lever, (-1, reason) if it cuts, else (0, None)
  nudge_relationship(record, toward, act) -> mutate record.relationships[toward].score by the companion's stance (FB-173)

Loose by design: a foundation the resolver/DM reads, not a script.  Inert for anyone not in the table.
"""
import re
import common

SCORE_CAP = 5          # FB-173 relationship score bounds (-5..+5)


def table():
    try:
        return common.load_static("tables/companion_values.json")
    except Exception:
        return {}


def companion(cid):
    comps = table().get("companions") or {}
    cid = (cid or "").lower()
    # exact id, else the leading name token (creature ids are full, e.g. 'companion_place' -> table key 'companion')
    return comps.get(cid) or comps.get(cid.split("_")[0])


def stance(cid, act):
    """The companion's stance score toward an act kind (+2..-2); 0 if the companion or act is unknown."""
    c = companion(cid)
    if not c:
        return 0
    try:
        return int((c.get("values") or {}).get(act, 0))
    except (TypeError, ValueError):
        return 0


def _keywords(s):
    """Content words of a lever phrase (drops short/stop words so 'the dead's due' -> dead, due)."""
    stop = {"the", "and", "a", "an", "of", "to", "for", "with", "into", "never", "due's"}
    words = re.split(r"[\s,;:/()]+", (s or "").lower())
    return [w.strip("'s") for w in words if len(w.strip("'s")) > 2 and w.strip("'s") not in stop]


def lever_delta(cid, pitch_text):
    """FB-174: does the persuasion PITCH match this companion's lever?
    -> (+1, reason) a lever hit (easier / advantage), (-1, reason) a lever_cuts hit (harder / disadvantage), else (0, None)."""
    c = companion(cid)
    if not c:
        return 0, None
    pl = (pitch_text or "").lower()
    if not pl.strip():
        return 0, None
    for kw in _keywords(c.get("lever")):
        if kw in pl:
            return 1, f"pitch matches {cid}'s lever ({kw})"
    for kw in _keywords(c.get("lever_cuts")):
        if kw in pl:
            return -1, f"pitch cuts against {cid}'s values ({kw})"
    return 0, None


def nudge_relationship(record, toward_id, act):
    """FB-174 x FB-173: nudge record.relationships[toward_id].score by this companion's stance on `act`.
    Mutates `record` in place and returns the delta applied (0 if no stance). Caller saves the record."""
    cid = record.get("id")
    delta = stance(cid, act)
    if not delta:
        return 0
    rel = record.setdefault("relationships", {})
    entry = rel.get(toward_id)
    if not isinstance(entry, dict):
        entry = {"disposition": "neutral", "score": 0, "reasons": []}
        rel[toward_id] = entry
    entry["score"] = max(-SCORE_CAP, min(SCORE_CAP, entry.get("score", 0) + delta))
    entry.setdefault("reasons", []).append(f"party act '{act}': {'approves' if delta > 0 else 'dislikes'} ({delta:+d})")
    return delta
