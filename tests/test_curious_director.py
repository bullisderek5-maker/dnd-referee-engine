"""Curious Director #8: the mix governor (25 known / 45 stretch / 30 wild, NEVER a funnel), pacing, Tier 2 stretch scenes, probes (no type
ever drops to zero), boredom (calibrated thresholds, jolt cooldown), cleverness, determinism and dice."""
import collections, unittest
from helpers import *          # noqa: F401,F403
import dice, curious_profile as CP, curious_director as CD, probes as PR, boredom as BO, cleverness as CL, kit_index as KI

LIVE = ("demo", "demo")


class Governor(unittest.TestCase):
    def test_mix_floor_honored_over_long_seeded_simulations(self):
        prof = CP.load("demo")
        floor, W = prof["mix_floor"], prof["window"]
        for seed in range(1, 7):
            g, r = {"t": 0}, dice.Roller(seed=seed, log_enabled=False)
            seq = [CD.slot(g, r, prof)["slot"] for _ in range(800)]
            tot = collections.Counter(seq)
            for s, target in prof["mix"].items():
                self.assertAlmostEqual(tot[s] / len(seq), target, delta=0.06, msg=(seed, s, tot))
            for i in range(W + 5, len(seq)):
                win = collections.Counter(seq[i - W:i])
                for s, f in floor.items():
                    self.assertGreaterEqual(win[s] / W, f - 0.1, (seed, i, s))     # a slot can dip for at most one beat before it is forced
            for i in range(2, len(seq)):
                self.assertFalse(seq[i] == seq[i - 1] == seq[i - 2], (seed, i))      # never 3 of the same kind in a row

    def test_known_never_becomes_a_funnel_even_when_the_draw_is_rigged(self):
        prof = CP.load("demo")
        prof = dict(prof, mix={"known": 0.98, "stretch": 0.01, "wild": 0.01})
        g, r = {"t": 0}, dice.Roller(seed=4, log_enabled=False)
        seq = [CD.slot(g, r, prof)["slot"] for _ in range(300)]
        sh = collections.Counter(seq[50:])
        self.assertLessEqual(sh["known"] / 250, prof["mix_ceiling"]["known"] + 0.06)
        self.assertGreaterEqual(sh["stretch"] / 250, prof["mix_floor"]["stretch"] - 0.06)

    def test_pillars_alternate_and_every_session_touches_all_three(self):
        g, r = {"t": 0}, dice.Roller(seed=2, log_enabled=False)
        for sid in LIVE:
            idx = KI.build(sid)
            CD.new_session(g)
            ps = [CD.beat(g, sid, r, idx=idx)["pillar"] for _ in range(12)]
            self.assertEqual(set(ps[:3]) | set(ps[:6]), {"combat", "social", "exploration"}, ps)
            for i in range(2, len(ps)):
                self.assertFalse(ps[i] == ps[i - 1] == ps[i - 2] and CD._gov(g)["history"][-12 + i]["slot"] != "wild", ps)

    def test_beats_are_deterministic_for_a_seed(self):
        for sid in LIVE:
            idx = KI.build(sid)
            g1, r1 = {"t": 0}, dice.Roller(seed=7, log_enabled=False)
            g2, r2 = {"t": 0}, dice.Roller(seed=7, log_enabled=False)
            b1 = [CD.beat(g1, sid, r1, idx=idx) for _ in range(8)]
            b2 = [CD.beat(g2, sid, r2, idx=idx) for _ in range(8)]
            self.assertEqual(b1, b2)


    def test_boredom_alarm_forces_a_jolt(self):
        g, r = {"t": 0}, dice.Roller(seed=1, log_enabled=False)
        s = CD.slot(g, r, CP.load("demo"), boredom_level="alarm")
        self.assertEqual(s["slot"], "wild")

    def test_preview_only_when_steering(self):
        self.assertIsNone(CD.preview({"t": 0}, "demo", dict(CP.load("demo"), mode="observe")))
        pv = CD.preview({"t": 0}, "demo", dict(CP.load("demo"), mode="steer"))
        self.assertEqual(pv["mode"], "steer")


class Probes(unittest.TestCase):
    def test_no_type_ever_drops_to_zero_and_bites_count(self):
        g, r = {"t": 0}, dice.Roller(seed=3, log_enabled=False)
        seen = collections.Counter()
        for i in range(400):
            p = PR.draw(g, "demo", r, "guest")
            seen[p["type"]] += 1
            PR.result(g, "guest", p["type"], p["type"] == "contest")      # Guest bites only on contests
            PR.next_scene(g)
            w = PR.weights(g, "guest", "demo")
            self.assertTrue(all(v > 0 for v in w.values()))
        self.assertEqual(set(seen), set(PR.types()))                       # every type still offered
        self.assertEqual(seen.most_common(1)[0][0], "contest")             # and the learner leans toward what bites



class Boredom(unittest.TestCase):
    def turns(self, texts, minutes=3):
        return [{"text": t, "ts": 1_800_000_000 + i * 60 * minutes} for i, t in enumerate(texts)]

    def test_calm_watch_alarm(self):
        lively = ["Pc_a charges the bandit captain and swings his greatsword, raging, then shoves him off the ledge into the river below!"] * 40
        self.assertEqual(BO.score(self.turns(lively), "demo")["level"], "calm")
        self.assertEqual(BO.score(self.turns(lively[:-1] + ["Okay, I'm bored of nothing happening. Jump cut."]), "demo")["level"], "alarm")
        drift = lively[:32] + ["We long rest.", "We continue on the trail.", "Keep moving.", "New day, we keep going.", "Travel along the road.", "ok", "next", "sure"]
        b = BO.score(self.turns(drift), "demo")
        self.assertIn(b["level"], ("watch", "alarm"))
        self.assertTrue(b["signals"]["skip_rest"] and b["signals"]["short"])


    def test_jolt_cooldown_and_sources(self):
        for sid in LIVE:
            g, r = {"t": 0}, dice.Roller(seed=5, log_enabled=False)
            kinds = [BO.pick_jolt(g, sid, r)["kind"] for _ in range(6)]
            self.assertEqual(len(set(kinds)), 6, kinds)                    # cooldown: no repeat inside 6 beats
            menu = BO.jolt_menu(g, sid)
            self.assertTrue(all(m["source_status"] in ("ready", "empty", "pending", "none") for m in menu))


class Cleverness(unittest.TestCase):
    def test_obstacle_check(self):
        ok = CL.check([{"pillar": "combat"}, {"pillar": "social"}, {"pillar": "exploration"}])
        self.assertTrue(ok["ok"])
        bad = CL.check([{"pillar": "combat"}, {"pillar": "combat"}, {"pillar": "social"}])
        self.assertFalse(bad["ok"])

    def test_novelty_rewards_rare_kit_environment_and_combos(self):
        idx = KI.build("demo")
        dull = CL.novelty("I attack the guy.", "demo", "combat", idx)
        clever = CL.novelty("What if Ally_c, cast Silent Image of a patrol on the bridge while Ally_a pulls the rope on the barrel stack?", "demo", "combat", idx)
        self.assertGreater(clever["score"], dull["score"] + 0.2)
        g = {"t": 0}
        for s in (0.1, 0.1, 0.2, 0.2, 0.5, 0.6, 0.6, 0.7):
            CL.record(g, s)
        self.assertTrue(CL.trend(g)["rising"])


if __name__ == "__main__":
    unittest.main()
