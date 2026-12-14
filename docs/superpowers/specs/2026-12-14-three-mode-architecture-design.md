# 三模式架構調整設計稿（direct / proxy / login）

日期：2026-12-14
狀態：待核准（核准後才寫實作計畫與動工）

## 意圖與背景

把目前三家各自寫死的取資料方式，抽象為三種模式，由通用層統一決策：

- **direct mode**：CLI 直連公開 API，無憑證。（全家現況）
- **login mode**：CLI 以使用者自己的登入憑證／token 直連上游。（全聯現況；711 本地憑證路徑）
- **proxy mode**：CLI 經 worker 取得資料，憑證只存在 worker 端。（711 經私人 worker，見下方安全修正）

決策規則（已與 owner 定案）：**direct > login > proxy**。能直連就直連；不能直連時，有登入憑證就走 login；無憑證走 proxy；login 的 token 失效時回退 proxy。

## 目標／非目標／反目標

目標：

1. 通用層（`cli/`、`catalog/`、`adapters/base.py`、`adapters/registry.py`）只做模式決策與分發，不出現任何品牌名、端點、token 或 worker 細節。
2. 新增一個 adapter 只需在 `adapters/<chain>/` 目錄內宣告模式與實作，**不改通用底層**（含 doctor/setup，見下）。
3. token／憑證永不經 worker 回傳給 CLI（proxy 只回資料 JSON）。

非目標：

- 711 login 補齊 MID（owner 另行處理中）。本設計只讓它的 login mode 以「有本地憑證」為可用條件，介面預留但不宣告完成。
- 憑證儲存集中化（各 adapter 現行 0600 儲存方式先保留）。

反目標：通用層中央配置表寫死每家模式與 URL（會違反目標 2）。

## 安全稽核結論（決定 711 與全聯的 proxy 形狀）

稽核範圍：現行 `worker/src/index.js`、711 `auth.py`/`stock.py`、全聯 `auth.py`/`stock.py`，並以 Friendly-Cat 的 711 代理（`Friendly-Cat/workers/711-proxy/`）為對照。

711 現行 token broker **判定不安全，不直接沿用**：

- `POST /token` 無呼叫者鑑權，預設 URL 又內建在公開 client（`adapters/seven_eleven_tw/auth.py`），等同任何人可匿名取得一枚可用的 LoveFood access token 去呼叫上游；限流僅 60/min/IP 且只管發 token、不管用 token 的量。
- 「私人 worker」不是安全控制：secrets 在維護者手上沒錯，但端點對匿名者可達。
- 對照 Friendly-Cat：其 711 代理是真正的資料代理——token 只存 worker 端、端點假回 `worker-managed`、瀏覽器以 Turnstile 換 10 分鐘 cookie、origin 白名單、自有網域（`workers_dev=false`）。但其閘門是瀏覽器專用、CLI 無法解，且它把路徑白名單開到整個 `/LoveFood/api/`、還把注入後的 token 寫進 log——這些都不能照抄。

修正後的方向：711 proxy 改走**資料代理**——worker 持 token 呼叫上游、只回原始 JSON 給 CLI 白名單內的端點；token 永不離開 worker；要求實際部署必須啟用 rate-limit binding、不可再用預設 `workers.dev` 網址裸奔；不記錄 token。

全聯「不能用 token broker」的判斷成立：PX Pay token 無 `exp`、登出不撤銷、可被送往多個 account 端點。發給匿名 client 等同發放一枚長期憑證。因此全聯只能做資料代理（worker 持有 token、只回 store JSON），無法安全代理時維持使用者本機 token。

## 已定案決策

| 決策 | 內容 |
|---|---|
| 模式優先序 | direct > login > proxy |
| Proxy 契約 | adapter 宣告 worker 路由；worker 回上游原始 JSON；CLI 端該 adapter 以既有解析器解析；憑證不上 worker 之外、不回傳 |
| 711 分類 | 經私人 worker 的路徑屬 proxy mode；但形狀由 token broker 改為資料代理（上節） |
| 全聯 proxy | 新增資料代理端點；token broker 明確不採用 |
| 回退觸發 | 僅「無憑證」與「鑑權失效」觸發下一模式；其他上游錯誤不回退，維持既有錯誤與 warnings 行為 |

## 通用契約設計（核心）

### base 層新增

- `Mode` 列舉：`direct` / `login` / `proxy`。
- 結構化鑑權錯誤：`AuthMissingError`、`AuthExpiredError`（繼承 `AdapterError`），供 resolver 辨識可回退與不可回退錯誤。識別方式由各 adapter 依自身上游錯誤碼判定（如全聯 401／特定 code、711 token exchange 失敗），通用層不解析上游格式。
- Adapter 模式宣告：stock 模組宣告可用模式與各模式的操作函式（沿用既有 `nearby_stock`／`store_stock`／`search_stores` 形狀，同一解析器共用）；login 模式另宣告 `has_login_credentials()` 供 resolver 判斷可用性。未宣告的模式不初始化；舊 adapter 不宣告仍維持現行單一直連行為。

### Resolver 行為

- `Adapter.nearby()`、`store_detail()`、`search_with_warnings()` 依固定順序試行已宣告模式：direct 可用直接跑；否則 login 可用（`has_login_credentials()` 為真）跑 login；拋 `AuthExpiredError` 則回退下一模式；都不可用跑 proxy。
- `cli/nearby.py` 的兩階段（先 unenriched 摘要、再 enrich 勝出店家）與 `catalog/`、`output/` 完全不動：resolver 在 Adapter 內部完成，CLI 只看到與今天相同的方法簽名與 JSON envelope。
- Enrich 不切換模式：模式決策只發生在資料取得當下；enrich 維持各 adapter 現行 fail-soft。

### 各 adapter 對應

| Adapter | direct | login | proxy |
|---|---|---|---|
| 全家 `family_mart_tw` | 現行公開 API（唯一模式） | — | — |
| 全聯 `pxmart_tw` | —（端點需 token，不符 direct 定義） | 現行互動登入 token 流程 | 新增：worker 回原始 store JSON，CLI 沿用現行 envelope 驗證與 `_normalize_store` |
| 711 `seven_eleven_tw` | —（需 token） | 本地憑證取得 token 後直連（現行路徑拆出） | 資料代理：worker 注入 token 呼叫白名單端點回 JSON，CLI 沿用 `_normalize_live_*` 解析；現行 broker client 退場 |

711 白名單端點以 CLI 實際使用者為限：`GetNearbyStoreList`、`GetStoreDetail`、`GetStoreByAddress`（`stock.py` 常數），不開整個前綴。711 catalog 的價格 feed 在 proxy 模式下維持 fail-soft（可略過 enrich 或經白名單端點，實作階段定，且不得觸發 broker）。

### doctor / setup 泛化（第二階段）

- `cli/doctor.py` 不再直接 import `adapters.seven_eleven_tw.auth`，改迭代各 adapter 的 optional `credential_status()` hook；無 hook 的 adapter 只做 live probe。
- `cli/setup_cmd.py` 改為 dispatcher：既有 711 的 `import/login/show` 行為與 `mall.env` 格式保留相容；adapter 可選提供 setup hook（全聯的互動登入改由此接入，不再要求使用者記 `python -m adapters.pxmart_tw.auth login`）。
- `pyproject.toml` extras、`SKILL.md` 與各 README 的品牌敘述同步泛化。

## Worker 設計

單一 worker 部署（`worker/`）新增資料代理路由，沿用其現行 token exchange／refresh 邏輯供 711 使用：

- `GET /health`
- 全聯：`GET /proxy/pxmart/store`——worker 以 server 端 secret token 呼叫 foodmap，回上游原始 JSON。
- 711：`POST /proxy/711/<endpoint>`，`<endpoint>` 僅允許白名單三端點；worker 注入 token 轉發並回原始 JSON；不提供任何回 token 的端點（現行 `POST /token` 於新版退場）。
- 部署要求：rate-limit binding 必須啟用、`workers_dev=false` 走自有網域、secrets 僅存 worker 端、log 不含 token／`mid_v`。

Worker 呼叫者鑑權：全熱點共用一枚 API key——CLI 自環境變數 `DUSKDEAL_PROXY_KEY` 讀取、以 `X-Duskdeal-Proxy-Key` 標頭送出；worker 端以 secret `PROXY_KEY` 比對。worker 有設定 `PROXY_KEY` 時所有 proxy 路由強制驗證（不符回 401）；未設定時放行（僅本機開發）。不做 per-chain key（複雜度不值得）。此契約已定案（owner 確認）。

711 proxy 請求契約：CLI 將與直連相同的方法、JSON body 與該端點允許的 query 參數（`GetStoreByAddress` 的 `keyword`）送至 `/proxy/711/<endpoint>`；worker 僅轉發白名單參數、注入自己的 token（不接受 client 傳入的 token 參數），回上游原始 JSON。既有 `_post_live` 收斂為 transport 邊界：login／proxy 只差此邊界。其餘端點不帶 query。

新增 adapter 若需 proxy，只在 worker 部署單位新增一條路由（worker 視為該 adapter 的部署面），CLI 通用層不動。

## 修改量估算

以盤點量測為基（相關碼約 12,351 行含測試）：

| 階段 | 內容 | 估計 |
|---|---|---|
| 一 | `base.py` 契約＋錯誤型別（~150–250 行改／增）、新 resolver（~150–250 行）、全家宣告（~20 行）、全聯 stock/auth 適配＋proxy handler（~150–200 行）、711 stock/auth 拆分 login／proxy（~150–250 行）、worker 資料代理重做與路由（~250–400 行 JS，含退場 broker） | 生產碼共約 870–1,320 行 |
| 二 | doctor 泛化（~80–140 行）、setup dispatcher 化＋hook（~200–350 行）、main／pyproject 小改 | 約 300–520 行 |
| 三 | 文件同步（SKILL/README/worker 文件） | 約 60–120 行 |
| 測試 | resolver 順序與回退（假 adapter）、全聯 proxy 原始 JSON 解析、全聯 token 失效回退、711 proxy handler、doctor 泛化、既有 CLI envelope 回歸 | 約 +600–1,000 行 |

合計約 **1,200–1,900 行生產碼＋約 600–1,000 行測試**，動到約 10–15 個檔案。`cli/nearby.py`、`cli/search.py`、`cli/store.py`、`catalog/*`、`output/*`、`adapters/registry.py` 的查詢路由預期零改動。

## 風險與邊界

- 711 catalog／enrich 在 proxy 模式下的行為需在實作階段明確定義（fail-soft，不可悄悄呼叫 broker）。
- 全聯 worker 端 token 為長期憑證：由 owner 以既有互動登入取得後寫入 worker secret；輪替流程需寫進 worker 文件。
- 兩階段 nearby 只對勝出店家 enrich：resolver 在 Adapter 層內完成，不改變此流程，但測試須覆蓋 proxy 模式的 two-stage。
- 退場 `POST /token` 是對已部署 client 的相容中斷：已定案**直接退場、不雙軌**——worker 與 CLI 同步升級；舊版 CLI 若無本地憑證，將無 711 可用，release 說明須明確載明。

## Builder check 補強（builder call，已寫入契約）

- **711 login／proxy 邊界**：login 憑證僅指本機來源——env 的 access／refresh／member token、本地 `mall.env` 的 MID/GID。worker（新資料代理路由；內建的預設 worker URL 亦同）屬 proxy 可用性，絕不計入 `has_login_credentials()`。現行 `has_live_credentials()` 混有 broker 來源，拆分為 login 與 proxy 兩個謂詞。
- **全聯模式契約**：login＝本機 token（env／`pxmart.env`）直連 `GET /px-foodmap/app/store`；proxy＝CLI 呼叫 worker `GET /proxy/pxmart/store`、無 token，worker 以 secret `PXMART_TOKEN` 呼叫同一上游並回完整全國清單原始 JSON（不做 store_id／座標過濾），CLI 沿用現行正規化。即登入與代理共用同一 payload 與解析器，只換 transport。
- **Auth-expiry 分類**（resolver 唯一回退訊號）：全聯——HTTP 401/403、或上游 envelope 明確鑑權／查無會員類訊息（如 `400 查無會員資料`）判 `AuthExpiredError`；缺 token 判 `AuthMissingError`（選模式階段跳過 login）；網路／5xx／非 JSON 判一般錯誤不回退。711——缺本機憑證判 `AuthMissingError`；login 模式下 exchange／refresh 持續失敗、或重試後仍 401 判 `AuthExpiredError`；上游非鑑權錯誤不回退。此對照表須有測試覆蓋每列。
- **catalog／enrich**：維持既有 fail-soft；proxy 模式不得暗中改用已退場的 broker 取得價格資料（見上「各 adapter 對應」）。

## 替代方案（已評估）

- A（採用）：adapter 宣告模式＋通用 resolver——新增 adapter 不動通用層，改動多為搬移與包裝。
- B：模式邏輯各 adapter 自理——改動較小（~400–700 行）但回退邏輯重複、易漂移，違反核心約束。
- C：通用層中央配置——新增 adapter 必須改通用層，直接違反約束，不採用。
