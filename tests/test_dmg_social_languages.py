"""DMG-2024 build area 9: Influence vs attitudes, renown, NPC stat blocks, and languages gating information."""
import json, os, unittest
from helpers import *          # noqa: F401,F403
import dice, dmgprofile as DP, influence as INF, langgate as LG

TK, LT = DP.load("demo"), DP.load("demo")


def rec(sid, cid):
    with open(os.path.join(ENGINE, "data", "world", "campaigns", sid, "creatures", cid + ".json"), encoding="utf8") as fh:
        return json.load(fh)


class Influence(unittest.TestCase):
    def setUp(self):
        fresh_home()

    def test_willing_unwilling_hesitant(self):
        g = {"t": 0}
        r = dice.Roller(seed=1)
        self.assertEqual(INF.urge(r, g, "pc_a", "npc_a", "persuade", "willing")["result"], "complies")
        self.assertEqual(INF.urge(r, g, "pc_a", "npc_a", "persuade", "unwilling")["result"], "refuses")
        h = INF.urge(r, g, "pc_a", "npc_a", "persuade", "hesitant", int_score=17, attitude="friendly", d20=10, mod=5)
        self.assertEqual((h["dc"], h["adv"], h["result"]), (17, "adv", "refuses"))
        self.assertEqual(INF.urge(r, g, "pc_a", "npc_a", "persuade", "hesitant", attitude="friendly", d20=19)["result"], "locked")   # 24 h lock
        g["t"] = 25 * 3600
        ok = INF.urge(r, g, "pc_a", "npc_a", "persuade", "hesitant", attitude="indifferent", d20=19, mod=3)
        self.assertEqual((ok["dc"], ok["result"], ok["attitude_after"]), (15, "complies", "friendly"))     # +7: warms a step
        it = INF.urge(r, g, "pc_a", "ally_g", "intimidate", "hesitant", attitude="neutral", d20=18, mod=3)
        self.assertEqual((it["result"], it["attitude_after"]), ("complies", "hostile"))                  # intimidation works and cools
        self.assertEqual(INF.urge(r, g, "pc_a", "x", "intimidate", attitude="hostile")["adv"], "dis")




class Languages(unittest.TestCase):
    def setUp(self):
        fresh_home()

    def test_spoken_written_partial_none(self):
        self.assertEqual(LG.comprehend(["Common"], "Common", prof=TK)["level"], "full")
        self.assertEqual(LG.comprehend(["Elvish"], "Sylvan", prof=TK)["level"], "partial")
        self.assertEqual(LG.comprehend(["Dwarvish"], "Gnomish", prof=TK)["level"], "partial")
        self.assertEqual(LG.comprehend(["Common"], "Dwarvish", prof=TK)["level"], "none")              # Common is not Dwarvish's kin
        w = LG.comprehend(["Dwarvish"], "Giant", "written", prof=TK)
        self.assertEqual((w["level"], w.get("script_known")), ("none", True))                         # same script: identify, not read
        self.assertEqual(LG.comprehend(["Aquan"], "Ignan", prof=TK)["level"], "full")                 # Primordial dialects: one language (published rule)



    def test_npc_conceals_comprehension(self):
        g = {}
        LG.conceal(g, "npc_a", "Elvish")
        h = LG.npc_hears(g, "npc_a", ["Common", "Elvish"], "Elvish", deception_bonus=4, prof=LT)
        self.assertEqual((h["true"]["level"], h["shown"]["level"], h["concealed"], h["tell_dc"]), ("full", "none", True, 14))
        LG.conceal(g, "npc_a", "Elvish", on=False)
        self.assertFalse(LG.npc_hears(g, "npc_a", ["Common", "Elvish"], "Elvish", prof=LT)["concealed"])


if __name__ == "__main__":
    unittest.main()
