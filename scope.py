#!/usr/bin/env python3.11
"""scope.py: CAMPAIGN-SCOPED STORAGE (FB-33).  Each registered campaign (data/campaign_scopes.json) owns its own
  <data>/world/campaigns/<scope>/campaign.json (+ events/, backups/) and  .../creatures/  and  .../seed.json
so character records, HP, resources and the XP ledger of one campaign are never touched by playing another.
The active scope is a pointer file  <data>/active_scope.json  ({"scope": "<id>"}).  No pointer (or an unknown id) = the legacy single-store layout,
so a pre-FB-33 saved game (data/campaign.json) still loads unchanged.  The dice audit log is global and NOT scoped (fairness is unaffected).

CLI:  cli.py campaign-scope [--use ID] [--list]      """
import json, os, shutil

import dice

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
REGISTRY = os.path.join(ENGINE_DIR, "data", "campaign_scopes.json")


def registry():
    try:
        return json.load(open(REGISTRY, encoding="utf8")).get("scopes", {})
    except Exception:
        return {}


class ScopeRefused(ValueError):          # ValueError so cli activate reports a clean ok:false, not a traceback
    """Phase 0 (FB-81): an unregistered campaign may not fall back to the legacy single store (the co-DM's mountain save)."""


LEGACY_ENV = "DND_ALLOW_LEGACY_STORE"        # set to 1 to knowingly run an UNREGISTERED campaign in the legacy store


def legacy_allowed():
    return os.environ.get(LEGACY_ENV, "").strip().lower() in ("1", "true", "yes")


def require_scope(campaign, legacy=False):
    """Phase 0: -> scope id for `campaign`, or None ONLY when the explicit legacy flag is given (arg or env). Otherwise an unregistered campaign is refused."""
    sid = scope_for(campaign)
    if sid or legacy or legacy_allowed():
        return sid
    raise ScopeRefused(f"campaign {campaign!r} is not registered to a scope, so it would write into the legacy store (the mountain save). "
                       f"Register it in engine/data/campaign_scopes.json (see dm_loop.md 000ak) or open a registered campaign. "
                       f"To knowingly use the legacy store, set {LEGACY_ENV}=1.")


def scope_for(campaign):
    """campaign id / pack id / alias -> scope id, or None (not registered: legacy layout)."""
    if not campaign:
        return None
    for sid, d in registry().items():
        if campaign == sid or campaign in d.get("aliases", []):
            return sid
    return None


def pointer_path():
    return os.path.join(dice.data_dir(), "active_scope.json")


def active():
    try:
        sid = json.load(open(pointer_path(), encoding="utf8")).get("scope")
    except Exception:
        return None
    return sid if sid in registry() else None


def codename(sid=None):
    """FB-170: the campaign's two-word codename (data/campaign_scopes.json `codename`), or None.
    Defaults to the active scope. Gatekeep, the demo setting, etc."""
    sid = sid or active()
    if not sid:
        return None
    return (registry().get(sid) or {}).get("codename")


def scope_dir(sid):
    d = os.path.join(dice.data_dir(), "world", "campaigns", sid)
    live = os.path.realpath(os.path.join(dice.LIVE_DATA_DIR, "world", "campaigns"))
    if dice.test_mode() and os.path.realpath(d).startswith(live + os.sep):     # FB-49: tests/proofs can never address a LIVE campaign scope
        raise RuntimeError(f"FB-49 guard: test/proof mode refuses to touch the live scope {sid!r} ({d})")
    return d


def state_path():
    sid = active()
    return os.path.join(scope_dir(sid), "campaign.json") if sid else os.path.join(dice.data_dir(), "campaign.json")


def creatures_root():
    sid = active()
    return os.path.join(scope_dir(sid), "creatures") if sid else os.path.join(dice.data_dir(), "world", "creatures")


def seed_path():
    sid = active()
    return os.path.join(scope_dir(sid), "seed.json") if sid else os.path.join(dice.data_dir(), "world", "seed.json")


def sheets_dir(sid=None):
    sid = sid or active()
    rel = registry().get(sid, {}).get("sheets") if sid else None
    return os.path.join(ENGINE_DIR, rel) if rel else None


def migrate_legacy(sid):
    """COPY (never move) the legacy store into the scope of its owner, once. Returns what was copied ([] if nothing/not the owner/already done)."""
    d = registry().get(sid, {})
    if not d.get("legacy_owner"):
        return []
    base = dice.data_dir()
    tgt = scope_dir(sid)
    legacy_state = os.path.join(base, "campaign.json")
    if os.path.exists(os.path.join(tgt, "campaign.json")) or not os.path.exists(legacy_state):
        return []
    copied = []
    os.makedirs(tgt, exist_ok=True)
    shutil.copy2(legacy_state, os.path.join(tgt, "campaign.json")); copied.append("campaign.json")
    for sub, src in (("events", os.path.join(base, "events")), ("creatures", os.path.join(base, "world", "creatures"))):
        if os.path.isdir(src) and not os.path.exists(os.path.join(tgt, sub)):
            shutil.copytree(src, os.path.join(tgt, sub)); copied.append(sub)
    seed = os.path.join(base, "world", "seed.json")
    if os.path.exists(seed):
        shutil.copy2(seed, os.path.join(tgt, "seed.json")); copied.append("seed.json")
    return copied


def use(campaign_or_scope):
    """Select the scope for a campaign (creating / migrating it). Returns {scope, copied, dir} or {scope: None} for an unregistered campaign (pointer cleared)."""
    sid = scope_for(campaign_or_scope)
    if sid is None:
        return {"scope": None, "copied": [], "dir": None}
    copied = migrate_legacy(sid)
    os.makedirs(os.path.join(scope_dir(sid), "creatures"), exist_ok=True)
    os.makedirs(dice.data_dir(), exist_ok=True)
    tmp = pointer_path() + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump({"scope": sid}, fh)
    os.replace(tmp, pointer_path())
    return {"scope": sid, "copied": copied, "dir": scope_dir(sid)}


def clear():
    try:
        os.remove(pointer_path())
    except OSError:
        pass


def status():
    sid = active()
    return {"active": sid, "state": state_path(), "creatures": creatures_root(), "registered": {k: v.get("title") for k, v in registry().items()}}


def logs_dir(session):
    """FB-45: <DND_ENGINE_HOME or engine>/logs/<session> for the legacy (mountain) store, and  .../logs/<scope>/<session>  for every other
    registered scope, so two games that both number their sessions S001 can never overwrite each other's transcript / chat log / board / encounter logs."""
    base = dice.engine_home()                    # A8: a bare test process never writes logs into the live engine tree
    sid = active()
    ent = registry().get(sid, {}) if sid else {}
    if sid and (not ent.get("legacy_owner") or ent.get("scoped_logs")):          # 20261104: registry flag scoped_logs keeps a legacy-owner scope out of logs/<session>
        return os.path.join(base, "logs", sid, session)
    return os.path.join(base, "logs", session)


# ====================================================================== Phase 1 (FB-92): CAMPAIGN CONFIG instead of hardcoded SCOPE_ID gates
CFG_NAME = "campaign_cfg.json"
SCHEMA_CFG = "dnd-campaign-cfg/1"
MODULES = ("affinity", "companion", "reactive", "crewpay", "crewmotive", "crewroster", "fatigue", "rest", "ship_camp", "offscreen", "xpledger", "party",
           "drive_sync", "navy_terms", "eleint_calendar", "adults_only", "tansy_translation", "voice_knowledge_lore", "gravity")


class CampaignCfg:
    """Read-only view of one campaign's config.  An unknown scope, a scope with no cfg file, or no active scope = EVERYTHING OFF (safe default)."""

    def __init__(self, sid, data=None, source=None):
        self.sid, self.data, self.source = sid, dict(data or {}), source

    def enabled(self, module):
        return bool(self.sid) and module in (self.data.get("modules_enabled") or [])

    def get(self, key, default=None):
        return self.data.get(key, default)

    @property
    def modules_enabled(self):
        return list(self.data.get("modules_enabled") or [])

    @property
    def perspective(self):
        return self.data.get("perspective")

    @property
    def owners(self):
        return dict(self.data.get("owners") or {})

    @property
    def profiles(self):
        return dict(self.data.get("profiles") or {})

    def dm_only_fields(self):
        return list(self.data.get("dm_only_fields") or [])

    def public(self):
        """The cfg without its DM-only fields (safe to show a player-facing surface)."""
        hide = set(self.dm_only_fields()) | {"dm_only_fields"}
        return {k: v for k, v in self.data.items() if k not in hide}


def cfg_candidates(sid):
    out = []
    try:
        out.append(os.path.join(scope_dir(sid), CFG_NAME))                      # a scope's own override (new campaigns write theirs here, never the primary scope)
    except Exception:
        pass
    pack = (registry().get(sid) or {}).get("pack") or sid
    out.append(os.path.join(ENGINE_DIR, "packs", pack, CFG_NAME))                  # authored cfg beside the pack (the sea cfg lives here)
    return out


def campaign_cfg(sid=None):
    """-> CampaignCfg for `sid` (default: the active scope).  NEVER raises; no scope / no file = all modules off."""
    try:
        sid = sid or active()
    except Exception:
        sid = None
    if not sid:
        return CampaignCfg(None)
    for p in cfg_candidates(sid):
        try:
            with open(p, encoding="utf8") as fh:
                return CampaignCfg(sid, json.load(fh), p)
        except Exception:
            continue
    return CampaignCfg(sid)


def module_enabled(module, sid=None):
    return campaign_cfg(sid).enabled(module)


def require_active_scope(what="this command"):
    """Replaces silent fallbacks to a default campaign: raise when no scope is active."""
    sid = active()
    if not sid:
        raise ScopeRefused(f"{what} needs an active campaign scope, and none is active. Run `activate <campaign>` (or `campaign open <id>`) first.")
    return sid
