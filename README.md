# The Referee Engine

> **🧪 Public BETA, v2.0.0.** See `CHANGELOG.md` for what is new. This is an early, honest public cut. The core referee engine — dice, combat,
> time/rests, NPCs, voice, affinity/companions, campaign scaffolding — works and is playable today.
> **Known gaps / coming soon:** a *guided character-builder onboarding* flow and a set of *pre-made
> playable companions* are **not in this cut yet** — for now you bring your own PCs (see `pcs/`) and
> build companions from a concept with `companion_build.py`. Expect rough edges; issues welcome.

**A Claude-Code-driven tabletop D&D referee engine.** It is the *rules referee* — the part of a
Dungeon Master's job that is math, memory and fair dice — exposed as a single command-line tool that
an AI narrator (Claude Code) drives while a human plays. The engine owns the mechanics; the narrator
owns the story. Every command prints structured JSON (`{ok, command, summary, facts, needs_ruling, ...}`),
so an AI can read the result and keep narrating without ever having to invent a number.

> **Design stance:** the engine is deterministic and auditable. All randomness flows through one seeded
> roller with an append-only audit log, so any session can be replayed exactly. Enemy HP/AC, hidden DCs,
> tactics and "DM-only" facts are stripped from normal output unless you pass `--dm`, so the narrator
> cannot accidentally leak what the players should not know.

This is an independent, unofficial engine. It ships **no copyrighted rulebook text** — its bundled
creature data is the CC-BY SRD set in `data/open5e/`. See `LICENSE`.

---

## What it does (the systems)

- **Dice & fairness** — one seeded roller (`dice.py`); every roll is logged to a hash-chained audit log; seeded replay reproduces a whole session.
- **Turn-based combat** — initiative, attacks, saves, conditions, AoE, a grid/battle-board, cover and terrain, death saves, a mood/morale model for monsters, and tactical hints (`combatflow.py`, `grid.py`, `resolve.py`, `board*.py`, `mood.py`).
- **Time, rests & "rests aren't safe"** — a running clock that ticks for every narrated beat, wandering checks, fatigue/comfort, and rest events that can interrupt a long rest with a visitor, a watch event or an ambush (`clock.py`, `worldtime.py`, `rest*.py`, `fatigue.py`).
- **Ancestry, age-scaling & appearance** — procedural NPC generation that respects species lifespans and age bands, so a child, an adult and an elder of the same ancestry read differently (`ancestry.py`, `age_scale.py`, `generation.py`, `appearance.py`, `looks.py`).
- **The 4-layer language / voice "onion" + tag repository** — a layered voice model (base speech → region/culture → role/era → individual) driven by a reusable tag repository and pluggable lexicon / region / generation packs, so every NPC speaks consistently (`voice.py`, `cli_voice.py`, `data/tables/language_tags.json`, `data/tables/voice_*_packs.json`).
- **Affinity / companions** — bonds, moods, approval, soft "introduction clocks," recruitment and leveling for recurring companions and crews, in the style of a party-based CRPG (`affinity.py`, `companion.py`, `reactive.py`, `crew*.py`, `banter.py`).
- **Scaffoldable campaigns** — `campaign new` stamps out an empty, schema-valid world pack from a template (oneshot / dungeon / intrigue / horror / war / mystery); the narrator then authors it (`campaign_cmd.py`, `campaign_builder.py`, `scope.py`).
- **Dungeon Master's Guide 2024 toolkit (new in v2)** — rules layers (2014 base, 2024 on top, your homebrew, table rulings), help deciding when to roll and what a result costs, monster motives and morale, treasure hoards and a CC-BY SRD magic-item index, armour and gear as live state, adventures and campaign clocks, exploration (pace, navigation, traps, chases), influence and languages, settlements, planes and dangers. Optional rules start off (`dmg-status`).
- **Creature Arc Director (new in v2)** — monsters live in the world: each kind of place shifts the odds, signs come before the creature, and a pressure meter stops every encounter being humanoids (`bestiary`).
- **Consequences and pressure (new in v2)** — sealed consequences decided by the dice at the moment of a choice, an owed-fortune ledger for long cold streaks, contracts with fine print, rumors that spread and distort, planar bleed, enemies who learn your tactics, items with a history, an off-screen table where NPCs work while you are away, and a monster food web.
- **The Curious Director (new in v2)** — learns how each player likes to play and keeps the game varied (familiar, stretch and wild beats), with a war council (`council <companion>`), a boredom alarm and a debrief. It only watches until you tell it to steer.
- **XP, security, knowledge, quests, lore, canon lock** — pooled/measured XP, a stealth/alert "security" model, a knowledge/clue system, quest pyramids, lore facts, and a canon registry that locks established names so they can't drift.

A full file-by-file breakdown is in `MANIFEST.md`.

---

## Requirements

- **Python 3.11+** — the core engine is **pure standard library** (no `pip install` needed to play).
- Optional features (image/PDF boards, map ingestion, PDF PC import, Google Drive sync) have optional
  dependencies listed in `requirements.txt`. They are imported lazily; skipping them does not affect play.

---

## Quickstart

```bash
# 1. Clone (or download the ZIP from GitHub), then enter the folder:
git clone https://github.com/bullisderek5-maker/dnd-referee-engine.git
cd dnd-referee-engine

# 2. (Optional) install extras for image/PDF boards, map ingest, PDF import, Drive sync.
#    Core play needs NOTHING installed — the engine is pure Python 3.11 standard library.
pip install -r requirements.txt     # optional; skip it to just play

# 3. Smoke test — roll some dice (seeded = reproducible):
python3.11 cli.py --seed 42 roll 1d20+5

# 4. See every command the engine exposes:
python3.11 cli.py --help

# 5. Scaffold a fresh campaign from a template, then look at the bundled sample:
python3.11 cli.py campaign new my_game --template oneshot --title "A Quiet Harbor"
python3.11 cli.py campaign open demo --dice engine   # bundled original sample, "A Quiet Harbor"
```

> Requires **Python 3.11+** (`python3.11`). The real experience is conversational — see the next block.

The real experience is **conversational**: open this folder in **Claude Code** and talk to it.
Claude reads `CLAUDE.md` + `contract/core.md` (the narrator operating layer) and runs the engine for
you while you play. See **`GETTING_STARTED.md`** for the download-and-play flow and the verbal commands.

---

## Tests

```bash
python3.11 -m unittest discover -s tests     # 115 tests, standard library only (pytest works too)
```

## Repository layout

```
cli.py, cli_v2.py, cli_voice.py, cli_party.py   the command entry points
*.py                                            the engine (mechanics, ~188 modules)
contract/        core.md + compose.py           how an AI narrator is meant to run the engine
data/tables/     generic mechanics tables       lexicon/region/voice packs, rest events, ladders, ...
data/tables/dmg/ DMG-2024 toolkit tables          incl. the CC-BY SRD 5.2.1 magic-item index
data/open5e/     CC-BY SRD creature data         the bundled, shippable bestiary
tests/           the test suite                  python3.11 -m unittest discover -s tests
packs/demo/      "A Quiet Harbor"                a tiny original sample campaign (see the shape)
pcs/ house_rules/ integrations/                 configurable, user-supplied (see each README)
```

## License

MIT (code) + CC-BY-4.0 (bundled SRD creature data). See `LICENSE`.
