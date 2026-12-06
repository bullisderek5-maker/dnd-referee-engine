"""Phase 3 #4: adaptive opposition (witness -> learn -> counter within the band -> forget)."""
import unittest
from helpers import *          # noqa: F401,F403
import adapt as AD, phase3profile as P3, budget

TK, LT = P3.load("demo"), P3.load("demo")
DAY = 86400


class Adapt(unittest.TestCase):
    def setUp(self):
        fresh_home()








    def test_auto_tags_for_cast(self):
        class A: spell = "fireball"
        self.assertEqual(set(AD.tags_for("cast", A)), {"area_damage", "fire"})



if __name__ == "__main__":
    unittest.main()
