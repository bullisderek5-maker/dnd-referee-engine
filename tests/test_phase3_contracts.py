"""Phase 3 #1: contracts and bargains (clauses, reading, negotiation, breaches, loopholes, sealed structure-only import)."""
import json, os, unittest
from helpers import *          # noqa: F401,F403
import dice, contracts as C, phase3profile as P3

TK, LT = P3.load("demo"), P3.load("demo")


def R(seed=1):
    return dice.Roller(seed=seed, log_enabled=False)


def offer_with(prof, pid, want_prohib, seed_max=300):
    for seed in range(seed_max):
        g = {"t": 0}
        con = C.offer(g, R(seed), pid, "pc_a", "a boon", prof)
        if any(c["id"] == want_prohib for c in con["clauses"]):
            return g, con
    raise AssertionError("prohibition never drawn")


class Templates(unittest.TestCase):
    def test_every_clause_template_resolves_for_every_power_type(self):
        t = C.T()
        for ptype, pool in t["clauses"].items():
            kinds = {c["kind"] for c in pool}
            self.assertTrue({"obligation", "prohibition", "term"} <= kinds, ptype)
            for c in pool:
                txt = C._fmt(c["text"], signer="s", power="p", boon="b", days=3, collateral="c")
                self.assertNotIn("{", txt, (ptype, c["id"]))
                if c.get("loophole"):
                    self.assertTrue(c["loophole"]["skills"] and c["loophole"]["effect"] in ("void_clause", "void", "renegotiate", "turn"), c["id"])
                if c.get("penalty") and c["penalty"].get("dice"):
                    dice.parse(c["penalty"]["dice"])
            self.assertIn(ptype, t["visibility_weights"]); self.assertIn(ptype, t["collateral_by_type"])

    def test_every_campaign_power_offers(self):
        for prof in (TK, LT):
            for pid in C.powers(prof):
                g = {"t": 0}
                con = C.offer(g, R(2), pid, "x", "b", prof)
                self.assertGreaterEqual(len(con["clauses"]), 3, pid)
                self.assertTrue(any(c["kind"] == "term" and c["visibility"] == "plain" for c in con["clauses"]), pid)






if __name__ == "__main__":
    unittest.main()
