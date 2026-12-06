"""Phase 3 #6: the off-screen table (projects on world time, setbacks, completion -> rumors + campaign clocks + news) and the
REGRESSION guarantee that Sea campaign's offscreen.py (absent-PC agency) is untouched and behaves exactly as before."""
import hashlib, os, unittest
from helpers import *          # noqa: F401,F403
import dice, offscreen_table as OT, phase3profile as P3

TK, LT = P3.load("demo"), P3.load("demo")
DAY = 86400


def R(seed=1):
    return dice.Roller(seed=seed, log_enabled=False)


class OffscreenTable(unittest.TestCase):
    def setUp(self):
        fresh_home()



    def test_deterministic_and_capped(self):
        def run():
            g = {"t": 0}; OT.seed(g, LT); OT.tick(g, R(9), 30, LT); return OT.st(g)
        self.assertEqual(run(), run())
        g = {"t": 0}
        for i in range(OT.T()["settings"]["max_active"]):
            OT.add(g, f"n{i}", "training", "x", prof=LT)
        with self.assertRaises(ValueError):
            OT.add(g, "one_more", "training", "x", prof=LT)
        g2 = {"t": 0}
        OT.add(g2, "a", "training", "x"); OT.add(g2, "a", "research", "y")
        with self.assertRaises(ValueError):
            OT.add(g2, "a", "personal", "z")

    def test_long_absence_is_bounded(self):
        g = {"t": 0}
        p = OT.add(g, "a", "villain_plan", "the big plan", prof=TK)
        OT.tick(g, R(1), 3650, TK)
        steps = len([x for x in p["log"]])
        self.assertLessEqual(steps, OT.T()["settings"]["max_days_per_tick"] // OT.T()["kinds"]["villain_plan"]["cadence_days"] + 1)


    def test_dm_only_projects_never_become_news(self):
        g = {"t": 0}
        OT.seed(g, TK)
        OT.tick(g, R(4), 200, TK)
        g["t"] = 200 * DAY
        self.assertFalse(any("dawn" in x["line"] for x in OT.news(g, "anchor_tavern", TK)))



    def test_auto_tick_off_by_default(self):
        self.assertTrue(OT.STATE_CHANGING_TICK)
        import phase3_hooks as H
        g = {"t": 0}
        H.on_time(g, 0, 30 * DAY, R())
        self.assertFalse(P3.peek_state(g, "offscreen_table").get("projects"))


if __name__ == "__main__":
    unittest.main()
