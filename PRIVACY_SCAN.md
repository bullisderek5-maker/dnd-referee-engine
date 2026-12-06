# PRIVACY SCAN — publication gate

**Result (v2.0.0): PASS.** Zero occurrences of any private/personal/campaign string across every git-tracked file.

> This report is itself part of the published tree, so it deliberately **does not spell out** the private
> strings it checked for (doing so would re-introduce them). They are described by category. The exact
> term list — including the campaign deity's epithets and ids, the two placeholder devotee names, and the
> removed companion's content — lives in the private build log, not here.

> **Second (content-remnant) pass.** An independent review found that several *kept* data tables, though
> name-scrubbed, still carried a campaign's **content** (a campaign deity and its devotees, a removed druid
> companion's religion, that campaign's cast/regions/eras, plus ship and faction names). That content was
> removed: four voice/knowledge **seed** tables and four named-companion tables were deleted, and the
> deity, devotees, places, ships, factions and "primary campaign" special-casing were genericized out of
> the remaining tables, code and `contract/core.md`. The full scan below was re-run to zero afterward.

> **Third (identity-refactor) pass.** A deeper review found the engine still wove one campaign's *player
> character, companions and crew* into live code as load-bearing content. These were neutralized without
> removing any system: the default **PC identity** was standardized to the neutral id `pc` / display
> "the hero" across the chronicle, party, reactive, resonance and affinity modules (API values, defaults
> and roster included); the shipped **PC-builder sheets** were renamed to generic samples
> (`sample_a`/`sample_b`/`sample_c`) with the "DM/co-DM" author labels stripped; the hardcoded
> **companion/crew instances** (named companions, the crew roster, active-companion and alias defaults,
> standing orders) were emptied to generic or neutral defaults so a fresh install boots with no shipped
> cast; the sample name-generator pools were de-duplicated of those names; and the remaining
> docstrings, comments, labels, the generated monster-tier doc, and the content-split regex were
> genericized (a campaign-specific world key was renamed to the neutral `harbor_demo`). Published-WOTC terms
> (Avernus, Faerûn, Tasha's, "Eberron: Forge of the Artificer", the SRD "Wizards of the Coast"
> attribution) and ordinary ocean "tide/tides" vocabulary were deliberately kept. The affinity,
> companion-building, voice/onion and all other machinery is intact — only the campaign's *instances*
> were removed. The full scan below was re-run to zero across every git-tracked file afterward.

> **v2.0.0 pass (2026-12-06).** Everything new in v2 went through the same three passes: (1) **file selection**
> (only general machinery and default tables; no campaign profiles, players, seeds, sealed material or book layer),
> (2) a **content-remnant pass** (campaign premises, places, factions, arc names and character-specific lens labels
> rewritten as neutral examples or removed from tables; per-campaign aliases emptied; creature names checked against
> the bundled SRD), and (3) an **identity pass** (the two real players became the neutral roles `host` / `guest`;
> every personal path became an env var with no personal default; the owner's design notes became neutral
> comments). The scan below was then re-run over **every git-tracked file** (379) and found zero hits. It also
> caught a few leftovers in v1 data tables (two campaign arc ids and a faction id used as rest-event clocks, a
> campaign-specific patron, a few cast names in the generic name pools, a past one-shot's location label and the
> co-player's name in a sources list); those were genericized in v2.
>
> **v2 checks added:**
> - a **term list harvested automatically** from the private campaigns (every proper noun in their canon, cast,
>   crew, companion, party, quest and profile files that is not an English word or already in the v1 tree), plus a
>   curated list (owner, family, co-player, handles, e-mail, phone, drive and vault paths, every campaign id and name,
>   every named PC/companion/NPC/ship/place/faction/arc), matched case-insensitively with word boundaries
>   (case-sensitive for names that are also English words);
> - a **phrase check** (multi-word capitalized names that occur in the private campaign files but not in the SRD);
> - a **secret/credential sweep** (API-key, token and private-key patterns);
> - a **book-text guard**: no run of 12 consecutive words from any scanned rulebook (the DMG, Monster Manual and
>   adventure scans) appears in any tracked file. The only overlap is inside `data/tables/dmg/magic_items_srd521.json`,
>   whose header fields are CC-BY SRD 5.2.1 text (attributed in the file).
>
> **Allowed exceptions (by category):** the repository's own clone URL in `README.md` / `GETTING_STARTED.md`
> necessarily names the hosting account; published D&D terms (settings, deities, SRD creature and spell names);
> the CC-BY SRD data and its attribution.

- **Scope:** every `.py`, `.json`, `.md`, `.txt`, `.jsonl` file plus `.gitignore` / `LICENSE` /
  `requirements.txt` under `_publish_core/` (379 tracked files in v2; `__pycache__`, `.git`, and git-ignored
  runtime state excluded).
- **Method:** case-insensitive substring match for identifiers and paths; word-boundary match for terms
  that collide with ordinary English; a regex sweep for e-mail addresses.

---

## 1. Mandatory categories (the required gate) — ALL ZERO

| Category checked | Example of what it covers | Hits |
|---|---|---|
| Project owner — given name | the real first name | **0** |
| Project owner — surname | the real last name | **0** |
| Project owner — account handle | the owner's username/login | **0** |
| External drive name / mount path | the absolute `/<...>/<drive>/...` paths | **0** |
| Real e-mail addresses | any non-`example.com` address | **0** |
| Homebrew **characters** (named cast) | the player character + named companions | **0** |
| Homebrew **places / orgs** | named towns, keeps, waters, factions, deities | **0** |
| Homebrew **crew / NPC ids** | per-NPC lowercase ids and surnames | **0** |
| Homebrew **campaign / pack ids** | every real campaign's directory id | **0** |
| Campaign **deity** (name, epithets, ids) | the campaign religion the removed companion served | **0** |
| **Devotee / placeholder** names flagged in review | the two names the review named | **0** |
| **Places, ships, factions, eras** | named towns, waters, vessels, crews, ages | **0** |

Every private string from the source engine was either **removed** (whole files/dirs) or **replaced with a
neutral generic placeholder** (names → invented generic names; campaign ids → `demo_*`). The specific
tokens (10+ characters, 15+ places/orgs, 10+ crew ids, ~10 campaign ids, plus the owner's names and other
real-world names found in the engine's own narration-redaction list) were each verified to **0** hits.

## 2. Infrastructure / credentials — ALL ZERO

- No absolute external-drive paths remain. Every one was replaced with a repo-relative, env-configurable
  default (`DND_CHAR_DIR`, `DND_PLAYERS_DIR`, `DND_LIBRARY_INDEX`, `DND_RULINGS`, `DND_RULES_SRC`,
  `DND_MM_DIR`, `DND_GOOGLE_DIR`, `DND_REDACT_NAMES`).
- No private library folder names (the rules/personal/book directory structure) remain.
- No API keys, OAuth tokens, credentials, or cloud-account references. The real-name redaction list in
  `chronicle.py` was emptied and made configurable via `DND_REDACT_NAMES`.

## 3. Copyright hygiene (handled alongside privacy)

- The full 2024 Monster Manual bestiary (546 non-SRD stat blocks) and a book-imported custom-monster file
  were **removed**. The bundled bestiary is the **CC-BY SRD** set in `data/open5e/`; the engine rebuilds
  from it automatically.
- No copyrighted rulebook text ships. Optional external rule sources are opt-in via `DND_RULES_SRC`.

**Neutral placeholder names in example/scaffolding code.** Where the source engine had a hardcoded
reference party, the sanitized engine keeps a few neutral generic fantasy first names as placeholder
PC/companion ids in scaffolding and example narration. These are invented generic names that carry none
of the original campaign's content (no surnames, relationships, deity, or lore) and are not anyone's real
name — the review's directive explicitly allows "NEUTRAL generic placeholders" as the replacement for
removed content.

## 4. Legitimate NON-private residuals (explained, intentionally kept)

A handful of **public Dungeons & Dragons setting terms** (well-known published settings, a published
calendar month, and sourcebook citations on rules data) remain as generic flavor, design-style references,
and rules provenance. These are public game vocabulary — the kind any D&D engine references — and contain
**no personal, private, or homebrew-canon information.** They are noted here for transparency; a fully
setting-neutral pass could remove them later if desired, but doing so is outside the privacy mandate and
would risk damaging legitimate generic reference data.

## 5. Run check (functions standalone, without the private packs)

| Step | Result |
|---|---|
| `python3.11 -m py_compile` all 190 modules (v2) | **PASS** |
| `python3.11 -m unittest discover -s tests` (v2) | **PASS** — 115 tests |
| `campaign new <id> --template oneshot` / `--template dungeon` / `--template intrigue` | **PASS** — scaffolds the full world-file architecture |
| `campaign validate demo` | **PASS** — status `ready`, 0 errors, 0 warnings |
| `--seed 42 roll 1d20+5` | **PASS** — `9 (natural 4)`, reproducible |
| `init` → `new-encounter` → `add-combatant` → `initiative` → `roster` | **PASS** — combat loop runs |
| `monster Goblin` | **PASS** — `Goblin AC 15 HP 7 CR 1/4` (SRD) |
| `voice packs` | **PASS** — 37 lexicon packs load |
| v2: `dmg-status`, `phase3-status`, `--dm treasure hoard 1`, `--dm bestiary roll`, `--dm curious status`, `--dm director-report` | **PASS** — run on defaults with no campaign open |
| v2: `bestiary_director.validate('demo')` | **PASS** — the demo arc resolves to SRD creatures only |
| Build a **fresh companion** from a concept via `companion_build.build_sheet` | **PASS** — e.g. a L3 Ranger: AC 13, HP 25, from the SRD class tables |
| `campaign open demo --dice engine` | Runs activation + writes the report; the pre-game A–F board reports expected setup gaps (no imported party / optional rules library on a fresh install). |

The engine builds a **fresh world and fresh companions** standalone, with none of the source campaigns present.

## 6. Reproduce this scan

```bash
cd _publish_core
python3.11 - <<'PY'
import os, re, collections
# Put the specific owner names / drive name / homebrew roster you want to verify in TERMS.
# (Left empty here so this published file carries none of them.)
TERMS = []          # e.g. ["<firstname>", "<surname>", "<drive>", "<character>", ...]
em = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
hits = collections.Counter(); emails = set()
for dp, dirs, fs in os.walk("."):
    dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
    for fn in fs:
        if not fn.endswith((".py", ".json", ".md", ".txt", ".jsonl")): continue
        low = open(os.path.join(dp, fn), encoding="utf8", errors="ignore").read().lower()
        for t in TERMS:
            if t.lower() in low: hits[t] += low.count(t.lower())
        for m in em.findall(low):
            if "example.com" not in m: emails.add(m)
print("HITS:", dict(hits) or "ZERO")
print("EMAILS:", emails or "none")
PY
```

**Verdict: the output tree is free of private data and is safe to publish.**
