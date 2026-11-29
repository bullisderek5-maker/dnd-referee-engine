#!/usr/bin/env python3.11
"""cli_voice.py (FB-88): CLI for locked character voices and knowledge buckets.  Registered from cli.build_parser().
  voice show <id> | onion <id> | gen <id> | ensure <id> [--species S --role R --origin O --personality a,b --name N --age N] | list | lock|unlock <id> --by owner --reason ".." |
        set <id> <field> <value> --by owner --reason ".." | confirm <id> <field> --by owner --reason ".." | lint "<line>" --who <id> | seed | packs
  knowledge show <char> | ask <char> <topic> [--skill S --total N --dc N] | add <char> <topic_id> --fact ".." [--tier --skills --title --keywords --lore --false --auto] | seed | lore <id>
Pure bookkeeping: no dice, no clock, no campaign state.  The hidden companion roster is never named or shown without the global --dm flag."""
import json


def _res(ok, summary, command, **kw):
    print(json.dumps({"ok": ok, "command": command, "summary": summary, "facts": [], "needs_ruling": [], **kw}, ensure_ascii=False, default=str))
    return 0 if ok else 2


def cmd_voice(ctx, a):
    import voice as V
    dm = bool(getattr(ctx.args, "dm", False))
    act, tgt, val = a.action, a.target, a.value
    try:
        if act == "packs":
            tab = V.pack_table()
            return _res(True, f"{len(tab)} lexicon packs", "voice", packs=[{"id": k, "v": p.get("v"), "kind": p.get("kind"), "label": p.get("label"), "status": p.get("status")} for k, p in tab.items()])
        if act == "seed":
            r = V.seed(overwrite=a.force)
            return _res(True, f"voice seed: {len(r['added'])} added, {len(r['kept'])} kept (existing profiles are never overwritten)", "voice", **r)
        if act == "list":
            rows = V.list_profiles(dm=dm)
            return _res(True, f"{len(rows)} locked voices", "voice", voices=rows)
        if act == "lint":
            if not a.who or not tgt:
                return _res(False, 'usage: voice lint "<line>" --who <id>', "voice")
            if not dm:
                return _res(True, "voice lint is DM-only; pass --dm", "voice")
            r = V.lint(tgt, a.who, dm=dm)
            return _res(r["ok"], "no drift flags" if r["ok"] else f"{len(r['flags'])} advisory flag(s): " + "; ".join(f["advice"] for f in r["flags"]), "voice", flags=r["flags"], who=r["who"])
        if not tgt:
            return _res(False, f"voice {act} needs a character id", "voice")
        if act == "show":
            p = V.get(tgt, dm=dm)
            if not p:
                return _res(False, V.UNKNOWN + ("; try `voice ensure <id>` the first time they speak" if not V.is_dormant(tgt) else ""), "voice")
            # R3 A/B toggle: --baseline renders the OLD voice (no onion, no tags) for an independent old-vs-new QA comparison.
            base = bool(getattr(ctx.args, "baseline", False))
            ut, uo = (not base), (not base)
            return _res(True, V.card(p, use_tags=ut, use_onion=uo), "voice", voice=V.resolve(p, use_tags=ut, use_onion=uo),
                        text=V.card(p, use_tags=ut, use_onion=uo), mode=("baseline" if base else "full"), **({"changelog": p.get("changelog", [])} if dm else {}))
        if act == "tags":
            # R3: the merged language-tag kit (the buckets the narrator reads to convert plain intent -> this voice)
            p = V.get(tgt, dm=dm)
            if not p:
                return _res(False, V.UNKNOWN, "voice")
            tv = V.tags_of(tgt, dm=dm)
            if tv is None:
                return _res(True, f"{p.get('name', tgt)}: no language tags on this profile (resolves as a classic flat voice)", "voice", tags=None)
            return _res(True, f"{p.get('name', tgt)}: {len(tv.get('resolved_order', []))} tag buckets merged ({len(tv.get('tags', []))} on profile, roots pulled in)", "voice", tags=tv)
        if act == "onion":
            # FB-onion: the resolved 4-layer onion view (Core / Region / Generation / Jargon)
            p = V.get(tgt, dm=dm)
            if not p:
                return _res(False, V.UNKNOWN, "voice")
            if bool(getattr(ctx.args, "baseline", False)):
                # R3 A/B toggle: --baseline shows there is NO onion in the old/baseline render (the pre-onion voice)
                return _res(True, f"{p.get('name', tgt)}: BASELINE render -- onion suppressed (old voice; use without --baseline for the new one)", "voice", onion=None, mode="baseline")
            ov = V.onion_of(tgt, dm=dm)
            if ov is None:
                return _res(True, f"{p.get('name', tgt)}: no onion block on this profile (resolves as a classic flat voice)", "voice", onion=None)
            return _res(True, f"{p.get('name', tgt)}: onion resolved (4 layers)", "voice", onion=ov)
        if act == "gen":
            # FB-onion: the generational cohort read-out (frozen era + live band)
            p = V.get(tgt, dm=dm)
            if not p:
                return _res(False, V.UNKNOWN, "voice")
            g = V.gen_of(tgt, dm=dm)
            summ = (f"{p.get('name', tgt)}: era {g.get('frozen_era') or g.get('era_id') or 'pending'}"
                    + (f" ({g.get('era_label')})" if g.get('era_label') else "")
                    + (f", {g.get('band_label')}, ~{g.get('years_ago')} yrs ago" if g.get('band_label') else ""))
            return _res(True, summ, "voice", generation=g)
        if act == "ensure":
            p, created = V.ensure(tgt, dm=dm, species=a.species or None, role=a.role or "commoner", origin=a.origin or "", personality=a.personality or "", name=a.name, age=a.age)
            return _res(True, ("created and LOCKED: " if created else "already locked: ") + p["name"], "voice", created=created, voice=V.resolve(p), text=V.card(p))
        if act in ("lock", "unlock"):
            p = V.set_lock(tgt, act == "lock", a.by, a.reason, dm=dm)
            return _res(True, f"{p['name']}: voice {'LOCKED' if p['locked'] else 'UNLOCKED'} (logged)", "voice", locked=p["locked"])
        if act == "set":
            if not val or not a.rest:
                return _res(False, "usage: voice set <id> <field> <value> --by owner --reason \"..\"", "voice")
            p = V.set_field(tgt, val, " ".join(a.rest), a.by, a.reason, dm=dm)
            return _res(True, f"{p['name']}: {val} changed (logged)", "voice", changelog=p["changelog"][-1])
        if act == "confirm":
            p = V.confirm(tgt, val or "accent", a.by, a.reason, dm=dm)
            return _res(True, f"{p['name']}: {val or 'accent'} confirmed", "voice", provisional=p["provisional"])
    except V.VoiceError as e:
        return _res(False, str(e), "voice")
    return _res(False, f"unknown voice action {act}", "voice")


def cmd_knowledge(ctx, a):
    import knowledge as K
    dm = bool(getattr(ctx.args, "dm", False))
    act, ch, tp = a.action, a.char, a.topic
    try:
        if act == "seed":
            r = K.seed(overwrite=a.force)
            return _res(True, f"knowledge seed: {r['added']} topics added, {r['kept']} kept", "knowledge", **r)
        if act == "lore":
            if not ch:
                return _res(False, "usage: knowledge lore <lore id>", "knowledge")
            return _res(True, f"{ch}: {K.lore_status(ch)['status']}", "knowledge", lore=K.lore_status(ch))
        if not ch:
            return _res(False, f"knowledge {act} needs a character id", "knowledge")
        if act == "show":
            rows = K.show(ch, dm=dm)
            return _res(True, f"{ch}: {len(rows)} topics", "knowledge", topics=rows)
        if act == "ask":
            if not tp:
                return _res(False, 'usage: knowledge ask <char> "<topic>" [--skill S --total N]', "knowledge")
            r = K.view(K.ask(ch, tp, skill=a.skill, total=a.total, dc=a.dc, dm=dm), dm)
            summ = {"success": "revealed: " + " / ".join(r.get("facts", [])), "wide_fail": "FALSE MEMORY: " + " / ".join(r.get("facts", [])), "fail": "nothing recalled",
                    "needs_ruling": "", "needs_check": f"needs a check: DC {r.get('dc')} ({'/'.join(r.get('skills_allowed', []))})", "wrong_skill": "that skill does not open it",
                    "auto": "known: " + " / ".join(r.get("facts", [])), "none": "no bucket entry; do not improvise"}.get(r["outcome"], r["outcome"])
            return _res(True, summ, "knowledge", result=r)
        if act == "add":
            t = K.add_topic(ch, tp, a.title, tier=a.tier, skills=[s for s in (a.skills or "").split(",") if s], facts=a.fact or [], keywords=[s for s in (a.keywords or "").split(",") if s],
                            lore=[s for s in (a.lore or "").split(",") if s], source_kind=a.source_kind, source_ref=a.source_ref or "", false=a.false, auto=a.auto)
            return _res(True, f"{ch}: topic {t['id']} added (PROVISIONAL, DC {K.dc_of(t)})", "knowledge", topic=t)
    except K.KnowledgeError as e:
        return _res(False, str(e), "knowledge")
    return _res(False, f"unknown knowledge action {act}", "knowledge")


def register(sp, add, helpers):
    s = add("voice", cmd_voice, help="FB-88/FB-onion/R3: LOCKED character voices (show|onion|gen|tags|ensure|list|lock|unlock|set|confirm|lint|seed|packs); call `voice show <id>` before a character speaks; `voice show|onion <id> --baseline` renders the OLD voice (no onion/tags) for A/B QA")
    s.add_argument("action", choices=["show", "ensure", "list", "lock", "unlock", "set", "confirm", "lint", "seed", "packs", "onion", "gen", "tags"])
    s.add_argument("target", nargs="?"); s.add_argument("value", nargs="?"); s.add_argument("rest", nargs="*")
    s.add_argument("--who"); s.add_argument("--species"); s.add_argument("--role"); s.add_argument("--origin"); s.add_argument("--personality"); s.add_argument("--name"); s.add_argument("--age", type=float)
    s.add_argument("--by"); s.add_argument("--reason"); s.add_argument("--force", action="store_true")
    s.add_argument("--baseline", action="store_true", help="R3 A/B toggle: render the OLD/baseline voice (no onion, no language tags) for show|onion")
    s = add("knowledge", cmd_knowledge, help="FB-88: per-character knowledge buckets mapped to lore (show|ask|add|seed|lore); `ask` after the `check`, never improvise lore")
    s.add_argument("action", choices=["show", "ask", "add", "seed", "lore"])
    s.add_argument("char", nargs="?"); s.add_argument("topic", nargs="?")
    s.add_argument("--skill"); s.add_argument("--total", type=int); s.add_argument("--dc", type=int)
    s.add_argument("--title"); s.add_argument("--tier", default="common"); s.add_argument("--skills"); s.add_argument("--fact", action="append"); s.add_argument("--keywords"); s.add_argument("--lore")
    s.add_argument("--false"); s.add_argument("--auto", action="store_true"); s.add_argument("--source-kind", dest="source_kind", default="improvised"); s.add_argument("--source-ref", dest="source_ref")
    s.add_argument("--force", action="store_true")
