"""DMG-2024 build area 7: the adjudication brain."""
import unittest
from helpers import *          # noqa: F401,F403
import dice, dmgprofile as DP, adjudicate as AJ, rulestack as RS


class Adjudicate(unittest.TestCase):
    def setUp(self):
        fresh_home()

    def test_roll_only_if_uncertain_and_failure_matters(self):
        self.assertTrue(AJ.should_roll()["roll"])
        self.assertEqual(AJ.should_roll(uncertain=False)["decision"], "certain_success")
        self.assertEqual(AJ.should_roll(matters=False)["decision"], "failure_trivial")
        self.assertEqual(AJ.should_roll(pressure=False, retry=True)["decision"], "take_your_time")
        self.assertEqual(AJ.should_roll(impossible=True)["decision"], "impossible")
        self.assertEqual(AJ.should_roll(passive=True)["decision"], "passive")

    def test_dc_comes_from_the_ladder(self):
        self.assertEqual(AJ.dc("hard")["dc"], 20)
        self.assertEqual(AJ.dc(official="extreme_cold_save")["dc"], 10)
        with self.assertRaises(ValueError):
            AJ.dc("ridiculous")


    def test_improvised_damage_scales_by_severity_and_level(self):
        self.assertEqual(AJ.improvised_damage("dangerous", 3)["dice"], "2d10")          # = SRD deadly trap, levels 1-4
        self.assertEqual(AJ.improvised_damage("dangerous", 6)["dice"], "4d10")
        self.assertEqual(AJ.improvised_damage("setback", 18)["dice"], "10d10")
        r = AJ.improvised_damage("deadly", 6, dice.Roller(seed=1))
        self.assertTrue(10 <= r["rolled"] <= 100)
        self.assertEqual(r["save_dc"], 17)
        with self.assertRaises(ValueError):
            AJ.improvised_damage("ouch", 1)

    def test_improvised_answers_stay_canon(self):
        g = {"t": 10}
        AJ.answer(g, "Innkeeper's brother", "Holt, a ferryman")
        self.assertEqual(AJ.recall(g, "innkeeper's  brother")["answer"], "Holt, a ferryman")
        AJ.answer(g, "Innkeeper's brother", "holt, a ferryman")                         # same answer is fine
        with self.assertRaises(ValueError):
            AJ.answer(g, "Innkeeper's brother", "Bram, a smith")
        AJ.answer(g, "Innkeeper's brother", "Bram, a smith", supersede=True)
        self.assertEqual(AJ.recall(g, "Innkeeper's brother")["answer"], "Bram, a smith")
        self.assertEqual(g["dmg"]["adjudication"]["history"][0]["answer"], "Holt, a ferryman")

    def test_ruling_lands_in_the_rules_stack(self):
        g = {}
        AJ.ruling(g, "rule:hide", {"check": "contested by the best active Perception"}, why="table call")
        self.assertEqual(RS.resolve("rule:hide", sid="demo", g=g)["winner"], "table_ruling")


if __name__ == "__main__":
    unittest.main()
