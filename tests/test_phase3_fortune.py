"""Phase 3 #10: Fortune's Ledger (luck memory from the dice log only; pays back in story, never in numbers)."""
import json, os, unittest
from helpers import *          # noqa: F401,F403
import dice, fortune as F, phase3profile as P3

TK, LT = P3.load("demo"), P3.load("demo")


def rec(seq, who, nat, expr="1d20+5", adv=None, other=None):
    faces = [nat] if other is None else [nat, other]
    return {"seq": seq, "kind": "roll", "who": who, "expr": expr, "adv": adv, "dice": [faces], "total": nat + 5}


class Ledger(unittest.TestCase):
    def setUp(self):
        fresh_home()




    def test_other_campaigns_and_non_party_rolls_are_ignored(self):
        g = {"t": 0}
        F.catch_up(g, TK, records=[rec(1, "pc_a", 1), rec(2, "offscreen:ally_d", 1), rec(3, "goblin_1", 1)])
        self.assertEqual(F.ledger(g), {})


    def test_no_boon_ever_changes_a_roll(self):
        for prof in (TK, LT):
            self.assertEqual(F.validate_boons(prof), [])
        bad = P3.merge(TK, {"fortune": {"boons": {"town": [{"id": "x", "text": "y", "bonus": 2}]}}})
        self.assertTrue(F.validate_boons(bad))


    def test_peek_owed_does_not_book(self):
        g = {"t": 0}
        self.assertEqual(F.peek_owed(g, TK), [])
        self.assertNotIn("fortune", g.get("phase3", {}))


if __name__ == "__main__":
    unittest.main()
