#!/usr/bin/env python3.11
"""split_dm_loop.py (Phase 2, FB-92): split engine/dm_loop.md into contract/core.md + contract/addenda/demo_harbor.md.
dm_loop.md stays the SOURCE until the golden test passes; this tool only WRITES the two layer files (never dm_loop.md).
  python3.11 contract/split_dm_loop.py --write      # regenerate the layer files from the current dm_loop.md
  python3.11 contract/split_dm_loop.py              # dry run: print counts
Rules: whole sections whose id is in SEA_SECTIONS go to the sea addendum; in every other section, any LINE that names the sea setting
(Navy, Eleint, adults-only) is moved to the addendum under a marker comment, verbatim."""
import os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
SRC = os.path.join(ENGINE, "dm_loop.md")
CORE = os.path.join(HERE, "core.md")
SEA = os.path.join(HERE, "addenda", "demo_harbor.md")

SEA_SECTIONS = {"000c", "000e", "000h", "000i", "000j", "000m", "000n", "000o", "000p", "000q", "000r", "000v", "000w", "000ab", "000ac", "000ad",
                "000ae", "000ag", "000al", "000am", "000an", "000ap"}
SEA_LINE = re.compile(r"Navy|Eleint|adults-only|adults only")
MARK = "<!-- layer:"


def section_id(head):
    m = re.match(r"##\s+(\S+?)\.?(\s|$)", head)
    return m.group(1) if m else head


def sections(text):
    out, cur = [], {"head": None, "lines": []}
    for ln in text.split("\n"):
        if ln.startswith("## "):
            out.append(cur); cur = {"head": ln, "lines": []}
        else:
            cur["lines"].append(ln)
    out.append(cur)
    return out


def split(text):
    core, sea = [], []
    for sec in sections(text):
        head, lines = sec["head"], sec["lines"]
        sid = section_id(head) if head else None
        if head and sid in SEA_SECTIONS:
            sea += [head] + lines
            continue
        keep, moved = [], []
        for ln in lines:
            (moved if SEA_LINE.search(ln) else keep).append(ln)
        if head:
            core.append(head)
        core += keep
        if moved:
            sea += [f"{MARK} sea lines lifted from core section {sid or 'preamble'} -->"] + moved + [""]
    return "\n".join(core), "\n".join(sea)


if __name__ == "__main__":
    text = open(SRC, encoding="utf8").read()
    core, sea = split(text)
    print(f"dm_loop.md {len(text.splitlines())} lines -> core {len(core.splitlines())}, sea addendum {len(sea.splitlines())}")
    if "--write" in sys.argv:
        os.makedirs(os.path.dirname(SEA), exist_ok=True)
        open(CORE, "w", encoding="utf8").write(core.rstrip("\n") + "\n")
        open(SEA, "w", encoding="utf8").write(MARK + " sea addendum (scope demo_harbor) -->\n" + sea.rstrip("\n") + "\n")
        print("wrote", CORE, SEA)
