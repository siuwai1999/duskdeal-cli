---
name: duskdeal
description: 使用 duskdeal CLI 查台灣超商即期折價與庫存。當使用者問「附近有什麼折價／i珍食／友善食光」、「哪間 7-11／全家有便宜的東西」、想找門市名／地址或單店明細時，用這個 skill 透過 shell 執行 `duskdeal` 指令並解讀其 JSON 輸出。
---

# duskdeal：超商折價查詢 CLI

透過 shell 執行 `duskdeal`，所有指令輸出單一 JSON（`schema_version: 1`）到 stdout，錯誤到 stderr 並以非零 exit 結束。先確認安裝：`duskdeal --version && duskdeal doctor`；未安裝時請使用者執行 `uv tool install git+https://github.com/siuwai1999/duskdeal-cli`（pipx 亦可）。

## 指令選擇

| 使用者需求 | 指令 |
|---|---|
| 附近有什麼折價 | `duskdeal nearby --address "<地址>" --limit 5 --compact`，或 `--lat/--lng` |
| 某間門市的品名明細 | `duskdeal store <chain> <store_id> --lat .. --lng ..`（先 nearby/search 拿到 store_id） |
| 用店名／地址關鍵字找門市（全台目錄） | `duskdeal search "<關鍵字>"` |

chain：`seven-eleven-tw`、`family-mart-tw`、`all`（`all` 僅 `nearby`/`search` 用且為預設；`store` 用必填的單一 chain）。

## 省 token 的用量紀律

- 一律加 `--limit`：`nearby` 建議 5、`search` 建議 5–10。`nearby` 預設不限制筆數，一次可回幾十家門市，非常燒 token。
- AI 讀取時一律加 `--compact`（移除 `picture_url` 與經緯度）；只需去圖時用 `--no-pictures`。`picture_url` 對文字回答無用。
- 先 `--limit 5` 粗查，有興趣再對該門市跑 `store` 看品名，不要一次展開所有門市明細。
- 目錄／價格／geocode 等慢變資料有磁碟快取（`~/.cache/duskdeal/`，`doctor` 可看狀態），重複查詢會快很多；要強制即時資料時加 `--no-cache`。即時庫存數量永遠是現查，不會被快取。

## 語意陷阱（help 看不到）

- **`search` 的 `total_qty: null` 是「沒查庫存」，不是 0；`0` 是真的查了、是零。** `search` 是全台目錄比對，只有參考座標 3 公里內的命中才合併即時庫存；遠方命中的 `total_qty`、`categories`、`updated_at` 皆 null/空，那表示未查詢，不得向使用者說「沒貨」。例外：近距離命中若合併查詢成功但不在庫存清單裡，全家上游會省略零庫存門市，故回 `total_qty: 0`、`stock_source: "live"`（id 為目錄 pkeynew），這是已查詢的零庫存，可以說「查過了、目前沒貨」。若合併失敗會有 warning 且維持 null。
- **7-11 的 `nearby` 只有分類數量，沒有品名。** 要列出商品名稱/價格，必須再對該店跑 `duskdeal store seven-eleven-tw <store_id> --lat .. --lng ..`。全家 `nearby` 即含品名。
- **折扣時段（Asia/Taipei）**：7-11 i珍食 65折 10:00–17:00 與 20:00–03:00、8折 19:00–19:59，其餘時段 `discount_rate` 與折後價為 `null`（不是猜測值，照實呈現）；全家友善食光 17:00 起釋出、固定 7折（`discount_rate: 0.7`）。
- **`updated_at` 兩家意義不同**：7-11 是本次查詢的當下時間（台北時間）即「查到的時刻」；全家是上游 `updateDate`（門市資料更新時間）。引用時分開說明。
- **全家零庫存門市**：門市存在但賣完時，`store family-mart-tw <pkeynew>`（含不給座標時以目錄座標解析）回 `total_qty: 0` 的門市而不是 `store_not_found`；只有目錄真的查無此店才回 not_found。裸 `oldPKey`（如 007122）在零庫存時靠先前有貨時學到的 id 對應（disk cache，30 天）回零庫存門市；從未記錄過的 oldPKey 則以指定門市查詢取得身分再對目錄解析，同樣回零庫存門市而不是誤報失敗。
- **`nearby` 只列有即期庫存的門市**（兩家一致，零庫存不佔 `--limit` 名額）。要用門市沒貨、或總量是 0，查該店用 `store`；用 `search` 看近距離命中也是 0（已查詢）不是缺席。
- **庫存易變**：數量是查詢當下快照，回答時務必提醒使用者「庫存可能已變動，建議前往前再確認」。
- exit code：0 成功（部分鏈失敗時 exit 仍為 0，該鏈錯誤列在 `warnings`）、1 找不到地址/門市、2 座標不合法，或全部已選鏈皆失敗（後者為 `upstream_error`，不回傳任何部分結果）。`--limit 0` 為不查上游直接回空結果，exit 0。

## 範例流程

使用者：「信義區附近有什麼 i珍食？」

```bash
duskdeal nearby --address "臺北市信義區信義路五段7號 台北101" --chain seven-eleven-tw --limit 5 --compact
# 從結果挑最近一家的 store_id，再查品名：
duskdeal store seven-eleven-tw <store_id> --address "臺北市信義區信義路五段7號 台北101" --compact
```

回答時以「門市名 + 距離 + 分類/品名 + 折扣率（若有）」呈現，並附上 updated_at 與庫存易變提醒。
