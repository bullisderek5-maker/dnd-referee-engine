"""DMG-2024 build area 3: equipment as live state.  Real records are READ from the live campaign stores (never written)."""
import json, os, unittest
from helpers import *          # noqa: F401,F403
import equipment as EQ, dmgprofile as DP

LIVE = os.path.join(ENGINE, "data", "world", "campaigns")


def rec(sid, cid):
    with open(os.path.join(LIVE, sid, "creatures", cid + ".json"), encoding="utf8") as fh:
        return json.load(fh)


AB = {"str": {"score": 14, "mod": 2}, "dex": {"score": 16, "mod": 3}, "con": {"score": 14, "mod": 2}, "wis": {"score": 12, "mod": 1}}


class Equipment(unittest.TestCase):
    def setUp(self):
        fresh_home()


    def test_armor_categories_dex_caps_and_shield(self):
        lo = EQ.from_record({})
        lo["armor"] = "studded_leather"
        self.assertEqual(EQ.ac(lo, AB)["ac"], 15)
        lo["armor"] = "half_plate"
        self.assertEqual(EQ.ac(lo, AB)["ac"], 17)                 # Dex capped at 2
        lo["armor"] = "plate"; lo["shield"] = True
        self.assertEqual(EQ.ac(lo, AB)["ac"], 20)
        lo["trained"]["shield"] = False
        self.assertEqual(EQ.ac(lo, AB)["ac"], 18)
        lo = EQ.from_record({}); lo["unarmored"] = "monk"
        self.assertEqual(EQ.ac(lo, AB)["ac"], 14)
        lo["shield"] = True
        self.assertEqual(EQ.ac(lo, AB)["ac"], 15)                 # monk UD lost with a shield: 10 + 3 + 2
        lo = EQ.from_record({}); lo["armor"] = "chain_mail"; lo["magic_armor"] = 1; lo["protection_items"] = ["Ring of Protection"]
        self.assertEqual(EQ.ac(lo, AB, attuned=["Ring of Protection"])["ac"], 18)

    def test_heavy_armor_strength_stealth_untrained(self):
        lo = EQ.from_record({}); lo["armor"] = "plate"
        p = EQ.penalties(lo, AB)
        self.assertEqual(p["speed"], -10)
        self.assertTrue(p["stealth_disadvantage"])
        lo["trained"]["armor"] = False
        self.assertIsNotNone(EQ.penalties(lo, AB)["untrained"])
        self.assertEqual(EQ.don_time("Plate Armor")["minutes"], 10)
        self.assertEqual(EQ.don_time("Plate Armor", doff=True)["minutes"], 5)
        self.assertEqual(EQ.don_time("chain shirt")["minutes"], 5)
        self.assertEqual(EQ.don_time(shield=True)["action"], "Utilize action")

    def test_ammo_recovery_and_containers(self):
        lo = EQ.from_record({})
        EQ.ammo_add(lo, "arrows", 20)
        EQ.ammo_spend(lo, "arrows", 7)
        r = EQ.ammo_recover(lo, "arrows")
        self.assertEqual((r["recovered"], r["now"]), (3, 16))
        with self.assertRaises(ValueError):
            EQ.ammo_spend(lo, "bolts", 1)
        EQ.stow(lo, "backpack", "Rope", 2)
        with self.assertRaises(ValueError):
            EQ.stow(lo, "backpack", "Barrel")                       # 70 lb in a 30 lb backpack
        EQ.stow(lo, "quiver", "arrows", 20, weight=0.05)
        with self.assertRaises(ValueError):
            EQ.stow(lo, "quiver", "arrows", 1, weight=0.05)
        self.assertEqual(EQ.ammo_kind("Longbow"), "arrows")

    def test_encumbrance_capacity_and_variant(self):
        lo = EQ.from_record({}); lo["armor"] = "plate"
        small = {"str": {"score": 8, "mod": -1}}
        r = EQ.load(lo, small, coins=0)
        self.assertEqual(r["carry_lb"], 120)
        lo["gear"] = [{"name": "Chest", "qty": 3}]
        self.assertEqual(EQ.load(lo, small)["status"], "over_capacity")
        lo["gear"] = []
        self.assertEqual(EQ.load(lo, small, variant=True)["status"], "encumbered")       # 65 lb > 5 x Str 8
        self.assertEqual(EQ.load(EQ.from_record({}), AB, coins=500)["parts"]["coins"], 10.0)




if __name__ == "__main__":
    unittest.main()
