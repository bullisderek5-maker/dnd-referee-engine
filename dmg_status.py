#!/usr/bin/env python3.11
"""dmg_status.py (DMG-2024 build): `dmg-status [campaign]` = which DMG-2024 systems are switched on for a campaign, whether it has its own
profile, the optional rules and any command module that failed to register (cli_dmg.FAILED).  Read-only."""
import dmgprofile as DP


def status(sid=None):
    prof = DP.load(sid)
    sw = prof.get("switches") or {}
    try:
        import cli_dmg
        failed = dict(cli_dmg.FAILED)
    except Exception:
        failed = {}
    return {"scope": prof.get("scope"), "own_profile": prof.get("has_own_profile"),
            "systems": {k: DP.enabled(k, prof=prof) for k in sw if not k.startswith("opt_")},
            "optional_rules": {k: DP.enabled(k, prof=prof) for k in sw if k.startswith("opt_")} | {"bastions": DP.enabled("bastions", prof=prof)},
            "failed_modules": failed}


def cmd(ctx, a):
    import cli_v2 as V
    r = status(a.campaign)
    on = [k for k, v in r["systems"].items() if v]
    return V.out(ctx, "dmg-status", {"ok": True, "summary": f"{r['scope'] or 'no campaign'}: {len(on)}/{len(r['systems'])} DMG systems on; optional: " + ", ".join(f"{k}={'on' if v else 'off'}" for k, v in r["optional_rules"].items()), "facts": [], **r})


def register(add):
    s = add("dmg-status", cmd, help="DMG-2024 build: which DMG systems and optional rules are on for a campaign")
    s.add_argument("campaign", nargs="?")
