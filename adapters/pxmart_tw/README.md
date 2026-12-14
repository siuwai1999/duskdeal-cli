# PX Mart 全聯惜食地圖 (`pxmart-tw`)

全聯福利中心官方 App「惜食地圖」的即期折扣商品庫存：每日 **18:00–22:00（台灣時間）**開放查詢，`nearby` 只回有庫存的店，離峰時段回空結果（成功）。

## API

| 項目 | 內容 |
|---|---|
| 端點 | `GET https://alb.pxpay.com.tw/px-foodmap/app/store` |
| 參數 | 無 query；一次回全國全量約 1,295 店（瀏覽器/程式端再依距離排序） |
| 時段內欄位 | `goodsStockCount`（六類總量：`fruit`/`fish`/`meat`/`bread`/`vegetable`/`preparedFood`）+ `goodsStock`（每類 `{itemName, quantity}`；不含價格、折扣率、條碼、圖片） |
| 時段外欄位 | 同端點照常回目錄，但每店 `goodsStock`/`goodsStockCount` 為 `null` |
| 座標 | `mapX` 是**緯度**、`mapY` 是**經度**（與常見命名相反，以數值範圍 22–25.3 / 118–122 為準） |

本 adapter 的語意與其他連鎖一致：`goodsStock` 為 dict = 已查詢（總量可為 0），為 `null` = 未查詢（`total_qty`/`stock_source` 回 `null`，不猜 0）。

## Authentication（需要自己的 App token）

端點只驗 `token` header（配 `PxPay/*` User-Agent；membercode/deviceid 不驗證）。Token 需為 **PX Pay 官方 App 的 token**（JWT iss 為 `<手機>|<時間戳>|APP`），取得方式二選一：

**方式一（推薦）：互動登入**——不需要抓包/root，模組會以手機號碼＋密碼＋簡訊驗證碼走官方 App 的原生登入流程（`checkMobile → checkDevice → smsValid → login`，請求體以 App 相同的加密封裝送出），成功後把 token 存入權限 0600 的私有檔，stock 查詢自動讀取（env 優先於私有檔）：

```bash
pip install 'duskdeal-cli[pxmart]'   # 或 uv tool install 'duskdeal-cli[pxmart] @ ...'
python -m adapters.pxmart_tw.auth login
# 輸入手機號碼 → 密碼（不顯示、不儲存、不接受命令列引數）→ 簡訊 6 碼驗證 → 完成
```

私有檔預設在 `~/.config/duskdeal/pxmart.env`（`--out` 可改路徑，`--force` 覆寫）。簡訊驗證碼有效時間約 2 分鐘，請收到後盡快輸入；同一支登入流程會先以 `checkMobile` 確認該號碼已是會員（未註冊請先在官方 App 註冊）。每次登入的每一步 request/response/錯誤（敏感欄位遮蔽，body 為加密後 wire 形式）都逐筆寫入同一個 log 檔（預設 `~/.local/state/duskdeal/pxmart-login.log`，`--log-file` 可改路徑），失敗時指令會印出該路徑，直接打開即可看是哪一步失敗。

**方式二：從 App 流量複製**——在你自己的裝置上以官方 App 登入，從自己 App 流量的 HAR（Reqable/Charles/mitmproxy 等）任一 `alb.pxpay.com.tw` 請求複製 `token` header 值，注入環境變數（不要寫入任何會進 git 的檔案）：

```bash
export DUSKDEAL_PXMART_TOKEN='<your app token>'
```

實測注意事項：

- **Web 登入 token 不可用**：官方 web 登入的 `login-jwt-token`（iss 第三段 `loginJWTtoken`）呼叫本端點回 `400 查無會員資料`，補齊任何 header 也無法替代（已實測）。
- 無 token 回 `401 尚未登入`、假/過期 token 回 `401 授權已過期，請重新登入`（皆 HTTP 200 的 JSON）。
- token 無 `exp` claim；HAR 中 token 在逾 24 小時後實測仍有效，且在抓包設備登出、換設備重新登入後對本端點仍有效（主 App 會話則已失效），實際壽命未知。收到 `401` 時重新登入（互動登入或官方 App）換發新 token 即可。
- 請勿分享 token、勿 commit HAR 或 env 檔。登出 App 不會撤銷本 token（已實測），視同長效憑證保管；從 shell 環境離開時清除變數。

未設 token 時，`nearby`/`store`/`search` 對本連鎖回 upstream error（`--chain all` 時為 warning，整體仍 exit 0）；catalog 查詢 fail-soft 回空。

## Prices / discounts

上游不提供價格、折扣率、商品編碼或圖片，本 adapter 一律回 `null`（`discount_rate`、`price`、`discounted_price`、`code`、`picture_url`），不以估計值填充；分類 `code`/`name` 使用上游 key。
