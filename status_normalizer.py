#!/usr/bin/env python3.11
"""status_normalizer.py (B7): DRY-RUN status normalizer for stale companion / NPC records.  It only PROPOSES fixes.

It reads a scope directory (creatures/*.json, party.json, companions.json, campaign.json) strictly read-only and returns a list of proposals:
  {record, field, current, proposed, why, evidence, confirm_with_owner}.
It has NO write path at all: applying a proposal is a separate, deliberate step done by a person or by a command after the DM agrees.
The live a companion case that motivated it: her creature record says status "captured" with a manual `captive` condition while she is in the party and the
companions roster has her engaged; and her record HP can disagree with the encounter copy of the same creature (the old pre-capture combatant).

CLI: python3.11 status_normalizer.py [scope_dir]   (default: the active scope) -> prints the proposals; changes nothing."""
import glob, json, os, re, sys

CAPTIVE_WORDS = {"captured", "captive", "caged", "prisoner", "bound", "surrendered"}
JOINED = {"engaged", "invested", "promotable", "companion"}
ORIGIN = re.compile(r"instance\s+([a-z0-9_]+)\s+taken", re.I)


def _read(path):
    try:
        with open(path, encoding="utf8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _creatures(sd):
    out = {}
    for p in sorted(glob.glob(os.path.join(sd, "creatures", "*.json"))):
        d = _read(p)
        if isinstance(d, dict) and d.get("id"):
            out[d["id"]] = (p, d)
    return out


def _party_members(party):
    """-> {creature_file_id: member} for every party member (sys_id wins over id)."""
    res = {}
    for mid, m in ((party or {}).get("members") or {}).items():
        res[m.get("sys_id") or mid] = m
        res.setdefault(mid, m)
    return res


def _cond_names(rec):
    return [c.get("name") if isinstance(c, dict) else str(c) for c in (rec.get("conditions") or [])]


def propose(scope_dir):
    """-> {"dry_run": True, "proposals": [...], "checked": {...}}.  Never writes anything."""
    crs = _creatures(scope_dir)
    party = _read(os.path.join(scope_dir, "party.json")) or {}
    comp = _read(os.path.join(scope_dir, "companions.json")) or {}
    camp = _read(os.path.join(scope_dir, "campaign.json")) or {}
    enc = camp.get("encounter") or {}
    combs = enc.get("combatants") or {}
    members = _party_members(party)
    cstate = comp.get("state") or {}
    with_party = set((comp.get("already_with_party") or {}).keys())
    props = []

    def add(rec, field, current, proposed, why, evidence, confirm=True):
        props.append({"record": rec, "field": field, "current": current, "proposed": proposed, "why": why, "evidence": evidence, "confirm_with_owner": confirm, "applied": False})

    for cid, (path, rec) in crs.items():
        rel = os.path.relpath(path, scope_dir)
        member = members.get(cid)
        pool_id = next((k for k in cstate if k == cid or cid.startswith(k + "_") or (member and k == next((mk for mk, mm in (party.get("members") or {}).items() if mm is member), None))), None)
        joined = bool(member) or (pool_id and (cstate[pool_id].get("status") in JOINED or pool_id in with_party))
        st_word = str(rec.get("status") or "").lower()
        # R1: a joined character whose record still says captured / captive
        if joined and st_word in CAPTIVE_WORDS:
            ev = [f"party.json lists {cid} as a {member.get('kind')} (control {member.get('control')})" if member else "companions roster says she or he is with the party",
                  f"companions.json status for {pool_id}: {cstate.get(pool_id, {}).get('status')}" if pool_id else "no companions.json entry"]
            add(rel, "status", rec.get("status"), "with the party", "record still says it is a prisoner but the character travels with the party", ev)
        caps = [c for c in (rec.get("conditions") or []) if isinstance(c, dict) and c.get("name") in ("captive", "captured") and c.get("ends") == "manual"]
        if joined and caps:
            add(rel, "conditions", caps, "remove the manual `captive` condition", "a manual captive condition never ends by itself and keeps blocking actions and recaps",
                [f"condition {caps[0].get('name')} source {caps[0].get('source')} ends manual", "character is in the party"])
        # R2: HP disagrees with an encounter copy of the same creature
        hp = (rec.get("stats") or {}).get("hp") or {}
        rhp, rmax = hp.get("current"), hp.get("max")
        kin = {cid, (member or {}).get("id")}
        for n in rec.get("notes") or []:
            m = ORIGIN.search(str(n))
            if m:
                kin.add(m.group(1))
        for kid in sorted(k for k in kin if k and k in combs):
            c = combs[kid]
            if c.get("hp") != rhp or c.get("max_hp") != rmax:
                add(rel, "stats.hp", {"current": rhp, "max": rmax}, "pick ONE source of truth", "record and the encounter copy disagree",
                    [f"encounter combatant {kid}: {c.get('hp')}/{c.get('max_hp')} on side {c.get('side')}", f"creature record: {rhp}/{rmax}",
                     "the party HP line reads the record when no live combatant carries this id (party._vitals_for)"], confirm=True)
    # R3: roster says with the party but the state is still pool
    for pid in sorted(with_party):
        if pid in cstate and cstate[pid].get("status") == "pool":
            add("companions.json", f"state.{pid}.status", "pool", "introduced", "already_with_party lists this companion but their state is still pool", [f"already_with_party: {pid}"])
    return {"dry_run": True, "proposals": props, "checked": {"creatures": len(crs), "party_members": len(members), "companions": len(cstate), "combatants": len(combs)}}


def format_report(res):
    L = [f"STATUS NORMALIZER (dry run, nothing was changed): {len(res['proposals'])} proposal(s); checked {res['checked']}"]
    for i, p in enumerate(res["proposals"], 1):
        L.append(f"{i}. {p['record']} :: {p['field']}: {p['current']!r} -> {p['proposed']!r}")
        L.append(f"   why: {p['why']}")
        for e in p["evidence"]:
            L.append(f"   - {e}")
    return "\n".join(L)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        d = sys.argv[1]
    else:
        import scope
        d = scope.scope_dir(scope.active())
    print(format_report(propose(d)))
