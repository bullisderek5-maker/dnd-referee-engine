# data/players/ — player lens profiles (optional, DM-only)

The Curious Director learns how each player likes to play (their "lens") and uses it to keep the game varied.
Nothing here is required: with this folder empty the director runs on its defaults and nothing is attributed
to a named player. All files are created and written by the engine; they are git-ignored on purpose because
they describe real people.

## Files

| File | Written by | What it holds |
|---|---|---|
| `roster.json` | you (optional) | the players, how to recognise each one's voice, and nicknames for characters |
| `<player>.json` | `player_lens_scrub.py` | weekly buckets, the derived lens, and evidence *pointers* (log file + line, never quotes) |
| `attribution_corrections.json` | you (optional) | `{"corrections": [{"f", "l", "seg", "who"}], "phrases": {}}` to fix a mis-attributed turn |
| `scrub_state.json`, `_cache/kit_mentions.json` | `player_lens_scrub.py` | incremental read state and per-campaign ability mentions |

## roster.json shape

Two roles are built in: `host` (whose computer and terminal it is) and `guest` (a second player who shares it).

```json
{
  "schema": 1,
  "players": {
    "host":  {"name": "Host",  "cues_self": ["^\\s*host\\s*[:\\-]", "\\bthis is host\\b"]},
    "guest": {"name": "Guest", "cues_self": ["^\\s*guest\\s*[:\\-]", "\\bguest'?s turn\\b"]}
  },
  "aliases": {"<campaign id>": {"<spoken spelling>": "<character id>"}},
  "campaign_words": {"<campaign id>": ["words that mark a turn as belonging to that campaign"]},
  "thresholds": {"segment_min_conf": 0.7, "turn_min_conf": 0.6, "style_min_logodds": 2.5, "mixed_min_share": 0.2}
}
```

Replace the cue patterns with each player's real name *in your local copy only*. Character ownership comes from
each campaign's `party.json` (`owner: host|guest`).

## The weekly scrub

`player_lens_scrub.py` reads a folder of Claude Code session logs. Point it at yours:

```bash
export DND_CHAT_LOGS_DIR=/path/to/your/claude/session/logs     # or: --logs DIR
export DND_LENS_REPORT_DIR=/path/for/weekly/reports            # optional; default reports/
python3.11 player_lens_scrub.py --force --dry-run
```

With `DND_CHAT_LOGS_DIR` unset it reads nothing. It never sends anything anywhere.
