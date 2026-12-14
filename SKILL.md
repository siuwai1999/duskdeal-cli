---
name: duskdeal
description: 使用 duskdeal CLI 查台灣超商即期折價與庫存。當使用者問「附近有什麼折價／i珍食／友善食光」、「哪間 7-11／全家有便宜的東西」、想找門市名／地址或單店明細時，用這個 skill 透過 shell 執行 `duskdeal` 指令並解讀其 JSON 輸出。
---

# duskdeal：超商折價查詢 CLI

透過 shell 執行 `duskdeal`，所有指令輸出單一 JSON（`schema_version: 1`）到 stdout，錯誤到 stderr 並以非零 exit 結束。先確認安裝：`duskdeal --version && duskdeal doctor`；未安裝時請使用者執行 `uv tool install git+https://github.com/siuwai1999/duskdeal-cli`（pipx 亦可）。

## 指令選擇

| 使用者需求 | 指令 |
|---|---|
| 附近有什麼折價 | `duskdeal nearby --address "<地址>" --limit 5`，或 `--lat/--lng` |
| 某間門市的品名明細 | `duskdeal store <chain> <store_id> --lat .. --lng ..`（先 nearby/search 拿到 store_id） |
| 用店名／地址關鍵字找門市（全台目錄） | `duskdeal search "<關鍵字>"` |

chain：`seven-eleven-tw`、`family-mart-tw`、`pxmart-tw`、`all`（`all` 僅 `nearby`/`search` 用且為預設；`store` 用必填的單一 chain）。`pxmart-tw` 的憑證取得順序：本機登入（`duskdeal setup --chain pxmart-tw login` 或 `python -m adapters.pxmart_tw.auth login`，手機＋密碼＋簡訊，寫入私有 token 檔）、`DUSKDEAL_PXMART_TOKEN`（自官方 App 流量複製的 token），皆無／失效時走 worker 資料代理——代理預設已內建（worker URL 與共用金鑰都隨 CLI 出貨，`DUSKDEAL_PXMART_PROXY_URL`／`DUSKDEAL_PROXY_KEY` 可覆寫（金鑰亦可放 `~/.config/duskdeal/proxy.env` 自動載入，env 優先），設為 `""` 即停用代理改走 login-only，給不想經第三方中繼的使用者），下載後無憑證也能直接用代理。7-11 同理：本機憑證（`duskdeal setup import/login`、`mall.env` 或 env）優先，無本機憑證／憑證失效時回退 worker 資料代理（內建預設 worker URL 隨 CLI 出貨，`DUSKDEAL_711_PROXY_URL`（或 mall.env）可覆寫、`""` 停用代理）。0.4.0 部署後果：worker 升級後，沒有本機 7-ELEVEN 憑證的舊 CLI 無法再查詢 7-ELEVEN，須 worker 與 CLI 一併升級。模式優先序固定 `direct > login > proxy`（對下載即用、無本機憑證的使用者而言實際等於 proxy 先行），只有「無憑證／鑑權失效」才回退，proxy 回 401 等錯誤會直接報錯（訊息會指出 `DUSKDEAL_PROXY_KEY`），不會回空結果。`doctor` 對有 `credential_status()` hook 的 adapter 回 `credentials:<chain>` 檢查（目前僅 `credentials:seven-eleven-tw`）；`setup show` 已不再回報已退場的 `credentials.token_broker`（0.4.0 起，預期行為）。

## 省 token 的用量紀律

- 預設就有 `--limit`：`nearby` 預設 5、`search` 預設 10；要全部門市再加 `--no-limit`（`--limit 0` 則不查上游直接回空）。
- 預設即 compact（移除 `picture_url` 與經緯度）；要圖加 `--pictures`（僅加回圖片，座標仍移除），要座標加 `--coordinates`（僅加回座標，圖片仍移除），全量加 `--coordinates --pictures`，`--no-pictures` 強制去圖。`picture_url` 對文字回答無用。
- `nearby` 預設 limit 5 已限制逐店補品名的呼叫數與輸出量，不要一次展開所有門市；需要全部再加 `--no-limit`。
- 目錄／價格／geocode 等慢變資料有磁碟快取（`~/.cache/duskdeal/`，`doctor` 可看狀態），重複查詢會快很多；要強制即時資料時加 `--no-cache`。即時庫存數量永遠是現查，不會被快取。

## 語意陷阱（help 看不到）

- **`search` 的 `total_qty: null` 是「沒查庫存」，不是 0；`0` 是真的查了、是零。** `search` 是全台目錄比對，只有參考座標 3 公里內的命中才合併即時庫存；遠方命中的 `total_qty`、`categories`、`updated_at` 皆 null/空，那表示未查詢，不得向使用者說「沒貨」。例外：近距離命中若合併查詢成功但不在庫存清單裡，全家上游會省略零庫存門市，故回 `total_qty: 0`、`stock_source: "live"`（id 為目錄 pkeynew），這是已查詢的零庫存，可以說「查過了、目前沒貨」。若合併失敗會有 warning 且維持 null。7-11 近距離合併命中會再逐店呼叫 `GetStoreDetail` 補品名（fail-soft，查失敗保留分類彙總）；近距離命中若不在 nearby 清單裡，會逐店查 `GetStoreDetail`（有貨回品名、零庫存回 `total_qty: 0`/`live`、失敗維持 null 並附 warning）。
- **7-11 的 `nearby` enrich 時會逐店呼叫 `GetStoreDetail` 補品名/價格（fail-soft，查失敗保留分類彙總）；`enrich=False` 時則只有分類數量。** 單店明細或零庫存仍用 `duskdeal store seven-eleven-tw <store_id> --lat .. --lng ..`。全家 `nearby` 即含品名。
- **折扣時段（Asia/Taipei）**：7-11 i珍食 65折 10:00–17:00 與 20:00–03:00、8折 19:00–19:59，其餘時段 `discount_rate` 與折後價為 `null`（不是猜測值，照實呈現）；全家友善食光 17:00 起釋出、固定 7折（`discount_rate: 0.7`）；全聯惜食地圖每日 18:00–22:00 才開放查詢庫存，時段外 `nearby` 回空、`store`/`search` 的庫存欄位為 null（未查詢，不是 0），其 `discount_rate` 與商品價格上游不提供、一律 null。
- **`updated_at` 兩家意義不同**：7-11 是本次查詢的當下時間（台北時間）即「查到的時刻」；全家是上游 `updateDate`（門市資料更新時間）。引用時分開說明。
- **全家零庫存門市**：門市存在但賣完時，`store family-mart-tw <pkeynew>`（含不給座標時以目錄座標解析）回 `total_qty: 0` 的門市而不是 `store_not_found`；只有目錄真的查無此店才回 not_found。裸 `oldPKey`（如 007122）在零庫存時靠先前有貨時學到的 id 對應（disk cache，30 天）回零庫存門市；從未記錄過的 oldPKey 則以指定門市查詢取得身分再對目錄解析，同樣回零庫存門市而不是誤報失敗。
- **全聯零庫存 vs 未查詢**：`store pxmart-tw <storeNo>` 在開放時段若該店已查詢但總量 0，回 `total_qty: 0`/`stock_source: "live"`；離峰時段或上游未回庫存的門市回 `total_qty: null`（未查詢，不得說沒貨）。商品僅有品名與數量，無價格與圖片欄位值。
- **`nearby` 只列有即期庫存的門市**（兩家一致，零庫存不佔 `--limit` 名額）。要用門市沒貨、或總量是 0，查該店用 `store`；用 `search` 看近距離命中也是 0（已查詢）不是缺席。
- **庫存易變**：數量是查詢當下快照，回答時務必提醒使用者「庫存可能已變動，建議前往前再確認」。
- **輸出外觀（兩家一致）**：`nearby`/`search` 用 `stores` 陣列、`store` 用單數 `store` 物件（設計如此，schema 不變；需要統一處理時把 `store` 包成 `[store]`）。`store` 同樣回 `query`（`chain`/`store_id`/有效參考座標，`--address` 時另含地址與 geocode 後座標）。所有指令在輸出層統一格式：地址 NFKC 正規化為半形、座標四捨五入至小數 5 位（`distance_m` 仍由上游全精度計算）。
- exit code：0 成功（部分鏈失敗時 exit 仍為 0，該鏈錯誤列在 `warnings`）、1 找不到地址/門市、2 座標不合法，或全部已選鏈皆失敗（後者為 `upstream_error`，不回傳任何部分結果）。`--limit 0` 為不查上游直接回空結果，exit 0。

## 範例流程

使用者：「信義區附近有什麼 i珍食？」

```bash
duskdeal nearby --address "臺北市信義區信義路五段7號 台北101" --chain seven-eleven-tw --limit 5
# 從結果挑最近一家的 store_id，再查品名：
duskdeal store seven-eleven-tw <store_id> --address "臺北市信義區信義路五段7號 台北101"
```

回答時以「門市名 + 距離 + 分類/品名 + 折扣率（若有）」呈現，並附上 updated_at 與庫存易變提醒。
