#!/usr/bin/env python3.11
"""drivesync.py (FB-39): push the PLAYER-SAFE board (PDF + PNG) to ONE private Google Drive folder per campaign scope, updating the SAME file ids in place
so the link / phone view never changes.  Drive folder: 'DnD Beta Test (private)' / 'DnD Boards - <campaign title> (private)'.

HARD RULES (enforced in code, tested):
  * only the files player_view.pdf / player_view.png may be uploaded; any path containing _dm_only, dm_view, a 'dm' layer file, transcripts, packs is refused.
  * never changes sharing or permissions (files stay private to the owner).
  * a failure never breaks a game command: it is logged (drivesync_failures.log in the scope dir) and the 'pending' flag makes the next push retry.
  * default OFF; per-scope flag in <scope dir>/drivesync.json  ("enabled").
"""
import os, sys, json, time, hashlib, subprocess, re

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)
GOOGLE_DIR = os.environ.get("DND_GOOGLE_DIR", os.path.join(ENGINE_DIR, "integrations", "google"))  # optional; Drive sync is OFF by default
PARENT_NAME = "DnD Beta Test (private)"
ALLOWED_NAMES = {"player_view.pdf": "application/pdf", "player_view.png": "image/png"}
FORBIDDEN_FRAGMENTS = ("_dm_only", "dm_view", "dm_tokens", "transcript", "/packs/", "demoworld")
BLOCKED_SCOPE_WORDS = ("demoworld", "oneshot", "one_shot", "sealed")
# Phase 0 (FB-81): ALLOW-LIST.  the DM's rule: everything in Drive stays private; sync is authorized ONLY for the primary campaign's player-view board.
# Every other scope (incl. new ones, the mountain game, one-shots) is refused by default.  Adding a scope here needs the DM's say-so.
ALLOWED_SCOPES = frozenset({"demo_harbor"})


class DriveSyncRefused(Exception):
    pass


def assert_player_safe(path):
    """Raise unless `path` is exactly a player board file. DM view, _dm_only anything, transcripts: refused."""
    p = os.path.abspath(str(path)).replace("\\", "/")
    low = p.lower()
    for frag in FORBIDDEN_FRAGMENTS:
        if frag in low:
            raise DriveSyncRefused(f"refusing to upload (forbidden path fragment {frag!r}): {os.path.basename(p)}")
    base = os.path.basename(low)
    if base not in ALLOWED_NAMES:
        raise DriveSyncRefused(f"refusing to upload (not a player board file): {base}")
    if "/board/" not in low:
        raise DriveSyncRefused("refusing to upload (not inside a board folder)")
    return p


def _scope():
    import scope
    return scope


def scope_info(sid):
    return _scope().registry().get(sid) or {}


def cfg_path(sid):
    return os.path.join(_scope().scope_dir(sid), "drivesync.json")


def load_cfg(sid):
    try:
        return json.load(open(cfg_path(sid), encoding="utf8"))
    except Exception:
        return {"enabled": False, "folder_id": None, "files": {}, "pending": False}


def save_cfg(sid, cfg):
    p = cfg_path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    json.dump(cfg, open(tmp, "w", encoding="utf8"), indent=1)
    os.replace(tmp, p)


def scope_allowed(sid):
    # Phase 1 (FB-92): the authority is the campaign cfg (modules_enabled has "drive_sync"); ALLOWED_SCOPES above is kept as the documented mirror.
    if not sid or sid not in _scope().registry() or not _scope().campaign_cfg(sid).enabled("drive_sync"):
        return False
    return not any(w in sid.lower() for w in BLOCKED_SCOPE_WORDS)


def enabled(sid=None):
    sid = sid or _scope().active()
    return bool(scope_allowed(sid) and load_cfg(sid).get("enabled"))


def log_failure(sid, msg):
    try:
        with open(os.path.join(_scope().scope_dir(sid), "drivesync_failures.log"), "a", encoding="utf8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
        cfg = load_cfg(sid); cfg["pending"] = True; cfg["last_error"] = msg[:300]; save_cfg(sid, cfg)
    except Exception:
        pass


# ------------------------------------------------------------------ Drive client (mock point)
def service():
    if GOOGLE_DIR not in sys.path:
        sys.path.insert(0, GOOGLE_DIR)
    from google_auth import get_credentials          # existing shared helper; credentials are never read or printed here
    from googleapiclient.discovery import build
    return build("drive", "v3", credentials=get_credentials("primary"), cache_discovery=False)


def _q(s):
    return s.replace("\\", "\\\\").replace("'", "\\'")


def _find(svc, name, parent=None):
    q = f"name = '{_q(name)}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    if parent:
        q += f" and '{parent}' in parents"
    r = svc.files().list(q=q, fields="files(id,name)", pageSize=5).execute()
    f = r.get("files", [])
    return f[0]["id"] if f else None


def ensure_folder(svc, sid, cfg):
    if cfg.get("folder_id"):
        return cfg["folder_id"]
    parent = _find(svc, PARENT_NAME)
    if not parent:
        raise RuntimeError(f"Drive folder {PARENT_NAME!r} not found")
    title = scope_info(sid).get("title") or sid
    name = f"DnD Boards - {title} (private)"
    fid = _find(svc, name, parent)
    if not fid:
        fid = svc.files().create(body={"name": name, "mimeType": "application/vnd.google-apps.folder", "parents": [parent]}, fields="id").execute()["id"]
    cfg["folder_id"] = fid
    return fid


def upload_inplace(svc, cfg, key, name, path, folder_id):
    """Create the file once, then update the SAME file id with new media. Skips if content unchanged."""
    from googleapiclient.http import MediaFileUpload
    assert_player_safe(path)
    mime = ALLOWED_NAMES[os.path.basename(path).lower()]
    digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
    ent = cfg["files"].get(key) or {}
    if ent.get("id") and ent.get("sha") == digest and ent.get("name") == name:
        return ent["id"], False
    media = MediaFileUpload(path, mimetype=mime, resumable=False)
    fid = ent.get("id")
    if fid:
        try:
            svc.files().update(fileId=fid, body={"name": name}, media_body=media, fields="id").execute()
        except Exception as e:
            if "404" in str(e) or "notFound" in str(e):
                fid = None
            else:
                raise
    if not fid:
        fid = svc.files().create(body={"name": name, "parents": [folder_id]}, media_body=media, fields="id").execute()["id"]
    cfg["files"][key] = {"id": fid, "name": name, "sha": digest, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    return fid, True


def _safe_name(s):
    return re.sub(r"[^A-Za-z0-9 ._()'-]", "", s).strip() or "board"


def board_files(sess=None):
    """-> (scene title, {pdf, png}) of the current PLAYER view in the board folder."""
    import boardrender
    if sess is None:
        st, sess = boardrender.read_state()
    bd = boardrender.board_dir(sess)
    pdf, png = os.path.join(bd, "player_view.pdf"), os.path.join(bd, "player_view.png")
    title = "Board"
    try:
        tok = json.load(open(os.path.join(bd, "player_tokens.json"), encoding="utf8"))
        import mapingest as MI
        title = MI.load(tok["map"]).get("title") or tok["map"]
        if any(w in (tok["map"] + title).lower() for w in BLOCKED_SCOPE_WORDS):
            raise DriveSyncRefused("a sealed one-shot board is kept out of Drive")
    except DriveSyncRefused:
        raise
    except Exception:
        pass
    return title, {"pdf": pdf, "png": png}


def push(sid=None, sess=None, svc=None, force=False):
    """Push the current player board. -> dict. Raises nothing the caller must handle except DriveSyncRefused/RuntimeError (callers catch)."""
    sid = sid or _scope().active()
    if not scope_allowed(sid):
        raise DriveSyncRefused(f"scope {sid!r} is not eligible for Drive sync (allow-list: {sorted(ALLOWED_SCOPES)})")
    cfg = load_cfg(sid)
    if not cfg.get("enabled") and not force:
        return {"ok": True, "skipped": "drive_sync is off"}
    title, files = board_files(sess)
    for p in files.values():
        if not os.path.exists(p):
            raise RuntimeError("no player board rendered yet")
        assert_player_safe(p)
    svc = svc or service()
    folder = ensure_folder(svc, sid, cfg)
    scene = _safe_name(title)
    ups = {}
    for kind, ext in (("pdf", "pdf"), ("png", "png")):
        for key, name in ((f"scene-{scene}-{kind}", f"Board - {scene} (player view).{ext}"), (f"latest-{kind}", f"Latest.{ext}")):
            fid, changed = upload_inplace(svc, cfg, key, name, files[kind], folder)
            ups[name] = {"id": fid, "changed": changed}
    cfg["pending"] = False; cfg.pop("last_error", None); cfg["last_push"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_cfg(sid, cfg)
    return {"ok": True, "folder_id": folder, "files": ups}


def push_guarded(sid=None, **kw):
    """push() that never raises: failures are logged and flagged for retry."""
    sid = sid or _scope().active()
    try:
        return push(sid, **kw)
    except BaseException as e:
        if isinstance(e, KeyboardInterrupt):
            raise
        log_failure(sid, f"{type(e).__name__}: {e}")
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}


def push_background(sid=None):
    """Fire-and-forget detached process (non-blocking). Never raises."""
    try:
        sid = sid or _scope().active()
        if not enabled(sid):
            return False
        env = dict(os.environ)
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "push-quiet", "--scope", sid], cwd=ENGINE_DIR, env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except Exception:
        return False


def status(sid=None):
    sid = sid or _scope().active()
    cfg = load_cfg(sid) if sid else {}
    return {"scope": sid, "eligible": scope_allowed(sid), "enabled": bool(cfg.get("enabled")), "folder_id": cfg.get("folder_id"),
            "files": {k: v.get("name") for k, v in (cfg.get("files") or {}).items()}, "pending_retry": bool(cfg.get("pending")),
            "last_push": cfg.get("last_push"), "last_error": cfg.get("last_error")}


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Drive board sync (player view only)")
    ap.add_argument("cmd", choices=["status", "on", "off", "push", "push-quiet"])
    ap.add_argument("--scope")
    a = ap.parse_args(argv)
    sid = a.scope or _scope().active()
    if a.cmd in ("on", "off"):
        if not scope_allowed(sid):
            print(json.dumps({"ok": False, "error": f"scope {sid!r} is not registered / eligible"})); return 2
        cfg = load_cfg(sid); cfg["enabled"] = a.cmd == "on"; save_cfg(sid, cfg)
    if a.cmd == "push-quiet":
        return 0 if push_guarded(sid).get("ok") else 1
    if a.cmd == "push":
        r = push_guarded(sid, force=True); print(json.dumps(r, indent=1)); return 0 if r.get("ok") else 1
    print(json.dumps(status(sid), indent=1)); return 0


if __name__ == "__main__":
    sys.exit(main())
