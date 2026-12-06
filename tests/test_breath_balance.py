"""Breath balance: a SOFT nudge toward a minimum of underwater-capable crew; never excludes anyone."""
import unittest, companion

def st(aboard, pool, on=True, pcs=None, minimum=4):
    s = {"settings": {"breath_balance": on, "breath_balance_min": minimum, "breath_balance_boost": 3,
                      "breath_balance_pcs": pcs if pcs is not None else {"pc": True}}, "pool": {}, "state": {}}
    for cid, w in aboard.items():
        s["pool"][cid] = {"water_bound": w}; s["state"][cid] = {"status": "engaged", "level": 3}
    for cid, w in pool.items():
        s["pool"][cid] = {"water_bound": w}; s["state"][cid] = {"status": "pool", "level": 3}
    return s

class BreathBalance(unittest.TestCase):
    def test_short_of_minimum_boosts_water_but_keeps_air(self):
        s = st({"a": False, "b": False, "c": True}, {"w": True, "x": False})      # 2 capable < 4
        self.assertEqual(companion.breath_weights(s, ["w", "x"]), {"w": 3, "x": 1})
    def test_minimum_met_is_even(self):
        s = st({"a": True, "b": True, "c": True}, {"w": True, "x": False})        # 4 capable
        self.assertEqual(companion.breath_weights(s, ["w", "x"]), {"w": 1, "x": 1})
    def test_temporary_means_counts_once_unlocked(self):
        s = st({"a": False, "b": True, "c": True}, {"x": False})
        s["pool"]["a"]["underwater_temp"] = {"level": 3, "how": "Water Breathing"}  # now 4 capable
        self.assertEqual(companion.breath_weights(s, ["x"]), {"x": 1})
        s["pool"]["a"]["underwater_temp"] = {"level": 9, "how": "not yet"}
        self.assertEqual(companion.can_go_under(s, "a"), False)
    def test_off(self):
        s = st({"a": False}, {"w": True, "x": False}, on=False)
        self.assertEqual(companion.breath_weights(s, ["w", "x"]), {"w": 1, "x": 1})

if __name__ == "__main__":
    unittest.main()


class Alternate(unittest.TestCase):
    def mk(self, last_water):
        s = st({"a": False, "b": True}, {"w": True, "x": False})
        s["settings"]["breath_balance_mode"] = "alternate"
        s["pool"]["last"] = {"water_bound": last_water}; s["state"]["last"] = {"status": "engaged", "level": 3}
        s["introclock"] = {"slots": [{"filled_by": "a", "activated_t": 1}, {"filled_by": "last", "activated_t": 2}]}
        return s
    def test_after_air_only_water(self):
        self.assertEqual(companion.breath_weights(self.mk(False), ["w", "x"]), {"w": 1})
    def test_after_water_only_air(self):
        self.assertEqual(companion.breath_weights(self.mk(True), ["w", "x"]), {"x": 1})
    def test_core_met_random(self):
        s = self.mk(False); s["settings"]["breath_balance_min"] = 2   # pc + b + (last no) = 2 capable
        self.assertEqual(companion.breath_weights(s, ["w", "x"]), {"w": 1, "x": 1})
