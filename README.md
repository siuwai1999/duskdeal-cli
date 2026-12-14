# duskdeal-cli

An AI-friendly CLI for discovering discounted and near-expiry food across
convenience stores in Taiwan. Every command emits a single JSON object
(`schema_version: 1`) to stdout; errors go to stderr as JSON with a non-zero
exit code. (`--help`/`--version` print plain text.)

## Features

- **Agent-friendly output:** one JSON object per command, compact fields by
  default, and exit codes that distinguish "upstream down" from "no stock".
- **Three chains:** 7-ELEVEN i珍食 (`seven-eleven-tw`), FamilyMart 友善食光
  (`family-mart-tw`), and PX Mart 全聯惜食地圖 (`pxmart-tw`) — see
  [Adapters](#adapters).
- **Works out of the box:** FamilyMart is direct, and 7-ELEVEN and PX Mart work
  via bundled data-proxy worker defaults — no credentials needed for a first
  run.
- **Shared cache, live stock:** slow-changing lookups (store directories, price
  indexes, geocoding) are cached on disk; stock quantities are never cached.
- **Local credentials optional:** generate your own 7-ELEVEN member token or
  log in to PX Mart locally if you prefer not to use the bundled proxy.

## Installation

```bash
uv tool install git+https://github.com/siuwai1999/duskdeal-cli
# pipx works too: pipx install git+https://github.com/siuwai1999/duskdeal-cli
```

The base install only needs `requests`; generating credentials locally
(7-ELEVEN member-token generation, PX Mart interactive login) additionally
needs the optional extras:

```bash
uv tool install "duskdeal-cli[seven-eleven,pxmart] @ git+https://github.com/siuwai1999/duskdeal-cli"
```

No credentials are needed for a first run: FamilyMart is direct, and
7-ELEVEN and PX Mart work out of the box via bundled data-proxy worker
defaults (worker URLs and the shared proxy key are bundled in the CLI; env
vars override them, and setting a proxy env var to `""` disables that proxy
for login-only use) — see [Auth modes & proxy env](#auth-modes--proxy-env)
and [the 7-ELEVEN adapter](adapters/seven_eleven_tw/README.md#authentication).

## Quick start

```bash
duskdeal --version
duskdeal doctor            # offline self-check; add --live to probe upstreams

duskdeal nearby --address "臺北市信義區信義路五段7號" --limit 5
duskdeal nearby --lat 25.033 --lng 121.565 --chain seven-eleven-tw
duskdeal store seven-eleven-tw 280121 --lat 25.033 --lng 121.565
duskdeal search "信義"
```

## Usage

### Commands

| Command | What it does |
|---|---|
| `nearby` | Discounted stock near `--lat/--lng` or `--address` (geocoded online) |
| `store <chain> <store_id>` | Stock at one store (item-level detail) |
| `search "<keyword>"` | Stores by name/address keyword, nationwide directory |
| `doctor [--live]` | Install health check |
| `setup [--chain <id>] import/login/show` | Credential import & status, dispatched by `--chain` (default `seven-eleven-tw` keeps its historical `import`/`login`/`show`; `pxmart-tw` supports `login`) — see [adapter docs](adapters/seven_eleven_tw/README.md#your-own-credentials-optional) |

Common flags: `--chain seven-eleven-tw|family-mart-tw|pxmart-tw|all` and
`--limit N` on `nearby`/`search` (`--chain` defaults to `all`; `--limit`
defaults to 5 for `nearby` and 10 for `search`, with `--no-limit` for all
stores; `store` takes the chain and store id positionally). `--no-cache`
always queries live. `--limit 0` returns empty without querying upstream.

**Compact output** is the default (strips `picture_url` + coordinates):

| Flags | Result |
|---|---|
| *(none)* | Pictures and coordinates stripped |
| `--pictures` | Pictures kept; coordinates still stripped |
| `--coordinates` | Coordinates kept; pictures still stripped |
| `--coordinates --pictures` | Full output restored |
| `--no-pictures` | Pictures always stripped |

At the output layer all commands NFKC-normalize addresses to half-width and
round coordinates to 5 decimal places (`distance_m` is left untouched at this
layer: adapters derive it by haversine, rounded to 0.1 m, though 7-ELEVEN may
pass through the upstream `Distance` value on some paths).

Envelopes differ by design: `nearby`/`search` return a `stores` array, while
`store` returns a singular `store` object plus a `query` echo (chain/store_id
and the effective reference coordinates, including the geocoded point with
`--address`).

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

**Failure semantics** (`nearby`/`search`/`store`): if every selected chain
fails upstream, the command emits one `upstream_error` JSON on stderr and
exits 2 (no success JSON on stdout), so scripts can tell "upstream down" from
"no stock". Partial failures exit 0 with per-chain `warnings`.

## Auth modes & proxy env

Each adapter declares how it gets data via `MODE_HANDLERS`; the resolver
(`adapters/base.py`) tries modes in fixed order **`direct > login > proxy`**
and falls back to the next mode only on missing/expired auth
(`AuthMissingError` / `AuthExpiredError`) — other errors keep the usual
error/warning behavior and do not fall through.

FamilyMart is direct only; 7-ELEVEN and PX Mart are login → proxy, with
bundled proxy defaults (both worker URLs and the shared proxy key) so a fresh
download works via proxy out of the box — for download-and-go users with no
local credentials login is unavailable, so proxy is the effective path; users
with local credentials get login first, with proxy only as auth fallback.
Login mode is retained for users who opt out
of the third-party relay (set the relevant proxy env var to `""`).

> [!NOTE]
> Credentials/tokens never travel through the worker: the worker injects its
> own server-side credentials and returns upstream JSON unchanged.

### Proxy env vars

`DUSKDEAL_PROXY_KEY` is the shared worker caller key, sent as
`X-Duskdeal-Proxy-Key` by `adapters/proxy_client.py`. A bundled default key
ships in the CLI — a public client key; abuse control is the worker rate
limiter, and rotation requires a CLI release — so proxy mode works out of the
box. Without the env var, a private `proxy.env` file auto-loads first
(`~/.config/duskdeal/proxy.env`, `$DUSKDEAL_PROXY_KEY_FILE`, or `./proxy.env`).
Set `DUSKDEAL_PROXY_KEY` to override both; set it to `""` to send no key
header (opt out). A `401` from the worker surfaces as an error naming this
variable (not an empty result).

| Env var | Bundled default | Override / disable |
|---|---|---|
| `DUSKDEAL_PROXY_KEY` | Default key ships in the CLI (see above) | Set it to override both the bundled key and `proxy.env`; `""` sends no key header (opt out) |
| `DUSKDEAL_711_PROXY_URL` | `https://duskdeal-711-proxy.siuwai.workers.dev` (7-ELEVEN worker base URL) | Set this env var (or the mall.env setting) to override; `""` disables proxy mode (login becomes the only mode — for users who opt out of the relay) |
| `DUSKDEAL_PXMART_PROXY_URL` | `https://duskdeal-pxmart-proxy.siuwai.workers.dev` (PX Mart worker base URL, origin) | Set it to override; `""` disables proxy mode (login-only). The CLI appends `/proxy/pxmart/store` |

Worker deployment, secrets (`MALL_KEY`/`MID`/`GID`, `PXMART_TOKEN`,
`PROXY_KEY`) and rotation steps are in the per-adapter worker READMEs:
[`workers/711-proxy/README.md`](workers/711-proxy/README.md) (7-ELEVEN) and
[`workers/pxmart-proxy/README.md`](workers/pxmart-proxy/README.md) (PX Mart).

> [!IMPORTANT]
> **Breaking change in 0.4.0:** the worker's former `POST /token` route is
> retired (404) with no dual-track — worker and CLI must be upgraded together.
> An old CLI without local 7-ELEVEN credentials can no longer query 7-ELEVEN
> after the worker upgrade. Related intended changes: `duskdeal doctor` now
> reports per-adapter `credentials:<chain>` checks (currently
> `credentials:seven-eleven-tw`, the only adapter with a `credential_status()`
> hook), and `duskdeal setup show` no longer reports `credentials.token_broker`.

## Adapters

Each chain lives in its own folder under `adapters/`; chain-specific details
(auth, discounts, prices, caches, API notes) are documented there:

| Chain | ID | Docs |
|---|---|---|
| 7-ELEVEN i珍食 | `seven-eleven-tw` | [adapters/seven_eleven_tw/](adapters/seven_eleven_tw/README.md) |
| FamilyMart 友善食光 | `family-mart-tw` | [adapters/family_mart_tw/](adapters/family_mart_tw/README.md) |
| PX Mart 全聯惜食地圖 | `pxmart-tw` | [adapters/pxmart_tw/](adapters/pxmart_tw/README.md) |
| Adapter contract & adding a chain | — | [adapters/README.md](adapters/README.md) |

## Use with an AI agent

[`SKILL.md`](SKILL.md) teaches agents the command/output semantics `--help`
cannot show (when to use `nearby` vs `store`, token-saving `--limit`/`--compact`
usage, discount windows). Copy it into your agent's skills directory as the
`duskdeal` skill, or point the agent at the file:

```bash
mkdir -p ~/.claude/skills/duskdeal && cp SKILL.md ~/.claude/skills/duskdeal/
mkdir -p ~/.codex/skills/duskdeal && cp SKILL.md ~/.codex/skills/duskdeal/
mkdir -p ~/.config/opencode/skills/duskdeal && cp SKILL.md ~/.config/opencode/skills/duskdeal/
```

## Cache

Slow-changing lookups (store directories, price indexes, geocoding) are
cached on disk under `~/.cache/duskdeal/` (override with `DUSKDEAL_CACHE_DIR`;
`$XDG_CACHE_HOME` is honoured); `duskdeal doctor` reports its status. Stock
quantities are never cached — always live. Per-chain TTLs are in each
adapter's README; `--no-cache` / `DUSKDEAL_NO_CACHE=1` bypasses for one run.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q   # no network, no credentials needed
```

Requires Python ≥ 3.11. Use one venv per environment (host vs container);
never share a `.venv` across a bind mount.

> [!WARNING]
> If `python3 -m venv` fails with an ensurepip error (common on
> Debian/Ubuntu), install `python3-venv` first, or create the venv with
> `--without-pip` and bootstrap pip via `get-pip.py`.

See also: maintainer data-proxy worker self-hosting (the former token broker
is retired in 0.4.0) in [`workers/711-proxy/README.md`](workers/711-proxy/README.md)
and [`workers/pxmart-proxy/README.md`](workers/pxmart-proxy/README.md).
