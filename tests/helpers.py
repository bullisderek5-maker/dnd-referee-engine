import os, sys, tempfile, shutil, json
os.environ.setdefault("DND_ENGINE_TEST", "1")      # FB-49: any test process is in test mode (never touches the live data dir)
os.environ.setdefault("DND_ALLOW_LEGACY_STORE", "1")      # Phase 0 (FB-81): old tests activate unregistered campaigns (mock_pass...) in a throwaway home; test_phase0_scopes.py / test_fb33 clear this to prove the refusal
HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
sys.path.insert(0, ENGINE)


def fresh_home():
    d = tempfile.mkdtemp(prefix="dndtest_")
    os.environ["DND_ENGINE_HOME"] = d
    # pre-v2.1 tests exercise the legacy "bare social turn" path; v2.1 tests switch the words gate on explicitly (settings.set_value)
    with open(os.path.join(d, "table_settings.json"), "w") as fh:
        json.dump({"require_words": False}, fh)
    return d


def world(seed=1, monsters_list=(), pcs=("fighter", "wizard"), level=None, log=False):
    """In-memory world: (rules, roller, ai, state). monsters_list = [(name, pos)]; PCs placed at A1.. unless set."""
    import dice, state as S, rules as R, ai as AI
    roller = dice.Roller(seed=seed, log_enabled=log)
    st = S.new_state("test")
    enc = S.new_encounter("test")
    st["encounter"] = enc
    rules = R.Rules(st, roller)
    aiobj = AI.AI(rules, roller)
    for i, n in enumerate(pcs):
        c = S.make_pc_from_json(enc, S.load_pc_file(os.path.join(ENGINE, "pcs", f"test_{n}.json")), pos=f"C{5 + i}", level=level)
        enc["combatants"][c["id"]] = c
    for name, pos in monsters_list:
        c = S.make_monster(enc, name, pos=pos)
        enc["combatants"][c["id"]] = c
    return rules, roller, aiobj, st
