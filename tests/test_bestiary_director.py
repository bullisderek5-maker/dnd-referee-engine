"""Creature Arc Director (bestiary_director.py, 2026-12-05): domain tiers, the pressure meter, the signs ladder, event seeds and masks.
All in memory or in throwaway homes: live campaign files are only READ (arc data, creature records for the back-fill), never written."""
import copy, json, os, subprocess, sys, unittest
sys.path.insert(0, os.path.dirname(__file__))
from helpers import *          # noqa: F401,F403
import dice, clock, bestiary_director as B

LIVE = ("demo", "demo")


def game(t_hour=10, weather="clear", level=None, flags=None, place=None):
    g = clock.new_game()
    g["t"] = 700 * 86400 + int(t_hour * 3600)          # later than every live record, so recorded entries are the newest
    g["weather"] = {"today": {"state": weather}}
    if level:
        g["party_level"] = level
    if flags:
        g["flags"].update(flags)
    if place:
        g["scene"] = {"type": "generic", "place": place}
    return g


def cli_json(args, home):
    env = dict(os.environ, DND_ENGINE_HOME=home, DND_ENGINE_TEST="1")
    r = subprocess.run([sys.executable, os.path.join(ENGINE, "cli.py"), "--compact", "--dm"] + list(args), capture_output=True, text=True, env=env, cwd=ENGINE)
    return json.loads(r.stdout), r


class Data(unittest.TestCase):
    def test_every_arc_and_general_seed_resolves_to_a_real_stat_block(self):
        import scope
        for sid in list(scope.registry()) + ["demo"]:
            with self.subTest(campaign=sid):
                self.assertEqual(B.validate(sid), [])

    def test_domain_taxonomy_covers_the_brief(self):
        D = B.domains()
        for d in ("city_street", "market", "docks_harbor", "beach_coast", "sewer", "graveyard", "temple", "noble_district", "slums", "road", "forest",
                  "hills_mountain", "swamp_marsh", "open_sea", "reef", "wreck", "sea_cave", "ship_deck", "island", "hells_wasteland", "tavern_inn", "port_town"):
            self.assertIn(d, D)
        import environment as E
        for d, v in D.items():
            E.parse_place(v["place"])                                      # every domain sits on a real environment place

    def test_parse_domain_accepts_ids_places_and_scene_words(self):
        self.assertEqual(B.parse_domain("sewer"), "sewer")
        self.assertEqual(B.parse_domain("docks"), "docks_harbor")
        self.assertEqual(B.parse_domain("Salted Anchor Tavern"), "tavern_inn")
        self.assertEqual(B.parse_domain("the fish market"), "market")
        with self.assertRaises(ValueError):
            B.parse_domain("zzqx")


class Tables(unittest.TestCase):
    def test_civilised_domains_are_mostly_people_edges_are_mostly_monsters(self):
        for sid, civ, edge in (("demo", "city_street", "sewer"), ("demo", "port_town", "wreck")):
            g = game(level=6 if sid == "demo" else 3)
            with self.subTest(campaign=sid):
                c = B.domain_tiers(sid, civ, g)
                lk = c["tiers"]["likely"]
                self.assertGreater(sum(r["w"] for r in lk if r["humanoid"]), sum(r["w"] for r in lk if not r["humanoid"]))
                self.assertTrue(any(not r["humanoid"] for t in ("less_likely", "rare") for r in c["tiers"][t]))
                e = B.domain_tiers(sid, edge, g)
                lk = e["tiers"]["likely"]
                self.assertGreater(sum(r["w"] for r in lk if not r["humanoid"]), sum(r["w"] for r in lk if r["humanoid"]))




    def test_derived_tables_for_a_campaign_without_an_arc(self):
        tb = B.domain_tiers("ravenloft", "graveyard", game(t_hour=23, level=5))
        self.assertEqual(tb["source"], "derived")
        self.assertTrue(all(tb["tiers"][t] for t in B.TIERS))


class Pressure(unittest.TestCase):

    def test_bias_is_a_lean_not_a_switch(self):
        r = dice.Roller(seed=11, log_enabled=False)
        mons, hums = game(level=6), game(level=6)
        for _ in range(6):
            B.record(mons, "Ghoul")
            B.record(hums, "Commoner")
        self.assertFalse(B.pressure(mons, "demo")["over"])
        self.assertTrue(B.pressure(hums, "demo")["over"])

        def share(g):
            n = sum(1 for _ in range(500) if not B.roll(r, g, "demo", "city_street", allow_event=False).get("humanoid"))
            return n / 500
        lo, hi = share(mons), share(hums)
        self.assertLess(lo, 0.45)                                         # a safe city: mostly people
        self.assertGreater(hi, lo + 0.1)                                  # pressure leans toward monsters
        self.assertLess(hi, 0.9)                                          # ...but never switches people off

    def test_table_setting_moves_the_cap(self):
        home = fresh_home()
        p = os.path.join(home, "table_settings.json")
        with open(p) as fh:
            cur = json.load(fh)
        cur["bestiary_humanoid_cap"] = 0.8
        with open(p, "w") as fh:
            json.dump(cur, fh)
        self.assertEqual(B.settings("demo")["humanoid_cap"], 0.8)
        g = game(level=6)
        for n in ("Commoner", "Commoner", "Commoner", "Commoner", "Ghoul", "Ghoul"):
            B.record(g, n)
        self.assertFalse(B.pressure(g, "demo")["over"])        # 67% humanoid is under a 0.8 cap



class Signs(unittest.TestCase):
    def test_ladder_climbs_to_encounter_and_records_it(self):
        r = dice.Roller(seed=4, log_enabled=False)
        g = game(level=3)
        res = B.roll(r, g, "demo", "beach_coast", tier="rare", allow_event=False)
        th = B.stage(g, r, res)
        self.assertEqual(th["rung_name"], "sign")
        self.assertTrue(th["history"][0]["line"])
        seen = [th["rung_name"]]
        for _ in range(5):
            ch = B.advance(g, r, th["id"], force=True)
            seen.append(ch[0]["rung_name"])
        self.assertEqual(seen, B.table()["signs"]["rungs"])
        self.assertEqual(th["status"], "encounter")
        self.assertEqual(B.peek(g)["recent"][-1]["name"], res["name"])
        for h in th["history"][:-1]:                                       # player-safe lines never name the creature
            self.assertNotIn(res["name"].lower(), (h["line"] or "").lower())

    def test_threads_wait_for_the_clock(self):
        r = dice.Roller(seed=9, log_enabled=False)
        g = game(level=6)
        th = B.stage(g, r, {"name": "Ghoul", "omen": "grave", "tier": "less_likely", "start_rung": 2, "domain": "slums"})
        self.assertEqual(B.advance(g, r), [])
        g["t"] = th["next_t"]
        self.assertEqual([x["id"] for x in B.due(g)], [th["id"]])
        self.assertEqual(B.advance(g, r)[0]["rung_name"], "rumor")


class EventsAndMasks(unittest.TestCase):

    def test_events_fire_sometimes_and_carry_a_hook(self):
        r = dice.Roller(seed=21, log_enabled=False)
        g = game(t_hour=23, weather="fog", level=6)
        evs = [B.roll(r, g, "demo", "slums") for _ in range(400)]
        fired = [e for e in evs if e["kind"] == "event"]
        self.assertTrue(0 < len(fired) < 80)
        self.assertTrue(all(e.get("first_sign") for e in fired))
        self.assertTrue(any(e.get("hook") for e in fired))




class Seams(unittest.TestCase):
    def test_scene_seam_adds_a_dm_only_hint_that_players_never_see(self):
        import game as G
        fresh_home()
        s = G.Session(seed=1)
        f = s.scene("tavern", place="Salted Anchor Tavern")["facts"][0]
        self.assertEqual(f["bestiary_dm_only"]["domain"], "tavern_inn")
        self.assertNotIn("bestiary_dm_only", G.redact_for_narrator(f))

    def test_seams_can_be_switched_off(self):
        import game as G
        home = fresh_home()
        p = os.path.join(home, "table_settings.json")
        with open(p) as fh:
            cur = json.load(fh)
        cur["bestiary_seams"] = "off"
        with open(p, "w") as fh:
            json.dump(cur, fh)
        f = G.Session(seed=1).scene("tavern", place="Salted Anchor Tavern")["facts"][0]
        self.assertNotIn("bestiary_dm_only", f)

    def test_hint_leans_toward_monsters_when_over_the_cap(self):
        g = game(level=6, place="the sewer outflow")
        for _ in range(6):
            B.record(g, "Thug")
        h = B.hint(g, "demo")
        self.assertTrue(h["over_cap"])
        self.assertEqual(h["domain"], "sewer")
        self.assertTrue(h["lean_toward"])


class Cli(unittest.TestCase):
    def test_cli_roundtrip_in_a_throwaway_home(self):
        home = fresh_home()
        d, r = cli_json(["bestiary", "domain", "sewer", "--scope", "demo"], home)
        self.assertTrue(d["ok"], r.stderr)
        self.assertIn("LIKELY", json.dumps(d))
        d, r = cli_json(["bestiary", "roll", "--domain", "beach_coast", "--scope", "demo", "--stage", "--tier", "rare"], home)
        self.assertTrue(d["ok"], r.stderr)
        d, r = cli_json(["bestiary", "signs", "--scope", "demo"], home)
        self.assertTrue(d["ok"], r.stderr)
        self.assertEqual(len(d["facts"][0]["threads"]), 1)
        d, r = cli_json(["bestiary", "pressure", "--scope", "demo"], home)
        self.assertTrue(d["ok"], r.stderr)

    def test_without_dm_nothing_is_shown(self):
        home = fresh_home()
        env = dict(os.environ, DND_ENGINE_HOME=home, DND_ENGINE_TEST="1")
        r = subprocess.run([sys.executable, os.path.join(ENGINE, "cli.py"), "--compact", "bestiary", "domain", "sewer", "--scope", "demo"],
                           capture_output=True, text=True, env=env, cwd=ENGINE)
        d = json.loads(r.stdout)
        self.assertIn("DM-only", d["summary"])
        self.assertNotIn("Wererat", r.stdout)


if __name__ == "__main__":
    unittest.main()
