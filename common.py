#!/usr/bin/env python3.11
"""common.py: shared paths + tiny helpers for the v2 modules.

STATIC data (tables, matrices, moves.json) ships with the code in engine/data/ and is never redirected.
RUNTIME data (creature records, logs, world state) lives under dice.data_dir() (honours DND_ENGINE_HOME, so tests use temp dirs).
"""
import os, json, re
import dice

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(ENGINE_DIR, "data")
TABLES_DIR = os.path.join(STATIC_DIR, "tables")


def static_path(*parts):
    return os.path.join(STATIC_DIR, *parts)


def load_static(name):
    return dice.read_json(static_path(name))


def runtime_dir(*parts):
    d = os.path.join(dice.data_dir(), *parts)
    os.makedirs(d, exist_ok=True)
    return d


def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")


def atomic_write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        json.dump(obj, fh, indent=1, ensure_ascii=False, default=str)
    os.replace(tmp, path)


def clamp(x, lo, hi):
    return max(lo, min(hi, x))
