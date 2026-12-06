#!/usr/bin/env python3.11
"""cli_phase3.py (Phase 3 build, 2026-12-05): registers the commands of the Phase 3 systems into cli.py, and the one runner they share.

Each module owns `register(add)` and a body function; `run(ctx, command, body)` opens the save (Session.mutate), calls
body(g, a, prof, roller, dm) -> result dict, and emits it through cli_v2.out (DM-only facts are stripped without --dm).
A module that fails to import never breaks the CLI (its commands are simply absent; `phase3-status` says why)."""
import importlib

MODULES = ("envelopes", "fortune", "contracts", "rumors", "planar", "adapt", "provenance", "offscreen_table", "foodweb", "phase3_status")
FAILED = {}


def run(ctx, command, body, write=True):
    import cli_v2 as V
    import phase3profile as P3
    s = V.sess_of(ctx)
    prof = P3.load(getattr(ctx.args, "scope", None))
    dm = bool(getattr(ctx.args, "dm", False))
    a = ctx.args
    try:
        if write:
            with s.mutate(command) as st2:
                g = s.game(st2)
                res = body(g, a, prof, s.roller, dm)
        else:
            _, g = s.peek()
            res = body(g, a, prof, s.roller, dm)
        res = dict(res or {})
        res.setdefault("ok", True)
        return V.out(ctx, command, res)
    except (KeyError, ValueError, IndexError, PermissionError) as e:
        return V.out(ctx, command, {"ok": False, "summary": str(e).strip('"'), "facts": []})


def scope_arg(s):
    s.add_argument("--scope", help="campaign scope whose Phase 3 profile to use (default: the active campaign)")
    return s


def need_dm(dm, what):
    if not dm:
        raise PermissionError(f"{what} is DM-only: add --dm")


def register(sp, add, helpers):
    for m in MODULES:
        try:
            mod = importlib.import_module(m)
        except ModuleNotFoundError as e:
            if e.name == m:
                continue
            FAILED[m] = repr(e)
            continue
        except Exception as e:
            FAILED[m] = repr(e)
            continue
        try:
            mod.register(add)
        except Exception as e:
            FAILED[m] = repr(e)
