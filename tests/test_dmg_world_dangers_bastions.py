"""DMG-2024 build area 10: world layer (settlements, gods, planes), dangers (curses, contagions, poisons, fear/stress, death, gifts), bastions."""
import unittest
from helpers import *          # noqa: F401,F403
import dice, settings, dmgprofile as DP, world_layer as W, dangers as DG, bastion as B

TK, LT = DP.load("demo"), DP.load("demo")




class Dangers(unittest.TestCase):
    def setUp(self):
        fresh_home()

    def test_curses_and_possession(self):
        g = {}
        c = DG.curse(dice.Roller(seed=1), g, "pc_a")
        self.assertEqual(c["potency_spell_level"], 9)
        self.assertTrue(c["active"])
        p = DG.possess(dice.Roller(seed=1), g, "ally_d", d20=2)
        self.assertTrue(p["possessed"])
        self.assertFalse(DG.possess(dice.Roller(seed=1), g, "ally_d", d20=18)["possessed"])



    def test_fear_stress_optional(self):
        self.assertFalse(DG.fear("terrifying", TK)["enabled"])
        prof = DP.merge(TK, {"switches": {"opt_fear_stress": True}})
        self.assertEqual(DG.fear("terrifying", prof)["dc"], 15)
        st = DG.stress("severe", dice.Roller(seed=1), prof)
        self.assertTrue(3 <= st["rolled"] <= 18)

    def test_revival_windows(self):
        r = DG.revive(0.0005)
        self.assertIn("revivify", r["possible"])
        r = DG.revive(5, dice.Roller(seed=1))
        self.assertNotIn("revivify", r["possible"]); self.assertIn("raise_dead", r["possible"]); self.assertIn("complication", r)
        self.assertEqual(sorted(DG.revive(40000)["possible"]), ["true_resurrection"])





if __name__ == "__main__":
    unittest.main()
