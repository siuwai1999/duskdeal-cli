# duskdeal-cli

An AI-friendly CLI for discovering discounted and near-expiry food across convenience stores in Taiwan.

## Architecture

```text
duskdeal-cli
├── adapters/               # One package per chain / region; talks to upstream APIs
│   ├── seven_eleven_tw/    # 7-ELEVEN Taiwan (i珍食)
│   │   ├── stock.py
│   │   └── catalog/        # Static catalogs loaded at runtime
│   │       ├── seven_eleven_stores.json
│   │       └── seven_eleven_products.json
│   └── family_mart_tw/     # FamilyMart Taiwan (友善食光)
│       └── stock.py        # ✅ 完成
├── catalog/                # Static reference data: product and store catalogs
│   ├── products.py         # ✅ 完成
│   └── stores.py           # ✅ 完成
├── cli/                    # Subcommands
│   ├── nearby.py           # ✅ 完成
│   ├── search.py           # ✅ 完成
│   └── store.py            # ✅ 完成
└── output/                 # Machine-readable output formatting
    └── json.py             # ✅ 完成
```

## Completed Features ✅

### 1. CLI Core System ✅
- **Entry point** (`cli/main.py`): Fully functional argument parser
- **JSON output system** (`output/json.py`): Both success and error responses emit JSON

### 2. FamilyMart Taiwan Adapter ✅
- **Live stock queries** (`adapters/family_mart_tw/stock.py`): Full implementation
- Fetches near-expiry stock from `https://stamp.family.com.tw/api/maps/MapProductInfo`
- Returns normalized store data with products sorted by discount rate (70%)
- Network timeout handling with 20-second default
- Proper error handling with `FamilyMartError` exception

### 3. 7-ELEVEN Taiwan Adapter ✅
- **Static catalog fallback**: Loads from GitHub Pages JSON
- **Store normalization**: Handles different field names (`serial`, `lat`, `lng`, `addr`)
- **Location filtering**: Haversine distance calculation for nearby stores (5km range)
- Falls back to static data when live API requires browser verification
- Uses 70% discount rate

### 4. Nearby Command ✅
- `duskdeal nearby --lat LAT --lng LNG [--chain CHAIN]`
- Supported chains: `seven-eleven-tw`, `family-mart-tw`, `all` (default: all)
- Returns stores sorted by distance
- Includes warnings when 7-ELEVEN uses static catalog

### 5. Store Command ✅
- `duskdeal store <chain> <store_id> [--lat LAT] [--lng LNG]`
- Supported chains: `seven-eleven-tw`, `family-mart-tw`
- Matches store by ID from cached data
- Returns store info with full product categories and stock

### 6. Search Command ✅
- `duskdeal search <keyword> [--chain CHAIN] [--lat LAT] [--lng LNG]`
- Keyword search across store names and addresses
- Supported chains: `seven-eleven-tw`, `family-mart-tw`, `all` (default: all)
- Returns matching stores sorted by distance

### 7. Catalog System ✅
- **Store catalog** (`catalog/stores.py`): Searchable store index with distance calculation
- **Product catalog** (`catalog/products.py`): Product lookup and categorization

## Installation

```bash
cd ~/SiuWai
git clone https://github.com/siuwai1999/duskdeal-cli.git
cd duskdeal-cli
.venv/bin/pip install -e ".[dev]"
```

## Usage

```bash
# Activate virtual environment
source .venv/bin/activate

# Find nearby discounted items (both chains)
duskdeal nearby --lat 25.033 --lng 121.565

# Find nearby items with specific chain
duskdeal nearby --lat 25.033 --lng 121.565 --chain seven-eleven-tw
duskdeal nearby --lat 25.033 --lng 121.565 --chain family-mart-tw

# Get stock at a specific store
duskdeal store seven-eleven-tw 280121 --lat 25.033 --lng 121.565
duskdeal store family-mart-tw 019399 --lat 25.033 --lng 121.565

# Search by keyword
duskdeal search "松" --chain all
duskdeal search "飯糰" --chain family-mart-tw
```

## Output Format

All commands emit JSON with `schema_version: 1`:

```json
{
    "schema_version": 1,
    "command": "nearby",
    "query": {"lat": 25.033, "lng": 121.565, "chain": "all"},
    "stores": [...],
    "warnings": [...]
}
```

## Development

```bash
# Run tests
pytest -v

# Test count: 5 tests passing
# - cli/test_cli.py: 2 tests (parser + error handling)
# - test_family_mart_stock.py: 3 tests (nearby, store, error cases)
```

## API Notes

### FamilyMart Taiwan (友善食光)
- Endpoint: `POST https://stamp.family.com.tw/api/maps/MapProductInfo`
- No authentication required
- Fixed `ProjectCode: "202106302"`
- Stock syncs every ~30 minutes
- Items are automatically 70% off

### 7-ELEVEN Taiwan (i珍食)
- API: OPENPOINT LoveFood
- Live API requires Cloudflare Workers Turnstile verification (not available in CLI)
- Falls back to static catalog from Friendly-Cat project
- Static catalog contains 7,426 stores + products
- Uses 70% discount rate

## Technical Notes

### Live vs Static API Mode
- **FamilyMart**: Uses live API endpoints - no authentication required
- **7-ELEVEN**: Falls back to static catalog because live API requires browser verification via Cloudflare Workers Turnstile

### Discount Rates
- Both chains apply 70% discount to near-expiry items

## Roadmap

1. [x] Implement 7-ELEVEN Taiwan adapter (static catalog fallback)
2. [x] Implement store catalog for keyword search
3. [x] Implement product catalog with categories
4. [x] Complete `search` command
5. [ ] Add support for other chains (_OK, 統一超商, etc.)