#!/usr/bin/env python3.11
"""Oath tracker for an oath-bound companion (e.g. a paladin, Oath of the Crown). DM-ONLY.
the DM's ruling (2026-11-03): NO forced Oathbreaker path and NO guardrails against breaking. The oath is a baseline; her mood/affinity
move with play. `strain` records witnessed or tempting acts; `break` records an ACTUAL violation by her own act or knowing complicity.
Nothing here triggers a fall automatically: only `break` (a DM judgement of a real act) sets status 'fallen' and logs the pivot.
usage: oath.py status [id] | strain [id] <tenet> <weight 1-3> <note> | break [id] <tenet> <note> | atone [id] <note> | tenets [id]"""
import json, sys, os, shutil, time
HERE = os.path.dirname(os.path.abspath(__file__))
def _companions_path():
    """Phase 1 (FB-92): the file lives in the ACTIVE scope (needs the companion module enabled), not a hardcoded sea path."""
    import scope
    if not scope.campaign_cfg().enabled("companion"):
        raise SystemExit("oath.py: the active campaign has no companion module (activate the campaign that owns the companions first)")
    return os.path.join(scope.scope_dir(scope.active()), 'companions.json')
DEFAULT = {"subclass": "Oath of the Crown", "source": "Sword Coast Adventurer's Guide (legacy); needs DM ok (D-006 yes)",
           "tenets": {"Law": "The law is the foundation of civilization; it must be respected.",
                      "Loyalty": "Keep your word; stand by those you serve and those who serve you.",
                      "Courage": "Never fear to act, though caution is wise.",
                      "Responsibility": "Own your actions and their consequences; answer for wrongs you cause."},
           "status": "sworn", "strain": 0, "log": [],
           "pivot": "On `break`: she loses oath features until atoned; Oathbreaker (DMG) is the pivot option, DM and the DM decide mechanics. No auto-fall, no barrier."}

def load():
    return json.load(open(_companions_path()))
def save(d):
    F = _companions_path()
    shutil.copy(F, F + '.bak-oath-' + time.strftime('%H%M%S'))
    json.dump(d, open(F, 'w'), indent=1, ensure_ascii=False)
def get(d, cid):
    st = d['state'][cid]
    return st.setdefault('oath', json.loads(json.dumps(DEFAULT)))
def band(o):
    if o['status'] == 'fallen': return 'fallen'
    n = o['strain']
    return 'steady' if n < 3 else 'wavering (she may raise it herself)' if n < 6 else 'at risk (tells show; still her choice)'
def main(a):
    if not a: print(__doc__); return
    cmd, rest = a[0], a[1:]
    cid = 'companion'
    if rest: cid, rest = rest[0], rest[1:]
    d = load(); o = get(d, cid)
    if cmd == 'status':
        print(json.dumps({"id": cid, "status": o['status'], "strain": o['strain'], "band": band(o), "events": len(o['log'])}, indent=1))
    elif cmd == 'tenets':
        print(json.dumps(o['tenets'], indent=1))
    elif cmd == 'strain':
        tenet, w, note = rest[0], int(rest[1]), ' '.join(rest[2:])
        assert tenet in o['tenets'], list(o['tenets']); assert 1 <= w <= 3
        o['strain'] += w; o['log'].append({"kind": "strain", "tenet": tenet, "weight": w, "note": note})
        save(d); print(json.dumps({"strain": o['strain'], "band": band(o)}))
    elif cmd == 'break':
        tenet, note = rest[0], ' '.join(rest[1:])
        assert tenet in o['tenets']
        o['status'] = 'fallen'; o['log'].append({"kind": "break", "tenet": tenet, "note": note})
        save(d); print(json.dumps({"status": "fallen", "pivot": o['pivot']}))
    elif cmd == 'atone':
        o['status'] = 'sworn'; o['strain'] = 0; o['log'].append({"kind": "atone", "note": ' '.join(rest)})
        save(d); print(json.dumps({"status": "sworn"}))
    else:
        print(__doc__)
if __name__ == '__main__':
    main(sys.argv[1:])
