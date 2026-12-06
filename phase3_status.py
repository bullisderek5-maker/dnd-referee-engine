#!/usr/bin/env python3.11
"""phase3_status.py (Phase 3 build, 2026-12-05): `phase3-status [campaign]`: each Phase 3 system's switch (on/light/off) and profile source for a
campaign, plus any module that failed to register.  #8 (Spotlight Ledger) is listed as not built (still in design)."""
import phase3profile as P3

NOT_BUILT = {"spotlight": "#8 Player Appetite and Spotlight Ledger: not built (still in design)"}


def status(sid=None):
    prof = P3.load(sid)
    try:
        import cli_phase3
        failed = dict(cli_phase3.FAILED)
    except Exception:
        failed = {}
    return {"scope": prof.get("scope"), "profile_source": prof.get("profile_source"), "auto_tick": bool((prof.get("phase3") or {}).get("auto_tick")),
            "systems": {s: P3.mode(s, prof=prof) for s in P3.SYSTEMS}, "not_built": NOT_BUILT, "failed_registrations": failed}


def cmd(ctx, a):
    import cli_phase3 as C
    def body(g, a, prof, roller, dm):
        r = status(a.campaign or a.scope)
        return {"summary": f"{r['scope']}: " + ", ".join(f"{k} {v}" for k, v in r["systems"].items()), "status": r}
    return C.run(ctx, "phase3-status", body, write=False)


def register(add):
    import cli_phase3 as C
    s = add("phase3-status", cmd, help="Phase 3: which systems are on / light / off for a campaign")
    s.add_argument("campaign", nargs="?"); C.scope_arg(s)
