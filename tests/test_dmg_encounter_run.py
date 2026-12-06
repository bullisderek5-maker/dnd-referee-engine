"""DMG-2024 build area 6: monster motivation, morale, reinforcements, tension, mid-fight adjustment, mobs, party exits."""
import unittest
from helpers import *          # noqa: F401,F403
import dice, dmgprofile as DP, encounter_run as ER

TK, LT = DP.load("demo"), DP.load("demo")


def foes(st):
    return [c for c in st["encounter"]["combatants"].values() if c["side"] != "party"]


class EncounterRun(unittest.TestCase):
    def setUp(self):
        fresh_home()


    def test_morale_check_breaks_into_motivation_outcome(self):
        _, _, _, st = world(monsters_list=[("Bandit", "D1"), ("Zombie", "D2")])
        b, z = sorted(foes(st), key=lambda c: c["monster_key"])
        b["mood"] = {"current": "PANIC"}
        r = ER.morale_check(dice.Roller(seed=1), st["encounter"], b, ["down to a quarter HP"], TK)
        self.assertEqual(r["result"], "breaks")
        self.assertIn(r["outcome"], ("surrender", "parley", "flee"))           # greed never fights on
        ER.apply_outcome(b, r)
        self.assertTrue(b.get("surrendered") or b.get("fleeing") or b.get("stand_down"))
        r = ER.morale_check(dice.Roller(seed=1), st["encounter"], z, ["half its side is down", "down to a quarter HP"], TK)
        self.assertEqual((r["result"], r["why"]), ("holds", "fearless"))
        b2 = dict(b, mood={"current": "STEADY"}, id="x", name="x")
        rr = ER.morale_check(dice.Roller(seed=4), st["encounter"], b2, ["a", "b", "c"], TK)
        self.assertEqual(rr["dc"], 14)

    def test_motivation_feeds_ai_morale(self):
        rules, roller, aiobj, st = world(monsters_list=[("Zombie", "D2"), ("Bandit", "D1")])
        z, b = sorted(foes(st), key=lambda c: c["monster_key"], reverse=True)
        z["motivation"] = "compelled"; z["hp"] = 1
        prof = aiobj.profile(z)
        self.assertIsNone(aiobj.morale(z, prof, []))                          # compelled: never flees
        self.assertTrue(ER.morale_overrides(z)["fearless"])
        b["motivation"] = "greed"
        self.assertGreater(ER.morale_overrides(b)["surrender_chance"], 0.5)
        self.assertEqual(ER.morale_overrides({"name": "x"}), {})              # no motivation: AI unchanged

    def test_morale_sweep_uses_break_points(self):
        _, _, _, st = world(monsters_list=[("Bandit", "D1"), ("Bandit", "D2")])
        st["encounter"]["active"] = True
        st["encounter"]["order"] = list(st["encounter"]["combatants"])
        b = foes(st)[0]
        b["hp"] = 1
        rows = ER.morale_sweep(dice.Roller(seed=2), st, TK, apply=True)
        self.assertEqual(len(rows), 1)
        self.assertIn("down to a quarter HP", rows[0]["reasons"])
        again = ER.morale_sweep(dice.Roller(seed=2), st, TK)
        self.assertNotIn(b["id"], [r["who"] for r in again])                   # each reason is checked once per creature




if __name__ == "__main__":
    unittest.main()
