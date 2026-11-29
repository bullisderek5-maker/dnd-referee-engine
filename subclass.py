#!/usr/bin/env python3.11
"""subclass.py: `subclass list|show <character>`: the chosen subclass's level-by-level progression for the FOUR ACTIVE characters only.

Player-safe: reads each character's own `subclass_plan` block (pcs sheet JSON) and nothing else.  The hidden companion roster is never loaded here;
its candidate subclasses live in packs/<scope>/_dm_only/companion_pool_v2/ (DM-only).  Any other name is refused.
Machine copy of all tables: data/tables/subclass_progressions.json.  Confidence flags: verified_local | web_summary | unverified_scan_needed.
"""
import json, os

ENGINE = os.path.dirname(os.path.abspath(__file__))
SHEETS = {}        # per-campaign id -> PC sheet path (configure in your own campaign); none shipped
ALIASES = {"pc": "pc", "sample_a": "sample_a", "sample_b": "sample_b", "sample_c": "sample_c"}
MOUNTAIN_SCOPE = "demo_pass"
MOUNTAIN_SHEETS = {}        # a second campaign's id -> sheet path, if configured


def _cfg_sheets():
    """A7: a campaign may name its own sheets in campaign_cfg.json: "subclass_sheets": {"<id>": "pcs/.../sheet.json"} (relative to the engine). Empty when absent."""
    try:
        import scope
        return dict(scope.campaign_cfg(scope.active()).get("subclass_sheets") or {})
    except Exception:
        return {}


def _sheets():
    """Sheets visible in the ACTIVE campaign: the mountain pair only while demo_pass is active; otherwise the original four (unchanged behaviour)."""
    cs = _cfg_sheets()
    if cs:
        return cs
    try:
        import scope
        if scope.active() == MOUNTAIN_SCOPE:
            return MOUNTAIN_SHEETS
    except Exception:
        pass
    return SHEETS


def resolve(name):
    k = str(name or "").strip().lower().replace("'", "")
    k = ALIASES.get(k, k)
    return k if k in _sheets() else None


def load_plan(cid):
    with open(os.path.join(ENGINE, {**SHEETS, **MOUNTAIN_SHEETS, **_cfg_sheets()}[cid]), encoding="utf8") as f:
        d = json.load(f)
    return d.get("name", cid), int(d.get("level") or 1), d.get("subclass_plan")


def render(cid):
    name, lvl, p = load_plan(cid)
    if not p:
        return None
    L = [f"{name}: {p['name']} ({p['class']}, {p['source']})  [confidence: {p['confidence']}]", f"Current level {lvl}; subclass taken at level {p['chosen_at_level']}."]
    if p["confidence"] != "verified_local":
        L.append("VERIFY: " + p["scan_note"])
    for lv in sorted(p["features_by_level"], key=int):
        mark = "have" if int(lv) <= lvl else ("NEXT" if int(lv) == min((int(x) for x in p["features_by_level"] if int(x) > lvl), default=-1) else "later")
        for f in p["features_by_level"][lv]:
            L.append(f"  L{lv} [{mark}] {f['name']}: {f['mechanics']}" + (f"  (cost: {f['cost']})" if f.get("cost") else ""))
    if p.get("spells_by_level"):
        L.append("Spells (" + p.get("spells_note", "") + ")")
        for lv, sp in p["spells_by_level"].items():
            L.append(f"  {lv}: {', '.join(sp)}")
    if p.get("resources"):
        L.append("Resources: " + "; ".join(p["resources"]))
    nxt = min((int(x) for x in p["features_by_level"] if int(x) > lvl), default=None)
    L.append(f"Next feature level: {nxt if nxt else 'none (all reached)'}")
    L.append("What changes at the next choice: " + p["what_changes_at_next_choice"])
    return "\n".join(L)


def dispatch(action, target=None):
    res = lambda ok, s, **kw: dict({"ok": ok, "summary": s}, **kw)
    if action == "list":
        rows = []
        for cid in _sheets():
            try:
                name, lvl, p = load_plan(cid)
            except OSError:
                continue
            rows.append(f"{cid}: {name} L{lvl}: " + (f"{p['name']} ({p['class']}, {p['confidence']})" if p else "no subclass plan"))
        return res(True, "\n".join(rows), characters=list(_sheets()))
    if action == "show":
        cid = resolve(target)
        if not cid:
            return res(False, f"subclass show works for the active characters only: {', '.join(_sheets())}")
        txt = render(cid)
        return res(bool(txt), txt or f"{cid} has no subclass_plan")
    return res(False, f"unknown subclass action {action}")
