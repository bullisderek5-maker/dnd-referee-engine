#!/usr/bin/env python3.11
"""compose.py (Phase 2, FB-92): rebuild the narrator contract for ONE scope from contract/core.md + that campaign's addenda.
  python3.11 contract/compose.py --scope demo_harbor            # print the composed contract
  python3.11 contract/compose.py --scope <id> --out PATH               # write it (default dir: contract/composed/<id>.md with --write)
Layers: core.md, then every name in the scope's campaign cfg `contract_addenda` (contract/addenda/<name>.md), then packs/<pack>/narrator_addendum.md
if it has real content.  A scope with no cfg gets the CORE ONLY (no Navy / Eleint / adults-only / companion rules).
dm_loop.md is NOT touched by this tool; it stays the source of truth until the DM retires it."""
import os, re, sys, json

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
sys.path.insert(0, ENGINE)
MARK = "<!-- layer:"


def _read(p):
    with open(p, encoding="utf8") as fh:
        return fh.read()


def has_content(text):
    t = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return bool(re.sub(r"^#.*$", "", t, flags=re.M).strip())


def layers(sid):
    """-> [(label, text)] for the scope, core first."""
    import scope
    out = [("core", _read(os.path.join(HERE, "core.md")))]
    if not sid:
        return out
    cfg = scope.campaign_cfg(sid)
    for name in cfg.get("contract_addenda") or []:
        p = os.path.join(HERE, "addenda", f"{name}.md")
        if os.path.exists(p):
            out.append((f"addendum {name}", _read(p)))
    pack = (scope.registry().get(sid) or {}).get("pack") or sid
    pp = os.path.join(ENGINE, "packs", pack, "narrator_addendum.md")
    if os.path.exists(pp):
        t = _read(pp)
        if has_content(t):
            out.append((f"pack addendum {pack}", t))
    return out


def compose(sid):
    parts = []
    for label, text in layers(sid):
        parts.append(f"{MARK} {label} -->\n" + text.rstrip("\n"))
    return "\n\n".join(parts) + "\n"


def norm_lines(text):
    """Multiset-ready view: stripped, non-empty lines, layer markers dropped.  Used by the golden test (ordering and whitespace ignored)."""
    return sorted(l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith(MARK))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope"); ap.add_argument("--out"); ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    text = compose(a.scope)
    out = a.out or (os.path.join(HERE, "composed", f"{a.scope or 'core'}.md") if a.write else None)
    if out:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        open(out, "w", encoding="utf8").write(text)
        print(json.dumps({"ok": True, "scope": a.scope, "out": out, "lines": len(text.splitlines())}))
    else:
        sys.stdout.write(text)
