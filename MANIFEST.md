# MANIFEST — what is included vs excluded

This is a **sanitized, publishable** copy of a private "DM referee engine." It is built into a fresh
tree by copying the generic engine from the live source, excluding all campaign/personal content, and
scrubbing every remaining private token. The private source engine is never modified.

- **Release:** v2.0.0 (see `CHANGELOG.md`). v1 was 276 tracked files; v2 is **379**.
- **Python modules:** 188 engine modules (147 from v1 + **41 new**) + 2 contract modules + a 23-file test suite (`tests/`, 115 tests).
- **Data:** 90 tables under `data/tables/` (incl. 16 in `data/tables/dmg/` and 1 in `data/tables/phase3/`) + root config/reference tables (`data/`) + CC-BY SRD creatures (`data/open5e/`).
- **Sample campaign:** 1 original pack (`packs/demo/` — "A Quiet Harbor") + its original creature arc (`data/world/campaigns/demo/creature_arc.json`, SRD creatures only).

## v2.0.0 additions

**New modules (41).**
- DMG 2024 toolkit (16): `rulestack`, `treasure`, `equipment`, `encounter_run`, `adjudicate`, `adventure`, `campaign_layer`, `exploration`, `influence`, `langgate`, `world_layer`, `dangers`, `bastion`, `dmg_status`, `dmgprofile`, `cli_dmg`.
- Creature Arc Director (1): `bestiary_director`.
- Consequences and pressure (13): `envelopes`, `fortune`, `contracts`, `rumors`, `planar`, `adapt`, `provenance`, `offscreen_table`, `foodweb`, `phase3profile`, `phase3_hooks`, `phase3_status`, `cli_phase3`.
- Curious Director (11): `curious_profile`, `speaker_attrib`, `lens_signals`, `kit_index`, `war_council`, `curious_director`, `probes`, `boredom`, `cleverness`, `cli_curious`, `player_lens_scrub`.

**New tables (32).** `data/tables/dmg/` (16, incl. `magic_items_srd521.json`, header fields from the CC-BY 4.0 SRD 5.2.1 with its attribution in `_source`), `data/tables/phase3/profile_defaults.json`, and `bestiary_domains`, `consequence_tables`, `contract_clauses`, `food_web`, `fortune_boons`, `rumor_rules`, `planar_bleed`, `countermeasures`, `provenance_patterns`, `downtime_projects`, `director_mix`, `probe_hooks`, `jolts`, `council_styles`, `lens_lexicon`.

**Updated modules (11).** `cli.py`, `cli_v2.py`, `clock.py`, `director.py`, `planner.py`, `ai.py`, `game.py`, `weather.py`, `session_v21.py`, `companion.py` (breath-balance draw rule, off by default), `offscreen.py` (`owner_absent`); plus comment-only cleanups in `lore.py` and `social.py`. Changes were merged three-way onto the sanitized v1 files, so v1's scrubs stay in place; each new hook is guarded.

**Other.** `tests/` + `pcs/test_*.json` (four play-test PCs with neutral names), `data/players/README.md` (the folder itself is git-ignored: player profiles describe real people), `CHANGELOG.md`, a new contract section (`contract/core.md` 000mo).

## v2.0.0 exclusions (by category, never by name)

- **Campaign instances of the new systems:** every per-campaign profile (`dmg_profile`, `phase3_profile`, `curious_flavor`, `creature_arc`, `movesets`, `levelup_roster`), authored adventures, contract seeds, the campaign aliases that pointed at them, and the sealed-character lists. Defaults ship; the demo pack gets one original arc.
- **Player data:** both players' lens profiles, the roster with their voice cues, attribution corrections, scrub state and caches, and the hand-labeled attribution fixture (and the test that needs it). Player ids are now the neutral roles `host` / `guest`; log and report locations are env-configurable (`DND_CHAT_LOGS_DIR`, `DND_LENS_REPORT_DIR`, `DND_LENS_HEARTBEAT`) with no default personal path.
- **Not yet published machinery (held back):** the personality/token engine, conflict star, companion chains, level-up lens and moveset modules and their tables (they carry the most campaign-bound data; a later release). The new modules use them only through guarded optional imports, so their absence is silent.
- **Book layer:** `book_ref.py` / `booklib.py` (they read a private scanned-book library) and the test that needs it. The DMG systems keep page/section pointers (`DMG_REF`) only. No text from any scanned book ships (checked: no 12-word run of any scan appears outside the CC-BY SRD data).
- **Tests needing private campaigns:** 106 of the 221 ported tests asserted a specific campaign's profile, cast or places and were dropped; the 115 that remain run on defaults and the demo pack.
- **Personal tools:** the video book scanner and its helpers, the launcher/orchestrator wiring, every build log, report and progress doc.

---
---

## INCLUDED

### Engine code (all 147 `.py` modules at the repo root)
The complete mechanics layer — the logic, not the content. Highlights:

- **Entry points / CLI:** `cli.py`, `cli_v2.py`, `cli_voice.py`, `cli_party.py`
- **Dice & audit:** `dice.py`, `roll_request.py`, `dicemode.py`
- **Combat:** `combatflow.py`, `resolve.py`, `grid.py`, `board.py`, `boardfeat.py`, `boardmap.py`, `boardrender.py`, `boardserve.py`, `aftermath.py`, `combat_credit.py`, `statusfx.py`, `spellfx.py`, `status_normalizer.py`, `surface.py`, `underwater.py`, `gravity.py`
- **Monsters / opposition / AI:** `monsters.py`, `tier_monsters.py`, `boss_scaling.py`, `creatures.py`, `beast.py`, `hostile.py`, `opposition.py`, `ai.py`, `npc.py`, `npc_act.py`, `tacthint.py`, `crowd.py`, `ecology.py`, `environment.py`, `challenge.py`, `budget.py`
- **Time / rest / clocks:** `clock.py`, `worldtime.py`, `orldtime.py`, `timecost.py`, `shiftclock.py`, `introclock.py`, `rest.py`, `rest_tables.py`, `rest_hooks.py`, `restcare.py`, `fatigue.py`, `weather.py`, `campday.py`
- **Ancestry / generation / voice / language:** `ancestry.py`, `age_scale.py`, `generation.py`, `appearance.py`, `looks.py`, `quirk.py`, `voice.py`, `placewords.py`, `transcript.py`, `chatlog.py`
- **Affinity / companions / crew:** `affinity.py`, `resonance.py`, `companion.py`, `companion_build.py`, `companion_draw.py`, `companion_values.py`, `reactive.py`, `banter.py`, `allies.py`, `ally.py`, `crew_orders.py`, `crewmotive.py`, `crewpay.py`, `crewroster.py`, `company.py`, `offscreen.py`, `ship_camp.py`, `mixed_party.py`, `party.py`, `pov.py`, `rescue.py`
- **Campaigns / scope / packs:** `campaign_cmd.py`, `campaign_builder.py`, `scope.py`, `pack.py`, `packgen.py`, `activate.py`, `report.py`, `resumegap.py`, `session_v21.py`, `game.py`, `state.py`, `settings.py`, `common.py`, `eventlog.py`, `director.py`, `scenes.py`, `beats.py`, `planner.py`, `triggers.py`
- **Rules / moves / XP / progression:** `rules.py`, `ruleconflict.py`, `audit_rules.py`, `moves.py`, `features.py`, `subclass.py`, `oath.py`, `wildshape.py`, `shifter_forms.py`, `wildcast.py`, `spellprep.py`, `practice.py`, `xp.py`, `xp_channels.py`, `xpledger.py`, `pursuit.py`, `pursuit_xp.py`, `pxp_model.py`, `pxp_cli.py`, `combat_credit.py`
- **World knowledge / social:** `knowledge.py`, `lore.py`, `canon.py`, `quests.py`, `bounty.py`, `security.py`, `abuse.py`, `deescalate.py`, `social.py`, `intent.py`, `mood.py`, `check_subject.py`, `supplies.py`, `purse.py`, `destinations.py`, `route.py`, `travel_enc.py`, `roster.py`, `pc_records.py`, `sheetmode.py`, `display.py`, `statusline.py`, `sim.py`, `mapingest.py`, `drivesync.py`

### Contract (narrator operating layer)
- `contract/core.md` — sanitized "how to run the engine" directives.
- `contract/compose.py`, `contract/split_dm_loop.py`.
- *(Campaign-specific addenda were excluded — see below.)*

### Generic data tables (`data/tables/`, 66 files)
Mechanics and reusable packs: board templates & physics, comfort/fatigue, ladders (ask/challenge),
currency, environments, loot/bounty, monster tiers & aliases, NPC decisions, quirks, reaction profiles,
rest events, rule conflicts, scene seeds, security defaults, species rhythms, spell/status/timed effects,
subclass progressions, travel encounters, worldtime calendar/terms, and the **voice/language system**
(`language_tags.json`, `voice_lexicon_packs.json`, `voice_region_packs.json`, `voice_generation_packs.json`,
`voice_seed_profiles.json`, `names*.json`). Campaign-specific names in these were scrubbed to neutral
placeholders; the schema and generic entries remain.

### Root reference/config tables (`data/`, 12 files)
`board_features.json`, `difficulty_ladder.json`, `intent_lexicon.json`, `mood_matrix.json`, `moves.json`,
`npc_templates.json`, `speech_lexicon.json`, `table_settings.json`, `time_costs.json`, `weapons.json`,
`weather_profiles.json`, `xp_config.json`.

### Bestiary — CC-BY SRD only (`data/open5e/`)
The open-licensed SRD creature set + its converter and raw source. The engine builds its bestiary from
this; `data/monsters_2024.json` is regenerated here at runtime (git-ignored).

### Sample campaign (`packs/demo/`)
An original, neutral one-shot — **"A Quiet Harbor"** — scaffolded fresh via `campaign new` and lightly
authored (a fishing village, a tavern, a lighthouse). 100% original; no private content.

### Design note — machinery, not content
This repo ships the **ability to build** a world and companions from scratch, not any specific ones:
- **Companion machinery:** `companion_build.py` (builds a full player sheet from the SRD class tables
  at any level), `companion_draw.py`, `generation.py`, `ancestry.py`, `age_scale.py`, `voice.py` + the
  language/voice tables. The original author's named companions are gone; where a module had a hardcoded starting roster
  it now holds neutral generic placeholders.
- **Full world architecture:** `campaign new` scaffolds every campaign file type — `calendar`, `regions`,
  `locations`, `factions`, `cast`, `voices`, `knowledge`, `bestiary`, `clocks`, `loot`, `tone`,
  `rules_toggles`, `relationship_profile`, `timeline`, `world_eras`, `mood`, `companions` (+ a generic
  `companion_template.json`), and `lore/` · `maps/` · `encounter_tables/` · `rumors_and_events/` folders —
  as empty templates so a new user fills in their own content with the same shape ours uses.

### Onboarding & meta
`README.md`, `GETTING_STARTED.md`, `CLAUDE.md`, `LICENSE` (MIT + CC-BY note), `requirements.txt`,
`.gitignore`, `MANIFEST.md`, `PRIVACY_SCAN.md`, and `pcs/` · `house_rules/` · `integrations/` scaffolding
with READMEs.

---

## EXCLUDED (never copied, or removed)

> To keep this manifest itself leak-free, excluded private content is described by **category and count**,
> not by its private directory/character names.

### Campaign packs & play content (entirely omitted)
- **All real campaign packs** — ~10 campaign directories under `packs/` (homebrew worlds and published-module adaptations) plus every book-source / intake folder inside them.
- All `_dm_only/`, `_source/`, `_intake/`, `book_source/` directories (secrets, cast lists, bios, drivers, story bibles, canon registries).
- `logs/`, `saves/`, `data/world/campaigns/*`, `data/world/` (campaign creatures, world seed, scope backups), chat logs, chronicles, transcripts, rulings ledgers.
- Real player-character sheets and `pcs/campaign_sheets/*`, `reports/`, `research/`, `tactics/` profiles, `campaigns/`, `data/maps/` play maps, all but one generic `data/security_profiles/*`, and the one legacy campaign template under `data/campaign_templates/`.

### Design/build docs (internal)
- All root design/build Markdown docs (architecture, blueprints, design notes, build queue, trackers, feedback logs, standards), the `_system_design/` folder, and the `docs/` PDF builders.
- The campaign-specific narrator addenda under `contract/addenda/` (the generic `contract/core.md` is kept, sanitized).

### Engine modules excluded (7 of 154)
- 3 "book layer" modules that read a private scanned-rulebook image database / external rules library.
- 2 campaign-specific simulators and 1 campaign-specific coverage tool.
- 1 test harness that depends on campaign fixtures.
- 1 module (a shapeshifter-appearance feature) was **renamed to `shifter_forms.py` and genericized** — the character name it was built around was removed from the module name, code and data.
- `tier_monsters.py` is **kept**, but its external Monster-Manual path is now env-gated and optional.

### Copyrighted / book-derived data (removed)
- The full 2024 Monster Manual bestiary (546 stat blocks — not SRD) — removed; the engine rebuilds an **SRD-only** bestiary from `data/open5e/`.
- A book-imported + homebrew custom-monster file (with book lore) — removed.
- Campaign-prefixed tables under `data/tables/` (one campaign's content tables and the shapeshifter tables) and two per-campaign XP data files.

### Campaign-instance data tables (removed in the content-remnant pass)
A second sanitization pass removed data tables that, although name-scrubbed, still carried a specific
campaign's **content** (its cast, deity/religion, regions, eras, and a named companion's build):
- **Voice/knowledge seed instances:** `voice_seed_profiles.json` (a specific cast's per-NPC voices),
  `knowledge_seed.json` (that cast's world knowledge), `voice_region_packs.json` (that campaign's regions),
  `voice_generation_packs.json` (that campaign's eras). The voice/language **system** (code + the
  `language_tags.json` tag repository + the generic species/role/temper lexicon packs) is kept; these
  instance files are not. Loaders degrade gracefully when they are absent.
- **A named companion's build:** `companion_class_artificer_wizard.json`, `companion_subclass_artificer.json`,
  `companion_mood_morph.json`, `companion_combat_shift.json` (all one specific shapeshifter companion).
- **Scrubbed in place (schema kept, content removed):** `companion_values.json` (stubbed to its generic
  schema + one example companion), `subclass_progressions.json` (dropped the specific party's
  `characters`, kept the generic 2024 subclass tables), `voice_lexicon_packs.json` (dropped 9
  campaign-specific packs, kept the generic species/role/temper packs), and `language_tags.json` (the
  deity, cast, regions, ships and factions were genericized out of its render-notes).
- Also genericized: a campaign deity and its epithets, devotee references, place names, ship and faction
  names, campaign eras, and "the campaign" special-case comments throughout the code and `contract/core.md`.

### Cruft
- Every `*.bak*` file, `__pycache__/`, `.pytest_cache/`, `._*` AppleDouble files.
- v1: the private test suite was excluded (it depends on private campaign fixtures). v2 ships a rebuilt suite for the new systems (`tests/`, 115 tests on defaults and the demo pack).

### Path / credential sanitization
- All hardcoded absolute external drive paths replaced with repo-relative, env-configurable defaults (`DND_CHAR_DIR`, `DND_PLAYERS_DIR`, `DND_LIBRARY_INDEX`, `DND_RULINGS`, `DND_RULES_SRC`, `DND_MM_DIR`, `DND_GOOGLE_DIR`, `DND_REDACT_NAMES`).
- The real-name redaction list in `chronicle.py` was emptied and made env-configurable.
- Google Drive sync (`drivesync.py`) is retained but OFF by default and requires the user's own credentials/helper.
