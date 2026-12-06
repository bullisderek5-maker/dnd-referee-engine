# Getting Started — download and play via Claude Code

This engine is meant to be driven by **Claude Code** (Anthropic's agentic CLI). You talk; Claude runs
the engine and narrates. Here is the whole flow.

> **Public BETA (v2.0.0).** The core engine is playable now. A guided character-builder onboarding flow and
> pre-made playable companions are **not in this cut yet** — bring your own PCs (`pcs/`) and build
> companions from a concept with `companion_build.py`.

## 1. Get the files

```bash
git clone https://github.com/bullisderek5-maker/dnd-referee-engine.git
cd dnd-referee-engine
python3.11 cli.py --help      # smoke test: you should see the command list
```

Requires **Python 3.11+**. Core play needs no `pip install`; optional extras live in `requirements.txt`.

No install step is required for core play — the engine is pure Python 3.11 standard library.
(Optional image/PDF/Drive features have extras in `requirements.txt`.)

## 2. Open the folder in Claude Code

```bash
claude            # start Claude Code in this directory
```

On start, Claude reads **`CLAUDE.md`** (project instructions) and **`contract/core.md`** (the narrator
operating layer — the rules for *how* to run the engine: ask dice mode first, never narrate before `go`,
never reveal `--dm` facts, resolve everything through `cli.py`). That one-time read is the only setup.

## 3. Start a game — just say a few parameters

You do not type engine commands. You speak in plain language and Claude translates to the CLI. For example:

> **"Let's start a new one-shot in a foggy fishing village. I'll roll my own dice."**

Claude will run, roughly:

```bash
python3.11 cli.py campaign new harbor_oneshot --template oneshot --title "The Foggy Harbor"
# ... authors the world into packs/harbor_oneshot/ ...
python3.11 cli.py campaign open harbor_oneshot --dice player
python3.11 cli.py go
```

Other things you can just say, and the command they map to:

| You say | Engine does |
|---|---|
| "Start a new campaign, a dungeon crawl" | `campaign new <id> --template dungeon` |
| "Open my pirate game" / "load my save" | `campaign open <id>` / `campaign open <id>/<slot>` |
| "I'll roll physical dice" / "engine rolls for me" | `--dice player` / `--dice engine` (asked at the table at start) |
| "Catch me up — what happened last session?" | `resume-brief` |
| "I attack the goblin" | `new-encounter` → `add-combatant` → `initiative` → `resolve-attack` |
| "We take a short rest" | `rest short` (the clock keeps running; a rest can be interrupted) |
| "Who's in the party?" | `roster` / `party` |
| "Save here" | `campaign save --label "<name>"` |

### Dice mode & sheet mode (asked once, at the table)

- **Dice mode** — the engine *insists* you choose before play: `--dice player` (you roll your own physical
  d20s and read them to Claude) or `--dice engine` (the engine rolls). You can even mix per character
  (`--dice-mode hero=player,npc=engine`).
- **Sheet mode** — whether the engine tracks full character sheets or runs lighter; set with `sheet-mode`.

## 4. The three verbs that bracket play

- `activate <campaign> --party ... --dice player|engine` — runs a pre-game checklist (A–F board) and writes a verifiable report. A fresh clone will show items to fill (a party, optional house-rules library); that is expected.
- `go` — begins play. Nothing is narrated before `go`.
- `campaign close` / `campaign save` — snapshot and stand down; your save is kept.

## 5. The sample campaign

`packs/demo/` is a tiny **original** sample, *"A Quiet Harbor"* (a neutral fishing-village one-shot), so
you can see the shape of an authored pack. Open it with:

```bash
python3.11 cli.py campaign open demo --dice engine
```

Or ignore it and scaffold your own with `campaign new`.

## 6. New in v2 (all DM-side; just ask)

| You say | Engine does |
|---|---|
| "Should they even roll for this?" | `adjudicate should-roll` |
| "Roll up a hoard for this lair" | `treasure hoard <tier>` |
| "What lives around this harbor?" | `bestiary domain harbor` / `bestiary roll` |
| "Seal what happens to the prisoner we spared" | `envelopes ...` (opened later by the dice's earlier decision) |
| "What's the word in town?" | `rumor hear <place>` |
| "Ask my companion what the plan is" | `council <companion>` |
| "How varied has the game been?" | `director-report --dm` |

`dmg-status` and `phase3-status` show which systems are on. Optional rules (bastions, fear and stress,
firearms, variant encumbrance) start off.

## 7. Configuration (all optional)

The engine needs no external files to play. If you want to wire in your own:

| Env var | Default | Purpose |
|---|---|---|
| `DND_CHAR_DIR` | `pcs/characters/` | your PC sheet/build sources |
| `DND_PLAYERS_DIR` | `pcs/players/` | per-player folders |
| `DND_LIBRARY_INDEX` / `DND_RULINGS` | `house_rules/…` | your own rules index / table rulings (optional) |
| `DND_RULES_SRC` | *(unset)* | a dir of your own stat-block text to merge into the bestiary |
| `DND_REDACT_NAMES` | *(unset)* | comma-separated real-world names to keep out of the chronicle |
| `DND_ENGINE_SEED` | *(unset)* | fix the dice seed for a fully reproducible session |
| `DND_CHAT_LOGS_DIR` | *(unset)* | a folder of Claude Code session logs for the optional player-lens scrub (`player_lens_scrub.py`) |
| `DND_LENS_REPORT_DIR` | `reports/` | where the weekly lens report is written |

That's it — clone, open in Claude Code, say what you want to play.
