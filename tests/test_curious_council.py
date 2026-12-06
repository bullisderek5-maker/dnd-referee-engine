"""Curious Director #8 W4: the WAR COUNCIL.  Requirements: advice depends on WHO you ask (lens + personality + background
+ experience); contrasting companions give clearly different plans; only abilities the named characters actually have; companions learn the
player in proportion to bond (high bond adapts, low bond barely moves) without losing their personality; no sealed content anywhere."""
import json, unittest
from helpers import *          # noqa: F401,F403
import dice, curious_profile as CP, kit_index as KI, war_council as WC

CONTRAST = {"demo": ("ally_f", "ally_g"), "demo": ("ally_b", "ally_c")}
SITUATIONS = ("bandits block the bridge and demand a toll", "a patrol is coming down the corridor", "a merchant is lying to us about the cargo")


class Council(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.idx = {sid: KI.build(sid) for sid in CONTRAST}





    def test_feedback_text_parsing(self):
        self.assertEqual(WC.parse_feedback("be more aggressive and less play it safe"), {"bold_strike": 1, "retreat": -1})
        self.assertEqual(WC.parse_feedback("I like clever weird stuff"), {"trick": 1})



    def test_no_sealed_content(self):
        guard = CP.sealed_guard_words()
        for sid in CONTRAST:
            idx = self.idx[sid]
            sealed = KI.sealed_ids(sid)
            for m in sealed:
                p = idx["members"].get(m) or {}
                self.assertNotIn("background", p)
                self.assertNotIn("play_style", p)
                self.assertNotIn("species", p)
            for adv in idx["members"]:
                if not any(e["who"] == adv for e in idx["kit"]):
                    continue
                res = WC.consult(sid, adv, SITUATIONS[0], idx=idx)
                txt = json.dumps(res).lower()
                for w in guard:
                    self.assertNotIn(w, txt)
                if adv in sealed:
                    self.assertIsNone(WC.identity(sid, adv, idx=idx)["background"])
        self.assertTrue(all(e["lens"] != "random" for e in self.idx["demo"]["kit"]))   # Ally_d's DM-only rotation never offered




if __name__ == "__main__":
    unittest.main()
