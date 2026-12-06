#!/usr/bin/env python3.11
"""cli_dmg.py (DMG-2024 build, 2026-12-05): registers the commands of the ten DMG-2024 systems into cli.py.  Each module owns its own
`register(add)`; a module that fails to import never breaks the CLI (its commands are simply absent and `dmg-status` says why).
dmgwire (2026-12-05): a module's DMG_REF (DMG 2024 pages + contents section) rides on every command it registers: in DM mode (--dm) the JSON
output carries `dmg_ref` ("DMG pp.27-31 Resolving Outcomes; ..."), so the DM can open the page in their own copy of the book.  Never shown to players."""
import importlib

MODULES = ("rulestack", "treasure", "equipment", "encounter_run", "adjudicate", "adventure", "campaign_layer", "exploration", "influence", "langgate",
           "world_layer", "dangers", "bastion", "dmg_status")
FAILED = {}


def dmg_cite(refs):
    """[{pages, section}] -> 'DMG pp.27-31 Resolving Outcomes; DMG p.29 Difficulty Class' (pure; no book access)."""
    return "; ".join(f"DMG p{'p' if '-' in str(r['pages']) or ',' in str(r['pages']) else ''}.{r['pages']} {r['section']}" for r in refs or [])


def _cited(mod, add):
    cite = dmg_cite(getattr(mod, "DMG_REF", None))
    if not cite:
        return add

    def wadd(name, fn, **kw):
        def run(ctx, a, _fn=fn):
            try:
                ctx._dmg_ref = cite                      # cli_v2.out adds it to DM-mode output
            except Exception:
                pass
            return _fn(ctx, a)
        return add(name, run, **kw)
    return wadd


def register(sp, add, helpers):
    for m in MODULES:
        try:
            mod = importlib.import_module(m)
        except ModuleNotFoundError as e:
            if e.name == m:
                continue                                 # not built yet
            FAILED[m] = repr(e)
            continue
        except Exception as e:
            FAILED[m] = repr(e)
            continue
        try:
            mod.register(_cited(mod, add))
        except Exception as e:
            FAILED[m] = repr(e)
