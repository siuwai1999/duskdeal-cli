# duskdeal-cli

An AI-friendly CLI for discovering discounted and near-expiry food across convenience stores.

## Architecture

```text
duskdeal-cli
├── adapters/               # One package per chain / region; talks to upstream APIs
│   ├── seven_eleven_tw/    # 7-ELEVEN Taiwan (i珍食)
│   │   ├── stock.py
│   │   └── auth.py
│   └── family_mart_tw/     # FamilyMart Taiwan (友善食光)
│       └── stock.py
├── catalog/                # Static reference data: product and store catalogs
│   ├── products.py
│   └── stores.py
├── cli/                    # Subcommands
│   ├── nearby.py
│   ├── search.py
│   └── store.py
└── output/                 # Machine-readable output formatting
    └── json.py
```

## Usage

```bash
# Near-expiry stock near a location (FamilyMart Taiwan is implemented;
# 7-ELEVEN Taiwan is not yet, and `--chain all` says so in `warnings`)
duskdeal nearby --lat 22.62477 --lng 120.28468 --chain family-mart-tw

# One specific FamilyMart store (coordinates near the store are required,
# because the upstream API only queries by location)
duskdeal store family-mart-tw 007122 --lat 22.62477 --lng 120.28468
```

All commands emit one JSON object on stdout with a `schema_version`;
errors are JSON on stderr with a non-zero exit code.

## Design notes

- Adapters return normalized data; chain-specific API shapes never leak into the CLI layer.
- Output is JSON-first so AI agents and scripts can consume it without scraping text.
- Catalog data (prices, images, store lists) is refreshed separately from live stock queries.
