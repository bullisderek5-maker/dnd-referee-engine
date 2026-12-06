"""DMG-2024 build areas 1 (rules layer stack) and 2 (treasure economy).  In-memory saves only; live campaign profiles are only read."""
import unittest
from helpers import *          # noqa: F401,F403
import dice, dmgprofile as DP, rulestack as RS, treasure as TR, settings

SIDS = ("demo", "demo")


class RuleStack(unittest.TestCase):
    def setUp(self):
        fresh_home()

    def test_2024_wins_2014_fills_gaps(self):
        r = RS.resolve("rule:long_rest", sid="demo")
        self.assertEqual(r["effective"]["hit_dice_back"], "all")             # 2024 speaks
        self.assertEqual(r["provenance"]["hit_dice_back"], "2024_primary")
        r = RS.resolve("rule:flanking", sid="demo")
        self.assertTrue(r["effective"]["optional"])                          # 2024 silent -> the 2014 foundation shows through, never blocked
        self.assertEqual(r["winner"], "2014_base")


    def test_conflict_topic_pinned_and_coin(self):
        settings.set_value("rage_version", "2014")
        r = RS.resolve("rule:rage_duration", sid="demo")
        self.assertEqual(r["effective"]["duration"], "1 minute")
        self.assertNotIn("max", r["effective"])                               # a pinned 2014 reading is not polluted by 2024 fields
        settings.set_value("rage_version", "coin")
        r = RS.resolve("rule:rage_duration", sid="demo", roller=dice.Roller(seed=3))
        self.assertIn(r["conflict"]["winner"], ("a", "b"))
        self.assertIn(r["winner"], ("2014_base", "2024_primary"))
        settings.set_value("rage_version", "2024")

    def test_provenance_and_translation(self):
        self.assertEqual(RS.provenance({"source": "open5e-srd"}), "2014_base")
        self.assertEqual(RS.provenance({"source": "mm2024book"}), "2024_primary")
        self.assertEqual(RS.provenance({"source": "custom"}), "homebrew")
        t = RS.translate({"name": "Old Thing", "source": "open5e-srd", "abilities": {"dex": {"score": 14, "mod": 2}}, "cr": "2", "speed": 30, "notes": "can Use an Object"})
        self.assertEqual((t["initiative_bonus"], t["pb"], t["speed"], t["_layer"]), (2, 2, {"walk": 30}, "2014_base"))
        self.assertIn("Utilize", t["notes"])
        self.assertEqual(t["_2014"]["speed"], 30)

    def test_older_monster_is_translated_not_blocked(self):
        import monsters
        old = next(k for k, v in monsters.load().items() if isinstance(v, dict) and v.get("source") == "open5e-srd")
        rec = RS.lookup_monster(old, sid="demo")
        self.assertEqual(rec["_layer"], "2014_base")
        self.assertTrue(rec["translated"])


class Treasure(unittest.TestCase):
    def setUp(self):
        fresh_home()

    def test_item_index_from_srd(self):
        db = TR.items_db()
        self.assertGreater(len(db), 200)
        self.assertTrue(TR.find_item("Bag of Holding")["name"] == "Bag of Holding")
        self.assertEqual(TR.rarity_of(TR.find_item("Weapon, +1, +2, or +3"), "+2"), "rare")
        self.assertTrue(TR.find_item("Berserker Axe")["cursed"])
        self.assertIn("SRD 5.2.1", DP.table("magic_items_srd521")["_source"])

    def test_hoards_by_tier_and_theme_every_campaign(self):
        for sid in SIDS:
            prof = DP.load(sid)
            for lvl in (2, 6, 13, 18):
                h = TR.hoard(dice.Roller(seed=lvl), lvl, prof=prof)
                self.assertEqual(h["tier"], DP.tier(lvl))
                self.assertEqual(h["theme"], prof["treasure"]["default_theme"])
                self.assertGreater(h["coins"]["gp"] + h["coins"]["pp"], 0)
                for m in h["magic"]:
                    allowed = TR._band(lvl, TR.T()["rarity_by_level"])
                    self.assertIn(m["rarity_drawn"], allowed, (sid, lvl, m))          # rarity gated by level

    def test_rarity_gate_never_legendary_at_low_level(self):
        r = dice.Roller(seed=11)
        for _ in range(200):
            self.assertIn(TR.draw_rarity(r, 2), ("common", "uncommon", "rare"))

    def test_award_purse_inventory_and_cadence(self):
        g = {}
        h = TR.hoard(dice.Roller(seed=5), 6, prof=DP.load("demo"))
        h["magic"] = [{"name": "Cloak of Protection", "rarity_drawn": "uncommon", "consumable": False}, {"name": "Potion of Healing", "rarity_drawn": "common", "consumable": True}]
        TR.award(g, h)
        self.assertGreater(g["purse"]["gp"], 0)
        self.assertTrue(any("Cloak of Protection" in x for x in g["inventory"]["party"]))
        c = TR.cadence(g, 6, 4)
        self.assertEqual(c["permanent_items"], 1)
        self.assertEqual(c["status"], "behind")
        self.assertEqual(TR.cadence(g, 1, 1)["status"], "on_track")

    def test_attunement_three_slots_and_curse_lock(self):
        g = {}
        for n in ("Cloak of Protection", "Ring of Protection", "Amulet of Health"):
            TR.attune(g, "pc_a", n, sid="demo")
        with self.assertRaises(ValueError):
            TR.attune(g, "pc_a", "Boots of Speed", sid="demo")
        TR.unattune(g, "pc_a", "Ring of Protection")
        TR.attune(g, "pc_a", "Berserker Axe", force=True, sid="demo")   # cursed item
        with self.assertRaises(ValueError):
            TR.unattune(g, "pc_a", "Berserker Axe")
        with self.assertRaises(ValueError):
            TR.attune(g, "pc_a", "Bag of Holding")                                  # no attunement needed

    def test_crafting_value_resilience(self):
        p = TR.craft_plan("Cloak of Protection", assistants=1, city=True)
        self.assertEqual((p["workdays_total"], p["days"], p["cost_gp"], p["materials_chance"]), (10, 5, 200, 0.75))
        p = TR.craft_plan("Potion of Flying")
        self.assertEqual(p["cost_gp"], TR.T()["crafting"]["cost_gp"][p["rarity"]] * 0.5)
        self.assertEqual(TR.value("Cloak of Protection")["value_gp"], 400)
        self.assertFalse(TR.resilience("Potion of Flying")["resistance_all_damage"])
        self.assertTrue(TR.resilience("Cloak of Protection")["resistance_all_damage"])
        g = {}
        jid, job = TR.craft_start(g, dice.Roller(seed=2), "pc_b", "Cloak of Protection", 0, city=True)
        if job["status"] == "working":
            TR.craft_work(g, jid, 10)
            self.assertEqual(g["dmg"]["treasure"]["crafting"][jid]["status"], "finished")

    def test_sentient_generator_and_conflict(self):
        r = dice.Roller(seed=9)
        sn = TR.sentient(r, TR.find_item("Flame Tongue"))
        self.assertTrue(all(3 <= v <= 18 for v in sn["abilities"].values()))
        self.assertEqual(sn["conflict_dc"], 12 + (sn["abilities"]["cha"] - 10) // 2)
        c = TR.sentient_conflict(r, "pc_a", "Flame Tongue", 30, 0)
        self.assertFalse(c["pass"])
        self.assertIn(c["demand"], TR.T()["sentient"]["demands"])


if __name__ == "__main__":
    unittest.main()
