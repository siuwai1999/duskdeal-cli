---
name: duskdeal
description: 使用 duskdeal CLI 查台灣超商即期折價與庫存。只要使用者在問附近的 i珍食／友善食光／惜食地圖折扣、哪間 7-ELEVEN／全家／全聯有便宜或打折的東西、某間門市的折價品名明細、或想用店名／地址找門市，就用這個 skill 透過 shell 執行 duskdeal 指令並解讀其 JSON 輸出——即使使用者沒有點名 CLI、只說「附近有什麼便宜的」也要主動使用。
compatibility: 需要 shell 中可用的 duskdeal CLI；未安裝時請使用者執行 uv tool install（見內文）。
---

# duskdeal：超商折價查詢 CLI

透過 shell 執行 `duskdeal`。所有指令輸出單一 JSON（`schema_version: 1`）到
stdout，錯誤輸出到 stderr 並以非零 exit 結束（`--help`/`--version` 例外，印純文字）。
先跑 `duskdeal --version && duskdeal doctor` 確認安裝與憑證狀態；未安裝時請使用者執行：

```bash
uv tool install git+https://github.com/siuwai1999/duskdeal-cli
# pipx 亦可：pipx install git+https://github.com/siuwai1999/duskdeal-cli
```

## 選擇指令

| 使用者需求 | 指令 |
|---|---|
| 附近有什麼折價 | `duskdeal nearby --address "<地址>" --limit 5`，或 `--lat/--lng` |
| 某間門市的品名明細 | `duskdeal store <chain> <store_id> --lat .. --lng ..`（先 nearby/search 拿到 store_id） |
| 用店名／地址關鍵字找門市（全台目錄） | `duskdeal search "<關鍵字>"` |

chain 為 `seven-eleven-tw`、`family-mart-tw`、`pxmart-tw` 或 `all`；`all` 僅
`nearby`/`search` 可用且為預設，`store` 必須給單一 chain。

## 省 token 的輸出紀律

每次 `nearby` 都可能逐店補品名（見下方語意陷阱），輸出量和上游呼叫數會隨門市數
成長，所以不要一次展開全部門市——先用小 limit 回答眼前問題，需要時再擴大。

- 預設就有 `--limit`：`nearby` 5、`search` 10。要全部門市才加 `--no-limit`；
  `--limit 0` 不查上游、直接回空結果（exit 0）。
- 預設即 compact（移除 `picture_url` 與座標），文字回答用不到圖片：
  `--pictures` 只加回圖片（座標仍移除）、`--coordinates` 只加回座標（圖片仍移除）、
  `--coordinates --pictures` 兩者同加恢復全量、`--no-pictures` 強制去圖。
- 目錄／價格／geocode 等慢變資料有磁碟快取（`~/.cache/duskdeal/`，`doctor` 可看狀態），
  重複查詢會快很多；要強制即時資料時加 `--no-cache`。庫存數量永遠現查、不被快取。

## 語意陷阱（`--help` 看不到）

### `null` 沒查過，`0` 是查過的零

把 null 說成「沒貨」是最常見的誤報：`total_qty: null` 表示沒查庫存，`0` 才是
真的查了、是零。`search` 是全台目錄比對，只有參考座標
3 公里內的命中才合併即時庫存；遠方命中的 `total_qty`、`categories`、`updated_at`
皆 null/空，表示未查詢，不得向使用者說沒貨。只有「已查詢且總量為 0」才能說查過沒貨：

- 全家：近距離命中合併查詢成功但不在庫存清單時，上游會省略零庫存門市，故回
  `total_qty: 0`、`stock_source: "live"`（id 為目錄 pkeynew），這是已查詢的零庫存。
  合併失敗時保留 null 並附 warning，仍是未查詢。
- 7-ELEVEN：近距離合併命中會再逐店呼叫 `GetStoreDetail` 補品名（fail-soft，
  失敗保留分類彙總）；近距離命中若不在 nearby 清單，會逐店查 `GetStoreDetail`
  （有貨回品名、零庫存回 `total_qty: 0`/`live`、失敗維持 null 並附 warning）。
- 全聯：`store pxmart-tw <storeNo>` 在開放時段內已查詢但總量 0 時回
  `total_qty: 0`/`stock_source: "live"`；離峰時段或上游未回庫存的門市回
  `total_qty: null`（未查詢，不得說沒貨）。

### 各連鎖查到的東西不同

- **7-ELEVEN `nearby`**：enrich 時逐店呼叫 `GetStoreDetail` 補品名/價格
  （fail-soft，失敗保留分類彙總）；`enrich=False` 時只有分類數量。單店明細或
  零庫存用 `duskdeal store seven-eleven-tw <store_id> --lat .. --lng ..`。
  **全家 `nearby` 即含品名。**
- **全家零庫存門市**：門市存在但賣完時，`store family-mart-tw <pkeynew>`（不給座標時
  以目錄座標解析）回 `total_qty: 0` 而非 `store_not_found`；只有目錄真的查無此店才
  not_found。裸 `oldPKey`（如 007122）在零庫存時靠先前有貨時學到的 id 對應
  （disk cache 30 天）回零庫存門市；從未記錄過的 oldPKey 則以指定門市查詢取得身分
  再對目錄解析，同樣回零庫存門市而不是誤報失敗。
- **全家 `store_id` 一律是目錄 pkeynew**：search／store／nearby 回傳同一家店時 id 相同，可直接當身份比對、去重與快取
  key；庫存 API 的 `oldPKey` 只是內部別名（輸入仍接受、解析後不對外回顯，無專屬欄位，三家 JSON 結構一致）。
  store 以 oldPKey 查詢（即使 `--no-cache`）或 nearby 出現未學過 pairing 的店時，會當場以店名向目錄解析為 pkeynew，
  不依賴快取裡的 mapping；只有目錄查無同名門市時才暫回 oldPKey。用 oldPKey 查詢時 `query.store_id` 仍回顯輸入別名，
  身份比對請以 `store.store_id` 為準。
- **全聯商品**：只有品名與數量，沒有價格與圖片欄位值（上游不提供）。
- **`nearby` 只列有即期庫存的門市**（三家一致，零庫存不佔 `--limit` 名額）。
  要確認某店沒貨或總量是 0，用 `store` 查該店；用 `search` 看近距離命中也是 0
  （已查詢）而不是缺席。

### 折扣時段與 `updated_at`

| 連鎖 | 折扣窗口（Asia/Taipei） |
|---|---|
| 7-ELEVEN i珍食 | 65 折 10:00–17:00、20:00–03:00；8 折 19:00–19:59；其餘時段 `discount_rate` 與折後價為 `null`——不是猜測值，照實呈現。 |
| 全家友善食光 | 17:00 起釋出，固定 7 折（`discount_rate: 0.7`），無時段分支。 |
| 全聯惜食地圖 | 上游每日 18:00–22:00 才開放查詢庫存（本 adapter 不以本機時間 gating，以 `goodsStock` null 與否判讀）：時段外 `nearby` 回空、`store`/`search` 庫存欄位為 null（未查詢，不是 0）；`discount_rate` 與價格上游不提供、一律 null。 |

`updated_at` 兩家意義不同，引用時分開說明：7-ELEVEN 是本次查詢的當下時間
（台北時間，「查到的時刻」）；全家是上游 `updateDate`（門市資料更新時間）。

### 輸出外觀與 exit code

- `nearby`/`search` 用 `stores` 陣列、`store` 用單數 `store` 物件（設計如此，
  schema 不變；需要統一處理時把 `store` 包成 `[store]`）。`store` 回 `query`
  （chain/store_id/有效參考座標，`--address` 時另含地址與 geocode 後座標）。
- 所有指令在輸出層統一：地址 NFKC 正規化為半形、座標四捨五入至小數 5 位。
  `distance_m` 不經此層，由 adapter 以 haversine 計算並取 0.1m（7-ELEVEN 部分
  路徑使用上游 `Distance` 值）。
- exit code：0 成功（部分鏈失敗時仍為 0，該鏈錯誤列在 `warnings`）；1 找不到
  地址/門市；2 座標不合法，或全部已選鏈皆失敗（`upstream_error`，不回傳任何
  部分結果）。`--limit 0` 為不查上游直接回空，exit 0。
- 庫存是查詢當下的快照且會變動，回答時務必提醒使用者前往前再確認。

## 憑證與代理模式

模式優先序固定 `direct > login > proxy`，只有無憑證／鑑權失效才回退到下一模式。
無本機憑證的使用者 login 不可用、實際走 proxy；有本機憑證時先 login，失效才回退。
proxy 錯誤（如 401）會直接報錯並指出 `DUSKDEAL_PROXY_KEY`，不會回空結果——
看到錯誤就照實回報，不要改口說沒貨。

- **7-ELEVEN**：本機憑證（`duskdeal setup import/login`、`mall.env` 或 env）優先；
  無本機憑證／失效時回退內建 worker 代理（URL 隨 CLI 出貨）。
  `DUSKDEAL_711_PROXY_URL`（或 mall.env）可覆寫，設 `""` 停用代理。
- **全聯 pxmart-tw**：token 來源依序為 env `DUSKDEAL_PXMART_TOKEN`（自官方 App
  流量複製）、本機登入寫入的私有 token 檔（`duskdeal setup --chain pxmart-tw login`
  或 `python -m adapters.pxmart_tw.auth login`，手機＋密碼＋簡訊）；皆無／失效時走
  worker 代理。代理預設已內建（URL 與共用金鑰隨 CLI 出貨，下載即用）：
  `DUSKDEAL_PXMART_PROXY_URL`／`DUSKDEAL_PROXY_KEY` 可覆寫，金鑰亦可放
  `~/.config/duskdeal/proxy.env` 自動載入（env 優先），設 `""` 即停用代理、改走
  login-only，給不想經第三方中繼的使用者。
- **0.4.0 部署後果**：worker 升級後，沒有本機 7-ELEVEN 憑證的舊 CLI 無法再查詢
  7-ELEVEN，須 worker 與 CLI 一併升級。`doctor` 對有 `credential_status()` hook 的
  adapter 回 `credentials:<chain>` 檢查（目前僅 `credentials:seven-eleven-tw`）；
  `setup show` 已不再回報已退場的 `credentials.token_broker`（0.4.0 起，預期行為）。

## 範例流程

**Example 1**
Input：使用者問「信義區附近有什麼 i珍食？」
Output：

```bash
duskdeal nearby --address "臺北市信義區信義路五段7號 台北101" --chain seven-eleven-tw --limit 5
# 從結果挑最近一家的 store_id，再查品名：
duskdeal store seven-eleven-tw <store_id> --address "臺北市信義區信義路五段7號 台北101"
```

回答時以「門市名 + 距離 + 分類/品名 + 折扣率（若有）」呈現，並附上 `updated_at`
（註明其意義）與庫存易變提醒。沒有折扣率時照實寫無折扣資訊，不要推測折數。
