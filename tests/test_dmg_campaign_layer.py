"""DMG-2024 build area 5: the campaign layer (conflict clocks, style, personal threads, downtime, journal, endings)."""
import unittest
from helpers import *          # noqa: F401,F403
import dice, dmgprofile as DP, campaign_layer as CL, adventure as A

TK, LT = DP.load("demo"), DP.load("demo")


class CampaignLayer(unittest.TestCase):
    def setUp(self):
        fresh_home()


    def test_auto_tick_is_off_by_default(self):
        self.assertFalse(TK["campaign_layer"]["auto_tick"])
        self.assertEqual(CL.on_time({"t": 0}, 0, 86400 * 5, dice.Roller(seed=1)), [])



    def test_downtime_lifestyle_and_check(self):
        g = {}
        r = CL.downtime(g, dice.Roller(seed=2), "pc_a", "carousing", lifestyle="comfortable", mod=1, prof=TK)
        self.assertEqual((r["days"], r["lifestyle_gp"], r["dc"]), (3, 6, 15))
        self.assertIn("outcome", r)
        r = CL.downtime(g, dice.Roller(seed=2), "pc_a", "training", days=30, lifestyle="modest", prof=LT)
        self.assertNotIn("dc", r)
        with self.assertRaises(KeyError):
            CL.downtime(g, dice.Roller(seed=2), "x", "napping")



if __name__ == "__main__":
    unittest.main()
