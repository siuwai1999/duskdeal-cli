# duskdeal-cli

An AI-friendly CLI for discovering discounted and near-expiry food across
convenience stores in Taiwan. Every command emits a single JSON object
(`schema_version: 1`) to stdout; errors go to stderr as JSON with a
non-zero exit code. (`--help`/`--version` print plain text.)

## Install

```bash
uv tool install git+https://github.com/siuwai1999/duskdeal-cli
# pipx works too: pipx install git+https://github.com/siuwai1999/duskdeal-cli
```

No credentials needed — 7-ELEVEN tokens come from a maintainer-hosted
broker by default (see
[the 7-ELEVEN adapter](adapters/seven_eleven_tw/README.md#authentication)).
The base install only needs `requests`; generating tokens from your own
local 7-ELEVEN credentials additionally needs the optional extra:

```bash
uv tool install "duskdeal-cli[seven-eleven] @ git+https://github.com/siuwai1999/duskdeal-cli"
```

## Quick start

```bash
duskdeal --version
duskdeal doctor            # offline self-check; add --live to probe upstreams

duskdeal nearby --address "臺北市信義區信義路五段7號" --limit 5
duskdeal nearby --lat 25.033 --lng 121.565 --chain seven-eleven-tw
duskdeal store seven-eleven-tw 280121 --lat 25.033 --lng 121.565
duskdeal search "信義"
```

## Commands

| Command | What it does |
|---|---|
| `nearby` | Discounted stock near `--lat/--lng` or `--address` (geocoded online) |
| `store <chain> <store_id>` | Stock at one store (item-level detail) |
| `search "<keyword>"` | Stores by name/address keyword, nationwide directory |
| `doctor [--live]` | Install health check |
| `setup import/login/show` | 7-ELEVEN credential import & status — see [adapter docs](adapters/seven_eleven_tw/README.md#your-own-credentials-optional) |

Common flags: `--chain seven-eleven-tw|family-mart-tw|all` and `--limit N`
on `nearby`/`search` (`--chain` defaults to `all`; `--limit` defaults to
5 for `nearby` and 10 for `search`, with `--no-limit` for all stores;
`store` takes the chain and store id positionally). Output is compact
by default (strips `picture_url` + coordinates): `--pictures` keeps
only pictures (coordinates still stripped), `--coordinates` keeps
only coordinates (pictures still stripped), `--coordinates
--pictures` restores full output, and `--no-pictures` always strips
pictures. `--no-cache`
always queries live. Envelopes differ by design: `nearby`/`search`
return a `stores` array, `store` a singular `store` object plus a
`query` echo (chain/store_id/effective reference coordinates,
including the geocoded point with `--address`). At the output layer
all commands NFKC-normalize addresses to half-width and round
coordinates to 5 decimal places (`distance_m` is computed upstream
at full precision).

Output example:

```json
{
  "schema_version": 1,
  "command": "nearby",
  "query": {"lat": 25.033, "lng": 121.565, "chain": "all"},
  "stores": [ { "chain": "...", "store_id": "...", "total_qty": 0,
                "categories": [], "stock_source": "live" } ],
  "warnings": []
}
```

Failure semantics (`nearby`/`search`/`store`): if every selected chain
fails upstream, the command emits one `upstream_error` JSON on stderr
and exits 2 (no success JSON on
stdout), so scripts can tell "upstream down" from "no stock". Partial
failures exit 0 with per-chain `warnings`. `--limit 0` returns empty
without querying upstream.

## Adapters

Each chain lives in its own folder under `adapters/`; chain-specific
details (auth, discounts, prices, caches, API notes) are documented there:

| Chain | ID | Docs |
|---|---|---|
| 7-ELEVEN i珍食 | `seven-eleven-tw` | [adapters/seven_eleven_tw/](adapters/seven_eleven_tw/README.md) |
| FamilyMart 友善食光 | `family-mart-tw` | [adapters/family_mart_tw/](adapters/family_mart_tw/README.md) |
| PX Mart 全聯惜食地圖 | `pxmart-tw` | [adapters/pxmart_tw/](adapters/pxmart_tw/README.md) |
| Adapter contract & adding a chain | — | [adapters/README.md](adapters/README.md) |

## Use with an AI agent

[`SKILL.md`](SKILL.md) teaches agents the command/output semantics
`--help` cannot show (when to use `nearby` vs `store`, token-saving
`--limit`/`--compact` usage, discount windows). Copy it into your agent's
skills directory as the `duskdeal` skill, or point the agent at the file:

```bash
mkdir -p ~/.claude/skills/duskdeal && cp SKILL.md ~/.claude/skills/duskdeal/
mkdir -p ~/.codex/skills/duskdeal && cp SKILL.md ~/.codex/skills/duskdeal/
mkdir -p ~/.config/opencode/skills/duskdeal && cp SKILL.md ~/.config/opencode/skills/duskdeal/
```

## Cache

Slow-changing lookups (store directories, price indexes, geocoding) are
cached on disk under `~/.cache/duskdeal/` (override with
`DUSKDEAL_CACHE_DIR`; `$XDG_CACHE_HOME` is honoured); `duskdeal doctor`
reports its status. Stock quantities are never cached — always live.
Per-chain TTLs are in each adapter's README; `--no-cache` /
`DUSKDEAL_NO_CACHE=1` bypasses for one run.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q   # no network, no credentials needed
```

Use one venv per environment (host vs container); never share a `.venv`
across a bind mount. Requires Python ≥ 3.11. If `python3 -m venv` fails
with an ensurepip error (common on Debian/Ubuntu), install `python3-venv`
first, or create the venv with `--without-pip` and bootstrap pip via
`get-pip.py`.

See also: maintainer token-broker self-hosting in
[`worker/README.md`](worker/README.md).
