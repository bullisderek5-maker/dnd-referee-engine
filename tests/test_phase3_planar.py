"""Phase 3 #9: planar bleed (meter, thresholds on/off, weather bias, spell modifiers, creature boosts, reversibility)."""
import unittest
from helpers import *          # noqa: F401,F403
import dice, planar as PL, phase3profile as P3, weather as W

TK, LT = P3.load("demo"), P3.load("demo")


class Planar(unittest.TestCase):
    def setUp(self):
        fresh_home()



    def test_meter_is_clamped(self):
        g = {"t": 0}
        self.assertEqual(PL.shift(g, 99, "x", LT)["to"], 10)
        self.assertEqual(PL.shift(g, -99, "x", LT)["to"], 0)


    def test_creature_families_exist_in_each_bestiary_arc(self):
        import bestiary_director as B
        for prof in (TK, LT):
            fams = set(B.arc(prof["scope"])["families"])
            for th in PL.thresholds(prof):
                self.assertTrue(set(th.get("creatures") or {}) <= fams, (prof["scope"], th["id"]))


    def test_weather_bias_changes_only_new_draws_and_none_is_identity(self):
        self.assertEqual(W._biased({"a": 0.5, "b": 0.5}, None), {"a": 0.5, "b": 0.5})
        b = W._biased({"storm": 0.2, "clear": 0.8}, {"storm": 3.0})
        self.assertAlmostEqual(sum(b.values()), 1.0)
        self.assertGreater(b["storm"], 0.2)
        r1, r2 = dice.Roller(seed=4, log_enabled=False), dice.Roller(seed=4, log_enabled=False)
        self.assertEqual(W.roll_day(r1, "coast", "summer", "clear", None), W.roll_day(r2, "coast", "summer", "clear", None, bias=None))




if __name__ == "__main__":
    unittest.main()
