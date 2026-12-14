# PX Mart 全聯惜食地圖 (`pxmart-tw`)

全聯福利中心官方 App「惜食地圖」的即期折扣商品庫存：每日 **18:00–22:00（台灣時間）**開放查詢，`nearby` 只回有庫存的店，離峰時段回空結果（成功）。此為上游開放時段——本 adapter 不以本機時間 gating，而是以 `goodsStock` 是否為 `null` 判讀是否已查詢。

## API

| 項目 | 內容 |
|---|---|
| 端點 | `GET https://alb.pxpay.com.tw/px-foodmap/app/store` |
| 參數 | 無 query；一次回全國全量約 1,295 店（瀏覽器/程式端再依距離排序） |
| 時段內欄位 | `goodsStockCount`（六類總量：`fruit`/`fish`/`meat`/`bread`/`vegetable`/`preparedFood`）+ `goodsStock`（每類 `{itemName, quantity}`；不含價格、折扣率、條碼、圖片） |
| 時段外欄位 | 同端點照常回目錄，但每店 `goodsStock`/`goodsStockCount` 為 `null` |
| 座標 | `mapX` 是**緯度**、`mapY` 是**經度**（與常見命名相反，以數值範圍 22–25.3 / 118–122 為準） |

> [!WARNING]
> 座標欄位命名與常見慣例相反：`mapX` 為緯度、`mapY` 為經度，請以數值範圍（22–25.3 / 118–122）為準，不要依欄名猜測。

本 adapter 的語意與其他連鎖一致：`goodsStock` 為 dict = 已查詢（總量可為 0），為 `null` = 未查詢（`total_qty`/`stock_source` 回 `null`，不猜 0）。

## Authentication（需要自己的 App token，或改走 worker 代理）

模式優先序為 **login → proxy**（見 `MODE_HANDLERS`）：先用本機 token 直連上游；本機無 token（auth missing）或 token 失效（auth expired，上游 401/403、`查無會員`／`重新登入`）時回退到 worker 資料代理——代理預設內建（worker URL 與共用金鑰隨 CLI 出貨，下載即用，對無本機憑證的使用者等於 proxy 先行）。設定 `DUSKDEAL_PXMART_PROXY_URL=""` 即停用代理走 login-only（不經第三方中繼的 opt-out，login 模式保留）。其他錯誤不回退。`has_login_credentials()` / `proxy_available()` 回報各模式可用性。

端點只驗 `token` header（配 `PxPay/*` User-Agent；membercode/deviceid 不驗證）。Token 需為 **PX Pay 官方 App 的 token**（JWT iss 為 `<手機>|<時間戳>|APP`；登入模組僅驗第三段 channel 為 `APP`，不驗手機/時間戳段），取得方式二選一：

**方式一（推薦）：互動登入**——不需要抓包/root，模組會以手機號碼＋密碼＋簡訊驗證碼走官方 App 的原生登入流程（`checkMobile → checkDevice → smsValid → login`，請求體以 App 相同的加密封裝送出），成功後把 token 存入權限 0600 的私有檔，stock 查詢自動讀取（env 優先於私有檔）：

```bash
pip install 'duskdeal-cli[pxmart]'   # 或 uv tool install 'duskdeal-cli[pxmart] @ ...'
duskdeal setup --chain pxmart-tw login   # 等價：python -m adapters.pxmart_tw.auth login（支援 --force/--out）
# 輸入手機號碼 → 密碼（不顯示、不儲存、不接受命令列引數）→ 簡訊 6 碼驗證 → 完成
```

（`setup --chain pxmart-tw` 只支援 `login`；`show`/`import` 等未支援指令會回 `unsupported_command`、exit 2。）

私有檔預設在 `~/.config/duskdeal/pxmart.env`（`--out` 可改路徑，`--force` 覆寫）。簡訊驗證碼有效時間約 2 分鐘，請收到後盡快輸入；同一支登入流程會先以 `checkMobile` 確認該號碼已是會員（未註冊請先在官方 App 註冊）。每次登入的每一步 request/response/錯誤（敏感欄位遮蔽，body 為加密後 wire 形式）都逐筆寫入同一個 log 檔（預設 `~/.local/state/duskdeal/pxmart-login.log`，`--log-file` 可改路徑），失敗時指令會印出該路徑，直接打開即可看是哪一步失敗。

**方式二：從 App 流量複製**——在你自己的裝置上以官方 App 登入，從自己 App 流量的 HAR（Reqable/Charles/mitmproxy 等）任一 `alb.pxpay.com.tw` 請求複製 `token` header 值，注入環境變數：

```bash
export DUSKDEAL_PXMART_TOKEN='<your app token>'
```

> [!WARNING]
> 不要把 HAR 或 env 檔寫入任何會進 git 的檔案。

實測注意事項：

- **Web 登入 token 不可用**：官方 web 登入的 `login-jwt-token`（iss 第三段 `loginJWTtoken`）呼叫本端點回 `400 查無會員資料`，補齊任何 header 也無法替代（已實測）。
- 無 token 回 `401 尚未登入`、假/過期 token 回 `401 授權已過期，請重新登入`（皆 HTTP 200 的 JSON）。
- token 無 `exp` claim；HAR 中 token 在逾 24 小時後實測仍有效，且在抓包設備登出、換設備重新登入後對本端點仍有效（主 App 會話則已失效），實際壽命未知。收到 `401` 時重新登入（互動登入或官方 App）換發新 token 即可。
- 請勿分享 token、勿 commit HAR 或 env 檔。登出 App 不會撤銷本 token（已實測），視同長效憑證保管；從 shell 環境離開時清除變數。

未設本機 token 且停用 proxy（`DUSKDEAL_PXMART_PROXY_URL=""`）時，`nearby`/`store`/`search` 對本連鎖回 upstream error（`--chain all` 時為 warning，整體仍 exit 0）；catalog 查詢 fail-soft 回空。

相關環境變數：

| 變數 | 說明 |
|---|---|
| `DUSKDEAL_PXMART_TOKEN` | 本機 token |
| `DUSKDEAL_PXMART_TOKEN_FILE` | 私有 token 檔路徑，預設 `~/.config/duskdeal/pxmart.env` |
| `DUSKDEAL_PXMART_PROXY_URL` | proxy 模式（見下）；有內建預設，設為 `""` 停用 |
| `DUSKDEAL_PROXY_KEY` | worker 共用金鑰；有內建預設，env 可覆寫，`""` 不送金鑰標頭 |

## Proxy 模式（worker 資料代理）

本機無 token／token 失效即改走 `GET {worker}/proxy/pxmart/store`（網址若已含 `/proxy/pxmart/store` 路徑則直接使用）。PX Mart **有內建預設 proxy 網址**（`PX_MART_PROXY_URL = "https://duskdeal-pxmart-proxy.siuwai.workers.dev"`），下載後不設任何 env 即可用代理；`DUSKDEAL_PXMART_PROXY_URL`（worker origin）可覆寫，設為 `""` 即停用代理。worker 端持有伺服器端的 `PXMART_TOKEN`、只回傳上游原始 JSON；CLI 端會送上共用金鑰（內建預設金鑰，或 env `DUSKDEAL_PROXY_KEY` 覆寫 → 標頭 `X-Duskdeal-Proxy-Key`；env 設為 `""` 則不送標頭）。worker 回 401 代表金鑰錯誤／未設定，錯誤訊息會直接指出 `DUSKDEAL_PROXY_KEY`，不會回空結果。部署與輪替細節見 [`workers/pxmart-proxy/README.md`](../../workers/pxmart-proxy/README.md)。

### Worker 用的 `PXMART_TOKEN` 設定與輪替（維運者）

1. **取得**：以 worker 帳號在本機互動登入（`python -m adapters.pxmart_tw.auth login`）或從自己 App 流量複製 token（即本機的 `DUSKDEAL_PXMART_TOKEN` 值），與一般 CLI 使用者方式相同；web 登入 token 不可用。
2. **設定**：`cd workers/pxmart-proxy && npx wrangler secret put PXMART_TOKEN`，於 Wrangler 提示時貼上（勿貼進聊天／issue／git）。接著依 worker README（[`workers/pxmart-proxy/README.md`](../../workers/pxmart-proxy/README.md)）的「Verify after deploying」以 `X-Duskdeal-Proxy-Key` 呼叫 `/health` 與 `/proxy/pxmart/store` 驗證。
3. **輪替**：重新登入／抓取新 token 後重複步驟 2 並重新驗證即可；token 不會主動到期、App 登出也不撤銷，若曾外洩請立即輪替。呼叫端（CLI）不受影響（token 永不離開 worker；proxy URL 與共用金鑰均有內建預設，env 僅在需要覆寫／停用時才設定）。

## Prices / discounts

上游不提供價格、折扣率、商品編碼或圖片，本 adapter 一律回 `null`（`discount_rate`、`price`、`discounted_price`、`code`、`picture_url`），不以估計值填充；分類 `code`/`name` 使用上游 key。
