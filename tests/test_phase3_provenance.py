"""Phase 3 #5: items with provenance (treasure hook, rarity-gated notable roll, chains, heat, claimants, research, sale trails)."""
import unittest
from helpers import *          # noqa: F401,F403
import dice, provenance as PV, phase3profile as P3

TK, LT = P3.load("demo"), P3.load("demo")


def R(seed=1):
    return dice.Roller(seed=seed, log_enabled=False)


class Provenance(unittest.TestCase):
    def setUp(self):
        fresh_home()

    def test_treasure_award_queues_candidates_without_dice(self):
        import treasure as TR, dmgprofile as DP
        g = {"t": 0}
        for seed in range(40):
            h = TR.hoard(R(seed), 11, prof=DP.load("demo"))
            if h.get("magic"):
                break
        TR.award(g, h)
        self.assertEqual(len(PV.st(g)["pending"]), len({PV.key(TR._magic_label(m)) for m in h["magic"]}))

    def test_chains_consistent_with_rarity_and_canon(self):
        tb = PV.T()
        for prof in (TK, LT):
            for rar, (lo, hi) in tb["links_by_rarity"].items():
                for seed in range(6):
                    g = {"t": 0}
                    rec = PV.generate(g, R(seed), f"Test Blade {rar}", rar, prof, force_notable=True)
                    self.assertTrue(lo <= len(rec["links"]) <= hi, (rar, len(rec["links"])))
                    eras = prof["provenance"]["eras"]
                    idx = [eras.index(l["era"]) for l in rec["links"]]
                    self.assertEqual(idx, sorted(idx))                              # oldest owner first, in the campaign's own eras
                    for l in rec["links"]:
                        pool = prof["provenance"]["owners"].get(l["owner_kind"]) or []
                        self.assertTrue(l["owner"] in pool or not pool)

    def test_common_items_never_notable_and_legendary_always(self):
        g = {"t": 0}
        self.assertFalse(PV.generate(g, R(), "Potion of Healing", "common", TK)["notable"])
        self.assertTrue(PV.generate(g, R(), "Holy Avenger", "legendary", TK)["notable"])

    def test_research_reveals_one_layer_at_a_time(self):
        g = {"t": 0}
        rec = PV.generate(g, R(3), "Sun Blade", "legendary", TK)
        self.assertEqual(PV.history(g, "Sun Blade")["revealed"], [])
        r = PV.research(g, "Sun Blade", "lore", total=5)
        self.assertEqual(r["newly"], [])
        r = PV.research(g, "Sun Blade", "lore", total=12)
        self.assertEqual(len(r["newly"]), 1)
        self.assertEqual(r["newly"][0]["owner"], rec["links"][-1]["owner"])          # newest first
        self.assertNotIn("secret", str(PV.history(g, "Sun Blade")))                   # secrets stay DM-side
        with self.assertRaises(ValueError):
            PV.research(g, "Sun Blade", "item_itself")
        self.assertEqual(PV.research(g, "Sun Blade", "identify")["newly"], [])        # identify reveals the first layer only

    def test_sale_raises_heat_wakes_claimants_and_leaves_a_trail(self):
        import rumors as RM
        woke = False
        for seed in range(60):
            g = {"t": 0}
            rec = PV.generate(g, R(seed), "Flame Tongue", "rare", LT, force_notable=True)
            if not any(l.get("claimant") for l in rec["links"]):
                continue
            r = PV.heat_event(g, R(seed), "Flame Tongue", "sell", "port_harbor", LT)
            self.assertGreater(r["heat"], 0)
            self.assertTrue(any(x["origin"] == "event:item_sold" for x in RM.st(g)["items"].values()))
            if r["woke"]:
                woke = True
                break
        self.assertTrue(woke)

    def test_heat_decays(self):
        g = {"t": 0}
        rec = PV.generate(g, R(1), "Sun Blade", "legendary", TK)
        PV.heat_event(g, R(1), "Sun Blade", "sell", None, TK)
        self.assertLess(PV._decayed_heat(rec, 10 * 86400), rec["heat"])

    def test_sweep_and_time_hook(self):
        g = {"t": 0}
        PV.on_award(g, [{"item": "Sun Blade", "rarity": "legendary"}, {"item": "Potion of Healing", "rarity": "common"}])
        f = PV.on_time(g, 0, 3600, R(), TK)
        self.assertEqual([x["item"] for x in f], ["sun_blade"])
        self.assertEqual(PV.st(g)["pending"], [])


if __name__ == "__main__":
    unittest.main()
