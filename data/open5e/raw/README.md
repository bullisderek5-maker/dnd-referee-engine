# Open5e SRD monster data (raw)

- `open5e_v1_monsters_wotc-srd.json`: Open5e API v1, `/v1/monsters/?document__slug=wotc-srd` (SRD 5.1 monsters, 322 records). This is what `open5e_import.py` converts.
- `open5e_v2_creatures_srd-2024.json`: Open5e API v2, `/v2/creatures/?document__key=srd-2024` (SRD 5.2, 331 records). Kept raw for reference only; the engine already parses SRD 5.2.1 from the rules repo, so it is not converted.

Licence: Creative Commons Attribution 4.0 International (CC-BY-4.0).
Attribution: "System Reference Document 5.1 / 5.2, (c) Wizards of the Coast LLC, licensed under CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/legalcode)", served by Open5e (https://open5e.com, https://api.open5e.com).
Retrieved: 2026-11-01.

Convert: `python3.11 open5e_import.py` writes `../monsters_open5e_converted.json` (keyed by name, source "open5e-srd"). `monsters.py` merges only names not already in the 2024 data.
