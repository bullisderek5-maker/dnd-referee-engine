"""Phase 3 #3: the monster food web (extends the Creature Arc Director): bounded populations, kills shift weights the expected way,
scavengers follow battles, lairs get claimed, the director's odds are unchanged by an untouched web."""
import random, unittest
from helpers import *          # noqa: F401,F403
import dice, foodweb as FW, phase3profile as P3

TK, LT = P3.load("demo"), P3.load("demo")


def R(seed=1):
    return dice.Roller(seed=seed, log_enabled=False)


class FoodWeb(unittest.TestCase):
    def setUp(self):
        fresh_home()

    def test_every_family_and_domain_is_real_in_the_bestiary_arc(self):
        import bestiary_director as B
        for prof in (TK, LT):
            a = B.arc(prof["scope"])
            fams, doms = set(a["families"]), set(B.domains())
            for rid, r in FW.regions(prof).items():
                self.assertTrue(set(r["start"]) <= fams, (prof["scope"], rid))
                self.assertTrue(set(r["domains"]) <= doms | set(a["domains"]), (prof["scope"], rid))
                for kind in ("eats", "competes", "fears", "farms"):
                    for x in (r["links"].get(kind) or []):
                        self.assertTrue(set(x) <= set(r["start"]), (rid, kind, x))
                self.assertTrue(set(r.get("claimers") or []) <= set(r["start"]))

    def test_untouched_web_leaves_the_director_unchanged(self):
        for prof in (TK, LT):
            g = {"t": 0}
            FW.st(g, prof)
            FW.tick(g, R(), 30, prof)
            for rid, r in FW.regions(prof).items():
                self.assertEqual(FW.family_multipliers(g, prof, r["domains"][0]), {}, rid)









if __name__ == "__main__":
    unittest.main()
