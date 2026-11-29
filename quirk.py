#!/usr/bin/env python3.11
"""quirk.py: FB-18.1 MARGIN-BANDED FLAVOR.  margin = total - DC.  A borderline pass (0..+3) almost always carries a quirk, a comfortable pass (+4..+7) sometimes, a big pass (+8) rarely;
a near-miss fail (-1..-3) is 'padded' (still a fail, with a hint and a mild consequence), a mid fail is plain, a wide fail (-8 or worse) carries an extra sting.
Bands/probabilities: data/tables/margin_bands.json; pass quirks by skill group: data/tables/quirks.json.  The d20 and the result are NEVER touched; natural 1 / natural 20 keep the
rules' hard-stop handling (nat 1 gets no padding, nat 20 no sting).  One logged draw decides whether the layer fires, one more picks the entry."""
import common, settings


def tbl():
    return common.load_static("tables/quirks.json")


def bands():
    return common.load_static("tables/margin_bands.json")


def enabled():
    return settings.get("quirks") != "off"


def band_of(margin):
    for b in bands()["bands"]:
        if margin >= b["min"]:
            return b


def prob(band, strong=False, reckless=False, careful=False):
    B = bands()
    m = B["mods"]
    p = band["p"]
    if band["kind"] == "quirk":                     # character mods only nudge pass-quirks
        p += (m["strong"] if strong else 0) + (m["reckless"] if reckless else 0) + (m["careful"] if careful else 0)
    return round(max(0.0, min(B["max_p"], p * float(settings.get("quirk_rate")))), 4)


def maybe(roller, who, skill, success, natural=None, total=None, dc=None, strong=False, reckless=False, careful=False, disabled=False):
    """-> a QUIRK / FAIL_PAD fact dict or None.  Needs a DC.  Two logged draws at most."""
    if disabled or not enabled() or success is None or total is None or dc is None:
        return None
    if success and natural == 1 or (not success) and natural == 20:
        return None                                 # inconsistent / impossible: leave alone
    margin = total - dc
    b = band_of(margin)
    if not b or b["pass"] != bool(success) or b["kind"] == "none":
        return None
    if b["kind"] == "padded" and natural == 1:      # a natural 1 is a hard stop: plain fail
        return None
    if b["kind"] == "sting" and natural == 20:
        return None
    p = prob(b, strong, reckless, careful)
    if p <= 0 or roller.draw({"fire": p, "none": 1 - p}, who=who, context=f"{b['kind']}? margin {margin:+d} ({skill})")[0] != "fire":
        return None
    if b["kind"] == "quirk":
        T = tbl()
        rows = T["tables"][T["groups"].get((skill or "").lower().replace(" ", "_"), "craft")][1:]
    else:
        rows = bands()[b["kind"]]
    i = int(roller.draw({str(k): r[3] for k, r in enumerate(rows)}, who=who, context=f"{b['kind']} table ({skill})")[0])
    tag, says, eff, _ = rows[i]
    if b["kind"] == "quirk":
        short = f"{b['label']} {margin:+d}: quirk: {tag}"
        return {"type": "QUIRK", "who": who, "skill": skill, "quirk_tags": tag, "says": says, "effect": eff, "margin": margin, "band": b["id"],
                "prov_dm_only": {"src": "table", "short": short, "long": "ENGINE:table " + short}}
    short = f"{b['label']} {margin:+d}: {b['kind']}"
    return {"type": "FAIL_PAD", "who": who, "skill": skill, "kind": b["kind"], "quirk_tags": tag, "says": says, "effect": eff, "margin": margin, "band": b["id"],
            "prov_dm_only": {"src": "table", "short": short, "long": "ENGINE:table " + short}}


def apply(fact, game=None, rules=None, actor=None, st=None):
    """Apply the tiny effect.  alert: pack alert track (or game flag); hp: 1 bruise via rules; time:N -> `extra_minutes` on the fact (the caller charges it)."""
    eff = fact["effect"]
    out = []
    ps = ((st or {}).get("campaign") or {}).get("pack")
    if eff == "alert" and ps is not None:
        ps["alert"] = ps.get("alert", 0) + 1
        out.append({"type": "alert_level", "alert": ps["alert"], "dm_only": True, "why": "quirk"})
    elif eff == "alert" and game is not None:
        fl = game.setdefault("flags", {})
        fl["alert"] = (fl.get("alert", 0) if isinstance(fl.get("alert", 0), int) else 0) + 1
        out.append({"type": "alert_level", "alert": fl["alert"], "dm_only": True, "why": "quirk"})
    elif eff == "hp" and rules is not None and actor:
        try:
            out += rules.apply_damage(rules.c(actor), {"bludgeoning": 1}, source="quirk")["facts"]
        except Exception:
            pass
    elif eff.startswith("time:"):
        fact["extra_minutes"] = int(eff.split(":")[1])
    return out
