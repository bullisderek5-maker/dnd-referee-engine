# Changelog

## v2.0.0 (2026-12-06)

The second public release. Everything here is general machinery: it runs on built-in defaults and on the
bundled demo pack, and you add your own campaign's flavor as data. No campaign content, players or book
text ship with it.

### New systems

- **Dungeon Master's Guide 2024 toolkit** (`cli_dmg.py` and 15 modules, tables in `data/tables/dmg/`)
  - Rules layers: 2014 base, 2024 rules on top, then your homebrew, then rulings made at the table (`rules-layer`).
  - Adjudication help: when to roll, outcome menus by margin, improvised damage, a memory of made-up facts (`adjudicate`).
  - Running fights: monster motives, morale and fleeing, reinforcements, tension (`encounter-run`). Monsters with a motive now use it to decide when to break.
  - Treasure: hoards by tier and theme, attunement, crafting, sentient and cursed items, and a magic-item index from the CC-BY SRD 5.2.1 (`treasure`).
  - Equipment as live state: armour class from what is worn, don/doff time, ammunition, load (`gear`).
  - Adventures, campaign clocks, personal threads, downtime and a journal (`adventure`, `campaign-layer`).
  - Exploration: travel pace effects, navigation, foraging, light, hazards, traps, doors, chases (`explore`). Travel results now include pace effects.
  - Social and languages: influence and renown, language gates (`influence`, `langgate`).
  - World, dangers and bastions: settlements, planes, curses, diseases, poisons, gifts; bastions are optional (`world`, `dangers`, `bastion`).
  - `dmg-status` shows what is on. Optional rules (bastions, fear and stress, firearms, variant encumbrance, auto-ticking clocks) start OFF.
  - DM-mode output can carry a page pointer into the DMG 2024 (`dmg_ref`) for your own copy. No book text is included.
- **Creature Arc Director** (`bestiary_director.py`, `data/tables/bestiary_domains.json`): monsters live in the world. Each place type shifts the odds, signs come before the creature, and a pressure meter keeps a campaign from being all humanoids. `bestiary domain|arc|pressure|roll|signs|mask`. The demo pack ships an original arc that uses only SRD creatures.
- **Consequence and pressure systems** (`cli_phase3.py`, 12 modules):
  - Sealed envelopes: the dice decide a consequence at the moment of a choice, sealed with a hash, opened later.
  - Fortune's ledger: long cold streaks on fair dice earn a small owed fortune (never a punishment for hot streaks).
  - Contracts and bargains with fine print, loopholes and breaches.
  - A rumor economy: rumors spread, distort and can be planted.
  - Planar bleed: one pressure meter per campaign that changes weather and creatures past thresholds.
  - Adaptive opposition: factions that survive learn your tactics, then forget them.
  - Items with provenance: notable magic items get a history, claimants and secrets.
  - The off-screen table: NPCs and factions work on projects while the party is away; you hear the news when you return.
  - A monster food web: killing a predator lets its prey multiply.
- **The Curious Director** (`cli_curious.py`, 11 modules): learns how each player likes to play and keeps the game varied (25% familiar, 45% stretch, 30% wild by default, never a funnel). Includes a war council (`council <companion>`: advice depends on who you ask), probes, a boredom alarm, cleverness checks and a debrief (`director-report`). It only observes until you switch it to steer. The optional weekly log scrub (`player_lens_scrub.py`) reads a folder of session logs you point it at; see `data/players/README.md`.
- **Breath balance** (`companion.py`): an optional companion-draw rule for water-heavy campaigns that nudges new companions toward ones who can operate underwater. Off unless `breath_balance` is set.

### Changed

- `cli.py`, `cli_v2.py`, `clock.py`, `director.py`, `planner.py`, `ai.py`, `game.py`, `weather.py`, `session_v21.py`, `companion.py`: hooks for the new systems. Each hook is guarded, so a missing table or profile never breaks play.
- `offscreen.py`: the absent-player switch is now `owner_absent()`.
- The clock can show a campaign's world year (`calendar.epoch_year` in the campaign config).
- Companions that are hand-built and level-linked are no longer overwritten by an SRD projection when they level.

### Tests

- A test suite now ships: `python3.11 -m unittest discover -s tests` (115 tests covering the new systems on defaults and the demo pack).

### Privacy and licensing

- Another full privacy pass over every tracked file (see `PRIVACY_SCAN.md`), plus a check that no 12-word run from any scanned rulebook appears anywhere outside the CC-BY SRD data.
- Several leftover campaign-specific names and ids from v1 data tables were genericized.
- License unchanged: MIT for code, CC-BY-4.0 for the bundled SRD data.

## v1.0.0 (2026-11-28)

First public beta: dice and audit log, combat, time and rests, ancestry and voice, affinity and companions,
campaign scaffolding, the demo pack.
