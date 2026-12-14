# Three-Mode Architecture Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 以通用 mode resolver 取代三家寫死的取資料方式，導入 direct > login > proxy 三模式，讓新增 adapter 不需修改 `cli/`、`catalog/` 通用底層。

**Architecture:** `adapters/base.py` 新增模式契約與 resolver：各 stock 模組以 `MODE_HANDLERS` 宣告模式與操作函式，`Adapter.nearby/store_detail/search_with_warnings` 依序試行、僅在無憑證／鑑權失效時回退。全家＝direct；全聯＝login＋worker JSON 資料代理；711＝login（本機憑證）＋資料代理（token 不離開 worker，`/token` 退場）。Worker 在 `worker/` 新增白名單資料代理路由。

**Tech Stack:** Python ≥3.11（`requests`、可選 `cryptography`）、Cloudflare Workers（原生 JS、Wrangler）、pytest、node:test。

**Spec:** docs/superpowers/specs/2026-12-14-three-mode-architecture-design.md

## Global Constraints

- 模式優先序固定：`direct > login > proxy`；僅 `AuthMissingError`／`AuthExpiredError` 觸發回退，其他錯誤維持現行錯誤與 warnings 行為。
- token／憑證永不經 worker 回傳；worker 只回上游原始 JSON；任何 log 不得含 token／`mid_v`。
- Worker 呼叫者鑑權：CLI 以 env `DUSKDEAL_PROXY_KEY` 送 `X-Duskdeal-Proxy-Key` 標頭，worker secret `PROXY_KEY` 有設定時強制驗證（401）、未設定放行；共用一枚 key，不分 chain。
- 711 proxy 白名單僅三端點：`GetNearbyStoreList`、`GetStoreDetail`、`GetStoreByAddress`；不接受 client 傳入 token 參數。
- 現行 `POST /token` 直接退場、不雙軌；worker 與 CLI 同步升級。
- 既有公開介面保留：`nearby_stock`／`store_stock` 簽名、CLI JSON envelope 與 exit codes、0600 憑證檔案慣例、711 `setup import/login/show` 行為。
- `cli/nearby.py`、`cli/search.py`、`cli/store.py`、`catalog/*`、`output/*`、`adapters/registry.py` 查詢路由零改動（僅 doctor/setup 泛化）。

## Review Focus

- Proxy key 失效（worker 回 401）：CLI 應回明確錯誤指出 `DUSKDEAL_PROXY_KEY`，不回空結果、不無限回退。(Task 3/5 測試)
- Login token 在 two-stage nearby 的 enrich 階段失效：回退只發生在資料取得階段，不對每家店重複呼叫 proxy。(Task 1/4 測試)
- 無 `MODE_HANDLERS` 的 legacy／假 adapter（測試替身與未來 adapter）：視為單一 direct，registry／doctor 不因此崩潰。(Task 1/6 測試)
- Proxy 回非 JSON／上游 5xx：與 login 相同的 `AdapterError` 錯誤封裝，停止不再試其他模式。(Task 3 測試)
- 全聯 proxy payload 的 `goodsStock=null`：維持 unknown-stock 語意（`total_qty=None`，不是 0），與 login 模式一致。(Task 3 測試)

---

### Task 1: base 模式契約與 resolver

**Files:**
- Modify: `adapters/base.py`
- Test: `tests/test_mode_resolver.py`（新建）；`tests/test_adapter_registry.py` 應全數通過（legacy 相容）

**Interfaces:**
- Consumes: 既有 `Adapter`、`adapter_from_module(stock)`、`_accepts()` 簽名過濾、`AdapterError`、`SearchResults`。
- Produces（後續任務一律使用這些名稱）:
  - `Mode(StrEnum)`：`DIRECT="direct"`、`LOGIN="login"`、`PROXY="proxy"`；`MODE_ORDER=(Mode.DIRECT, Mode.LOGIN, Mode.PROXY)`
  - `AuthMissingError(AdapterError)`、`AuthExpiredError(AdapterError)`
  - stock 模組宣告：`MODE_HANDLERS: dict[str, dict[str, Callable|None]]`，外層 key 為 mode 值，內層 key 為 `"nearby"`／`"store"`／`"search"`，函式簽名與現行 `nearby_stock(latitude, longitude, limit=None, enrich=True)`、`store_stock(store_id, latitude, longitude)`、`search_stores(keyword, ...)` 相同
  - stock 模組可選 hooks：`has_login_credentials() -> bool`、`proxy_available() -> bool`、`credential_status() -> dict | None`
  - `Adapter.modes: tuple[Mode, ...]`、`Adapter.mode_available(mode) -> bool`（direct 宣告即真；login 需宣告且 `has_login_credentials()` 真，無 hook 時視為真；proxy 需宣告且 `proxy_available()` 真，無 hook 時視為真）
  - 無 `MODE_HANDLERS` 時，以既有 `nearby_stock`／`store_stock`／`search_stores` 組成單一 direct handler（legacy 相容）

- [ ] **Step 1: 寫失敗測試**（fake stock module：三模式 handler 各記錄呼叫順序；斷言 (a) direct 優先 (b) direct 未宣告＋login 無憑證→proxy (c) login handler 拋 `AuthExpiredError`→proxy 被呼叫且結果回傳 (d) handler 拋一般 `AdapterError`→不試 proxy (e) legacy 無 `MODE_HANDLERS`→直接呼叫 `nearby_stock`)

```python
def test_login_auth_expired_falls_back_to_proxy(fake_module):
    result = make_adapter(fake_module).nearby(25.0, 121.5)
    assert fake_module.calls == ["login", "proxy"]
    assert result.stores[0]["store_id"] == "P1"
```

- [ ] **Step 2: 執行確認失敗**：`pytest tests/test_mode_resolver.py -q` → FAIL（無 `Mode`／`AuthExpiredError`）
- [ ] **Step 3: 實作契約與 resolver**：在 `base.py` 新增型別與宣告解析；`adapter_from_module` 正規化 `MODE_HANDLERS`（字串 key 轉 `Mode`、缺失操作以 legacy hook 補 direct）；重構 `Adapter.nearby()`、`store_detail()`、`search_with_warnings()` 為「先依 `MODE_ORDER` 選可用模式執行既有主體」——`store_detail` 的 catalog 座標解析與 `MissingCoordinatesError` 行為、`search_with_warnings` 無 search handler 時的 nearby 過濾 fallback 都改用所選模式的 handler，其餘 warnings／enrich 結構不變。模式全數鑑權失敗時拋最後一個 `AuthExpiredError`（皆缺憑證時拋 `AuthMissingError`）。
- [ ] **Step 4: 執行確認通過**：`pytest tests/test_mode_resolver.py tests/test_adapter_registry.py -q` → PASS
- [ ] **Step 5: Commit**：`git add adapters/base.py tests/test_mode_resolver.py && git commit -m "feat(adapters): add mode contract and resolver with legacy direct fallback"`

### Task 2: 全家宣告 direct-only

**Files:**
- Modify: `adapters/family_mart_tw/stock.py`
- Test: `tests/test_family_mart_stock.py`（既有，應全數通過）

**Interfaces:**
- Consumes: Task 1 的 `MODE_HANDLERS` 契約。
- Produces: `MODE_HANDLERS = {"direct": {"nearby": nearby_stock, "store": store_stock, "search": None}}`（search 維持既有 nearby 過濾 fallback）；`nearby_stock`／`store_stock` 公開簽名不變。

- [ ] **Step 1: 寫失敗測試**：新增一則斷言 registry 取到的 adapter `modes == (Mode.DIRECT,)` 且 `mode_available(Mode.LOGIN) is False`。
- [ ] **Step 2: 執行確認失敗**：`pytest tests/test_family_mart_stock.py -q -k mode` → FAIL
- [ ] **Step 3: 實作**：在 `stock.py` 末段以既有公開函式組 `MODE_HANDLERS`，不搬移任何邏輯。
- [ ] **Step 4: 執行確認通過**：`pytest tests/test_family_mart_stock.py -q` → PASS
- [ ] **Step 5: Commit**：`git add adapters/family_mart_tw/stock.py tests/test_family_mart_stock.py && git commit -m "feat(family-mart-tw): declare direct-only mode"`

### Task 3: 全聯 login/proxy handler 與鑑權分類

**Files:**
- Modify: `adapters/pxmart_tw/stock.py`、`adapters/proxy_client.py`（新建：泛用 proxy 傳輸，無品牌知識）
- Test: `tests/test_pxmart_stock.py`（擴充）

**Interfaces:**
- Consumes: Task 1 契約；既有 `_normalize_store`、envelope `code==0` 檢查、`_resolve_token` 來源（env `DUSKDEAL_PXMART_TOKEN`／token 檔）。`proxy_client` 提供 `proxy_headers() -> dict`（env `DUSKDEAL_PROXY_KEY` 有值時含 `X-Duskdeal-Proxy-Key`）、`proxy_get_json(url, timeout=20, session=None) -> dict` 與 `proxy_post_json(url, body, params=None, timeout=20, session=None) -> dict`（非 2xx／非 JSON 拋 `AdapterError`，401 訊息須提及 `DUSKDEAL_PROXY_KEY`）。
- Produces:
  - `has_login_credentials() -> bool`：`_find_token()`（新，將 `_resolve_token` 拆為「找／找不到回 None」與「找不到拋錯」兩層）有值即真
  - `proxy_available() -> bool`：env `DUSKDEAL_PXMART_PROXY_URL` 或模組常數 `PX_MART_PROXY_URL`（部署時由 owner 填入私人 worker 網址）有值即真
  - `_fetch_stores_login() -> dict`、`_fetch_stores_proxy() -> dict`，共用既有 payload 驗證＋正規化；`MODE_HANDLERS` 宣告 login／proxy，`nearby_stock`／`store_stock`／`search_stores` 公開簽名不變（login 行為）
  - 雙重繼承錯誤：`PxMartAuthMissing(PxMartError, AuthMissingError)`、`PxMartAuthExpired(PxMartError, AuthExpiredError)`；鑑權分類常數 `_AUTH_EXPIRED_MARKERS=("查無會員", "重新登入")`，HTTP 401/403 或上游訊息含任一 marker 判 expired，其餘 `code!=0` 維持 `PxMartError`

- [ ] **Step 1: 寫失敗測試**：(a) proxy handler 與 login handler 對同一 payload 產出相同正規化結果（`goodsStock=null` 仍 `total_qty is None`）(b) login 回 401 建構的 expired 錯誤經 Adapter 時改走 proxy（mock 斷言 worker URL 被呼叫）(c) 非鑑權上游錯誤不呼叫 proxy (d) worker 回 401 時錯誤訊息含 `DUSKDEAL_PROXY_KEY`
- [ ] **Step 2: 執行確認失敗**：`pytest tests/test_pxmart_stock.py -q` → 新測試 FAIL
- [ ] **Step 3: 實作**：新建 `adapters/proxy_client.py` 泛用傳輸；`stock.py` 拆 `_find_token`，兩模式共用 `_parse_payload(payload, fetched_at)`，依上述分類拋雙重繼承錯誤，末段組 `MODE_HANDLERS`。
- [ ] **Step 4: 執行確認通過**：`pytest tests/test_pxmart_stock.py -q` → PASS
- [ ] **Step 5: Commit**：`git add adapters/pxmart_tw/stock.py adapters/proxy_client.py tests/test_pxmart_stock.py && git commit -m "feat(pxmart-tw): add login/proxy mode handlers with auth-error classification"`

### Task 4: 711 login/proxy 拆分（退場 broker 依賴）

**Files:**
- Modify: `adapters/seven_eleven_tw/auth.py`、`adapters/seven_eleven_tw/stock.py`
- Test: `tests/test_seven_eleven_stock.py`（擴充＋改既有 broker 斷言）

**Interfaces:**
- Consumes: Task 1 契約、Task 3 的 `proxy_client`（需 `proxy_post_json(url, body, params=None, timeout=20, session=None)`，與 `proxy_get_json` 對稱）。
- Produces:
  - `has_login_credentials() -> bool`：僅本機來源（env token、本地 `mall.env` 的 MID/GID／refresh／member token），不含任何 worker URL；既有 `has_live_credentials()` 保留為「login 或 proxy 可用」相容包裝
  - `proxy_available() -> bool`：env `DUSKDEAL_711_PROXY_URL` 或模組常數 `SEVEN_ELEVEN_PROXY_URL`（預設沿用既有私人 worker 主機）有值即真
  - `_post_live(path, body, http, timeout, params, mode)`：`mode="login"` 走既有 token 取得（exchange／refresh／401 重試）後直連 LoveFood；`mode="proxy"` 以相同 body／params POST 至 `{SEVEN_ELEVEN_PROXY_URL}/proxy/711/{path}`（`proxy_post_json`），不帶任何 client token；兩者共用既有回應驗證與 `_normalize_live_*`
  - 操作函式拆為 `_nearby_stock_live(mode)`、`_store_stock_live(mode)`、`search_stores` 依模式參數化；公開 `nearby_stock`／`store_stock` 維持 login 行為；login 缺憑證拋 `SevenElevenAuthMissing(SevenElevenError, AuthMissingError)`，refresh／exchange 持續失敗或重試後 401 拋 `SevenElevenAuthExpired(SevenElevenError, AuthExpiredError)`
  - `get_access_token` 不再有 broker 分支：刪除 `_fetch_broker_token` 與預設 broker URL 常數，其既有測試改斷言「無本機憑證→`AuthMissingError` 且不發任何 worker token 請求」
  - `MODE_HANDLERS` 宣告 login／proxy；catalog／enrich 在 proxy 模式維持 fail-soft 且不呼叫已退場的 broker

- [ ] **Step 1: 寫失敗測試**：(a) 有本地憑證→login handler、mock 斷言直連 LoveFood (b) 無本地憑證→proxy handler、mock 斷言打 `/proxy/711/GetNearbyStoreList` 且請求無 Authorization/token (c) login 401 持續→`AuthExpiredError` 並由 resolver 改走 proxy (d) proxy 回非 JSON→一般 `SevenElevenError` 不再回退
- [ ] **Step 2: 執行確認失敗**：`pytest tests/test_seven_eleven_stock.py -q -k mode` → FAIL
- [ ] **Step 3: 實作**：依 Interfaces 拆分（auth 僅刪 broker 分支與常數，不動本地 exchange／refresh 邏輯）；`stock.py` 收斂 `_post_live` 為 transport 邊界、操作函式參數化、組 `MODE_HANDLERS`。
- [ ] **Step 4: 執行確認通過**：`pytest tests/test_seven_eleven_stock.py -q` → PASS
- [ ] **Step 5: Commit**：`git add adapters/seven_eleven_tw/auth.py adapters/seven_eleven_tw/stock.py tests/test_seven_eleven_stock.py && git commit -m "feat(seven-eleven-tw): split login/proxy modes, retire token broker client"`

### Task 5: Worker 資料代理與 `/token` 退場

**Files:**
- Modify: `worker/src/index.js`、`worker/wrangler.toml`、`worker/README.md`
- Test: `worker/test/proxy.test.mjs`（新建，node:test）；驗證指令 `node --test worker/test/proxy.test.mjs`

**Interfaces:**
- Consumes: Task 3/4 的 CLI 呼叫契約（端點路徑、key 標頭、上游路徑）；worker 既有 exchange／refresh 邏輯（供 711 注入 token 用）。
- Produces:
  - `GET /health → {ok:true}`（不驗證 key）
  - `GET /proxy/pxmart/store`：以 secret `PXMART_TOKEN` 作 `token` 標頭＋`User-Agent: PxPay/8.1.5` 呼叫 `https://alb.pxpay.com.tw/px-foodmap/app/store`，原樣回傳上游 status 與 body
  - `POST /proxy/711/:endpoint`：`:endpoint` 僅允許 `GetNearbyStoreList`、`GetStoreDetail`、`GetStoreByAddress`（其餘 404）；僅轉發 `keyword` 參數、拒絕／剝除 client 的 `token` 參數；注入 worker token（既有 exchange＋refresh 快取）後 POST 至 `https://lovefood.openpoint.com.tw/LoveFood/api/:endpoint`，原樣回傳
  - 全部 proxy 路由：`env.PROXY_KEY` 有設定時驗證 `X-Duskdeal-Proxy-Key`（不符 401 `{error}`）；套用既有限流 binding
  - `POST /token` 路由移除（404）；匯出純函式 `isAllowed711Endpoint(name)`、`checkProxyKey(request, env)` 供測試
  - `wrangler.toml`：`workers_dev=false`、限流 binding 列為必填（註解標明缺失即不得部署）、secrets 清單（`MALL_KEY`/`MID`/`GID`/`PXMART_TOKEN`/`PROXY_KEY`）
  - 全程不記錄 token／`mid_v`（既有 log 行為一併檢查）

- [ ] **Step 1: 寫失敗測試**：(a) 未允許端點回 404 (b) `PROXY_KEY` 有設定且 key 錯誤→401、正確→放行至上游 mock (c) 711 路由會剝除 client `token` 參數並注入 worker token (d) `POST /token`→404 (e) 全聯路由帶 server 端 token 標頭且不回 token 欄位
- [ ] **Step 2: 執行確認失敗**：`node --test worker/test/proxy.test.mjs` → FAIL
- [ ] **Step 3: 實作**：依 Interfaces 改寫路由；保留既有 token exchange／refresh 函式供 711 注入使用（不回傳給 client）；更新 `wrangler.toml` 與 README（部署檢查清單、退場公告、secrets 說明、輪替流程）。
- [ ] **Step 4: 執行確認通過**：`node --test worker/test/proxy.test.mjs` → PASS；`node --check worker/src/index.js` 無輸出
- [ ] **Step 5: Commit**：`git add worker/src/index.js worker/wrangler.toml worker/README.md worker/test/proxy.test.mjs && git commit -m "feat(worker): replace token broker with whitelisted data proxy routes"`

### Task 6: doctor 泛化

**Files:**
- Modify: `cli/doctor.py`、`adapters/base.py`（僅加 `Adapter.credential_status()` 轉發）
- Test: `tests/test_doctor.py`（擴充；既有案例改走假 adapter）

**Interfaces:**
- Consumes: Task 1 的可選 `credential_status()` hook；711 既有 `auth.credential_status()`（輸出欄位不變，`live_ready` 改定義為 login 或 proxy 可用，由 Task 4 的 stock 模組包裝函式 `credential_status()` 提供，doctor 不再 import `seven_eleven_tw.auth`）。
- Produces: `Adapter.credential_status() -> dict | None`（無 hook 回 None）；doctor 逐 adapter 輸出模式可用性摘要（direct/login/proxy 可用與否），無 hook 的 adapter 只跑 live probe。711 專屬檢查文案改由 hook assert 訊息提供，doctor 本體不含品牌字串。

- [ ] **Step 1: 寫失敗測試**：以假 adapter（含／不含 `credential_status` hook）跑 doctor，斷言輸出含該 chain 模式摘要且全程不 import `seven_eleven_tw`（以 `sys.modules` 檢查或 import 斷言）。
- [ ] **Step 2: 執行確認失敗**：`pytest tests/test_doctor.py -q` → 新測試 FAIL
- [ ] **Step 3: 實作**：`base.py` 加轉發方法；`doctor.py` 刪除 711 專屬 import 與分支，改迭代 registry 並呼叫 hook；711 stock 模組加 `credential_status` 包裝。
- [ ] **Step 4: 執行確認通過**：`pytest tests/test_doctor.py -q` → PASS
- [ ] **Step 5: Commit**：`git add cli/doctor.py adapters/base.py adapters/seven_eleven_tw/stock.py tests/test_doctor.py && git commit -m "refactor(cli): generalize doctor via adapter credential hooks"`

### Task 7: setup dispatcher 泛化（保留 711 相容）

**Files:**
- Modify: `cli/setup_cmd.py`、`cli/main.py`（僅當需調整掛載點）、`adapters/pxmart_tw/auth.py`（`run_login` 重構）
- Create: `adapters/pxmart_tw/setup.py`
- Test: `tests/test_setup_cmd.py`（既有應全數通過，新行為另加）

**Interfaces:**
- Consumes: `adapters.registry.chain_ids()`；`adapters/pxmart_tw/auth.py` 既有互動登入流程（重構為 `run_login(force=False) -> int`）。
- Produces:
  - `duskdeal setup [--chain <id>] <command>`，`--chain` 預設 `seven-eleven-tw`（既有 `setup import/login/show` 用法與 `mall.env` 格式不變）
  - 新 adapter 以 `adapters/<chain>/setup.py` 暴露 `run_setup(command, args) -> bool`（回 True 表示已處理）接入；dispatcher 先依 `--chain` 查該模組，無模組或回 False→711 既有流程（僅 default chain）
  - `adapters/pxmart_tw/setup.py`：`run_setup("login", args)` 委派 `auth.run_login(force=args.force)`，其餘 command 回 False

- [ ] **Step 1: 寫失敗測試**：(a) 既有 711 用法（不帶 `--chain`）行為不變 (b) `setup --chain pxmart-tw login` 委派至 `run_login`（mock 斷言）(c) 未知 chain／command 回錯誤 exit code
- [ ] **Step 2: 執行確認失敗**：`pytest tests/test_setup_cmd.py -q` → 新測試 FAIL
- [ ] **Step 3: 實作**：`auth.run_login` 重構（參數化 force，回傳 exit code）；新建 pxmart `setup.py`；`setup_cmd.py` 加 `--chain` 與 dispatcher，711 分支原樣保留為 default。
- [ ] **Step 4: 執行確認通過**：`pytest tests/test_setup_cmd.py tests/test_pxmart_auth.py -q` → PASS
- [ ] **Step 5: Commit**：`git add cli/setup_cmd.py cli/main.py adapters/pxmart_tw/setup.py adapters/pxmart_tw/auth.py tests/test_setup_cmd.py && git commit -m "feat(cli): add chain-dispatching setup with pxmart login hook"`

### Task 8: 文件同步與版本（相容中斷公告）

**Files:**
- Modify: `SKILL.md`、`README.md`、`adapters/README.md`、`adapters/seven_eleven_tw/README.md`、`adapters/pxmart_tw/README.md`、`pyproject.toml`（version `0.3.1`→`0.4.0`）
- Test: 無（文件）；以 Task 9 全量驗證把關

**Interfaces:**
- Consumes: Tasks 1–7 的最終介面與 env 名稱（`DUSKDEAL_PROXY_KEY`、`DUSKDEAL_PXMART_PROXY_URL`、`DUSKDEAL_711_PROXY_URL`）。
- Produces: 文件記載三模式與優先序、proxy env 表、worker 部署與 secrets 輪替、711 `/token` 退場（舊版 CLI 無本機憑證將無 711 可用，須同步升級）與適用版本。

- [ ] **Step 1: 逐檔改寫**：以實際程式碼的 env／函式名為準校對每份文件（不得保留 broker 描述）。
- [ ] **Step 2: 檢查**：`grep -rn "token.broker\|/token\|TOKEN_BROKER" SKILL.md README.md adapters worker --include='*.md' --include='*.py' --include='*.js'` → 僅剩退場公告命中
- [ ] **Step 3: Commit**：`git add SKILL.md README.md adapters/README.md adapters/seven_eleven_tw/README.md adapters/pxmart_tw/README.md pyproject.toml && git commit -m "docs: document three-mode auth, proxy env, and broker retirement"`

### Task 9: 全量驗證與逐家 live smoke

**Files:**
- 無程式異動（失敗則回到所屬任務修正並重跑該任務測試）

**Interfaces:**
- Consumes: Tasks 1–8 的最終狀態。

- [ ] **Step 1: 全量自動測試**：`pytest -q && node --test worker/test/proxy.test.mjs` → 全 PASS；同時確認 `git diff <base> --stat` 中 `cli/nearby.py`、`cli/search.py`、`cli/store.py`、`catalog/`、`output/`、`adapters/registry.py` 無異動。
- [ ] **Step 2: Live smoke（需網路與憑證，逐家記錄結果）**：全家 `duskdeal nearby --chain family-mart-tw`（direct）；全聯 login 與 proxy 各一次且輸出一致、proxy 模式下本機移除 token 仍可查；711 有本地憑證走 login、無本地憑證走 proxy 並確認 CLI 設定中無任何 token 外洩（proxy log 檢查）。
- [ ] **Step 3: Worker 冒煙**：部署至私人網域後以錯誤／正確 `PROXY_KEY` 各打一次 `/proxy/pxmart/store` 與 `/proxy/711/GetNearbyStoreList`，結果分別 401／200。
- [ ] **Step 4: Commit**（若 Step 1–3 有修正）：`git add -A && git commit -m "fix: address verification findings"`；無修正則跳過。
