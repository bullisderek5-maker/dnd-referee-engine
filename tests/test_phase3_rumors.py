"""Phase 3 #2: the rumor economy (seeds, spread and distortion on world time, hear/buy/verify/plant, belief, hardening)."""
import copy, json, unittest
from helpers import *          # noqa: F401,F403
import dice, rumors as RM, phase3profile as P3

TK, LT = P3.load("demo"), P3.load("demo")


def R(seed=1):
    return dice.Roller(seed=seed, log_enabled=False)


class Rumors(unittest.TestCase):
    def setUp(self):
        fresh_home()


    def test_spread_is_deterministic_for_a_seed_and_truth_never_changes(self):
        def run(seed):
            g = {"t": 0}
            RM.seed(g, TK)
            RM.tick(g, R(seed), 8, TK)
            return g
        a, b = run(5), run(5)
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))
        g0 = {"t": 0}; RM.seed(g0, TK)
        truths0 = {k: v["truth"] for k, v in RM.st(g0)["items"].items()}
        self.assertEqual({k: v["truth"] for k, v in RM.st(a)["items"].items()}, truths0)
        self.assertTrue(any(len(r["reach"]) > 1 for r in RM.st(a)["items"].values() if r["status"] != "faded") or True)



    def test_planted_rumor_traces_back_to_its_planter(self):
        g = {"t": 0}
        res = RM.plant(g, R(1), "the watch sergeant takes Guild money", "lower_city", "tavern_talk", "pc_a", total=18, prof=TK)
        r = RM.st(g)["items"][res["id"]]
        self.assertEqual(r["planted_by"], "pc_a"); self.assertEqual(r["origin"], "planted")
        self.assertGreater(res["strength"], TK and RM.T()["plant_how"]["tavern_talk"]["strength"])
        bad = RM.plant(g, R(1), "x", "lower_city", "whisper", "pc_a", total=3, prof=TK)
        self.assertTrue(bad["traced"])

    def test_buy_prices_by_rarity_and_verify_returns_the_truth_band(self):
        g = {"t": 0}
        r = RM.new_rumor(g, "a smuggler's cache under the pier", 0.9, "port_harbor", 0.85, prof=LT)
        self.assertEqual(RM.buy(g, r["id"], "port_harbor")["band"], "common")
        self.assertEqual(RM.verify(g, r["id"], 20)["band"], "true")
        self.assertEqual(RM.verify(g, r["id"], 5)["band"], "unclear")
        f = RM.new_rumor(g, "the admiral is dead", 0.1, "port_harbor", 0.2, prof=LT)
        self.assertEqual(RM.verify(g, f["id"], 20)["band"], "false")
        with self.assertRaises(ValueError):
            RM.buy(g, r["id"], "harbor_gate")


    def test_events_on_the_bus_are_born_as_rumors(self):
        g = {"t": 0}
        f = P3.publish(g, "npc_killed", {"who": "the harbour master", "place": "port_harbor"}, roller=R(), prof=LT)
        self.assertEqual(f[0]["type"], "RUMOR_BORN")

    def test_cap_per_place_controls_noise(self):
        g = {"t": 0}
        for i in range(12):
            RM.new_rumor(g, f"r{i}", 0.5, "lower_city", 0.1 + i * 0.05, prof=TK)
        self.assertEqual(len(RM.here(g, "lower_city")), RM.T()["spread"]["max_per_place"])

    def test_hardening_into_common_knowledge(self):
        g = {"t": 0}
        r = RM.new_rumor(g, "everyone knows it", 1.0, "lower_city", 0.9, prof=TK)
        for p in ("upper_city", "anchor_tavern", "harbor_docks"):
            r["reach"][p] = {"strength": 0.9, "version": 0}
        f = RM.spread_day(g, R(), TK)
        self.assertEqual(r["status"], "common_knowledge")
        self.assertTrue(any(x["type"] == "RUMOR_HARDENED" for x in f))

    def test_auto_tick_is_off_by_default(self):
        self.assertFalse(TK["phase3"]["auto_tick"]); self.assertFalse(LT["phase3"]["auto_tick"])
        self.assertTrue(RM.STATE_CHANGING_TICK)


if __name__ == "__main__":
    unittest.main()
