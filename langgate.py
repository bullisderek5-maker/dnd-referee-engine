#!/usr/bin/env python3.11
"""langgate.py (DMG-2024 build, area 9 languages half, GENERAL, every campaign): LANGUAGES GATE INFORMATION.
The voice system (voice.py + language_tags.json) decides how a character SOUNDS; this module decides what a listener UNDERSTANDS.

  comprehend(listener_langs, language, mode, ...) -> full | partial | none, and what passes at that level:
    * spoken     knows it = full; a dialect/daughter of the same family (language_tags.json families, Primordial dialects) or an authored
                 partial pair (Elvish~Sylvan, Dwarvish~Gnomish, Goblin~Orc ...) = partial; else none (tone and gesture only).
    * written    reading needs the language; knowing another tongue in the same SCRIPT only identifies it and sounds out names.
    * sign       Common Sign Language (or a campaign sign) needs sight; darkness or Blinded = none.
    * telepathy  SRD 5.2.1: understood if the listener knows ANY language (or is telepathic).
    * secret     Thieves' Cant / Druidic ride inside ordinary speech or marks: outsiders hear the plain words and can only NOTICE that a
                 hidden message exists (check + DC); never decipher it without magic.
    * magic      Comprehend Languages (understand any spoken, read any written), Tongues (understand any spoken) lift the gate.
  conceal(...)   an NPC can HIDE what it understands: the players' view says none, the DM view keeps the true level and the tell DC
                 (Insight vs 10 + the NPC's Deception bonus).
Per campaign: dmg_profile.json languages {in_play [...], local {name: {family|dialect_of|partial_with, script, note}}, concealers {npc: [langs]}, notes}.
CLI: cli.py lang check <listener> <language> [--mode spoken|written|sign|telepathy] [--knows L1,L2] [--magic comprehend|tongues] [--dark] |
     lang list | lang conceal <npc> <language> [--off] | lang npc <npc>"""

# DMG 2024 citations (2026-12-05, dmgwire): the Dungeon Master's Guide pages this system implements, section names from the contents.
# DMG_REF points at the printed page in your own copy of the DMG 2024; the book's text is never copied into the engine (paraphrase only).
# Note: the DMG has no languages section (languages are a Player's Handbook topic); these are the nearest DM pages.
DMG_REF = [
    {"pages": "32", "section": "Running Social Interaction"},
    {"pages": "56-57", "section": "Creating a Creature"},
]
import json, os

import common, dmgprofile as DP


def T():
    return DP.table("languages")


def _tags_families():
    try:
        with open(common.static_path("tables", "language_tags.json"), encoding="utf8") as fh:
            return json.load(fh).get("families", {})
    except Exception:
        return {}


def canon(name, prof=None):
    if not name:
        return None
    n = str(name).strip()
    local = ((prof or {}).get("languages") or {}).get("local") or {}
    for k, v in local.items():                                    # a campaign's own tongues (and its overrides of published ones) come first
        if k.lower() == n.lower() or n.lower() in [x.lower() for x in v.get("aliases") or []]:
            return k
    L = T()["languages"]
    for k in L:
        if k.lower() == n.lower():
            return k
    a = T()["aliases"].get(n.lower())
    if a:
        return a
    local = ((prof or {}).get("languages") or {}).get("local") or {}
    for k in local:
        if k.lower() == n.lower():
            return k
    return n


def family_of(lang, prof=None):
    """-> family id: Primordial dialects -> primordial; local tongues -> their profile family; tag families by name match."""
    lang = canon(lang, prof)
    loc = (((prof or {}).get("languages") or {}).get("local") or {}).get(lang) or {}
    if loc.get("family"):
        return loc["family"]
    if loc.get("dialect_of"):
        return family_of(loc["dialect_of"], prof)
    if lang == "Primordial":
        return "primordial"
    want = lang.lower().replace(" ", "-")
    for fid, f in _tags_families().items():
        roots = [f.get("root", "")] + list(f.get("daughters") or [])
        if any(want in r.replace("core:", "").split("-") or want == r.replace("core:", "") for r in roots) or fid == want:
            return fid
    return None


def _partial(a, b, prof=None):
    a, b = canon(a, prof), canon(b, prof)
    pairs = [set(p) for p in T()["partial_pairs"]]
    loc = ((prof or {}).get("languages") or {}).get("local") or {}
    for name, d in loc.items():
        for other in d.get("partial_with") or []:
            pairs.append({name, canon(other, prof)})
        if d.get("dialect_of"):
            pairs.append({name, canon(d["dialect_of"], prof)})
    if {a, b} in pairs:
        return True
    fa, fb = family_of(a, prof), family_of(b, prof)
    return bool(fa and fa == fb)


def script_of(lang, prof=None):
    lang = canon(lang, prof)
    if lang in T()["languages"]:
        return T()["languages"][lang].get("script")
    return ((((prof or {}).get("languages") or {}).get("local") or {}).get(lang) or {}).get("script")


def comprehend(knows, language, mode="spoken", magic=None, can_see=True, telepathic=False, prof=None, medium="air"):
    prof = prof if prof is not None else DP.load()
    knows = {canon(k, prof) for k in (knows or []) if k}
    lang = canon(language, prof)
    meta = T()["languages"].get(lang) or (((prof or {}).get("languages") or {}).get("local") or {}).get(lang) or {}
    lv = T()["levels"]

    def res(level, why, **kw):
        return {"language": lang, "mode": mode, "level": level, "passes": lv.get(level, kw.pop("passes", None)), "why": why, **kw}
    if mode == "telepathy":
        if knows or telepathic:
            return res("full", "telepathy: the listener knows at least one language")
        return res("none", "telepathy needs a listener that knows a language or is telepathic")
    if magic == "comprehend" and mode in ("spoken", "written"):
        return res("full", "Comprehend Languages")
    if magic == "tongues" and mode == "spoken":
        return res("full", "Tongues")
    if meta.get("secret"):
        if lang in knows:
            return res("full", f"knows {lang}: reads the hidden message")
        n = meta.get("notice") or {}
        rel = [k for k in knows if _partial(lang, k, prof)]
        if rel:
            return res("partial", f"a related cant ({', '.join(rel)}): catches part of the hidden message", notice=n)
        return res("none", f"{lang} is hidden in plain {meta.get('hidden_in', 'marks')}: the outsider gets only the surface", notice=n)
    if meta.get("medium") and mode == "spoken" and meta["medium"] != medium:
        return res("none", f"{lang} exists only in {meta['medium']}: it cannot be spoken or heard in {medium}")
    if meta.get("medium") and mode == "spoken" and lang not in knows:
        return res("none", meta.get("outsiders_hear") or "sounds without meaning")
    if mode == "sign":
        if not can_see:
            return res("none", "sign language needs sight")
        return res("full" if lang in knows else "none", "signs" + (" known" if lang in knows else " not known"))
    if lang in knows:
        return res("full", f"knows {lang}")
    if mode == "written":
        sc = script_of(lang, prof)
        if sc and any(script_of(k, prof) == sc for k in knows):
            return res("none", T()["written"]["script_only"], script=sc, script_known=True)
        return res("none", "cannot read it")
    if any(_partial(lang, k, prof) for k in knows):
        extra = {"gist_check": meta["gist_check"]} if meta.get("gist_check") else {}
        return res("partial", f"a related tongue: {', '.join(k for k in knows if _partial(lang, k, prof))}" + (f" (the gist needs {meta['gist_check']['check'].title()} DC {meta['gist_check']['dc']})" if extra else ""), **extra)
    return res("none", "no shared tongue")


def concealers(g, prof=None):
    auth = ((prof or DP.load()).get("languages") or {}).get("concealers") or {}
    live = DP.peek_state(g, "languages").get("concealers", {})
    out = {}
    for npc in set(auth) | set(live):
        v = live.get(npc) or {}
        out[npc] = sorted((set(auth.get(npc, [])) | set(v.get("added", []))) - set(v.get("removed", [])))
    return out


def conceal(g, npc, lang, on=True):
    c = DP.state(g, "languages").setdefault("concealers", {}).setdefault(npc, {"added": [], "removed": []})
    L = canon(lang)
    add, rem = (c["added"], c["removed"]) if on else (c["removed"], c["added"])
    if L not in add:
        add.append(L)
    if L in rem:
        rem.remove(L)
    return c


def npc_hears(g, npc, npc_knows, language, mode="spoken", deception_bonus=0, prof=None):
    """What an NPC truly understands vs what the players are shown.  -> {true, shown, concealed, tell_dc}"""
    true = comprehend(npc_knows, language, mode, prof=prof)
    hid = canon(language, prof) in concealers(g, prof).get(npc, [])
    shown = dict(true) if not hid else {**true, "level": "none", "why": "it gives no sign of understanding", "passes": T()["levels"]["none"]}
    return {"npc": npc, "true": true, "shown": shown, "concealed": hid and true["level"] != "none",
            "tell_dc": T()["concealment"]["tell_dc_base"] + int(deception_bonus) if hid else None}


def known_languages(rec):
    st = (rec or {}).get("stats") or {}
    langs = st.get("languages") or rec.get("languages") or []
    if isinstance(langs, str):
        langs = [x.strip() for x in langs.replace(";", ",").split(",") if x.strip() and x.strip().lower() not in ("none", "—")]
    return langs


# ------------------------------------------------------------------ CLI
def cmd(ctx, a):
    import cli_v2 as V
    s = V.sess_of(ctx)
    out = lambda res: V.out(ctx, "lang", res)
    act, rest = (a.rest or ["list"])[0], (a.rest or [])[1:]
    prof = DP.load()
    try:
        if act == "list":
            lg = prof.get("languages") or {}
            return out({"ok": True, "summary": f"{len(lg.get('in_play') or [])} languages in play", "facts": [], "in_play": lg.get("in_play"), "local": lg.get("local"), "standard": T()["languages"]})
        st, g = s.peek()
        if act in ("check", "npc"):
            who = rest[0]
            knows = a.knows.split(",") if a.knows else None
            rec = {}
            if knows is None:
                try:
                    rec = s.creatures.get(who).to_dict(); knows = known_languages(rec)
                except Exception:
                    knows = []
            r = comprehend(knows, rest[1] if len(rest) > 1 else "Common", a.mode or "spoken", a.magic, not a.dark, prof=prof)
            facts = []
            hid = npc_hears(g, who, knows, rest[1] if len(rest) > 1 else "Common", a.mode or "spoken", prof=prof)
            if hid["concealed"]:
                facts.append({"type": "LANGUAGE_CONCEALED", "dm_only": True, "npc": who, "true_level": hid["true"]["level"], "tell_dc": hid["tell_dc"]})
                r = hid["shown"] if not ctx.args.dm else r
            return out({"ok": True, "summary": f"{who} -> {r['language']} ({r['mode']}): {r['level']}", "facts": facts, **r, "knows": knows})
        if act == "conceal":
            with s.mutate("lang") as st2:
                c = conceal(s.game(st2), rest[0], rest[1], on=not a.off)
            return out({"ok": True, "summary": f"{rest[0]} {'hides' if not a.off else 'stops hiding'} {rest[1]}", "facts": [{"type": "LANGUAGE_CONCEALED", "dm_only": True, "npc": rest[0], **c}]})
    except (KeyError, ValueError, IndexError) as e:
        return out({"ok": False, "summary": str(e).strip('"'), "facts": []})
    return out({"ok": False, "summary": "usage: lang list | check <listener> <language> [--mode --knows --magic --dark] | conceal <npc> <language> [--off]", "facts": []})


def register(add):
    s = add("lang", cmd, help="DMG-2024 area 9: languages gate information: list | check <listener> <language> [--mode spoken|written|sign|telepathy --knows L1,L2 --magic comprehend|tongues --dark] | conceal <npc> <language> [--off]")
    s.add_argument("rest", nargs="*"); s.add_argument("--mode", choices=["spoken", "written", "sign", "telepathy"]); s.add_argument("--knows")
    s.add_argument("--magic", choices=["comprehend", "tongues"]); s.add_argument("--dark", action="store_true"); s.add_argument("--off", action="store_true")
