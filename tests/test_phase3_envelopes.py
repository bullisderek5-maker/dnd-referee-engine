"""Phase 3 #7: sealed-envelope consequences (temperament-weighted, repeat-offender record, hash-sealed at the choice)."""
import json, os, subprocess, sys, unittest
from helpers import *          # noqa: F401,F403
import dice, envelopes as E, phase3profile as P3

TK, LT = P3.load("demo"), P3.load("demo")
ROTTEN = {"compass_y": -80, "compass_z": -70, "needs_z": 70, "temperament_y": -60}
DECENT = {"compass_y": 70, "compass_z": 60, "needs_z": -50, "temperament_y": 50}


def share(w, o):
    return w[o] / sum(w.values())


def hostile(w):
    return (w["vengeful_enemy"] + w["repeat_offender"]) / sum(w.values())


class Weights(unittest.TestCase):
    def test_every_cause_resolves_and_every_outcome_is_known(self):
        t = E.T()
        for c, spec in t["causes"].items():
            for br in list((spec.get("branches") or {}).keys()) or [None]:
                w, f = E.weights(c, {"axes": {}}, {}, branch=br)
                self.assertTrue(w, c)
                self.assertTrue(set(w) <= set(t["outcomes"]), c)
        self.assertEqual(set(t["outcomes"]), {"grateful_ally", "informant", "neutral_gone", "resentful_debtor", "fair_rival", "repeat_offender", "vengeful_enemy"})

    def test_temperament_decides_the_odds_not_the_good_intention(self):
        good, _ = E.weights("spare", {"axes": DECENT}, {}, "dignity")
        rot, _ = E.weights("spare", {"axes": ROTTEN}, {}, "dignity")
        self.assertGreater(share(good, "grateful_ally"), 0.5)
        self.assertLess(share(rot, "grateful_ally"), 0.02)                  # mercy feeds a rotten one's contempt
        self.assertGreater(hostile(rot), 0.6)
        self.assertTrue(E.is_rotten(ROTTEN) and not E.is_rotten(DECENT))

    def test_mercy_feeds_contempt_only_for_the_rotten(self):
        spare, _ = E.weights("spare", {"axes": ROTTEN}, {})
        threat, _ = E.weights("threaten", {"axes": ROTTEN}, {})
        self.assertGreater(hostile(spare), hostile(E.weights("spare", {"axes": {}}, {})[0]))
        self.assertLess(share(spare, "grateful_ally"), share(threat, "grateful_ally") + 0.01)

    def test_relapses_harden_the_record_and_a_real_cause_softens_it(self):
        clean, _ = E.weights("release", {"axes": {}}, {"relapses": 0})
        hard, _ = E.weights("release", {"axes": {}}, {"relapses": 3})
        soft, _ = E.weights("release", {"axes": {}}, {"relapses": 3, "causes": [{"strength": 1.0}]})
        self.assertGreater(share(hard, "repeat_offender"), share(clean, "repeat_offender") * 1.6)
        self.assertLess(share(hard, "grateful_ally"), share(clean, "grateful_ally"))
        self.assertLess(share(soft, "repeat_offender"), share(hard, "repeat_offender") / 2)
        rot_soft, _ = E.weights("spare", {"axes": ROTTEN}, {"causes": [{"strength": 1.0}]})
        rot, _ = E.weights("spare", {"axes": ROTTEN}, {})
        self.assertLess(abs(share(rot_soft, "grateful_ally") - share(rot, "grateful_ally")), 0.05)   # rotten: a cause only counts a quarter

    def test_context_humiliation_with_witnesses_breeds_vengeance(self):
        a, _ = E.weights("spare", {"axes": {}}, {}, "dignity", 0)
        b, _ = E.weights("spare", {"axes": {}}, {}, "humiliated", 5)
        self.assertGreater(share(b, "vengeful_enemy"), share(a, "vengeful_enemy") * 2.5)

    def test_outcomes_span_the_whole_range_over_many_seals(self):
        seen = set()
        for seed in range(60):
            g = {"t": 0}
            env = E.seal(g, dice.Roller(seed=seed, log_enabled=False), "spare", "x", template="bandit", prof=TK)
            seen.add(env["sealed"]["outcomes"]["default"])
        self.assertGreaterEqual(len(seen), 6)


class Sealing(unittest.TestCase):
    def setUp(self):
        fresh_home()
        self.r = dice.Roller(seed=11, log_enabled=False)

    def test_hash_verifies_and_tamper_is_caught(self):
        g = {"t": 1000}
        env = E.seal(g, self.r, "spare", "kel", name="Kel", template="bandit", prof=TK)
        self.assertTrue(E.verify(g, env["id"])["ok"])
        rc = E.receipt(env)
        self.assertNotIn(env["sealed"]["outcomes"]["default"], json.dumps(rc))      # the receipt proves without telling
        o = env["sealed"]["outcomes"]["default"]
        env["sealed"]["outcomes"]["default"] = "grateful_ally" if o != "grateful_ally" else "vengeful_enemy"
        self.assertFalse(E.verify(g, env["id"])["ok"])

    def test_no_envelope_opens_without_its_trigger(self):
        g = {"t": 0}
        env = E.seal(g, self.r, "spare", "kel", template="bandit", trigger={"place": "port_harbor"}, prof=LT)
        g["t"] = env["sealed"]["open_at"] + 10
        self.assertEqual(E.due(g), [])
        with self.assertRaises(ValueError):
            E.open_envelope(g, env["id"], self.r, LT)
        self.assertEqual(E.due(g, place="port_harbor"), [env["id"]])
        r = E.open_envelope(g, env["id"], self.r, LT, place="port_harbor")
        self.assertEqual(r["dm"]["outcome"], env["sealed"]["outcomes"]["default"])        # the sealed result, unchanged
        self.assertTrue(r["dm"]["verify"])
        self.assertNotIn("outcome", r["player_safe"])

    def test_time_trigger_and_on_time_notice(self):
        g = {"t": 0}
        env = E.seal(g, self.r, "spare", "kel", template="bandit", prof=TK)
        at = env["sealed"]["open_at"]
        self.assertEqual(E.on_time(g, 0, at - 1), [])
        f = E.on_time(g, 0, at + 1)
        self.assertEqual(f[0]["id"], env["id"]); self.assertTrue(f[0]["dm_only"])



    def test_repeat_offender_record_counts_relapses(self):
        g = {"t": 0}
        E.seal(g, self.r, "release", "rat", template="thug", prof=TK)
        E.seal(g, self.r, "caught", "rat", prof=TK)                      # caught again after a release = relapse
        rec = E.record(g, "rat")
        self.assertEqual(rec["relapses"], 1)
        self.assertEqual([e["kind"] for e in rec["encounters"]], ["released", "caught"])
        E.add_cause(g, "rat", "life_saved")
        env = E.seal(g, self.r, "release", "rat", prof=TK)
        self.assertEqual(env["sealed"]["record_at_seal"]["causes_used"][0]["kind"], "life_saved")
        self.assertEqual(E.record(g, "rat")["causes"], [])               # consumed once

    def test_promise_seals_both_branches_and_breaking_it_switches(self):
        g = {"t": 0}
        env = E.seal(g, self.r, "promise", "widow", template="commoner", prof=TK)
        self.assertEqual(set(env["sealed"]["outcomes"]), {"kept", "broken"})
        E.mark_broken(g, "widow")
        r = E.open_envelope(g, env["id"], self.r, TK, force=True)
        self.assertEqual(r["dm"]["outcome"], env["sealed"]["outcomes"]["broken"])

    def test_cap_expires_low_weight_quietly(self):
        g = {"t": 0}
        prof = P3.merge(TK, {"envelopes": {"max_open": 3}})
        for i in range(12):
            E.seal(g, dice.Roller(seed=100 + i, log_enabled=False), "spare", f"n{i}", template="commoner", prof=prof)
        st = E.st(g)
        sealed = [e for e in st["items"].values() if e["status"] == "sealed"]
        expired = [e for e in st["items"].values() if e["status"] == "expired"]
        self.assertTrue(all(e["sealed"]["outcomes"]["default"] == "neutral_gone" for e in expired))
        self.assertTrue(expired or len(sealed) <= 3)

    def test_chain_one_opening_seals_another(self):
        g = {"t": 0}
        for seed in range(200):
            env = E.seal(g, dice.Roller(seed=seed, log_enabled=False), "humiliate", f"h{seed}", axes=ROTTEN, prof=TK)
            if E.T()["outcomes"][env["sealed"]["outcomes"]["default"]].get("chain"):
                r = E.open_envelope(g, env["id"], dice.Roller(seed=1, log_enabled=False), TK, force=True)
                self.assertIn("chained", r["dm"])
                self.assertEqual(E.st(g)["items"][r["dm"]["chained"]]["chained_from"], env["id"])
                return
        self.fail("no chained outcome in 200 seals")

    def test_bus_auto_seals_on_npc_spared(self):
        g = {"t": 0}
        facts = P3.publish(g, "npc_spared", {"npc": "kel", "name": "Kel", "template": "bandit"}, roller=self.r, prof=TK)
        self.assertEqual(facts[0]["type"], "ENVELOPE_SEALED")
        self.assertEqual(len(E.st(g)["items"]), 1)

    def test_light_mode_only_seals_spare_betray_promise(self):
        prof = P3.merge(TK, {"switches": {"envelopes": "light"}})
        self.assertIsNone(E.seal({"t": 0}, self.r, "insult", "a", prof=prof))
        self.assertIsNotNone(E.seal({"t": 0}, self.r, "spare", "a", prof=prof))


class Cli(unittest.TestCase):
    def test_cli_seal_receipt_hides_outcome_and_open_needs_dm(self):
        home = fresh_home()
        env = dict(os.environ, DND_ENGINE_HOME=home, DND_ENGINE_TEST="1")
        run = lambda *a: json.loads(subprocess.run([sys.executable, os.path.join(ENGINE, "cli.py"), "--compact"] + list(a), capture_output=True, text=True, env=env, cwd=ENGINE).stdout)
        d = run("envelopes", "seal", "spare", "kel", "--name", "Kel", "--template", "bandit", "--scope", "demo")
        self.assertTrue(d["ok"])
        for o in E.T()["outcomes"]:
            self.assertNotIn(o, json.dumps(d))
        self.assertFalse(run("envelopes", "open", "ENV-0001")["ok"])
        d = run("--dm", "envelopes", "open", "ENV-0001", "--force", "--scope", "demo")
        self.assertTrue(d["ok"], d)
        d = run("envelopes", "verify", "ENV-0001")
        self.assertTrue(d["verify"]["ok"])


if __name__ == "__main__":
    unittest.main()
