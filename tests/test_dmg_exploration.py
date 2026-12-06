"""DMG-2024 build area 8: exploration (pace, navigation, foraging, marching, light, environment, hazards, traps, doors, chases, dressing)."""
import unittest
from helpers import *          # noqa: F401,F403
import dice, dmgprofile as DP, exploration as X

TK, LT = DP.load("demo"), DP.load("demo")


class Exploration(unittest.TestCase):
    def setUp(self):
        fresh_home()


    def test_navigation_and_foraging(self):
        r = X.navigate(dice.Roller(seed=1), "mountain", d20=1, prof=TK)
        self.assertFalse(r["pass"]); self.assertIn("astray_hours", r); self.assertTrue(r["complication"])
        r = X.forage(dice.Roller(seed=1), "coastal", d20=15, mod=2, prof=LT)
        self.assertTrue(r["pass"]); self.assertTrue(r["water"]); self.assertGreaterEqual(r["food_person_days"], 1)
        self.assertFalse(X.forage(dice.Roller(seed=1), "desert", d20=19, mod=5)["water"])
        d = X.encounter_distance(dice.Roller(seed=1), "underdark")
        self.assertTrue(20 <= d["feet"] <= 120)

    def test_marching_light(self):
        g = {}
        X.march(g, {"front": ["pc_a"], "middle": ["ally_d"], "rear": ["pc_b"]})
        self.assertEqual(X.first_in_line(g), ["pc_a"])
        self.assertEqual(X.first_in_line(g, "behind"), ["pc_b"])
        self.assertEqual(X.light(["torch"], 15)["light"], "bright")
        self.assertEqual(X.light(["torch"], 35)["light"], "dim")
        self.assertEqual(X.light(["torch"], 50)["light"], "dark")
        self.assertEqual(X.light(["torch"], 50, darkvision=60)["as_seen"], "dim")


    def test_hazards(self):
        f = X.hazard("falling", 250, dice.Roller(seed=1))
        self.assertEqual(f["dice"], "20d6")
        self.assertTrue(20 <= f["rolled"] <= 120)
        self.assertIn("Exhaustion", X.hazard("suffocation")["rule"])




if __name__ == "__main__":
    unittest.main()
