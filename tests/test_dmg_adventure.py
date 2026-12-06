"""DMG-2024 build area 4: the adventure architect, read by director.py and planner.py."""
import os, tempfile, unittest
from helpers import *          # noqa: F401,F403
import dice, dmgprofile as DP, adventure as A



class Adventure(unittest.TestCase):
    def setUp(self):
        fresh_home()

    def test_skeleton_and_validator_gaps(self):
        prof = DP.load("demo")
        adv = A.new("t1", "a premise", "", (6, 7), prof=prof)
        self.assertEqual(len(adv["situations"]), 6)                               # span 2 -> 6 situations
        self.assertEqual(adv["situations"][-2]["tension"], 10)
        v = A.validate(adv, prof)
        self.assertFalse(v["ok"])
        txt = " ".join(v["gaps"])
        for need in ("conflict has no force", "no objective", "no obstacle", "no denouement"):
            self.assertIn(need, txt)
        adv["situations"][0]["obstacles"] = [{"id": "o", "routes": {"combat": "x"}}]
        self.assertIn("only 1 route", " ".join(A.validate(adv, prof)["gaps"]))





if __name__ == "__main__":
    unittest.main()
