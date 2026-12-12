# 安裝改善 + Skill + 輸出瘦身設計（2026-12-12）

## 意圖
AI collaborator 在乾淨 VM 上要能一行安裝 `duskdeal`、免裝 pytest/cryptography 就能查 public broker 路徑的 7-11/全家，並用 `doctor` 自我驗證；輸出對 AI 省 token；`SKILL.md` 教 help 看不到的語意。

## 現況（盤點結論）
- README Quick start 為 venv + `pip install -e ".[dev]"`（含 pytest）；無 uv/pipx 一行安裝；無 git tag；`pyproject.toml:10` version 0.1.0 靜態、無 `--version`。
- `cryptography>=42` 是核心相依，但僅 `adapters/seven_eleven_tw/auth.py` lazy import 使用（141/276/486/710），broker 路徑不觸發，已有缺失錯誤訊息（465-469、715-718）；`decrypt_member_token` 在 710 先 import 才在 715 檢查，缺套件時會拋 ImportError 而非友善錯誤。
- 無 `doctor`；`setup show` 只回報憑證狀態。無 `SKILL.md`。
- `nearby` `--limit` 預設 None；`search` 預設 10；三命令皆無 `--compact/--fields/--no-pictures`；products 帶長 `picture_url`。
- 語意：search 遠方命中 `total_qty: null` = 未合併庫存（非 0）；nearby 7-11 只有分類數量、品名需 `store`；7-11 `updated_at`=查詢當下時間（台北）、全家=`updateDate`；7-11 65折 10:00–17:00/20:00–03:00、8折 19:00–19:59、其餘 null；全家友善食光 17:00 後 7折。

## 核准方案（Approach A）
1. 安裝：base 只剩 `requests`；`cryptography` 移入 optional extra `seven-eleven`；缺失錯誤加 extra 提示並修正 import 順序。README Quick start 改 `uv tool install git+https://github.com/siuwai1999/duskdeal-cli`（pipx 備案），dev 流程保留在 Development。
2. `--version`：argparse version action，`importlib.metadata.version("duskdeal-cli")`，fallback `0.1.0`。
3. `duskdeal doctor [--live] [--lat --lng]`：checks version/python/requests/cryptography(warn)/broker/credentials/entry_point，`--live` 才呼叫 adapters.nearby(limit=1)；payload `{command:"doctor", ok, checks:[{name,status,detail}]}`；無 fail exit 0。
4. 輸出瘦身：`output/slim.py::slim_payload(payload, compact, no_pictures)`；`--no-pictures` 遞迴移除 `picture_url`；`--compact` 再移除 `latitude/longitude`；三命令（nearby/search/store）皆支援，`getattr` 容忍舊呼叫端無旗標；不變更 limit 預設。
5. `SKILL.md`（repo 根）：frontmatter name/description 含觸發詞（附近有什麼折價/i珍食/友善食光）；內文教語意、limit 建議（5–10）、`--compact`、庫存易變提醒。

## 非目標
PyPI 發佈本身、完整 `--fields` 投影引擎、變更預設 limit、`doctor` 寫入任何憑證。
